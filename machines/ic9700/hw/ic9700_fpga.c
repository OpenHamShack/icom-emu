/*
 * IC-9700 FPGA register window on CS1 (0x04000000): the identity registers and the
 * spectrum scope's two sweep units.
 *
 * After the CPLD has configured the FPGA (ic9700_cs2.c), main keeps a shadow of the FPGA's
 * registers and refreshes it through a job queue at 0x204b72c0 (main @0x201025b4). Reads
 * are plain bus reads, by register id, from 0x04000400 + group * 0x40 + 0x340.. (main
 * @0x200fc814); writes go by another path (DMA ch10 on port 10, notes/bring-up.md gate 6)
 * and do not land here.
 *
 * At power-up main reads 0x040007ec and requires the ASCII bytes "Icom" (main @0x200fcbb0).
 * Without them it clears the "FPGA present" flag at 0x204b6a8a, queues no further reads,
 * and the FPGA version never reaches the version table; the power-up check (main
 * @0x200698a8, code 2) then shows "the FPGA firmware version is different, redo the
 * firmware update". The version is the next word (main @0x200fcca8 formats it into
 * table +0x10): bytes 2, 1 and 0 are ASCII and become "B2.B1B0", and bits 24-27 are a
 * number printed as two decimal digits after it. The check compares only "3.27".
 *
 *   0x7e8  read with id 0xf; its low nibble gates reads of ids < 0x10 (reads 0)
 *   0x7ec  "Icom"
 *   0x7f0  FPGA version, "3.27" for 9700E150's check ("fpga-version")
 *   0x7f4  formatted into table +0x16; meaning unknown, the same value for now
 *   0x7f8, 0x7fc  formatted into table +0x1d/+0x23 (another unit?); read 0
 *
 * Scope units (22 Nov). Unit 0 (0x800) sweeps the MAIN band and unit 1 (0xc00) the SUB
 * band; main alternates between them when both scopes are on (@0x20103f78). Main writes
 * four words per unit through its job queue, which here are plain bus stores (the queue's
 * type-1 job, main @0x200fc5e4), and only when one changed (@0x2010328c):
 *   +0x0  flags: bits 30-31 mode, bit 7, 5-6, 3-4 settings, bit 2 "settings changed",
 *         bit 1 hold-ish, bit 0 (main @0x2010367c); not interpreted here
 *   +0x4  frequency in Hz: the band's frequency in centre mode (145000000 seen live;
 *         SSB adds a +-1500 Hz offset, @0x201034a0). Fixed mode is not checked; it is
 *         taken as the centre of the span either way.
 *   +0x8  full span in units of 100 Hz (500 for +-25 kHz, seen live)
 *   +0xc  bits 0-3 a sweep request number, bits 8-11 a settings generation (the low and
 *         high nibbles of byte +0x26 of main's per-unit table at 0x204b7fbc + 40 * n)
 * The status word at +0x10 is the handshake: main @0x20103134 starts the read only once
 * status bits 0-3 and 8-11 equal those two numbers, so the FPGA answers a request by
 * echoing them when the sweep is done. Main then points DMAC ch1 at unit + 0x40 and copies
 * 0x1dc bytes to 0x204b7c00 (block mode, both addresses incrementing, so the "FIFO" is a
 * plain 476-byte window that dmac.c reads with one address_space_read). When the copy is
 * done (DMAINT1, @0x20103098), main @0x20103eec takes the first 475 bytes as the trace,
 * left to right, adds (ref level halfword at 0x204799dc + 0x1f4 * n + 0x78) / 5 - 80 and
 * clamps to 0..0xa0, the CI-V waveform scale; byte 475 is padding. The halfword is the
 * band's REF level in 0.1 dB with 200 = 0 dB (main @0x2001d8c0, the CI-V 27 19 reply,
 * sends |v - 200| * 10 as 0.01 dB and a sign; the REF window reads +10.0 dB at 300), so a
 * raw value v draws at v - 40 + 2 * REF_dB. Then it bumps the request number and rewrites
 * +0xc, which asks for the next sweep.
 *
 * The scale (measured on the LCD, 22 Nov): the plot is 0..160 bottom to top, 32 px in the
 * normal scope and 56 px expanded, with 8 grid divisions of 20 units each; the header says
 * 10 dB a division, and REF +10 dB lifts the trace by exactly one division. So 2 raw units
 * are 1 dB on the grid, the plot spans 80 dB, and the bottom line is raw 40 at REF 0. Point
 * 0 is drawn at the left edge ("-25k"), so the trace is in ascending frequency if the FPGA
 * sends it lowest first, as Icom's CI-V waveform data (which main forwards) does.
 *
 * So the model echoes +0xc into +0x10 "scope-sweep-ms" of virtual time after +0xc was
 * written, and builds the sweep at that moment: a noise floor ("scope-floor", raw units)
 * with grass, plus "scope-signals", "offset_hz:level_db,...", each a peak level_db (true dB
 * on the scope's grid) above the middle of the grass at offset_hz from the frequency in +0x4
 * (an offset of 1 MHz or more is taken as an absolute frequency instead, so a carrier stays
 * put while you tune). The default floor puts the grass in the lowest division at REF 0,
 * about 3 to 8.5 dB above the bottom line: where an Icom scope's noise sits with no antenna
 * signal, and why the manual's cure for "signals do not show" is a higher REF level. That is
 * a judgement from the manuals and the 7300/9700 look, not a measurement of a real radio.
 * Unaveraged log-detected noise wanders several dB, so the grass is 6 dB high.
 * Without the delay main would read a sweep on every pass of its loop, which costs
 * emulation time for nothing; the real FPGA's sweep rate is not known. The noise comes
 * from a fixed-seed generator rather than the host's, so -icount runs repeat exactly.
 *
 * Everything else reads 0 and is logged as unimplemented, as the unimp region that
 * covered this window did, so the probe report still shows what the firmware touches.
 * SPDX-License-Identifier: GPL-2.0-or-later
 */
