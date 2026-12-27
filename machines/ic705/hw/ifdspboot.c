/*
 * IC-705 IF DSP (IC202, ADSP-21478) boot handshake, as the main CPU sees it.
 *
 * 705E140 boots the IF DSP itself after the FPGA (0x2011d3e0, reached only with P1_7 high).
 * The DSP loads in SPI slave mode from the flash on RSPI4, the same wires the FPGA took its
 * bitstream from (hw/fpgacfg.c):
 *   - the CPU starts a flash READ (20 bytes at 0x2011d41c, the transfer left open), then
 *     raises P7_5, which releases the DSP;
 *   - it restarts RSPI4 with SPRIE and writes one dummy word. From then on the RSPI4 receive
 *     ISR (IRQ 283, 0x2011d378) clocks the flash out one 32-bit word per interrupt, 0x40000
 *     bytes in all, and the DSP takes the words off the data line. P7_6 is flow control:
 *     while it is low the ISR pauses and arms the P7_6 pin interrupt (IRQ 521, 0x2011d35c),
 *     which resumes the stream;
 *   - while the stream runs the CPU polls P7_7 (0x2011d514): it stops waiting when P7_7 is
 *     low, or when the stream has ended and 100 more ticks have passed. Then it stops RSPI4
 *     and frees its pins (0x2011d128) and waits for P7_7 high (0x2011d5a0), giving up after 20
 *     ticks of its 0x20380bce counter, about 2 s. The result is ignored either way.
 * So P7_7 reads high while the DSP's loader runs, low when the load is done, and high again
 * once the loaded program is up; P7_6 is "ready for boot data" during the load and, later,
 * the "reply waiting" line that hw/dspfpga.c drives.
 *
 * Why this model exists (2026-11-22, boot-speed work, notes/bring-up.md "Boot speed"): with
 * P7_7 low from the start the firmware skipped the stream, then sat out the whole 2 s
 * timeout on every boot, polling through a timer register: about 18 s of host time under
 * -icount shift=3. Now the firmware streams the image as it does on the radio and sees the
 * DSP come up when the stream ends.
 *
 * Behaviour: "run" (P7_5) low holds the DSP in reset: P7_6 released, P7_7 low. When it rises,
 * the load starts: P7_6 and P7_7 high, and every frame clocked on RSPI4 is counted. After
 * "boot-frames" frames (0x10001: the dummy word plus 0x40000 bytes in 32-bit words, what the
 * ISR sends) the load is done: LOADER_DONE_NS later (so the ISR still sees P7_6 high for the
 * last word and records the end of the stream) P7_6 and P7_7 go low, and APP_START_NS after
 * that P7_7 goes high. P7_6 is the OR of the ready line and dspfpga's "attn" (input
 * "attn-in"), since both are the same DSP pin. The P7_6 pin interrupt is not modelled: the
 * model never pauses the stream, so the firmware never needs it.
 *
 * The device is an SSI peripheral on RSPI4 with no chip select, like hw/fpgacfg.c: in slave
 * boot the DSP listens to the flash's data line whatever is selected.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include "hw/ssi/ssi.h"
#include "hw/core/irq.h"
#include "hw/core/qdev.h"
#include "hw/core/qdev-properties.h"
#include "qemu/module.h"
#include "qemu/timer.h"
#include "qom/object.h"

#include "rza1h_debug.h"

#define TYPE_IC705_IFDSPBOOT "ic705-ifdspboot"
OBJECT_DECLARE_SIMPLE_TYPE(IC705IfDspBootState, IC705_IFDSPBOOT)

#define LOADER_DONE_NS  (50 * SCALE_US)
#define APP_START_NS    (5 * SCALE_MS)

enum { BOOT_RESET, BOOT_LOADING, BOOT_LOADED, BOOT_RUNNING };

struct IC705IfDspBootState {
    SSIPeripheral parent_obj;
    qemu_irq flag6, flag7;      /* P7_6 ready/attention, P7_7 loader busy / running */
    QEMUTimer *timer;
    int state;
    bool run;                   /* P7_5: out of reset */
    bool attn_in;               /* dspfpga's reply-waiting level */
    uint32_t frames;
    uint32_t boot_frames;       /* property */
};

