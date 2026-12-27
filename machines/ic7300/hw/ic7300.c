/*
 * Icom IC-7300 machine: the RZ/A1H SoC (hw/rza1/rza1_soc.c) plus the IC-7300's board.
 *
 * A from-scratch QEMU machine for a SoC QEMU has no board support for --
 * see machines/ic7300/README.md for why this exists (the Unicorn-based
 * emulator in emu/ hit a real engine limitation: no correctly-delivered
 * asynchronous interrupt injection).
 *
 * 2026-11-21: was rz_a1h.c, machine "rz-a1h", which built every chip device itself. The chip
 * moved into the SoC container so the IC-9700 and IC-705 machines share one copy of it; what
 * is left here is what makes this board an IC-7300 -- which peripherals its firmware needs
 * answered and how they are wired. Renamed "icom-ic7300" to match the other two radios.
 */

#include "qemu/osdep.h"
#include "chardev/char.h"
#include "qapi/error.h"
#include "qemu/error-report.h"
#include "hw/core/boards.h"
#include "hw/core/irq.h"
#include "hw/core/loader.h"
#include "hw/core/qdev.h"
#include "hw/core/qdev-properties.h"
#include "hw/core/qdev-properties-system.h"
#include "hw/core/sysbus.h"
#include "hw/arm/machines-qom.h"
#include "hw/i2c/i2c.h"
#include "hw/nvram/eeprom_at24c.h"
#include "hw/ssi/ssi.h"
#include "qapi/visitor.h"
#include "qemu/log.h"
#include "qemu/timer.h"
#include "qemu/units.h"
#include "system/block-backend.h"
#include "system/system.h"
#include "qobject/qlist.h"
#include "system/reset.h"
#include "target/arm/cpu-qom.h"

#include "rza1_soc.h"
#include "ic7300.h"
#include "rf.h"

#define TYPE_IC7300_MACHINE MACHINE_TYPE_NAME("icom-ic7300")
OBJECT_DECLARE_SIMPLE_TYPE(IC7300MachineState, IC7300_MACHINE)

struct IC7300MachineState {
    MachineState parent_obj;
    RZA1SocState *soc;
    DeviceState *frontpanel;
    DeviceState *dsp;
    DeviceState *bus;            /* sr595.c: the port-2 serial bus */
    DeviceState *tuner;          /* tuner.c */

    /* EEPROM backing, see ic7300_attach_i2c(). */
    char *eeprom_image;
    char *eeprom_drive;

    /* -chardev id the DSP's speaker output goes to (dsp.c, "The speaker"), or NULL. */
    char *audio_chardev;
    /* -chardev id a live receiver streams into (rf.c), or NULL: no rf device at all. */
    char *rf_chardev;

    /* The power key and the CI-V jack's busy line, see ic7300_set_pwrk_pressed(). */
    bool pwrk_pressed, civ_bus_busy;
    qemu_irq pwrk_pin, pwrk_irq, cbsy_pin, cbsy_irq, crxd_pin;
    /* The USB serial bridge's RTS and DTR, see ic7300_set_usb_rts(). */
    bool usb_rts, usb_dtr;
    qemu_irq usb_rts_pin, usb_dtr_pin;
    /* The USB serial bridge's CI-V side, see ic7300_usb_attach(): UCLKS as the CPU drives
     * it (high = linked to [REMOTE]), and UDBSY with IRQ4. */
    bool usb_linked;
    qemu_irq udbsy_pin, udbsy_irq;
    /* releases the power key at the end of a pwrk-hold-ms hold, see ic7300_set_pwrk_hold_ms() */
    QEMUTimer *pwrk_release;

    /* The configuration diode matrix on port 5, see ic7300_diode_column(). */
    char *region;
    uint32_t diodes;             /* fitted diodes as scan bits; from region unless set */
    bool diodes_set;

    /* The front panel's raw byte mode (fp-raw, frontpanel.c "Raw byte mode"), and the DSP's
     * raw answer mode (dsp-raw, dsp.c "Raw answer mode"). */
    bool fp_raw, dsp_raw;
    uint8_t diode_columns;       /* P5_0..P5_7 as last driven */
    qemu_irq diode_rows[3];      /* P5_8, P5_9, P5_10 */
};

#define PORT_MASK(port, mask) ((uint32_t)(port) << 16 | (mask))

/* Board pull-ups: inputs the firmware checks whose idle level is high (the GPIO's
 * "pin-idle-high"; every other input reads 0 until driven).
 *
 * P1_6 ("PDV") is IC361's (NJU7704F3) real power-fail/brownout
 * detector output wired directly into the CPU -- confirmed low ==
 * brownout, high == supply healthy (notes/firmware-update.md's
 * main_idle_loop watchdog-reset trace, and independently
 * cross-confirmed 2026-09-08 tracing FUN_2002b29c's own cold-boot
 * branch decision -- both read this exact bit and both need it high
 * for the normal/no-fault path). A real board's supply is healthy by
 * the time firmware runs at all; defaulting every unmodeled GPIO
 * input to 0 (the GPIO model's general, otherwise-correct convention)
 * would read as a permanent brownout condition here, which no real
 * boot ever observes -- so this one pin gets a real, justified
 * exception rather than staying at the generic default.
 *
 * P8_9 ("HSK1") is the DSP's real hardware ready/handshake line, polled by
 * `scif5_wait_hsk1_ready` right after `scif5_dsp_link_driver_init` during cold boot, and
 * separately by the firmware-update DSP/Front-CPU chunk-transfer path
 * (`notes/ic7300-signal-chain.md`'s 27th session traced both) -- two independent call sites
 * agreeing this is a real ready signal, not a guess. A real DSP is presumably already
 * powered and asserting this line well before the main CPU's boot reaches either check, so
 * (like `P1_6` above) this pin gets a justified exception instead of the generic all-zero
 * default -- without it, `scif5_wait_hsk1_ready` never sees it ready and busy-waits its full
 * ~16-minute software timeout instead (see machines/ic7300/README.md's Status section).
 *
 * P8_7 ("RTD") idles at mark until the fake DSP's RTTY demodulator first drives it.
 *
 * P1_7 ("PWRK") is the front-panel power key -- a plain pull-up + switch-to-ground button,
 * confirmed active-low (2026-09-20, see notes/ic7300-signal-chain.md's "PWRK handler
 * located" section and power_state_pwrk_wait_and_bringup's own busy-wait, 0x20029918:
 * `while ((PPR1 & 0x80) != 0) ...`). Idle/unpressed reads high on real hardware; defaulting
 * to the generic all-zero convention here would read as "already pressed" from the very
 * first check, letting that wait loop exit trivially at t=0 instead of genuinely waiting --
 * same justified-exception reasoning as P1_6/P8_9 above. See ic7300_set_pwrk_pressed()
 * for how to actually simulate a live press for testing.
 *
 * P7_11 ("CRXD"/"CBSY", IRQ3 -- see gpio.c's external-IRQ front-end plate comment)
 * idles high/not-busy by default, same "unmodeled real input defaults to its real idle
 * level, not the generic all-zero convention" reasoning as P1_6/P8_9/P1_7 above. See
 * ic7300_set_civ_bus_busy() for how to simulate it going busy. */