#include "qemu/osdep.h"
#include "qapi/error.h"
#include "qemu/log.h"
#include "qemu/timer.h"
#include "hw/core/qdev-properties.h"
#include "hw/core/sysbus.h"
#include "qom/object.h"
#include "rza1h_debug.h"
#include "ic9700.h"

OBJECT_DECLARE_SIMPLE_TYPE(IC9700FpgaState, IC9700_FPGA)

#define FPGA_ID       0x7ec
#define FPGA_VERSION  0x7f0
#define FPGA_VERSION2 0x7f4

#define SCOPE_UNITS      2
#define SCOPE_UNIT_BASE  0x800
#define SCOPE_UNIT_SIZE  0x400
#define SCOPE_STATUS     0x10
#define SCOPE_DATA       0x40
#define SCOPE_DATA_LEN   0x1dc      /* main's DMA count; 475 points and a pad byte */
#define SCOPE_POINTS     475
#define SCOPE_SIGNALS    8
#define SCOPE_GRASS      12         /* noise floor spread, raw units (6 dB) */
#define SCOPE_PER_DB     2          /* main's grid: 20 units a 10 dB division */

typedef struct ScopeSignal {
    int64_t hz;                     /* offset from +0x4, or absolute if >= 1 MHz */
    int level_db;                   /* peak above the floor */
} ScopeSignal;

typedef struct ScopeUnit {
    uint32_t reg[4];                /* +0x0 .. +0xc as main wrote them */
    uint32_t status;
    uint32_t pending;               /* +0xc echo waiting for its sweep to finish */
    bool busy;
    int64_t ready_ns;
    uint8_t data[SCOPE_DATA_LEN];
} ScopeUnit;

struct IC9700FpgaState {
    SysBusDevice parent_obj;
    MemoryRegion iomem;
    char *version;
    uint32_t version_word;
    char *scope_signals;
    uint8_t scope_floor;
    uint32_t scope_sweep_ms;
    ScopeSignal sig[SCOPE_SIGNALS];
    int nsig;
    uint32_t rng;
    ScopeUnit unit[SCOPE_UNITS];
};

static uint32_t scope_rand(IC9700FpgaState *s)
{
    s->rng ^= s->rng << 13;     /* xorshift32 */
    s->rng ^= s->rng >> 17;
    s->rng ^= s->rng << 5;
    return s->rng;
}