static void ifdspboot_update(IC705IfDspBootState *s)
{
    qemu_set_irq(s->flag6, s->state == BOOT_LOADING || s->attn_in);
    qemu_set_irq(s->flag7, s->state == BOOT_LOADING || s->state == BOOT_RUNNING);
}

/* LOADER_DONE_NS after the last word: the loader is done; APP_START_NS later: running. */
static void ifdspboot_timer(void *opaque)
{
    IC705IfDspBootState *s = opaque;

    if (s->state == BOOT_LOADING) {
        s->state = BOOT_LOADED;
        timer_mod(s->timer, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) + APP_START_NS);
        rza1h_debug("ifdspboot", "loaded after %u frames", s->frames);
    } else if (s->state == BOOT_LOADED) {
        s->state = BOOT_RUNNING;
        rza1h_debug("ifdspboot", "running");
    }
    ifdspboot_update(s);
}

static void ifdspboot_run(void *opaque, int n, int level)
{
    IC705IfDspBootState *s = opaque;

    if (!!level == s->run) {
        return;
    }
    s->run = level;
    s->state = s->run ? BOOT_LOADING : BOOT_RESET;
    s->frames = 0;
    timer_del(s->timer);
    rza1h_debug("ifdspboot", "P7_5 %s", s->run ? "high: boot starts" : "low: reset");
    ifdspboot_update(s);
}

static void ifdspboot_attn(void *opaque, int n, int level)
{
    IC705IfDspBootState *s = opaque;

    s->attn_in = level;
    ifdspboot_update(s);
}

static uint32_t ifdspboot_transfer(SSIPeripheral *dev, uint32_t mosi)
{
    IC705IfDspBootState *s = IC705_IFDSPBOOT(dev);

    if (s->state == BOOT_LOADING && ++s->frames == s->boot_frames) {
        timer_mod(s->timer, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) + LOADER_DONE_NS);
    }
    return 0;
}

static void ifdspboot_realize(SSIPeripheral *dev, Error **errp)
{
    IC705IfDspBootState *s = IC705_IFDSPBOOT(dev);

    qdev_init_gpio_in_named(DEVICE(dev), ifdspboot_run, "run", 1);
    qdev_init_gpio_in_named(DEVICE(dev), ifdspboot_attn, "attn-in", 1);
    qdev_init_gpio_out_named(DEVICE(dev), &s->flag6, "ready", 1);
    qdev_init_gpio_out_named(DEVICE(dev), &s->flag7, "flag", 1);
    s->timer = timer_new_ns(QEMU_CLOCK_VIRTUAL, ifdspboot_timer, s);
}

static void ifdspboot_reset(DeviceState *dev)
{
    IC705IfDspBootState *s = IC705_IFDSPBOOT(dev);

    s->run = false;
    s->state = BOOT_RESET;
    s->frames = 0;
    timer_del(s->timer);
    ifdspboot_update(s);
}

static const Property ifdspboot_props[] = {
    DEFINE_PROP_UINT32("boot-frames", IC705IfDspBootState, boot_frames, 0x10001),
};

static void ifdspboot_class_init(ObjectClass *oc, const void *data)
{
    SSIPeripheralClass *k = SSI_PERIPHERAL_CLASS(oc);
    DeviceClass *dc = DEVICE_CLASS(oc);

    k->realize = ifdspboot_realize;
    k->transfer = ifdspboot_transfer;
    k->cs_polarity = SSI_CS_NONE;
    device_class_set_legacy_reset(dc, ifdspboot_reset);
    device_class_set_props(dc, ifdspboot_props);
}

static const TypeInfo ifdspboot_info = {
    .name          = TYPE_IC705_IFDSPBOOT,
    .parent        = TYPE_SSI_PERIPHERAL,
    .instance_size = sizeof(IC705IfDspBootState),
    .class_init    = ifdspboot_class_init,
};

static void ifdspboot_register_types(void)
{
    type_register_static(&ifdspboot_info);
}

type_init(ifdspboot_register_types)
