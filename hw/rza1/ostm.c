/*
 * RZ/A1H OSTM (one-shot/free-running timer) -- real QEMU timer + real IRQ.
 *
 * This is the one genuinely new capability the QEMU migration exists to
 * prove: emu/peripherals/ostm.py's Python model has a counter that jumps on
 * read but asserts nothing, because Unicorn has no built-in async interrupt
 * delivery (see emu/README.md's Status section for the full story of why
 * this project moved to QEMU). This device instead backs OSTM0 with a real
 * `ptimer` and raises a genuine GIC interrupt line on expiry.
 *
 * Register offsets confirmed against rza1.svd (the same SVD
 * emu/peripherals/ostm.py's docstring cites): CMP=+0x0, CNT=+0x4, TE=+0x10,
 * TS=+0x14, TT=+0x18, CTL=+0x20. The real interrupt ID this device's IRQ
 * output is wired to in rz_a1h.c -- 134 for OSTM0 -- comes from Renesas's own
 * reference HAL (scratch/r01an5093ej0170-rza1-swpkg/.../inc/r_intc.h:
 * `INTC_ID_OSTM0TINT = 134`), confirmed to be an absolute GIC interrupt ID
 * (not an offset needing +32) by cross-checking that same header's own
 * ICDICFR-table comments against the real GIC register layout.
 *
 * R01UH0403EJ0700, 11.2.2.3 and 11.3.4: TT clears TE and retains CNT;
 * a later TS restarts free-running mode at zero. STBCR5.MSTP51/50 gates
 * the count clock (55.2.5), pausing both CNT and interrupt deadlines.
 * The IC-9700 capture records TT followed by MSTP50 after each busy-wait.
 * Keep the counter's elapsed time separate from the compare timer: a CMP
 * of zero in free-running mode must still allow a full 32-bit count.
 */

#include "qemu/osdep.h"
#include "hw/core/irq.h"
#include "hw/core/ptimer.h"
#include "hw/core/qdev.h"
#include "hw/core/sysbus.h"
#include "hw/core/qdev-properties.h"
#include "qapi/error.h"
#include "qemu/module.h"
#include "qemu/timer.h"
#include "qom/object.h"

#include "rz_a1h.h"
#include "rza1h_debug.h"

OBJECT_DECLARE_SIMPLE_TYPE(RZA1HOstmState, RZA1H_OSTM)

struct RZA1HOstmState {
    SysBusDevice parent_obj;
    MemoryRegion iomem;
    qemu_irq irq;
    ptimer_state *timer;

    uint32_t cmp;
    uint32_t ctl;
    int64_t start_ns;
    uint64_t elapsed_ns;
    uint32_t stopped_cnt;
    bool enabled;
    bool clock_stopped;
};

/* P0phi in clock mode 1 (48 MHz USB oscillator), manual 11.3.2. */
#define OSTM_FREQ_HZ 32000000

#define OSTM_CTL_MD1 0x02                 /* 1 = free-running compare mode */
#define OSTM_FREERUN_WRAP (1ULL << 32)    /* counts per CNT wrap */

static uint32_t rza1h_ostm_cnt(RZA1HOstmState *s)
{
    uint64_t elapsed_ns;

    if (!s->enabled || s->clock_stopped) {
        return s->stopped_cnt;
    }
    if (!(s->ctl & OSTM_CTL_MD1)) {
        return ptimer_get_count(s->timer);
    }
    elapsed_ns = s->elapsed_ns + qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) - s->start_ns;
    return (uint32_t)muldiv64(elapsed_ns, OSTM_FREQ_HZ, NANOSECONDS_PER_SECOND);
}

static uint64_t rza1h_ostm_read(void *opaque, hwaddr offset, unsigned size)
{
    RZA1HOstmState *s = RZA1H_OSTM(opaque);

    switch (offset) {
    case 0x00: /* CMP */
        return s->cmp;
    case 0x04: /* CNT */
        return rza1h_ostm_cnt(s);
    case 0x10: /* TE -- bit 0: timer running */
        return s->enabled;
    case 0x20: /* CTL */
        return s->ctl;
    default:
        return 0; /* TS/TT are conventionally write-only */
    }
}

