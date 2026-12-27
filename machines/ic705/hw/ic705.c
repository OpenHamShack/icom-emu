/*
 * Icom IC-705 machine ("icom-ic705"): the RZ/A1H SoC (hw/rza1/rza1_soc.c) plus the 705's
 * board, booting the official 705E140 flash image built by tools/build_flash.py.
 *
 * Board facts come from the IC-705 service manual (via BI1BIF's HARDWARE.md, and the
 * schematic pages themselves) and from booting 705E140; notes/bring-up.md records each one
 * with its evidence and the boot gate it cleared. What lives here:
 *   - Flash: IS25LP128 (16 MiB, JEDEC 9D 60 18) on SPIBSC0.
 *   - I2C: two GT24C1024 settings EEPROMs on RIIC0 (four 64 KiB AT24C halves, 0x50-0x53, since
 *     A16 rides in the device address); the BQ25703A charger (0x6B), MAX14656 USB charger
 *     detection (0x35) and RX8130CE RTC (0x32) on RIIC1.
 *   - Touch: a TSC2046-style controller bit-banged on port 3 (P3_4 DCLK, P3_5 DIN, P3_6 DOUT,
 *     P3_10 CS, P3_11 BUSY, P3_12 PENIRQ; nets TW* on MAIN 6/8). QOM: /machine/touch x, y,
 *     pressed.
 *   - Pins: P7_11 (main) and P7_9 SCACK (sub CPU) are the SCIF3 link's request/acknowledge
 *     handshake, driven by hw/subcpu.c. P8_7 is PWRK, the power key, active low.
 *   - Power: the CPU is powered whenever a battery is in; "off" is deep standby, ended by the
 *     power key, and PWRDS (P10_3) is the POWER LED (see "PWRDS" below). The loader and board code
 *     read DSFR (0xFCFF1808) to learn why the chip woke and power back down when no wake cause
 *     is recorded (0x2007bbac decodes it bit by bit). The SoC's deep standby block is plain
 *     storage, so the board seeds DSFR = 0x8400 at power-on -- the power-key pin (bit 10, the
 *     bit BI1BIF found changes the path) plus IOKEEP (bit 15) -- and holds PWRK pressed,
 *     releasing it after "pwrk-hold-ms" (1 s). Without both the firmware boot-loops through a
 *     watchdog reset. At run time "power-press" N presses the key for N ms of guest time: a
 *     long press switches the radio off, and a press while it is off switches it on again.
 *   - Knobs: PBT, AF/RF-SQL and MULTI are quadrature encoders on port 8 ("knob-pbt",
 *     "knob-af", "knob-multi"; see "Rotary encoders" below). MAIN DIAL is MTU2 ch1 ("dial").
 *   - The sub CPU (STM32L051 on SCIF3) is hw/subcpu.c, the SCIF3 peer, at /machine/subcpu.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "qapi/visitor.h"
#include "qemu/error-report.h"
#include "qemu/timer.h"
#include "system/runstate.h"
#include "system/system.h"
#include "hw/core/cpu.h"
#include "hw/core/boards.h"
#include "hw/core/irq.h"
#include "hw/core/loader.h"
#include "hw/core/qdev.h"
#include "hw/core/qdev-properties.h"
#include "hw/core/qdev-properties-system.h"
#include "chardev/char.h"
#include "hw/core/sysbus.h"
#include "hw/arm/machines-qom.h"
#include "hw/i2c/i2c.h"
#include "hw/nvram/eeprom_at24c.h"
#include "hw/ssi/ssi.h"
#include "audio.h"
#include "ic705_fpctl.h"
#include "system/blockdev.h"
#include "system/block-backend.h"
#include "qemu/units.h"
#include "qobject/qlist.h"
#include "qobject/qdict.h"
#include "system/address-spaces.h"
#include "system/reset.h"
#include "target/arm/cpu-qom.h"

#include "rza1_soc.h"
#include "rza1h_debug.h"

#define TYPE_IC705_MACHINE MACHINE_TYPE_NAME("icom-ic705")
OBJECT_DECLARE_SIMPLE_TYPE(IC705MachineState, IC705_MACHINE)

/* One of the three front-panel quadrature encoders on port 8; see "Rotary encoders" below. */
typedef struct IC705Knob {
    qemu_irq a, b;
    QEMUTimer *timer;
    int64_t pending;            /* edges still to generate, signed: > 0 turns up */
    int64_t total;              /* counts requested so far, signed */
    uint8_t phase;              /* index into ic705_knob_gray */
} IC705Knob;

#define IC705_NUM_KNOBS 3

struct IC705MachineState {
    MachineState parent_obj;
    RZA1SocState *soc;
    DeviceState *touch;
    DeviceState *subcpu;
    DeviceState *bt;
    DeviceState *btmodule;
    Object *audio;
    bool pwrk_pressed;
    uint32_t pwrk_hold_ms;      /* power-on hold of the power key, then released */
    bool ptt;
    bool key;
    int64_t dial;               /* MAIN DIAL counts applied so far */
    qemu_irq pwrk_pin;
    QEMUTimer *pwrk_timer;      /* re-applies PWRK after reset, and timed releases */
    int64_t pwrk_release_ns;    /* virtual time to release a timed press; 0 = none */
    bool powered;               /* past the power-on reset */
    bool pwrk_wake;             /* the pending reset is a PWRK wake from deep standby */
    bool usb_cable;             /* "usb-cable": a USB cable in, VBUS (P3_9) low */
    uint8_t usb_port;           /* "usb-port": MAX14656 CHGTYP, 0 = disconnected */
    bool dc_power;              /* "dc-power": the DC jack in use, DCIN (P7_8) low */
    char *eeprom_file;          /* "eeprom": 256 KiB file behind the settings EEPROMs */
    IC705Knob knob[IC705_NUM_KNOBS];
};

#define PORT_MASK(port, mask) ((uint32_t)(port) << 16 | (mask))

static const uint32_t ic705_ssif_ws_pins[] = { PORT_MASK(2, 0x200) };    /* P2_9 SSIWS0 */

static const uint32_t ic705_pins_idle_high[] = {
    PORT_MASK(7, 1 << 9),       /* P7_9 SCACK idles high; hw/subcpu.c drives it from then on */
    /* P1_7 sits on a pulled-up I2C data line (service manual, beside an EEPROM's SDA). The
     * firmware reads PPR1 bit 7 at 0x2007b2f0, and only when it is high does it bring the radio
     * side up: FPGA configuration (0x2011d1d4), releasing the DV DSP and asking its version
     * (0x2011d328, 0x201fb8e8), then 0x2011d3e0. Low skips all of it, and the DV DSP version is
     * never asked for. */
    PORT_MASK(1, 1 << 7),
    /* P1_6 TCON and P4_13 EKEY, both pulled up: the external antenna tuner's control/start
     * and Key lines from the [TUNER] jack, buffered through IC161 (SN74LVC3G04); the service
     * manual's jack table gives "Start / Key: External antenna tuner control signal".
     * 0x2010b3dc and 0x2010ba2c run the tuner keying sequence from them, not CW. EKEY is not
     * the [KEY] jack: that jack's DOT and DASH are ADC E/F ("key" below). MICPTT is P5_5. */
    PORT_MASK(1, 1 << 6),
    PORT_MASK(1, 3),            /* P1_0 SCL, P1_1 SDA: the EEPROM bus, bit-banged too */
    PORT_MASK(4, 1 << 13),
    /* P3_12 TWPIRQ, the touch controller's open-drain pen interrupt, pulled up. gpio's reset
     * runs after hw/tsc2046.c's, so without this the pin started low, reading "pen down". */
    PORT_MASK(3, 1 << 12),
    /* P2_3 nSTATUS: high on an unconfigured, powered FPGA. gpio reset re-applies this after
     * hw/fpgacfg.c's own reset, which is why it is listed here as well as driven there. */
    PORT_MASK(2, 1 << 3),
    /* The three rotary encoders' A/B pins (P8_0/1 PBT, P8_8/9 AF/RF-SQL, P8_10/11 MULTI),
     * resting at a detent with both contacts open, so pulled up. MULTI's decoder (0x2008e13c)
     * counts only from that both-high rest; with its pins low it never left the "both
     * closed" branch and MULTI could not move. */
    PORT_MASK(8, 0x0f03),
    /* The three wake sources besides PWRK that the power-off code checks (0x20078198), all
     * active low, at rest with nothing plugged in: P7_8 DCIN (DC jack), P5_9 BTDET (Bluetooth
     * module detect per the service manual's CPU sheet, PDF p45; first taken here for the
     * MAX14656's USB_INT, which is P5_10). Why the firmware wakes on it is open. Low, they made the radio believe it had a charger to look
     * after, so it never slept and kept resetting every 4.1 s once switched off. P3_9 (VBUS)
     * and P7_8 (DCIN) are added in ic705_init unless "usb-cable" or "dc-power" is set. */
    PORT_MASK(5, 1 << 9),
    /* P8_7 PWRK is deliberately absent: its reset level is low, the key held, which is how
     * the radio is switched on. gpio's own reset re-applies these idle levels after board
     * reset handlers run, so holding the key from a reset handler does not stick. */
};

