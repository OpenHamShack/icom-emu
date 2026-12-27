/*
 * Icom IC-9700 machine ("icom-ic9700"): the RZ/A1H SoC (hw/rza1/rza1_soc.c,
 * the R7S721001 here) plus the IC-9700's board.
 *
 * Everything below was found by booting the official 9700E150 and reading
 * what it touches; notes/bring-up.md has the evidence for each item.
 *   - Boot flash IC181: S25FL127S, 16 MiB, JEDEC 01 20 18, on SPIBSC0.
 *   - Config flash IC331 (FPGA bitstream, DV-DSP image) on SPIBSC1, window
 *     0x1C000000. Unbacked unless "config-flash" names an image.
 *   - CS3 SDRAM, IC102 MT48LC4M16A2P: 8 MiB at 0x0C000000.
 *   - CS2 at 0x08000000: the CPLD's register block (ic9700_cs2.c), which
 *     carries the FPGA configuration handshake and the DV DSP's request.
 *   - DV DSP (TI C5517) on RSPI0 (ic9700_dvdsp.c).
 *   - The FPGA's end of the SSIF audio links (ic9700_audio.c): receive audio in,
 *     transmit audio out, as /machine/audio.
 *   - Front unit on SCIF4 (ic9700_front.c): answers the identify and reports
 *     keys, knobs and touch, worked through `-chardev socket,id=fpctl,...`.
 *     front-cpu=external leaves SCIF4 to the fifth -serial instead
 *     (tools/front_cpu.py, the protocol reference).
 *   - EEPROMs IC191/IC192, GT24C1024 (128 KiB each) on RIIC0. A 1 Mbit part
 *     takes address bit 16 in its I2C address, so they answer at 0x50-0x53
 *     as four 64 KiB halves. Seeded 0xFF, as a factory-blank part reads.
 *     The firmware stalls in an EEPROM wait (main @0x2004f4c4) without them.
 *     It also reads them by bit-banging RIIC0's own pins (SCL P1_0, SDA P1_1),
 *     answered by hw/parts' i2c-gpio-bitbang.
 *   - RTC IC251, RX-8803, on RIIC1 at 0x32 (hw/parts/rx8803.c), as on the 7300.
 *   - Power key: P1_5, active low, on external IRQ5. The firmware also wants
 *     P4_11 high before it accepts a press.
 *   - LAN: the SoC's ETHER (hw/rza1/ether.c) with IC1901, a LAN8710A PHY at MDIO address 0
 *     (hw/parts/lan8710.c), reset LAN_RSTL on P9_0. The cable is a QEMU NIC:
 *     -nic user,model=rza1h-ether,... (notes/bring-up.md gate 27).
 * SPDX-License-Identifier: GPL-2.0-or-later
 */
#include "qemu/osdep.h"
#include "qemu/units.h"
#include "qapi/visitor.h"
#include "qapi/error.h"
#include "qobject/qlist.h"
#include "qemu/error-report.h"
#include "hw/core/boards.h"
#include "hw/core/irq.h"
#include "hw/core/loader.h"
#include "hw/core/qdev-properties.h"
#include "hw/core/sysbus.h"
#include "hw/ssi/ssi.h"
#include "hw/i2c/i2c.h"
#include "hw/nvram/eeprom_at24c.h"
#include "system/block-backend-global-state.h"
#include "hw/arm/machines-qom.h"
#include "system/reset.h"
#include "chardev/char.h"
#include "hw/core/qdev-properties-system.h"
#include "target/arm/cpu-qom.h"
#include "system/cpu-timers.h"

#include "rza1_soc.h"
#include "ic9700.h"

#define TYPE_IC9700_MACHINE MACHINE_TYPE_NAME("icom-ic9700")
OBJECT_DECLARE_SIMPLE_TYPE(IC9700MachineState, IC9700_MACHINE)

