/*
 * Renesas RZ/A1H SoC container -- see rza1_soc.h for why it exists and how a machine uses it.
 *
 * Everything below moved here on 2026-11-21 from the IC-7300 machine (then rz_a1h.c), in the
 * same order, with the same priorities and the same comments: the order devices are realized
 * in is the order the system bus resets them in, and the IC-7300 boot regression
 * (machines/ic7300/tools/regress_boot.sh) is pixel-exact, so a reshuffle here is a behaviour
 * change, not a tidy-up.
 *
 * Deliberately does *not* use hw/arm/boot.c's arm_load_kernel() -- that
 * machinery is Linux-boot-oriented (kernel image format detection, device
 * tree, ATAGs), none of which applies here. This SoC's real firmware is a
 * bare flat binary executed directly from flash at a fixed physical
 * address (notes/base-loader.md's fully-traced boot-mode-3 XIP
 * convention), so the SoC maps a ROM region there (the machine loads the
 * image into it) and overrides the CPU's reset PC -- the same pattern
 * hw/arm/boot.c's own do_cpu_reset() uses internally for its own non-Linux
 * ("raw") boot case, just without needing any of its surrounding
 * kernel-image machinery.
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "exec/cpu-interrupt.h"
#include "hw/core/cpu.h"
#include "hw/core/irq.h"
#include "hw/core/qdev.h"
#include "hw/core/qdev-properties.h"
#include "hw/core/qdev-properties-system.h"
#include "hw/core/sysbus.h"
#include "hw/i2c/i2c.h"
#include "hw/intc/arm_gic.h"
#include "hw/misc/unimp.h"
#include "hw/sd/sd.h"
#include "system/address-spaces.h"
#include "rza1_bus.h"
#include "system/blockdev.h"
#include "system/memory.h"
#include "system/reset.h"
#include "system/system.h"
#include "net/net.h"
#include "target/arm/cpu-qom.h"

#include "rza1_soc.h"
#include "rza1h_debug.h"
#include "usb.h"

/* Every I/O region notes/memory-map.md documents, mirroring
 * emu/board.py's IO_REGIONS list exactly (same names, same comments on
 * where each one came from) -- covered generically by QEMU's own
 * unimplemented-device until ported to a real device, same role
 * emu/peripherals/stub.py's StubPeripheral plays in the Unicorn version.
 * create_unimplemented_device() maps each at priority -1000, below everything else, so a
 * machine can map its own board regions over any of them (the IC-9700 maps CS2/CS3 over
 * "external-cs0-cs5" at priority 1). */
struct RzA1hIoRegion {
    const char *name;
    hwaddr base;
    hwaddr size;
};

static const struct RzA1hIoRegion rza1h_io_regions[] = {
    /* CS0-CS5 external bus (2026-09-24): nothing is fitted there on the IC-7300, and an
     * access to an empty CS area completes on the real bus instead of aborting (believed,
     * not measured). body.bin relies on that: with an SD card inserted a voice-recorder
     * stop routine (FUN_2006b3c0) runs with no operation started and writes through a
     * NULL descriptor pointer, strb [0x68]. Left unmapped, that was a fatal external
     * abort; -d unimp still logs such accesses. */
    { "external-cs0-cs5",         0x00000000, 0x18000000 },
    { "spi-status-and-neighbors", 0x3FEFA000, 0x00002000 },
    { "boot-gpio-pokes",          0x3FFFC000, 0x00004000 },
    { "io-e8000000",              0xE8000000, 0x00020000 },
    { "io-e8030000",              0xE8030000, 0x00020000 },
    { "io-e8100000",              0xE8100000, 0x00040000 },
    { "io-e8200000",              0xE8200000, 0x00030000 },
    { "io-fc000000",              0xFC000000, 0x00080000 },
    { "io-fcfe0000",              0xFCFE0000, 0x00020000 },
    { "io-ffff0000",              0xFFFF0000, 0x00010000 },
};

/* CPG (still, and RIIC before it got upgraded too -- see rz_a1h.h's own
 * comments) is, like its emu/peripherals/ Python original, plain read/write
 * storage with zero side effects modeled -- a bare RAM region is the
 * simplest and most direct C equivalent of "arbitrary read/write, no
 * behavior", not a simplification of anything that Python module actually
 * did. MTU2 was the same until 2026-09-09 (see mtu2.c). Needs the
 * `_overlap` variant since each of these ranges sits inside the broader
 * "io-fcfe0000" unimplemented-device catch-all mapped earlier in
 * realize -- see spibsc.c for why plain
 * memory_region_add_subregion() can't be used for a sub-range of an
 * already-mapped sibling region. */
/* RAM block names are global, and the SoC is on no bus that would prefix them, so a second
 * SoC's "flash" would collide with the first's ("RAMBlock already registered"). Prefix them
 * with the SoC's own QOM name: soc.flash, soc.cpg-main, ... */
static char *rza1_soc_ram_name(RZA1SocState *s, const char *name)
{
    return g_strdup_printf("%s.%s", object_get_canonical_path_component(OBJECT(s)), name);
}

static void add_plain_ram_region(RZA1SocState *s, const char *name,
                                 hwaddr base, hwaddr size)
{
    MemoryRegion *mr = g_new(MemoryRegion, 1);
    g_autofree char *id = rza1_soc_ram_name(s, name);

    memory_region_init_ram(mr, OBJECT(s), id, size, &error_fatal);
    memory_region_add_subregion_overlap(s->sysmem, base, mr, 0);
}

void rza1_soc_map(RZA1SocState *s, DeviceState *dev, int n, hwaddr addr, int priority)
{
    MemoryRegion *mr = sysbus_mmio_get_region(SYS_BUS_DEVICE(dev), n);

    if (priority == RZA1_SOC_NO_OVERLAP) {
        memory_region_add_subregion(s->sysmem, addr, mr);
    } else {
        memory_region_add_subregion_overlap(s->sysmem, addr, mr, priority);
    }
}