static const uint32_t ic7300_pins_idle_high[] = {
    PORT_MASK(1, 0x40),     /* P1_6 PDV */
    PORT_MASK(8, 0x200),    /* P8_9 HSK1 */
    PORT_MASK(8, 0x80),     /* P8_7 RTD */
    PORT_MASK(1, 0x80),     /* P1_7 PWRK */
    PORT_MASK(7, 0x800),    /* P7_11 CBSY */
    /* P6_10 is RxD0 on the same CI-V wire as P7_11 (CRXD/CBSY), so it idles high with it.
     * Left at 0 it read as a shorted [REMOTE] jack: the power-on check at 0x2002ae18 reads
     * PPR6 bit 10 low and MENU+FUNCTION then opened the factory ADJUST MODE (2026-11-22). */
    PORT_MASK(6, 0x400),    /* P6_10 CRXD (RxD0) */
    /* The KEY jack's paddle contacts, active low (2026-11-22): the meter scan reads them as
     * !P2_13 and !P2_12 (0x200b4f1c -> 0x203def4e/4f) and the keyer takes those as dot and
     * dash. Left at 0 they read as a squeezed paddle, and in CW mode the keyer sent
     * alternating elements for ever -- with break-in on, an endless transmission.
     * The service manual agrees: P2_12 is DSHK and P2_13 SKYS, the two contacts of the KEY
     * jack (J201), each pulled up to 3.3 V by 47k (S-15218XZ-C1, pp. 64, 69). Which net is
     * dot and which dash comes from the firmware above; the net names don't settle it. */
    PORT_MASK(2, 0x2000),   /* P2_13 SKYS, paddle dot */
    PORT_MASK(2, 0x1000),   /* P2_12 DSHK, paddle dash */
    /* The [TUNER] jack's START line, inverted (2026-11-23). START is pulled down by R852
     * (1M) and buffered to the CPU through an inverter (IC701 pins 11 -> 10), with R851
     * 47k pulling the CPU side up (S-15218XZ-C1, p. 65): with no AH-4 on the jack, P0_4
     * reads high. tuner_jack_signal_precheck (0x20066154) takes TCON low as "an external
     * tuner is connected", and left at 0 every tuner command -- the TUNER key, CI-V 1C 01
     * -- went to the AH-4 path, so the internal tuner could never be switched on. EKEY
     * (P6_2) is the jack's KEY line through another inverter: idle low, which is right. */
    PORT_MASK(0, 0x10),     /* P0_4 TCON */
};

/* The SSIF word-select pins the FPGA clocks at the 96 kHz I2S frame rate: P2_9 = SSIWS0,
 * P3_5 = SSIF1's WS (gpio.c, "External clock inputs"). RZA1H_SSIF=off keeps them still, so
 * the audio pumps never start. */
#define IC7300_SSIF_FRAME_HZ 96000
static const uint32_t ic7300_ssif_ws_pins[] = { PORT_MASK(2, 0x200), PORT_MASK(3, 0x20) };

/* P7_12 is UDRXD/UDBSY, the CP2102's TXD as the CPU's busy sense (see ic7300_usb_attach). */
#define IC7300_UDBSY PORT_MASK(7, 0x1000)

static void ic7300_set_pin_list(DeviceState *dev, const char *prop, const uint32_t *v, int n)
{
    QList *list = qlist_new();

    for (int i = 0; i < n; i++) {
        qlist_append_int(list, v[i]);
    }
    qdev_prop_set_array(dev, prop, list);
}

/* Live PWRK press/release for testing (2026-09-20) -- not a real hardware input this project
 * has any other way to drive (PPR is read-only to the guest), so a host-side QOM property is
 * the only way to simulate a user physically pressing the button while a boot is running.
 * Toggle via QMP: `qom-set /machine pwrk-pressed true`. Pressing pulls P1_7 low and gives
 * IRQ7 its falling edge -- the firmware's ICR1 configuration fires IRQ7 on the PRESS, not
 * the release (gpio.c's external-IRQ front-end comment). A system reset releases the key,
 * as the GPIO reset puts every pin back to its idle level. (Was a property of the GPIO
 * device, /machine/gpio, until the 2026-11-21 SoC split.) */
static bool ic7300_get_pwrk_pressed(Object *obj, Error **errp)
{
    return IC7300_MACHINE(obj)->pwrk_pressed;
}

static void ic7300_pwrk_drive(IC7300MachineState *m, bool pressed)
{
    m->pwrk_pressed = pressed;
    qemu_set_irq(m->pwrk_pin, !pressed);
    qemu_set_irq(m->pwrk_irq, !pressed);
}

static void ic7300_set_pwrk_pressed(Object *obj, bool pressed, Error **errp)
{
    IC7300MachineState *m = IC7300_MACHINE(obj);

    /* a plain press or release ends any timed hold in progress */
    timer_del(m->pwrk_release);
    ic7300_pwrk_drive(m, pressed);
}

/* A hold of the power key that lasts N ms of guest time (2026-11-22): `qom-set /machine
 * pwrk-hold-ms N` presses now, and a virtual-clock timer releases. Reading it gives the
 * guest ms left of the hold, 0 once released.
 *
 * Why not press and release from the host: every decision the firmware makes about this key
 * is a duration on its own clock. pwrk_irq7_isr wakes from standby only for a press of 90 ms
 * (OSTM1, 0x15f90 us), the release-wait before standby wants 10 ms clear, and the running
 * radio switches off after 50 ticks of its key scan (~1 s, the manual's "hold POWER for 1
 * second"). Under -icount that ISR's busy-wait polls PPR1 so slowly that 1.5 s of wall time
 * was 34 ms of guest time, and the radio stayed off; a hold on the guest's clock is the same
 * length whatever the host does. Same reasoning as the front panel's fpctl "hold". */
static void ic7300_pwrk_release(void *opaque)
{
    ic7300_pwrk_drive(opaque, false);
}

static void ic7300_get_pwrk_hold_ms(Object *obj, Visitor *v, const char *name,
                                    void *opaque, Error **errp)
{
    IC7300MachineState *m = IC7300_MACHINE(obj);
    int64_t left = 0;

    if (timer_pending(m->pwrk_release)) {
        left = (timer_expire_time_ns(m->pwrk_release) -
                qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL)) / SCALE_MS;
    }
    left = MAX(left, 0);
    visit_type_int(v, name, &left, errp);
}