#define IC705_DSFR      (RZA1H_CPG_DEEP_STANDBY_BASE + 8)
#define IC705_DSFR_WAKE 0x8400  /* IOKEEP | power-key pin */
/* The power-on press, as on the radio ("hold POWER for 1 second"). 1000 ms boots; the loader
 * only needs the key held until it latches PWRDS (P10_3). */
#define IC705_PWRK_HOLD_MS 1000

static void ic705_set_pin_list(DeviceState *dev, const char *prop, const uint32_t *v, int n)
{
    QList *list = qlist_new();

    for (int i = 0; i < n; i++) {
        qlist_append_int(list, v[i]);
    }
    qdev_prop_set_array(dev, prop, list);
}

/*
 * Rotary encoders: PBT, AF/RF-SQL and MULTI are two-contact quadrature encoders on port 8,
 * sampled together from PPR8 (0xFCFE3220) by 0x2008e2f0. That runs from the MTU2 ch4 tick
 * ISR (0x20005c48, TGI4A) on every other tick, which under -icount measured KNOB_SAMPLE_NS
 * apart. The counts land in bytes 0x2038046c-e and are copied to K[16..18] (K = 0x203e1f1b)
 * by 0x2008d43c.
 *
 * Two decoders, two count rates:
 *   - PBT (P8_0 A, P8_1 B) and AF/RF-SQL (P8_8 A, P8_9 B), 0x2008e200: from a state with
 *     A == B, the pin that moves first sets a direction flag, and the other pin's move then
 *     counts: A first counts up, B first down. One count per two edges.
 *   - MULTI (P8_10 A, P8_11 B), 0x2008e13c, with the levels inverted: it latches which pin
 *     went low first, waits for both low, and counts when the first one rises again. One
 *     count per full cycle, four edges, and only from rest with both pins high.
 * "Up" is the count increasing; that is what the front-panel self-test (0x20019824) calls
 * turning the knob up. Both decoders count up on the same Gray order, A leading:
 * (A,B) = 11 -> 01 -> 00 -> 10 -> 11, which is ic705_knob_gray.
 *
 * A write to "knob-pbt", "knob-af" or "knob-multi" queues that many counts (signed), and a
 * timer walks the pins one edge per KNOB_EDGE_NS, slow enough that the sampler sees every
 * state at least ten times: a state it misses is a skipped transition, which the PBT/AF decoder
 * reads as both pins moving at once and drops. Reads give the counts requested so far.
 */
#define KNOB_SAMPLE_NS  (500 * SCALE_US) /* TCR4 = 0: 8000 / 32 MHz, every other IRQ */
#define KNOB_EDGE_NS    (5 * SCALE_MS)
#define KNOB_MAX_STEPS  1000

static const struct {
    const char *prop;
    const char *desc;
    uint8_t pin_a, pin_b;       /* port 8 */
    uint8_t edges_per_count;
} ic705_knob_info[IC705_NUM_KNOBS] = {
    { "knob-pbt",   "Turn PBT by N counts (signed); reads the total",       0,  1,  2 },
    { "knob-af",    "Turn AF/RF-SQL by N counts (signed); reads the total", 8,  9,  2 },
    { "knob-multi", "Turn MULTI by N counts (signed); reads the total",     10, 11, 4 },
};

static const uint8_t ic705_knob_gray[4] = { 3, 1, 0, 2 };   /* A << 1 | B, A leading */

static void ic705_knob_drive(IC705Knob *k)
{
    uint8_t ab = ic705_knob_gray[k->phase];

    qemu_set_irq(k->a, ab >> 1);
    qemu_set_irq(k->b, ab & 1);
}

static void ic705_knob_timer(void *opaque)
{
    IC705Knob *k = opaque;

    if (!k->pending) {
        return;
    }
    if (k->pending > 0) {
        k->phase = (k->phase + 1) & 3;
        k->pending--;
    } else {
        k->phase = (k->phase - 1) & 3;
        k->pending++;
    }
    ic705_knob_drive(k);
    if (k->pending) {
        timer_mod(k->timer, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) + KNOB_EDGE_NS);
    }
}

static void ic705_get_knob(Object *obj, Visitor *v, const char *name, void *opaque,
                           Error **errp)
{
    IC705Knob *k = &IC705_MACHINE(obj)->knob[(uintptr_t)opaque];

    visit_type_int(v, name, &k->total, errp);
}

static void ic705_set_knob(Object *obj, Visitor *v, const char *name, void *opaque,
                           Error **errp)
{
    IC705MachineState *m = IC705_MACHINE(obj);
    unsigned i = (uintptr_t)opaque;
    IC705Knob *k = &m->knob[i];
    bool idle = !k->pending;
    int64_t steps;

    if (!visit_type_int(v, name, &steps, errp) || !k->timer) {
        return;
    }
    steps = MIN(MAX(steps, -KNOB_MAX_STEPS), KNOB_MAX_STEPS);
    k->total += steps;
    k->pending += steps * ic705_knob_info[i].edges_per_count;
    if (idle && k->pending) {
        ic705_knob_timer(k);
    }
}

/* gpio's reset leaves the encoder pins at their idle-high rest, phase 0; match it. */
static void ic705_knobs_reset(IC705MachineState *m)
{
    for (int i = 0; i < IC705_NUM_KNOBS; i++) {
        IC705Knob *k = &m->knob[i];

        timer_del(k->timer);
        k->pending = 0;
        k->phase = 0;
    }
}

static void ic705_attach_knobs(IC705MachineState *m)
{
    for (int i = 0; i < IC705_NUM_KNOBS; i++) {
        IC705Knob *k = &m->knob[i];

        k->a = qdev_get_gpio_in_named(m->soc->gpio, "port8-in", ic705_knob_info[i].pin_a);
        k->b = qdev_get_gpio_in_named(m->soc->gpio, "port8-in", ic705_knob_info[i].pin_b);
        k->timer = timer_new_ns(QEMU_CLOCK_VIRTUAL, ic705_knob_timer, k);
    }
}

/*
 * Power key and deep standby.
 *
 * Switched off with nothing plugged in, 705E140 ends here (see "PWRDS" below for when it
 * resets instead). Deep standby: 0x20078278 enables four deep-standby
 * wake pins in DSSSR (0xFCFF1804 bits 13, 10, 4, 3; bit 10 is PWRK), selects falling edges
 * in DSESR, sets STBCR1 = STBY|DEEP (0xC0) and loops on WFI. The SoC model has no deep
 * standby (rza1_soc.c models software standby, STBY alone, for the 7610), so the core just
 * halts there. On the part, a falling edge on an enabled wake pin cancels deep standby with
 * a reset and records the pin in DSFR; the loader and board code then read DSFR to learn why
 * they are running (0x2007bbac). The board does that here: a press while the chip sits in
 * deep standby with the PWRK source enabled is a system reset, and ic705_reset records the
 * PWRK wake in DSFR as on every reset.
 *
 * Kept on the board rather than in hw/rza1: the wake-to-reset is a property of how this
 * board wires the key, and the 7300/7610 boot paths do not enter deep standby at all.
 */