AddressSpace *rza1_soc_address_space(RZA1SocState *s)
{
    return &s->as;
}

SSIBus *rza1h_rspi_bus(DeviceState *rspi)
{
    return (SSIBus *)qdev_get_child_bus(rspi, "ssi");   /* SSI_BUS is private to ssi.c */
}

I2CBus *rza1h_riic_bus(DeviceState *riic)
{
    return I2C_BUS(qdev_get_child_bus(riic, "i2c"));
}

qemu_irq rza1_soc_irq(RZA1SocState *s, int id)
{
    assert(id >= RZA1H_GIC_NUM_INTERNAL && id < (int)s->num_irq);
    return qdev_get_gpio_in(s->gic, id - RZA1H_GIC_NUM_INTERNAL);
}

static void rza1_soc_cpu_reset(void *opaque)
{
    RZA1SocState *s = opaque;
    CPUState *cs = CPU(s->cpu);

    cpu_reset(cs);
    s->stbcr1 = 0;      /* STBCR1's reset value; see "Software standby" */
    if (s->standby_timer) {
        timer_del(s->standby_timer);
    }
    /* Real hardware's boot-mode-3 SPI-flash XIP entry point -- confirmed
     * ground truth, see notes/base-loader.md and RZA1H_FLASH_BASE's own
     * comment in rz_a1h.h. */
    cpu_set_pc(cs, s->flash_base);
}

/* Create a child under a stable QOM name. The SoC holds the only reference after this, through
 * the child property; the DeviceState pointer stays valid for the SoC's lifetime. */
static DeviceState *rza1_soc_new_child(Object *soc, const char *name, const char *type)
{
    DeviceState *dev = qdev_new(type);

    object_property_add_child(soc, name, OBJECT(dev));
    object_unref(OBJECT(dev));
    return dev;
}

static void rza1_soc_init(Object *obj)
{
    RZA1SocState *s = RZA1_SOC(obj);
    char name[16];
    int i;

    for (i = 0; i < RZA1_SOC_NUM_OSTM; i++) {
        snprintf(name, sizeof(name), "ostm[%d]", i);
        s->ostm[i] = rza1_soc_new_child(obj, name, TYPE_RZA1H_OSTM);
    }
    for (i = 0; i < RZA1_SOC_NUM_SPIBSC; i++) {
        snprintf(name, sizeof(name), "spibsc[%d]", i);
        s->spibsc[i] = rza1_soc_new_child(obj, name, TYPE_RZA1H_SPIBSC);
    }
    s->wdt = rza1_soc_new_child(obj, "wdt", TYPE_RZA1H_WDT);
    s->stbc = rza1_soc_new_child(obj, "stbc", TYPE_RZA1H_STBC);
    s->gpio = rza1_soc_new_child(obj, "gpio", TYPE_RZA1H_GPIO);
    s->l2c = rza1_soc_new_child(obj, "l2c", TYPE_RZA1H_L2C);
    s->vdc5 = rza1_soc_new_child(obj, "vdc5", TYPE_RZA1H_VDC5);
    s->mtu2 = rza1_soc_new_child(obj, "mtu2", TYPE_RZA1H_MTU2);
    for (i = 0; i < RZA1_SOC_NUM_RIIC; i++) {
        snprintf(name, sizeof(name), "riic[%d]", i);
        s->riic[i] = rza1_soc_new_child(obj, name, TYPE_RZA1H_RIIC_V2);
        qdev_prop_set_uint32(s->riic[i], "channel", i);
    }
    for (i = 0; i < RZA1H_SCIF_COUNT; i++) {
        snprintf(name, sizeof(name), "scif[%d]", i);
        s->scif[i] = rza1_soc_new_child(obj, name, TYPE_RZA1H_SCIF);
        qdev_prop_set_uint32(s->scif[i], "channel", i);
    }
    s->mmc = rza1_soc_new_child(obj, "mmc", TYPE_RZA1H_MMC);
    s->dmac = rza1_soc_new_child(obj, "dmac", TYPE_RZA1H_DMAC);
    s->sdhi = rza1_soc_new_child(obj, "sdhi", TYPE_RZA1H_SDHI);
    for (i = 0; i < RZA1H_RSPI_COUNT; i++) {
        snprintf(name, sizeof(name), "rspi[%d]", i);
        s->rspi[i] = rza1_soc_new_child(obj, name, TYPE_RZA1H_RSPI_V2);
        qdev_prop_set_uint32(s->rspi[i], "channel", i);
    }
    s->ssif = rza1_soc_new_child(obj, "ssif", TYPE_RZA1H_SSIF);
    s->openvg = rza1_soc_new_child(obj, "openvg", TYPE_RZA1H_OPENVG);
    s->adc = rza1_soc_new_child(obj, "adc", TYPE_RZA1H_ADC);
    for (i = 0; i < RZA1_SOC_NUM_USB; i++) {
        snprintf(name, sizeof(name), "usb[%d]", i);
        s->usb[i] = rza1_soc_new_child(obj, name, TYPE_RZA1H_USB);
    }
}

static bool rza1_soc_realize_child(DeviceState *dev, Error **errp)
{
    return sysbus_realize(SYS_BUS_DEVICE(dev), errp);
}