static void scope_sweep(IC9700FpgaState *s, int n)
{
    ScopeUnit *u = &s->unit[n];
    uint32_t centre = u->reg[1];
    int64_t span = (int64_t)(u->reg[2] ? u->reg[2] : 500) * 100;

    for (int i = 0; i < SCOPE_POINTS; i++) {
        u->data[i] = s->scope_floor + scope_rand(s) % SCOPE_GRASS;
    }
    u->data[SCOPE_POINTS] = 0;
    for (int k = 0; k < s->nsig; k++) {
        int64_t off = s->sig[k].hz >= 1000000 ? s->sig[k].hz - centre : s->sig[k].hz;
        int64_t c = SCOPE_POINTS / 2 + (off * SCOPE_POINTS + (off < 0 ? -span : span) / 2)
                    / span;
        int peak = s->scope_floor + SCOPE_GRASS / 2 + s->sig[k].level_db * SCOPE_PER_DB +
                   scope_rand(s) % 3;

        /* A narrow carrier: -3 dB one point out, -12 dB two out, -27 dB three out. */
        for (int d = -4; d <= 4; d++) {
            int64_t i = c + d;
            int v = peak - 6 * d * d;

            if (i >= 0 && i < SCOPE_POINTS && v > u->data[i]) {
                u->data[i] = MIN(v, 0xff);      /* main clamps at 0xa0 after the REF offset */
            }
        }
    }
    rza1h_debug("fpga", "scope unit %d sweep %#x: %u Hz, span %" PRId64 " Hz", n,
                u->status, centre, span);
}

/* Unit n's status word. The pending echo becomes visible, with a fresh sweep, once the
 * sweep time has passed since main asked for it. */
static uint32_t scope_status(IC9700FpgaState *s, int n)
{
    ScopeUnit *u = &s->unit[n];

    if (u->busy && qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) >= u->ready_ns) {
        u->busy = false;
        u->status = u->pending;
        scope_sweep(s, n);
    }
    return u->status;
}

static uint32_t fpga_reg(IC9700FpgaState *s, hwaddr a, bool *known)
{
    *known = true;
    if (a >= SCOPE_UNIT_BASE && a < SCOPE_UNIT_BASE + SCOPE_UNITS * SCOPE_UNIT_SIZE) {
        int n = (a - SCOPE_UNIT_BASE) / SCOPE_UNIT_SIZE;
        hwaddr r = (a - SCOPE_UNIT_BASE) % SCOPE_UNIT_SIZE;
        uint32_t w;

        if (r < SCOPE_STATUS) {
            return s->unit[n].reg[r / 4];
        }
        if (r == SCOPE_STATUS) {
            return scope_status(s, n);
        }
        if (r >= SCOPE_DATA && r < SCOPE_DATA + SCOPE_DATA_LEN) {
            memcpy(&w, &s->unit[n].data[r - SCOPE_DATA], 4);
            return le32_to_cpu(w);
        }
    }
    switch (a) {
    case FPGA_ID:
        return 'I' | 'c' << 8 | 'o' << 16 | (uint32_t)'m' << 24;
    case FPGA_VERSION:
    case FPGA_VERSION2:
        return s->version_word;
    default:
        *known = false;
        return 0;
    }
}

static uint64_t fpga_read(void *opaque, hwaddr addr, unsigned size)
{
    IC9700FpgaState *s = opaque;
    bool known;
    uint32_t w = fpga_reg(s, addr & ~3, &known);
    uint64_t v = extract64(w, (addr & 3) * 8, size * 8);

    if (known) {
        /* The status poll and the sweep window are read every pass; scope_sweep logs. */
        if (addr < SCOPE_UNIT_BASE) {
            rza1h_debug("fpga", "read  %#06" HWADDR_PRIx " = %#" PRIx64, addr, v);
        }
    } else {
        qemu_log_mask(LOG_UNIMP, "ic9700-fpga: read  0x%08" HWADDR_PRIx " size %u\n",
                      IC9700_FPGA_BASE + addr, size);
    }
    return v;
}