#define RZA1H_CPG_STBCR1        0xFCFE0020
#define STBCR1_DEEP_STANDBY     0xC0        /* STBY | DEEP */
#define IC705_DSSSR             (RZA1H_CPG_DEEP_STANDBY_BASE + 4)
#define IC705_DSSSR_PWRK        (1 << 10)

static bool ic705_in_deep_standby(IC705MachineState *m)
{
    uint8_t stbcr1 = 0;
    uint16_t dsssr = 0;

    address_space_read(&m->soc->as, RZA1H_CPG_STBCR1, MEMTXATTRS_UNSPECIFIED, &stbcr1, 1);
    address_space_read(&m->soc->as, IC705_DSSSR, MEMTXATTRS_UNSPECIFIED, &dsssr, 2);
    return (stbcr1 & STBCR1_DEEP_STANDBY) == STBCR1_DEEP_STANDBY &&
           (dsssr & IC705_DSSSR_PWRK) && CPU(m->soc->cpu)->halted;
}

static bool ic705_get_pwrk_pressed(Object *obj, Error **errp)
{
    return IC705_MACHINE(obj)->pwrk_pressed;
}

/*
 * PWRDS (P10_3) is the POWER LED, not a power hold. The service manual's block diagram (FRONT
 * UNIT) draws PWRDS into Q81 "POWER LED", beside STBYDS -> Q82 "Standby LED", TDS/RDS (TX and
 * RX LEDs) and BATTDS -> Q111 "CHARGE LED". The CPU's own supplies have no switch at all:
 * MAIN UNIT (1/8) runs IC1 (TPS62110, H5R5V) and from it IC2/IC3 (ADP2370, H3R3V and H1R18V)
 * with EN tied to their inputs, so the main CPU and the sub CPU are powered whenever a battery
 * or DC is there. What the firmware switches is PWRS (the 5 V and 3.3 V radio rails, IC31 and
 * IC351) and the lights. The loader lights the LED once the key has stayed down after a PWRK
 * wake (0x20004894-0x20004910); the power-off sequence puts it out (0x20078644).
 *
 * So "off" is what the firmware does next, at 0x20078848, and nothing on the board:
 *   - deep standby (0x2007824c, 0x20078278: wake pins 13, 10, 4, 3 in DSSSR, falling edges),
 *     woken by a PWRK press ("Power key and deep standby" above), when no wake source is
 *     already asserted and no restart was asked for; or
 *   - a watchdog reset (0x2007805c), after pulsing SCRES (P10_7, the sub CPU's reset) low,
 *     when 0x20380736 is set -- the updater sets it right after writing the slot marker
 *     (0x2006e098) -- or when a wake pin is already low and so could never give the falling
 *     edge that ends deep standby (0x20078198: DCIN P7_8, VBUS P3_9, BTDET P5_9). The
 *     reasons go to 0x20004ff0, which survives the reset, and the next boot reads them back
 *     when WRCSR.WOVF says the watchdog reset it (0x2007bb54). With none, it boots up: that is
 *     the automatic restart after a firmware update.
 * Until 23 Nov 2026 this machine cut the CPU when PWRDS fell, which made both the same thing:
 * the update's restart never ran, and POWER had to be pressed.
 */
#define IC705_P10       0xFCFE3028
#define IC705_PM10      0xFCFE3328
#define IC705_PWRDS     (1 << 3)

static bool ic705_led(IC705MachineState *m, uint16_t mask)
{
    uint16_t p = 0, pm = 0xffff;

    if (!m->soc) {
        return false;
    }
    /* Read from the port registers: a released pin reads high in the gpio model (pull-up),
     * so the "port10" line alone does not say whether the pin drives Q81. */
    address_space_read(&m->soc->as, IC705_P10, MEMTXATTRS_UNSPECIFIED, &p, 2);
    address_space_read(&m->soc->as, IC705_PM10, MEMTXATTRS_UNSPECIFIED, &pm, 2);
    return (p & mask) && !(pm & mask);
}

static bool ic705_get_power_led(Object *obj, Error **errp)
{
    return ic705_led(IC705_MACHINE(obj), IC705_PWRDS);
}

static bool ic705_get_charge_led(Object *obj, Error **errp)
{
    return ic705_led(IC705_MACHINE(obj), 1 << 5); /* P10_5 BATTDS */
}

static bool ic705_get_usb_cable(Object *obj, Error **errp)
{
    return IC705_MACHINE(obj)->usb_cable;
}

static void ic705_set_usb_cable(Object *obj, bool on, Error **errp)
{
    IC705_MACHINE(obj)->usb_cable = on;
}

static const char *const ic705_usb_ports[] = { "none", "sdp", "cdp", "dcp" };

static char *ic705_get_usb_port(Object *obj, Error **errp)
{
    return g_strdup(ic705_usb_ports[IC705_MACHINE(obj)->usb_port]);
}

static void ic705_set_usb_port(Object *obj, const char *value, Error **errp)
{
    IC705MachineState *m = IC705_MACHINE(obj);
    unsigned i;

    if (m->soc) {
        error_setg(errp, "usb-port must be set at start-up");
        return;
    }
    for (i = 0; i < ARRAY_SIZE(ic705_usb_ports); i++) {
        if (!strcmp(value, ic705_usb_ports[i])) {
            m->usb_port = i;
            return;
        }
    }
    error_setg(errp, "usb-port must be none, sdp, cdp or dcp");
}

static bool ic705_get_dc_power(Object *obj, Error **errp)
{
    return IC705_MACHINE(obj)->dc_power;
}

static void ic705_set_dc_power(Object *obj, bool on, Error **errp)
{
    IC705_MACHINE(obj)->dc_power = on;
}

static char *ic705_get_eeprom(Object *obj, Error **errp)
{
    return g_strdup(IC705_MACHINE(obj)->eeprom_file);
}

static void ic705_set_eeprom(Object *obj, const char *value, Error **errp)
{
    IC705MachineState *m = IC705_MACHINE(obj);

    g_free(m->eeprom_file);
    m->eeprom_file = *value ? g_strdup(value) : NULL;
}

static void ic705_pwrds(void *opaque, int n, int level)
{
    IC705MachineState *m = opaque;

    rza1h_debug("power", "POWER LED %s (key %s)",
                ic705_get_power_led(OBJECT(m), NULL) ? "on" : "off",
                m->pwrk_pressed ? "held" : "released");
}

/* P8_7 is also IRQ5. The charger-only loop installs handler 0x200795f4
 * on GIC 37 and waits for that interrupt, rather than polling PWRK as
 * the running UI does. Drive both views of the physical key. */
static void ic705_pwrk_update(IC705MachineState *m)
{
    qemu_set_irq(m->pwrk_pin, !m->pwrk_pressed);
    qemu_set_irq(qdev_get_gpio_in_named(m->soc->gpio, "irq", 5), !m->pwrk_pressed);
}

static void ic705_pwrk_drive(IC705MachineState *m, bool pressed)
{
    bool edge = pressed && !m->pwrk_pressed;

    m->pwrk_pressed = pressed;
    if (!m->pwrk_pin) {
        return;
    }
    ic705_pwrk_update(m);
    if (edge && ic705_in_deep_standby(m)) {
        m->pwrk_wake = true;
        qemu_system_reset_request(SHUTDOWN_CAUSE_GUEST_RESET);
    }
}

static void ic705_set_pwrk_pressed(Object *obj, bool pressed, Error **errp)
{
    IC705MachineState *m = IC705_MACHINE(obj);

    /* Driving the key directly cancels a timed press, including the power-on hold. */
    m->pwrk_release_ns = 0;
    ic705_pwrk_drive(m, pressed);
}

/*
 * "power-press": press the key now and release it N ms of virtual time later. The firmware
 * times the hold in its own ticks (0x2008ad7c: 50 counts of 0x20402018+3 is a long press, which
 * switches off), so a hold timed by the host -- a client sleeping between pwrk-pressed on and
 * off -- would mean a different thing on a fast host than on a loaded one.
 */
