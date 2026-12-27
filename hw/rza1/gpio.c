/*
 * RZ/A1H GPIO/port register block -- direct C port of
 * emu/peripherals/gpio.py. See that module's own docstring for the full
 * derivation (register offsets/roles from rza1.svd and direct
 * decompilation of real body.bin code; PSR/PMSR/PMCSR/PNOT semantics are a
 * structurally well-motivated inference, not independently confirmed --
 * same caveat carried over here unchanged).
 *
 * One wide MMIO claim covering the whole PORT_BASE/IBC_BASE cluster (well
 * over a hundred registers) with an internal address decode, exactly
 * mirroring the Python module's own `_by_addr` table -- see
 * `gpio_group_table[]` below for the same (prefix, offset, valid-port-
 * range) rows as gpio.py's `_PLAIN_16`/`_SET_CLEAR_32`/`_IBC_PLAIN_16`.
 *
 * What is outside the chip reaches it through qdev GPIO lines, set up by the machine
 * (2026-11-21, the SoC split -- before that this file hardcoded the IC-7300's pins, its
 * power key and its band-switch shift register, all of which mean something else on the
 * IC-9700 and IC-705):
 *   - "portN-in" inputs, 16 per port: an external driver's level on that pin, read back
 *     through PPR. A machine wires its board signals here (the IC-7300's RTTY demodulator
 *     drives port8-in 7, its power key port1-in 7).
 *   - "portN" outputs, 16 per port: the level the pin drives, signalled when it changes --
 *     the P bit while PM says output, high while PM says input (released, as an
 *     open-drain line with a pull-up reads; firmware that bit-bangs a bus that way, like
 *     the IC-705's touch controller and EEPROM, switches PM). A machine hangs its board
 *     logic here (the IC-7300's 74AHC595 band-switch chain on port 2).
 *   - "pin-idle-high" property: the inputs' level after reset, as port << 16 | mask entries
 *     for the pins pulled high on the board. Every other input reads 0 until something
 *     drives it -- the generic convention, wrong for any pin with a pull-up the firmware
 *     checks (a power-good detector, a ready line, an active-low key), so each machine
 *     lists its own.
 *   - "clock-pins"/"clock-hz": pins that carry a free-running external clock (the
 *     IC-7300's FPGA drives the SSIF word-select pins at the 96 kHz frame rate), as a
 *     square wave on the virtual clock computed at read time -- no timer.
 *   - "irq" inputs 0..7 and sysbus IRQs 0..7: the INTC's IRQ0..IRQ7 pins and their GIC
 *     lines (IDs 32..39), see the external-IRQ front-end below.
 *   - "standby-wake" output: high while any IRQRR flag is set; the SoC uses it to cancel
 *     software standby (rza1_soc.c).
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "hw/core/irq.h"
#include "hw/core/qdev-properties.h"
#include "hw/core/sysbus.h"
#include "qemu/module.h"
#include "qemu/timer.h"
#include "qom/object.h"

#include "rz_a1h.h"
#include "rza1h_debug.h"

OBJECT_DECLARE_SIMPLE_TYPE(RZA1HGpioState, RZA1H_GPIO)

#define NUM_PORTS 12 /* ports 0..11 */
#define NUM_PINS (NUM_PORTS * 16)
#define NUM_EXT_IRQ 8

typedef enum {
    G_NONE,
    G_P, G_PSR, G_PPR, G_PM, G_PMC, G_PFC, G_PFCE, G_PNOT, G_PMSR, G_PMCSR,
    G_PFCAE, G_SNCR, G_PIBC, G_PBDC, G_PIPC,
} RegGroup;

struct GpioGroupRow {
    RegGroup group;
    hwaddr base_offset;   /* relative to this device's own MMIO base (PORT_BASE) */
    int port_lo, port_hi; /* inclusive; SNCR uses lo=hi=-1 (no port index) */
};

/* Same rows as gpio.py's _PLAIN_16/_SET_CLEAR_32 (PORT_BASE-relative) and
 * _IBC_PLAIN_16 (IBC_BASE-relative, offset by RZA1H_GPIO_IBC_REL_OFFSET
 * here since this device covers both clusters in one MemoryRegion). */
