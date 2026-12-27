/*
 * IC-9700: the far end of the main CPU's SSIF audio links (the FPGA side), as an SSIF
 * peer (TYPE_RZA1H_SSIF_PEER, hw/rza1/ssif.c). It feeds the radio's receive audio in and
 * takes its transmit audio out. notes/audio-path.md has the evidence for the link; what
 * this model relies on, and how sure that is:
 *
 *   verified  I2S, CPU slave, 32-bit words carrying 24-bit left-justified data, plain
 *             two-slot frames (SSICR 0x002b0030; no TDM). The firmware takes word >> 16.
 *   verified  SSIF1 RX (DMA ch5) is read as words 0 and 1 of each 4-word group, slot 0 into
 *             the low half of a stereo int16 and slot 1 into the high half, and that block
 *             is what the recorder task and ICAP's audio_read consume.
 *   verified  SSIF0 TX (DMA ch4) carries one mono sample per 4-word group in words 0 and 2;
 *             words 1 and 3 are never written.
 *   inferred  The frame clock is 96 kHz and each 48 kHz sample spans two frames (144 words
 *             per 0.75 ms block, as on the IC-7300, and SQ6EMM's 6:1 decimation to 8 kHz
 *             works on real radios). Words 2 and 3 of each group are therefore the second
 *             frame of the same sample; this model sends the same pair in both.
 *   inferred  SSIF1 slot 0 = MAIN AF, slot 1 = SUB AF (the service manual's DX_REC carries
 *             both receivers; the slot-order table never swaps SSIF1).
 *   assumed   SSIF0/3 RX are the LAN/remote audio feed with the same content as SSIF1;
 *             the firmware may swap their L/R (table 0x2030e868). Off by default.
 *
 * In ssif.c's terms a "slot" is a word within one frame (0 = L, 1 = R), so DMA words 0/2
 * are slot 0 and 1/3 slot 1. A new 48 kHz sample is taken on every other slot-0 word. If
 * that count started on the second frame of a pair, the sample would change between words
 * 1 and 2 instead of 3 and 0; the firmware reads words 0 and 1 of the same frame either way,
 * so nothing it sees depends on the phase, and no frame alignment is tracked.
 *
 * Receive sources, per band ("main", "sub"), as QOM properties of /machine/audio, settable
 * at boot (-global ic9700-audio.<prop>=...) or at runtime (qom-set):
 *   <band>-tone    "hz:level" (level 0..1 of full scale) or "none". MAIN defaults to
 *                  1000:0.25, so a fresh boot has something to hear; SUB to none.
 *   <band>-file    "path[,gain=G][,delay=S][,slot=P][,loop]": 16-bit PCM WAV or Sun .au, first channel,
 *                  any rate up to 48 kHz, resampled to 48 kHz with the IC-7300 DSP model's
 *                  windowed-sinc interpolator (machines/ic7300/hw/dsp.c). While set it
 *                  replaces the tone; "none" clears it, and setting it again restarts it.
 *                  Rates above 48 kHz are refused rather than decimated: the kernel's cutoff
 *                  is relative to the file's rate, so it would alias.
 *                  slot=P holds the file back until the RTC's time (the clock rx8803.c reads,
 *                  i.e. qemu_get_timedate: -rtc clock=vm makes it emulated time) is next a
 *                  multiple of P seconds, then plays it delay= seconds after that edge. It is
 *                  for slotted digital modes (FT8: slot=15, a file that is whole 15 s periods
 *                  with the signal 0.5 s in), so a stimulus lands on the radio's period grid
 *                  however slowly the emulator runs. The edge is taken from the RTC's clock
 *                  when the band first asks for a sample of the file, not when the property is
 *                  set, so it also works at boot before the SSIF runs. A loop keeps the grid
 *                  as long as the file is whole periods, because samples are emulated time.
 *   <band>-status  read-only: "tone", "off", "waiting 1.0 s", "playing 2.0/9.5 s", "done".
 * The IC-7300 model also adds a little noise; this one does not, so a decoder sees exactly
 * the file and a tone is clean.
 *   lan-mirror     bool, default off: SSIF0 and SSIF3 RX get the same MAIN/SUB pair.
 *
 * Transmit: SSIF0 TX, one frame per frame pair (both slots summed, see audio_tx_word), is
 * the 48 kHz modulation stream (DR_MOD). "tx-file" names a WAV file (mono, 16-bit, 48 kHz) it is written to; "none"
 * closes it. The header's lengths are brought up to date every second of audio and at exit,
 * so a file read while QEMU runs is at most a second short. SSIF3 TX (DR_PLY?), SSIF4/5 RX
 * and everything else read 0 or are dropped until their roles are known.
 *
 * USB codec (23 Nov). The real radio's USB socket has a PCM2901 (IC1531) behind its hub, and
 * the service manual's nets put it beside the CPU, not behind it: its two outputs UAFA/UAFB
 * come from a D/A converter on the FPGA side and its input UMOD goes to the modulation
 * input multiplexer, switched by UMODS (shift register IC2801 Q5, on the MCK/MDAT/MSTB bus).
 * So the codec is this peer's to model, and two chardevs give a host program its two ends,
 * each raw s16le at 48 kHz:
 *   usb-af   out: stereo, L = MAIN, R = SUB, the same sample pair SSIF1 RX gets, written as
 *            it is produced (so in emulated time), only while a client is connected. UAFA as
 *            L and MAIN is [inferred] from the A/B naming and the slot order of DX_REC; the
 *            manual offers no MAIN/SUB choice for USB (ACC has one), which a stereo codec
 *            carrying both explains. The real codec's level is set by USB AF Output Level and
 *            its squelch by USB AF SQL (default open); this sends the receive audio at full
 *            level, always open. Never blocks the guest: 10 ms writes, a 200 ms queue, and
 *            then samples are dropped and counted ("usb-af-dropped").
 *   usb-mod  in: mono, the modulation the codec's playback side carries. One sample is taken
 *            for every SSIF0 TX sample, so it is consumed at 48 kHz of emulated time whether
 *            or not the radio transmits (stale audio never waits for the next key-down), and
 *            added to the transmit audio only while the radio is transmitting (the
 *            "transmit" GPIO input, from the SCIF3 unit; ic9700_scif3unit.c). The FIFO's
 *            free space is all the socket is offered, so a sender faster than the emulated
 *            clock is held back rather than losing audio.
 * Whether the radio's MOD Input setting selects USB is not modelled here: UMODS is on a
 * shift register the machine does not decode yet, so the host side asks the radio over CI-V
 * before it sends (machines/ic7300/tools/usb_link.py, as for the IC-7300).
 *
 * RZA1H_DEBUG=audio9700 logs the first word each way, then one line per 48000 samples
 * (one second of audio at the nominal rate) with the peak levels. The log's vt= stamps
 * should be 1.0 s apart; if they are not, the link is not running at 48 kHz in emulated
 * time. Counting samples rather than reading the clock keeps the per-word path cheap: the
 * audio streams already cost about a third of the emulator's speed.
 * SPDX-License-Identifier: GPL-2.0-or-later
 */
