/*
 * FPGA band-scope behavioural model -- see fake_fpga.h and notes/fpga-link.md.
 *
 * What is modelled: the register file, the 0x90 sweep read with its header handshake,
 * FPGA-side sweep pacing (the counter nibble advances once per sweep_ns of emulated time,
 * which is the only thing that sets the scope's update rate: the CPU polls every main-loop
 * pass), and a synthetic spectrum (noise floor plus a few carriers).
 * Synthetic carriers are relative to the scope centre (the displayed frequency in centre
 * mode). Real RF comes from rf.c when a live source is attached (2026-11-22): a receiver's
 * spectrum in absolute frequencies, mapped onto the sweep at VFO + reg1-3 (FakeFpgaRf in
 * fake_fpga.h); without one, or when it goes quiet, the synthetic sweep is back.
 *
 * Env knobs:
 *   RZA1H_FPGA_SWEEP_HZ  sweeps per second (default 30)
 *   RZA1H_FPGA_FLOOR     noise-floor raw level (default 60 = 10 dB above the scope bottom
 *                        at ref 0 dB)
 *   RZA1H_FPGA_SIGNALS   "offset_hz:raw,..." carriers, offset from the centre
 *                        (default "5000:170,-12000:130,1500:110"; "none" = floor only)
 * Logging (RZA1H_DEBUG=fpga): register frames (decoded) and a line per 64 served sweeps.
 * RZA1H_DEBUG=rspi2 / rspi2byte: the link's raw frames / bytes, sweep reads excepted (see
 * the device at the end of this file).
 */
#include "fake_fpga.h"
#include <math.h>
#include "hw/ssi/ssi.h"
#include "qemu/module.h"
#include "qemu/timer.h"
#include "rza1h_debug.h"
#include "ic7300.h"

static void fake_fpga_parse_env(FakeFpga *f)
{
    const char *e;
    unsigned hz = 30;

    if ((e = getenv("RZA1H_FPGA_SWEEP_HZ")) && atoi(e) > 0) {
        hz = atoi(e);
    }
    f->sweep_ns = 1000000000ull / hz;

    f->floor_raw = 60;
    if ((e = getenv("RZA1H_FPGA_FLOOR"))) {
        f->floor_raw = MIN(atoi(e), 255);
    }

    e = getenv("RZA1H_FPGA_SIGNALS");
    if (!e) {
        e = "5000:170,-12000:130,1500:110";
    }
    f->nsig = 0;
    while (*e && strcmp(e, "none") && f->nsig < FAKE_FPGA_MAX_SIGNALS) {
        char *end;
        long off = strtol(e, &end, 0);
        if (*end != ':') {
            break;
        }
        long raw = strtol(end + 1, &end, 0);
        f->sig[f->nsig].offset_hz = off;
        f->sig[f->nsig].raw = MIN(MAX(raw, 0), 255);
        f->nsig++;
        if (*end != ',') {
            break;
        }
        e = end + 1;
    }
}

void fake_fpga_reset(FakeFpga *f)
{
    FakeFpgaRf *rf = f->rf;
    void (*cb)(void *, const FakeFpga *) = f->regs_cb;
    void *opaque = f->regs_opaque;

    memset(f, 0, sizeof(*f));
    f->rf = rf;
    f->regs_cb = cb;
    f->regs_opaque = opaque;
    f->rng = 0x7300;
    f->last_sweep_no = UINT64_MAX;
    fake_fpga_parse_env(f);
    rza1h_debug("fpga", "reset: %u sweeps/s, floor %u, %d signals",
                (unsigned)(1000000000ull / f->sweep_ns), f->floor_raw, f->nsig);
}

static uint32_t fake_fpga_rand(FakeFpga *f)
{
    f->rng = f->rng * 1103515245u + 12345u;
    return f->rng >> 16;
}

int32_t fake_fpga_offset_hz(const FakeFpga *f)
{
    int32_t v = (f->reg[1] << 16) | (f->reg[2] << 8) | f->reg[3];
    return (v << 8) >> 8;  /* sign-extend 24 bits */
}

uint32_t fake_fpga_half_span_hz(const FakeFpga *f)
{
    return ((f->reg[4] << 8) | f->reg[5]) * 50u;
}