static const struct GpioGroupRow gpio_group_table[] = {
    { G_P,     0x000, 1, 11 },
    { G_PSR,   0x100, 1, 11 },
    { G_PPR,   0x200, 0, 11 },
    { G_PM,    0x300, 1, 11 },
    { G_PMC,   0x400, 0, 11 },
    { G_PFC,   0x500, 1, 11 },
    { G_PFCE,  0x600, 1, 11 },
    { G_PNOT,  0x700, 1, 11 },
    { G_PMSR,  0x800, 1, 11 },
    { G_PMCSR, 0x900, 0, 11 },
    { G_PFCAE, 0xA00, 1, 11 },
    { G_SNCR,  0xC00, -1, -1 },
    { G_PIBC,  RZA1H_GPIO_IBC_REL_OFFSET + 0x000, 0, 11 },
    { G_PBDC,  RZA1H_GPIO_IBC_REL_OFFSET + 0x100, 1, 11 },
    { G_PIPC,  RZA1H_GPIO_IBC_REL_OFFSET + 0x200, 1, 11 },
};

struct RZA1HGpioState {
    SysBusDevice parent_obj;
    MemoryRegion iomem;

    uint16_t p[NUM_PORTS];         /* P: output data latch */
    uint16_t pm[NUM_PORTS];        /* PM: direction, reset all-input (0xffff) */
    uint16_t pmc[NUM_PORTS];       /* PMC: GPIO vs. alternate function */
    uint16_t pin_level[NUM_PORTS]; /* PPR: simulated real pin level, read-only */
    /* Fallback plain storage for every other register (PFC/PFCE/PFCAE/
     * PBDC/PIPC/SNCR) -- keyed by raw offset within this device, like
     * gpio.py's self._storage dict keyed by absolute address. */
    uint8_t storage[RZA1H_GPIO_SIZE];

    /* Board wiring, see the file comment. */
    uint16_t idle_high[NUM_PORTS];
    uint16_t clock_mask[NUM_PORTS];
    qemu_irq pin_out[NUM_PINS];
    uint16_t out_level[NUM_PORTS];  /* last level signalled on each port's "portN" lines */
    struct RZA1HGpioPort {          /* opaque for each port's "portN-in" handler */
        RZA1HGpioState *s;
        int port;
    } in_ref[NUM_PORTS];
    uint32_t num_idle_high;
    uint32_t *idle_high_prop;
    uint32_t num_clock_pins;
    uint32_t *clock_pins_prop;
    uint32_t clock_hz;

    /* INTC external-IRQ front-end (2026-09-20) -- a genuinely separate small register
     * block/MMIO region from the port registers above, see its own ops' plate comment. */
    MemoryRegion iomem_extirq;
    qemu_irq ext_irq[NUM_EXT_IRQ];
    qemu_irq standby_wake;         /* "standby-wake": high while any IRQRR flag is set */
    uint8_t ext_level;             /* last level on each "irq" input, 1 = idle high */
    uint16_t icr0, icr1;
    uint16_t irqrr;
};

