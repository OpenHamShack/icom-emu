/*
 * IC-7300 live receiver input (2026-11-22): real HF into the emulated radio.
 *
 * The emulator has no RF front end and no demodulator, so a real receiver stands in for
 * them: a source process (machines/ic7300/tools/rf_bridge.py) follows the radio's tuning
 * over CI-V, tunes a KiwiSDR or a local SDR to the same place, and streams what it hears
 * into this device's chardev. This device hands each part to the model that owns it:
 *   - audio   -> dsp.c, as the af/fmt sources (speaker, audio scope, RTTY/CW decoders);
 *   - level   -> fake_dsp.c's S-meter reading (C1 bits 25..16);
 *   - spectrum and VFO -> fake_fpga.c, which maps it onto the band-scope sweep.
 * Everything falls back to the synthetic tone, fixed meter and synthetic carriers when the
 * source stops or goes quiet for RF_STALE_MS, so without a source the radio behaves exactly
 * as it did before (the device isn't even created unless the machine's rf-chardev is set).
 *
 * Protocol, source -> QEMU: frames of an 8-byte header, "RF", a type byte, a zero byte, a
 * u32 payload length, then the payload; all little-endian.
 *   'A'  u32 rate, then s16 samples: demodulated audio, mono
 *   'L'  i32 signal level in the passband, dBm x 10
 *   'V'  f64 the radio's VFO in Hz (sent on every retune, so the scope follows at once)
 *   'S'  f64 start Hz, f64 bin Hz, u32 n, then n x i16 dBm x 10: a spectrum
 *   'R'  f64 the dBm drawn at the bottom of the scope at ref 0 dB (default -120)
 *   'O'  the source has stopped: fall back now rather than after the stale timeout
 * QEMU -> source, text lines:
 *   "scope r0=XX offset=N half=N" on every FPGA register frame (and on connect), so the
 *       source knows the span and centre the firmware has set, without asking over CI-V;
 *   "status listening=0|1 scope=N" once a second: whether anyone hears the speaker, and
 *       sweeps the CPU took in the last second (0 = scope off), so a source can let go of
 *       a shared receiver when nobody is using it.
 *   "dsp mode=USB lo=300 hi=2700 ..." whenever the receive settings the firmware has sent
 *       the DSP change (checked every tick; fake_dsp.c's fake_dsp_describe has the keys),
 *       and on connect: the filter, PBT, AGC, NB, NR, notch and CW pitch, which the
 *       bridge's own IF DSP (tools/rf_dsp.py) applies to the receiver's I/Q.
 *
 * Why a socket and not QMP: the spectrum is ~25 frames a second of up to 4096 bins and the
 * audio a continuous stream; a chardev carries both without a JSON round trip each, and
 * the scope report needs a way back.
 *
 * The S-meter needs calibration the emulator doesn't have: the firmware maps the DSP
 * reading through S0/S9/S9+60 points at 0x203dee04, part of the radio's adjustment block
 * (loaded from EEPROM, all zero in the emulator, which pins the bar at S9; fake_dsp.c's
 * fake_dsp_set_s_level has the derivation). While a source is live this device writes
 * those three points, only if they are still zero so a real radio's calibration in the
 * EEPROM wins, for its own reading scale: raw = 8 x (dBm + 140), so S0 = -127 dBm,
 * S9 = -73 dBm (the HF S9 standard) and S9+60 = -13 dBm. The three addresses are
 * IC-7300 v1.42 firmware RAM, which is why this lives in machines/ic7300/hw.
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "chardev/char-fe.h"
#include "qemu/bswap.h"
#include "qemu/timer.h"
#include "qemu/module.h"
#include "hw/core/qdev-properties.h"
#include "hw/core/qdev-properties-system.h"
#include "system/address-spaces.h"
#include "qom/object.h"
#include <math.h>

#include "rza1h_debug.h"
#include "rza1_bus.h"
#include "fake_fpga.h"
#include "ic7300.h"
#include "rf.h"
#include "fw_profile.h"

OBJECT_DECLARE_SIMPLE_TYPE(IC7300RfState, IC7300_RF)

#define RF_BUF        (64 * 1024)   /* largest frame: 4096 bins = 8 KB, 1 s of 12 kHz = 24 KB */
#define RF_HDR        8
#define RF_STALE_MS   1500
#define RF_TICK_MS    100   /* also how soon a turned knob's "dsp" line goes out */

/* The S0, S9, S9+60 DSP readings (u16 each): 0x203dee04 on 1.42, fw_profile.c's smeter_cal */
#define SMETER_PER_DB   8
#define SMETER_ZERO_DBM (-140)

struct IC7300RfState {
    DeviceState parent_obj;
    CharFrontend chr;
    DeviceState *dsp, *fpga;
    MemoryRegion *memory;
    AddressSpace memory_as;
    AddressSpace *as;
    QEMUTimer *tick;

    uint8_t buf[RF_BUF];
    unsigned len;
    bool connected, live;
    int64_t last_ms, status_ms;
    uint64_t last_sweeps;
    char dsp_line[512];

