/*
 * Behavioural model of the IC-7300's FPGA (IC1351) band-scope side, as seen over the CPU's
 * RSPI2 link. Spec: notes/fpga-link.md (static analysis of body.bin v1.42).
 *
 * The link, from the FPGA's point of view (one MOSI byte in, one MISO byte out per clock):
 *   - Register frame: [start index 0..6][data...] into a 7-byte register file.
 *     reg0 flags, reg1-3 signed 24-bit offset from the VFO (Hz), reg4-5 half-span / 50 Hz,
 *     reg6 = seq << 4.
 *   - Sweep read: MOSI 90 00 [00 x475]; MISO xx H [s0..s474], with
 *     H = (reg6 & 0xf0) | sweep counter. The CPU drops a sweep unless H's high nibble matches
 *     the seq it last sent and the low nibble changed since its last accepted sweep.
 *     Samples: display = clamp(raw + 2*ref_dB - 40, 0, 160), so at ref 0 dB raw 40..200
 *     fills the scope.
 *
 * The model itself is pure C, no QEMU device state. Since the 2026-11-21 SoC split it sits
 * behind TYPE_IC7300_FPGA, an SSI peripheral on RSPI2's bus (fake_fpga.c, end of file):
 * rspi_v2.c owns the SPI timing, the SSI transfer is one byte, and RSPI2's SSL0 assertion
 * is the transfer boundary. The sweep counter comes from the emulated clock (one sweep per
 * `sweep_ns`), so no timer is needed.
 */
#ifndef FAKE_FPGA_H
#define FAKE_FPGA_H

#include "qemu/osdep.h"

#define FAKE_FPGA_REGS 7
#define FAKE_FPGA_SAMPLES 475
#define FAKE_FPGA_READ_CMD 0x90
#define FAKE_FPGA_MAX_SIGNALS 8
#define FAKE_FPGA_RF_BINS 4096
/* a spectrum older than this (host time) is stale, and the synthetic sweep comes back */
#define FAKE_FPGA_RF_STALE_MS 2000

/*
 * A real receiver's spectrum, pushed by rf.c (2026-11-22): `n` power readings in dBm per
 * bin, the first centred on start_hz, bin_hz apart, absolute RF frequencies. The FPGA maps
 * it onto the sweep using the VFO (which the real FPGA knows and this one has to be told:
 * the source learns it over CI-V) plus the reg1-3 offset, so it stays right while the
 * receiver lags a retune: what is not covered yet falls back to the synthetic floor.
 */
typedef struct FakeFpgaRf {
    double vfo_hz;           /* 0 = not known yet */
    double start_hz, bin_hz;
    unsigned n;
    float dbm[FAKE_FPGA_RF_BINS];
    int64_t at_ms;           /* QEMU_CLOCK_REALTIME of the last spectrum, 0 = never */
    double ref_dbm;          /* level drawn at raw 40, the bottom of the scope at ref 0 dB */
    uint64_t frames, sweeps; /* spectra received, sweeps drawn from them */
} FakeFpgaRf;

typedef struct FakeFpgaSignal {
    int32_t offset_hz;       /* from the VFO */
    uint8_t raw;             /* peak raw level */
} FakeFpgaSignal;

typedef enum {
    FAKE_FPGA_IDLE,          /* waiting for a transfer's first byte */
    FAKE_FPGA_REG_WRITE,     /* register frame, next byte goes to reg[idx] */
    FAKE_FPGA_READ_HDR,      /* 0x90 received, next clock returns the header */
    FAKE_FPGA_READ_DATA,     /* returning samples */
} FakeFpgaState;

typedef struct FakeFpga FakeFpga;
struct FakeFpga {
    uint8_t reg[FAKE_FPGA_REGS];
    FakeFpgaState state;
    unsigned idx;            /* register index or sample index */
    uint8_t sweep[FAKE_FPGA_SAMPLES];

    /* configuration (env knobs, see fake_fpga.c) */
    uint64_t sweep_ns;
    uint8_t floor_raw;
    FakeFpgaSignal sig[FAKE_FPGA_MAX_SIGNALS];
    int nsig;
    uint32_t rng;

    /* observability */
    uint64_t last_sweep_no;
    uint64_t reads, served, frames;

    /* Live spectrum (NULL = none attached) and who wants to hear of register frames: both
     * belong to the device and survive fake_fpga_reset. */
    FakeFpgaRf *rf;
    void (*regs_cb)(void *opaque, const struct FakeFpga *f);
    void *regs_opaque;
};

void fake_fpga_reset(FakeFpga *f);
/* A new SPI transfer starts (chip-select edge). */
void fake_fpga_begin(FakeFpga *f);
/* One byte clocked: `mosi` from the CPU, returns MISO. `now_ns` = emulated time. */
uint8_t fake_fpga_xfer(FakeFpga *f, uint8_t mosi, uint64_t now_ns);

/* The register file decoded: reg1-3 (signed Hz from the VFO) and reg4-5 (half span, Hz). */
int32_t fake_fpga_offset_hz(const FakeFpga *f);
uint32_t fake_fpga_half_span_hz(const FakeFpga *f);

/* The live-spectrum hooks on TYPE_IC7300_FPGA, for rf.c. */
void ic7300_fpga_rf_vfo(DeviceState *dev, double vfo_hz);
void ic7300_fpga_rf_spectrum(DeviceState *dev, double start_hz, double bin_hz,
                             const float *dbm, unsigned n);
void ic7300_fpga_rf_ref(DeviceState *dev, double ref_dbm);
void ic7300_fpga_rf_off(DeviceState *dev);
void ic7300_fpga_set_regs_listener(DeviceState *dev,
                                   void (*cb)(void *opaque, const FakeFpga *f),
                                   void *opaque);
const FakeFpga *ic7300_fpga_model(DeviceState *dev);

#endif