#include "qemu/osdep.h"
#include "qapi/error.h"
#include "qapi/visitor.h"
#include "qemu/bswap.h"
#include "qemu/notify.h"
#include "chardev/char-fe.h"
#include "hw/core/irq.h"
#include "hw/core/qdev-properties.h"
#include "hw/core/qdev-properties-system.h"
#include "hw/core/sysbus.h"
#include "system/system.h"
#include "system/rtc.h"
#include "qemu/cutils.h"
#include "qemu/timer.h"
#include "qom/object.h"
#include <math.h>

#include "rz_a1h.h"
#include "rza1h_debug.h"
#include "ic9700.h"

OBJECT_DECLARE_SIMPLE_TYPE(IC9700AudioState, IC9700_AUDIO)

#define AUDIO_HZ        48000
#define AUDIO_TX_SSIF   0        /* DR_MOD */
#define AUDIO_REC_SSIF  1        /* DX_REC: MAIN, SUB */
#define AUDIO_LAN_SSIF2 3        /* the other LAN-audio receiver, see lan-mirror */
#define AUDIO_BANDS     2
#define RS_TAPS   16             /* resampler kernel length, in input samples */
#define RS_PHASES 256            /* fractional positions the kernel is tabulated at */
#define WAV_HEADER 44
#define USB_AF_WRITE_BYTES (AUDIO_HZ / 100 * 4)        /* 10 ms of stereo s16 */
#define USB_AF_QUEUE_BYTES (USB_AF_WRITE_BYTES * 20)   /* 200 ms */
#define USB_MOD_FIFO       (AUDIO_HZ / 4)              /* 250 ms of mono samples */

typedef struct AudioTone {
    double hz, level, phase;
} AudioTone;

/* A stimulus file, decoded to mono float PCM. */
typedef struct AudioFile {
    char *spec;
    float *pcm;
    uint32_t n, rate;
    double gain;
    bool loop, started, done;
    uint64_t start;              /* the source's sample it starts at */
    uint64_t delay;              /* delay=, in samples */
    uint32_t slot;               /* slot=P: align the start to the RTC's P-second grid, 0 off */
    bool aligned;                /* that alignment has been done */
} AudioFile;

/* One band's receive audio. Its settings survive a device reset; its position does not. */
typedef struct AudioSource {
    const char *name;
    char *tone_spec;
    AudioTone tone;
    AudioFile *file;
    uint64_t samples;            /* 48 kHz samples produced since reset */
    int32_t peak;                /* this log period, of 32767 */
} AudioSource;

