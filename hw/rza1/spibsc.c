/*
 * RZ/A1H SPI multi I/O bus controller (SPIBSC0/1) + the serial flash behind it -- on the IC-7300
 * the boot flash (IC391, EN25Q64).
 *
 * Replaces spi_boot.c's one-register "always ready" stub (2026-09-25) so the firmware's own
 * SD-card updater can erase and program flash. External address space read mode (XIP at
 * 0x18000000) stays what it was: the flash contents are the "rza1h.flash" ROM region that
 * -kernel loads, read directly by the CPU. This device adds SPI operating mode, the register
 * sequence body.bin's flash driver uses (spi_flash_program 0x20024a60, spi_flash_erase_range
 * 0x20024bb8, status polls 0x2002497c/0x20024904; notes/firmware-update.md):
 *
 *   SMCMR[23:16] command, SMADR address, SMENR enables (CDE bit 14, ADE bits 11:8 = 0x7 for
 *   24-bit / 0xf for 32-bit, SPIDE bits 3:0 = 0x8/0xc/0xf for 8/16/32 data bits), SMWDR0 write
 *   data, SMRDR0 read data; SMCR = SPIE (bit 0, start) | SPIWE (1) | SPIRE (2) | SSLKP (8, keep
 *   SSL asserted after this transfer). Manual data transfers complete instantly.
 *
 * One SSL-asserted stretch is one flash command: the first transfer carries the opcode (+
 * address), later transfers only data, and the command completes when SSL is released. Data
 * words go to flash lowest byte first, so XIP reads return what the firmware had in RAM (it
 * memcmp()s flash against its buffer afterwards). NOR semantics: program ANDs, erase sets 0xff.
 *
 * Flash commands: 06 WREN, 04 WRDI, 05 RDSR, 01 WRSR, 9F RDID ("jedec-id"), 03/0B read,
 * 02 page program (wraps in the 256-byte page), 20 4K erase, D8 64K erase, C7/60 chip erase.
 * Program/erase need WEL, which they clear. The flash is never busy (WIP reads 0).
 *
 * `-global rza1h-spibsc.save-file=PATH` writes the whole flash to PATH after every
 * erase/program, so an update's result survives into the next run (-kernel PATH).
 *
 * 2026-11-21 (SoC split): the flash part is properties, set by the machine -- "flash-size"
 * and "jedec-id" (IC-7300 EN25Q64: 8 MiB, 1C 70 17; IC-9700 S25FL127S: 16 MiB, 01 20 18;
 * IC-705 IS25LP128: 16 MiB, 9D 60 18) -- and the XIP window is "flash-base" on the SoC's bus
 * ("memory"). The SoC has two of these: SPIBSC0 at 0x3FEFA000 with its window at 0x18000000,
 * and SPIBSC1 at 0x3FEFB000 with its window at 0x1C000000. The SoC backs only SPIBSC0's
 * window (the -kernel image); a machine may map an image of its own over SPIBSC1's, and
 * without one SPIBSC1's flash reads as nothing and ignores writes.
 *
 * RZA1H_DEBUG=spibsc logs each command.
 *
 * Rev.7 17.4.4/17.4.18: a burst retained by RBE+SSLE keeps SSLF=1 and
 * TEND=0 until SSLN. A one-access XIP tap observes the first read, then
 * restores the direct ROM mapping while SSL remains asserted. This avoids
 * turning every instruction/asset read into MMIO merely to track SSL.
 * Manual transfers require MD=1 and a negated XIP SSL. CMNCR.IO3FV=00
 * drives the flash's IO3 control pin low; high or Hi-Z (board pull-up) is
 * required for the single-bit command sequences modelled here.
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "qemu/units.h"
#include "hw/core/qdev-properties.h"
#include "hw/core/sysbus.h"
#include "qemu/log.h"
#include "qemu/module.h"
#include "qom/object.h"

#include "rz_a1h.h"
#include "rza1h_debug.h"
#include "rza1_bus.h"

OBJECT_DECLARE_SIMPLE_TYPE(RZA1HSpibscState, RZA1H_SPIBSC)

#define SPIBSC_SIZE   0x100
#define CMNCR         0x00
#define DRCR          0x0c
#define SMCR          0x20
#define SMCMR         0x24
#define SMADR         0x28
#define SMENR         0x30
#define SMRDR0        0x38
#define SMWDR0        0x40
#define CMNSR         0x48

#define CMNCR_MD      (1u << 31)
#define DRCR_SSLE     (1u << 0)
#define DRCR_RBE      (1u << 8)
#define DRCR_RCF      (1u << 9)
#define DRCR_SSLN     (1u << 24)
#define SMCR_SPIE     (1 << 0)
#define SMCR_SPIWE    (1 << 1)
#define SMCR_SPIRE    (1 << 2)
#define SMCR_SSLKP    (1 << 8)
#define SMENR_CDE     (1 << 14)
#define CMNSR_TEND    (1 << 0)
#define CMNSR_SSLF    (1 << 1)

#define FLASH_SIZE    (s->flash_size)       /* "flash-size", 8 MiB EN25Q64 on the IC-7300 */
#define FLASH_PAGE    256
#define SR_WIP        (1 << 0)
#define SR_WEL        (1 << 1)