/*
 * One sample of the live spectrum (see FakeFpgaRf): the strongest source bin within this
 * sample's own width, as a swept analyser's peak detector shows it, or the two nearest
 * bins interpolated when the source is the finer of the two. Returns false where the
 * source has no data, so the caller keeps the synthetic floor there.
 */
static bool fake_fpga_rf_sample(const FakeFpgaRf *rf, double fhz, double width, int *raw)
{
    double x = (fhz - rf->start_hz) / rf->bin_hz;
    double half = 0.5 * width / rf->bin_hz;
    double dbm;

    if (x + half < -0.5 || x - half > rf->n - 0.5) {
        return false;
    }
    if (half > 0.5) {
        int k0 = MAX((int)ceil(x - half - 0.5), 0);
        int k1 = MIN((int)floor(x + half + 0.5), (int)rf->n - 1);

        dbm = rf->dbm[k0];
        for (int k = k0 + 1; k <= k1; k++) {
            dbm = MAX(dbm, rf->dbm[k]);
        }
    } else {
        int k = MIN(MAX((int)floor(x), 0), (int)rf->n - 1);
        double t = MIN(MAX(x - k, 0.0), 1.0);

        dbm = k + 1 < (int)rf->n ? rf->dbm[k] + t * (rf->dbm[k + 1] - rf->dbm[k]) : rf->dbm[k];
    }
    /* raw 40 is the scope's bottom at ref 0 dB and it is 0.5 dB per count (fpga-link.md §4) */
    *raw = 40 + (int)lrint(2.0 * (dbm - rf->ref_dbm));
    return true;
}

static bool fake_fpga_rf_live(const FakeFpga *f)
{
    const FakeFpgaRf *rf = f->rf;

    return rf && rf->at_ms && rf->vfo_hz > 0 && rf->n &&
           qemu_clock_get_ms(QEMU_CLOCK_REALTIME) - rf->at_ms < FAKE_FPGA_RF_STALE_MS;
}

/* One synthetic sweep across +-half-span. A carrier is a peak falling 12 raw counts
 * (6 dB) per bin or per 100 Hz, whichever is wider, so it stays visible at wide spans. */
static void fake_fpga_make_sweep(FakeFpga *f)
{
    uint32_t half = fake_fpga_half_span_hz(f);
    double bin_hz = half ? 2.0 * half / (FAKE_FPGA_SAMPLES - 1) : 1.0;
    double step_hz = MAX(bin_hz, 100.0);
    bool live = fake_fpga_rf_live(f);
    double centre = live ? f->rf->vfo_hz + fake_fpga_offset_hz(f) : 0;

    if (live) {
        f->rf->sweeps++;
    }
    for (int i = 0; i < FAKE_FPGA_SAMPLES; i++) {
        double fhz = (i - (FAKE_FPGA_SAMPLES - 1) / 2) * bin_hz;
        int v = f->floor_raw + (int)(fake_fpga_rand(f) % 11) - 5;

        /* a live receiver replaces the whole picture, carriers and all, wherever it has data */
        if (live && fake_fpga_rf_sample(f->rf, centre + fhz, bin_hz, &v)) {
            f->sweep[i] = MIN(MAX(v, 0), 255);
            continue;
        }
        for (int k = 0; k < f->nsig && !live; k++) {
            double d = fabs(fhz - f->sig[k].offset_hz);
            int s = f->sig[k].raw - (int)(12.0 * d / step_hz);
            v = MAX(v, s);
        }
        f->sweep[i] = MIN(MAX(v, 0), 255);
    }
}

static void fake_fpga_log_regs(FakeFpga *f)
{
    f->frames++;
    rza1h_debug("fpga", "regs #%" PRIu64 ": r0=%02x offset=%+d Hz half-span=%u Hz seq=%u",
                f->frames, f->reg[0], fake_fpga_offset_hz(f), fake_fpga_half_span_hz(f),
                f->reg[6] >> 4);
}

void fake_fpga_begin(FakeFpga *f)
{
    if (f->state == FAKE_FPGA_REG_WRITE) {
        fake_fpga_log_regs(f);
        if (f->regs_cb) {
            f->regs_cb(f->regs_opaque, f);
        }
    }
    f->state = FAKE_FPGA_IDLE;
}