struct IC9700AudioState {
    SysBusDevice parent_obj;
    AudioSource src[AUDIO_BANDS];
    bool lan_mirror;
    bool debug;                  /* RZA1H_DEBUG=audio9700, read once at realize */
    uint32_t word[AUDIO_BANDS];  /* the current sample pair, as SSIF words */
    uint64_t rx_frames, tx_frames;
    uint64_t rx_samples, tx_samples;
    bool rx_seen, tx_seen;
    int32_t tx_peak;
    int16_t tx_left;             /* slot 0 of the current SSIF0 TX frame */
    char *tx_spec;
    FILE *tx_fp;
    uint32_t tx_written;         /* samples in tx_fp */
    Notifier exit;
    /* The USB codec, see the file comment. */
    bool transmitting;           /* the "transmit" GPIO input */
    CharFrontend usb_af;
    bool usb_af_open;
    uint8_t af_q[USB_AF_QUEUE_BYTES];
    int af_qlen;
    uint64_t af_dropped;         /* stereo samples */
    CharFrontend usb_mod;
    int16_t mod[USB_MOD_FIFO];
    uint32_t mod_rd, mod_n;
    uint8_t mod_half_byte;
    bool mod_have_half;
    uint64_t mod_used;           /* samples added to a transmission */
};

static const char *const audio_band_names[AUDIO_BANDS] = { "main", "sub" };
/* The resampler's kernel, tabulated once at class init and only read afterwards. */
static float rs_kernel[RS_PHASES + 1][RS_TAPS];

static bool audio_parse_tone(AudioTone *t, const char *spec, Error **errp)
{
    double hz = 0, level = 0;

    if (strcmp(spec, "none") && sscanf(spec, "%lf:%lf", &hz, &level) != 2) {
        error_setg(errp, "tone \"%s\": expected \"hz:level\" or \"none\"", spec);
        return false;
    }
    t->hz = hz;
    t->level = MIN(MAX(level, 0.0), 1.0);
    t->phase = 0;
    return true;
}

/* Blackman-windowed sinc, cutoff 0.45 of the input rate, one row per fractional position.
 * The IC-7300 DSP model's, unchanged. */
static void audio_build_kernel(void)
{
    for (int p = 0; p <= RS_PHASES; p++) {
        double frac = (double)p / RS_PHASES, sum = 0;

        for (int k = 0; k < RS_TAPS; k++) {
            double x = (k - (RS_TAPS / 2 - 1)) - frac, h = 0.9;
            double w = 0.42 + 0.5 * cos(M_PI * x / (RS_TAPS / 2))
                       + 0.08 * cos(2 * M_PI * x / (RS_TAPS / 2));

            if (x != 0) {
                h = sin(0.9 * M_PI * x) / (M_PI * x);
            }
            rs_kernel[p][k] = fabs(x) < RS_TAPS / 2 ? h * w : 0;
            sum += rs_kernel[p][k];
        }
        for (int k = 0; k < RS_TAPS; k++) {
            rs_kernel[p][k] /= sum;
        }
    }
}

static void audio_file_free(AudioFile *f)
{
    if (f) {
        g_free(f->spec);
        g_free(f->pcm);
        g_free(f);
    }
}

/* Decode 16-bit PCM from a Sun .au or a RIFF WAV image into f->pcm (first channel). */
static bool audio_file_decode(AudioFile *f, const uint8_t *d, size_t len, Error **errp)
{
    const uint8_t *data = NULL;
    size_t size = 0;
    unsigned channels = 0, bits = 0;
    bool be = false;

    if (len >= 24 && !memcmp(d, ".snd", 4)) {
        uint32_t off = ldl_be_p(d + 4), sz = ldl_be_p(d + 8), enc = ldl_be_p(d + 12);

        if (enc != 3) {
            error_setg(errp, "au encoding %u: only 3 (16-bit linear PCM) is supported", enc);
            return false;
        }
        if (off > len) {
            error_setg(errp, "au data offset %u past end of file", off);
            return false;
        }
        f->rate = ldl_be_p(d + 16);
        channels = ldl_be_p(d + 20);
        bits = 16;
        be = true;
        data = d + off;
        size = MIN((size_t)sz, len - off);  /* sz 0xffffffff = unknown */
    } else if (len >= 12 && !memcmp(d, "RIFF", 4) && !memcmp(d + 8, "WAVE", 4)) {
        size_t pos = 12;

        while (pos + 8 <= len) {
            uint32_t csz = ldl_le_p(d + pos + 4);
            const uint8_t *c = d + pos + 8;

            if (!memcmp(d + pos, "fmt ", 4) && csz >= 16 && pos + 8 + 16 <= len) {
                unsigned tag = lduw_le_p(c);

                if (tag != 1 && tag != 0xfffe) {
                    error_setg(errp, "WAV format tag 0x%x: only PCM is supported", tag);
                    return false;
                }
                channels = lduw_le_p(c + 2);
                f->rate = ldl_le_p(c + 4);
                bits = lduw_le_p(c + 14);
            } else if (!memcmp(d + pos, "data", 4)) {
                data = c;
                size = MIN((size_t)csz, len - (pos + 8));
                break;
            }
            pos += 8 + csz + (csz & 1);
        }
        if (!data || !channels) {
            error_setg(errp, "WAV without fmt/data chunks");
            return false;
        }
        if (bits != 16) {
            error_setg(errp, "WAV with %u-bit samples: only 16-bit is supported", bits);
            return false;
        }
    } else {
        error_setg(errp, "not a Sun .au or WAV file");
        return false;
    }
    if (!channels || !f->rate || f->rate > AUDIO_HZ) {
        error_setg(errp, "unsupported format: %u channels at %u Hz (max %u Hz)",
                   channels, f->rate, AUDIO_HZ);
        return false;
    }
    f->n = size / (2 * channels);
    if (!f->n) {
        error_setg(errp, "no samples");
        return false;
    }
    f->pcm = g_new(float, f->n);
    for (uint32_t i = 0; i < f->n; i++) {
        const uint8_t *p = data + (size_t)i * 2 * channels;
        f->pcm[i] = (int16_t)(be ? lduw_be_p(p) : lduw_le_p(p)) / 32768.0f;
    }
    return true;
}