static void ic705_get_power_press(Object *obj, Visitor *v, const char *name, void *opaque,
                                  Error **errp)
{
    IC705MachineState *m = IC705_MACHINE(obj);
    int64_t left = m->pwrk_release_ns ?
        (m->pwrk_release_ns - qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL)) / SCALE_MS : 0;
    uint32_t ms = MAX(left, 0);

    visit_type_uint32(v, name, &ms, errp);
}

static void ic705_set_power_press(Object *obj, Visitor *v, const char *name, void *opaque,
                                  Error **errp)
{
    IC705MachineState *m = IC705_MACHINE(obj);
    uint32_t ms;

    if (!visit_type_uint32(v, name, &ms, errp) || !m->pwrk_timer) {
        return;
    }
    ms = MIN(MAX(ms, 1), 30000);
    m->pwrk_release_ns = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) + ms * SCALE_MS;
    timer_mod(m->pwrk_timer, m->pwrk_release_ns);
    ic705_pwrk_drive(m, true);
}

/*
 * After a reset, and at the end of a timed press. gpio's reset runs after the board's reset
 * handler and puts P8_7 back to its low reset level (pressed), so the key's real state is
 * applied from here, a timer at the reset's own instant, once the reset has finished.
 */
static void ic705_pwrk_timer(void *opaque)
{
    IC705MachineState *m = opaque;

    if (m->pwrk_release_ns && qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) >= m->pwrk_release_ns) {
        m->pwrk_release_ns = 0;
        m->pwrk_pressed = false;
    }
    ic705_pwrk_update(m);
    if (m->pwrk_release_ns) {
        timer_mod(m->pwrk_timer, m->pwrk_release_ns);
    }
}

/*
 * PTT: P5_5 MICPTT (service manual, CPU sheet), high while the microphone's PTT is pressed:
 * the mic pulls its line down and the board hands the CPU the inverse, so the pin idles low,
 * which is gpio's default. 0x2011df58 copies it to 0x203e1e6b; 0x201095f8 debounces it (a
 * count of 35 to press, 20 to release) into bit 10 (0x400) of the TX request word, which the
 * state machine at 0x20109f58 acts on (notes/bring-up.md, "Transmit"). A system reset lets go
 * of it: gpio's reset re-applies the idle levels.
 */
static bool ic705_get_ptt(Object *obj, Error **errp)
{
    return IC705_MACHINE(obj)->ptt;
}

static void ic705_set_ptt(Object *obj, bool pressed, Error **errp)
{
    IC705MachineState *m = IC705_MACHINE(obj);

    m->ptt = pressed;
    if (m->soc) {
        qemu_set_irq(qdev_get_gpio_in_named(m->soc->gpio, "port5-in", 5), pressed);
    }
}

/*
 * KEY contact (tip): AN4/ADC E. 705E140 0x2008de40 decodes AN4/AN5 <= 372 as
 * contacts, 0x2008dd18 hands them to the CW keyer, and 0x2005fc30 applies KEY TYPE.
 * Select Straight in CW-KEY SET for a straight key (the default is ELEC-KEY).
 * EKEY (P4_13) was misidentified as this jack: 0x2010ba2c uses it with TCON
 * (P1_6) for the external tuner's keying sequence, not the CW keyer.
 */
static bool ic705_get_key(Object *obj, Error **errp)
{
    return IC705_MACHINE(obj)->key;
}

static void ic705_set_key(Object *obj, bool pressed, Error **errp)
{
    IC705MachineState *m = IC705_MACHINE(obj);

    m->key = pressed;
    if (m->soc) {
        object_property_set_uint(OBJECT(m->soc->adc), "ch4", pressed ? 0 : 0x3c0,
                                 &error_abort);
    }
}

/*
 * "pin", a bring-up knob: write "PORT_BIT=LEVEL" (e.g. "5_5=1") to drive one GPIO input pin
 * from the board side. Used to find out what a pin does before it gets a model of its own; it
 * was how MICPTT (P5_5) was told from EKEY (P4_13, the external tuner's Key line). Nothing remembers the level across a
 * reset (gpio's reset re-applies the idle levels), and it reads back as the last string.
 */
static char *ic705_get_pin(Object *obj, Error **errp)
{
    return g_strdup("");
}

static void ic705_set_pin(Object *obj, const char *value, Error **errp)
{
    IC705MachineState *m = IC705_MACHINE(obj);
    unsigned port, bit, level;
    char name[16];

    if (sscanf(value, "%u_%u=%u", &port, &bit, &level) != 3 || port > 11 || bit > 15) {
        error_setg(errp, "pin: expected PORT_BIT=LEVEL, e.g. 5_5=1");
        return;
    }
    if (m->soc) {
        snprintf(name, sizeof(name), "port%u-in", port);
        qemu_set_irq(qdev_get_gpio_in_named(m->soc->gpio, name, bit), !!level);
    }
}

/*
 * DSFR says why the chip is running. The power-on reset and a PWRK wake from deep standby
 * record the power-key pin (see the file comment). Any other reset -- the watchdog reset at
 * the end of switching off (0x20078644), or the one after the power-on press -- leaves DSFR
 * as software left it, as the part does: the board code clears each bit it has read
 * (0x2007bbac), so after switching off the loader finds no wake source and goes back to deep
 * standby. Seeding it on every reset, as before 22 Nov 2026, made the loader read "woken by
 * PWRK" after the switch-off reset and boot straight back up, so the radio never stayed off.
 * (The block is plain RAM in rza1_soc.c, so a QEMU reset keeps its contents.)
 */
static void ic705_reset(void *opaque)
{
    IC705MachineState *m = opaque;
    uint16_t dsfr = IC705_DSFR_WAKE;

    if (!m->powered || m->pwrk_wake) {
        address_space_write(&m->soc->as, IC705_DSFR, MEMTXATTRS_UNSPECIFIED, &dsfr, 2);
    } else {
        address_space_read(&m->soc->as, IC705_DSFR, MEMTXATTRS_UNSPECIFIED, &dsfr, 2);
    }
    rza1h_debug("power", "reset: %s, DSFR %04x",
                !m->powered ? "power-on" : m->pwrk_wake ? "PWRK wake" : "other", dsfr);
    m->powered = true;
    m->pwrk_wake = false;
    ic705_set_key(OBJECT(m), false, &error_abort);
    ic705_pwrk_update(m);
    ic705_knobs_reset(m);
    timer_mod(m->pwrk_timer, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL));
}