struct IC9700MachineState {
    MachineState parent_obj;
    RZA1SocState *soc;
    MemoryRegion sdram;
    MemoryRegion config_flash;
    char *config_flash_file;
    char *subcpu_script;
    uint32_t subcpu_period_ms;
    uint32_t rt_hold_us;
    bool pwrk_pressed;
    qemu_irq pwrk_pin, pwrk_irq;
    /* The CI-V busy-sense nets, port bit then IRQ pin: [REMOTE] (P3_0, IRQ2), USB (P4_8, IRQ0) */
    qemu_irq civ_sense[2][2];
    char *front_cpu;
};

#define PORT_MASK(port, mask) ((uint32_t)(port) << 16 | (mask))

/* Inputs whose idle level is high. P1_5 is the power key (pull-up, switch to
 * ground): low at power-up holds the firmware in its 10 ms "key released"
 * debounce (main @0x20068aac). P4_11 must read high for the IRQ5 handler to
 * accept a press (main @0x20068940); its net is not identified yet. */
static const uint32_t ic9700_pins_idle_high[] = {
    PORT_MASK(1, 0x20),     /* P1_5 PWRK */
    PORT_MASK(4, 0x800),    /* P4_11 */
    PORT_MASK(0, 0x20),     /* P0_5 CPLD_INT: the SCIF3 unit's ready line, ic9700_scif3unit.c */
    PORT_MASK(5, 0x10),     /* P5_4 RxD3: idle high, held low by that unit for a reply */
    PORT_MASK(1, 0x03),     /* P1_0 SCL, P1_1 SDA: the EEPROM bus, pulled up; bit-banged too */
    /* The two CI-V ports' bus-sense inputs (2026-11-22). Each CI-V driver refuses to start a
     * reply while its line reads low (busy), so with these at 0 the radio parsed and answered
     * every command into its reply buffer and never sent a byte. [REMOTE] on SCIF2: P3_0
     * (CBSY), read at 0x2001fd9c, with the IRQ2 flag (IRQRR bit 2) as the "bus moved" latch.
     * USB on SCIF0: P4_8 (UDBSY), read at 0x200206c8 and 0x20021e34, with IRQ0. */
    PORT_MASK(3, 0x01),     /* P3_0 CBSY, [REMOTE] */
    PORT_MASK(4, 0x100),    /* P4_8 UDBSY, USB CI-V */
};

#define IC9700_SSIF_FRAME_HZ 96000
static const uint32_t ic9700_ssif_ws_pins[] = { PORT_MASK(2, 0x200) };    /* P2_9 */

static bool ic9700_get_pwrk_pressed(Object *obj, Error **errp)
{
    return IC9700_MACHINE(obj)->pwrk_pressed;
}

/* `qom-set /machine pwrk-pressed true`: the firmware wants it held 90 ms. */
static void ic9700_set_pwrk_pressed(Object *obj, bool pressed, Error **errp)
{
    IC9700MachineState *m = IC9700_MACHINE(obj);

    m->pwrk_pressed = pressed;
    qemu_set_irq(m->pwrk_pin, !pressed);
    qemu_set_irq(m->pwrk_irq, !pressed);
}

/* The front unit's power key (ic9700_front.c "pwrk", 1 = pressed): the same as the property. */
static void ic9700_front_pwrk(void *opaque, int n, int level)
{
    ic9700_set_pwrk_pressed(OBJECT(opaque), level, NULL);
}

static char *ic9700_get_front_cpu(Object *obj, Error **errp)
{
    return g_strdup(IC9700_MACHINE(obj)->front_cpu);
}

static void ic9700_set_front_cpu(Object *obj, const char *v, Error **errp)
{
    IC9700MachineState *m = IC9700_MACHINE(obj);

    if (strcmp(v, "builtin") && strcmp(v, "external")) {
        error_setg(errp, "front-cpu must be builtin or external");
        return;
    }
    g_free(m->front_cpu);
    m->front_cpu = g_strdup(v);
}

static char *ic9700_get_config_flash(Object *obj, Error **errp)
{
    return g_strdup(IC9700_MACHINE(obj)->config_flash_file);
}