/* Parse "path[,gain=G][,delay=S][,loop]" and load the file. */
static AudioFile *audio_file_load(const char *spec, Error **errp)
{
    g_auto(GStrv) parts = g_strsplit(spec, ",", -1);
    g_autofree gchar *buf = NULL;
    gsize len;
    GError *gerr = NULL;
    AudioFile *f = g_new0(AudioFile, 1);
    double delay = 0;

    f->spec = g_strdup(spec);
    f->gain = 1.0;
    for (int i = 1; parts[i]; i++) {
        if (g_str_has_prefix(parts[i], "gain=")) {
            f->gain = atof(parts[i] + 5);
        } else if (g_str_has_prefix(parts[i], "delay=")) {
            delay = MAX(atof(parts[i] + 6), 0.0);
        } else if (g_str_has_prefix(parts[i], "slot=")) {
            f->slot = MAX(atoi(parts[i] + 5), 0);
        } else if (!strcmp(parts[i], "loop")) {
            f->loop = true;
        } else {
            error_setg(errp, "%s: unknown option '%s' (gain=, delay=, slot=, loop)", spec, parts[i]);
            goto fail;
        }
    }
    if (!g_file_get_contents(parts[0], &buf, &len, &gerr)) {
        error_setg(errp, "%s", gerr->message);
        g_error_free(gerr);
        goto fail;
    }
    if (!audio_file_decode(f, (const uint8_t *)buf, len, errp)) {
        error_prepend(errp, "%s: ", parts[0]);
        goto fail;
    }
    f->delay = (uint64_t)(delay * AUDIO_HZ + 0.5);
    f->start = f->delay;
    return f;

fail:
    audio_file_free(f);
    return NULL;
}

static double audio_file_at(AudioFile *f, int64_t i)
{
    if (f->loop) {
        i %= f->n;
        i += i < 0 ? f->n : 0;
    } else if (i < 0 || i >= f->n) {
        return 0;
    }
    return f->pcm[i];
}

/*
 * The RTC's time now, in seconds with the fraction. qemu_get_timedate() gives whole seconds;
 * every base QEMU adds to rtc_clock is whole seconds too (system/rtc.c), so the fraction is
 * rtc_clock's own. With -rtc clock=vm that is emulated time, the clock the SSIF samples and
 * the firmware's timers run on; with the default host clock it is wall time, which an
 * emulator running at a third of real time leaves behind within seconds.
 */
static double audio_rtc_now(void)
{
    struct tm tm;
    int64_t ns = qemu_clock_get_ns(rtc_clock);

    qemu_get_timedate(&tm, 0);
    return (double)mktimegm(&tm) + (double)(ns % NANOSECONDS_PER_SECOND) / 1e9;
}

/* slot=P: move the start from "now" to the next P-second edge of the RTC, plus delay=. */
static void audio_file_align(AudioSource *src, AudioFile *f)
{
    double now = audio_rtc_now();
    double wait = f->slot - fmod(now, f->slot);

    if (wait >= f->slot - 0.0005) {
        wait = 0;                /* already on the edge */
    }
    f->aligned = true;
    f->start = src->samples + (uint64_t)(wait * AUDIO_HZ + 0.5) + f->delay;
    rza1h_debug("audio9700", "%s: file %s aligned to the %u s grid: RTC %.3f, edge in %.3f s,"
                " plays %.3f s after it", src->name, f->spec, f->slot, fmod(now, 86400),
                wait, (double)f->delay / AUDIO_HZ);
}