/* --- INTC external-IRQ front-end (2026-09-20) ---
 * A small, separate register block for this real IC-7300 firmware's own external-IRQ
 * sense/pending logic (ICR1 sense-select, IRQRR pending/ack) -- confirmed via direct
 * decompile (pwrk_irq7_config_init/pwrk_irq7_isr, notes/ic7300-signal-chain.md's "PWRK
 * handler located" section) to sit at a DIFFERENT base (0xFCFEF800, derived directly
 * from the real pointer values those functions use) than the generic Renesas reference
 * package's own documented `INTC` struct base (0xE8201000 -- this project's already-
 * modeled GIC distributor's own base). A real, confirmed divergence from the generic
 * sample header, not a mistake -- this real firmware's own ICR1/IRQRR pointers land 2
 * bytes apart (0xFCFEF802/0xFCFEF804) exactly matching the reference struct's own
 * *field* layout, just at a different base address.
 *
 * Two lines modeled: IRQ7 (PWRK, GIC ID 39) and, added 2026-09-20, IRQ3 (GIC ID 35).
 * Live-checked `GICD_ICFGR2`: both IDs are left at the `arm_gic` default (level-triggered,
 * `0b00`) -- real firmware never touches them -- so this front-end must itself hold the
 * GIC-facing line asserted (a real, software-clearable latch, exactly like `riic.c`'s
 * `SR2`/`mtu2.c`'s `TSR`) rather than pulse it, matching the standard Renesas architecture
 * where the chip-specific IRQ front-end does its own edge detection and presents a plain
 * level to the downstream ARM-architected distributor, cleared by writing 0 to the
 * front-end's own pending-flag bit.
 *
 * **CORRECTED, same day, after a fresh-eyes review caught a real bit-arithmetic error**: the
 * `ICR1` value both `pwrk_irq7_config_init` and IRQ3's own config function (`FUN_20010ea8`)
 * program is bit-`N`0S=1/bit-`N`1S=0 (bit14=1/bit15=0 for IRQ7, bit6=1/bit7=0 for IRQ3) --
 * with `IRQnS0` as the LSB of the 2-bit sense field, that value is binary `01`, not `10` as
 * first (wrongly) read here. Cross-checked directly against the vendored Renesas reference
 * driver already in this repo (`scratch/r01an5093ej0170-rza1-swpkg/.../r_switch_driver.c`),
 * which sets the *identical* bit for its own `IRQ3`/`IRQ5` with an explicit comment: `// IRQ3
 * config = '01' = Falling Edge`. **Both lines are falling-edge, not rising-edge** -- since
 * PWRK is active-low, `IRQ7` genuinely fires on the *press* (high-to-low), not the release.
 * This also means `pwrk_irq7_isr` is not purely a "release/re-press detector" as first
 * described -- it is the *only* place `press_active` (the flag whose value at
 * `power_state_pwrk_wait_and_bringup`'s own finalize check decides whether bring-up
 * completes) is set based on hold duration: if `P1_7` is still low for the ISR's own full
 * ~90ms debounce window (it enters on the press, so this is testing a held press, not a
 * bounce), `press_active` is cleared to 0 -- an entirely ordinary "hold the power key long
 * enough" completion path, independent of `civ_state`/`IRQ3` entirely. See
 * machines/ic7300/README.md's PWRK Status sections for the full correction and re-test.
 *
 * IRQ3's own real handler (`FUN_20186a58`, confirmed via its real `register_event_handler`-
 * equivalent call site) is the gate `power_state_pwrk_wait_and_bringup`'s own CI-V/SCIF1
 * servicing sub-loop needs (`civ_state` from `2` to `3`) -- a real, separate CI-V privilege-
 * tier mechanism, not part of the ordinary power-on completion path above. The real pin is
 * now CONFIRMED, not just the most likely of several candidates: `FUN_20010ea8` (IRQ3's own
 * config function, structurally identical to `pwrk_irq7_config_init`) does the same 6-
 * register port-mux septet write, at the identical `0xFCFE7100` (PBDC) base, at port 7's own
 * offset (`+0x1c`), bit `0x800` (bit 11) -- **`P7_11`**, matching `notes/
 * ic7300-signal-chain.md`'s `CRXD`/`CBSY` label exactly, and called from
 * `power_state_dispatch` (`0x2002b29c`) itself, before either boot branch splits off.
 *
 * 2026-11-21 (SoC split): all eight lines, IRQ0..IRQ7, are now modelled the same way, each
 * driven through the "irq" GPIO input of the same number; which board signal drives which
 * IRQ pin is the machine's wiring (the IC-7300's PWRK on IRQ7 and CBSY on IRQ3, above; the
 * IC-9700's power key is on another).
 *
 * Sense (2026-11-21): ICR1 holds two bits per line -- 00 low level, 01 falling edge, 10
 * rising edge, 11 both edges (RZ/A1H manual, INTC ICR1). Until the IC-7610 this model
 * ignored them and fired every line on a falling edge, which is what both traced IC-7300
 * configurations program. The 7610 parks in software standby with its power key's IRQ5 set
 * to LOW LEVEL, and its key could be held before the line was armed, so no edge ever came
 * and the radio never woke. A low-level line now keeps its IRQRR flag set while the pin is
 * low: clearing it with the pin still low sets it again, as on the part. The GIC line
 * follows the IRQRR flag in every mode. */