static void rza1h_ostm_write(void *opaque, hwaddr offset, uint64_t value,
                             unsigned size)
{
    RZA1HOstmState *s = RZA1H_OSTM(opaque);

    switch (offset) {
    case 0x00: /* CMP */
        s->cmp = value;
        break;
    case 0x14: /* TS -- start */
        if (!(value & 1) || s->clock_stopped ||
            (s->enabled && (s->ctl & OSTM_CTL_MD1))) {
            break;
        }
        s->enabled = true;
        s->elapsed_ns = 0;
        s->stopped_cnt = (s->ctl & OSTM_CTL_MD1) ? 0 : s->cmp;
        rza1h_debug("ostm", "TS: started, cmp=%u ctl=0x%x (periodic -- own ticks not logged, "
                   "see rza1h_debug.h's own \"boundary events, not noise\" design)",
                   s->cmp, s->ctl);
        s->start_ns = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);
        ptimer_transaction_begin(s->timer);
        if (s->ctl & OSTM_CTL_MD1) {
            /* Free-running compare mode: CNT counts up from 0 and matches CMP once per 2^32
             * wrap. The firmware runs OSTM1 this way with CMP=0 purely as a counter for its
             * busy-wait delays (ostm1_busywait_delay_us). Until 2026-09-24 this used a
             * 1-count period for CMP=0 -- a 32 MHz ptimer, every tick a vCPU/main-loop
             * handoff under -icount, which ran boot's early delay loops at ~0.01x. */
            ptimer_set_limit(s->timer, s->cmp ? s->cmp : OSTM_FREERUN_WRAP, 1);
        } else {
            ptimer_set_limit(s->timer, s->cmp ? s->cmp : 1, 1);
        }
        ptimer_run(s->timer, 0);
        ptimer_transaction_commit(s->timer);
        break;
    case 0x18: /* TT -- stop */
        if (!(value & 1) || s->clock_stopped) {
            break;
        }
        s->stopped_cnt = rza1h_ostm_cnt(s);
        s->enabled = false;
        rza1h_debug("ostm", "TT: stopped");
        ptimer_transaction_begin(s->timer);
        ptimer_stop(s->timer);
        ptimer_transaction_commit(s->timer);
        break;
    case 0x20: /* CTL */
        if (!s->enabled && !s->clock_stopped) {
            if ((s->ctl ^ value) & OSTM_CTL_MD1) {
                s->stopped_cnt = (value & OSTM_CTL_MD1) ? 0 : UINT32_MAX;
            }
            s->ctl = value & 3;
        }
        break;
    default:
        break;
    }
}

/* Module stop does not clear TE or restart a stopped timer on ungating. */
static void rza1h_ostm_clock_stop(void *opaque, int n, int level)
{
    RZA1HOstmState *s = opaque;
    int64_t now = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);

    if (s->clock_stopped == !!level) {
        return;
    }
    if (level) {
        s->stopped_cnt = rza1h_ostm_cnt(s);
        if (s->enabled) {
            s->elapsed_ns += now - s->start_ns;
        }
    }
    s->clock_stopped = level;
    if (!s->enabled) {
        return;
    }
    ptimer_transaction_begin(s->timer);
    if (level) {
        ptimer_stop(s->timer);
    } else {
        s->start_ns = now;
        ptimer_run(s->timer, 0);
    }
    ptimer_transaction_commit(s->timer);
}

static const MemoryRegionOps rza1h_ostm_ops = {
    .read = rza1h_ostm_read,
    .write = rza1h_ostm_write,
    .valid.min_access_size = 1,
    .valid.max_access_size = 4,
    .endianness = DEVICE_LITTLE_ENDIAN,
};

static void rza1h_ostm_tick(void *opaque)
{
    RZA1HOstmState *s = RZA1H_OSTM(opaque);

    /* Real OSTM interrupts are edge events cleared via the GIC's own EOI
     * (already handled correctly by QEMU's real arm_gic device) -- there's
     * no separate "clear pending" register in this device to model. */
    qemu_irq_pulse(s->irq);
    if (s->ctl & OSTM_CTL_MD1) {
        /* free-running: the next match is one full wrap later (inside ptimer_tick's
         * transaction, so the new period takes effect for the next expiry) */
        ptimer_set_limit(s->timer, OSTM_FREERUN_WRAP, 1);
    }
}

static void rza1h_ostm_reset(DeviceState *dev)
{
    RZA1HOstmState *s = RZA1H_OSTM(dev);

    s->cmp = 0;
    s->ctl = 0;
    s->enabled = false;
    s->elapsed_ns = 0;
    s->stopped_cnt = UINT32_MAX;
    s->start_ns = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);
    ptimer_transaction_begin(s->timer);
    ptimer_stop(s->timer);
    ptimer_set_limit(s->timer, 0, 1);
    ptimer_transaction_commit(s->timer);
}

static void rza1h_ostm_init(Object *obj)
{
    SysBusDevice *sbd = SYS_BUS_DEVICE(obj);
    RZA1HOstmState *s = RZA1H_OSTM(obj);

    memory_region_init_io(&s->iomem, obj, &rza1h_ostm_ops, s,
                          TYPE_RZA1H_OSTM, 0x24);
    sysbus_init_mmio(sbd, &s->iomem);
    sysbus_init_irq(sbd, &s->irq);
    qdev_init_gpio_in_named(DEVICE(obj), rza1h_ostm_clock_stop, "clock-stop", 1);
}

static void rza1h_ostm_realize(DeviceState *dev, Error **errp)
{
    RZA1HOstmState *s = RZA1H_OSTM(dev);

    s->timer = ptimer_init(rza1h_ostm_tick, s,
                           PTIMER_POLICY_WRAP_AFTER_ONE_PERIOD |
                           PTIMER_POLICY_CONTINUOUS_TRIGGER |
                           PTIMER_POLICY_NO_IMMEDIATE_RELOAD);
    ptimer_transaction_begin(s->timer);
    ptimer_set_freq(s->timer, OSTM_FREQ_HZ);
    ptimer_transaction_commit(s->timer);
}

static void rza1h_ostm_class_init(ObjectClass *oc, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(oc);

    dc->realize = rza1h_ostm_realize;
    device_class_set_legacy_reset(dc, rza1h_ostm_reset);
}

static const TypeInfo rza1h_ostm_info = {
    .name          = TYPE_RZA1H_OSTM,
    .parent        = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(RZA1HOstmState),
    .instance_init = rza1h_ostm_init,
    .class_init    = rza1h_ostm_class_init,
};

static void rza1h_ostm_register_types(void)
{
    type_register_static(&rza1h_ostm_info);
}

type_init(rza1h_ostm_register_types)