/* The file's value at this source sample (0 before it starts and after it ends). */
static double audio_file_sample(AudioSource *src)
{
    AudioFile *f = src->file;
    uint64_t t, num, frac;
    int64_t i0;
    const float *kern;
    double x = 0;

    if (f->slot && !f->aligned) {
        audio_file_align(src, f);
    }
    if (src->samples < f->start || f->done) {
        return 0;
    }
    t = src->samples - f->start;
    num = t * f->rate;
    if (f->loop) {
        num %= (uint64_t)f->n * AUDIO_HZ;
    }
    i0 = num / AUDIO_HZ;
    frac = num % AUDIO_HZ;
    if (!f->loop && i0 >= (int64_t)f->n + RS_TAPS / 2) {
        f->done = true;
        rza1h_debug("audio9700", "%s: file %s finished", src->name, f->spec);
        return 0;
    }
    if (!f->started) {
        f->started = true;
        rza1h_debug("audio9700", "%s: file %s playing", src->name, f->spec);
    }
    if (f->rate == AUDIO_HZ) {
        return f->gain * audio_file_at(f, i0);
    }
    kern = rs_kernel[(frac * RS_PHASES + AUDIO_HZ / 2) / AUDIO_HZ];
    for (int k = 0; k < RS_TAPS; k++) {
        x += kern[k] * audio_file_at(f, i0 - (RS_TAPS / 2 - 1) + k);
    }
    return f->gain * x;
}

/* The band's next 48 kHz sample, as a 24-bit left-justified SSIF word. */
static uint32_t audio_source_next(AudioSource *src)
{
    AudioTone *t = &src->tone;
    double x = 0;

    if (src->file) {
        x = audio_file_sample(src);
    } else if (t->level > 0) {
        x = t->level * sin(t->phase);
        t->phase += 2 * M_PI * t->hz / AUDIO_HZ;
        if (t->phase > 2 * M_PI) {
            t->phase -= 2 * M_PI;
        }
    }
    src->samples++;
    x = MIN(MAX(x, -0.999999), 0.999999);
    src->peak = MAX(src->peak, (int32_t)fabs(x * 32767));
    return (uint32_t)(int32_t)(x * 2147483392.0) & 0xffffff00u;
}

static void usb_af_flush(IC9700AudioState *s)
{
    int n = qemu_chr_fe_write(&s->usb_af, s->af_q, s->af_qlen);

    if (n > 0) {
        /* a partial write keeps the rest, so the stream never loses half a sample */
        memmove(s->af_q, s->af_q + n, s->af_qlen - n);
        s->af_qlen -= n;
    }
}

/* The codec's UAFA/UAFB: this sample pair (MAIN, SUB) as one stereo s16le frame. */
static void usb_af_pair(IC9700AudioState *s)
{
    if (s->af_qlen + 4 > USB_AF_QUEUE_BYTES) {
        s->af_dropped++;
        return;
    }
    for (int b = 0; b < AUDIO_BANDS; b++) {
        stw_le_p(s->af_q + s->af_qlen, (uint16_t)(s->word[b] >> 16));
        s->af_qlen += 2;
    }
    if (s->af_qlen >= USB_AF_WRITE_BYTES) {
        usb_af_flush(s);
    }
}

static int usb_af_can_receive(void *opaque)
{
    return 4096;
}

static void usb_af_receive(void *opaque, const uint8_t *buf, int size)
{
    /* nothing is read from a listener; taking its bytes keeps a chatty one from stalling */
}

static void usb_af_event(void *opaque, QEMUChrEvent event)
{
    IC9700AudioState *s = IC9700_AUDIO(opaque);

    if (event == CHR_EVENT_OPENED) {
        s->af_qlen = 0;
        s->usb_af_open = true;
        rza1h_debug("audio9700", "usb-af: listener connected");
    } else if (event == CHR_EVENT_CLOSED) {
        s->usb_af_open = false;
        rza1h_debug("audio9700", "usb-af: listener gone (%" PRIu64 " samples dropped)",
                    s->af_dropped);
    }
}

static int usb_mod_can_receive(void *opaque)
{
    IC9700AudioState *s = IC9700_AUDIO(opaque);

    return (USB_MOD_FIFO - s->mod_n) * 2 - s->mod_have_half;
}

static void usb_mod_receive(void *opaque, const uint8_t *buf, int size)
{
    IC9700AudioState *s = IC9700_AUDIO(opaque);

    for (int i = 0; i < size; i++) {
        if (!s->mod_have_half) {
            s->mod_half_byte = buf[i];
            s->mod_have_half = true;
            continue;
        }
        s->mod_have_half = false;
        if (s->mod_n < USB_MOD_FIFO) {
            s->mod[(s->mod_rd + s->mod_n++) % USB_MOD_FIFO] =
                (int16_t)(s->mod_half_byte | buf[i] << 8);
        }
    }
}

static void usb_mod_event(void *opaque, QEMUChrEvent event)
{
    IC9700AudioState *s = IC9700_AUDIO(opaque);

    if (event == CHR_EVENT_OPENED) {
        rza1h_debug("audio9700", "usb-mod: source connected");
    } else if (event == CHR_EVENT_CLOSED) {
        /* What is queued still plays out: a sender that closes at the end of a burst has
         * sent it all. Only a half sample is meaningless without its other byte. */
        s->mod_have_half = false;
        rza1h_debug("audio9700", "usb-mod: source gone (%" PRIu64 " samples transmitted)",
                    s->mod_used);
    }
}