#define INTC_EXT_ICR0  0x0
#define INTC_EXT_ICR1  0x2
#define INTC_EXT_IRQRR 0x4

static unsigned ext_irq_sense(RZA1HGpioState *s, int n)
{
    return (s->icr1 >> (2 * n)) & 3;
}

/* Re-latch every low-level line whose pin is low, then make each GIC line follow its IRQRR
 * flag. Called after anything that can change either: a pin level, ICR1, an IRQRR write. */
static void rza1h_gpio_ext_irq_update(RZA1HGpioState *s)
{
    for (int n = 0; n < NUM_EXT_IRQ; n++) {
        if (ext_irq_sense(s, n) == 0 && !(s->ext_level & (1 << n))) {
            s->irqrr |= 1 << n;
        }
        qemu_set_irq(s->ext_irq[n], (s->irqrr >> n) & 1);
    }
    /* A pending IRQn also cancels software standby, whether or not the GIC has that ID
     * enabled -- held for as long as any IRQRR flag is set, so every standby entry while
     * it is pending wakes again (the SoC decides, rza1_soc_standby_wake). */
    qemu_set_irq(s->standby_wake, s->irqrr != 0);
}

static uint64_t rza1h_gpio_extirq_read(void *opaque, hwaddr offset, unsigned size)
{
    RZA1HGpioState *s = RZA1H_GPIO(opaque);

    switch (offset) {
    case INTC_EXT_ICR0: return s->icr0;
    case INTC_EXT_ICR1: return s->icr1;
    case INTC_EXT_IRQRR: return s->irqrr;
    default: return 0;
    }
}

static void rza1h_gpio_extirq_write(void *opaque, hwaddr offset, uint64_t value,
                                    unsigned size)
{
    RZA1HGpioState *s = RZA1H_GPIO(opaque);

    switch (offset) {
    case INTC_EXT_ICR0: s->icr0 = value; break;
    case INTC_EXT_ICR1:
        s->icr1 = value;
        rza1h_debug("extirq", "ICR1=%04x", s->icr1);
        rza1h_gpio_ext_irq_update(s);
        break;
    case INTC_EXT_IRQRR: {
        /* Real hardware: write 0 to a bit clears that flag, write 1 is a no-op -- same
         * AND-style convention already established for riic.c's SR2/mtu2.c's TSR. */
        uint8_t before = s->irqrr;

        s->irqrr &= value;
        rza1h_gpio_ext_irq_update(s);
        rza1h_debug("extirq", "IRQRR write %02x: %02x -> %02x (pins %02x)", (unsigned)value,
                    before, s->irqrr, s->ext_level);
        break;
    }
    default: break;
    }
}

static const MemoryRegionOps rza1h_gpio_extirq_ops = {
    .read = rza1h_gpio_extirq_read,
    .write = rza1h_gpio_extirq_write,
    .valid.min_access_size = 1,
    .valid.max_access_size = 4,
    .endianness = DEVICE_LITTLE_ENDIAN,
};

static uint64_t load_le(const uint8_t *p, unsigned size)
{
    uint64_t v = 0;
    for (unsigned i = 0; i < size; i++) {
        v |= (uint64_t)p[i] << (8 * i);
    }
    return v;
}

static void store_le(uint8_t *p, unsigned size, uint64_t value)
{
    for (unsigned i = 0; i < size; i++) {
        p[i] = (value >> (8 * i)) & 0xff;
    }
}

static bool gpio_decode(hwaddr offset, RegGroup *group, int *port)
{
    for (size_t i = 0; i < ARRAY_SIZE(gpio_group_table); i++) {
        const struct GpioGroupRow *row = &gpio_group_table[i];

        if (row->port_lo < 0) { /* SNCR: single register, no port index */
            if (offset == row->base_offset) {
                *group = row->group;
                *port = -1;
                return true;
            }
            continue;
        }
        if (offset < row->base_offset) {
            continue;
        }
        hwaddr rel = offset - row->base_offset;
        if (rel % 4 != 0) {
            continue;
        }
        int n = rel / 4;
        if (n >= row->port_lo && n <= row->port_hi) {
            *group = row->group;
            *port = n;
            return true;
        }
    }
    *group = G_NONE;
    return false;
}