uint8_t fake_fpga_xfer(FakeFpga *f, uint8_t mosi, uint64_t now_ns)
{
    switch (f->state) {
    case FAKE_FPGA_IDLE:
        if (mosi == FAKE_FPGA_READ_CMD) {
            f->state = FAKE_FPGA_READ_HDR;
            f->reads++;
        } else if (mosi < FAKE_FPGA_REGS) {
            f->state = FAKE_FPGA_REG_WRITE;
            f->idx = mosi;
        } else {
            rza1h_debug("fpga", "unknown command byte %02x", mosi);
        }
        return 0;

    case FAKE_FPGA_REG_WRITE:
        if (f->idx < FAKE_FPGA_REGS) {
            f->reg[f->idx++] = mosi;
        }
        return 0;

    case FAKE_FPGA_READ_HDR: {
        uint64_t no = now_ns / f->sweep_ns;

        if (no != f->last_sweep_no) {
            f->last_sweep_no = no;
            fake_fpga_make_sweep(f);
            if (++f->served % 64 == 1) {
                rza1h_debug("fpga", "sweep %" PRIu64 " (reads %" PRIu64 "), seq %u, "
                            "centre sample %u", f->served, f->reads, f->reg[6] >> 4,
                            f->sweep[FAKE_FPGA_SAMPLES / 2]);
            }
        }
        f->state = FAKE_FPGA_READ_DATA;
        f->idx = 0;
        return (f->reg[6] & 0xf0) | (no & 0x0f);
    }

    case FAKE_FPGA_READ_DATA:
        return f->idx < FAKE_FPGA_SAMPLES ? f->sweep[f->idx++] : 0;
    }
    return 0;
}

/*
 * The FPGA as a device on RSPI2's SSI bus (2026-11-21; before the SoC split rspi2.c held the
 * FakeFpga and called it directly). Its chip select is RSPI2's SSL0 ("ssl" line 0), high while
 * asserted: rspi_v2.c asserts it for the first frame after idle and negates it when the
 * queued frames have gone (the IC-705 session's adapter, ic7300-scope-fpga, established that
 * this delimits the FPGA's transfers), so selection is where a new transfer begins.
 *
 * The link's frame logger moved here from rspi2.c with it: bytes written since
 * the last transfer boundary, logged as one line once the bus has been quiet for
 * FPGA_FRAME_GAP_NS of emulated time. RZA1H_DEBUG=rspi2 -> frames, rspi2byte -> bytes. Sweep
 * reads (2 kHz retries) are skipped, which is why it lives with the FPGA: only the FPGA's
 * state says whether a byte belongs to one.
 */
OBJECT_DECLARE_SIMPLE_TYPE(IC7300FpgaState, IC7300_FPGA)

struct IC7300FpgaState {
    SSIPeripheral parent_obj;
    FakeFpga fpga;
    FakeFpgaRf rf;
    uint8_t frame[64];
    int frame_len;
    uint64_t frames;
    QEMUTimer *flush_timer;
};

#define FPGA_FRAME_GAP_NS 20000

static void ic7300_fpga_flush(IC7300FpgaState *s)
{
    char hex[3 * 64 + 1];
    int n = 0;

    if (!s->frame_len) {
        return;
    }
    for (int i = 0; i < s->frame_len; i++) {
        n += snprintf(hex + n, sizeof(hex) - n, "%s%02x", i ? " " : "", s->frame[i]);
    }
    s->frames++;
    rza1h_debug("rspi2", "frame #%" PRIu64 " (%d bytes): %s", s->frames, s->frame_len, hex);
    s->frame_len = 0;
}

static void ic7300_fpga_flush_cb(void *opaque)
{
    ic7300_fpga_flush(IC7300_FPGA(opaque));
}

static uint32_t ic7300_fpga_transfer(SSIPeripheral *dev, uint32_t val)
{
    IC7300FpgaState *s = IC7300_FPGA(dev);
    FakeFpga *f = &s->fpga;
    uint8_t mosi = val;
    bool reading = f->state == FAKE_FPGA_READ_HDR || f->state == FAKE_FPGA_READ_DATA ||
                   (f->state == FAKE_FPGA_IDLE && mosi == FAKE_FPGA_READ_CMD);
    uint8_t miso = fake_fpga_xfer(f, mosi, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL));

    if (!reading) {
        rza1h_debug("rspi2byte", "TX %02x ('%c')", mosi,
                    (mosi >= 0x20 && mosi < 0x7f) ? mosi : '.');
        if (s->frame_len < (int)sizeof(s->frame)) {
            s->frame[s->frame_len++] = mosi;
        }
        timer_mod(s->flush_timer, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) + FPGA_FRAME_GAP_NS);
    }
    return miso;
}