/* The codec's next modulation sample: taken at every TX sample, used only on the air. */
static int32_t usb_mod_next(IC9700AudioState *s)
{
    int16_t v;

    if (!s->mod_n) {
        return 0;
    }
    v = s->mod[s->mod_rd];
    s->mod_rd = (s->mod_rd + 1) % USB_MOD_FIFO;
    s->mod_n--;
    if (!s->transmitting) {
        return 0;
    }
    s->mod_used++;
    return v;
}

static void audio_set_transmit(void *opaque, int n, int level)
{
    IC9700AudioState *s = IC9700_AUDIO(opaque);

    if (s->transmitting != !!level) {
        rza1h_debug("audio9700", "transmit %s", level ? "on" : "off");
    }
    s->transmitting = level;
}

static uint32_t audio_rx_word(Object *peer, int n, int slot)
{
    IC9700AudioState *s = IC9700_AUDIO(peer);

    if (slot >= AUDIO_BANDS) {
        return 0;
    }
    if (n == AUDIO_REC_SSIF) {
        if (slot == 0 && !(s->rx_frames++ & 1)) {
            for (int b = 0; b < AUDIO_BANDS; b++) {
                s->word[b] = audio_source_next(&s->src[b]);
            }
            if (s->usb_af_open) {
                usb_af_pair(s);
            }
            if (s->debug && !s->rx_seen) {
                s->rx_seen = true;
                rza1h_debug("audio9700", "SSIF1 RX: first read; MAIN %s, SUB %s",
                            s->src[0].file ? s->src[0].file->spec : s->src[0].tone_spec,
                            s->src[1].file ? s->src[1].file->spec : s->src[1].tone_spec);
            }
            if (s->debug && ++s->rx_samples == AUDIO_HZ) {
                rza1h_debug("audio9700", "SSIF1 RX last %d samples: peak MAIN %d SUB %d "
                            "(of 32767)", AUDIO_HZ, s->src[0].peak, s->src[1].peak);
                s->rx_samples = 0;
                s->src[0].peak = s->src[1].peak = 0;
            }
        }
        return s->word[slot];
    }
    if (s->lan_mirror && (n == AUDIO_TX_SSIF || n == AUDIO_LAN_SSIF2)) {
        return s->word[slot];
    }
    return 0;
}

static void audio_wav_header(FILE *fp, uint32_t samples)
{
    uint8_t h[WAV_HEADER];
    uint32_t bytes = samples * 2;

    memcpy(h, "RIFF", 4);
    stl_le_p(h + 4, 36 + bytes);
    memcpy(h + 8, "WAVEfmt ", 8);
    stl_le_p(h + 16, 16);
    stw_le_p(h + 20, 1);             /* PCM */
    stw_le_p(h + 22, 1);             /* mono */
    stl_le_p(h + 24, AUDIO_HZ);
    stl_le_p(h + 28, AUDIO_HZ * 2);
    stw_le_p(h + 32, 2);
    stw_le_p(h + 34, 16);
    memcpy(h + 36, "data", 4);
    stl_le_p(h + 40, bytes);
    fseek(fp, 0, SEEK_SET);
    fwrite(h, 1, WAV_HEADER, fp);
    fseek(fp, 0, SEEK_END);
    fflush(fp);
}

static void audio_tx_close(IC9700AudioState *s)
{
    if (s->tx_fp) {
        audio_wav_header(s->tx_fp, s->tx_written);
        fclose(s->tx_fp);
        rza1h_debug("audio9700", "tx-file %s closed, %u samples (%.1f s)", s->tx_spec,
                    s->tx_written, (double)s->tx_written / AUDIO_HZ);
        s->tx_fp = NULL;
    }
}

/*
 * One SSIF0 TX word. The sample is taken from both slots of every other frame, added:
 * the firmware writes it to DMA words 0 and 2 of each 4-word group and leaves words 1
 * and 3 at zero, so one of the two slots of a frame always holds 0 and the sum is the
 * sample exactly. Which slot carries it depends on where the word count started, and it
 * does not start on the DMA's word 0: after setting TEN, 0x200e5c94 primes SSIFTDR with a
 * single 0 before DMA ch4 runs, so ssif.c counts that word as slot 0 and every DMA word
 * lands one slot later (the modulation in slot 1). Taking slot 0 only, as this did
 * before 22 Nov, recorded the zero words: ICAP beacons keyed, the FPGA-side buffer held
 * the FT8 tones (0x204abd40), and tx-file was silence. On the real link the primed word
 * presumably shifts the stream the same way (the FPGA would then read R); nothing here
 * depends on which.
 */