    /* for "status" (QOM) */
    unsigned rate, bins;
    double level_dbm, vfo_hz;
    uint64_t frames, bad;
};

static void rf_send(IC7300RfState *s, const char *line)
{
    if (s->connected) {
        /* a few short lines a second; if the source doesn't read them, they're lost */
        qemu_chr_fe_write(&s->chr, (const uint8_t *)line, strlen(line));
    }
}

static void rf_regs_changed(void *opaque, const FakeFpga *f)
{
    IC7300RfState *s = opaque;
    g_autofree char *line = g_strdup_printf("scope r0=%02x offset=%d half=%u\n", f->reg[0],
                                            fake_fpga_offset_hz(f),
                                            fake_fpga_half_span_hz(f));

    rf_send(s, line);
}

/* Seed the S-meter calibration if the radio has none (see the file comment). */
static void rf_seed_smeter_cal(IC7300RfState *s)
{
    static const int dbm[3] = { -127, -73, -13 };
    uint32_t cal = ic7300_fw_profile(s->as, NULL)->smeter_cal;
    uint8_t cur[6], want[6];

    address_space_read(s->as, cal, MEMTXATTRS_UNSPECIFIED, cur, sizeof(cur));
    if (cur[0] | cur[1] | cur[2] | cur[3] | cur[4] | cur[5]) {
        return;
    }
    for (int i = 0; i < 3; i++) {
        stw_le_p(want + 2 * i, SMETER_PER_DB * (dbm[i] - SMETER_ZERO_DBM));
    }
    address_space_write(s->as, cal, MEMTXATTRS_UNSPECIFIED, want, sizeof(want));
    rza1h_debug("rf", "S-meter calibration was empty: seeded S0/S9/S9+60 = %u/%u/%u",
                lduw_le_p(want), lduw_le_p(want + 2), lduw_le_p(want + 4));
}

static void rf_go_live(IC7300RfState *s)
{
    s->last_ms = qemu_clock_get_ms(QEMU_CLOCK_REALTIME);
    if (!s->live) {
        s->live = true;
        rf_seed_smeter_cal(s);
        rza1h_debug("rf", "source live");
    }
}

static void rf_off(IC7300RfState *s, const char *why)
{
    if (s->live) {
        rza1h_debug("rf", "source off (%s) after %" PRIu64 " frames", why, s->frames);
    }
    s->live = false;
    ic7300_dsp_rf_off(s->dsp);
    ic7300_fpga_rf_off(s->fpga);
}

static double rf_f64(const uint8_t *p)
{
    uint64_t v = ldq_le_p(p);
    double d;

    memcpy(&d, &v, sizeof(d));
    return d;
}

static void rf_frame(IC7300RfState *s, uint8_t type, const uint8_t *p, uint32_t n)
{
    s->frames++;
    switch (type) {
    case 'A':
        if (n >= 4) {
            s->rate = ldl_le_p(p);
            ic7300_dsp_rf_audio(s->dsp, p + 4, (n - 4) / 2, s->rate);
            rf_go_live(s);
        }
        break;
    case 'L':
        if (n >= 4) {
            s->level_dbm = (int32_t)ldl_le_p(p) / 10.0;
            ic7300_dsp_rf_level(s->dsp, (int)lrint(SMETER_PER_DB *
                                                   (s->level_dbm - SMETER_ZERO_DBM)));
            rf_go_live(s);
        }
        break;
    case 'V':
        if (n >= 8) {
            s->vfo_hz = rf_f64(p);
            ic7300_fpga_rf_vfo(s->fpga, s->vfo_hz);
        }
        break;
    case 'S':
        if (n >= 20) {
            double start = rf_f64(p);
            double bin = rf_f64(p + 8);
            uint32_t bins = MIN(ldl_le_p(p + 16), (n - 20) / 2);
            g_autofree float *dbm = g_new(float, MAX(bins, 1));

            for (uint32_t i = 0; i < bins; i++) {
                dbm[i] = (int16_t)lduw_le_p(p + 20 + 2 * i) / 10.0f;
            }
            s->bins = bins;
            ic7300_fpga_rf_spectrum(s->fpga, start, bin, dbm, bins);
            rf_go_live(s);
        }
        break;
    case 'R':
        if (n >= 8) {
            ic7300_fpga_rf_ref(s->fpga, rf_f64(p));
        }
        break;
    case 'O':
        rf_off(s, "source stopped");
        break;
    default:
        s->bad++;
        break;
    }
}

static int rf_can_receive(void *opaque)
{
    IC7300RfState *s = opaque;

    return RF_BUF - s->len;
}

static void rf_receive(void *opaque, const uint8_t *data, int size)
{
    IC7300RfState *s = opaque;
    unsigned pos = 0;

    memcpy(s->buf + s->len, data, size);
    s->len += size;
    while (s->len - pos >= RF_HDR) {
        const uint8_t *h = s->buf + pos;
        uint32_t n = ldl_le_p(h + 4);

        if (h[0] != 'R' || h[1] != 'F' || n > RF_BUF - RF_HDR) {
            /* out of step (a source bug): skip to the next "RF" */
            s->bad++;
            pos++;
            continue;
        }
        if (s->len - pos < RF_HDR + n) {
            break;
        }
        rf_frame(s, h[2], h + RF_HDR, n);
        pos += RF_HDR + n;
    }
    memmove(s->buf, s->buf + pos, s->len - pos);
    s->len -= pos;
}