struct RZA1HSpibscState {
    SysBusDevice parent_obj;
    MemoryRegion iomem;
    MemoryRegion xip_tap;
    MemoryRegion *flash_memory; /* backing ROM, independent of the XIP tap */
    bool xip_ssl;
    uint32_t regs[SPIBSC_SIZE / 4];
    char *save_file;
    /* The XIP window the flash content lives in (the SoC's flash ROM), on the SoC's bus --
     * see rza1_bus.h. */
    MemoryRegion *memory;
    AddressSpace memory_as;
    AddressSpace *as;
    uint64_t flash_base;
    uint32_t flash_size;
    uint32_t jedec_id;
    uint32_t cr1_reset;
    uint8_t cr1;                /* S25FL configuration register, separate from SR1 */

    bool ssl;                   /* a command is open (SSL asserted) */
    uint8_t cmd;
    uint32_t addr;              /* flash byte address the next data byte goes to / comes from */
    uint8_t sr;                 /* status register */
    uint8_t rdid_pos;
    uint32_t prog_bytes;
    uint32_t prog_start;        /* first address of the open page program, for the log */
    uint8_t wrsr[2];            /* bytes clocked into the open WRSR, for the log */
    uint8_t wrsr_len;
    bool dirty;
};

static void spibsc_xip_update(RZA1HSpibscState *s)
{
    uint32_t drcr = s->regs[DRCR / 4];

    /* A board may map SPIBSC1's ROM after the SoC is realized. Discover
     * that backing before enabling the tap, which must never read itself. */
    if (!s->flash_memory && (drcr & (DRCR_RBE | DRCR_SSLE)) ==
                            (DRCR_RBE | DRCR_SSLE)) {
        hwaddr offset, length = s->flash_size;
        MemoryRegion *mr;
        RCU_READ_LOCK_GUARD();

        mr = address_space_translate(s->as, s->flash_base, &offset, &length,
                                     false, MEMTXATTRS_UNSPECIFIED);
        if (memory_region_is_ram(mr) && offset == 0 && length >= s->flash_size) {
            s->flash_memory = mr;
        }
    }
    memory_region_set_enabled(&s->xip_tap, s->flash_memory && !s->xip_ssl &&
                              !(s->regs[CMNCR / 4] & CMNCR_MD) &&
                              (drcr & (DRCR_RBE | DRCR_SSLE)) ==
                              (DRCR_RBE | DRCR_SSLE));
}

static uint64_t spibsc_xip_read(void *opaque, hwaddr offset, unsigned size)
{
    RZA1HSpibscState *s = opaque;
    uint64_t value = 0;

    memcpy(&value, (uint8_t *)memory_region_get_ram_ptr(s->flash_memory) + offset, size);
    s->xip_ssl = true;
    spibsc_xip_update(s);
    return le64_to_cpu(value);
}

static const MemoryRegionOps spibsc_xip_ops = {
    .read = spibsc_xip_read,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .valid = { .min_access_size = 1, .max_access_size = 4 },
};

static void flash_read(RZA1HSpibscState *s, uint32_t addr, uint8_t *buf, int len)
{
    if (s->flash_memory) {
        memcpy(buf, (uint8_t *)memory_region_get_ram_ptr(s->flash_memory) +
                    (addr % FLASH_SIZE), len);
    } else {
        address_space_read(s->as, s->flash_base + (addr % FLASH_SIZE),
                           MEMTXATTRS_UNSPECIFIED, buf, len);
    }
}