static void ic7300_set_pwrk_hold_ms(Object *obj, Visitor *v, const char *name,
                                    void *opaque, Error **errp)
{
    IC7300MachineState *m = IC7300_MACHINE(obj);
    uint32_t ms;

    if (!visit_type_uint32(v, name, &ms, errp)) {
        return;
    }
    ic7300_pwrk_drive(m, true);
    timer_mod(m->pwrk_release, qemu_clock_get_ms(QEMU_CLOCK_VIRTUAL) + ms);
}

/* Live CI-V-bus-busy assertion for testing (2026-09-20) -- the IRQ3 counterpart to
 * pwrk-pressed above, same rationale. `true` pulls P7_11 low (bus asserted busy), raising
 * IRQ3 on that falling edge; `false` releases it back to idle-high with no interrupt.
 * Since 2026-11-22 it also pulls P6_10 (RxD0): the jack carries one CI-V wire, which reaches
 * the CPU on both pins, so a held-low bus is what a shorting plug in [REMOTE] gives. That
 * is the service manual's route into adjustment mode: hold MENU+FUNCTION and switch on with
 * the line low (0x2002ae18 checks PPR6 bit 10 then), and the firmware sets the same
 * power-on mode (0x203902de = 1, "ADJUST MODE") that CI-V 1A E0 reaches.
 * `qom-set /machine civ-bus-busy true` (then `false`). */
static bool ic7300_get_civ_bus_busy(Object *obj, Error **errp)
{
    return IC7300_MACHINE(obj)->civ_bus_busy;
}

static void ic7300_set_civ_bus_busy(Object *obj, bool busy, Error **errp)
{
    IC7300MachineState *m = IC7300_MACHINE(obj);

    m->civ_bus_busy = busy;
    qemu_set_irq(m->cbsy_pin, !busy);
    qemu_set_irq(m->crxd_pin, !busy);
    qemu_set_irq(m->cbsy_irq, !busy);
}

/* Real GT24C128B parameters (2026-09-10) -- 16KB, 2-byte addressing (via
 * hw/nvram/eeprom_at24c.c's own asize>256-bytes rule), at the real 7-bit I2C address firmware
 * always uses: decompiled `FUN_2001d9bc` (the real STI handler) writes DRT=0xa0 (write) or 0xa1
 * (read) -- 0x50<<1 | R/W -- confirmed directly, not assumed from a datasheet default. */
#define IC7300_EEPROM_I2C_ADDR 0x50
#define IC7300_EEPROM_ROM_SIZE 16384

/* Real RX-8803LC RTC (2026-09-21) -- 7-bit address 0x32, confirmed live via
 * the exact NACKed `i2c_start_transfer(0x32)` the RTC model fixed; matches
 * the Epson datasheet's own default address and this project's earlier
 * IC351/schematic identification (notes/kernel-rtos.md). See rx8803.c. */
#define IC7300_RTC_I2C_ADDR 0x32

/* The I2C slaves: the diode-matrix/settings EEPROM on RIIC2 and the RTC on RIIC1; RIIC0 has
 * nothing fitted, so a transaction there NACKs like real unpopulated hardware.
 *
 * 2026-09-21 (icom-main-idle-loop-not-reached thread, follow-on): riic.c used to attach the
 * EEPROM slave to every RIIC channel's own bus unconditionally -- an already-documented
 * gap (notes/cold-boot-hw-init-sweep.md) that went from cosmetic to a real, live-confirmed
 * bug once `openvg.c` let boot reach `main_idle_loop` for the first time and its own periodic
 * RTC read over RIIC1 started genuinely NACKing (nothing responded at the RTC's own real
 * address, 0x32 -- only the fake EEPROM at 0x50 existed, on every channel). Since the
 * 2026-11-21 SoC split the machine attaches them, and the options that used to be
 * `-global rza1h-riic.image=` and `.eeprom-drive=` are machine properties.
 *
 * EEPROM content: `eeprom-image=FILE` seeds it from a flat image, read once here; the
 * firmware's writes then take effect for the rest of the run but are not saved.
 * `eeprom-drive=ID` (with `-drive if=none,id=ID,format=raw,file=F`) backs it with F
 * instead: at24c loads it at realize and writes the whole image back after every
 * transaction that changed it, so whatever the firmware writes (e.g. its own factory
 * defaults, see tools/build_riic_eeprom_image.py) survives into the file. The drive wins if
 * both are given. With neither, the EEPROM starts blank (all 0x00). The region is not in the
 * EEPROM: the firmware scans the diode matrix every boot and only records the result there
 * (parameter 0x3e44), see ic7300_diode_column(). */
static void ic7300_attach_i2c(IC7300MachineState *m)
{
    I2CBus *eeprom_bus = rza1h_riic_bus(m->soc->riic[2]);

    i2c_slave_create_simple(rza1h_riic_bus(m->soc->riic[1]), "rx8803", IC7300_RTC_I2C_ADDR);

    if (m->eeprom_drive && m->eeprom_drive[0]) {
        BlockBackend *blk = blk_by_name(m->eeprom_drive);
        DeviceState *ee;

        if (!blk) {
            error_report("eeprom-drive: no drive '%s'", m->eeprom_drive);
            exit(1);
        }
        /* TYPE_AT24C_EE is private to eeprom_at24c.c */
        ee = DEVICE(i2c_slave_new("at24c-eeprom", IC7300_EEPROM_I2C_ADDR));
        qdev_prop_set_uint32(ee, "rom-size", IC7300_EEPROM_ROM_SIZE);
        qdev_prop_set_drive_err(ee, "drive", blk, &error_fatal);
        i2c_slave_realize_and_unref(I2C_SLAVE(ee), eeprom_bus, &error_fatal);
    } else {
        g_autofree uint8_t *rom = NULL;
        gsize rom_len = 0;

        if (m->eeprom_image && m->eeprom_image[0]) {
            GError *gerr = NULL;

            if (!g_file_get_contents(m->eeprom_image, (gchar **)&rom, &rom_len, &gerr)) {
                qemu_log_mask(LOG_UNIMP, "eeprom-image: could not read '%s' (%s) -- "
                              "virtual EEPROM will start blank\n",
                              m->eeprom_image, gerr ? gerr->message : "unknown error");
                g_clear_error(&gerr);
                rom = NULL;
                rom_len = 0;
            }
        }
        at24c_eeprom_init_rom(eeprom_bus, IC7300_EEPROM_I2C_ADDR, IC7300_EEPROM_ROM_SIZE,
                              rom, (uint32_t)rom_len);
    }
}

static char *ic7300_get_eeprom_image(Object *obj, Error **errp)
{
    return g_strdup(IC7300_MACHINE(obj)->eeprom_image);
}