static void rf_event(void *opaque, QEMUChrEvent event)
{
    IC7300RfState *s = opaque;

    if (event == CHR_EVENT_OPENED) {
        s->connected = true;
        s->len = 0;
        s->dsp_line[0] = 0;   /* say it again to the new source */
        rza1h_debug("rf", "source connected");
        rf_regs_changed(s, ic7300_fpga_model(s->fpga));
    } else if (event == CHR_EVENT_CLOSED) {
        s->connected = false;
        rf_off(s, "socket closed");
    }
}

static void rf_tick(void *opaque)
{
    IC7300RfState *s = opaque;
    int64_t now = qemu_clock_get_ms(QEMU_CLOCK_REALTIME);

    if (s->live && now - s->last_ms > RF_STALE_MS) {
        rf_off(s, "nothing for 1.5 s");
    }
    if (s->live) {
        /* again each tick: an EEPROM reload (e.g. the service menu) can zero it under us */
        rf_seed_smeter_cal(s);
    }
    if (s->connected) {
        char line[512];

        ic7300_dsp_describe(s->dsp, line + 4, sizeof(line) - 5);
        memcpy(line, "dsp ", 4);
        if (strcmp(line, s->dsp_line)) {
            g_strlcpy(s->dsp_line, line, sizeof(s->dsp_line));
            g_strlcat(line, "\n", sizeof(line));
            rf_send(s, line);
        }
    }
    if (now - s->status_ms >= 1000) {
        uint64_t sweeps = ic7300_fpga_model(s->fpga)->served;
        g_autofree char *line = g_strdup_printf("status listening=%d scope=%" PRIu64 "\n",
                                                ic7300_dsp_audio_listening(s->dsp),
                                                sweeps - s->last_sweeps);

        s->last_sweeps = sweeps;
        s->status_ms = now;
        rf_send(s, line);
    }
    timer_mod(s->tick, now + RF_TICK_MS);
}

static char *rf_get_status(Object *obj, Error **errp)
{
    IC7300RfState *s = IC7300_RF(obj);

    if (!s->connected) {
        return g_strdup("no source");
    }
    if (!s->live) {
        return g_strdup("source connected, idle");
    }
    return g_strdup_printf("live: VFO %.0f Hz, audio %u Hz, level %.1f dBm, spectrum %u bins",
                           s->vfo_hz, s->rate, s->level_dbm, s->bins);
}

static void ic7300_rf_realize(DeviceState *dev, Error **errp)
{
    IC7300RfState *s = IC7300_RF(dev);

    if (!s->dsp || !s->fpga || !s->memory) {
        error_setg(errp, "ic7300-rf needs its dsp, fpga and memory links");
        return;
    }
    s->as = rza1h_bus_as(s->memory, &s->memory_as, "ic7300-rf");
    ic7300_fpga_set_regs_listener(s->fpga, rf_regs_changed, s);
    if (qemu_chr_fe_backend_connected(&s->chr)) {
        qemu_chr_fe_set_handlers(&s->chr, rf_can_receive, rf_receive, rf_event, NULL, s,
                                 NULL, true);
    }
    s->tick = timer_new_ms(QEMU_CLOCK_REALTIME, rf_tick, s);
    timer_mod(s->tick, qemu_clock_get_ms(QEMU_CLOCK_REALTIME) + RF_TICK_MS);
}

static void ic7300_rf_init(Object *obj)
{
    IC7300RfState *s = IC7300_RF(obj);

    object_property_add_str(obj, "status", rf_get_status, NULL);
    object_property_add_uint64_ptr(obj, "frames", &s->frames, OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "bad", &s->bad, OBJ_PROP_FLAG_READ);
}

static const Property ic7300_rf_properties[] = {
    DEFINE_PROP_CHR("chardev", IC7300RfState, chr),
    DEFINE_PROP_LINK("dsp", IC7300RfState, dsp, TYPE_DEVICE, DeviceState *),
    DEFINE_PROP_LINK("fpga", IC7300RfState, fpga, TYPE_DEVICE, DeviceState *),
    DEFINE_PROP_LINK("memory", IC7300RfState, memory, TYPE_MEMORY_REGION, MemoryRegion *),
};

static void ic7300_rf_class_init(ObjectClass *oc, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(oc);

    dc->realize = ic7300_rf_realize;
    device_class_set_props(dc, ic7300_rf_properties);
}

static const TypeInfo ic7300_rf_info = {
    .name          = TYPE_IC7300_RF,
    .parent        = TYPE_DEVICE,
    .instance_size = sizeof(IC7300RfState),
    .instance_init = ic7300_rf_init,
    .class_init    = ic7300_rf_class_init,
};

static void ic7300_rf_register_types(void)
{
    type_register_static(&ic7300_rf_info);
}

type_init(ic7300_rf_register_types)