static void flash_write(RZA1HSpibscState *s, uint32_t addr, const uint8_t *buf, int len)
{
    address_space_write_rom(s->as, s->flash_base + (addr % FLASH_SIZE),
                            MEMTXATTRS_UNSPECIFIED, buf, len);
}

static void spibsc_save(RZA1HSpibscState *s)
{
    g_autofree uint8_t *img = NULL;
    g_autoptr(GError) err = NULL;

    if (!s->dirty || !s->save_file || !*s->save_file) {
        return;
    }
    img = g_malloc(FLASH_SIZE);
    flash_read(s, 0, img, FLASH_SIZE);
    if (!g_file_set_contents(s->save_file, (const char *)img, FLASH_SIZE, &err)) {
        qemu_log_mask(LOG_GUEST_ERROR, "rza1h-spibsc: saving flash to %s: %s\n",
                      s->save_file, err->message);
    }
    s->dirty = false;
}

static void flash_erase(RZA1HSpibscState *s, uint32_t start, uint32_t len)
{
    g_autofree uint8_t *ff = g_malloc(len);

    memset(ff, 0xff, len);
    flash_write(s, start, ff, len);
    s->dirty = true;
}

/* The command's opcode (+ address) has just been clocked out with SSL asserted. */
static void flash_begin(RZA1HSpibscState *s, uint8_t cmd, uint32_t addr, bool have_addr)
{
    s->cmd = cmd;
    s->addr = addr % FLASH_SIZE;
    s->rdid_pos = 0;
    s->prog_bytes = 0;
    s->prog_start = s->addr;
    s->wrsr_len = 0;
    switch (cmd) {
    case 0x06:
        s->sr |= SR_WEL;
        break;
    case 0x04:
        s->sr &= ~SR_WEL;
        break;
    case 0x20:
    case 0xd8:
        if (!have_addr || !(s->sr & SR_WEL)) {
            break;
        }
        {
            uint32_t size = cmd == 0x20 ? 0x1000 : 0x10000;
            uint32_t start = s->addr & ~(size - 1);

            rza1h_debug("spibsc", "erase %uK at 0x%06x", size / 1024, start);
            flash_erase(s, start, size);
        }
        s->sr &= ~SR_WEL;
        break;
    case 0xc7:
    case 0x60:
        if (s->sr & SR_WEL) {
            rza1h_debug("spibsc", "chip erase");
            flash_erase(s, 0, FLASH_SIZE);
        }
        s->sr &= ~SR_WEL;
        break;
    default:
        break;
    }
}

static void flash_data_out(RZA1HSpibscState *s, uint8_t b)      /* host -> flash */
{
    switch (s->cmd) {
    case 0x01:                  /* WRSR: keep only the block-protect bits' storage */
        if (s->wrsr_len < sizeof(s->wrsr)) {
            s->wrsr[s->wrsr_len++] = b;
        }
        if (s->sr & SR_WEL) {
            if (s->wrsr_len == 1) {
                s->sr = (b & 0xbc) | SR_WEL;
            } else if (s->wrsr_len == 2 && (s->jedec_id >> 16) == 0x01) {
                s->cr1 = b;
            }
        }
        break;
    case 0x02:
        if (s->sr & SR_WEL) {
            uint8_t old;
            uint32_t page = s->addr & ~(FLASH_PAGE - 1);

            flash_read(s, s->addr, &old, 1);
            old &= b;
            flash_write(s, s->addr, &old, 1);
            s->addr = page | ((s->addr + 1) & (FLASH_PAGE - 1));
            s->prog_bytes++;
            s->dirty = true;
        }
        break;
    default:
        break;
    }
}

static uint8_t flash_data_in(RZA1HSpibscState *s)               /* flash -> host */
{
    const uint8_t rdid[3] = { s->jedec_id >> 16, s->jedec_id >> 8, s->jedec_id };
    uint8_t b = 0xff;

    switch (s->cmd) {
    case 0x05:
        return s->sr;
    case 0x35:                  /* S25FL127S RDCR, datasheet 10.3.3 */
        return (s->jedec_id >> 16) == 0x01 ? s->cr1 : 0xff;
    case 0x9f:
        return s->rdid_pos < 3 ? rdid[s->rdid_pos++] : 0;
    case 0x03:
    case 0x0b:
        flash_read(s, s->addr, &b, 1);
        s->addr = (s->addr + 1) % FLASH_SIZE;
        return b;
    default:
        return 0xff;
    }
}

