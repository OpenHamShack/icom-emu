/*
 * IC-705 audio side of the SSIF links: what the main CPU receives on SSIF0, SSIF3 and SSIF5.
 *
 * Wiring (705E140, research notes in notes/bring-up.md "Audio"):
 *   - SSIF0 (DCX_REC): left = receive audio. It goes to ring 0x204014A2, which feeds the
 *     recorder, AUDIO SCOPE and the CW decoder. Right = a second receive path (0x200ffae0).
 *     The CPU also transmits on SSIF0 (playback/TX audio); "tx-wav" captures both slots.
 *   - SSIF3: left = audio for the RTTY spectrum (0x200ff9cc). Right = raw 32-bit words for
 *     the RF spectrum, i.e. the band scope (0x201204d8). That stream comes from the radio
 *     side, so it is produced by scope_word() below.
 *   - SSIF5 (DCX_LAN): audio for WLAN/LAN streaming, either slot.
 * All are I2S, 24-bit data left-justified in 32-bit slots, at 48 kHz. The firmware starts
 * reading only once it has seen the word-select clock toggle on P2_9 (0x200ff160). The
 * machine sets that up through gpio's "clock-pins".
 *
 * The receive-audio source is the QOM string "af", also settable from the environment
 * (IC705_AF) at start-up:
 *   band               the beat notes of whatever carriers the IF DSP model (dspfpga.c) has in
 *                      the passband, so tuning onto one is heard (the default; silence when
 *                      nothing is there, as at 14.100.00)
 *   off                silence
 *   tone:HZ:LEVEL      a sine, LEVEL as a fraction of full scale
 *   file:PATH          a 16-bit PCM WAV, mono or stereo (left used), 48 kHz, looped
 * A tone or file stands for a received station: the S-meter follows its level
 * (ic705_audio_af_level).
 * Speaker audio on the real radio never passes through the CPU (the DSP drives the codec),
 * so the optional "audio" chardev takes this same source, with the firmware's AF gain
 * and speaker gate applied separately. The recorder/SSIF source stays before AF gain.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include <math.h>
#include "chardev/char-fe.h"
#include "hw/core/qdev.h"
#include "qapi/error.h"
#include "qapi/visitor.h"
#include "qemu/bswap.h"
#include "qemu/error-report.h"
#include "qemu/module.h"
#include "qom/object.h"
#include "system/system.h"
#include "system/address-spaces.h"
#include "system/memory.h"
#include "hw/core/cpu.h"
#include "target/arm/cpu.h"

#include "rz_a1h.h"
#include "rza1h_debug.h"
#include "audio.h"
#include "audio-queue.h"

OBJECT_DECLARE_SIMPLE_TYPE(IC705AudioState, IC705_AUDIO)

#define FRAME_HZ IC705_AUDIO_RATE
#define OUTPUT_BLOCK IC705_AUDIO_BLOCK

struct IC705AudioState {
    Object parent_obj;
    char *af;                   /* current "af" spec */
    double tone_hz, tone_level, phase;
    int16_t *pcm;               /* file samples, mono */
    size_t pcm_len, pcm_pos;
    double af_sample;           /* this frame's sample, shared by every channel's left slot */
    uint64_t af_frame_ch0;
    uint32_t tx_peak;
    char *tx_wav;
    FILE *tx_file;
    uint32_t tx_bytes;
    uint16_t tx_left;
    bool tx_have_left;
    uint64_t tx_start_ns;       /* virtual time of the first captured frame */
    bool tx_dma_trace;
    FILE *tx_trace;
    uint64_t tx_trace_ns;
    Notifier exit_notifier;
    uint32_t (*scope_word)(void *opaque);    /* SSIF3 right: the band scope's stream */
    void *scope_opaque;
    bool band;                  /* "band": play the carriers below */
    int carriers;
    double carrier_hz[IC705_MAX_CARRIERS], carrier_amp[IC705_MAX_CARRIERS];
    double carrier_phase[IC705_MAX_CARRIERS];
    double file_peak;           /* a file's peak level, for the S-meter */
    CharFrontend output;
    bool output_open, rx_open;
    uint32_t af_word;            /* complete firmware RSPI3 class-0x50 command */
    uint8_t af_gain;             /* RSPI3 0x50, low byte */
    double gain;
    IC705AudioQueue output_queue;
    unsigned output_frames;
    uint64_t output_samples, output_dropped;
};