static void ic7300_set_eeprom_image(Object *obj, const char *value, Error **errp)
{
    IC7300MachineState *m = IC7300_MACHINE(obj);

    g_free(m->eeprom_image);
    m->eeprom_image = g_strdup(value);
}

static char *ic7300_get_audio_chardev(Object *obj, Error **errp)
{
    return g_strdup(IC7300_MACHINE(obj)->audio_chardev);
}

static void ic7300_set_audio_chardev(Object *obj, const char *value, Error **errp)
{
    IC7300MachineState *m = IC7300_MACHINE(obj);

    g_free(m->audio_chardev);
    m->audio_chardev = g_strdup(value);
}

static char *ic7300_get_rf_chardev(Object *obj, Error **errp)
{
    return g_strdup(IC7300_MACHINE(obj)->rf_chardev);
}

static void ic7300_set_rf_chardev(Object *obj, const char *value, Error **errp)
{
    IC7300MachineState *m = IC7300_MACHINE(obj);

    g_free(m->rf_chardev);
    m->rf_chardev = g_strdup(value);
}

static char *ic7300_get_eeprom_drive(Object *obj, Error **errp)
{
    return g_strdup(IC7300_MACHINE(obj)->eeprom_drive);
}

static void ic7300_set_eeprom_drive(Object *obj, const char *value, Error **errp)
{
    IC7300MachineState *m = IC7300_MACHINE(obj);

    g_free(m->eeprom_drive);
    m->eeprom_drive = g_strdup(value);
}

static void ic7300_reset(void *opaque)
{
    IC7300MachineState *m = opaque;

    m->pwrk_pressed = m->civ_bus_busy = false;
    m->usb_rts = m->usb_dtr = false;
    m->usb_linked = true;       /* UCLKS released, as gpio.c's reset leaves it */
    timer_del(m->pwrk_release);
    m->diode_columns = 0xff;    /* released, as the GPIO reset leaves P5 */
}

/* The CP2102's RTS and DTR as the CPU sees them (2026-11-22): what a PC asserts for USB SEND
 * and USB Keying, which a pseudo-terminal cannot carry (README, "DTR/RTS"). The firmware
 * polls them in its meter scan as plain PPR6 bits, high = asserted (0x200b8180, called from
 * 0x200b4e78 for USB SEND and 0x200b4f14 for USB Keying (CW)): the setting's value 1 (DTR)
 * reads P6_5 and 2 (RTS) reads P6_4. So `usb-rts` drives P6_4 (USSENI on the schematic) and
 * `usb-dtr` P6_5 (USKI). No IRQ: nothing in the firmware takes one from either pin. Low after
 * reset, the deasserted level, which is also what the pins read with nothing driving them. */
static bool ic7300_get_usb_rts(Object *obj, Error **errp)
{
    return IC7300_MACHINE(obj)->usb_rts;
}

static void ic7300_set_usb_rts(Object *obj, bool on, Error **errp)
{
    IC7300MachineState *m = IC7300_MACHINE(obj);

    m->usb_rts = on;
    qemu_set_irq(m->usb_rts_pin, on);
}

/* The USB port's CI-V side (2026-11-23). The CP2102 (IC641) is not a tap on the [REMOTE]
 * wire: its TXD/RXD are SCIF1, the radio's second CI-V UART, and a switch joins it to the
 * [REMOTE] line only when SET > Connectors > CI-V > CI-V USB Port is "Link to [REMOTE]".
 * This follows zarthur's ic-7300_firmware (research/civ-diagnostic-transport.md, MIT), which
 * traced the USB settings to a CI-V receiver on 0xE8007800; checked here in v1.42:
 *   - Pins (S-15218XZ-C1 p. 65, notes/ic7300-signal-chain.md): P6_12 TxD1 -> CP2102 RXD,
 *     CP2102 TXD -> P6_13 RxD1 and P7_12 (one net, UDRXD/UDBSY), P6_11 UCLKS -> IC691, the
 *     TC7W66 analog switch between the CP2102 and the CI-V line.
 *   - 0x20011bb8, called at power-on (0x20029994) and when the menu item changes, reads the
 *     setting (config 0x203de4cc +0x5d; 0 = Link, 1 = Unlink, as CI-V 1A 05 0074 reads it;
 *     zarthur's note names this field's neighbour +0x5e, which is CI-V USB Baud Rate). Unlink: P6_11 low, SCIF1 IRQs (GIC
 *     0xe1-0xe3) on, SCSCR1 |= 0x78, PMC6 bits 12-13 set (SCIF1 owns its pins). Link: P6_11
 *     high, SCIF1 receiver and transmitter off, the pins back to GPIO. The firmware does no
 *     forwarding between the ports either way; linking is the switch.
 *   - SCIF1 frames go through their own FE/FD parser (0x20011618) to the same command
 *     dispatcher as [REMOTE]'s, and the answer back out through SCFTDR1 (0x20011968).
 *     Transceive broadcasts are queued for it only while unlinked (0x2000a98c).
 *   - Echo back is the firmware's: config +0x5f (CI-V USB Echo Back) makes the SCIF1 receiver
 *     copy each byte into a ring that 0x200119bc sends back.
 *   - Before it sends, 0x20012854 checks IRQ4's request flag and P7_12 (PPR7 bit 12) and
 *     holds the answer while the line is low or has just moved, the busy sense the [REMOTE]
 *     driver does on P7_11/IRQ3. ICR1 sets IRQ4 to the falling edge.
 * So: `-serial` number 1 (after the [REMOTE] one) is the CP2102, and this wires its receive
 * line to UDBSY: idle high, pulsed low with an IRQ4 edge by each byte the host sends (scif.c
 * "rxd"), as the 9700's USB port is. With nothing on `-serial` 1 nothing changes: the line
 * stays low and the firmware's answers to USB stay queued, as before.
 * The switch itself is left to the host side: the "usb-linked" property is UCLKS as the CPU
 * drives it, and a host tool (usb_link.py) joins the port to [REMOTE]'s socket while it reads
 * true, because in that position the CP2102 is simply on the bus. A released pin reads high,
 * so this starts true, as gpio.c's outputs do. */
static void ic7300_usb_rxd(void *opaque, int n, int level)
{
    IC7300MachineState *m = opaque;

    qemu_set_irq(m->udbsy_pin, level);
    qemu_set_irq(m->udbsy_irq, level);
}

static void ic7300_usb_uclks(void *opaque, int n, int level)
{
    IC7300_MACHINE(opaque)->usb_linked = level;
}

static bool ic7300_get_usb_linked(Object *obj, Error **errp)
{
    return IC7300_MACHINE(obj)->usb_linked;
}