static void ic9700_set_config_flash(Object *obj, const char *v, Error **errp)
{
    IC9700MachineState *m = IC9700_MACHINE(obj);

    g_free(m->config_flash_file);
    m->config_flash_file = g_strdup(v);
}

static char *ic9700_get_subcpu_script(Object *obj, Error **errp)
{
    return g_strdup(IC9700_MACHINE(obj)->subcpu_script ?: "");
}

static void ic9700_set_subcpu_script(Object *obj, const char *v, Error **errp)
{
    IC9700MachineState *m = IC9700_MACHINE(obj);

    g_free(m->subcpu_script);
    m->subcpu_script = g_strdup(v);
}

static void ic9700_get_subcpu_period(Object *obj, Visitor *v, const char *name,
                                     void *opaque, Error **errp)
{
    visit_type_uint32(v, name, &IC9700_MACHINE(obj)->subcpu_period_ms, errp);
}

static void ic9700_get_rt_hold(Object *obj, Visitor *v, const char *name,
                               void *opaque, Error **errp)
{
    visit_type_uint32(v, name, &IC9700_MACHINE(obj)->rt_hold_us, errp);
}

static void ic9700_set_rt_hold(Object *obj, Visitor *v, const char *name,
                               void *opaque, Error **errp)
{
    visit_type_uint32(v, name, &IC9700_MACHINE(obj)->rt_hold_us, errp);
}

static void ic9700_set_subcpu_period(Object *obj, Visitor *v, const char *name,
                                     void *opaque, Error **errp)
{
    visit_type_uint32(v, name, &IC9700_MACHINE(obj)->subcpu_period_ms, errp);
}

/* A CI-V port's receive wire, as SCIF "rxd" reports it, reaches the CPU twice more: a port
 * bit the driver reads as "bus busy" and an IRQ pin. The IRQ is what wakes the radio from
 * standby (ICR1 is all low-level there, 0x20068c18), so CI-V 18 01 can switch it on; when
 * on, the drivers read the IRQRR flag as "the bus moved" and hold their reply back. */
static void ic9700_civ_rxd(void *opaque, int n, int level)
{
    IC9700MachineState *m = opaque;

    qemu_set_irq(m->civ_sense[n][0], level);
    qemu_set_irq(m->civ_sense[n][1], level);
}

static void ic9700_reset(void *opaque)
{
    IC9700_MACHINE(opaque)->pwrk_pressed = false;
}

static void ic9700_set_pin_list(DeviceState *dev, const char *prop, const uint32_t *v, int n)
{
    QList *list = qlist_new();

    for (int i = 0; i < n; i++) {
        qlist_append_int(list, v[i]);
    }
    qdev_prop_set_array(dev, prop, list);
}

/*
 * The units' versions must be the ones the main firmware in the flash image expects
 * (bring-up.md gate 14); every Icom release pairs main with its own sub CPU and FPGA
 * versions, given in the update file's header (build_flash.py --json prints them).
 * The defaults are 9700E150's. Setting them here unconditionally would overwrite a
 * -global, which qdev applies when the device is created, so only fill an unset one:
 *   -global ic9700-fpga.fpga-version=3.08 -global ic9700-scif3-unit.version-a=...
 */
static void ic9700_default_str(DeviceState *dev, const char *prop, const char *v)
{
    g_autofree char *cur = object_property_get_str(OBJECT(dev), prop, &error_abort);

    if (!cur || !*cur) {
        qdev_prop_set_string(dev, prop, v);
    }
}