void ic705_audio_set_gain_word(Object *audio, uint32_t word)
{
    IC705AudioState *s = IC705_AUDIO(audio);
    uint8_t gain = word & 0xff;
    double level = gain / 255.0;

    s->af_word = word;
    s->af_gain = gain;
    /* Legacy estimate, NOT a traced DSP gain law. The full-range firmware trace
     * confirms an index in this byte, not a PCM multiplier. See notes/af-gain.md;
     * audio_out_check must not certify amplitude using this same estimate. */
    s->gain = level * level;
}

void ic705_audio_set_rx_open(Object *audio, bool open)
{
    IC705_AUDIO(audio)->rx_open = open;
}

void ic705_audio_reset_output(Object *audio)
{
    IC705AudioState *s = IC705_AUDIO(audio);

    ic705_audio_set_gain_word(audio, 0);
    s->rx_open = false;
    s->output_queue.len = s->output_frames = 0;
}

/* Never block the guest. Keep short writes, including an odd trailing byte;
 * replace the oldest whole samples when the 40 ms backlog fills. */
static void audio_output_frame(IC705AudioState *s)
{
    double x;
    int16_t sample;

    if (!s->output_open) {
        return;
    }
    s->output_samples++;
    x = s->rx_open ? s->af_sample * s->gain : 0;
    sample = lrint(MIN(MAX(x, -1.0), 32767.0 / 32768) * 32768);
    if (ic705_audio_queue_put(&s->output_queue, sample)) {
        s->output_dropped++;
    }
    if (++s->output_frames == OUTPUT_BLOCK) {
        int n = qemu_chr_fe_write(&s->output, s->output_queue.data, s->output_queue.len);

        if (n > 0) {
            ic705_audio_queue_consume(&s->output_queue, n);
        }
        s->output_frames = 0;
    }
}

static void audio_output_event(void *opaque, QEMUChrEvent event)
{
    IC705AudioState *s = opaque;

    if (event == CHR_EVENT_OPENED || event == CHR_EVENT_CLOSED) {
        s->output_open = event == CHR_EVENT_OPENED;
        s->output_queue.len = s->output_frames = 0;
    }
}

void ic705_audio_attach_output(Object *audio, Chardev *chr)
{
    IC705AudioState *s = IC705_AUDIO(audio);

    qemu_chr_fe_init(&s->output, chr, &error_fatal);
    qemu_chr_fe_set_handlers(&s->output, NULL, NULL, audio_output_event, NULL,
                             s, NULL, true);
}

/* Stereo PCM keeps the SSIF0 slot identity: L then R, signed top 16 bits of each
 * left-justified 24-bit word. No host audio backend, resampling or PTT gating. */
static bool audio_tx_header(FILE *f, uint32_t bytes)
{
    uint8_t h[44] = { 0 };

    memcpy(h, "RIFF", 4);
    stl_le_p(h + 4, bytes + 36);
    memcpy(h + 8, "WAVEfmt ", 8);
    stl_le_p(h + 16, 16);
    stw_le_p(h + 20, 1);
    stw_le_p(h + 22, 2);
    stl_le_p(h + 24, FRAME_HZ);
    stl_le_p(h + 28, FRAME_HZ * 4);
    stw_le_p(h + 32, 4);
    stw_le_p(h + 34, 16);
    memcpy(h + 36, "data", 4);
    stl_le_p(h + 40, bytes);
    return fwrite(h, sizeof(h), 1, f) == 1;
}

static void audio_tx_close(IC705AudioState *s, Error **errp)
{
    Error *local_err = NULL;

    if (s->tx_trace) {
        if (fclose(s->tx_trace)) {
            error_setg_errno(&local_err, errno, "tx-wav: cannot close DMA trace");
        }
        s->tx_trace = NULL;
    }
    if (s->tx_file) {
        if (fseek(s->tx_file, 0, SEEK_SET) ||
            !audio_tx_header(s->tx_file, s->tx_bytes)) {
            if (!local_err) {
                error_setg_errno(&local_err, errno, "tx-wav: cannot finish %s", s->tx_wav);
            }
        }
        if (fclose(s->tx_file) && !local_err) {
            error_setg_errno(&local_err, errno, "tx-wav: cannot close %s", s->tx_wav);
        }
        s->tx_file = NULL;
    }
    g_clear_pointer(&s->tx_wav, g_free);
    s->tx_have_left = false;
    error_propagate(errp, local_err);
}

static void audio_tx_close_warn(IC705AudioState *s)
{
    Error *err = NULL;

    audio_tx_close(s, &err);
    if (err) {
        warn_report_err(err);
    }
}