static void ic7300_usb_attach(IC7300MachineState *m)
{
    RZA1SocState *soc = m->soc;

    m->usb_linked = true;
    qdev_connect_gpio_out_named(soc->gpio, "port6", 11,
                                qemu_allocate_irq(ic7300_usb_uclks, m, 0));
    if (!serial_hd(1)) {
        return;
    }
    m->udbsy_pin = qdev_get_gpio_in_named(soc->gpio, "port7-in", 12);
    m->udbsy_irq = qdev_get_gpio_in_named(soc->gpio, "irq", 4);
    qdev_connect_gpio_out_named(soc->scif[1], "rxd", 0, qemu_allocate_irq(ic7300_usb_rxd, m, 0));
}

static bool ic7300_get_usb_dtr(Object *obj, Error **errp)
{
    return IC7300_MACHINE(obj)->usb_dtr;
}

static void ic7300_set_usb_dtr(Object *obj, bool on, Error **errp)
{
    IC7300MachineState *m = IC7300_MACHINE(obj);

    m->usb_dtr = on;
    qemu_set_irq(m->usb_dtr_pin, on);
}

/* The configuration diode matrix (2026-11-23): 3 rows x 8 columns of diode pads, D401-D423,
 * that tell the firmware which market version the board is (notes/diode-matrix.md). At boot
 * diode_matrix_scan (0x2003bb88) drives P5_0..P5_7 high one at a time and reads the rows on
 * PPR5 bits 8-10; a fitted diode carries the column's level onto its row, so it reads 1. It
 * packs row P5_8 into scan bits 0-7, P5_9 into 8-15 and P5_10 into 16-23, column P5_n at bit
 * n, and D(401 + 3k + r) sits on row r, column k.
 *
 * Until this the rows were unmodelled and read 0: every diode absent, a board no version
 * ships. Absent D401 (bit 0) makes the range builder (0x2003bd80/0x2003be94, r3 = bit 0)
 * drop every segment that starts between 30 and 74.8 MHz, so 50 and 70 MHz were out of
 * range for the VFO, CI-V 05 answered FA and the band keys skipped 6 m; HF was unaffected.
 *
 * Which pads are fitted is the service manual's parts list (S-15218XZ-C1 5-1): D401, D403,
 * D405, D408, D411, D414, D416, D419 and D422 on every version, plus a few per version that
 * pick the region code (D404/D407/D410/D413 through the table at 0x20198a40) and Japan's
 * D420/D423. The region code picks the band plan (notes/band-plans.md); only EUR, ITR and
 * ESP have 70 MHz. The default is EUR, the version a UK radio is. */
#define DIODE(d) (1u << (((d) - 401) % 3 * 8 + ((d) - 401) / 3))
#define DIODES_EVERY_VERSION (DIODE(401) | DIODE(403) | DIODE(405) | DIODE(408) | \
                              DIODE(411) | DIODE(414) | DIODE(416) | DIODE(419) | DIODE(422))

static const struct {
    const char *name;
    uint32_t diodes;            /* beyond DIODES_EVERY_VERSION */
} ic7300_regions[] = {
    { "eur", DIODE(410) | DIODE(417) },                 /* #03, region code 2: HF/50/70 */
    { "usa", 0 },                                       /* #02, region code 0: HF/50 */
    { "jap", DIODE(420) | DIODE(423) },                 /* #01, region code 0 */
    { "itr", DIODE(407) | DIODE(417) },                 /* #05, region code 3: HF/50/70 */
    { "esp", DIODE(407) | DIODE(413) | DIODE(417) },    /* #06, region code 4: HF/50/70 */
    { "tpe", DIODE(407) | DIODE(410) },                 /* #07, region code 5 */
    { "kor", DIODE(407) | DIODE(410) | DIODE(413) },    /* #08, region code 6 */
    { "exp", DIODE(404) | DIODE(413) },                 /* #12, region code 7 */
};

static uint32_t ic7300_diodes(IC7300MachineState *m)
{
    if (m->diodes_set) {
        return m->diodes;
    }
    for (int i = 0; i < ARRAY_SIZE(ic7300_regions); i++) {
        if (!g_strcmp0(m->region, ic7300_regions[i].name)) {
            return DIODES_EVERY_VERSION | ic7300_regions[i].diodes;
        }
    }
    return DIODES_EVERY_VERSION | ic7300_regions[0].diodes;
}

/* A column changed: each row reads high when any column driven high has a diode to it. The
 * GPIO model signals a released pin as high, so with P5 all inputs (after reset) every column
 * counts; the firmware sets them to outputs before it scans, and the GPIO reset puts the rows
 * back to 0 on its own. */
static void ic7300_diode_column(void *opaque, int n, int level)
{
    IC7300MachineState *m = opaque;
    uint32_t fitted = ic7300_diodes(m);

    m->diode_columns = deposit32(m->diode_columns, n, 1, !!level);
    for (int row = 0; row < 3; row++) {
        qemu_set_irq(m->diode_rows[row], !!((fitted >> (row * 8)) & m->diode_columns));
    }
}

static char *ic7300_get_region(Object *obj, Error **errp)
{
    return g_strdup(IC7300_MACHINE(obj)->region);
}

static void ic7300_set_region(Object *obj, const char *value, Error **errp)
{
    IC7300MachineState *m = IC7300_MACHINE(obj);

    for (int i = 0; i < ARRAY_SIZE(ic7300_regions); i++) {
        if (!g_strcmp0(value, ic7300_regions[i].name)) {
            g_free(m->region);
            m->region = g_strdup(value);
            return;
        }
    }
    error_setg(errp, "region '%s': expected eur, usa, jap, itr, esp, tpe, kor or exp", value);
}

/* The fitted diodes as scan bits (bit = 8 * row + column, as above), for a board no version
 * ships -- the "open TX" mod removes D422, for instance. Reads back what the matrix holds. */
static void ic7300_get_diodes(Object *obj, Visitor *v, const char *name, void *opaque,
                              Error **errp)
{
    uint32_t d = ic7300_diodes(IC7300_MACHINE(obj));

    visit_type_uint32(v, name, &d, errp);
}

static void ic7300_set_diodes(Object *obj, Visitor *v, const char *name, void *opaque,
                              Error **errp)
{
    IC7300MachineState *m = IC7300_MACHINE(obj);
    uint32_t d;

    if (visit_type_uint32(v, name, &d, errp)) {
        m->diodes = d & 0xffffff;
        m->diodes_set = true;
    }
}

/* The virtual DSP-link responder's hook (dsp.c, 2026-09-09, sixth
 * pass) -- a genuine, previously-unmodeled hardware register
 * scif5_arm_retry_timer/scif5_bitrev_transmit_word both reprogram, reached
 * two independent ways in the firmware (DAT_200b1c98+0x120 and
 * DAT_200b1c8c-0x2e0 -- same physical address, confirmed live). It sits
 * inside the GPIO block's window and is mapped over it; see dsp.c's own
 * comment for the full derivation. */