static void fpga_write(void *opaque, hwaddr addr, uint64_t v, unsigned size)
{
    IC9700FpgaState *s = opaque;
    hwaddr r = (addr - SCOPE_UNIT_BASE) % SCOPE_UNIT_SIZE;

    if (addr >= SCOPE_UNIT_BASE && addr < SCOPE_UNIT_BASE + SCOPE_UNITS * SCOPE_UNIT_SIZE &&
        r < SCOPE_STATUS) {
        int n = (addr - SCOPE_UNIT_BASE) / SCOPE_UNIT_SIZE;
        ScopeUnit *u = &s->unit[n];

        u->reg[r / 4] = deposit32(u->reg[r / 4], (r & 3) * 8, size * 8, v);
        rza1h_debug("fpga", "scope unit %d +%#x = %#x", n, (unsigned)(r & ~3),
                    u->reg[r / 4]);
        if (r / 4 == 3) {
            /* A new request (or new settings): answer it one sweep from now. */
            u->pending = u->reg[3] & 0x0f0f;
            u->busy = true;
            u->ready_ns = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) +
                          (int64_t)s->scope_sweep_ms * SCALE_MS;
        }
        return;
    }
    qemu_log_mask(LOG_UNIMP, "ic9700-fpga: write 0x%08" HWADDR_PRIx " size %u = %#" PRIx64 "\n",
                  IC9700_FPGA_BASE + addr, size, v);
}

static const MemoryRegionOps fpga_ops = {
    .read = fpga_read,
    .write = fpga_write,
    .valid.min_access_size = 1,
    .valid.max_access_size = 4,
    .endianness = DEVICE_LITTLE_ENDIAN,
};

/* "offset_hz:level_db,..." -- a comma list because a machine option cannot hold a line
 * break, and an empty string for a bare noise floor. */
static bool scope_parse_signals(IC9700FpgaState *s, const char *str, Error **errp)
{
    g_auto(GStrv) parts = g_strsplit(str, ",", -1);

    s->nsig = 0;
    for (char **p = parts; *p; p++) {
        int64_t hz;
        int db, used = 0;

        if (!**p) {
            continue;
        }
        if (s->nsig == SCOPE_SIGNALS ||
            sscanf(*p, "%" SCNd64 ":%d%n", &hz, &db, &used) != 2 || (*p)[used]) {
            error_setg(errp, "ic9700-fpga: scope-signals \"%s\": want up to %d "
                       "offset_hz:level_db entries, comma-separated", str, SCOPE_SIGNALS);
            return false;
        }
        s->sig[s->nsig++] = (ScopeSignal){ .hz = hz, .level_db = db };
    }
    return true;
}

static void fpga_realize(DeviceState *dev, Error **errp)
{
    IC9700FpgaState *s = IC9700_FPGA(dev);
    const char *v = s->version ? s->version : "";
    unsigned major, minor;

    /* "X.YY" -> 'X' in byte 2, 'Y' 'Y' in bytes 1 and 0; the two trailing digits read 00. */
    if (strlen(v) != 4 || v[1] != '.' || sscanf(v, "%1u.%2u", &major, &minor) != 2) {
        error_setg(errp, "ic9700-fpga: fpga-version \"%s\" is not X.YY", v);
        return;
    }
    s->version_word = (uint8_t)v[0] << 16 | (uint8_t)v[2] << 8 | (uint8_t)v[3];
    /* Default: a carrier at the centre and a weaker one half a division up at +12.5 kHz. */
    if (!scope_parse_signals(s, s->scope_signals ? s->scope_signals : "0:30,12500:18",
                             errp)) {
        return;
    }
    s->rng = 0x9700u;
    memory_region_init_io(&s->iomem, OBJECT(dev), &fpga_ops, s, "ic9700-fpga",
                          IC9700_FPGA_SIZE);
    sysbus_init_mmio(SYS_BUS_DEVICE(dev), &s->iomem);
}

static const Property fpga_props[] = {
    DEFINE_PROP_STRING("fpga-version", IC9700FpgaState, version),
    DEFINE_PROP_STRING("scope-signals", IC9700FpgaState, scope_signals),
    /* Bottom of the grass, raw. At REF 0 the plot's bottom line is raw 40, so 46 puts the
     * grass (46..57) 3 to 8.5 dB up, inside the lowest 10 dB division. */
    DEFINE_PROP_UINT8("scope-floor", IC9700FpgaState, scope_floor, 46),
    DEFINE_PROP_UINT32("scope-sweep-ms", IC9700FpgaState, scope_sweep_ms, 50),
};

static void fpga_class_init(ObjectClass *oc, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(oc);

    dc->realize = fpga_realize;
    device_class_set_props(dc, fpga_props);
}

static const TypeInfo fpga_info = {
    .name          = TYPE_IC9700_FPGA,
    .parent        = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(IC9700FpgaState),
    .class_init    = fpga_class_init,
};

static void fpga_register(void)
{
    type_register_static(&fpga_info);
}
type_init(fpga_register)