static char *audio_get_tx_wav(Object *obj, Error **errp)
{
    return g_strdup(IC705_AUDIO(obj)->tx_wav ?: "");
}

static void audio_set_tx_wav(Object *obj, const char *path, Error **errp)
{
    IC705AudioState *s = IC705_AUDIO(obj);
    FILE *f;

    if (!*path) {
        audio_tx_close(s, errp);
        return;
    }
    if (s->tx_file) {
        error_setg(errp, "tx-wav: stop the current capture with an empty path first");
        return;
    }
    f = fopen(path, "wb");
    if (!f) {
        error_setg_errno(errp, errno, "tx-wav: cannot open %s", path);
        return;
    }
    if (!audio_tx_header(f, 0)) {
        error_setg_errno(errp, errno, "tx-wav: cannot write %s", path);
        fclose(f);
        return;
    }
    if (s->tx_dma_trace) {
        g_autofree char *trace = g_strconcat(path, ".dma.jsonl", NULL);

        s->tx_trace = fopen(trace, "w");
        if (!s->tx_trace) {
            error_setg_errno(errp, errno, "tx-wav: cannot open %s", trace);
            fclose(f);
            return;
        }
        s->tx_trace_ns = UINT64_MAX;
    }
    s->tx_file = f;
    s->tx_wav = g_strdup(path);
    s->tx_bytes = 0;
    s->tx_start_ns = 0;
    s->tx_have_left = false;
}

static void audio_tx_exit(Notifier *notifier, void *data)
{
    IC705AudioState *s = container_of(notifier, IC705AudioState, exit_notifier);

    audio_tx_close_warn(s);
}

static void audio_get_tx_start(Object *obj, Visitor *v, const char *name,
                               void *opaque, Error **errp)
{
    uint64_t ns = IC705_AUDIO(obj)->tx_start_ns;

    visit_type_uint64(v, name, &ns, errp);
}

/* Minimal RIFF/WAVE reader: 16-bit PCM, mono or stereo (left kept), 48 kHz. */
static bool audio_load_wav(IC705AudioState *s, const char *path, Error **errp)
{
    g_autofree uint8_t *buf = NULL;
    gsize len;
    size_t off = 12;
    unsigned channels = 0, rate = 0, bits = 0;

    if (!g_file_get_contents(path, (char **)&buf, &len, NULL) || len < 12 ||
        memcmp(buf, "RIFF", 4) || memcmp(buf + 8, "WAVE", 4)) {
        error_setg(errp, "af: %s is not a readable WAV file", path);
        return false;
    }
    while (off + 8 <= len) {
        uint32_t n = ldl_le_p(buf + off + 4);

        if (!memcmp(buf + off, "fmt ", 4) && n >= 16) {
            channels = lduw_le_p(buf + off + 10);
            rate = ldl_le_p(buf + off + 12);
            bits = lduw_le_p(buf + off + 22);
        } else if (!memcmp(buf + off, "data", 4)) {
            size_t frames, i;

            if (bits != 16 || rate != FRAME_HZ || !channels) {
                error_setg(errp, "af: %s must be 16-bit PCM at 48 kHz (is %u-bit, %u Hz)",
                           path, bits, rate);
                return false;
            }
            n = MIN(n, len - off - 8);
            frames = n / (2 * channels);
            g_free(s->pcm);
            s->pcm = g_new(int16_t, frames);
            for (i = 0; i < frames; i++) {
                s->pcm[i] = lduw_le_p(buf + off + 8 + i * 2 * channels);
            }
            s->pcm_len = frames;
            s->pcm_pos = 0;
            s->file_peak = 0;
            for (i = 0; i < frames; i++) {
                s->file_peak = MAX(s->file_peak, fabs(s->pcm[i] / 32768.0));
            }
            return frames > 0;
        }
        off += 8 + n + (n & 1);
    }
    error_setg(errp, "af: %s has no data chunk", path);
    return false;
}

static void audio_set_af(Object *obj, const char *value, Error **errp)
{
    IC705AudioState *s = IC705_AUDIO(obj);
    double hz, level;

    if (!strcmp(value, "off") || !strcmp(value, "band")) {
        s->tone_level = 0;
        g_clear_pointer(&s->pcm, g_free);
    } else if (sscanf(value, "tone:%lf:%lf", &hz, &level) == 2) {
        g_clear_pointer(&s->pcm, g_free);
        s->tone_hz = hz;
        s->tone_level = level;
    } else if (g_str_has_prefix(value, "file:")) {
        if (!audio_load_wav(s, value + 5, errp)) {
            return;
        }
        s->tone_level = 0;
    } else {
        error_setg(errp, "af: want band, off, tone:HZ:LEVEL or file:PATH (got '%s')", value);
        return;
    }
    s->band = !strcmp(value, "band");
    g_free(s->af);
    s->af = g_strdup(value);
    rza1h_debug("audio", "af: %s", value);
}