/* External clock inputs (2026-09-24, audio link, notes/dsp-protocol.md; a property since the
 * 2026-11-21 SoC split). The IC-7300's SSIF bring-up (FUN_200605fc) counts 10 edges on each
 * word-select pin (P2_9 = SSIWS0, P3_5 = SSIF1's WS, driven by the FPGA's 96 kHz I2S frame
 * clock) under a 1 ms timeout and only enables its audio pumps if they arrive. A square wave
 * on the virtual clock, computed when PPR is read: a timer toggling a pin at 192 kHz would
 * cost a host wakeup per edge for something nothing else reads. */
static uint16_t gpio_clock_pins(RZA1HGpioState *s, int port)
{
    if (!s->clock_mask[port] || !s->clock_hz) {
        return 0;
    }
    return (qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) * 2 * s->clock_hz /
            NANOSECONDS_PER_SECOND) & 1 ? s->clock_mask[port] : 0;
}

static uint64_t rza1h_gpio_read(void *opaque, hwaddr offset, unsigned size)
{
    RZA1HGpioState *s = RZA1H_GPIO(opaque);
    RegGroup group;
    int port;

    if (!gpio_decode(offset, &group, &port)) {
        return 0; /* unassigned register within this block's claimed range */
    }

    switch (group) {
    case G_P:
        return s->p[port];
    case G_PPR:
        return s->pin_level[port] | gpio_clock_pins(s, port);
    case G_PM:
        return s->pm[port];
    case G_PMC:
        return s->pmc[port];
    /* Set/clear registers: reading back isn't independently confirmed to
     * mean anything in particular, so mirror the underlying target
     * register, same as gpio.py's _read_named(). */
    case G_PSR:
        return s->p[port];
    case G_PMSR:
        return s->pm[port];
    case G_PMCSR:
        return s->pmc[port];
    default:
        return load_le(&s->storage[offset], size);
    }
}


/* Signal every pin whose driven level changed on its "portN" line, lowest bit first (a
 * board shift register relies on that: data before clock when one write moves both). A pin
 * PM leaves as an input is released, and reads high (see the file comment). */
static void gpio_out_update(RZA1HGpioState *s, int port)
{
    uint16_t level = s->p[port] | s->pm[port];
    uint16_t changed = level ^ s->out_level[port];

    s->out_level[port] = level;
    while (changed) {
        int bit = ctz32(changed);

        qemu_set_irq(s->pin_out[port * 16 + bit], (level >> bit) & 1);
        changed &= changed - 1;
    }
}

static void rza1h_gpio_write(void *opaque, hwaddr offset, uint64_t value,
                             unsigned size)
{
    RZA1HGpioState *s = RZA1H_GPIO(opaque);
    RegGroup group;
    int port;
    uint16_t set_bits, clear_bits;

    if (!gpio_decode(offset, &group, &port)) {
        return;
    }
    if (port >= 0 && (group == G_P || group == G_PSR || group == G_PNOT)) {
        char tag[16];

        snprintf(tag, sizeof(tag), "gpio%d", port);
        if (rza1h_debug_enabled(tag)) {
            rza1h_debug(tag, "P%d %s <- %08x (P%d was %04x)", port,
                        group == G_P ? "P" : group == G_PSR ? "PSR" : "PNOT",
                        (uint32_t)value, port, s->p[port]);
        }
    }

    switch (group) {
    case G_P:
        s->p[port] = value & 0xffff;
        break;
    case G_PPR:
        break; /* read-only real pin level; ignore writes */
    case G_PM:
        s->pm[port] = value & 0xffff;
        break;
    case G_PMC:
        s->pmc[port] = value & 0xffff;
        break;
    case G_PNOT:
        s->p[port] ^= value & 0xffff;
        break;
    /* Masked set/clear: lower 16 bits = bits to set, upper 16 = bits to
     * clear -- see this file's own module docstring / gpio.py's for the
     * "not independently confirmed" caveat on this inference. */
    case G_PSR:
        /* High half = per-bit write enable, low half = data (2026-09-23
         * correction: the old "low = set, high = clear" reading turned
         * the firmware's "drive bit n high" (E=D=1<<n) into a no-op). */
        clear_bits = (value >> 16) & 0xffff;
        set_bits = value & clear_bits;
        s->p[port] = (s->p[port] & ~clear_bits) | set_bits;
        break;
    case G_PMSR:
        /* High half = per-bit write enable, low half = data (2026-09-23
         * correction: the old "low = set, high = clear" reading turned
         * the firmware's "drive bit n high" (E=D=1<<n) into a no-op). */
        clear_bits = (value >> 16) & 0xffff;
        set_bits = value & clear_bits;
        s->pm[port] = (s->pm[port] & ~clear_bits) | set_bits;
        break;
    case G_PMCSR:
        /* High half = per-bit write enable, low half = data (2026-09-23
         * correction: the old "low = set, high = clear" reading turned
         * the firmware's "drive bit n high" (E=D=1<<n) into a no-op). */
        clear_bits = (value >> 16) & 0xffff;
        set_bits = value & clear_bits;
        s->pmc[port] = (s->pmc[port] & ~clear_bits) | set_bits;
        break;
    default:
        store_le(&s->storage[offset], size, value);
        break;
    }
    if (port >= 0) {
        gpio_out_update(s, port);
    }
}