static void audio_tx_word(Object *peer, int n, int slot, uint32_t w)
{
    IC9700AudioState *s = IC9700_AUDIO(peer);
    int16_t v = (int16_t)(w >> 16);

    if (n != AUDIO_TX_SSIF) {
        return;
    }
    if (slot == 0) {
        s->tx_left = v;
        return;
    }
    if (slot != 1 || (s->tx_frames++ & 1)) {
        return;
    }
    v = (int16_t)MAX(-32768, MIN(32767, (int32_t)s->tx_left + v + usb_mod_next(s)));
    if (s->tx_fp) {
        uint8_t b[2];

        stw_le_p(b, v);
        fwrite(b, 1, 2, s->tx_fp);
        if (++s->tx_written % AUDIO_HZ == 0) {
            audio_wav_header(s->tx_fp, s->tx_written);
        }
    }
    if (!s->debug) {
        return;
    }
    s->tx_peak = MAX(s->tx_peak, abs(v));
    if (!s->tx_seen) {
        s->tx_seen = true;
        rza1h_debug("audio9700", "SSIF0 TX: first word from the CPU (%08x)", w);
    }
    if (++s->tx_samples == AUDIO_HZ) {
        rza1h_debug("audio9700", "SSIF0 TX (DR_MOD) last %d samples: peak %d (of 32767)",
                    AUDIO_HZ, s->tx_peak);
        s->tx_samples = 0;
        s->tx_peak = 0;
    }
}

/* QOM accessors. The opaque is the AudioSource, so one set of functions serves both bands. */
static void audio_get_tone(Object *obj, Visitor *v, const char *name, void *opaque,
                           Error **errp)
{
    AudioSource *src = opaque;

    visit_type_str(v, name, &src->tone_spec, errp);
}

static void audio_set_tone(Object *obj, Visitor *v, const char *name, void *opaque,
                           Error **errp)
{
    AudioSource *src = opaque;
    g_autofree char *spec = NULL;

    if (!visit_type_str(v, name, &spec, errp) || !audio_parse_tone(&src->tone, spec, errp)) {
        return;
    }
    g_free(src->tone_spec);
    src->tone_spec = g_steal_pointer(&spec);
}

static void audio_get_file(Object *obj, Visitor *v, const char *name, void *opaque,
                           Error **errp)
{
    AudioSource *src = opaque;
    g_autofree char *spec = g_strdup(src->file ? src->file->spec : "none");

    visit_type_str(v, name, &spec, errp);
}

/* A new file starts relative to the band's current sample, so "delay=" counts from now. */
static void audio_set_file(Object *obj, Visitor *v, const char *name, void *opaque,
                           Error **errp)
{
    AudioSource *src = opaque;
    g_autofree char *spec = NULL;
    AudioFile *f = NULL;

    if (!visit_type_str(v, name, &spec, errp)) {
        return;
    }
    if (*spec && strcmp(spec, "none")) {
        f = audio_file_load(spec, errp);
        if (!f) {
            return;
        }
        if (!f->slot) {
            f->start += src->samples;
        }
        rza1h_debug("audio9700", "%s: file %s, %u samples at %u Hz (%.1f s), gain %.2f%s, "
                    "starts in %.1f s%s", src->name, f->spec, f->n, f->rate,
                    (double)f->n / f->rate, f->gain, f->loop ? ", looped" : "",
                    (double)f->delay / AUDIO_HZ, f->slot ? " after the next slot edge" : "");
    }
    audio_file_free(src->file);
    src->file = f;
}

static void audio_get_status(Object *obj, Visitor *v, const char *name, void *opaque,
                             Error **errp)
{
    AudioSource *src = opaque;
    AudioFile *f = src->file;
    g_autofree char *status = NULL;

    if (!f) {
        status = g_strdup(src->tone.level > 0 ? "tone" : "off");
    } else if (f->done) {
        status = g_strdup("done");
    } else if (f->slot && !f->aligned) {
        status = g_strdup_printf("waiting for a %u s edge", f->slot);
    } else if (src->samples < f->start) {
        status = g_strdup_printf("waiting %.1f s", (double)(f->start - src->samples) / AUDIO_HZ);
    } else {
        status = g_strdup_printf("playing %.1f/%.1f s%s",
                                 (double)(src->samples - f->start) / AUDIO_HZ,
                                 (double)f->n / f->rate, f->loop ? " (looped)" : "");
    }
    visit_type_str(v, name, &status, errp);
}

static char *audio_get_tx_file(Object *obj, Error **errp)
{
    IC9700AudioState *s = IC9700_AUDIO(obj);

    return g_strdup(s->tx_fp ? s->tx_spec : "none");
}

static void audio_set_tx_file(Object *obj, const char *path, Error **errp)
{
    IC9700AudioState *s = IC9700_AUDIO(obj);
    FILE *fp = NULL;

    if (*path && strcmp(path, "none")) {
        fp = fopen(path, "wb");
        if (!fp) {
            error_setg_errno(errp, errno, "tx-file %s", path);
            return;
        }
    }
    audio_tx_close(s);
    g_free(s->tx_spec);
    s->tx_spec = g_strdup(path);
    s->tx_fp = fp;
    s->tx_written = 0;
    if (fp) {
        audio_wav_header(fp, 0);
        rza1h_debug("audio9700", "tx-file %s: writing 48 kHz mono 16-bit", path);
    }
}