static char *audio_get_af(Object *obj, Error **errp)
{
    return g_strdup(IC705_AUDIO(obj)->af);
}

/* The receive-audio sample for the next frame, in -1..1. */
static double audio_next_af(IC705AudioState *s)
{
    double x = 0;

    if (s->pcm) {
        x = s->pcm[s->pcm_pos] / 32768.0;
        s->pcm_pos = (s->pcm_pos + 1) % s->pcm_len;
    } else if (s->tone_level > 0) {
        x = s->tone_level * sin(s->phase);
        s->phase += 2 * M_PI * s->tone_hz / FRAME_HZ;
        if (s->phase > 2 * M_PI) {
            s->phase -= 2 * M_PI;
        }
    } else if (s->band) {
        for (int i = 0; i < s->carriers; i++) {
            x += s->carrier_amp[i] * sin(s->carrier_phase[i]);
            s->carrier_phase[i] = fmod(s->carrier_phase[i] +
                                       2 * M_PI * s->carrier_hz[i] / FRAME_HZ, 2 * M_PI);
        }
    }
    return x;
}

static uint32_t audio_word(double x)
{
    x = MIN(MAX(x, -0.999999), 0.999999);
    return (uint32_t)(int32_t)(x * 2147483392.0) & 0xffffff00u;
}

static uint32_t audio_rx_word(Object *peer, int n, int slot)
{
    IC705AudioState *s = IC705_AUDIO(peer);

    /* SSIF0's left slot paces the source: one new sample per SSIF0 frame. The other
     * channels run on the same word clock and repeat the current sample. */
    if (n == 0 && slot == 0) {
        s->af_sample = audio_next_af(s);
        s->af_frame_ch0++;
        audio_output_frame(s);
    }
    switch (n) {
    case 0:
        return slot == 0 ? audio_word(s->af_sample) : 0;
    case 3:
        return slot == 0 ? audio_word(s->af_sample)
                         : (s->scope_word ? s->scope_word(s->scope_opaque) : 0);
    case 5:
        return audio_word(s->af_sample);
    default:
        return 0;
    }
}

static uint32_t audio_trace_reg(hwaddr addr)
{
    uint8_t b[4];

    address_space_read(&address_space_memory, addr, MEMTXATTRS_UNSPECIFIED, b, 4);
    return ldl_le_p(b);
}

/* Independent RAM read, before the first captured word of each atomic DMA batch.
 * CHSTAT.SR still names the current set here: dmac.c changes it AFTER sending
 * the batch. Nothing in this observer writes RAM, DMA or SSIF state. */