static const MemoryRegionOps rza1h_gpio_ops = {
    .read = rza1h_gpio_read,
    .write = rza1h_gpio_write,
    .valid.min_access_size = 1,
    .valid.max_access_size = 4,
    .endianness = DEVICE_LITTLE_ENDIAN,
};

static void rza1h_gpio_reset(DeviceState *dev)
{
    RZA1HGpioState *s = RZA1H_GPIO(dev);

    memset(s->p, 0, sizeof(s->p));
    for (int i = 0; i < NUM_PORTS; i++) {
        s->pm[i] = 0xffff; /* reset: all input */
    }
    memset(s->pmc, 0, sizeof(s->pmc));
    memset(s->storage, 0, sizeof(s->storage));
    /* Every pin an input, so released: the "portN" lines' level, not signalled here. */
    memset(s->out_level, 0xff, sizeof(s->out_level));

    /* Board pull-ups: the machine's "pin-idle-high" list (see the file comment). */
    memcpy(s->pin_level, s->idle_high, sizeof(s->pin_level));

    s->icr0 = s->icr1 = 0;
    s->irqrr = 0;
    s->ext_level = 0xff;
    for (int n = 0; n < NUM_EXT_IRQ; n++) {
        qemu_irq_lower(s->ext_irq[n]);
    }
}

/* An external driver on a pin (see the file comment). Levels persist only until the next
 * reset, which puts every pin back to the board's idle level -- the same as before the SoC
 * split, when the IC-7300's power key lived here as a property. */
static void rza1h_gpio_set_pin(void *opaque, int n, int level)
{
    struct RZA1HGpioPort *ref = opaque;
    uint16_t mask = 1 << n;

    if (level) {
        ref->s->pin_level[ref->port] |= mask;
    } else {
        ref->s->pin_level[ref->port] &= ~mask;
    }
}

/* An IRQn pin (see the external-IRQ front-end's comment): an edge matching ICR1's sense
 * latches IRQRR bit n, a low level holds it, and GIC line 32 + n follows the flag. */
static void rza1h_gpio_set_ext_irq(void *opaque, int n, int level)
{
    RZA1HGpioState *s = RZA1H_GPIO(opaque);
    bool was_high = s->ext_level & (1 << n);
    unsigned sense = ext_irq_sense(s, n);

    if (level) {
        s->ext_level |= 1 << n;
    } else {
        s->ext_level &= ~(1 << n);
    }
    if ((sense == 1 && was_high && !level) || (sense == 2 && !was_high && level) ||
        (sense == 3 && was_high != !!level)) {
        s->irqrr |= 1 << n;
    }
    rza1h_gpio_ext_irq_update(s);
    rza1h_debug("extirq", "IRQ%d pin %s (sense %u): IRQRR %02x", n, level ? "high" : "low",
                sense, s->irqrr);
}