#define IC7300_DSP_RETRY_ARM_BASE 0xFCFE3120

static void ic7300_init(MachineState *machine)
{
    IC7300MachineState *m = IC7300_MACHINE(machine);
    RZA1SocState *soc;

    soc = RZA1_SOC(object_new(TYPE_RZA1_SOC));
    m->soc = soc;
    object_property_add_child(OBJECT(machine), "soc", OBJECT(soc));
    object_unref(OBJECT(soc));
    object_property_set_link(OBJECT(soc), "ram", OBJECT(machine->ram), &error_abort);
    qdev_prop_set_string(DEVICE(soc), "cpu-type", machine->cpu_type);

    {
        /* UDBSY idles high only with something on the USB port's CI-V side, see
         * ic7300_usb_attach(): without it the line reads low, as it always has here. */
        uint32_t pins[ARRAY_SIZE(ic7300_pins_idle_high) + 1];
        int n = ARRAY_SIZE(ic7300_pins_idle_high);

        memcpy(pins, ic7300_pins_idle_high, sizeof(ic7300_pins_idle_high));
        if (serial_hd(1)) {
            pins[n++] = IC7300_UDBSY;
        }
        ic7300_set_pin_list(soc->gpio, "pin-idle-high", pins, n);
    }
    ic7300_set_pin_list(soc->gpio, "clock-pins", ic7300_ssif_ws_pins,
                        ARRAY_SIZE(ic7300_ssif_ws_pins));
    if (!g_strcmp0(getenv("RZA1H_SSIF"), "off")) {
        qdev_prop_set_uint32(soc->gpio, "clock-hz", 0);
    } else {
        qdev_prop_set_uint32(soc->gpio, "clock-hz", IC7300_SSIF_FRAME_HZ);
    }

    /* The SCIF peers: the front panel on SCIF3 and the IF-DSP's command link on SCIF5
     * (frontpanel.c, dsp.c); the DSP is also the SSIF's peer, the audio link. Created before the SoC is realized, because a SCIF takes its
     * peer at realize; realized after it, because they answer through it. The CI-V jack on
     * SCIF0 is a single wire, so every byte sent comes back ("echo", scif.c). */
    m->frontpanel = qdev_new(TYPE_IC7300_FRONTPANEL);
    object_property_add_child(OBJECT(machine), "frontpanel", OBJECT(m->frontpanel));
    object_unref(OBJECT(m->frontpanel));
    object_property_set_link(OBJECT(m->frontpanel), "scif", OBJECT(soc->scif[3]),
                             &error_abort);
    object_property_set_link(OBJECT(soc->scif[3]), "peer", OBJECT(m->frontpanel),
                             &error_abort);
    qdev_prop_set_bit(m->frontpanel, "raw", m->fp_raw);

    m->dsp = qdev_new(TYPE_IC7300_DSP);
    object_property_add_child(OBJECT(machine), "dsp", OBJECT(m->dsp));
    object_unref(OBJECT(m->dsp));
    object_property_set_link(OBJECT(m->dsp), "scif", OBJECT(soc->scif[5]), &error_abort);
    object_property_set_link(OBJECT(soc->scif[5]), "peer", OBJECT(m->dsp), &error_abort);
    object_property_set_link(OBJECT(soc->ssif), "peer", OBJECT(m->dsp), &error_abort);
    qdev_prop_set_bit(m->dsp, "raw", m->dsp_raw);

    /* The tuner unit is SCIF7's peer (TDAT/TCLK, tuner.c), so it too is created before the
     * SoC is realized; the serial bus it reads IREFV from comes first. */
    m->bus = qdev_new(TYPE_IC7300_SR595);
    object_property_add_child(OBJECT(machine), "sr595", OBJECT(m->bus));
    object_unref(OBJECT(m->bus));
    m->tuner = qdev_new(TYPE_IC7300_TUNER);
    object_property_add_child(OBJECT(machine), "tuner", OBJECT(m->tuner));
    object_unref(OBJECT(m->tuner));
    object_property_set_link(OBJECT(m->tuner), "bus", OBJECT(m->bus), &error_abort);
    object_property_set_link(OBJECT(soc->scif[7]), "peer", OBJECT(m->tuner), &error_abort);
    /* The speaker output is named by a machine property rather than found by a fixed id, as
     * fpctl is: it is opt-in, and a typo should fail loudly instead of leaving a page that
     * plays nothing. */
    if (m->audio_chardev) {
        Chardev *chr = qemu_chr_find(m->audio_chardev);

        if (!chr) {
            error_report("audio-chardev: no -chardev with id '%s'", m->audio_chardev);
            exit(1);
        }
        qdev_prop_set_chr(m->dsp, "audio", chr);
    }

    qdev_prop_set_bit(soc->scif[0], "echo", true);

    /* The boot flash on SPIBSC0: IC391, an EN25Q64 (8 MiB, JEDEC ID 1C 70 17). Nothing is
     * fitted on SPIBSC1. */
    qdev_prop_set_uint32(soc->spibsc[0], "flash-size", 8 * MiB);
    qdev_prop_set_uint32(soc->spibsc[0], "jedec-id", 0x1c7017);
    /* Same 480x272 panel as the 9700: v1.42 writes its base plane's GR2_AB3/AB2 active start at
     * x=35, y=12 (the panel active-area origin), so VDC5 positions planes from there. */
    qdev_prop_set_int32(soc->vdc5, "panel-origin-x", 35);
    qdev_prop_set_int32(soc->vdc5, "panel-origin-y", 12);

    qdev_realize(DEVICE(soc), NULL, &error_fatal);

    /* soc->sysmem exists once the SoC is realized */
    object_property_set_link(OBJECT(m->dsp), "memory", OBJECT(soc->sysmem), &error_abort);
    object_property_set_link(OBJECT(m->frontpanel), "memory", OBJECT(soc->sysmem),
                             &error_abort);
    sysbus_realize(SYS_BUS_DEVICE(m->frontpanel), &error_fatal);
    sysbus_realize(SYS_BUS_DEVICE(m->dsp), &error_fatal);
    /* The front-panel control socket (hw/parts/fpctl.c, ic7300_fpctl.c; tools/fp.py,
     * webpanel.py): `-chardev socket,id=fpctl,...`. */
    if (qemu_chr_find("fpctl")) {
        ic7300_fpctl_attach(OBJECT(machine), qemu_chr_find("fpctl"), m->frontpanel, m->dsp);
    }

    if (!machine->kernel_filename) {
        error_report("use -kernel to point at a flat flash image built by "
                     "machines/ic7300/tools/build_flash.py");
        exit(1);
    }
    if (rom_add_file_fixed(machine->kernel_filename, RZA1H_FLASH_BASE, -1) < 0) {
        error_report("could not load flash image '%s'", machine->kernel_filename);
        exit(1);
    }

    ic7300_attach_i2c(m);

    /* The band-scope FPGA (IC1351) on RSPI2, selected by its SSL0 (fake_fpga.c). */
    {
        SSIBus *spi = rza1h_rspi_bus(soc->rspi[2]);
        DeviceState *fpga = ssi_create_peripheral(spi, TYPE_IC7300_FPGA);

        qdev_connect_gpio_out_named(soc->rspi[2], "ssl", 0,
                                    qdev_get_gpio_in_named(fpga, SSI_GPIO_CS, 0));

        /* A live receiver feeding the DSP and this FPGA (rf.c); opt-in like the speaker. */
        if (m->rf_chardev) {
            Chardev *chr = qemu_chr_find(m->rf_chardev);
            DeviceState *rf = qdev_new(TYPE_IC7300_RF);

            if (!chr) {
                error_report("rf-chardev: no -chardev with id '%s'", m->rf_chardev);
                exit(1);
            }
            object_property_add_child(OBJECT(machine), "rf", OBJECT(rf));
            qdev_prop_set_chr(rf, "chardev", chr);
            object_property_set_link(OBJECT(rf), "dsp", OBJECT(m->dsp), &error_abort);
            object_property_set_link(OBJECT(rf), "fpga", OBJECT(fpga), &error_abort);
            object_property_set_link(OBJECT(rf), "memory", OBJECT(soc->sysmem), &error_abort);
            qdev_realize_and_unref(rf, NULL, &error_fatal);
        }
    }

    /* Raw mode frames the DSP link by its frame-sync pins instead (dsp.c "Raw answer mode"):
     * the hook would swallow the PSR8 writes that drive them, so it isn't mapped, and DCSX
     * (P8_12) and DCSR (P8_13) go to the DSP as on the board. */
    if (m->dsp_raw) {
        qdev_connect_gpio_out_named(soc->gpio, "port8", 12,
                                    qdev_get_gpio_in_named(m->dsp, "dcsx", 0));
        qdev_connect_gpio_out_named(soc->gpio, "port8", 13,
                                    qdev_get_gpio_in_named(m->dsp, "dcsr", 0));
    } else {
        rza1_soc_map(soc, m->dsp, 0, IC7300_DSP_RETRY_ARM_BASE, 0);
    }

    /* the fake DSP's RTTY demodulator drives P8_7 (RTD) */
    qdev_connect_gpio_out_named(m->dsp, "rtd", 0,
                                qdev_get_gpio_in_named(soc->gpio, "port8-in", 7));

    /* Power key: P1_7, and IRQ7 for the press. CI-V busy: P7_11 and IRQ3, and P6_10. */
    m->pwrk_pin = qdev_get_gpio_in_named(soc->gpio, "port1-in", 7);
    m->pwrk_irq = qdev_get_gpio_in_named(soc->gpio, "irq", 7);
    m->cbsy_pin = qdev_get_gpio_in_named(soc->gpio, "port7-in", 11);
    m->cbsy_irq = qdev_get_gpio_in_named(soc->gpio, "irq", 3);
    m->crxd_pin = qdev_get_gpio_in_named(soc->gpio, "port6-in", 10);
    m->usb_rts_pin = qdev_get_gpio_in_named(soc->gpio, "port6-in", 4);
    m->usb_dtr_pin = qdev_get_gpio_in_named(soc->gpio, "port6-in", 5);
    ic7300_usb_attach(m);
    m->pwrk_release = timer_new_ms(QEMU_CLOCK_VIRTUAL, ic7300_pwrk_release, m);
    qemu_register_reset(ic7300_reset, m);

    /* The serial bus on P2_0..P2_5 and DRESH on P2_7 (sr595.c), and the tuner unit on
     * P7_1..P7_9 and AN6/AN7 (tuner.c): TSTB1, TSTB2, TSTB3, TSTB4 and TOE are P7_1, P7_2,
     * P7_5, P7_6 and P7_7; PHASEI and IMPI come back on P7_8 and P7_9 (S-15218XZ-C1, p. 64).
     * The PA model reads POCV and NASBS from the bus and sends its power through the
     * tuner. */
    qdev_realize(m->bus, NULL, &error_fatal);
    for (int i = 0; i < 6; i++) {
        qdev_connect_gpio_out_named(soc->gpio, "port2", i, qdev_get_gpio_in(m->bus, i));
    }
    qdev_connect_gpio_out_named(soc->gpio, "port2", 7, qdev_get_gpio_in(m->bus, 6));
    qdev_realize(m->tuner, NULL, &error_fatal);
    {
        static const int tuner_pins[] = { 1, 2, 5, 6, 7 };

        for (int i = 0; i < ARRAY_SIZE(tuner_pins); i++) {
            qdev_connect_gpio_out_named(soc->gpio, "port7", tuner_pins[i],
                                        qdev_get_gpio_in(m->tuner, i));
        }
    }
    qdev_connect_gpio_out_named(m->tuner, "phasei", 0,
                                qdev_get_gpio_in_named(soc->gpio, "port7-in", 8));
    qdev_connect_gpio_out_named(m->tuner, "impi", 0,
                                qdev_get_gpio_in_named(soc->gpio, "port7-in", 9));
    ic7300_dsp_attach_board(m->dsp, m->bus, m->tuner);

    /* The diode matrix: columns P5_0..P5_7 in, rows P5_8..P5_10 out. */
    m->diode_columns = 0xff;
    for (int i = 0; i < 3; i++) {
        m->diode_rows[i] = qdev_get_gpio_in_named(soc->gpio, "port5-in", 8 + i);
    }
    for (int i = 0; i < 8; i++) {
        qdev_connect_gpio_out_named(soc->gpio, "port5", i,
                                    qemu_allocate_irq(ic7300_diode_column, m, i));
    }
}