/* Software standby (2026-11-21, found by the IC-7610). With CPG STBCR1.STBY set, WFI stops
 * the clocks, and on the part an external IRQn, NMI or RTC alarm cancels standby through the
 * INTC itself -- whether or not the GIC has that ID enabled -- and does so on every standby
 * entry while the request is still pending. The 7610 powers up through a loop that sets
 * STBY, WFIs, checks its key and goes round again, with the key's IRQ5 armed low-level in
 * ICR1 but never enabled in the GIC; QEMU's WFI wakes only on an interrupt the GIC
 * forwards, so the radio slept forever.
 *
 * Model: gpio's "standby-wake" is high while any IRQRR flag is set. STBCR1 is a real
 * register here (it was plain CPG RAM), so a write setting STBY with a request pending
 * arms a short timer; when it fires with the core halted in WFI, CPU_INTERRUPT_EXITTB --
 * in arm_cpu_has_work()'s wake set, cleared when the core next services interrupts --
 * ends the WFI without delivering an exception. The timer re-arms until the core has
 * slept and been woken, or STBY is cleared, so there is no timer at all outside standby
 * entries and the IC-7300's idle-time skipping under -icount is untouched. A first
 * version cleared cs->halted from async_run_on_cpu work and woke only on a newly latched
 * flag: the first did not resume the core, the second woke the 7610 once and never
 * again. */
#define RZA1H_CPG_STBCR1 0xFCFE0020
#define STBCR1_STBY      0x80
#define STBCR1_DEEP      0x40
#define STANDBY_POLL_NS  20000      /* 20 us: well under any debounce the firmware times */

static void rza1_soc_standby_check(RZA1SocState *s)
{
    CPUState *cs = CPU(s->cpu);

    /* Deep standby (STBY and DEEP) is not cancelled by an IRQn: on the chip only the
     * DSSSR-selected pins and sources end it, and they restart the core through the reset
     * path, which the machine models (the IC-705's PWRK wake). Before the IC-705 drove its
     * power key onto IRQ5 nothing asserted an IRQ in deep standby, so this did not matter;
     * after, a key still held as the radio entered deep standby resumed the core past its
     * WFI and it never woke on POWER again (about one switch-off in three). Software
     * standby, all the IC-7300/IC-9700/IC-7610 use, is unchanged. */
    if (!(s->stbcr1 & STBCR1_STBY) || (s->stbcr1 & STBCR1_DEEP) || !s->standby_req) {
        return;
    }
    if (cs->halted) {
        rza1h_debug("standby", "cancel: STBCR1=%02x, waking the core", s->stbcr1);
        cpu_interrupt(cs, CPU_INTERRUPT_EXITTB);
    }
    /* Not yet in WFI (the write comes just before it), or just woken and about to re-enter
     * standby: look again shortly. Stops once STBY is cleared or the request goes away. */
    timer_mod(s->standby_timer,
              qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) + STANDBY_POLL_NS);
}

static void rza1_soc_standby_timer(void *opaque)
{
    rza1_soc_standby_check(opaque);
}

static void rza1_soc_standby_wake(void *opaque, int n, int level)
{
    RZA1SocState *s = opaque;

    s->standby_req = level;
    rza1h_debug("standby", "request %s, STBCR1=%02x", level ? "pending" : "clear", s->stbcr1);
    rza1_soc_standby_check(s);
}

static uint64_t rza1_soc_stbcr1_read(void *opaque, hwaddr addr, unsigned size)
{
    return ((RZA1SocState *)opaque)->stbcr1;
}

static void rza1_soc_stbcr1_write(void *opaque, hwaddr addr, uint64_t val, unsigned size)
{
    RZA1SocState *s = opaque;

    s->stbcr1 = val;
    rza1_soc_standby_check(s);
}

static const MemoryRegionOps rza1_soc_stbcr1_ops = {
    .read = rza1_soc_stbcr1_read,
    .write = rza1_soc_stbcr1_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid = { .min_access_size = 1, .max_access_size = 1 },
};