static void flash_end(RZA1HSpibscState *s)
{
    if (s->cmd == 0x02 || s->cmd == 0x01) {
        if (s->cmd == 0x02 && s->prog_bytes) {
            rza1h_debug("spibsc", "page program: %u bytes at 0x%06x up to 0x%06x",
                        s->prog_bytes, s->prog_start, s->addr);
        }
        /*
         * The value a guest writes to the status register says what it believes about the
         * part (QE, block protection) -- the 705's updater is claimed to write 0x42 -- and
         * the model keeps only some of it, so the log is the one place that value survives.
         */
        if (s->cmd == 0x01 && s->wrsr_len) {
            rza1h_debug("spibsc", "write status register: 0x%02x%s (WEL %s)", s->wrsr[0],
                        s->wrsr_len > 1 ? " +1 byte" : "", (s->sr & SR_WEL) ? "set" : "clear");
        }
        s->sr &= ~SR_WEL;
    }
    s->ssl = false;
    spibsc_save(s);
}

static void spibsc_transfer(RZA1HSpibscState *s, uint32_t smcr)
{
    uint32_t enr = s->regs[SMENR / 4];
    int nbytes = 0;

    bool io3_low = ((s->regs[CMNCR / 4] >> 14) & 3) == 0;

    if (io3_low) {
        qemu_log_mask(LOG_GUEST_ERROR, "rza1h-spibsc: IO3 driven low during manual transfer\n");
        s->ssl = true;
        s->cmd = 0;             /* the flash cannot accept a command */
    } else if ((enr & SMENR_CDE) && !s->ssl) {
        int ade = (enr >> 8) & 0xf;

        s->ssl = true;
        flash_begin(s, (s->regs[SMCMR / 4] >> 16) & 0xff, s->regs[SMADR / 4],
                    ade == 0x7 || ade == 0xf);
    } else if (!s->ssl) {
        s->ssl = true;      /* data-only transfer with no open command: talk to nothing */
        s->cmd = 0;
    }
    switch (enr & 0xf) {
    case 0x8: nbytes = 1; break;
    case 0xc: nbytes = 2; break;
    case 0xf: nbytes = 4; break;
    default: break;
    }
    if (nbytes && (smcr & SMCR_SPIWE)) {
        uint32_t w = s->regs[SMWDR0 / 4];

        for (int i = 0; i < nbytes; i++) {
            flash_data_out(s, w >> (8 * i));
        }
    }
    if (nbytes && (smcr & SMCR_SPIRE)) {
        uint32_t r = 0;

        for (int i = 0; i < nbytes; i++) {
            r |= (uint32_t)flash_data_in(s) << (8 * i);
        }
        s->regs[SMRDR0 / 4] = r;
    }
    if (!(smcr & SMCR_SSLKP)) {
        flash_end(s);
    }
}

static uint64_t spibsc_read(void *opaque, hwaddr offset, unsigned size)
{
    RZA1HSpibscState *s = RZA1H_SPIBSC(opaque);
    uint32_t v;

    if ((offset & ~3) == CMNSR) {
        v = (s->xip_ssl ? 0 : CMNSR_TEND) |
            ((s->xip_ssl || s->ssl) ? CMNSR_SSLF : 0);
    } else {
        v = s->regs[offset / 4];
    }
    return extract32(v, (offset & 3) * 8, size * 8);
}