/* Guest virtual time in ms, read-only (2026-11-22, as the IC-705 machine has). Tools that
 * wait for the radio -- regress_boot.sh's screenshot above all -- wait on this rather than
 * the host clock: on a loaded workstation 40 s of wall time once left the radio still on its
 * splash, and the check failed for a reason that had nothing to do with the change. */
static void ic7300_get_vclock_ms(Object *obj, Visitor *v, const char *name, void *opaque,
                                 Error **errp)
{
    int64_t ms = qemu_clock_get_ms(QEMU_CLOCK_VIRTUAL);

    visit_type_int(v, name, &ms, errp);
}

/* fp-raw (2026-12-26): for a guest that runs its own SCIF3 driver rather than stock's
 * (OpenHamShack). Fixed at machine creation, since the panel is built with it; off keeps the
 * stock shortcut that the firmware's boot and regress_boot.sh are pinned to. */
static bool ic7300_get_fp_raw(Object *obj, Error **errp)
{
    return IC7300_MACHINE(obj)->fp_raw;
}

static void ic7300_set_fp_raw(Object *obj, bool on, Error **errp)
{
    IC7300_MACHINE(obj)->fp_raw = on;
}

/* dsp-raw (2026-12-26): for a guest that runs its own SCIF5 driver rather than stock's
 * (OpenHamShack). Fixed at machine creation, since the board is wired by it; off keeps the
 * stock shortcut that the firmware's boot and regress_boot.sh are pinned to. */