static void rza1_soc_realize(DeviceState *dev, Error **errp)
{
    ERRP_GUARD();
    RZA1SocState *s = RZA1_SOC(dev);
    Object *cpu;
    size_t i;
    int ch;

    if (!s->ram) {
        error_setg(errp, "rza1-soc: the 'ram' link must be set (the machine's RAM)");
        return;
    }

    /* Everything below maps into s->sysmem, never straight into system memory: a radio may
     * carry two of these SoCs at the same physical addresses (the IC-7610's main and display
     * CPUs), each with its own address map. A machine with one SoC leaves "memory" unset and
     * gets system memory. */
    s->sysmem = s->memory ? s->memory : get_system_memory();
    address_space_init(&s->as, s->sysmem, "rza1-soc");

    cpu = object_new(s->cpu_type ? s->cpu_type : ARM_CPU_TYPE_NAME("cortex-a9"));
    object_property_add_child(OBJECT(s), "cpu", cpu);
    object_unref(cpu);
    object_property_set_link(cpu, "memory", OBJECT(s->sysmem), &error_abort);
    if (!qdev_realize(DEVICE(cpu), NULL, errp)) {
        return;
    }
    s->cpu = ARM_CPU(cpu);

    memory_region_add_subregion(s->sysmem, RZA1H_RAM_BASE, s->ram);

    /* The machine's rom_add_file_fixed() only *registers* the blob to be copied in
     * at reset time -- it does not create the backing memory region, so a
     * real region has to exist here first or that copy has nowhere to land
     * (confirmed the hard way: without this, the CPU's very first
     * instruction fetch at RZA1H_FLASH_BASE faults immediately, since
     * nothing is mapped there at all). */
    {
        g_autofree char *id = rza1_soc_ram_name(s, "flash");

        memory_region_init_rom(&s->flash, OBJECT(s), id, s->flash_size, errp);
    }
    if (*errp) {
        return;
    }
    memory_region_add_subregion(s->sysmem, s->flash_base, &s->flash);

    /* Real ARM GIC (PL390-family), placed at the real hardware addresses --
     * see rz_a1h.h. Not the MPCore wrapper (this SoC is single-core, and
     * the real hardware exposes the distributor/CPU-interface directly at
     * these addresses, not behind an intermediate container). */
    s->gic = qdev_new(TYPE_ARM_GIC);
    object_property_add_child(OBJECT(s), "gic", OBJECT(s->gic));
    object_unref(OBJECT(s->gic));
    qdev_prop_set_uint32(s->gic, "num-cpu", 1);
    qdev_prop_set_uint32(s->gic, "num-irq", s->num_irq);
    /* Real RZ/A1H silicon implements only 5 priority bits (ICDIPRn[7:3]), not QEMU arm_gic's
     * own default of 8 -- confirmed directly against Renesas' own sample driver
     * (scratch/r01an5093ej0170-rza1-swpkg/.../r_intc_configure.c, R_INTC_SetPriority()): its
     * own `priority` argument is documented range 0-31 and gets shifted left by 3 before the
     * real ICDIPRn write, with the driver's own comment stating outright "Priority[7:3] of
     * ICDIPRn is valid bit". Without this, arm_gic's own gic_fullprio_mask() (hw/intc/
     * arm_gic.c, read directly) leaves all 8 bits significant, so a firmware priority write
     * with nonzero low 3 bits (this project's own live capture found GICD_IPRIORITYR values
     * like SCIF5-TXI's 0x7f, whose low 3 bits are 0b111) is stored and compared verbatim here,
     * where real hardware would mask those bits to write-ignored on arrival (storing/reading
     * back 0x78, not 0x7f) -- confirmed correct behavior is already implemented in
     * gic_fullprio_mask()/gic_dist_set_priority(), just never enabled by this machine before
     * now. 2026-09-10, prompted by the user's own real-world fact (never observed the ring
     * overflow on real hardware) -- see README.md's Status section for the full derivation and
     * whether this changes the observed overflow (checked, not assumed). */
    qdev_prop_set_uint32(s->gic, "num-priority-bits", 5);
    if (!sysbus_realize(SYS_BUS_DEVICE(s->gic), errp)) {
        return;
    }
    rza1_soc_map(s, s->gic, 0, RZA1H_GIC_DIST_BASE, RZA1_SOC_NO_OVERLAP);
    rza1_soc_map(s, s->gic, 1, RZA1H_GIC_CPU_BASE, RZA1_SOC_NO_OVERLAP);
    sysbus_connect_irq(SYS_BUS_DEVICE(s->gic), 0,
                       qdev_get_gpio_in(DEVICE(s->cpu), ARM_CPU_IRQ));

    /* OSTM0 -- the one real timer the first QEMU slice existed to validate. Interrupt
     * ID 134 is Renesas's own reference HAL's INTC_ID_OSTM0TINT, confirmed
     * to be an absolute GIC interrupt ID -- see ostm.c's own file comment
     * for the full derivation, and rza1_soc_irq() for the absolute-ID-minus-32
     * gotcha its first wiring hit.
     *
     * OSTM1 -- found needing this same session: base.dat's GPIO-pin-settle
     * routine (FUN_2002b878, see emu/peripherals/gpio.py's docstring for
     * the Unicorn-side trace of this exact function) busy-waits on OSTM1's
     * CNT register as a timeout guard. Interrupt ID 135 is Renesas's
     * INTC_ID_OSTM1TINT, wired for symmetry with OSTM0 though this
     * particular caller only polls CNT and never takes the interrupt. */
    for (i = 0; i < RZA1_SOC_NUM_OSTM; i++) {
        if (!rza1_soc_realize_child(s->ostm[i], errp)) {
            return;
        }
        rza1_soc_map(s, s->ostm[i], 0, i ? RZA1H_OSTM1_BASE : RZA1H_OSTM0_BASE,
                     RZA1_SOC_NO_OVERLAP);
        sysbus_connect_irq(SYS_BUS_DEVICE(s->ostm[i]), 0, rza1_soc_irq(s, 134 + i));
    }

    /* What create_unimplemented_device() does, but into this SoC's container and as its
     * children. */
    for (i = 0; i < ARRAY_SIZE(rza1h_io_regions); i++) {
        const struct RzA1hIoRegion *r = &rza1h_io_regions[i];
        DeviceState *unimp = qdev_new(TYPE_UNIMPLEMENTED_DEVICE);

        object_property_add_child(OBJECT(s), r->name, OBJECT(unimp));
        qdev_prop_set_string(unimp, "name", r->name);
        qdev_prop_set_uint64(unimp, "size", r->size);
        if (!sysbus_realize_and_unref(SYS_BUS_DEVICE(unimp), errp)) {
            return;
        }
        rza1_soc_map(s, unimp, 0, r->base, -1000);
    }

    /* SPIBSC0 + boot flash (spibsc.c; replaced spi_boot.c's CMNSR-only stub 2026-09-25 so the
     * SD updater can program flash). Mapped on top of the "spi-status-and-neighbors"
     * unimplemented-device region above (priority -1000, so this mapping wins). SPIBSC1
     * (2026-11-21) likewise, with its XIP window at 0x1C000000 left for the machine to back;
     * the flash part itself ("flash-size", "jedec-id") is the machine's to set. */
    for (i = 0; i < RZA1_SOC_NUM_SPIBSC; i++) {
        object_property_set_link(OBJECT(s->spibsc[i]), "memory", OBJECT(s->sysmem),
                                 &error_abort);
        if (i == 0) {
            object_property_set_link(OBJECT(s->spibsc[i]), "flash-memory", OBJECT(&s->flash),
                                     &error_abort);
        }
        qdev_prop_set_uint64(s->spibsc[i], "flash-base", i ? RZA1H_FLASH1_BASE : s->flash_base);
        if (!rza1_soc_realize_child(s->spibsc[i], errp)) {
            return;
        }
        rza1_soc_map(s, s->spibsc[i], 0, i ? RZA1H_SPIBSC1_BASE : RZA1H_SPIBSC_BASE, 0);
    }

    /* wdt.c -- the watchdog-forced restart after a firmware update -- and stbc.c, the
     * module-standby handshake the graphics shutdown on power-off waits on. Both sit inside
     * the plain "cpg-main" RAM region (0xFCFE0000-0x04FF, priority 0), so they are
     * mapped above it: underneath, their writes just landed in RAM. */
    if (!rza1_soc_realize_child(s->wdt, errp) || !rza1_soc_realize_child(s->stbc, errp)) {
        return;
    }
    rza1_soc_map(s, s->wdt, 0, RZA1H_WDT_BASE, 1);
    rza1_soc_map(s, s->stbc, 0, RZA1H_STBC_BASE, 1);

    /* Extension-roadmap item 3, 2026-09-08: port the remaining Unicorn-side
     * peripherals (emu/peripherals/{gpio,cpg,l2c,mtu2,riic}.py) to real
     * devices here, now that (1) real IRQ delivery and (2) body.bin's real
     * tick source are both confirmed working -- see README.md's Status
     * section. gpio.c/l2c.c carry real behavior (masked set/clear
     * registers, PL310 cache-ID/REG7 semantics) so they're dedicated
     * devices; cpg/riic were plain storage, covered by
     * add_plain_ram_region() (see its own comment) -- riic.c was later
     * upgraded to a real device the same session, and mtu2.c on
     * 2026-09-09 (channel 3 only, see its own comment). */
    if (!rza1_soc_realize_child(s->gpio, errp)) {
        return;
    }
    rza1_soc_map(s, s->gpio, 0, RZA1H_GPIO_BASE, 0);

    /* INTC external-IRQ front-end (ICR1/IRQRR), 2026-09-20 -- a second, separate MMIO
     * region + IRQ outputs on the same gpio.c device (its own real hardware domain, the
     * IC-7300's P1_7/PWRK pin), added once live PWRK-press testing needed IRQ7 (GIC ID 39) to
     * actually reach the CPU instead of only changing a passively-read register -- see
     * gpio.c's own plate comment for the real, confirmed base-address derivation. */
    rza1_soc_map(s, s->gpio, 1, RZA1H_INTC_EXT_BASE, 0);
    for (i = 0; i < RZA1H_EXT_IRQ_COUNT; i++) {
        sysbus_connect_irq(SYS_BUS_DEVICE(s->gpio), i,
                           rza1_soc_irq(s, RZA1H_EXT_IRQ0_IRQ + i));
    }
    qdev_connect_gpio_out_named(s->gpio, "standby-wake", 0,
                                qemu_allocate_irq(rza1_soc_standby_wake, s, 0));

    /* l2c.c's own address (0x3ffff000) isn't inside any unimplemented-device
     * range above -- it was simply unmapped before this, so a plain (non-
     * overlap) mapping is correct and sufficient here. */
    if (!rza1_soc_realize_child(s->l2c, errp)) {
        return;
    }
    rza1_soc_map(s, s->l2c, 0, RZA1H_L2C_BASE, RZA1_SOC_NO_OVERLAP);

    add_plain_ram_region(s, "cpg-main",
                         RZA1H_CPG_MAIN_BASE, RZA1H_CPG_MAIN_SIZE);
    /* STBCR1 over the plain CPG RAM, see "Software standby" above. */
    memory_region_init_io(&s->stbcr1_mr, OBJECT(s), &rza1_soc_stbcr1_ops, s, "stbcr1", 1);
    memory_region_add_subregion_overlap(s->sysmem, RZA1H_CPG_STBCR1, &s->stbcr1_mr, 1);
    rza1_soc_map(s, s->stbc, 1, 0xFCFE0428, 1);
    for (i = 0; i < RZA1_SOC_NUM_OSTM; i++) {
        sysbus_connect_irq(SYS_BUS_DEVICE(s->stbc), i,
                          qdev_get_gpio_in_named(s->ostm[i], "clock-stop", 0));
    }
    s->standby_timer = timer_new_ns(QEMU_CLOCK_VIRTUAL, rza1_soc_standby_timer, s);
    add_plain_ram_region(s, "cpg-deep-standby",
                         RZA1H_CPG_DEEP_STANDBY_BASE, RZA1H_CPG_DEEP_STANDBY_SIZE);

    /* VDC50 (real LCD/display controller, base+register layout confirmed against
     * rza1.svd) + LVDS (its output serializer, a small sub-block at the same
     * page, +0x630) -- 2026-09-20, found via `-d unimp` tracing: firmware genuinely
     * configures multiple graphics planes (GR0-3, GR_VIN, GR_OIR) during boot, previously
     * silently swallowed by the generic unimplemented-device catch-all (writes discarded,
     * reads always 0) with zero way to inspect what firmware actually configured. No real
     * display/timing/compositing behavior is modeled here -- same "accept any config,
     * remember it, no side effects" convention as CPG above -- but unlike the generic
     * catch-all, a plain RAM region actually STORES writes, so external tools (see
     * tools/vdc5_framebuffer_peek.py) can read back GRn_FLM2 (framebuffer base)/FLM3
     * (stride)/FLM6 (format+width) via QMP and decode the real guest-RAM framebuffer
     * firmware points a graphics plane at -- a real, non-invasive way to see what the
     * radio would actually be showing on its LCD, without modeling VDC5's own compositing/
     * scaling/timing pipeline at all.
     *
     * 2026-09-23: upgraded from that plain RAM region to vdc5.c -- same register storage, plus
     * a 60 Hz frame-timing interrupt source (GIC 75..97). ui_graphics_present_frame blocks on
     * the GR3 VLINE interrupt after every swap; without it the very first real frame (the boot
     * splash) deadlocked the render task. Full derivation in vdc5.c's own file comment. */
    object_property_set_link(OBJECT(s->vdc5), "memory", OBJECT(s->sysmem), &error_abort);
    if (!rza1_soc_realize_child(s->vdc5, errp)) {
        return;
    }
    rza1_soc_map(s, s->vdc5, 0, RZA1H_VDC50_BASE, RZA1_SOC_NO_OVERLAP);
    for (i = 0; i < 23; i++) {
        sysbus_connect_irq(SYS_BUS_DEVICE(s->vdc5), i,
                           rza1_soc_irq(s, RZA1H_VDC50_IRQ_BASE + i));
    }

    /* mtu2.c -- upgraded from a bare RAM region to a real device, 2026-09-09,
     * once body.bin's own cold-boot task-readiness busy-wait was found
     * depending on a real periodic interrupt (GIC ID 154, TGI3A) that only
     * a real MTU2 channel 3 can produce -- see mtu2.c's own comment.
     * Channel 4's TGI4A (GIC ID 159) added the same session, once the
     * DSP-link handshake right after was found needing it too. TGI4B (GIC
     * ID 160) added 2026-09-20, once the RIIC2 ring-overflow fix (riic.c)
     * let boot reach the internal tuner relay-network's own cold-boot
     * init, which needs it -- see mtu2.c's own comment. TGI4D (GIC ID 162)
     * added 2026-09-21 (icom-main-idle-loop-not-reached thread): it's
     * rspi2_wait_ready's own registered completion handler for event 0xa2,
     * and rspi2_wait_ready is what actually calls shared_job_ring_dispatch
     * again after rspi2_transmit's own ring job (job_type 3) finishes --
     * without it, nothing ever re-invokes the dispatcher to notice the
     * ring has drained, so its "ring now empty" flag-clear (main_idle_
     * loop's own entry-wait gate, 0x203906ed) never runs even once the
     * ring genuinely is empty. See mtu2.c's own comment. */
    if (!rza1_soc_realize_child(s->mtu2, errp)) {
        return;
    }
    rza1_soc_map(s, s->mtu2, 0, RZA1H_MTU2_BASE, 0);
    /* 2026-11-21: the faithful MTU2 (mtu2.c) has 21 interrupt outputs; mtu2.c says which GIC
     * ID each one is. Indices 0-5 are still TGI3A, TGI4A-D and TGI1A, the ones above. */
    for (i = 0; i < RZA1H_MTU2_NUM_IRQS; i++) {
        sysbus_connect_irq(SYS_BUS_DEVICE(s->mtu2), i,
                           rza1_soc_irq(s, rza1h_mtu2_irq_gic(i)));
    }

    /* RIIC -- upgraded from a bare RAM region to a real device (riic.c),
     * 2026-09-08 second pass, once body.bin's own cold-boot RIIC2 read
     * was found busy-waiting forever on this channel's completion
     * interrupt with no way for it to ever fire (see README.md). All 3
     * channels wired identically. 2026-11-21: riic_v2.c, the controller modelled
     * as the part with board-attached slaves, replaced riic.c's phase machine, which
     * assumed the IC-7300's EEPROM driver (see riic_v2.c's file comment). */
    for (ch = 0; ch < RZA1_SOC_NUM_RIIC; ch++) {
        SysBusDevice *riic = SYS_BUS_DEVICE(s->riic[ch]);
        int irq_base = RZA1H_RIIC_IRQ_BASE0 + ch * RZA1H_RIIC_IRQ_STRIDE;
        int j;

        if (!sysbus_realize(riic, errp)) {
            return;
        }
        rza1_soc_map(s, DEVICE(riic), 0, RZA1H_RIIC0_BASE + ch * RZA1H_RIIC_STRIDE,
                     RZA1_SOC_NO_OVERLAP);
        for (j = 0; j < 6; j++) {
            sysbus_connect_irq(riic, j, rza1_soc_irq(s, irq_base + j));
        }
    }

    /* Extension-roadmap item 4: eight real SCIF UARTs, matching real
     * hardware addresses/count (see rz_a1h.h). serial_hd(serial-base + i) hands channel
     * i whichever `-serial`/`-chardev` backend the command line gave it,
     * or NULL (scif.c's own CharBackend handling degrades gracefully --
     * TX is always logged regardless, see its own comment). */
    for (i = 0; i < RZA1H_SCIF_COUNT; i++) {
        SysBusDevice *scif = SYS_BUS_DEVICE(s->scif[i]);

        if (s->serial_base >= 0) {
            qdev_prop_set_chr(s->scif[i], "chardev", serial_hd(s->serial_base + i));
        }
        if (!sysbus_realize(scif, errp)) {
            return;
        }
        rza1_soc_map(s, DEVICE(scif), 0, RZA1H_SCIF0_BASE + i * RZA1H_SCIF_STRIDE, 0);
        sysbus_connect_irq(scif, 0, rza1_soc_irq(s, RZA1H_SCIF_TXI_BASE0 +
                                                    i * RZA1H_SCIF_TXI_STRIDE));
        sysbus_connect_irq(scif, 1, rza1_soc_irq(s, RZA1H_SCIF_RXI_BASE0 +
                                                    i * RZA1H_SCIF_RXI_STRIDE));
    }

    /* Extension-roadmap item 5: real MMCIF command/response/data protocol,
     * see mmc.c's own comment. */
    if (!rza1_soc_realize_child(s->mmc, errp)) {
        return;
    }
    rza1_soc_map(s, s->mmc, 0, RZA1H_MMC_BASE, 0);

    /* dmac.c -- channel 0 only, added 2026-09-09 once cold_boot_hw_init's
     * init chain was found depending on a real DMA-completion interrupt
     * right after MTU2 channel 3 (see mtu2.c and dmac.c's own comments).
     * Overlap-mapped: sits inside the broader "io-e8200000"
     * unimplemented-device catch-all above. Channels 1..7 -> DMAINT1..7
     * (2026-09-24, RSPI2 sweep reads, see dmac.c). */
    object_property_set_link(OBJECT(s->dmac), "memory", OBJECT(s->sysmem), &error_abort);
    if (!rza1_soc_realize_child(s->dmac, errp)) {
        return;
    }
    rza1_soc_map(s, s->dmac, 0, RZA1H_DMAC_BASE, 0);
    for (ch = 0; ch < RZA1H_DMAC_CHANNELS; ch++) {
        sysbus_connect_irq(SYS_BUS_DEVICE(s->dmac), ch,
                           rza1_soc_irq(s, RZA1H_DMAC_CH0_IRQ + ch));
    }

    /* sdhi.c -- the SD slot body.bin actually drives (not MMCIF, see sdhi.c).
     * The card is upstream's sd-card, backed by `-drive if=sd` (unit "sd-unit"); without one
     * the slot is empty. Overlap-mapped inside "io-e8030000". */
    {
        DriveInfo *di = s->sd_unit >= 0 ? drive_get(IF_SD, 0, s->sd_unit) : NULL;

        if (!rza1_soc_realize_child(s->sdhi, errp)) {
            return;
        }
        rza1_soc_map(s, s->sdhi, 0, RZA1H_SDHI0_BASE, 0);
        sysbus_connect_irq(SYS_BUS_DEVICE(s->sdhi), 0, rza1_soc_irq(s, RZA1H_SDHI0_CD_IRQ));
        sysbus_connect_irq(SYS_BUS_DEVICE(s->sdhi), 1,
                           rza1_soc_irq(s, RZA1H_SDHI0_ACCESS_IRQ));
        sysbus_connect_irq(SYS_BUS_DEVICE(s->sdhi), 2, rza1_soc_irq(s, RZA1H_SDHI0_SDIO_IRQ));
        qdev_connect_gpio_out_named(s->sdhi, "dma-req", 0,
                                    qdev_get_gpio_in_named(s->dmac, "sdhi-dreq", 0));
        if (di) {
            DeviceState *card = qdev_new(TYPE_SD_CARD);

            qdev_prop_set_drive_err(card, "drive", blk_by_legacy_dinfo(di), &error_fatal);
            qdev_realize_and_unref(card, qdev_get_child_bus(s->sdhi, "sd-bus"), &error_fatal);
        }
    }

    /* RSPI -- RSPI2 added 2026-09-09 once mtu2.c's own scif5_cmd_transmit_now
     * rate-limiter fix unblocked the shared DSP-comms ring far enough to
     * reach a real job-type-3 (RSPI2 transmit) entry (then rspi2.c).
     * Overlap-mapped: sits inside the broader "io-e8000000" unimplemented-device
     * catch-all above. SPRI2 wired 2026-09-24 for the fake FPGA's sweep reads.
     * 2026-11-21: rspi_v2.c, all five channels modelled as the part with the board's
     * peripherals on each one's "ssi" bus (see its file comment); every channel's
     * SPEI/SPRI/SPTI is wired. */
    for (i = 0; i < RZA1H_RSPI_COUNT; i++) {
        int j;

        if (!rza1_soc_realize_child(s->rspi[i], errp)) {
            return;
        }
        rza1_soc_map(s, s->rspi[i], 0, RZA1H_RSPI0_BASE + i * RZA1H_RSPI_STRIDE, 0);
        for (j = 0; j < 3; j++) {
            sysbus_connect_irq(SYS_BUS_DEVICE(s->rspi[i]), j,
                               rza1_soc_irq(s, RZA1H_RSPI_IRQ0 + i * RZA1H_RSPI_IRQ_STRIDE + j));
        }
    }

    /* ssif.c -- SSIF0/1, the CPU end of the DSP audio link (2026-09-24, see ssif.c).
     * Overlap-mapped inside "io-e8200000"; no IRQs (the firmware polls DMAC CHSTAT). */
    if (!rza1_soc_realize_child(s->ssif, errp)) {
        return;
    }
    rza1_soc_map(s, s->ssif, 0, RZA1H_SSIF_BASE, 0);

    /* openvg.c -- added 2026-09-21 (icom-main-idle-loop-not-reached thread).
     * The OpenVG graphics processor's completion interrupt (GIC ID 130,
     * INT0) is what releases the TMO_FEVR event-flag wait inside
     * slv5_periph_configure; without it ui_graphics_lifecycle_task never
     * reaches its own message loop, so the *0x2039064c handshake that
     * system_mode_request_dispatch blocks on is never acknowledged and boot
     * deadlocks one call short of main_idle_loop. Full derivation in
     * openvg.c's own file comment. Overlap-mapped: sits inside the broader
     * plain-RAM "io-e8100000" region above. Path tessellator block
     * (2026-09-23), see openvg.c "Path tessellator". */
    object_property_set_link(OBJECT(s->openvg), "memory", OBJECT(s->sysmem), &error_abort);
    if (!rza1_soc_realize_child(s->openvg, errp)) {
        return;
    }
    rza1_soc_map(s, s->openvg, 0, RZA1H_OPENVG_BASE, 1);
    rza1_soc_map(s, s->openvg, 1, RZA1H_OPENVG_TESS_BASE, 1);
    sysbus_connect_irq(SYS_BUS_DEVICE(s->openvg), 0, rza1_soc_irq(s, RZA1H_OPENVG_INT0_IRQ));

    /* adc.c -- added 2026-09-21, continued (OpenVG-rendering thread). Found via a
     * `-d unimp` steady-state survey: the ADC is the only region still touched continuously deep
     * into steady-state boot (every other unimplemented region is one-time config). Full
     * derivation in adc.c's own file comment. Overlap-mapped: sits inside the broader
     * "io-e8000000" unimplemented-device catch-all above. */
    if (!rza1_soc_realize_child(s->adc, errp)) {
        return;
    }
    rza1_soc_map(s, s->adc, 0, RZA1H_ADC_BASE, 1);
    sysbus_connect_irq(SYS_BUS_DEVICE(s->adc), 0, rza1_soc_irq(s, RZA1H_ADC_ADI_IRQ));

    /* usb.c -- USB0/USB1, registers only (2026-11-21, from the IC-705 session: its USB
     * driver polls INTSTS0.VBSTS millions of times at boot). VBUS is each one's "vbus"
     * property, the board's to set. USBI0/USBI1 are GIC 73/74. USB0 sits inside the
     * "io-e8000000" catch-all and USB1 inside "io-e8200000". */
    for (i = 0; i < RZA1_SOC_NUM_USB; i++) {
        if (!rza1_soc_realize_child(s->usb[i], errp)) {
            return;
        }
        rza1_soc_map(s, s->usb[i], 0, i ? RZA1H_USB1_BASE : RZA1H_USB0_BASE, 0);
        sysbus_connect_irq(SYS_BUS_DEVICE(s->usb[i]), 0, rza1_soc_irq(s, RZA1H_USB0_IRQ + i));
    }

    /* ether.c -- ETHER, only when the machine sets "has-ether" (2026-11-23, the IC-9700's LAN).
     * The IC-7300 and IC-705 have nothing on its pins and leave it off, so 0xE8203000 stays in
     * the "io-e8200000" catch-all for them, unchanged. Created here rather than in
     * instance_init so a machine without it has no such child at all. The NIC is the one a
     * -nic/-net names with model=rza1h-ether; a NIC with no model (QEMU's default "-net nic
     * -net user" when no network option is given) is not taken, so a radio with no network
     * option still has no cable (link down) and boots as before. The machine attaches the PHY
     * to the "mdc"/"mdio"/"link" outputs and "mdio-in" input after realize. */
    if (s->ether_enabled) {
        s->ether = rza1_soc_new_child(OBJECT(s), "ether", TYPE_RZA1H_ETHER);
        object_property_set_link(OBJECT(s->ether), "memory", OBJECT(s->sysmem), &error_abort);
        qemu_configure_nic_device(s->ether, false, NULL);
        if (!rza1_soc_realize_child(s->ether, errp)) {
            return;
        }
        rza1_soc_map(s, s->ether, 0, RZA1H_ETHER_BASE, 0);
        sysbus_connect_irq(SYS_BUS_DEVICE(s->ether), 0, rza1_soc_irq(s, RZA1H_ETHERI_IRQ));
    }

    qemu_register_reset(rza1_soc_cpu_reset, s);
}