static void ic705_attach_i2c(IC705MachineState *m)
{
    I2CBus *ee = rza1h_riic_bus(m->soc->riic[0]);
    I2CBus *pm = rza1h_riic_bus(m->soc->riic[1]);

    /* A blank pair: a radio with no factory data. The firmware then starts in Japanese,
     * which suggests region and language come from a factory record.
     *
     * "eeprom" puts a 256 KiB file behind them (0x50 the first 64 KiB, 0x53 the last, which is
     * the firmware's own EEPROM address order: 0x3FCC0, the settings signature, is 0x53's
     * 0xFCC0). Without it the contents last only as long as the QEMU process, which is enough
     * for deep standby (a reset keeps them) but not for a question like "are the transverter
     * settings still there after a cold start". Each half is a raw window onto the file, so a
     * write lands in it as soon as the transfer ends (at24c writes back on I2C_FINISH). The
     * file is never created or resized here: a missing or short file is an error rather than
     * a silent blank radio. Locking is off because the four windows open the same file. */
    for (int a = 0x50; a <= 0x53; a++) {
        I2CSlave *s = i2c_slave_new("at24c-eeprom", a);

        qdev_prop_set_uint32(DEVICE(s), "rom-size", 64 * KiB);
        if (m->eeprom_file) {
            QDict *opts = qdict_new();
            BlockBackend *blk;

            qdict_put_str(opts, "driver", "raw");
            qdict_put_int(opts, "offset", (a - 0x50) * 64 * KiB);
            qdict_put_int(opts, "size", 64 * KiB);
            qdict_put_str(opts, "file.locking", "off");
            blk = blk_new_open(m->eeprom_file, NULL, opts, BDRV_O_RDWR, &error_fatal);
            qdev_prop_set_drive_err(DEVICE(s), "drive", blk, &error_fatal);
            blk_unref(blk);
        }
        i2c_slave_realize_and_unref(s, ee, &error_fatal);
    }
    {
        /* The EEPROM driver also bit-bangs this bus on RIIC0's pins: SCL P1_0, SDA P1_1
         * (hw/parts/i2c_gpio_bitbang.c). Both idle high through pull-ups, listed in
         * pin-idle-high. */
        DeviceState *bb = qdev_new("i2c-gpio-bitbang");
        DeviceState *gpio = m->soc->gpio;

        object_property_set_link(OBJECT(bb), "i2c-bus", OBJECT(ee), &error_fatal);
        qdev_realize_and_unref(bb, NULL, &error_fatal);

        qdev_connect_gpio_out_named(gpio, "port1", 0, qdev_get_gpio_in_named(bb, "scl", 0));
        qdev_connect_gpio_out_named(gpio, "port1", 1, qdev_get_gpio_in_named(bb, "sda", 0));
        qdev_connect_gpio_out_named(bb, "sda-out", 0,
                                    qdev_get_gpio_in_named(gpio, "port1-in", 1));
    }
    {
        I2CSlave *charger = i2c_slave_new("bq25703a", 0x6b);
        I2CSlave *detect = i2c_slave_new("max14656", 0x35);

        /* Named so checks can read what the parts were told (qom-get /machine/charger). */
        object_property_add_child(OBJECT(m), "charger", OBJECT(charger));
        object_property_add_child(OBJECT(m), "usb-detect", OBJECT(detect));
        /* A USB cable feeds the charger's 5 V input, not the PA's external DC input, and
         * leaves the battery (ADC H) present. ic705_i2c.c turns these into status/ADC. */
        qdev_prop_set_bit(DEVICE(charger), "usb-power", m->usb_cable);
        qdev_prop_set_bit(DEVICE(charger), "dc-power", m->dc_power);
        qdev_prop_set_bit(DEVICE(detect), "usb-power", m->usb_cable);
        qdev_prop_set_uint8(DEVICE(detect), "port-type", m->usb_port);
        i2c_slave_realize_and_unref(charger, pm, &error_fatal);
        i2c_slave_realize_and_unref(detect, pm, &error_fatal);
    }
    {
        /* RTC_IRQ: the update interrupt the firmware keeps its clock by (rx8130.c). */
        I2CSlave *rtc = i2c_slave_create_simple(pm, "rx8130", 0x32);

        qdev_connect_gpio_out_named(DEVICE(rtc), "irq", 0,
                                    qdev_get_gpio_in_named(m->soc->gpio, "irq", 0));
    }
}

static void ic705_attach_touch(IC705MachineState *m, MachineState *machine)
{
    DeviceState *gpio = m->soc->gpio;

    m->touch = qdev_new("tsc2046-gpio");
    object_property_add_child(OBJECT(machine), "touch", OBJECT(m->touch));
    qdev_realize_and_unref(m->touch, NULL, &error_fatal);
    /* On no bus, so system reset would never reach it: its pen interrupt then started
     * disabled and its chip select asserted, and a press never reached the firmware. */
    qemu_register_resettable(OBJECT(m->touch));
    qdev_connect_gpio_out_named(gpio, "port3", 4, qdev_get_gpio_in_named(m->touch, "dclk", 0));
    qdev_connect_gpio_out_named(gpio, "port3", 5, qdev_get_gpio_in_named(m->touch, "din", 0));
    qdev_connect_gpio_out_named(gpio, "port3", 10, qdev_get_gpio_in_named(m->touch, "cs", 0));
    qdev_connect_gpio_out_named(m->touch, "dout", 0, qdev_get_gpio_in_named(gpio, "port3-in", 6));
    qdev_connect_gpio_out_named(m->touch, "busy", 0, qdev_get_gpio_in_named(gpio, "port3-in", 11));
    qdev_connect_gpio_out_named(m->touch, "penirq", 0,
                                qdev_get_gpio_in_named(gpio, "port3-in", 12));
}