static void audio_trace_dma(IC705AudioState *s, int slot, uint32_t word)
{
    uint64_t now = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);

    if (!s->tx_trace || s->tx_trace_ns == now) {
        return;
    }
    s->tx_trace_ns = now;
    RCU_READ_LOCK_GUARD();
    for (int ch = 1; ch < RZA1H_DMAC_CHANNELS; ch++) {
        hwaddr base = RZA1H_DMAC_BASE + (ch < 8 ? 0 : 0x400) + (ch & 7) * 0x40;
        uint32_t stat = audio_trace_reg(base + 0x24);
        unsigned set = !!(stat & 0x80);
        hwaddr desc = base + set * 12;
        uint32_t src = audio_trace_reg(desc), dst = audio_trace_reg(desc + 4);
        uint32_t count = audio_trace_reg(desc + 8);
        uint8_t ram[4096];
        hwaddr xlat, length = count;
        MemoryRegion *mr;
        CPUARMState *env = &ARM_CPU(first_cpu)->env;
        Object *mtu;
        g_autofree char *mtu_state = NULL;

        if (!(stat & 1) || dst != RZA1H_SSIF_BASE + 0x18) {
            continue;
        }
        mtu = object_resolve_path_type("", TYPE_RZA1H_MTU2, NULL);
        if (mtu) {
            mtu_state = object_property_get_str(mtu, "debug-ch4", NULL);
        }
        mr = address_space_translate(&address_space_memory, src, &xlat, &length,
                                     false, MEMTXATTRS_UNSPECIFIED);
        if (!count || count > sizeof(ram) || length < count || !memory_region_is_ram(mr) ||
            address_space_read(&address_space_memory, src, MEMTXATTRS_UNSPECIFIED,
                               ram, count) != MEMTX_OK) {
            error_report("tx-wav: invalid DMA source for trace");
            audio_tx_close_warn(s);
            return;
        }
        fprintf(s->tx_trace, "{\"guest_ns\":%" PRIu64 ",\"frame\":%u,"
                "\"channel\":%d,\"set\":%u,\"src\":%u,\"dst\":%u,\"count\":%u,"
                "\"chstat\":%u,\"chcfg\":%u,\"ssicr\":%u,\"ssisr\":%u,"
                "\"ssifcr\":%u,\"ssifsr\":%u,\"first_slot\":%d,\"first_word\":%u,"
                "\"pc\":%u,\"cpsr\":%u,\"ostm0_cnt\":%u,\"ostm0_cmp\":%u,"
                "\"mtu4\":%s,\"gic_pending\":%u,\"gic_active\":%u,\"gic_rpr\":%u,"
                "\"gic_enabled\":%u,\"gic_pmr\":%u,"
                "\"ram_hex\":\"",
                now, s->tx_bytes / 4, ch, set, src, dst, count, stat,
                audio_trace_reg(base + 0x2c), audio_trace_reg(RZA1H_SSIF_BASE),
                audio_trace_reg(RZA1H_SSIF_BASE + 4),
                audio_trace_reg(RZA1H_SSIF_BASE + 0x10),
                audio_trace_reg(RZA1H_SSIF_BASE + 0x14), slot, word,
                env->regs[15], cpsr_read(env), audio_trace_reg(RZA1H_OSTM0_BASE + 4),
                audio_trace_reg(RZA1H_OSTM0_BASE), mtu_state ?: "null",
                audio_trace_reg(RZA1H_GIC_DIST_BASE + 0x210),
                audio_trace_reg(RZA1H_GIC_DIST_BASE + 0x310),
                audio_trace_reg(RZA1H_GIC_CPU_BASE + 0x14),
                audio_trace_reg(RZA1H_GIC_DIST_BASE + 0x110),
                audio_trace_reg(RZA1H_GIC_CPU_BASE + 4));
        for (unsigned i = 0; i < count; i++) {
            fprintf(s->tx_trace, "%02x", ram[i]);
        }
        if (fprintf(s->tx_trace, "\"}\n") < 0 || ferror(s->tx_trace)) {
            error_report("tx-wav: DMA trace write failed");
            audio_tx_close_warn(s);
        }
        return;
    }
}

static bool audio_get_tx_dma_trace(Object *obj, Error **errp)
{
    return IC705_AUDIO(obj)->tx_dma_trace;
}

static void audio_set_tx_dma_trace(Object *obj, bool value, Error **errp)
{
    IC705AudioState *s = IC705_AUDIO(obj);

    if (s->tx_file) {
        error_setg(errp, "tx-dma-trace: stop the WAV before changing tracing");
        return;
    }
    s->tx_dma_trace = value;
}

static void audio_tx_word(Object *peer, int n, int slot, uint32_t w)
{
    IC705AudioState *s = IC705_AUDIO(peer);

    s->tx_peak = MAX(s->tx_peak, (uint32_t)abs((int32_t)w >> 8));
    if (!s->tx_file || n != 0) {
        return;
    }
    audio_trace_dma(s, slot, w);
    if (!s->tx_file) {
        return;
    }
    if (slot == 0) {
        if (!s->tx_bytes) {
            s->tx_start_ns = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);
        }
        s->tx_left = w >> 16;
        s->tx_have_left = true;
    } else if (slot == 1 && s->tx_have_left) {
        uint8_t frame[4];

        s->tx_have_left = false;
        stw_le_p(frame, s->tx_left);
        stw_le_p(frame + 2, w >> 16);
        if (s->tx_bytes > UINT32_MAX - 36 - sizeof(frame)) {
            error_report("tx-wav: RIFF size limit reached");
            audio_tx_close_warn(s);
        } else if (fwrite(frame, sizeof(frame), 1, s->tx_file) != 1) {
            error_report("tx-wav: write failed: %s", strerror(errno));
            audio_tx_close_warn(s);
        } else {
            s->tx_bytes += sizeof(frame);
        }
    }
}