/* `level` is the chip-select line itself: 1 = selected (SSI_CS_HIGH). */
static int ic7300_fpga_set_cs(SSIPeripheral *dev, bool level)
{
    IC7300FpgaState *s = IC7300_FPGA(dev);

    if (level) {
        ic7300_fpga_flush(s);       /* a new transfer starts: close the previous frame */
        fake_fpga_begin(&s->fpga);
    }
    return 0;
}

/*
 * The live-spectrum hooks (rf.c). The model reads FakeFpgaRf on every new sweep, so a
 * spectrum or VFO that arrives between two sweeps shows in the next one: the scope follows
 * a retune within a sweep (33 ms) once the source has told us of it.
 */
void ic7300_fpga_rf_vfo(DeviceState *dev, double vfo_hz)
{
    IC7300_FPGA(dev)->rf.vfo_hz = vfo_hz;
}

void ic7300_fpga_rf_spectrum(DeviceState *dev, double start_hz, double bin_hz,
                             const float *dbm, unsigned n)
{
    FakeFpgaRf *rf = &IC7300_FPGA(dev)->rf;

    n = MIN(n, FAKE_FPGA_RF_BINS);
    if (!n || bin_hz <= 0) {
        return;
    }
    memcpy(rf->dbm, dbm, n * sizeof(*dbm));
    rf->n = n;
    rf->start_hz = start_hz;
    rf->bin_hz = bin_hz;
    rf->at_ms = qemu_clock_get_ms(QEMU_CLOCK_REALTIME);
    if (rf->frames++ == 0) {
        rza1h_debug("fpga", "live spectrum: first frame, %u bins of %.1f Hz from %.0f Hz",
                    n, bin_hz, start_hz);
    }
}

void ic7300_fpga_rf_ref(DeviceState *dev, double ref_dbm)
{
    IC7300_FPGA(dev)->rf.ref_dbm = ref_dbm;
}

void ic7300_fpga_rf_off(DeviceState *dev)
{
    IC7300_FPGA(dev)->rf.at_ms = 0;
}

void ic7300_fpga_set_regs_listener(DeviceState *dev,
                                   void (*cb)(void *opaque, const FakeFpga *f), void *opaque)
{
    FakeFpga *f = &IC7300_FPGA(dev)->fpga;

    f->regs_cb = cb;
    f->regs_opaque = opaque;
}

const FakeFpga *ic7300_fpga_model(DeviceState *dev)
{
    return &IC7300_FPGA(dev)->fpga;
}

static void ic7300_fpga_realize(SSIPeripheral *dev, Error **errp)
{
    IC7300FpgaState *s = IC7300_FPGA(dev);

    /* -120 dBm at the bottom: a KiwiSDR's floor at a few hundred Hz per bin sits a little
     * above it, as the synthetic floor does (rf.c can change it) */
    s->rf.ref_dbm = -120;
    s->fpga.rf = &s->rf;

    s->flush_timer = timer_new_ns(QEMU_CLOCK_VIRTUAL, ic7300_fpga_flush_cb, s);
}

static void ic7300_fpga_reset(DeviceState *dev)
{
    IC7300FpgaState *s = IC7300_FPGA(dev);

    s->frame_len = 0;
    fake_fpga_reset(&s->fpga);
}

static void ic7300_fpga_class_init(ObjectClass *oc, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(oc);
    SSIPeripheralClass *k = SSI_PERIPHERAL_CLASS(oc);

    k->realize = ic7300_fpga_realize;
    k->transfer = ic7300_fpga_transfer;
    k->set_cs = ic7300_fpga_set_cs;
    k->cs_polarity = SSI_CS_HIGH;
    device_class_set_legacy_reset(dc, ic7300_fpga_reset);
}

static const TypeInfo ic7300_fpga_info = {
    .name          = TYPE_IC7300_FPGA,
    .parent        = TYPE_SSI_PERIPHERAL,
    .instance_size = sizeof(IC7300FpgaState),
    .class_init    = ic7300_fpga_class_init,
};

static void ic7300_fpga_register_types(void)
{
    type_register_static(&ic7300_fpga_info);
}

type_init(ic7300_fpga_register_types)