static void ic705_init(MachineState *machine)
{
    IC705MachineState *m = IC705_MACHINE(machine);
    RZA1SocState *soc = RZA1_SOC(object_new(TYPE_RZA1_SOC));

    m->soc = soc;
    /* A USB serial backend (either port) represents a PC on the USB cable, including the
     * board's active-low VBUS detector. Decide this before setting GPIO reset levels. */
    m->usb_cable |= qemu_chr_find("civ") || qemu_chr_find("usbb");
    /* An explicit absent port overrides cable/backend inference on every input. */
    m->usb_cable &= m->usb_port != 0;
    object_property_add_child(OBJECT(machine), "soc", OBJECT(soc));
    object_unref(OBJECT(soc));
    object_property_set_link(OBJECT(soc), "ram", OBJECT(machine->ram), &error_abort);
    qdev_prop_set_string(DEVICE(soc), "cpu-type", machine->cpu_type);
    {
        /* VBUS (P3_9) is the drain of Q1251 (service manual, MAIN UNIT, by the MAX14656):
         * pulled up to H3R3V by R1251 and pulled low by USB_VBUS on the FET's gate, so it
         * reads high with no cable in. */
        uint32_t pins[ARRAY_SIZE(ic705_pins_idle_high) + 2];
        int n = ARRAY_SIZE(ic705_pins_idle_high);

        memcpy(pins, ic705_pins_idle_high, sizeof(ic705_pins_idle_high));
        if (!m->usb_cable) {
            pins[n++] = PORT_MASK(3, 1 << 9);
        }
        /* DCIN (P7_8), active low: the DC jack powered. Like VBUS it is a level the power-off
         * code samples (0x20078198), so with it low switching off takes the watchdog branch
         * instead of deep standby; that is what "dc-power" is for (the forum's "the slot
         * switch only works on battery", notes/forum-claims.md). */
        if (!m->dc_power) {
            pins[n++] = PORT_MASK(7, 1 << 8);
        }
        ic705_set_pin_list(soc->gpio, "pin-idle-high", pins, n);
    }
    m->subcpu = qdev_new("ic705-subcpu");
    object_property_add_child(OBJECT(machine), "subcpu", OBJECT(m->subcpu));
    object_unref(OBJECT(m->subcpu));
    object_property_set_link(OBJECT(m->subcpu), "scif", OBJECT(soc->scif[3]), &error_abort);
    object_property_set_link(OBJECT(soc->scif[3]), "peer", OBJECT(m->subcpu), &error_abort);
    /* SCIF2: the GPS receiver (hw/gnss.c, Sony GNSS commands), which acknowledges every
     * command. First modelled as a Bluetooth module; see gnss.c. */
    m->bt = qdev_new("ic705-gnss");
    object_property_add_child(OBJECT(machine), "bt", OBJECT(m->bt));
    object_unref(OBJECT(m->bt));
    object_property_add_const_link(OBJECT(machine), "gnss", OBJECT(m->bt));
    /* An external SCIF2 GPS owns both commands and NMEA; two responders would
     * interleave replies. Keep /machine/bt as the historical QOM path. */
    if (!serial_hd(2)) {
        object_property_set_link(OBJECT(m->bt), "scif", OBJECT(soc->scif[2]), &error_abort);
        object_property_set_link(OBJECT(soc->scif[2]), "peer", OBJECT(m->bt), &error_abort);
    }
    /* IC1131 HRM1016: the Bluetooth control and CI-V link is SCIF4. */
    m->btmodule = qdev_new("ic705-btmodule");
    object_property_add_child(OBJECT(machine), "btmodule", OBJECT(m->btmodule));
    object_unref(OBJECT(m->btmodule));
    object_property_set_link(OBJECT(m->btmodule), "scif", OBJECT(soc->scif[4]), &error_abort);
    object_property_set_link(OBJECT(soc->scif[4]), "peer", OBJECT(m->btmodule), &error_abort);
    if (qemu_chr_find("btciv")) {
        qdev_prop_set_chr(m->btmodule, "chardev", qemu_chr_find("btciv"));
    }
    qdev_prop_set_uint32(soc->spibsc[0], "flash-size", 16 * MiB);
    qdev_prop_set_uint32(soc->spibsc[0], "jedec-id", 0x9d6018);
    /* Same 480x272 panel as the 7300/9700: 705E140 writes its base plane's GR2_AB3/AB2 active
     * start at x=35, y=12 (the panel active-area origin), so VDC5 positions planes from there. */
    qdev_prop_set_int32(soc->vdc5, "panel-origin-x", 35);
    qdev_prop_set_int32(soc->vdc5, "panel-origin-y", 12);
    /* Key inputs, idle high. ADC E and F are the [KEY] jack's DOT (tip) and DASH (ring),
     * sampled into 0x203e1e30+0x50/0x52 and decoded at 0x2008de40: 920 or more of 1023 is
     * released, 372 or less closed. ADC G (+0x4e, decoded at 0x2008dc10) is the HM-243
     * microphone's key ladder: 836 or more means no key. Mid-scale, the ADC's default,
     * decodes as keys held down (G's mid band set key row K[4] bit 1), and the radio tuned
     * itself downwards for as long as it ran. */
    object_property_set_uint(OBJECT(soc->adc), "ch4", 0x3c0, &error_abort);
    object_property_set_uint(OBJECT(soc->adc), "ch5", 0x3c0, &error_abort);
    object_property_set_uint(OBJECT(soc->adc), "ch6", 0x3c0, &error_abort);
    /* ADC H (ch7): the battery voltage. 0x2011dfe4 smooths it into u16 0x203e1e84, and on
     * battery power (0x20380059 = 2: the sub CPU's external-supply reading at 0x203e1dd2 is
     * low, as it is here) 0x2000b770 grades it below 534 / below 651 / above, into
     * 0x2038715c+0x34. Grade 2 is required to transmit (0x2000d548, through the TX inhibit
     * check 0x2002eae8); 0x2000e300 also flags anything under 683 as low. The ADC's mid-scale
     * default (512) read as a flat battery: PTT was taken (TX state 1) and went no further,
     * and no battery icon was drawn. The volts per count are not known. The icon showed one
     * red bar at 736, one green at 800 and all three from 880; 0x380 (896) is a full battery
     * and sits clear of every threshold. */
    /* On a charger use a partly charged pack. 0x2000bf5c cross-checks ADC H
     * against the sub CPU's battery reading (bytes 45/46, below); leaving
     * that at zero inhibits charging with a voltage-mismatch fault. */
    object_property_set_uint(OBJECT(soc->adc), "ch7",
                             m->usb_cable || m->dc_power ? 800 : 0x380, &error_abort);
    /*
     * SSIF word-select clock: P2_9 (SSIWS0) toggles at the 48 kHz I2S frame rate, as the
     * radio side's codec clock would. 0x200ff160 starts reading audio only after it has seen
     * P2_9 toggle about ten times; SSIF3 and SSIF5 share SSIF0's clocks. RZA1H_SSIF=off keeps
     * the pin still, which leaves the audio pumps off, the same escape hatch as the 7300's.
     */
    ic705_set_pin_list(soc->gpio, "clock-pins", ic705_ssif_ws_pins, ARRAY_SIZE(ic705_ssif_ws_pins));
    qdev_prop_set_uint32(soc->gpio, "clock-hz",
                         g_strcmp0(getenv("RZA1H_SSIF"), "off") ? 48000 : 0);
    m->audio = object_new(TYPE_IC705_AUDIO);
    object_property_add_child(OBJECT(machine), "audio", m->audio);
    object_unref(m->audio);
    if (qemu_chr_find("audio")) {
        ic705_audio_attach_output(m->audio, qemu_chr_find("audio"));
    }
    object_property_set_link(OBJECT(soc->ssif), "peer", m->audio, &error_abort);
    /* DMA to and from RSPI at the channel's programmed bit rate rather than the 7300's fixed
     * 2 Mbit/s. The FPGA load (0x7FFF8 bytes from RSPI4 at 16.7 Mbit/s) then takes 0.25 s of
     * virtual time instead of 2.1 s, which under -icount was about 30 s of host time spent
     * polling CONF_DONE. See dmac.c's dmac_rspi_byte_ns. */
    qdev_prop_set_bit(soc->dmac, "rspi-rate", true);
    /* Screen Capture's vgReadPixels converts the RGB565 display to BGRA8888
     * (OpenVG format 0x81) before the firmware's PNG/BMP encoders read it. */
    qdev_prop_set_bit(soc->openvg, "readback-bgra", true);
    /* USB serial: `-chardev ...,id=civ` is Serial Port A (CI-V), `id=usbb` Serial Port B
     * (RTTY decode, DV data, GPS out). USB0 runs the firmware's own USB device stack (two
     * CDC-ACM functions) against a host stand-in in hw/rza1/usb.c, as if a PC were on the
     * USB-C socket. USB0, P3_9 and the charger/detector all see the same cable; USB does
     * not remove the battery or assert the DC jack input. See notes/bring-up.md "CI-V over
     * USB" and "USB Serial Port B". */
    object_property_set_bool(OBJECT(soc->usb[0]), "vbus", m->usb_cable, &error_abort);
    if (qemu_chr_find("civ")) {
        qdev_prop_set_chr(soc->usb[0], "chardev", qemu_chr_find("civ"));
    }
    if (qemu_chr_find("usbb")) {
        qdev_prop_set_chr(soc->usb[0], "chardev-b", qemu_chr_find("usbb"));
    }
    qdev_realize(DEVICE(soc), NULL, &error_fatal);

    if (!machine->kernel_filename) {
        error_report("use -kernel to point at a flash image built by "
                     "machines/ic705/tools/build_flash.py");
        exit(1);
    }
    if (rom_add_file_fixed(machine->kernel_filename, RZA1H_FLASH_BASE, -1) < 0) {
        error_report("could not load flash image '%s'", machine->kernel_filename);
        exit(1);
    }

    sysbus_realize(SYS_BUS_DEVICE(m->subcpu), &error_fatal);
    sysbus_realize(SYS_BUS_DEVICE(m->bt), &error_fatal);
    sysbus_realize(SYS_BUS_DEVICE(m->btmodule), &error_fatal);
    qdev_connect_gpio_out_named(soc->gpio, "port4", 10,
                               qdev_get_gpio_in(m->btmodule, 0));
    qdev_connect_gpio_out_named(soc->gpio, "port4", 11,
                               qdev_get_gpio_in(m->btmodule, 1));
    qdev_connect_gpio_out_named(m->btmodule, "cts", 0,
                               qdev_get_gpio_in_named(soc->gpio, "port5-in", 8));
    /* Vd, the supply voltage at the PA: the sub CPU's sixth 14-bit reading (bytes 41/42,
     * 0x203e1dce), the Vd meter's source in the table at 0x20302e98. 512 read 10 V on that
     * meter, about 51 counts a volt; 379 is the 7.4 V of a BP-272 battery, the supply this
     * machine models (see ch7 above). The ninth reading, bytes 47/48, measures external DC
     * on the same scale: 0x2000d320 calls it external power from 528 (10.3 V) up. */
    /* DCIN is also measured by the sub CPU (bytes 47/48 -> 0x203e1dd2).
     * 705E140 calls it external DC above 528; a low reading with DCIN asserted
     * makes the off-state charger monitor conclude that the supply vanished.
     * The eighth reading (45/46 -> 0x203e1dd6) is the pack voltage: 832
     * scales to ADC H's 800 in 0x2000bf5c (approximately raw * 25/26).
     * The tenth (49/50 -> 0x203e1dd4) is the pack thermistor, on every supply. Two
     * routines window it on (raw >> 2): 0x2000bbcc faults outside 88..231 and refuses to
     * charge outside 105..222, and 0x2000e428 caps APC at the 0.5 W adjustment below 87
     * on battery. Zero therefore both blocked charging and hid every RF POWER setting
     * above 0.5 W; 512 (128) is inside every window. A two-sided window is why this is
     * read as temperature rather than a second battery voltage. */
    object_property_set_str(OBJECT(m->subcpu), "status",
                            m->dc_power ? "29:05,2a:42,2d:06,2e:40,2f:05,30:3c,31:04,32:00" :
                            m->usb_cable ? "29:02,2a:7b,2d:06,2e:40,31:04,32:00" :
                            "29:02,2a:7b,31:04,32:00",
                            &error_abort);
    /* The SCACK handshake: P7_11 is the main CPU's request, P7_9 the sub CPU's acknowledge. */
    qdev_connect_gpio_out_named(soc->gpio, "port7", 11,
                                qdev_get_gpio_in_named(m->subcpu, "req", 0));
    qdev_connect_gpio_out_named(m->subcpu, "scack", 0,
                                qdev_get_gpio_in_named(soc->gpio, "port7-in", 9));
    ic705_attach_i2c(m);
    ic705_attach_touch(m, machine);
    {
        /* RSPI3: the IF DSP/FPGA command link, 4-byte words by programmed I/O (hw/dspfpga.c).
         * P7_6 is its "reply waiting" line, polled by 0x20118e68. */
        DeviceState *df = qdev_new("ic705-dspfpga");

        /* Named, so its debug knob ("inject") has a stable QOM path. */
        object_property_add_child(OBJECT(machine), "dspfpga", OBJECT(df));
        /* The PA's sense lines: FORL, REFL and IDL on the CPU's ADC, ALC through the sub CPU.
         * The model drives them while transmitting. */
        object_property_set_link(OBJECT(df), "adc", OBJECT(soc->adc), &error_abort);
        object_property_set_link(OBJECT(df), "subcpu", OBJECT(m->subcpu), &error_abort);
        ssi_realize_and_unref(df, rza1h_rspi_bus(soc->rspi[3]), &error_fatal);
        /* Serial DAC 1, channel 1: the PA's APC voltage. DSP word 0x58 is
         * microphone gain; RF POWER reaches the PA on these GPIO wires. */
        qdev_connect_gpio_out_named(soc->gpio, "port6", 0,
                                    qdev_get_gpio_in_named(df, "pa", 0));
        qdev_connect_gpio_out_named(soc->gpio, "port6", 1,
                                    qdev_get_gpio_in_named(df, "pa", 1));
        qdev_connect_gpio_out_named(soc->gpio, "port6", 3,
                                    qdev_get_gpio_in_named(df, "pa", 2));

        qdev_connect_gpio_out_named(soc->rspi[3], "ssl", 0,
                                    qdev_get_gpio_in_named(df, SSI_GPIO_CS, 0));
        /* P7_6 is one DSP pin with two jobs: "ready for boot data" while the DSP boots
         * (hw/ifdspboot.c, on RSPI4) and "reply waiting" afterwards. The boot model ORs
         * dspfpga's line into the pin; P7_5 releases the DSP and P7_7 is its boot flag. */
        DeviceState *boot = qdev_new("ic705-ifdspboot");

        qdev_prop_set_uint8(boot, "cs", 2);     /* RSPI4: 0 is the flash, 1 the FPGA */
        ssi_realize_and_unref(boot, rza1h_rspi_bus(soc->rspi[4]), &error_fatal);
        qdev_connect_gpio_out_named(df, "attn", 0, qdev_get_gpio_in_named(boot, "attn-in", 0));
        qdev_connect_gpio_out_named(boot, "ready", 0,
                                    qdev_get_gpio_in_named(soc->gpio, "port7-in", 6));
        qdev_connect_gpio_out_named(boot, "flag", 0,
                                    qdev_get_gpio_in_named(soc->gpio, "port7-in", 7));
        qdev_connect_gpio_out_named(soc->gpio, "port7", 5,
                                    qdev_get_gpio_in_named(boot, "run", 0));
        ic705_dspfpga_attach_scope(df, m->audio);
    }
    {
        /* RSPI0: the DV DSP (hw/dvdsp.c), DMA-fed 45-byte transactions. P3_8 is its "data
         * waiting" line, sampled at 0x20201f98. */
        DeviceState *dv = qdev_new("ic705-dvdsp");

        object_property_add_child(OBJECT(machine), "dvdsp", OBJECT(dv));
        ssi_realize_and_unref(dv, rza1h_rspi_bus(soc->rspi[0]), &error_fatal);
        /* 0x2020056c sleeps the DV DSP via P7_14 when DV is not selected. */
        qdev_connect_gpio_out_named(soc->gpio, "port7", 14,
                                    qdev_get_gpio_in_named(dv, "sleep", 0));
        qdev_connect_gpio_out_named(soc->rspi[0], "ssl", 0,
                                    qdev_get_gpio_in_named(dv, SSI_GPIO_CS, 0));
        qdev_connect_gpio_out_named(dv, "attn", 0,
                                    qdev_get_gpio_in_named(soc->gpio, "port3-in", 8));
    }
    {
        /* RSPI1: the CC3120 WLAN module (hw/cc3120.c), enough of it that the SimpleLink host
         * driver's start and stop complete. nHIB is P2_1; its host IRQ goes straight to GIC
         * ID 445, the interrupt the driver registers, because the board pin behind it is not
         * known and pin interrupts are not modelled. */
        DeviceState *wl = qdev_new("ic705-cc3120");

        object_property_add_child(OBJECT(machine), "wlan", OBJECT(wl));
        ssi_realize_and_unref(wl, rza1h_rspi_bus(soc->rspi[1]), &error_fatal);
        qdev_connect_gpio_out_named(wl, "irq", 0, rza1_soc_irq(soc, 445));
        qdev_connect_gpio_out_named(soc->gpio, "port2", 1,
                                    qdev_get_gpio_in_named(wl, "nhib", 0));
    }
    {
        /*
         * RSPI4 is the FPGA's configuration flash, IC553 IS25LP016D (2 MiB). The main CPU
         * reads it with ordinary READ commands (0x2011cf84, 0x2011d01c), and the FPGA takes its
         * bitstream in passive serial from the same wires as it goes past. hw/fpgacfg.c stands
         * in for that by counting bytes. The flash's contents are the "dsp" part of the
         * firmware package (2 MiB, header "30001000" at 0x80000). It is given as
         * -drive if=mtd,format=raw,file=...; with no drive the flash reads erased.
         */
        DriveInfo *di = drive_get(IF_MTD, 0, 0);
        DeviceState *fl = qdev_new("is25lp016d");

        if (di) {
            qdev_prop_set_drive_err(fl, "drive", blk_by_legacy_dinfo(di), &error_fatal);
        }
        ssi_realize_and_unref(fl, rza1h_rspi_bus(soc->rspi[4]), &error_fatal);
        /* RSPI's "ssl" lines are high while asserted; the flash's CS is active low. */
        qdev_connect_gpio_out_named(soc->rspi[4], "ssl", 0,
                                    qemu_irq_invert(qdev_get_gpio_in_named(fl, SSI_GPIO_CS, 0)));
    }
    {
        /* FPGA passive-serial configuration (hw/fpgacfg.c): nCONFIG P2_2, nSTATUS P2_3,
         * CONF_DONE P2_7; it counts the bitstream bytes on RSPI4. */
        DeviceState *fc = qdev_new("ic705-fpgacfg");

        qdev_prop_set_uint8(fc, "cs", 1);       /* the flash holds index 0 */
        ssi_realize_and_unref(fc, rza1h_rspi_bus(soc->rspi[4]), &error_fatal);

        qdev_connect_gpio_out_named(soc->gpio, "port2", 2, qdev_get_gpio_in_named(fc, "nconfig", 0));
        qdev_connect_gpio_out_named(fc, "nstatus", 0,
                                    qdev_get_gpio_in_named(soc->gpio, "port2-in", 3));
        qdev_connect_gpio_out_named(fc, "conf_done", 0,
                                    qdev_get_gpio_in_named(soc->gpio, "port2-in", 7));
    }
    m->pwrk_pin = qdev_get_gpio_in_named(soc->gpio, "port8-in", 7);
    m->pwrk_timer = timer_new_ns(QEMU_CLOCK_VIRTUAL, ic705_pwrk_timer, m);
    if (m->pwrk_pressed && m->pwrk_hold_ms) {
        /* The power-on press: virtual time starts at 0 here. */
        m->pwrk_release_ns = (int64_t)m->pwrk_hold_ms * SCALE_MS;
    }
    ic705_attach_knobs(m);
    qdev_connect_gpio_out_named(soc->gpio, "port10", 3, qemu_allocate_irq(ic705_pwrds, m, 0));
    if (qemu_chr_find("fpctl")) {
        /* Front-panel control socket (hw/parts/fpctl.c, ic705_fpctl.c). */
        ic705_fpctl_attach(OBJECT(machine), qemu_chr_find("fpctl"));
    }
    qemu_register_reset(ic705_reset, m);
}