void ic705_audio_set_carriers(Object *audio, int n, const double *hz, const double *dbm)
{
    IC705AudioState *s = IC705_AUDIO(audio);

    s->carriers = MIN(n, IC705_MAX_CARRIERS);
    for (int i = 0; i < s->carriers; i++) {
        /* AGC: anything from about S5 up comes out at the same 0.2 of full scale; weaker
         * signals fade towards the noise, 1:1 in dB. */
        s->carrier_hz[i] = hz[i];
        s->carrier_amp[i] = 0.2 * MIN(1.0, pow(10, (dbm[i] + 97) / 20));
    }
}

double ic705_audio_af_level(Object *audio)
{
    IC705AudioState *s = IC705_AUDIO(audio);

    return s->pcm ? s->file_peak : s->tone_level;
}

void ic705_audio_set_scope(Object *audio, uint32_t (*word)(void *opaque), void *opaque)
{
    IC705AudioState *s = IC705_AUDIO(audio);

    s->scope_word = word;
    s->scope_opaque = opaque;
}

/*
 * "tx-peak": the largest |sample| (24-bit scale) the CPU has sent on any SSIF link since
 * the last read, which clears it. Reading it twice a few seconds apart says whether the firmware is
 * sending the DSP anything (recorder playback, voice memory, LAN/WLAN transmit audio) while
 * the receive source plays, without logging every word.
 */
static void audio_get_tx_peak(Object *obj, Visitor *v, const char *name, void *opaque,
                              Error **errp)
{
    IC705AudioState *s = IC705_AUDIO(obj);
    uint32_t peak = s->tx_peak;

    s->tx_peak = 0;
    visit_type_uint32(v, name, &peak, errp);
}

static bool audio_get_rx_open(Object *obj, Error **errp)
{
    return IC705_AUDIO(obj)->rx_open;
}

static void audio_init(Object *obj)
{
    IC705AudioState *s = IC705_AUDIO(obj);
    const char *env = getenv("IC705_AF");

    s->af = g_strdup("band");
    s->band = true;
    object_property_add_str(obj, "af", audio_get_af, audio_set_af);
    object_property_add(obj, "tx-peak", "uint32", audio_get_tx_peak, NULL, NULL, NULL);
    object_property_add_uint32_ptr(obj, "af-word", &s->af_word, OBJ_PROP_FLAG_READ);
    object_property_add_uint8_ptr(obj, "af-gain", &s->af_gain, OBJ_PROP_FLAG_READ);
    object_property_add_bool(obj, "rx-open", audio_get_rx_open, NULL);
    object_property_add_uint64_ptr(obj, "audio-samples", &s->output_samples, OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "audio-dropped", &s->output_dropped, OBJ_PROP_FLAG_READ);
    object_property_add_str(obj, "tx-wav", audio_get_tx_wav, audio_set_tx_wav);
    object_property_add_bool(obj, "tx-dma-trace", audio_get_tx_dma_trace,
                             audio_set_tx_dma_trace);
    object_property_set_description(obj, "tx-wav",
        "Capture SSIF0 L/R as 48 kHz stereo PCM16 WAV; empty path stops and finalizes");
    object_property_add(obj, "tx-wav-start-ns", "uint64", audio_get_tx_start,
                        NULL, NULL, NULL);
    s->exit_notifier.notify = audio_tx_exit;
    qemu_add_exit_notifier(&s->exit_notifier);
    if (env) {
        audio_set_af(obj, env, &error_fatal);
    }
}

static void audio_finalize(Object *obj)
{
    IC705AudioState *s = IC705_AUDIO(obj);

    qemu_remove_exit_notifier(&s->exit_notifier);
    audio_tx_close_warn(s);
    g_free(s->af);
    g_free(s->pcm);
    qemu_chr_fe_deinit(&s->output, false);
}

static void audio_class_init(ObjectClass *oc, const void *data)
{
    RZA1HSsifPeerClass *pc = RZA1H_SSIF_PEER_CLASS(oc);

    pc->rx_word = audio_rx_word;
    pc->tx_word = audio_tx_word;
}

static const TypeInfo audio_info = {
    .name              = TYPE_IC705_AUDIO,
    .parent            = TYPE_OBJECT,
    .instance_size     = sizeof(IC705AudioState),
    .instance_init     = audio_init,
    .instance_finalize = audio_finalize,
    .class_init        = audio_class_init,
    .interfaces        = (const InterfaceInfo[]) {
        { TYPE_RZA1H_SSIF_PEER },
        { }
    },
};

static void audio_register_types(void)
{
    type_register_static(&audio_info);
}

type_init(audio_register_types)