/* memory: the container the SoC maps everything into and the CPU sees (default: system
 * memory; see realize). num-irq 576, what a real IC-9700's GICD_TYPER reports (ITLinesNumber
 * 17, 32 x 18 lines; a separate clean-room project's silicon readback, 4 Dec 2026). It was 608, chosen to cover
 * the manual's interrupt table up to ID 586, but the part itself implements 0-575, and no
 * model here raises an ID above 575; so firmware sees the same count and the same RAZ/WI
 * above it as on silicon. The IC-9700 firmware enables IDs above 320, the old
 * IC-7300-only value.
 * flash-base/flash-size: the boot-mode-3 SPI XIP window, notes/base-loader.md.
 * serial-base: SCIFn takes -serial number serial-base + n; sd-unit: SDHI0's card is
 * -drive if=sd,unit=sd-unit. A second SoC in one machine sets these (or -1, for none) so
 * the two don't claim the same backends.
 * has-ether: instantiate ETHER (ether.c); off unless the board has its PHY wired. */
static const Property rza1_soc_properties[] = {
    DEFINE_PROP_LINK("ram", RZA1SocState, ram, TYPE_MEMORY_REGION, MemoryRegion *),
    DEFINE_PROP_LINK("memory", RZA1SocState, memory, TYPE_MEMORY_REGION, MemoryRegion *),
    DEFINE_PROP_STRING("cpu-type", RZA1SocState, cpu_type),   /* default cortex-a9 */
    DEFINE_PROP_UINT32("num-irq", RZA1SocState, num_irq, RZA1H_GIC_NUM_IRQ),
    DEFINE_PROP_UINT64("flash-base", RZA1SocState, flash_base, RZA1H_FLASH_BASE),
    DEFINE_PROP_UINT64("flash-size", RZA1SocState, flash_size, RZA1H_FLASH_SIZE),
    DEFINE_PROP_INT32("serial-base", RZA1SocState, serial_base, 0),
    DEFINE_PROP_INT32("sd-unit", RZA1SocState, sd_unit, 0),
    DEFINE_PROP_BOOL("has-ether", RZA1SocState, ether_enabled, false),
};

static void rza1_soc_class_init(ObjectClass *oc, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(oc);

    dc->realize = rza1_soc_realize;
    /* Owns the CPU and system-memory mappings: one per machine, never from -device. */
    dc->user_creatable = false;
    device_class_set_props(dc, rza1_soc_properties);
}

static const TypeInfo rza1_soc_info = {
    .name               = TYPE_RZA1_SOC,
    .parent             = TYPE_DEVICE,
    .instance_size      = sizeof(RZA1SocState),
    .instance_init      = rza1_soc_init,
    .class_init         = rza1_soc_class_init,
};

static void rza1_soc_register_types(void)
{
    type_register_static(&rza1_soc_info);
}

type_init(rza1_soc_register_types)