/*
 * MAIN DIAL: MTU2 ch1 in phase-counting mode (TCNT_1 read at 0x200062e0; clockwise counts
 * up). Writing "dial" turns it by that many counts, signed; reading gives the total so far.
 */
static void ic705_get_dial(Object *obj, Visitor *v, const char *name, void *opaque,
                           Error **errp)
{
    visit_type_int(v, name, &IC705_MACHINE(obj)->dial, errp);
}

static void ic705_set_dial(Object *obj, Visitor *v, const char *name, void *opaque,
                           Error **errp)
{
    IC705MachineState *m = IC705_MACHINE(obj);
    int64_t steps;

    if (!visit_type_int(v, name, &steps, errp) || !m->soc) {
        return;
    }
    steps = MIN(MAX(steps, -1000), 1000);
    if (steps) {
        qemu_set_irq(qdev_get_gpio_in_named(m->soc->mtu2, "phase", 0), (int)steps);
        m->dial += steps;
    }
}

/*
 * Guest virtual time in ms, read-only. The firmware times key holds and touches in its own
 * (emulated) time, which under -icount runs slower than the wall clock: a 3 s wall-clock
 * M.SCOPE hold was too short for its 1 s long press. Control front ends (webpanel.py) hold
 * a key until this has advanced by the hold they want.
 */