static void ic9700_init(MachineState *machine)
{
    IC9700MachineState *m = IC9700_MACHINE(machine);
    RZA1SocState *soc;
    DeviceState *cs2, *fpga, *dvdsp, *unit3, *audio, *front = NULL;

    /* Real time (-icount off): the clock may not run more than rt-hold-us ahead of a vCPU
     * the host is not running (qemu/patches/rt-clock-hold.patch). Without it, a loaded host
     * crashes this firmware: every timer that came due while QEMU was descheduled fires at
     * once, and a few such bursts leave a task resuming with another context's CPSR
     * (notes/bring-up.md gate 29). No effect under -icount. Set before the SoC exists, so
     * no device has read the clock yet. */
    cpu_clock_set_rt_hold((int64_t)m->rt_hold_us * 1000);

    soc = RZA1_SOC(object_new(TYPE_RZA1_SOC));
    m->soc = soc;
    object_property_add_child(OBJECT(machine), "soc", OBJECT(soc));
    object_unref(OBJECT(soc));
    object_property_set_link(OBJECT(soc), "ram", OBJECT(machine->ram), &error_abort);
    qdev_prop_set_string(DEVICE(soc), "cpu-type", machine->cpu_type);

    ic9700_set_pin_list(soc->gpio, "pin-idle-high", ic9700_pins_idle_high,
                        ARRAY_SIZE(ic9700_pins_idle_high));
    /* SSIF0's word select (P2_9, SSIWS0) toggles at the 96 kHz frame rate. The FPGA is
     * the I2S master, and main @0x200e6158 counts edges on this pin before it lets the
     * audio handlers run (flag 0x204107c0). Without them every SSIF block overran and
     * no audio was pumped. The 7300 does the same for its pins. */
    ic9700_set_pin_list(soc->gpio, "clock-pins", ic9700_ssif_ws_pins,
                        ARRAY_SIZE(ic9700_ssif_ws_pins));
    qdev_prop_set_uint32(soc->gpio, "clock-hz", IC9700_SSIF_FRAME_HZ);

    qdev_prop_set_uint32(soc->spibsc[0], "flash-size", 16 * MiB);
    qdev_prop_set_uint32(soc->spibsc[0], "jedec-id", 0x012018);
    /* Fielded S25FL127S: CR1.QUAD is nonvolatile, captured as 0x02. */
    qdev_prop_set_uint32(soc->spibsc[0], "cr1-reset", 0x02);
    qdev_prop_set_uint32(soc->spibsc[1], "flash-size", 16 * MiB);
    qdev_prop_set_uint32(soc->spibsc[1], "jedec-id", 0x012018);
    /* The 9700's 480x272 panel has its active-area origin at GRn_AB3/AB2 start x=35, y=12, so VDC5
     * positions planes from there (not from the first shown plane). */
    qdev_prop_set_int32(soc->vdc5, "panel-origin-x", 35);
    qdev_prop_set_int32(soc->vdc5, "panel-origin-y", 12);

    /* The unit on SCIF3 (ic9700_scif3unit.c): created before the SoC is realized, because a
     * SCIF takes its peer at realize; realized after it, because it answers through it. */
    unit3 = qdev_new(TYPE_IC9700_SCIF3UNIT);
    object_property_add_child(OBJECT(machine), "scif3-unit", OBJECT(unit3));
    object_unref(OBJECT(unit3));
    object_property_set_link(OBJECT(unit3), "scif", OBJECT(soc->scif[3]), &error_abort);
    ic9700_default_str(unit3, "version-a", "2.10-E00");
    ic9700_default_str(unit3, "version-b", "1.00-000");
    object_property_set_link(OBJECT(soc->scif[3]), "peer", OBJECT(unit3), &error_abort);

    /* The front unit on SCIF4 (ic9700_front.c), the same way. It is always there unless
     * front-cpu=external: the radio has to boot with nothing outside QEMU (the native apps
     * bundle QEMU and no Python), and two answerers on one SCIF would interleave their
     * bytes mid-frame. Its control socket is the chardev with id "fpctl", as on the 7300
     * and 705, so one app-side driver finds every radio's. */
    if (g_strcmp0(m->front_cpu, "external")) {
        front = qdev_new(TYPE_IC9700_FRONT);
        object_property_add_child(OBJECT(machine), "front", OBJECT(front));
        object_unref(OBJECT(front));
        object_property_set_link(OBJECT(front), "scif", OBJECT(soc->scif[4]), &error_abort);
        if (qemu_chr_find("fpctl")) {
            object_property_set_link(OBJECT(front), "fpctl-chardev", OBJECT(qemu_chr_find("fpctl")),
                                     &error_abort);
        }
        object_property_set_link(OBJECT(soc->scif[4]), "peer", OBJECT(front), &error_abort);
    }

    /* The SSIF's peer (ic9700_audio.c), linked before the SoC is realized for the same
     * reason: the SSIF looks its peer's class up at realize. */
    audio = qdev_new(TYPE_IC9700_AUDIO);
    object_property_add_child(OBJECT(machine), "audio", OBJECT(audio));
    object_unref(OBJECT(audio));
    object_property_set_link(OBJECT(soc->ssif), "peer", OBJECT(audio), &error_abort);

    /* [REMOTE] is one CI-V wire on SCIF2: every byte the radio sends comes straight back
     * into its own receiver, and the driver checks that echo for collisions (0xFC jam), as
     * on the IC-7300's SCIF0. USB CI-V (SCIF0, the CP2102N) is a two-wire UART: no echo.
     * Commands run in the guest firmware; 07 D1's SUB-off check belongs there. SUB on/off
     * is its Dualwatch flag (16 59), not the machine's subcpu-* properties (DV DSP). */
    qdev_prop_set_bit(soc->scif[2], "echo", true);

    /* ETHER: the 9700 has its LAN on it (the 7300 and 705 do not; rza1_soc.c). */
    qdev_prop_set_bit(DEVICE(soc), "has-ether", true);

    qdev_realize(DEVICE(soc), NULL, &error_fatal);
    sysbus_realize(SYS_BUS_DEVICE(unit3), &error_fatal);
    sysbus_realize(SYS_BUS_DEVICE(audio), &error_fatal);
    if (front) {
        /* soc->sysmem exists once the SoC is realized: the waits read main's RAM. */
        object_property_set_link(OBJECT(front), "memory", OBJECT(soc->sysmem), &error_abort);
        sysbus_realize(SYS_BUS_DEVICE(front), &error_fatal);
    }
    /* Transmit, as main tells the SCIF3 unit, gates the USB codec's modulation input. */
    qdev_connect_gpio_out_named(unit3, "transmit", 0,
                                qdev_get_gpio_in_named(audio, "transmit", 0));
    qdev_connect_gpio_out_named(unit3, "ready", 0, qdev_get_gpio_in_named(soc->gpio, "port0-in", 5));
    qdev_connect_gpio_out_named(unit3, "attn", 0, qdev_get_gpio_in_named(soc->gpio, "port5-in", 4));
    qdev_connect_gpio_out_named(soc->gpio, "port5", 5, qdev_get_gpio_in_named(unit3, "req", 0));
    qdev_connect_gpio_out_named(soc->gpio, "port5", 3, qdev_get_gpio_in_named(unit3, "sendnow", 0));

    if (!machine->kernel_filename) {
        error_report("use -kernel to point at a flash image built by "
                     "machines/ic9700/tools/build_flash.py");
        exit(1);
    }
    if (rom_add_file_fixed(machine->kernel_filename, RZA1H_FLASH_BASE, -1) < 0) {
        error_report("could not load flash image '%s'", machine->kernel_filename);
        exit(1);
    }

    /* IC331 behind SPIBSC1, readable in its XIP window. */
    memory_region_init_rom(&m->config_flash, NULL, "ic9700.ic331",
                           IC9700_CONFIG_FLASH_SIZE, &error_fatal);
    memory_region_add_subregion_overlap(soc->sysmem, IC9700_CONFIG_FLASH_BASE,
                                        &m->config_flash, 1);
    if (m->config_flash_file &&
        rom_add_file_fixed(m->config_flash_file, IC9700_CONFIG_FLASH_BASE, -1) < 0) {
        error_report("could not load config flash image '%s'", m->config_flash_file);
        exit(1);
    }

    /* CS3 SDRAM: plain storage; the BSC setup that precedes it has no
     * effect the firmware can observe. */
    memory_region_init_ram(&m->sdram, NULL, "ic9700.sdram",
                           IC9700_SDRAM_SIZE, &error_fatal);
    memory_region_add_subregion_overlap(soc->sysmem, IC9700_SDRAM_BASE, &m->sdram, 1);

    cs2 = qdev_new(TYPE_IC9700_CS2);
    object_property_add_child(OBJECT(machine), "cs2", OBJECT(cs2));
    sysbus_realize_and_unref(SYS_BUS_DEVICE(cs2), &error_fatal);
    rza1_soc_map(soc, cs2, 0, IC9700_CS2_BASE, 1);

    fpga = qdev_new(TYPE_IC9700_FPGA);
    ic9700_default_str(fpga, "fpga-version", "3.27");
    sysbus_realize_and_unref(SYS_BUS_DEVICE(fpga), &error_fatal);
    rza1_soc_map(soc, fpga, 0, IC9700_FPGA_BASE, 1);

    /* The DV DSP reports its firmware version in its status; the power-up check
     * (main @0x200698a8) wants "3.62" from E1.50 (other releases: -global
     * ic9700-dvdsp.version=, notes/bring-up.md gate 24). subcpu-script, the old
     * hex script, overrides it when given. */
    dvdsp = qdev_new(TYPE_IC9700_DVDSP);
    object_property_add_child(OBJECT(machine), "dvdsp", OBJECT(dvdsp));
    ic9700_default_str(dvdsp, "version", "3.62");
    if (m->subcpu_script && *m->subcpu_script) {
        qdev_prop_set_string(dvdsp, "script", m->subcpu_script);
    }
    if (m->subcpu_period_ms) {
        qdev_prop_set_uint32(dvdsp, "status-period-ms", m->subcpu_period_ms);
    }
    ssi_realize_and_unref(dvdsp, rza1h_rspi_bus(soc->rspi[0]), &error_fatal);
    qdev_connect_gpio_out_named(dvdsp, "req", 0, qdev_get_gpio_in(cs2, 0));

    /* The settings EEPROMs: two GT24C1024, each answering at two addresses (64 KiB
     * halves). A half is backed by `-drive if=none,id=eepromN,format=raw,file=...`
     * (N = 0..3 for 0x50..0x53) when one is given, written through as the firmware
     * saves; otherwise it starts blank (0xff) in RAM, which the firmware treats as
     * factory state (Japanese menus, default settings). tools/panel.py gives each
     * instance its own copy of a seed image, so two emulators never share a file. */
    {
        I2CBus *bus = rza1h_riic_bus(soc->riic[0]);
        g_autofree uint8_t *blank = g_malloc(IC9700_EEPROM_HALF);

        memset(blank, 0xff, IC9700_EEPROM_HALF);
        for (int i = 0; i < 4; i++) {
            g_autofree char *id = g_strdup_printf("eeprom%d", i);
            BlockBackend *blk = blk_by_name(id);

            if (blk) {
                DeviceState *ee = DEVICE(i2c_slave_new("at24c-eeprom",
                                                       IC9700_EEPROM_I2C_ADDR + i));

                qdev_prop_set_uint32(ee, "rom-size", IC9700_EEPROM_HALF);
                qdev_prop_set_drive(ee, "drive", blk);
                i2c_slave_realize_and_unref(I2C_SLAVE(ee), bus, &error_fatal);
            } else {
                at24c_eeprom_init_rom(bus, IC9700_EEPROM_I2C_ADDR + i, IC9700_EEPROM_HALF,
                                      blank, IC9700_EEPROM_HALF);
            }
        }
    }

    /* The EEPROMs' second master (hw/parts/i2c_gpio_bitbang.c, shared with the IC-705).
     * Main's synchronous EEPROM read (main @0x20051ce4: start 0x2004f598, byte in
     * 0x200509dc, stop 0x2004fc54) bit-bangs RIIC0's own pins as GPIO instead of using the
     * RIIC; writes still go through RIIC0's queue (main @0x2004f454). With nothing on the
     * pins every byte read 0x00, so each boot missed the settings signature at EEPROM
     * 0x3fcc0 (factory-defaults path, main @0x2006b80c) and the "was on" flag at 0x3fb40
     * (no auto power-on after a firmware update's watchdog reset). */
    {
        DeviceState *bb = qdev_new("i2c-gpio-bitbang");

        object_property_add_child(OBJECT(machine), "eeprom-bitbang", OBJECT(bb));
        object_property_set_link(OBJECT(bb), "i2c-bus",
                                 OBJECT(rza1h_riic_bus(soc->riic[0])), &error_fatal);
        qdev_realize_and_unref(bb, NULL, &error_fatal);
        qdev_connect_gpio_out_named(soc->gpio, "port1", 0, qdev_get_gpio_in_named(bb, "scl", 0));
        qdev_connect_gpio_out_named(soc->gpio, "port1", 1, qdev_get_gpio_in_named(bb, "sda", 0));
        qdev_connect_gpio_out_named(bb, "sda-out", 0,
                                    qdev_get_gpio_in_named(soc->gpio, "port1-in", 1));
    }

    /* The RTC's /INT is external IRQ4: main polls IRQRR bit 4 from its main loop
     * (@0x200cb2b4, ICR1 leaves it low-level) and reads the clock once per pulse. Without
     * it the clock froze at boot (notes/bring-up.md). Pin mux not modelled, as for PWRK. */
    {
        I2CSlave *rtc = i2c_slave_create_simple(rza1h_riic_bus(soc->riic[1]), "rx8803",
                                                IC9700_RTC_I2C_ADDR);

        qdev_connect_gpio_out_named(DEVICE(rtc), "int", 0,
                                    qdev_get_gpio_in_named(soc->gpio, "irq", 4));
    }

    m->civ_sense[0][0] = qdev_get_gpio_in_named(soc->gpio, "port3-in", 0);
    m->civ_sense[0][1] = qdev_get_gpio_in_named(soc->gpio, "irq", 2);
    m->civ_sense[1][0] = qdev_get_gpio_in_named(soc->gpio, "port4-in", 8);
    m->civ_sense[1][1] = qdev_get_gpio_in_named(soc->gpio, "irq", 0);
    qdev_connect_gpio_out_named(soc->scif[2], "rxd", 0, qemu_allocate_irq(ic9700_civ_rxd, m, 0));
    qdev_connect_gpio_out_named(soc->scif[0], "rxd", 0, qemu_allocate_irq(ic9700_civ_rxd, m, 1));

    /* IC1901, the LAN8710A on ETHER's MDC/MDIO (service manual: LAN_MDC, LAN_MDIO; the
     * firmware addresses it as PHY 0 and writes its straps back as SMR 0x00e0). LAN_RSTL is
     * P9_0 (CPU pin L9), which main pulses low for about 100 us at power-up. The PHY's
     * interrupt pin is not wired to the CPU: the firmware polls BMSR every 20 ms. The cable
     * is ETHER's NIC, so its "link" goes to the PHY, which is where the board sees it. */
    {
        DeviceState *phy = qdev_new("lan8710");

        object_property_add_child(OBJECT(machine), "lan-phy", OBJECT(phy));
        sysbus_realize_and_unref(SYS_BUS_DEVICE(phy), &error_fatal);
        qdev_connect_gpio_out_named(soc->ether, "mdc", 0, qdev_get_gpio_in_named(phy, "mdc", 0));
        qdev_connect_gpio_out_named(soc->ether, "mdio", 0, qdev_get_gpio_in_named(phy, "mdio", 0));
        qdev_connect_gpio_out_named(soc->ether, "link", 0, qdev_get_gpio_in_named(phy, "link", 0));
        qdev_connect_gpio_out_named(phy, "mdio-out", 0,
                                    qdev_get_gpio_in_named(soc->ether, "mdio-in", 0));
        qdev_connect_gpio_out_named(soc->gpio, "port9", 0, qdev_get_gpio_in_named(phy, "nrst", 0));
    }

    m->pwrk_pin = qdev_get_gpio_in_named(soc->gpio, "port1-in", 5);
    m->pwrk_irq = qdev_get_gpio_in_named(soc->gpio, "irq", 5);
    if (front) {
        qdev_connect_gpio_out_named(front, "pwrk", 0,
                                    qemu_allocate_irq(ic9700_front_pwrk, m, 0));
    }
    qemu_register_reset(ic9700_reset, m);
}