static void rza1h_gpio_realize(DeviceState *dev, Error **errp)
{
    RZA1HGpioState *s = RZA1H_GPIO(dev);
    uint32_t i;

    memset(s->idle_high, 0, sizeof(s->idle_high));
    for (i = 0; i < s->num_idle_high; i++) {
        uint32_t port = s->idle_high_prop[i] >> 16;

        if (port >= NUM_PORTS) {
            error_setg(errp, "pin-idle-high[%u]: no port %u", i, port);
            return;
        }
        s->idle_high[port] |= s->idle_high_prop[i] & 0xffff;
    }
    memset(s->clock_mask, 0, sizeof(s->clock_mask));
    for (i = 0; i < s->num_clock_pins; i++) {
        uint32_t port = s->clock_pins_prop[i] >> 16;

        if (port >= NUM_PORTS) {
            error_setg(errp, "clock-pins[%u]: no port %u", i, port);
            return;
        }
        s->clock_mask[port] |= s->clock_pins_prop[i] & 0xffff;
    }
}

static void rza1h_gpio_init(Object *obj)
{
    SysBusDevice *sbd = SYS_BUS_DEVICE(obj);
    RZA1HGpioState *s = RZA1H_GPIO(obj);

    memory_region_init_io(&s->iomem, obj, &rza1h_gpio_ops, s,
                          TYPE_RZA1H_GPIO, RZA1H_GPIO_SIZE);
    sysbus_init_mmio(sbd, &s->iomem);

    memory_region_init_io(&s->iomem_extirq, obj, &rza1h_gpio_extirq_ops, s,
                          TYPE_RZA1H_GPIO ".extirq", RZA1H_INTC_EXT_SIZE);
    sysbus_init_mmio(sbd, &s->iomem_extirq);
    for (int n = 0; n < NUM_EXT_IRQ; n++) {
        sysbus_init_irq(sbd, &s->ext_irq[n]);
    }
    qdev_init_gpio_in_named(DEVICE(obj), rza1h_gpio_set_ext_irq, "irq", NUM_EXT_IRQ);
    qdev_init_gpio_out_named(DEVICE(obj), &s->standby_wake, "standby-wake", 1);
    for (int port = 0; port < NUM_PORTS; port++) {
        g_autofree char *out = g_strdup_printf("port%d", port);
        g_autofree char *in = g_strdup_printf("port%d-in", port);

        s->in_ref[port].s = s;
        s->in_ref[port].port = port;
        qdev_init_gpio_in_named_with_opaque(DEVICE(obj), rza1h_gpio_set_pin, &s->in_ref[port],
                                            in, 16);
        qdev_init_gpio_out_named(DEVICE(obj), &s->pin_out[port * 16], out, 16);
    }
}

static void rza1h_gpio_finalize(Object *obj)
{
    RZA1HGpioState *s = RZA1H_GPIO(obj);

    g_free(s->idle_high_prop);
    g_free(s->clock_pins_prop);
}

static const Property rza1h_gpio_properties[] = {
    DEFINE_PROP_ARRAY("pin-idle-high", RZA1HGpioState, num_idle_high, idle_high_prop,
                      qdev_prop_uint32, uint32_t),
    DEFINE_PROP_ARRAY("clock-pins", RZA1HGpioState, num_clock_pins, clock_pins_prop,
                      qdev_prop_uint32, uint32_t),
    DEFINE_PROP_UINT32("clock-hz", RZA1HGpioState, clock_hz, 0),
};

static void rza1h_gpio_class_init(ObjectClass *oc, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(oc);

    dc->realize = rza1h_gpio_realize;
    device_class_set_legacy_reset(dc, rza1h_gpio_reset);
    device_class_set_props(dc, rza1h_gpio_properties);
}

static const TypeInfo rza1h_gpio_info = {
    .name          = TYPE_RZA1H_GPIO,
    .parent        = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(RZA1HGpioState),
    .instance_init = rza1h_gpio_init,
    .instance_finalize = rza1h_gpio_finalize,
    .class_init    = rza1h_gpio_class_init,
};

static void rza1h_gpio_register_types(void)
{
    type_register_static(&rza1h_gpio_info);
}

type_init(rza1h_gpio_register_types)