static void spibsc_write(void *opaque, hwaddr offset, uint64_t value, unsigned size)
{
    RZA1HSpibscState *s = RZA1H_SPIBSC(opaque);
    uint32_t *r = &s->regs[offset / 4];

    uint32_t next = deposit32(*r, (offset & 3) * 8, size * 8, value);

    if ((offset & ~3) == CMNSR || (offset & ~3) == SMRDR0) {
        return;
    }
    if ((offset & ~3) == CMNCR && s->xip_ssl) {
        qemu_log_mask(LOG_GUEST_ERROR, "rza1h-spibsc: CMNCR changed before XIP SSLN\n");
        return;
    }
    *r = next;
    if ((offset & ~3) == DRCR) {
        if ((next & (DRCR_SSLN | DRCR_RBE | DRCR_SSLE)) ==
            (DRCR_SSLN | DRCR_RBE | DRCR_SSLE)) {
            s->xip_ssl = false;
        }
        *r &= ~(DRCR_SSLN | DRCR_RCF);
    }
    spibsc_xip_update(s);
    if ((offset & ~3) == SMCR && (*r & SMCR_SPIE)) {
        if (!(s->regs[CMNCR / 4] & CMNCR_MD)) {
            qemu_log_mask(LOG_GUEST_ERROR, "rza1h-spibsc: SPI-mode transfer started with "
                          "CMNCR.MD=0 (external address read mode)\n");
        } else if (!s->xip_ssl) {
            spibsc_transfer(s, *r);
        }
        *r &= ~SMCR_SPIE;
    }
}

static const MemoryRegionOps spibsc_ops = {
    .read = spibsc_read,
    .write = spibsc_write,
    .valid.min_access_size = 1,
    .valid.max_access_size = 4,
    .endianness = DEVICE_LITTLE_ENDIAN,
};

static void spibsc_reset(DeviceState *dev)
{
    RZA1HSpibscState *s = RZA1H_SPIBSC(dev);

    memset(s->regs, 0, sizeof(s->regs));
    s->regs[CMNCR / 4] = 0x01aa4000;
    s->ssl = false;
    s->xip_ssl = false;
    s->sr = 0;
    s->cr1 = s->cr1_reset;
    spibsc_xip_update(s);
}

static void spibsc_init(Object *obj)
{
    RZA1HSpibscState *s = RZA1H_SPIBSC(obj);

    memory_region_init_io(&s->iomem, obj, &spibsc_ops, s, TYPE_RZA1H_SPIBSC, SPIBSC_SIZE);
    sysbus_init_mmio(SYS_BUS_DEVICE(obj), &s->iomem);
}

static void spibsc_realize(DeviceState *dev, Error **errp)
{
    RZA1HSpibscState *s = RZA1H_SPIBSC(dev);

    if (!s->flash_size || (s->flash_size & (s->flash_size - 1))) {
        error_setg(errp, "flash-size %u: must be a power of two", s->flash_size);
        return;
    }
    s->as = rza1h_bus_as(s->memory, &s->memory_as, "rza1h-spibsc");
    memory_region_init_io(&s->xip_tap, OBJECT(s), &spibsc_xip_ops, s,
                          "spibsc-xip-tap", s->flash_size);
    memory_region_set_enabled(&s->xip_tap, false);
    memory_region_add_subregion_overlap(s->memory, s->flash_base, &s->xip_tap, 2);
}

static const Property spibsc_props[] = {
    DEFINE_PROP_LINK("flash-memory", RZA1HSpibscState, flash_memory,
                     TYPE_MEMORY_REGION, MemoryRegion *),
    DEFINE_PROP_UINT32("cr1-reset", RZA1HSpibscState, cr1_reset, 0),
    DEFINE_PROP_STRING("save-file", RZA1HSpibscState, save_file),
    DEFINE_PROP_LINK("memory", RZA1HSpibscState, memory, TYPE_MEMORY_REGION, MemoryRegion *),
    DEFINE_PROP_UINT64("flash-base", RZA1HSpibscState, flash_base, RZA1H_FLASH_BASE),
    DEFINE_PROP_UINT32("flash-size", RZA1HSpibscState, flash_size, 8 * MiB),
    DEFINE_PROP_UINT32("jedec-id", RZA1HSpibscState, jedec_id, 0x1c7017),
};

static void spibsc_class_init(ObjectClass *oc, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(oc);

    dc->realize = spibsc_realize;
    device_class_set_legacy_reset(dc, spibsc_reset);
    device_class_set_props(dc, spibsc_props);
}

static const TypeInfo spibsc_info = {
    .name          = TYPE_RZA1H_SPIBSC,
    .parent        = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(RZA1HSpibscState),
    .instance_init = spibsc_init,
    .class_init    = spibsc_class_init,
};

static void spibsc_register_types(void)
{
    type_register_static(&spibsc_info);
}

type_init(spibsc_register_types)