static bool audio_get_lan_mirror(Object *obj, Error **errp)
{
    return IC9700_AUDIO(obj)->lan_mirror;
}

static void audio_set_lan_mirror(Object *obj, bool on, Error **errp)
{
    IC9700_AUDIO(obj)->lan_mirror = on;
}

static bool audio_get_transmitting(Object *obj, Error **errp)
{
    return IC9700_AUDIO(obj)->transmitting;
}

static void audio_exit(Notifier *n, void *data)
{
    audio_tx_close(container_of(n, IC9700AudioState, exit));
}

static void audio_reset(DeviceState *dev)
{
    IC9700AudioState *s = IC9700_AUDIO(dev);

    /* Rewind the sources; their tone and file settings, and the tx-file, survive. */
    for (int b = 0; b < AUDIO_BANDS; b++) {
        AudioSource *src = &s->src[b];

        if (src->file) {
            src->file->start -= MIN(src->file->start, src->samples);
            src->file->started = src->file->done = false;
            if (src->file->slot) {           /* a reset re-reads the RTC: align afresh */
                src->file->aligned = false;
                src->file->start = src->file->delay;
            }
        }
        src->samples = 0;
        src->peak = 0;
        src->tone.phase = 0;
        s->word[b] = 0;
    }
    s->rx_frames = s->tx_frames = 0;
    s->tx_left = 0;
    s->rx_samples = s->tx_samples = 0;
    s->rx_seen = s->tx_seen = false;
    s->tx_peak = 0;
}

static void audio_realize(DeviceState *dev, Error **errp)
{
    IC9700AudioState *s = IC9700_AUDIO(dev);

    s->debug = rza1h_debug_enabled("audio9700");
    if (qemu_chr_fe_backend_connected(&s->usb_af)) {
        qemu_chr_fe_set_handlers(&s->usb_af, usb_af_can_receive, usb_af_receive, usb_af_event,
                                 NULL, s, NULL, true);
    }
    if (qemu_chr_fe_backend_connected(&s->usb_mod)) {
        qemu_chr_fe_set_handlers(&s->usb_mod, usb_mod_can_receive, usb_mod_receive,
                                 usb_mod_event, NULL, s, NULL, true);
    }
    s->exit.notify = audio_exit;
    qemu_add_exit_notifier(&s->exit);
}

static void audio_init(Object *obj)
{
    IC9700AudioState *s = IC9700_AUDIO(obj);

    for (int b = 0; b < AUDIO_BANDS; b++) {
        AudioSource *src = &s->src[b];
        g_autofree char *tone = g_strdup_printf("%s-tone", audio_band_names[b]);
        g_autofree char *file = g_strdup_printf("%s-file", audio_band_names[b]);
        g_autofree char *status = g_strdup_printf("%s-status", audio_band_names[b]);

        src->name = audio_band_names[b];
        src->tone_spec = g_strdup(b == 0 ? "1000:0.25" : "none");
        audio_parse_tone(&src->tone, src->tone_spec, &error_abort);
        object_property_add(obj, tone, "str", audio_get_tone, audio_set_tone, NULL, src);
        object_property_add(obj, file, "str", audio_get_file, audio_set_file, NULL, src);
        object_property_add(obj, status, "str", audio_get_status, NULL, NULL, src);
    }
    object_property_add_bool(obj, "lan-mirror", audio_get_lan_mirror, audio_set_lan_mirror);
    object_property_add_uint64_ptr(obj, "usb-af-dropped", &s->af_dropped, OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "usb-mod-used", &s->mod_used, OBJ_PROP_FLAG_READ);
    object_property_add_bool(obj, "transmitting", audio_get_transmitting, NULL);
    qdev_init_gpio_in_named(DEVICE(obj), audio_set_transmit, "transmit", 1);
    object_property_add_str(obj, "tx-file", audio_get_tx_file, audio_set_tx_file);
}

static const Property audio_props[] = {
    /* -chardev socket,id=X,... -global ic9700-audio.usb-af=X (and usb-mod) */
    DEFINE_PROP_CHR("usb-af", IC9700AudioState, usb_af),
    DEFINE_PROP_CHR("usb-mod", IC9700AudioState, usb_mod),
};

static void audio_class_init(ObjectClass *oc, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(oc);
    RZA1HSsifPeerClass *ac = RZA1H_SSIF_PEER_CLASS(oc);

    dc->realize = audio_realize;
    device_class_set_props(dc, audio_props);
    device_class_set_legacy_reset(dc, audio_reset);
    ac->rx_word = audio_rx_word;
    ac->tx_word = audio_tx_word;
    audio_build_kernel();
}

static const TypeInfo audio_info = {
    .name          = TYPE_IC9700_AUDIO,
    .parent        = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(IC9700AudioState),
    .instance_init = audio_init,
    .class_init    = audio_class_init,
    .interfaces    = (const InterfaceInfo[]) {
        { TYPE_RZA1H_SSIF_PEER },
        { }
    },
};

static void audio_register(void)
{
    type_register_static(&audio_info);
}
type_init(audio_register)