static void ic705_get_vclock_ms(Object *obj, Visitor *v, const char *name, void *opaque,
                                Error **errp)
{
    int64_t ms = qemu_clock_get_ms(QEMU_CLOCK_VIRTUAL);

    visit_type_int(v, name, &ms, errp);
}

static void ic705_get_pwrk_hold_ms(Object *obj, Visitor *v, const char *name, void *opaque,
                                   Error **errp)
{
    visit_type_uint32(v, name, &IC705_MACHINE(obj)->pwrk_hold_ms, errp);
}

static void ic705_set_pwrk_hold_ms(Object *obj, Visitor *v, const char *name, void *opaque,
                                   Error **errp)
{
    visit_type_uint32(v, name, &IC705_MACHINE(obj)->pwrk_hold_ms, errp);
}

static void ic705_instance_init(Object *obj)
{
    IC705MachineState *m = IC705_MACHINE(obj);

    m->pwrk_pressed = true;
    m->pwrk_hold_ms = IC705_PWRK_HOLD_MS;
    m->usb_port = 3;           /* retain the historical DCP for an attached cable */
}

static void ic705_machine_class_init(ObjectClass *oc, const void *data)
{
    MachineClass *mc = MACHINE_CLASS(oc);

    mc->desc = "Icom IC-705 (Renesas RZ/A1H; bring-up)";
    mc->init = ic705_init;
    mc->default_cpu_type = ARM_CPU_TYPE_NAME("cortex-a9");
    mc->max_cpus = 1;
    mc->default_cpus = 1;
    mc->default_ram_size = RZA1H_RAM_SIZE;
    mc->default_ram_id = "rza1h.ram";
    object_class_property_add_bool(oc, "pwrk-pressed", ic705_get_pwrk_pressed,
                                   ic705_set_pwrk_pressed);
    object_class_property_set_description(oc, "pwrk-pressed",
                                          "Hold the power key (P8_7); on at power-on");
    object_class_property_add_bool(oc, "ptt", ic705_get_ptt, ic705_set_ptt);
    object_class_property_set_description(oc, "ptt", "Hold the microphone PTT (P5_5 high)");
    object_class_property_add_bool(oc, "key", ic705_get_key, ic705_set_key);
    object_class_property_set_description(oc, "key",
                                          "Ground the KEY tip (ADC E); select Straight in CW-KEY SET");
    object_class_property_add_str(oc, "pin", ic705_get_pin, ic705_set_pin);
    object_class_property_set_description(oc, "pin",
                                          "Bring-up: drive a GPIO input, PORT_BIT=LEVEL");
    object_class_property_add(oc, "dial", "int", ic705_get_dial, ic705_set_dial, NULL, NULL);
    object_class_property_add(oc, "vclock-ms", "int", ic705_get_vclock_ms, NULL, NULL, NULL);
    object_class_property_set_description(oc, "vclock-ms", "Guest virtual time, ms (read-only)");
    object_class_property_set_description(oc, "dial",
                                          "Turn MAIN DIAL by N counts (signed); reads the total");
    for (uintptr_t i = 0; i < IC705_NUM_KNOBS; i++) {
        object_class_property_add(oc, ic705_knob_info[i].prop, "int", ic705_get_knob,
                                  ic705_set_knob, NULL, (void *)i);
        object_class_property_set_description(oc, ic705_knob_info[i].prop,
                                              ic705_knob_info[i].desc);
    }
    object_class_property_add(oc, "power-press", "uint32", ic705_get_power_press,
                              ic705_set_power_press, NULL, NULL);
    object_class_property_set_description(oc, "power-press",
                                          "Press the power key for N ms of virtual time; "
                                          "reads the ms left");
    object_class_property_add(oc, "pwrk-hold-ms", "uint32", ic705_get_pwrk_hold_ms,
                              ic705_set_pwrk_hold_ms, NULL, NULL);
    object_class_property_set_description(oc, "pwrk-hold-ms",
                                          "Power-on: release the power key at this virtual "
                                          "time in ms (0 holds it until pwrk-pressed=off)");
    object_class_property_add_bool(oc, "power-led", ic705_get_power_led, NULL);
    object_class_property_set_description(oc, "power-led",
                                          "The POWER LED (PWRDS, P10_3), read-only: on while "
                                          "the radio is switched on");
    object_class_property_add_bool(oc, "charge-led", ic705_get_charge_led, NULL);
    object_class_property_set_description(oc, "charge-led",
                                          "The CHARGE LED (BATTDS, P10_5), read-only");
    object_class_property_add_bool(oc, "usb-cable", ic705_get_usb_cable, ic705_set_usb_cable);
    object_class_property_set_description(oc, "usb-cable",
                                          "A USB cable is plugged in: VBUS (P3_9) reads low "
                                          "(default off; set at start-up)");
    object_class_property_add_str(oc, "usb-port", ic705_get_usb_port, ic705_set_usb_port);
    object_class_property_set_description(oc, "usb-port",
                                          "USB port type: none, sdp (PC), cdp or dcp "
                                          "(default dcp; requires usb-cable or civ/usbb; "
                                          "none disconnects even with a backend; start-up only)");
    object_class_property_add_bool(oc, "dc-power", ic705_get_dc_power, ic705_set_dc_power);
    object_class_property_set_description(oc, "dc-power",
                                          "The DC jack is powered: DCIN (P7_8) reads low "
                                          "(default off, on battery; set at start-up)");
    object_class_property_add_str(oc, "eeprom", ic705_get_eeprom, ic705_set_eeprom);
    object_class_property_set_description(oc, "eeprom",
                                          "A 256 KiB raw file behind the settings EEPROMs "
                                          "(default none: blank, kept only for the run)");
}

static const TypeInfo ic705_machine_info = {
    .name          = TYPE_IC705_MACHINE,
    .parent        = TYPE_MACHINE,
    .instance_size = sizeof(IC705MachineState),
    .instance_init = ic705_instance_init,
    .class_init    = ic705_machine_class_init,
    .interfaces    = arm_machine_interfaces,
};

static void ic705_machine_register_types(void)
{
    type_register_static(&ic705_machine_info);
}

type_init(ic705_machine_register_types)