static bool ic7300_get_dsp_raw(Object *obj, Error **errp)
{
    return IC7300_MACHINE(obj)->dsp_raw;
}

static void ic7300_set_dsp_raw(Object *obj, bool on, Error **errp)
{
    IC7300_MACHINE(obj)->dsp_raw = on;
}

static void ic7300_machine_class_init(ObjectClass *oc, const void *data)
{
    MachineClass *mc = MACHINE_CLASS(oc);

    mc->desc = "Icom IC-7300 (Renesas RZ/A1H; research, incomplete)";
    mc->init = ic7300_init;
    mc->default_cpu_type = ARM_CPU_TYPE_NAME("cortex-a9");
    mc->max_cpus = 1;
    mc->default_cpus = 1;
    mc->default_ram_size = RZA1H_RAM_SIZE;
    mc->default_ram_id = "rza1h.ram";

    object_class_property_add_str(oc, "eeprom-image", ic7300_get_eeprom_image,
                                  ic7300_set_eeprom_image);
    object_class_property_set_description(oc, "eeprom-image",
                                          "Flat image to seed the RIIC2 EEPROM from");
    object_class_property_add_str(oc, "eeprom-drive", ic7300_get_eeprom_drive,
                                  ic7300_set_eeprom_drive);
    object_class_property_set_description(oc, "eeprom-drive",
                                          "-drive id backing the RIIC2 EEPROM (persistent)");
    object_class_property_add_str(oc, "audio-chardev", ic7300_get_audio_chardev,
                                  ic7300_set_audio_chardev);
    object_class_property_set_description(oc, "audio-chardev",
                                          "-chardev id for the speaker: s16le mono 48 kHz PCM");
    object_class_property_add_str(oc, "rf-chardev", ic7300_get_rf_chardev,
                                  ic7300_set_rf_chardev);
    object_class_property_set_description(oc, "rf-chardev",
                                          "-chardev id a live receiver streams into (rf.c)");
    object_class_property_add_bool(oc, "pwrk-pressed", ic7300_get_pwrk_pressed,
                                   ic7300_set_pwrk_pressed);
    object_class_property_set_description(oc, "pwrk-pressed",
                                          "Hold the front-panel power key (P1_7, IRQ7)");
    object_class_property_add(oc, "pwrk-hold-ms", "uint32", ic7300_get_pwrk_hold_ms,
                              ic7300_set_pwrk_hold_ms, NULL, NULL);
    object_class_property_set_description(oc, "pwrk-hold-ms",
                                          "Hold the power key for N ms of guest time");
    object_class_property_add(oc, "vclock-ms", "int", ic7300_get_vclock_ms, NULL, NULL, NULL);
    object_class_property_set_description(oc, "vclock-ms", "Guest virtual time, ms (read-only)");
    object_class_property_add_bool(oc, "civ-bus-busy", ic7300_get_civ_bus_busy,
                                   ic7300_set_civ_bus_busy);
    object_class_property_set_description(oc, "civ-bus-busy",
                                          "Hold the CI-V jack's line low (P7_11 + IRQ3, P6_10)");
    object_class_property_add_bool(oc, "usb-rts", ic7300_get_usb_rts, ic7300_set_usb_rts);
    object_class_property_set_description(oc, "usb-rts", "Assert the USB port's RTS (P6_4)");
    object_class_property_add_bool(oc, "usb-dtr", ic7300_get_usb_dtr, ic7300_set_usb_dtr);
    object_class_property_set_description(oc, "usb-dtr", "Assert the USB port's DTR (P6_5)");
    object_class_property_add_bool(oc, "usb-linked", ic7300_get_usb_linked, NULL);
    object_class_property_set_description(oc, "usb-linked",
                                          "CI-V USB Port is Link to [REMOTE] (UCLKS, P6_11)");
    object_class_property_add_str(oc, "region", ic7300_get_region, ic7300_set_region);
    object_class_property_set_description(oc, "region",
                                          "Market version the diode matrix says: eur (default), "
                                          "usa, jap, itr, esp, tpe, kor, exp");
    object_class_property_add(oc, "diodes", "uint32", ic7300_get_diodes, ic7300_set_diodes,
                              NULL, NULL);
    object_class_property_set_description(oc, "diodes",
                                          "Fitted matrix diodes as scan bits (overrides region)");
    object_class_property_add_bool(oc, "fp-raw", ic7300_get_fp_raw, ic7300_set_fp_raw);
    object_class_property_set_description(oc, "fp-raw",
                                          "Front panel sends whole frames as SCIF3 bytes and "
                                          "writes no guest RAM (for a guest with its own "
                                          "driver; stock firmware needs off)");
    object_class_property_add_bool(oc, "dsp-raw", ic7300_get_dsp_raw, ic7300_set_dsp_raw);
    object_class_property_set_description(oc, "dsp-raw",
                                          "DSP answers as real SCIF5 bytes framed by the "
                                          "DCSX pin, and writes no guest RAM (for a guest "
                                          "with its own driver)");
}

static void ic7300_machine_instance_init(Object *obj)
{
    IC7300_MACHINE(obj)->region = g_strdup("eur");
}

/* arm_machine_interfaces (what DEFINE_MACHINE_ARM uses) -- confirmed necessary
 * by directly tracing why a plain DEFINE_MACHINE-registered "rz-a1h-machine"
 * QOM type was real (present in `qom-list-types implements=machine`) but
 * invisible to `-M help`/`-M rz-a1h`: qemu-system-arm's machine lookup
 * (system/vl.c's find_machine(), via target_machine_typename()) walks
 * TYPE_TARGET_ARM_MACHINE specifically, not plain TYPE_MACHINE -- every
 * real ARM board in this QEMU tree uses that interface. A full TypeInfo rather than the macro
 * because this machine has its own instance state. See include/hw/arm/machines-qom.h. */
static const TypeInfo ic7300_machine_info = {
    .name          = TYPE_IC7300_MACHINE,
    .parent        = TYPE_MACHINE,
    .instance_size = sizeof(IC7300MachineState),
    .class_init    = ic7300_machine_class_init,
    .instance_init = ic7300_machine_instance_init,
    .interfaces    = arm_machine_interfaces,
};

static void ic7300_machine_register_types(void)
{
    type_register_static(&ic7300_machine_info);
}

type_init(ic7300_machine_register_types)