static void ic9700_instance_init(Object *obj)
{
    IC9700_MACHINE(obj)->front_cpu = g_strdup("builtin");
    /* 250 us, one period of the firmware's MTU2 tick (TGRA += 8000 at 32 MHz). Measured on
     * the build host with 16 emulators at once, 10 minutes each of CI-V on both ports
     * (tools/rt_check.py): 250 us 10/10 clean, 2 of them with 30 ms SIGSTOPs every 0.3 s;
     * 1000 us 2/4, 100 us 0/4, 50 us 1/4, none 0/7 (crashed or stopped answering). Why
     * the curve has a floor as well is not understood; bring-up.md gate 29. */
    IC9700_MACHINE(obj)->rt_hold_us = 250;
}

static void ic9700_machine_class_init(ObjectClass *oc, const void *data)
{
    MachineClass *mc = MACHINE_CLASS(oc);

    mc->desc = "Icom IC-9700 (Renesas RZ/A1H R7S721001; bring-up)";
    mc->init = ic9700_init;
    mc->default_cpu_type = ARM_CPU_TYPE_NAME("cortex-a9");
    mc->max_cpus = 1;
    mc->default_cpus = 1;
    mc->default_ram_size = RZA1H_RAM_SIZE;
    mc->default_ram_id = "rza1h.ram";

    object_class_property_add_bool(oc, "pwrk-pressed", ic9700_get_pwrk_pressed,
                                   ic9700_set_pwrk_pressed);
    object_class_property_set_description(oc, "pwrk-pressed",
                                          "Hold the power key (P1_5, IRQ5)");
    object_class_property_add_str(oc, "front-cpu", ic9700_get_front_cpu,
                                  ic9700_set_front_cpu);
    object_class_property_set_description(oc, "front-cpu",
                                          "builtin (ic9700_front.c, worked by the fpctl "
                                          "chardev) or external (the fifth -serial)");
    object_class_property_add_str(oc, "config-flash", ic9700_get_config_flash,
                                  ic9700_set_config_flash);
    object_class_property_set_description(oc, "config-flash",
                                          "Image for IC331, the FPGA/DSP config flash");
    object_class_property_add_str(oc, "subcpu-script", ic9700_get_subcpu_script,
                                  ic9700_set_subcpu_script);
    object_class_property_add(oc, "subcpu-period-ms", "uint32", ic9700_get_subcpu_period,
                              ic9700_set_subcpu_period, NULL, NULL);
    object_class_property_add(oc, "rt-hold-us", "uint32", ic9700_get_rt_hold,
                              ic9700_set_rt_hold, NULL, NULL);
    object_class_property_set_description(oc, "rt-hold-us",
                                          "Without -icount, how far the clock may run ahead "
                                          "of a vCPU the host is not running (0: no limit)");
    object_class_property_set_description(oc, "subcpu-period-ms",
                                          "Re-send the DV DSP's status every N ms (0: once)");
    object_class_property_set_description(oc, "subcpu-script",
                                          "Bytes the DV DSP sends at reset, hex (overrides "
                                          "ic9700-dvdsp.version)");
}

static const TypeInfo ic9700_machine_info = {
    .name          = TYPE_IC9700_MACHINE,
    .parent        = TYPE_MACHINE,
    .instance_size = sizeof(IC9700MachineState),
    .instance_init = ic9700_instance_init,
    .class_init    = ic9700_machine_class_init,
    .interfaces    = arm_machine_interfaces,
};

static void ic9700_machine_register_types(void)
{
    type_register_static(&ic9700_machine_info);
}

type_init(ic9700_machine_register_types)
