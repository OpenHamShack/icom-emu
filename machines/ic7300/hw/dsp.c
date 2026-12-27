/*
 * IC-7300 IF-DSP (TMS320C6745) as the board sees it, around the behavioural model in
 * fake_dsp.c: the far end of the SCIF5 command link (a SCIF peer) and of the SSIF audio
 * link (an SSIF peer). Both moved out of hw/rza1 on 2026-11-21 (the SoC split): the command
 * link pokes the IC-7300 v1.42 SCIF5 driver's job struct at a fixed RAM address and hooks a
 * write the v1.42 driver makes, and the audio side is this radio's DSP, so none of it means
 * anything on another radio's image. One device for both ends, because they are one DSP:
 * the RTTY demodulator on the audio side follows the mode the command link sets (which was
 * a global shared between scif.c and ssif.c before). What each side does, and why it works
 * this way, follows unchanged.
 *
 * The audio link (was hw/rza1/ssif.c's file comment; the SSIF's own side is still there):
 *   SSIFRDR_0  DX_REC  L = RX audio (QSO recorder, audio FFT), R = mic/TX audio
 *   SSIFRDR_1  DX_FMT  L = per-mode demod output (decoders), R = 0
 *   SSIFTDR_0  DR_AF   L = playback to the speaker, R = audio to the transmitter
 *   (SSIF1 TX = DR_RSV is unused by the firmware.)
 *
 * What the fake DSP sends: each RX slot is a "source", named af (DX_REC L), mic (DX_REC R),
 * fmt (DX_FMT L) and fmt-r (DX_FMT R). A source plays a tone or a stimulus file, plus noise
 * at RZA1H_AF_NOISE (0.01 of full scale) whenever either is active. Env knobs, all optional:
 *   RZA1H_AF_TONE   "hz:level" RX audio tone (default "1000:0.25"; level is 0..1 of full
 *                   scale; "none" = silence). RZA1H_MIC_TONE, RZA1H_FMT_TONE and
 *                   RZA1H_FMT_R_TONE are the same for the other sources. fmt follows af unless
 *                   it's set itself; the others default to none.
 *   RZA1H_AF_FILE   "path[,gain=G][,delay=S][,loop]" stimulus file (Sun .au or WAV, 16-bit
 *                   PCM, any rate up to 96 kHz, first channel of several). While a file is set
 *                   it replaces the source's tone. It starts S seconds (default 0) of link time
 *                   after it's armed (boot, or the qom-set below) and plays once, or looped.
 *                   It is resampled to the 96 kHz frame rate with a windowed-sinc interpolator
 *                   (passband 0.45 of the file's rate). RZA1H_MIC_FILE, RZA1H_FMT_FILE and
 *                   RZA1H_FMT_R_FILE likewise; fmt follows af here too.
 * The same settings are QOM properties of /machine/dsp, settable at runtime over QMP:
 * "<source>-tone" and "<source>-file" (the same syntax; "none" clears a file, which brings the
 * tone back, and re-setting a file restarts it), plus a read-only "<source>-status"
 * ("tone", "waiting 1.0 s", "playing 12.3/77.6 s", "done", "off").
 * "adc-overflow" (bool) raises the FPGA's ADC overflow flag in the DSP's idle-rotation
 * answer, which the firmware shows as OVF and answers in CI-V 15 07 (fake_dsp.h).
 * "vox-trip" and "anti-vox-trip" (bool) raise the DSP's VOX detector flags in C0, which
 * the firmware keys on with VOX switched on (fake_dsp.h).
 * A live receiver (rf.c, 2026-11-22: a KiwiSDR or an SDR, followed to wherever the radio is
 * tuned) overrides af and fmt while it streams, and they fall back to the above when it
 * stops; see RfAudio.
 * RTTY demodulator (the DSP's FSK demod, notes/dsp-protocol.md "RTTY receive path"): while
 * the fake DSP's mode (opcode 0x22) is RTTY (4) or RTTY-R (5), the fmt source's samples go
 * through mark/space tone detectors (complex mix to 0 Hz, 2-pole 60 Hz low-pass each) and the
 * stronger tone drives the "rtd" GPIO line = P8_7 (1 = mark; inverted for RTTY-R; mark when
 * both tones are below the squelch or in any other mode). The firmware samples it at 1 kHz
 * and does the UART framing and Baudot itself. Knobs: RZA1H_RTTY_MARK (2125 Hz),
 * RZA1H_RTTY_SHIFT (170 Hz), RZA1H_RTTY_SQUELCH (0.01 of full scale, tone amplitude).
 * The transitions land on DMA-block edges (0.75 ms), well inside a 22 ms bit.
 * What it receives: DR_AF L/R peak levels, logged once per second of emulated time when
 * non-zero (RZA1H_DEBUG=ssif).
 *
 * The command link (was hw/rza1/scif.c's file comment):
 *
 * 2026-09-09 (sixth pass, continuing the DSP-comms thread): a second
 * virtual responder, gated to channel 5 (the confirmed DSP link, see the
 * roles list above). scif5_send_and_wait_reply's busy-wait -- the DSP's
 * real synchronous command/reply API, 14 call sites project-wide -- was
 * confirmed live to be genuinely, permanently stuck (a 90-second free-run
 * poll never once saw its reply-ready flag clear). Live-traced the real
 * clearer directly rather than guessing from the decompile alone (which
 * silently dropped the actual clearing instruction -- a real dead-store-
 * elision artifact, caught by comparing the raw disassembly listing
 * against the decompiled pseudocode line by line): scif5_rx_isr, SCIF5's
 * real RX-side ISR, clears it only after collecting 4 real bytes and
 * `rbit`-reversing them into a reply word -- with no virtual DSP ever
 * transmitting a reply, this can never happen.
 *
 * First design tried was the obvious one: recognize a complete outbound
 * 4-byte word on the TX side (REG_FTDR, no framing to track since every
 * SCIF5 command is a bare word) and synthesize the reply right there.
 * Worked in one live trial, then got stuck again in the very next one --
 * a real ordering race, not a fluke: the reply-ready flag isn't actually
 * set busy (=1) until *after* the caller's TX returns, inside
 * scif5_arm_retry_timer (called by scif5_send_and_wait_reply, never by
 * the TX helper itself). Acking synchronously during TX can land *before*
 * that -1 write, so arm_retry_timer's own unconditional "=1" silently
 * overwrites an already-delivered ack, and nothing else ever clears it
 * again for that exchange. This project has hit this exact class of
 * problem before (see the channel-3 responder's own comment) -- a
 * QEMUTimer/QEMUBH delay doesn't reliably fix it either (documented there
 * as running "far more eagerly than the guest's own next few instructions
 * guarantees" in this single-threaded TCG build), so timing the fix by
 * delay isn't an option here either.
 *
 * Real fix: don't trigger off TX at all. scif5_arm_retry_timer's own
 * final step, right after setting the busy flag, is a real 5-write arm
 * sequence to a genuine, previously-unmodeled hardware register at
 * 0xFCFE3120 (reached two independent ways in the firmware -- from a
 * literal `DAT_200b1c98+0x120` base and, in the TX helper's own *separate*
 * arm sequence, from `DAT_200b1c8c-0x2e0` -- same physical address, a real
 * confirmation this is one genuine register, not two). Its last write is
 * always one of two large sentinel constants (0x10000000/0x40000000,
 * selected by scif5_arm_retry_timer's own param) -- cleanly distinct from
 * every other write that lands here (the small <=0x10000 values every
 * write in the sequence but the last uses, and the TX helper's own
 * differently-sentineled 0xa0000000 completion). Since this write is the
 * literal next instruction after the busy-flag set, in the same function,
 * hooking it is race-free by construction -- no scheduling assumption
 * needed, just real instruction order, confirmed from the raw listing.
 * `rza1h_scif5_dsp_retry_arm_write` below (a small MMIO region of this
 * device's own, mapped by the machine; until 2026-11-21 a second region on the
 * channel-5 SCIF instance) is that hook;
 * rza1h_scif5_dsp_ack itself is unchanged from the first design (still the
 * same precompute-3-then-deliver-1-real-byte technique the channel-3
 * responder established), only *when* it's called changed. **Confirmed
 * load-bearing across 2 independent 90-second free-run trials**: the
 * reply-ready flag never once stuck (every prior trial, TX-triggered
 * design included, stuck permanently within 35 seconds) -- boot now
 * progresses to scif5_cmd_transmit_now's own busy-wait on the shared
 * ring-active flag (DAT_200b1cac) instead, a further, genuinely different
 * stage. See README.md's Status section for the current resume point.
 *
 * 2026-12-26: "raw" (the machine's dsp-raw=on) answers with real SCIF5 bytes, framed by the
 * McASP1 frame-sync pins as the real DSP is, and touches no guest RAM; for a guest that runs
 * its own SCIF5 driver. See "Raw answer mode" below, which also has the evidence for how the
 * link is clocked and framed.
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "chardev/char-fe.h"
#include "qemu/bswap.h"
#include "hw/core/irq.h"
#include "hw/core/ptimer.h"
#include "hw/core/qdev-properties.h"
#include "hw/core/qdev-properties-system.h"
#include "hw/core/sysbus.h"
#include "qemu/module.h"
#include "qemu/timer.h"
#include "qom/object.h"
#include <math.h>

#include "rz_a1h.h"
#include "rza1h_debug.h"
#include "rza1_bus.h"
#include "fake_dsp.h"
#include "ic7300.h"
#include "rf.h"
#include "fw_profile.h"

OBJECT_DECLARE_SIMPLE_TYPE(IC7300DspState, IC7300_DSP)

#define SSIF_CHANNELS  2
#define SSIF_FRAME_HZ 96000.0

#define SSIF_SOURCES (SSIF_CHANNELS * 2)
#define RS_TAPS   16             /* resampler kernel length, in input samples */
#define RS_PHASES 256            /* fractional positions the kernel is tabulated at */

typedef struct SsifTone {
    double hz, level, phase;
} SsifTone;

/* A stimulus file, decoded to mono float PCM. */
typedef struct SsifFile {
    char *spec;
    float *pcm;
    uint32_t n, rate;
    double gain;
    bool loop, started, done;
    uint64_t start;              /* source frame it starts at */
} SsifFile;

/* One RX slot's content (index = channel * 2 + slot). Survives device reset. */
typedef struct SsifSource {
    const char *name;
    char *tone_spec;
    SsifTone tone;
    SsifFile *file;
    uint64_t frames;             /* words read from this slot since reset */
} SsifSource;

/* Per-SSIF-channel state of the DSP's end: noise generator, and the transmit level log. */
typedef struct SsifChannel {
    double noise;
    uint32_t rng;
    int32_t tx_peak[2];
    uint64_t tx_words, tx_log_at;
    bool tx_seen;
} SsifChannel;

/* Mark/space tone detector (see the file comment). */
typedef struct SsifFskTone {
    double c, s;                 /* phasor e^{-j w n} */
    double dc, ds;               /* its per-frame rotation */
    double i1, q1, i2, q2;       /* two one-pole stages of the mixed product */
} SsifFskTone;

/* The speaker output: see "The speaker" below. */
#define SPK_FIR_TAPS     63      /* 96 -> 48 kHz decimation low-pass, odd so it has a centre */
#define SPK_DRAF_FIFO    512     /* DR_AF L frames waiting for their DX_REC L frame */
#define SPK_DRAF_STAGES  3       /* biquads in DR_AF's 3.6 kHz low-pass (6th order) */
#define SPK_WRITE_BYTES  960     /* 10 ms of 48 kHz s16: the chardev write unit */
#define SPK_QUEUE_BYTES  19200   /* 200 ms: what is kept when the socket won't take it */

typedef struct SpkBiquad {
    double b0, b1, b2, a1, a2, z1, z2;
} SpkBiquad;

typedef struct Speaker {
    CharFrontend chr;            /* "audio": nothing is computed until a client connects */
    bool open;
    float draf[SPK_DRAF_FIFO];   /* DR_AF L, as the CPU wrote it, in frames */
    unsigned draf_rd, draf_n;
    SpkBiquad lpf[SPK_DRAF_STAGES];
    float hist[2 * SPK_FIR_TAPS]; /* decimator history, stored twice so a window is linear */
    unsigned pos;
    bool odd;                    /* every second 96 kHz frame yields a 48 kHz sample */
    double beep_hz, beep_phase, beep_env;
    double af_env;               /* the squelch/TX mute's 5 ms ramp, 1 = open */
    double st_phase, st_env;     /* CW sidetone */
    uint8_t q[SPK_QUEUE_BYTES];
    unsigned qlen;
    uint64_t samples, dropped;   /* 48 kHz samples made / thrown away for a full socket */
} Speaker;

/*
 * The live receiver's audio (rf.c, 2026-11-22): PCM at the source's own rate (12 kHz from a
 * KiwiSDR, 48 kHz from SDRconnect) into a ring, read out at the 96 kHz frame rate through
 * the same windowed-sinc interpolator the stimulus files use. Two readers, af (DX_REC L)
 * and fmt (DX_FMT L, the decoders), so both carry the same signal as on the real radio.
 *
 * The source runs on its own clock (a network stream, wall time) and the link on the
 * virtual one, so each reader keeps RFA_TARGET_S of audio in hand and steers towards it by
 * nudging its step up to 0.5% (inaudible), rather than dropping or repeating blocks; it
 * jumps only when it falls RFA_MAX_S behind (a stall) and re-buffers on an underrun. That
 * buffer, 250 ms, is most of the tune-to-audio latency; less starts to underrun on a
 * KiwiSDR's bursty 43 ms packets across the internet.
 */
#define RFA_RING      65536      /* samples, power of two: 1.3 s at 48 kHz, 5.4 s at 12 kHz */
#define RFA_TARGET_S  0.25
#define RFA_MAX_S     0.75

typedef struct RfAudio {
    float ring[RFA_RING];
    uint64_t wr;                 /* samples written since the stream (re)started */
    double rd[2];                /* af / fmt read positions, in source samples */
    bool run[2];                 /* reader playing (false = filling to the target first) */
    unsigned rate;
    bool live;
    uint64_t underruns, jumps;
} RfAudio;

typedef struct SsifFsk {
    SsifFskTone mark, space;
    double alpha, squelch2;
    unsigned renorm;
    int level;                   /* last level driven on rtd, -1 = not yet */
    uint64_t edges;
} SsifFsk;

/* The transmitter: see "The transmitter" below. */
#define TX_MIC_FIFO        24000   /* 0.5 s of 48 kHz mic samples from the "mic" chardev */
#define TX_DRAF_FIFO       512     /* DR_AF R frames (voice memory to the transmitter) */
#define TX_METER_FRAMES    96      /* PA sensing recomputed every 1 ms of link time */
#define TX_OUT_WRITE_BYTES 960     /* 10 ms of 48 kHz s16 */
#define TX_OUT_QUEUE_BYTES 19200   /* 200 ms */

typedef struct TxPcmOut {
    CharFrontend chr;            /* "txaudio": computed only while a client is connected */
    bool open;
    float hist[2 * SPK_FIR_TAPS]; /* 96 -> 48 kHz decimator, as the speaker's */
    unsigned pos;
    bool odd;
    uint8_t q[TX_OUT_QUEUE_BYTES];
    unsigned qlen;
    uint64_t samples, dropped;
} TxPcmOut;

typedef struct Transmitter {
    /* microphone in: s16le mono 48 kHz on the "mic" chardev, upsampled 2x to the link rate */
    CharFrontend mic_chr;
    bool mic_open;
    int16_t mic[TX_MIC_FIFO];
    unsigned mic_rd, mic_n;
    uint8_t mic_half_byte;
    bool mic_have_half;
    double mic_prev, mic_next;
    bool mic_odd;
    uint64_t mic_samples, mic_underruns;

    /* DR_AF R: the CPU's voice-memory playback towards the modulator */
    float draf[TX_DRAF_FIFO];
    unsigned draf_rd, draf_n;
    SpkBiquad draf_lpf[SPK_DRAF_STAGES];
    unsigned draf_quiet;         /* frames since DR_AF R last carried a non-zero word */

    /* speech processing at the link rate */
    SpkBiquad hpf, lpf[2];
    double comp_env, comp_gain, alc_env, drive_env, comp_db;
    double key_env, tone_phase;

    TxPcmOut out;

    /* the PA unit's sensing, as the ADC sees it */
    Object *adc;
    uint16_t adc_last[8];
    bool adc_set[8];
    double swr, temp_c, po_w, id_a, vd_v, alc;
    char *swr_spec;
    unsigned meter_div;
} Transmitter;

/* The voice announcer's clip player: see "The voice announcer" below. */
typedef struct Voice {
    char *spec;                  /* "speech-file": the DSP Data image, or "none" */
    uint8_t *data;
    size_t len;
    const uint8_t *clip;         /* the clip playing, NULL = quiet */
    uint32_t clip_bytes, pos;    /* bytes, and the nibble being played */
    int pred, step_idx;          /* IMA ADPCM decoder state */
    double prev, cur, level;
    unsigned sub;                /* 96 kHz frames into the current 8 kHz sample */
    uint64_t phrases;
} Voice;

struct IC7300DspState {
    SysBusDevice parent_obj;
    MemoryRegion iomem_dsp_retry; /* the retry-arm hook, see this file's own comment */
    DeviceState *scif;            /* "scif": the SCIF5 this answers through */
    MemoryRegion *memory;         /* "memory": the SoC's bus, for the RAM pokes */
    AddressSpace memory_as;
    AddressSpace *as;

    /* Real pacing for the virtual DSP-link responder's own ack -- see
     * rza1h_scif5_dsp_retry_arm_write's own comment. */
    ptimer_state *dsp_ack_timer;

    /* DSP-link command-word tracking -- 2026-09-21, see
     * rza1h_scif5_dsp_ack's own updated comment for why this exists (the
     * canned reply needs to know which command it's answering, not just
     * fire the same class every time). */
    uint8_t  scif5_cmd_buf[4];
    int      scif5_cmd_pos;

    /* "raw" (dsp-raw=on, see "Raw answer mode"): the answer word in the DSP's shift register,
     * as SCIF5 bytes in wire order, the next one to go, the byte-time timer that sends it,
     * the two frame-sync inputs' levels, and counts for QOM. */
    bool     raw;
    uint8_t  raw_word[4];
    int      raw_len, raw_pos;
    QEMUTimer *raw_timer;
    bool     raw_dcsx, raw_dcsr;
    uint64_t raw_frames, raw_cut;
    /* "version-tags" = "DSPTAG,FPGATAG" (8 characters each, as in fw_profile.c): answer the
     * 0xE0 identity query with these instead of the release's own, to see what the main CPU
     * does with a DSP and FPGA it was not shipped with -- what a half-finished update leaves
     * (2026-11-22, for the "DSP/FPGA firmware is wrong version" message, record 38 at
     * 0x2032c91c). Unset: the release's own pair, as before. */
    char    *version_tags;
    char     version_tag_buf[2][9];

    /* Behavioural IF-DSP model behind the link (2026-09-24): fed every
     * complete command word, asked for the DSP's word at each reply -- see fake_dsp.h. */
    FakeDsp  dsp;
    /* "adc-overflow": the FPGA's OVF flag as the DSP reports it (fake_dsp_set_overflow);
     * kept here so a reset, which rebuilds the model, does not drop it */
    bool     adc_overflow;
    /* "vox-trip", "anti-vox-trip": the DSP's VOX detector flags (fake_dsp_set_vox), kept
     * here for the same reason */
    bool     vox_trip, anti_vox_trip;

    /* The audio side (see the file comment): one source per RX slot, the RTTY demodulator
     * driving "rtd" (P8_7), and per-channel noise and transmit logging. */
    qemu_irq rtd;
    SsifFsk fsk;
    SsifChannel ch[SSIF_CHANNELS];
    SsifSource src[SSIF_SOURCES];
    bool fmt_follows_tone, fmt_follows_file;
    Speaker spk;
    TxPcmOut usbaf;             /* "usbaf": the USB codec's receive audio, see usbaf_frame */
    RfAudio rfa;
    Transmitter tx;
    Voice voice;
    /* the board parts the PA model reads (ic7300_dsp_attach_board): the port-2 serial bus
     * for POCV and NASBS, and the tuner unit between the PA and the antenna */
    DeviceState *bus, *tuner;
};

/* SCIF5's own shared TX/RX descriptor pointer (channel 5's virtual DSP
 * responder below). Unlike SCIF3_FRAME_BUF_PTR_ADDR and friends, this one
 * is a genuine fixed compile-time literal, not a per-boot dynamically-
 * placed value -- confirmed both statically (body.bin's own image already
 * holds 0x203906b8 here) and live (an identical GDB read against a running
 * boot) -- but it's still read live rather than hardcoded, matching this
 * file's own established discipline for every other struct-pointer-shaped
 * constant. See this file's own comment (2026-09-09, sixth pass) for the
 * struct layout this responder depends on: +0x3 the reply-ready busy flag,
 * +0xc the RX byte count scif5_rx_isr's own collection loop maintains,
 * +0x13 the 4-byte raw RX buffer, +0x18 the decoded (post-rbit) reply
 * word scif5_classify_reply reads. */
#define SCIF5_STRUCT_PTR_ADDR    0x200b1c84  /* 1.42's; see fw_profile.c */


/* Virtual DSP-link responder -- see this file's own
 * comment (2026-09-09, sixth pass) for the full live-traced derivation of
 * why this is needed and why it's triggered from
 * rza1h_scif5_dsp_retry_arm_write below rather than from TX: scif5_send_
 * and_wait_reply's busy-wait (*(SCIF5_STRUCT_PTR_ADDR value)+3) is cleared
 * only by scif5_rx_isr, once it has collected 4 real bytes over SCIF5's RX
 * path and bit-reverses them (a real ARM `rbit` on the assembled 32-bit
 * word) into the reply-word field at +0x18 -- with no virtual DSP ever
 * replying, every one of the 14 call sites (and the background command-ack
 * ring shared_job_ring_dispatch's case 1 drains) wedges forever.
 * shared_job_ring_dispatch's own case 1, dsp_cmd_table_init/dsp_param_
 * sync_tick's ring traffic, and scif5_arm_retry_timer/scif5_classify_reply
 * are otherwise untouched -- this only ever supplies the one missing
 * input (a real SCIF5 RX event) they all depend on.
 *
 * Same "precompute the end state, deliver only the genuinely necessary
 * last byte through the real path" technique rza1h_scif3_frontpanel_ack
 * uses, applied here for a different reason: our own FDR/FRDR model can
 * only ever present one byte at a time anyway (no real multi-byte
 * drain-loop race is possible the way SCIF3 hit), but reusing the same
 * shape keeps both responders consistent and needs no new machinery.
 * Precomputes the first 3 of the 4 raw bytes scif5_rx_isr's own collection
 * loop would gather directly in guest RAM, then delivers the 4th through
 * the normal FRDR/RXI path -- scif5_rx_isr's own real code then does the
 * rest (clears the reply-ready flag, computes the real `rbit` reply word,
 * tail-calls shared_job_ring_dispatch(1), which is what actually advances
 * the shared ring's read pointer -- letting real guest code run this
 * instead of hand-replicating its effect is deliberate, matching this
 * function's own "run the real code" philosophy elsewhere in this file).
 *
 * 2026-09-21 CORRECTION -- the class-2 ack above was NOT harmless: live GDB
 * tracing (icom-main-idle-loop-not-reached thread) confirmed it makes
 * `main_idle_loop` unreachable for a genuinely long, but bounded, time.
 * `dsp_identity_query_cmd0`-`cmd5` (the `0xE0000000`-`0xE0000005` identity/
 * version-query protocol, all 6 confirmed structurally identical) don't
 * accept a class-2 reply as anything but "not done yet" -- ONLY top nibble
 * `0xF` is accepted (9 is aliased to 1 for storage, never treated as
 * success; that supersedes this comment's own older "9 or 0xE" claim,
 * which was based on a different, unrelated pair of callers --
 * `dsp_page_transfer_verify`'s firmware-update chunk-verify protocol,
 * expects `0xE` and isn't on the boot path). Each of the 6 commands retries
 * up to 18 times (~30s) before giving up and moving to the next one --
 * with every single reply always class-2, ALL 6 always burn their full
 * budget, adding up to ~3 minutes of real boot time before
 * `cold_boot_hw_init` (which calls all 3 query-record orchestrators
 * unconditionally) can finish -- not a deadlock, but far longer than any
 * capture this project had ever run (60-90s) before this was found, which
 * is why it looked unreachable. Sending a class-`0xF` reply instead (see
 * `raw012[0]` below) satisfies all 6 commands' identical accept check on
 * their very first real reply and removes this stall entirely, at zero
 * cost to the "permissive canned ACK, not real DSP protocol fidelity"
 * philosophy this responder already follows elsewhere (mmc.c's virtual SD
 * card, riic.c's virtual EEPROM, rza1h_scif3_frontpanel_ack above) -- the
 * payload bytes' actual real-DSP *meaning* (version numbers? a part ID?)
 * is not recoverable from `body.bin` alone (its only consumer,
 * `factory_file_load`, is an on-demand SD-card menu action, not boot code)
 * and is left as an open question for whoever wants real protocol fidelity
 * here rather than just an unblocking ack.
 *
 * The 3 precomputed bytes (0x0f, 0x00, 0x00) plus the 4th delivered byte
 * (0x00) assemble to raw_word_LE = 0x0000000f; scif5_rx_isr's own `rbit`
 * turns that into 0xf0000000 -- top byte 0xf0, high nibble 0xf. Worked out
 * by hand (rbit is self-inverse: rbit32(0xf0000000) = 0x0000000f) rather
 * than guessed -- same technique the original 0x04/0x20000000 pairing used.
 *
 * 2026-09-21 CORRECTION, same day, later -- the class-0xF reply above fixed
 * `dsp_identity_query_cmd0`-`cmd5`, but turned out to be actively harmful to
 * every OTHER SCIF5 exchange: `scif5_classify_reply` (`0x200b0dc4`) only
 * treats classes 1/2/8 as "resolved" -- class 0xF isn't one of them, so for
 * any command that isn't the boot-time identity query, this ack made
 * `shared_job_ring_dispatch`'s case-1 job sit "still pending" every single
 * time, only ever clearing via its own retry-budget countdown, immediately
 * followed by the *next* queued command hitting the exact same fate. Live-
 * confirmed via a 150s `RZA1H_DEBUG=rspi2,scif` capture: 85,742 canned-ack
 * events in that window (400-1500/sec sustained) -- a genuine retry storm,
 * not real ongoing protocol traffic. Fix: track the real 4-byte command word
 * `scif5_bitrev_transmit_word` sends (via `scif5_cmd_buf`, filled by the
 * SCIF peer hook, ic7300_dsp_tx() below) and only answer class-0xF for the identity-
 * query range (`0xE0000000`-`0xE0000005`); everything else gets class-2 (a
 * trivial ack -- `scif5_classify_reply`'s own `uVar6 == 2` branch sets its
 * "resolved" flag unconditionally, so the very first reply now resolves the
 * job instead of retrying). `raw_word_LE = 0x00000004` for class-2, by the
 * same hand derivation: `rbit32(0x00000004) = 0x20000000`, top byte 0x20,
 * high nibble 2. */
static uint32_t rza1h_rbit32(uint32_t v)
{
    v = (v >> 16) | (v << 16);
    v = ((v & 0xff00ff00) >> 8) | ((v & 0x00ff00ff) << 8);
    v = ((v & 0xf0f0f0f0) >> 4) | ((v & 0x0f0f0f0f) << 4);
    v = ((v & 0xcccccccc) >> 2) | ((v & 0x33333333) << 2);
    v = ((v & 0xaaaaaaaa) >> 1) | ((v & 0x55555555) << 1);
    return v;
}

/* Reply word (as the firmware sees it, i.e. after scif5_rx_isr's rbit) for
 * each identity/version query dsp_identity_query_cmd0..cmd5 sends
 * (0xE0000000 + n). Top nibble must be 0xF ("done"); dsp_identity_format_reply
 * (0x200b23e0) turns W into the 6-byte record [W>>16 & 0xff] '.' [W>>8 & 0xff]
 * [W & 0xff] + two decimal digits of (W>>24 & 0xf), in the version records at
 * 0x203def00 (cmd0/1 -> +0x00/+0x06, cmd4/5 -> +0x0d/+0x13, cmd2/3 -> +0x1a/+0x20).
 *
 * 2026-09-23: dsp_fpga_identity_version_check (0x2002a3c0, called from
 * system_mode_request_dispatch at every boot) memcmp()s the first 4 bytes of
 * the even records against ROM strings "3.11" (+0x00), "2.00" (+0x0d) and
 * "3.16" (+0x1a); anything else raises the "DSP/FPGA firmware is wrong
 * version. Retry updating the firmware." dialog (message 0x26), and a record
 * left at its "    " prefill (+0x00, i.e. cmd0 unanswered) raises "DSP is not
 * working correctly." (0x27) instead. The old all-zero reply formatted to
 * "\0.\0\0" and failed the check. The even replies below are therefore
 * required values; the odd ones only feed the SET > Version screen (DSP
 * Program / DSP Data / FPGA fields, via ui_version_screen_populate_fields)
 * and were first guessed by mirroring the even value.
 *
 * 2026-09-24: now read from the DSP side (notes/dsp-protocol.md, "Identity"):
 * the DSP's 0xE0 handler (0x11804728 in the DSP Program) takes bit 0 = half,
 * bits 2..1 = record, and replies with 3 ASCII chars in bytes 2..0 plus the hex
 * value of a 4th char in the low nibble of byte 3. Record 0 (cmd0/1) is the
 * compiled-in "3110"/"1070" (the image's trailing tag "31101070"), record 2
 * (cmd4/5) is the DSP Data image's trailing tag "20001000", read from the DSP's
 * flash at runtime. Record 1 (cmd2/3) is what the FPGA reports at runtime, so
 * its odd half is still a guess. */
/* (The identity replies now come from fake_dsp.c's model of the DSP's 0xE0 handler, together
 * with every other reply -- see rza1h_scif5_dsp_ack.) */

static void rza1h_scif5_dsp_ack(IC7300DspState *s)
{
    AddressSpace *as = s->as;
    uint32_t struct_base;
    uint32_t cmd = 0, reply;
    uint32_t raw;
    uint8_t raw012[3];
    uint8_t count = 3;

    if (s->scif5_cmd_pos == 4) {
        uint32_t raw_le = s->scif5_cmd_buf[0] | (s->scif5_cmd_buf[1] << 8) |
                          (s->scif5_cmd_buf[2] << 16) | (s->scif5_cmd_buf[3] << 24);
        cmd = rza1h_rbit32(raw_le);
    }
    /* 2026-09-24: the reply is whatever the DSP model's TX-slot selection picks -- the same
     * change-stamp priority the real DSP's ISR uses. The command itself was already applied
     * (fake_dsp_command from the REG_FTDR case), so an identity query's C6 change wins here,
     * and ordinary commands get the idle C1/C2 word (class 1/2, both "resolved" for
     * scif5_classify_reply, like the old fixed class-2 ack). */
    reply = fake_dsp_next_word(&s->dsp);
    /* The firmware bit-reverses the assembled little-endian 4-byte word, so
     * send rbit32(reply): bytes 0-2 precomputed into the job struct, byte 3
     * through the normal FRDR/RXI path (see this function's comment above;
     * the old fixed 0x0f,0,0 + 0x00 is exactly rbit32(0xF0000000)). */
    raw = rza1h_rbit32(reply);
    raw012[0] = raw;
    raw012[1] = raw >> 8;
    raw012[2] = raw >> 16;

    /* SCIF5_STRUCT_PTR_ADDR, as the running release has it (fw_profile.c) */
    address_space_read(as, ic7300_fw_profile(as, NULL)->scif5_struct_ptr,
                       MEMTXATTRS_UNSPECIFIED, &struct_base, 4);
    if (struct_base == 0) {
        return; /* not yet initialized this boot */
    }

    address_space_write(as, struct_base + 0x13, MEMTXATTRS_UNSPECIFIED,
                        raw012, 3);
    address_space_write(as, struct_base + 0xc, MEMTXATTRS_UNSPECIFIED,
                        &count, 1);

    rza1h_debug("scif", "scif5: DSP-link responder: reply %08x (cmd=%08x)",
                reply, cmd);
    rza1h_scif_rx_push(s->scif, raw >> 24);
}

/* MMIO handlers for the small region the machine maps at
 * 0xFCFE3120 (IC7300_DSP_RETRY_ARM_BASE) -- see this file's own
 * comment (2026-09-09, sixth pass) for why this specific address and why
 * only these two sentinel values matter. Every other write that lands
 * here (the small <=0x10000 values every arm sequence but its last write
 * uses, and the TX helper's own differently-sentineled 0xa0000000
 * completion) is deliberately ignored -- this models only the one bit of
 * real register behavior this project currently needs from it. */
static uint64_t rza1h_scif5_dsp_retry_arm_read(void *opaque, hwaddr offset,
                                               unsigned size)
{
    return 0;
}

/* Real pacing for the virtual DSP-link ack (2026-09-10) -- `dsp_boot_handshake`'s own two
 * busy-waits (`*DAT_200b6378`, see this file's own module comment) block on real forward
 * progress here, so an instant ack was itself a piece of the same "no timing realism" gap
 * flagged for classic SCIF TX above, just on this DSP-link-specific path instead. No real DSP
 * datasheet exists to derive an exact round-trip time from (this is a virtual responder, not a
 * modeled physical chip) -- `DSP_ACK_DELAY_NS` is a deliberately modest, honestly-labeled
 * placeholder, the same order of magnitude as `dmac.c`'s own `DMAC_COMPLETE_DELAY_NS`, not a
 * datasheet-derived value. This does NOT pace `scif5_ring_pop_and_send`'s own burst path (the
 * `0xa0000000` sentinel, deliberately still ignored below) -- that path's own re-invocation rate
 * isn't gated by anything this device model's read/write handlers can see (see README.md's
 * Status section for why a peripheral-side delay alone can't throttle it). */
#define DSP_ACK_DELAY_NS 50000

static void rza1h_scif5_dsp_ack_timer_fire(void *opaque)
{
    rza1h_scif5_dsp_ack(IC7300_DSP(opaque));
}

static void rza1h_scif5_dsp_retry_arm_write(void *opaque, hwaddr offset,
                                            uint64_t value, unsigned size)
{
    IC7300DspState *s = IC7300_DSP(opaque);

    /* the machine doesn't map this in raw mode; this is for anyone who maps it anyway */
    if (s->raw) {
        return;
    }
    if (value == 0x10000000 || value == 0x40000000) {
        ptimer_transaction_begin(s->dsp_ack_timer);
        ptimer_set_count(s->dsp_ack_timer, DSP_ACK_DELAY_NS);
        ptimer_run(s->dsp_ack_timer, 1); /* oneshot */
        ptimer_transaction_commit(s->dsp_ack_timer);
    }
}

static const MemoryRegionOps rza1h_scif5_dsp_retry_arm_ops = {
    .read = rza1h_scif5_dsp_retry_arm_read,
    .write = rza1h_scif5_dsp_retry_arm_write,
    .valid.min_access_size = 4,
    .valid.max_access_size = 4,
    .endianness = DEVICE_LITTLE_ENDIAN,
};

/*
 * Raw answer mode (dsp-raw=on, 2026-12-26). OpenHamShack puts its own code on the 7300 and
 * that code owns SCIF5, so stock's job struct does not exist for rza1h_scif5_dsp_ack to fill
 * in, and the retry-arm hook above keys on stock's own register sequence. With "raw" set the
 * DSP answers as the real one does, every bit of every word on the wire, and never reads or
 * writes guest RAM. Off by default: stock's boot and regress_boot.sh are pinned to the
 * shortcut.
 *
 * How the real link is clocked and framed (v1.42 body.bin disassembly, 26 Dec 2026, with
 * notes/dsp-protocol.md "Physical link" and "McASP pin directions"):
 *   - The CPU clocks everything. McASP1 on the DSP is a clock and frame-sync slave (external
 *     ACLKX1/AFSX1/AFSR1), and SCIF5 runs clocked synchronous (SMR C/A = 1) from its internal
 *     clock, so SCK5 = DSPCK = P8_0 is driven by the CPU and the DSP can't send a bit unless
 *     the CPU's SCIF is clocking.
 *   - The link is half duplex, one 32-bit word per frame, and a frame is opened by a
 *     frame-sync pulse the CPU bit-bangs on a GPIO, not by anything on the data lines. An
 *     answer (scif5_arm_retry_timer 0x200b0cd4, "receive one word"): TE off; P8_0 switched to
 *     GPIO (PMC8 bit 0) and pulsed three times through PSR8 (0x00010000/0x00010001); then
 *     0x10011000 (SCK low, P8_12 = DCSX = the DSP's AFSX1 high), 0x00010001 (SCK high: the
 *     DSP samples the sync), 0x10000000 (DCSX low); P8_0 back to SCK5; RE on. scif5_rx_isr
 *     (0x200b2950) turns RE off on entry, drains FRDR while SCFDR.R != 0, and turns RE back on
 *     only while it holds fewer than 4 bytes; at 4 it rbits them into the reply word. So an
 *     answer shifts in under RE alone, with TE off: it is clocked by the receiver (in clocked
 *     synchronous mode the internal clock runs while RE is set), never by the CPU's own
 *     transmissions, and it is aligned to DCSX, not to any word the CPU sent. The 9700's DV
 *     DSP is different (main clocks its answers out with dummy 0xFF writes,
 *     machines/ic9700/hw/ic9700_dvdsp.c); this link is not that.
 *   - A command (scif5_bitrev_transmit_word 0x200b2440) is framed the same way on the other
 *     sync: TE on, RE off, the same three SCK pulses, then 0xa001a000 (P8_13 = DCSR = the
 *     DSP's AFSR1, and P8_15 FPSR, high), 0x00010001, 0xa0000000 (both low), then the 4 bytes
 *     into FTDR. 0x200b2a70 waits for TEND and gives one more SCK pulse.
 *   - No escape and no framing bytes: a word is 4 raw bytes, any value. The DSP sends MSB
 *     first and the SCIF takes each byte LSB first, which the CPU's rbit undoes; on the wire
 *     that is rbit32(word), low byte first (what the stock shortcut assembles at +0x13).
 *   - The "answering frames" rule (fake_dsp_next_word) counts DSP TX frames: each DCSX frame
 *     is one, so a command takes effect FAKE_DSP_CMD_LATENCY_FRAMES answers after it arrived,
 *     exactly as with the shortcut, which stock fires at the same point of the same sequence
 *     (the 0x10000000 write).
 *
 * The model: P8_12 and P8_13 come in from the GPIO block ("dcsx", "dcsr"), and the machine
 * leaves the retry-arm hook unmapped so PSR8 writes reach the port. A rising DCSX (the sync
 * asserted, which is where a McASP frame starts) loads fake_dsp_next_word into the shift
 * register; an answer still unsent then is cut short, as a new frame on the real link would
 * (counted in "raw-answers-cut"). Each byte goes through rza1h_scif_rx_wire, one SCIF5 byte
 * time (byte_time_ns, synchronous: 8 bit times) after the last, and only while rx_ready: RE
 * set, because no clock runs without it, and FRDR read, because this model's receive FIFO is
 * one byte deep and a byte sent into a full one would overwrite (a real 16-byte FIFO that the
 * guest keeps draining would never show the difference). A rising DCSR starts a new command
 * word, so a guest that lost a byte is back in step at its next command; without one the
 * bytes still group in fours as before. A guest that never pulses DCSX gets no answers, as on
 * the board.
 *
 * Cross-check: stock v1.42 itself, booted with dsp-raw=on, reaches the main screen
 * pixel-identical to regress_boot.sh's hash (a build host run 1226-235608-09566a), so stock's own
 * driver accepts this framing. That boot took about three times the wall time of the stock
 * shortcut (137 s for 30 s of guest time, against about 42 s); not investigated, since stock
 * keeps the shortcut.
 */
static void ic7300_dsp_raw_byte(void *opaque)
{
    IC7300DspState *s = opaque;

    if (s->raw_pos >= s->raw_len) {
        return;
    }
    if (rza1h_scif_rx_ready(s->scif)) {
        rza1h_scif_rx_wire(s->scif, s->raw_word[s->raw_pos++]);
    }
    if (s->raw_pos < s->raw_len) {
        timer_mod_ns(s->raw_timer, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) +
                                   rza1h_scif_byte_time_ns(s->scif));
    }
}

static void ic7300_dsp_raw_dcsx(void *opaque, int n, int level)
{
    IC7300DspState *s = opaque;
    uint32_t reply, raw;
    bool rose = level && !s->raw_dcsx;

    s->raw_dcsx = level;
    if (!s->raw || !rose) {
        return;
    }
    if (s->raw_pos < s->raw_len) {
        s->raw_cut++;
        rza1h_debug("scif", "scif5: raw: answer cut after %d bytes by a new frame",
                    s->raw_pos);
    }
    reply = fake_dsp_next_word(&s->dsp);
    raw = rza1h_rbit32(reply);
    for (int i = 0; i < 4; i++) {
        s->raw_word[i] = raw >> (8 * i);
    }
    s->raw_len = 4;
    s->raw_pos = 0;
    s->raw_frames++;
    rza1h_debug("scif", "scif5: raw: answer %08x", reply);
    /* the first byte is in FRDR a byte time after the frame opens, as if it had just started
     * shifting; ic7300_dsp_raw_byte holds it until the receiver is clocking */
    timer_mod_ns(s->raw_timer, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) +
                               rza1h_scif_byte_time_ns(s->scif));
}

static void ic7300_dsp_raw_dcsr(void *opaque, int n, int level)
{
    IC7300DspState *s = opaque;

    if (s->raw && level && !s->raw_dcsr) {
        s->scif5_cmd_pos = 0;
    }
    s->raw_dcsr = level;
}


static const char *const ssif_source_names[SSIF_SOURCES] = { "af", "mic", "fmt", "fmt-r" };
/* The resampler's kernel, tabulated once at class init and only read afterwards -- the one
 * file-scope variable, and not per-instance state. */
static float rs_kernel[RS_PHASES + 1][RS_TAPS];

static void ssif_parse_tone(SsifTone *t, const char *spec)
{
    double hz = 0, level = 0;

    if (spec && strcmp(spec, "none") && sscanf(spec, "%lf:%lf", &hz, &level) == 2) {
        t->hz = hz;
        t->level = MIN(MAX(level, 0.0), 1.0);
    } else {
        t->hz = t->level = 0;
    }
    t->phase = 0;
}

static void ssif_set_tone(SsifSource *src, const char *spec)
{
    g_free(src->tone_spec);
    src->tone_spec = g_strdup(spec ? spec : "none");
    ssif_parse_tone(&src->tone, src->tone_spec);
}

/* Blackman-windowed sinc, cutoff 0.45 of the input rate, one row per fractional position. */
static void ssif_build_kernel(void)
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

static void ssif_file_free(SsifFile *f)
{
    if (f) {
        g_free(f->spec);
        g_free(f->pcm);
        g_free(f);
    }
}

/* Decode 16-bit PCM from a Sun .au or a RIFF WAV image into f->pcm (first channel). */
static bool ssif_file_decode(SsifFile *f, const uint8_t *d, size_t len, Error **errp)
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
    if (!channels || !f->rate || f->rate > SSIF_FRAME_HZ) {
        error_setg(errp, "unsupported format: %u channels at %u Hz (max 96000 Hz)",
                   channels, f->rate);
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
static SsifFile *ssif_file_load(const char *spec, Error **errp)
{
    g_auto(GStrv) parts = g_strsplit(spec, ",", -1);
    g_autofree gchar *buf = NULL;
    gsize len;
    GError *gerr = NULL;
    SsifFile *f = g_new0(SsifFile, 1);
    double delay = 0;

    f->spec = g_strdup(spec);
    f->gain = 1.0;
    for (int i = 1; parts[i]; i++) {
        if (g_str_has_prefix(parts[i], "gain=")) {
            f->gain = atof(parts[i] + 5);
        } else if (g_str_has_prefix(parts[i], "delay=")) {
            delay = MAX(atof(parts[i] + 6), 0.0);
        } else if (!strcmp(parts[i], "loop")) {
            f->loop = true;
        } else {
            error_setg(errp, "%s: unknown option '%s' (gain=, delay=, loop)", spec, parts[i]);
            goto fail;
        }
    }
    if (!g_file_get_contents(parts[0], &buf, &len, &gerr)) {
        error_setg(errp, "%s", gerr->message);
        g_error_free(gerr);
        goto fail;
    }
    if (!ssif_file_decode(f, (const uint8_t *)buf, len, errp)) {
        error_prepend(errp, "%s: ", parts[0]);
        goto fail;
    }
    f->start = (uint64_t)(delay * SSIF_FRAME_HZ + 0.5);
    return f;

fail:
    ssif_file_free(f);
    return NULL;
}

/* Arm a new file on a source (NULL/"none" = clear), starting relative to its current frame. */
static bool ssif_set_file(SsifSource *src, const char *spec, Error **errp)
{
    SsifFile *f = NULL;

    if (spec && *spec && strcmp(spec, "none")) {
        f = ssif_file_load(spec, errp);
        if (!f) {
            return false;
        }
        f->start += src->frames;
        rza1h_debug("ssif", "%s: file %s, %u samples at %u Hz (%.1f s), gain %.2f%s, "
                    "starts in %.1f s", src->name, f->spec, f->n, f->rate,
                    (double)f->n / f->rate, f->gain, f->loop ? ", looped" : "",
                    (f->start - src->frames) / SSIF_FRAME_HZ);
    }
    ssif_file_free(src->file);
    src->file = f;
    return true;
}

static double ssif_file_at(SsifFile *f, int64_t i)
{
    if (f->loop) {
        i %= f->n;
        i += i < 0 ? f->n : 0;
    } else if (i < 0 || i >= f->n) {
        return 0;
    }
    return f->pcm[i];
}

/* The file's sample for this source frame (0 before it starts and after it ends). */
static double ssif_file_sample(SsifSource *src)
{
    SsifFile *f = src->file;
    uint64_t t, num, frac;
    int64_t i0;
    const float *kern;
    double x = 0;

    if (src->frames < f->start || f->done) {
        return 0;
    }
    t = src->frames - f->start;
    num = t * f->rate;
    if (f->loop) {
        num %= (uint64_t)f->n * (uint64_t)SSIF_FRAME_HZ;
    }
    i0 = num / (uint64_t)SSIF_FRAME_HZ;
    frac = num % (uint64_t)SSIF_FRAME_HZ;
    if (!f->loop && i0 >= (int64_t)f->n + RS_TAPS / 2) {
        f->done = true;
        rza1h_debug("ssif", "%s: file %s finished", src->name, f->spec);
        return 0;
    }
    if (!f->started) {
        f->started = true;
        rza1h_debug("ssif", "%s: file %s playing", src->name, f->spec);
    }
    if (f->rate == (uint32_t)SSIF_FRAME_HZ) {
        return f->gain * ssif_file_at(f, i0);
    }
    kern = rs_kernel[(frac * RS_PHASES + (uint64_t)SSIF_FRAME_HZ / 2) / (uint64_t)SSIF_FRAME_HZ];
    for (int k = 0; k < RS_TAPS; k++) {
        x += kern[k] * ssif_file_at(f, i0 - (RS_TAPS / 2 - 1) + k);
    }
    return f->gain * x;
}

static void ssif_fsk_tone_init(SsifFskTone *t, double hz)
{
    memset(t, 0, sizeof(*t));
    t->c = 1;
    t->dc = cos(2 * M_PI * hz / SSIF_FRAME_HZ);
    t->ds = -sin(2 * M_PI * hz / SSIF_FRAME_HZ);
}

static void ssif_fsk_init(SsifFsk *f)
{
    const char *e;
    double mark = 2125, shift = 170, sq = 0.01;

    if ((e = getenv("RZA1H_RTTY_MARK"))) {
        mark = atof(e);
    }
    if ((e = getenv("RZA1H_RTTY_SHIFT"))) {
        shift = atof(e);
    }
    if ((e = getenv("RZA1H_RTTY_SQUELCH"))) {
        sq = atof(e);
    }
    ssif_fsk_tone_init(&f->mark, mark);
    ssif_fsk_tone_init(&f->space, mark + shift);
    f->alpha = 1 - exp(-2 * M_PI * 60 / SSIF_FRAME_HZ);
    f->squelch2 = sq * sq / 4;   /* |mixed|^2 of a tone of amplitude sq is (sq/2)^2 */
    f->renorm = 0;
    f->level = -1;
    f->edges = 0;
}

/* One tone's detector step; returns |lowpassed mix|^2. */
static double ssif_fsk_tone_step(SsifFskTone *t, double x, double a)
{
    double c = t->c * t->dc - t->s * t->ds;

    t->s = t->c * t->ds + t->s * t->dc;
    t->c = c;
    t->i1 += a * (x * t->c - t->i1);
    t->q1 += a * (x * t->s - t->q1);
    t->i2 += a * (t->i1 - t->i2);
    t->q2 += a * (t->q1 - t->q2);
    return t->i2 * t->i2 + t->q2 * t->q2;
}

/* One DX_FMT L sample through the RTTY demodulator; drives rtd on a change. */
static void ssif_fsk_sample(IC7300DspState *s, double x)
{
    SsifFsk *f = &s->fsk;
    int level = 1;

    if (s->dsp.mode == 4 || s->dsp.mode == 5) {
        double m = ssif_fsk_tone_step(&f->mark, x, f->alpha);
        double sp = ssif_fsk_tone_step(&f->space, x, f->alpha);

        if (++f->renorm >= 4096) {   /* keep the phasors on the unit circle */
            for (SsifFskTone *t = &f->mark; t <= &f->space; t++) {
                double r = 1 / hypot(t->c, t->s);
                t->c *= r;
                t->s *= r;
            }
            f->renorm = 0;
        }
        if (MAX(m, sp) >= f->squelch2) {
            level = (m >= sp) ^ (s->dsp.mode == 5);
        }
    }
    if (level != f->level) {
        if (f->level >= 0) {
            f->edges++;
        }
        f->level = level;
        qemu_set_irq(s->rtd, level);
    }
}

/*
 * The speaker (2026-11-21): what the radio would play, as raw s16le mono 48 kHz PCM on the
 * "audio" chardev, so a web page or another app can let someone hear the emulated radio.
 *
 * On the real board the speaker never passes through the CPU: the DSP mixes its own RX audio
 * (after AF gain), DR_AF L from the CPU (x0.703; recorder and voice-memory playback) and its
 * ADPCM voice decoder onto AXR0[2] R towards the codec (notes/dsp-protocol.md, "The CPU <->
 * DSP audio link"). The emulator has no demodulator, so the honest equivalent is the af source
 * this fake DSP feeds DX_REC L (the "received" audio the radio's scope and recorder see) and
 * the DSP's own beep generator, both with AF gain applied (see spk_af_gain), plus DR_AF L as the
 * CPU really sent it. The received audio is muted as the firmware tells the DSP (squelch
 * shut, or transmitting: see spk_frame). The ADPCM voice path isn't modelled.
 *
 * Timing: one output sample per two DX_REC L frames, made as the DMA reads them, so the stream
 * runs on the virtual clock (750 us blocks of 36 samples) and a listener has to absorb the
 * difference from wall time itself. DR_AF L arrives in the same DMA tick, after the receive
 * block, so it waits in a FIFO and lags by one block (0.75 ms), which nobody can hear.
 *
 * DR_AF is 8 kHz audio sent as a 96 kHz stream: each sample written to two frames, then ten
 * zero frames. The DSP keeps the even frames and low-passes at 3.6 kHz; here the whole stream
 * goes through a 6th-order 3.6 kHz Butterworth (x6 for the 2-in-12 duty cycle), which also
 * removes the 8 kHz images that zero-stuffing leaves. The mix is then decimated 2:1 with a
 * 63-tap Blackman-windowed sinc (cutoff 20 kHz, stopband from ~24 kHz), not by dropping frames.
 *
 * Cost: with no client connected (CHR_EVENT_OPENED not seen) every hook returns after one bool
 * test. The guest is never blocked: writes go through qemu_chr_fe_write (not _all), 10 ms at a
 * time; what the socket won't take waits in a 200 ms queue, and when that is full new samples
 * are dropped and counted (QOM "audio-dropped").
 *
 * A reader that stops reading (2026-12-26): until now a full queue wedged the stream for
 * good. The only write was the one after a sample was queued, and with the queue full no
 * sample was, so nothing was written again even once the reader came back: it drained the
 * socket's own buffer and then got silence for the rest of the session, which a player shows
 * as a stall. Now a full queue still tries the socket once per 10 ms of audio made (a write
 * per sample would be a syscall at 48 kHz for as long as the reader is away), and the moment
 * it takes anything the stream goes on. The policy is the bounded buffer, then drop, that
 * was already documented: the reader gets the 200 ms that was queued when it stopped, then a
 * gap, then live audio. Blocking was never an option (the stream runs on the virtual clock,
 * so a blocked write would hold the guest and every other device), nor is an unbounded
 * queue. Dropping the oldest instead, to resume on fresher audio, was considered and not
 * done: the socket's own buffer (about 0.7 s of this stream over a unix socket on Linux,
 * measured by test_speaker_socket.py's pause) is older still and out of reach, so it would
 * not make the resume fresh, and a partial write can leave the queue starting mid-sample,
 * which trimming from the front would have to step around. A reader that keeps up never
 * fills the queue, so it gets exactly the bytes it always did.
 */
static float spk_fir[SPK_FIR_TAPS];

/*
 * AF gain and the beep, from what the firmware tells the DSP (measured 2026-11-21 by moving
 * the AF pot over fpctl and pressing keys with RZA1H_DEBUG=dsp):
 *   - opcode 0x42 byte 0 is the AF pot's raw 0..255, resent on every change; bytes 1 and 2
 *     are equal and fall as AF rises (0x80 up to pot 0x60, then 0x79, 0x65 at 0x80, 0x2f at
 *     0xc0, 0x28 at 0xff). 0x44 follows as the commit.
 *   - each key beep is 0x43 with byte 2 = 0x64, then 0x43 with byte 2 = 0 when it ends (the
 *     DSP's tone generator; the notes have byte 2 -> 10*b/8000, i.e. a frequency in 10 Hz units
 *     normalised to 8 kHz, so 1000 Hz). DR_AF stays silent through a beep: the beep never
 *     crosses the CPU's audio link at all.
 * How the DSP turns byte 0 into gain isn't known, so this uses a squared taper, (pot/255)^2.
 * It agrees with the firmware's own numbers if bytes 1-2 are the beep's level ahead of the AF
 * gain: the beep's loudness, taper x byte1/255, then rises with AF to about 0.1 at pot 0x80
 * and stays at 0.10-0.16 above it, which is what the manual's "Beep Level Limit" describes
 * (the beep follows AF up to a level, then stops rising). Nothing better is known, so that is
 * the model here: speaker = taper * (af + beep) + 0.703 * DR_AF.
 */
static double spk_af_gain(IC7300DspState *s)
{
    double pot = (s->dsp.p[0x42] & 0xff) / 255.0;

    return pot * pot;
}

/* The beep tone generator's next sample (opcode 0x43 on/frequency, 0x42 byte 1 level), with a
 * 5 ms envelope ramp so it starts and stops without a click, as the DSP's +/-0.1 slew does. */
static double spk_beep(Speaker *k, FakeDsp *d)
{
    unsigned b = (d->p[0x43] >> 16) & 0xff;
    double step = 1.0 / (0.005 * SSIF_FRAME_HZ);

    if (b) {
        k->beep_hz = b * 10.0;
    }
    k->beep_env += b ? MIN(step, 1 - k->beep_env) : -MIN(step, k->beep_env);
    if (k->beep_env <= 0) {
        k->beep_phase = 0;
        return 0;
    }
    k->beep_phase += 2 * M_PI * k->beep_hz / SSIF_FRAME_HZ;
    if (k->beep_phase > 2 * M_PI) {
        k->beep_phase -= 2 * M_PI;
    }
    return k->beep_env * ((d->p[0x42] >> 8) & 0xff) / 255.0 * sin(k->beep_phase);
}

/* CW pitch: opcode 0x41 byte 1 = (pitch - 300) / 5 (measured: 0x78 at 900 Hz, 0 at 300). */
static double dsp_cw_pitch(FakeDsp *d)
{
    return 300 + 5 * ((d->p[0x41] >> 8) & 0xff);
}

/* The CW sidetone: 0x00 bit 21 is the keyer's element (down) flag, set with break-in off as
 * well, so practice keying is heard; same level path and 5 ms ramp as the beep. */
static double spk_sidetone(Speaker *k, FakeDsp *d)
{
    bool down = (d->mode == 2 || d->mode == 3) && (d->p[0x00] & 0x00200000);
    double step = 1.0 / (0.005 * SSIF_FRAME_HZ);

    k->st_env += down ? MIN(step, 1 - k->st_env) : -MIN(step, k->st_env);
    if (k->st_env <= 0) {
        k->st_phase = 0;
        return 0;
    }
    k->st_phase += 2 * M_PI * dsp_cw_pitch(d) / SSIF_FRAME_HZ;
    if (k->st_phase > 2 * M_PI) {
        k->st_phase -= 2 * M_PI;
    }
    return k->st_env * ((d->p[0x42] >> 8) & 0xff) / 255.0 * sin(k->st_phase);
}

/*
 * The voice announcer (2026-11-22). SPEECH makes the CPU send one 0x48 word per phrase
 * (fake_dsp.c), and the DSP speaks it from clips stored with it: the DSP Data image in its
 * flash, whose first 0x1840 bytes are a 776-entry directory of (offset, length in 16-bit
 * words) and the rest IMA ADPCM, 4-bit, low nibble first, 8 kHz -- decoding entry 0 that way
 * gives a speech-like signal (zero mean, peak 0.45 FS, 950 zero crossings a second); high
 * nibble first doesn't. Entries come in fours per phrase: [normal, fast, unused, other
 * language], so a phrase p is entry 4p + (bit 23 ? 3 : bit 22 ? 1 : 0); digits 0..9 are
 * phrases 0x14..0x1d (entries 80..119, all present). Which variant is which language is a
 * guess. While a clip plays C0 bit 8 is set, the "speaking" flag the CPU waits on before the
 * next phrase. The clips are Icom's: the image is the user's own, extracted from their
 * firmware (tools/extract_dsp_data.py), and given as QOM/-global "speech-file" or
 * RZA1H_SPEECH_FILE. Without it the announcer is silent, as before.
 */
static const int8_t ima_index_step[16] = { -1, -1, -1, -1, 2, 4, 6, 8,
                                           -1, -1, -1, -1, 2, 4, 6, 8 };
static const int16_t ima_step[89] = {
    7, 8, 9, 10, 11, 12, 13, 14, 16, 17, 19, 21, 23, 25, 28, 31, 34, 37, 41, 45, 50, 55, 60,
    66, 73, 80, 88, 97, 107, 118, 130, 143, 157, 173, 190, 209, 230, 253, 279, 307, 337, 371,
    408, 449, 494, 544, 598, 658, 724, 796, 876, 963, 1060, 1166, 1282, 1411, 1552, 1707,
    1878, 2066, 2272, 2499, 2749, 3024, 3327, 3660, 4026, 4428, 4871, 5358, 5894, 6484,
    7132, 7845, 8630, 9493, 10442, 11487, 12635, 13899, 15289, 16818, 18500, 20350, 22385,
    24623, 27086, 29794, 32767,
};
#define VOICE_DIR_ENTRIES 776

static bool voice_start(Voice *v, uint32_t w)
{
    unsigned p = (w >> 8) & 0x3fff;
    unsigned e = 4 * p + ((w & 0x800000) ? 3 : (w & 0x400000) ? 1 : 0);
    uint32_t off, n;

    if (!v->data || e >= VOICE_DIR_ENTRIES) {
        return false;
    }
    off = ldl_le_p(v->data + 8 * e);
    n = ldl_le_p(v->data + 8 * e + 4);
    if (!n && (w & 0x800000)) {             /* no other-language clip: the normal one */
        e = 4 * p;
        off = ldl_le_p(v->data + 8 * e);
        n = ldl_le_p(v->data + 8 * e + 4);
    }
    if (!n || off > v->len || 2 * (uint64_t)n > v->len - off) {
        return false;
    }
    v->clip = v->data + off;
    v->clip_bytes = 2 * n;
    v->pos = 0;
    v->pred = 0;
    v->step_idx = 0;
    v->prev = v->cur = 0;
    v->sub = 0;
    v->level = (w & 0xff) / 255.0;
    v->phrases++;
    return true;
}

/* One 96 kHz frame of the announcer (linear interpolation from 8 kHz), and the C0 flag. */
static double voice_frame(Voice *v, FakeDsp *d)
{
    if (d->speech_stop) {
        d->speech_stop = false;
        v->clip = NULL;
    }
    while (!v->clip && d->speech_n) {
        voice_start(v, fake_dsp_next_phrase(d));
    }
    fake_dsp_set_speaking(d, v->clip != NULL);
    if (!v->clip) {
        return 0;
    }
    if (v->sub == 0) {
        unsigned nib = (v->clip[v->pos / 2] >> ((v->pos & 1) * 4)) & 0xf;
        int step = ima_step[v->step_idx], dq = step >> 3;

        if (nib & 4) {
            dq += step;
        }
        if (nib & 2) {
            dq += step >> 1;
        }
        if (nib & 1) {
            dq += step >> 2;
        }
        v->pred = MIN(MAX(v->pred + ((nib & 8) ? -dq : dq), -32768), 32767);
        v->step_idx = MIN(MAX(v->step_idx + ima_index_step[nib], 0), 88);
        v->prev = v->cur;
        v->cur = v->pred / 32768.0;
        if (++v->pos >= 2 * v->clip_bytes) {
            v->clip = NULL;                  /* the last sample still plays out below */
        }
    }
    {
        double y = v->prev + (v->cur - v->prev) * v->sub / 12.0;

        v->sub = (v->sub + 1) % 12;          /* 96 kHz / 8 kHz */
        return v->level * y;
    }
}

static bool voice_set_file(Voice *v, const char *spec, Error **errp)
{
    g_autofree gchar *buf = NULL;
    gsize len = 0;

    if (!spec || !strcmp(spec, "none")) {
        g_free(v->data);
        v->data = NULL;
        v->clip = NULL;
        g_free(v->spec);
        v->spec = g_strdup("none");
        return true;
    }
    if (!g_file_get_contents(spec, &buf, &len, NULL) || len < 8 * VOICE_DIR_ENTRIES ||
        ldl_le_p(buf) != 8 * VOICE_DIR_ENTRIES) {
        error_setg(errp, "speech-file %s: not a DSP Data image (no 776-entry directory)", spec);
        return false;
    }
    g_free(v->data);
    v->data = (uint8_t *)g_steal_pointer(&buf);
    v->len = len;
    v->clip = NULL;
    g_free(v->spec);
    v->spec = g_strdup(spec);
    return true;
}

static void spk_build_fir(void)
{
    const double fc = 20000.0 / SSIF_FRAME_HZ;
    const int m = SPK_FIR_TAPS - 1;
    double sum = 0;

    for (int k = 0; k <= m; k++) {
        double x = k - m / 2.0;
        double h = x == 0 ? 2 * fc : sin(2 * M_PI * fc * x) / (M_PI * x);
        double w = 0.42 - 0.5 * cos(2 * M_PI * k / m) + 0.08 * cos(4 * M_PI * k / m);

        spk_fir[k] = h * w;
        sum += spk_fir[k];
    }
    for (int k = 0; k <= m; k++) {
        spk_fir[k] /= sum;
    }
}

/* Butterworth low-pass as cascaded biquads (bilinear transform, pre-warped). */
static void spk_lpf_init(SpkBiquad *bq, int stages, double hz)
{
    double k = tan(M_PI * hz / SSIF_FRAME_HZ);

    for (int i = 0; i < stages; i++) {
        double q = 1 / (2 * cos(M_PI * (2 * i + 1) / (4.0 * stages)));
        double n = 1 / (1 + k / q + k * k);

        bq[i] = (SpkBiquad) {
            .b0 = k * k * n, .b1 = 2 * k * k * n, .b2 = k * k * n,
            .a1 = 2 * (k * k - 1) * n, .a2 = (1 - k / q + k * k) * n,
        };
    }
}

static double spk_biquad(SpkBiquad *b, double x)
{
    double y = b->b0 * x + b->z1;

    b->z1 = b->b1 * x - b->a1 * y + b->z2;
    b->z2 = b->b2 * x - b->a2 * y;
    return y;
}

static void spk_restart(Speaker *k)
{
    k->draf_rd = k->draf_n = 0;
    spk_lpf_init(k->lpf, SPK_DRAF_STAGES, 3600);
    memset(k->hist, 0, sizeof(k->hist));
    k->pos = 0;
    k->odd = false;
    k->qlen = 0;
    k->beep_env = k->beep_phase = 0;
}

static void spk_flush(Speaker *k)
{
    int n = qemu_chr_fe_write(&k->chr, k->q, k->qlen);

    if (n > 0) {
        /* a partial write keeps the rest, so the byte stream never loses half a sample */
        memmove(k->q, k->q + n, k->qlen - n);
        k->qlen -= n;
    }
}

/* One 96 kHz frame of the mix: the af source's sample (before the link's 24-bit rounding). */
static void spk_frame(IC7300DspState *s, double af, double voice)
{
    Speaker *k = &s->spk;
    double dr = 0, y = 0;
    int16_t v;

    if (k->draf_n) {
        dr = k->draf[k->draf_rd];
        k->draf_rd = (k->draf_rd + 1) % SPK_DRAF_FIFO;
        k->draf_n--;
    }
    dr *= 6;
    for (int i = 0; i < SPK_DRAF_STAGES; i++) {
        dr = spk_biquad(&k->lpf[i], dr);
    }
    /* the received audio is muted while the squelch is shut and all through a transmission
     * (0x00 bit 10, fake_dsp_af_open); the beep and DR_AF are not: a key beep and a
     * recorder playback are heard with the squelch closed, as on the radio */
    k->af_env += ((fake_dsp_af_open(&s->dsp) ? 1.0 : 0.0) - k->af_env) *
                 (1.0 / (0.005 * SSIF_FRAME_HZ));
    k->af_env = MIN(MAX(k->af_env, 0), 1);
    k->hist[k->pos] = k->hist[k->pos + SPK_FIR_TAPS] =
        spk_af_gain(s) * (af * k->af_env + spk_beep(k, &s->dsp) + spk_sidetone(k, &s->dsp) +
                          voice) + 0.703 * dr;
    k->pos = (k->pos + 1) % SPK_FIR_TAPS;
    k->odd = !k->odd;
    if (k->odd) {
        return;
    }
    /* hist[pos .. pos + TAPS - 1] is the last TAPS frames, oldest first */
    for (int i = 0; i < SPK_FIR_TAPS; i++) {
        y += spk_fir[i] * k->hist[k->pos + i];
    }
    k->samples++;
    /* full: retry the socket every 10 ms of audio (see "A reader that stops reading") */
    if (k->qlen + 2 > SPK_QUEUE_BYTES && k->dropped % (SPK_WRITE_BYTES / 2) == 0) {
        spk_flush(k);
    }
    if (k->qlen + 2 > SPK_QUEUE_BYTES) {
        k->dropped++;
        return;
    }
    v = lrint(MIN(MAX(y, -1.0), 32767.0 / 32768) * 32768);
    k->q[k->qlen++] = v;
    k->q[k->qlen++] = (uint16_t)v >> 8;
    if (k->qlen >= SPK_WRITE_BYTES) {
        spk_flush(k);
    }
}

static int spk_can_receive(void *opaque)
{
    return 4096;
}

static void spk_receive(void *opaque, const uint8_t *buf, int size)
{
    /* nothing is read from a listener; taking its bytes keeps a chatty one from stalling */
}

static void spk_event(void *opaque, QEMUChrEvent event)
{
    Speaker *k = &IC7300_DSP(opaque)->spk;

    if (event == CHR_EVENT_OPENED) {
        spk_restart(k);
        k->open = true;
        rza1h_debug("ssif", "audio: listener connected");
    } else if (event == CHR_EVENT_CLOSED) {
        k->open = false;
        rza1h_debug("ssif", "audio: listener gone (%" PRIu64 " samples, %" PRIu64 " dropped)",
                    k->samples, k->dropped);
    }
}

/* Reader r's next sample at the 96 kHz frame rate (see RfAudio). */
static double rfa_sample(RfAudio *a, int r)
{
    double target = RFA_TARGET_S * a->rate, fill = a->wr - a->rd[r];
    double step, x = 0;
    int64_t i0;
    const float *kern;

    if (!a->run[r]) {
        if (fill < target) {
            return 0;
        }
        a->run[r] = true;
        a->rd[r] = a->wr - target;
        fill = target;
    } else if (fill < RS_TAPS) {
        a->run[r] = false;
        a->underruns++;
        return 0;
    } else if (fill > RFA_MAX_S * a->rate) {
        a->rd[r] = a->wr - target;
        fill = target;
        a->jumps++;
    }
    i0 = (int64_t)floor(a->rd[r]);
    kern = rs_kernel[(int)lrint((a->rd[r] - i0) * RS_PHASES)];
    for (int k = 0; k < RS_TAPS; k++) {
        x += kern[k] * a->ring[(uint64_t)(i0 - (RS_TAPS / 2 - 1) + k) & (RFA_RING - 1)];
    }
    step = a->rate / SSIF_FRAME_HZ * (1 + 0.005 * MIN(MAX((fill - target) / target, -1.0), 1.0));
    a->rd[r] += step;
    return x;
}

void ic7300_dsp_rf_audio(DeviceState *dev, const uint8_t *pcm, unsigned n, unsigned rate)
{
    RfAudio *a = &IC7300_DSP(dev)->rfa;

    if (!rate || rate > SSIF_FRAME_HZ) {
        return;
    }
    if (rate != a->rate || !a->live) {
        a->rate = rate;
        a->wr = 0;
        a->rd[0] = a->rd[1] = 0;
        a->run[0] = a->run[1] = false;
        a->live = true;
        rza1h_debug("ssif", "rf: live audio at %u Hz", rate);
    }
    for (unsigned i = 0; i < n; i++) {
        a->ring[a->wr++ & (RFA_RING - 1)] = (int16_t)lduw_le_p(pcm + 2 * i) / 32768.0f;
    }
}

void ic7300_dsp_rf_level(DeviceState *dev, int raw)
{
    fake_dsp_set_s_level(&IC7300_DSP(dev)->dsp, raw);
}

void ic7300_dsp_rf_off(DeviceState *dev)
{
    IC7300DspState *s = IC7300_DSP(dev);

    if (s->rfa.live) {
        rza1h_debug("ssif", "rf: live audio gone (%" PRIu64 " underruns, %" PRIu64 " jumps)",
                    s->rfa.underruns, s->rfa.jumps);
    }
    s->rfa.live = false;
    fake_dsp_set_s_level(&s->dsp, -1);
}

bool ic7300_dsp_audio_listening(DeviceState *dev)
{
    return IC7300_DSP(dev)->spk.open;
}

/* Is the radio in transmit, as the firmware has told the DSP? For the control socket's
 * "ptt", which can only push TRANSMIT (a toggle) and so has to know which way it is now.
 * 0x01 bit 7 goes with every PTT, inhibited or not (fake_dsp.h), so a press that the
 * firmware refuses to radiate still counts as "in transmit": that is the state the next
 * TRANSMIT push would end. Until the firmware first sends 0x01 the slot is 0, which would
 * read as transmit (seen: "ptt=1" in standby), hence the count. ic7300_dsp_transmitting is
 * the narrower "RF is coming out". */
bool ic7300_dsp_ptt(DeviceState *dev)
{
    FakeDsp *d = &IC7300_DSP(dev)->dsp;

    return d->count[0x01] && !(d->p[0x01] & 0x80);
}

bool ic7300_dsp_transmitting(DeviceState *dev)
{
    return fake_dsp_transmitting(&IC7300_DSP(dev)->dsp);
}

void ic7300_dsp_attach_board(DeviceState *dev, DeviceState *bus, DeviceState *tuner)
{
    IC7300_DSP(dev)->bus = bus;
    IC7300_DSP(dev)->tuner = tuner;
}

/*
 * The transmitter (2026-11-22). Nothing here radiates: this is what the DSP and the PA unit
 * would do, reduced to the numbers the firmware can see, so that a PTT in the emulator looks
 * and measures like one on the radio.
 *
 * What the firmware tells us (fake_dsp.h): 0x00 bit 23 = really transmitting (an inhibited
 * PTT never sets it), 0x4a byte 0 = MIC gain, 0x40 bits 19..16 = COMP level (0 = off),
 * opcode 0x22 = mode. RF POWER is not sent to the DSP or the FPGA at all: it reaches the PA
 * as POCV, channel Ao5 of IC121, the R2A20169SA DAC on the port-2 serial bus (sr595.c; IC-7300
 * Service Manual S-15218XZ-C1, p. 63). POCV is the APC's set point: the RF unit's IC1501
 * compares it with the forward-power detector and the ALC holds the two equal (p. 69), so
 * the detector voltage, and with it FORL, follows POCV, and the power its square:
 *   Po = full power * (POCV / 255)^2      (full = 100 W, 50 W on 70 MHz)
 * The firmware gets POCV from RF POWER through the factory calibration at adjustment block
 * +0x24 (0x20020450: RF POWER 0/3/26/128/255 -> the five bytes there, per band group), so
 * the EEPROM image carries what a factory adjustment of this PA would have stored
 * (build_riic_eeprom_image.py). (Until 2026-11-23 the model read the firmware's RF POWER byte
 * from RAM instead, a per-release address in fw_profile.c; reading the DAC needs none.)
 * The tuner: NASBS (MSTB1, IC1303 QA) is set whenever the internal tuner is switched on,
 * and switches part of the APC's reference network in the RF unit (Q1511-Q1513 with R1511
 * and D1501, p. 69). For a tune the firmware also sets POCV to 0, yet the radio sends a
 * carrier, so with NASBS that network must hold a floor of its own. What power it gives
 * isn't printed: TX_TUNE_W is a guess (10 W), and it is a carrier whatever the mode.
 *
 * What the firmware reads back (traced in v1.42, 2026-11-22): the PA unit's sense lines on
 * the ADC. The meter scan (0x200b4e4c) stores AN0..AN7 at 0x203df19c.. and reads AN3..AN5
 * only while transmitting:
 *   AN0 VDL  Vd     table (ADC 0, 543, 869) -> (0, 910, 16383) of a 16383 full scale
 *   AN1 IDL  Id     peak-held, table (0..743) -> (0..16383): 30 counts per ampere on the manual's CI-V scale
 *   AN2 THML PA temperature. Higher reads hotter: the protection steps up at 209/299/351/
 *            679/761 (down at 171/252/325/645/731); 679 is "LMT" (power down), 761 inhibits
 *            TX until it cools (0x2018c576, 0x2001f9b8)
 *   AN3 FORL forward power, peak-held, through a 5-point per-band calibration curve
 *   AN4 REFL reflected; with FORL and a per-band calibration it gives 1023*|Gamma| into the
 *            firmware's SWR table (0,204,341,511 -> SWR 1.0, 1.5, 2.0, 3.0)
 *   AN5 ALCL ALC, through a 2-point per-band calibration
 * The calibrations are the 0xb4-byte adjustment block at EEPROM 0x3ec0, which the emulator's
 * EEPROM image now carries (tools/build_riic_eeprom_image.py); with it blank every TX meter
 * reads 0 whatever the ADC says. This model drives the ADC to match that block: FORL = 800 at
 * 100 W, proportional to the detector voltage (sqrt of power); REFL = FORL * |Gamma|; ALC
 * 100..600 for an empty..full ALC meter. COMP is not an ADC line but the DSP's own C2 slot.
 *
 * The audio side: the "mic" chardev (s16le mono 48 kHz) is added to the mic source, which
 * goes to the CPU on DX_REC R (scaled by MIC gain, as the DSP sends it: the voice recorder
 * and the record-level meter read it). In a voice mode the transmitter takes the mic through
 * a 300-2700 Hz band-pass, the speech compressor and the ALC, or, while the CPU plays a voice
 * memory into DR_AF R, that instead. The result is what the radio would modulate onto the
 * carrier; the "txaudio" chardev carries it as s16le mono 48 kHz (silence in receive).
 */
/* the tune carrier's power with NASBS set (see above; a guess) */
#define TX_TUNE_W 10.0

static bool tx_voice_mode(uint8_t mode)
{
    return mode == 0 || mode == 1 || mode == 0x0a || mode == 0x0c;
}

/* MIC gain from 0x4a byte 0, unity at the default 0x80 (50%). Before the first PTT the
 * firmware hasn't sent 0x4a at all; assume the default. */
static double tx_mic_gain(FakeDsp *d)
{
    unsigned b = d->p[0x4a] & 0xff;

    return (b ? b : 0x80) / 128.0;
}

/* Piecewise-linear interpolation through (xs, ys), clamped at both ends. */
static double tx_interp(const double *xs, const double *ys, int n, double x)
{
    if (x <= xs[0]) {
        return ys[0];
    }
    for (int i = 1; i < n; i++) {
        if (x <= xs[i]) {
            return ys[i - 1] + (ys[i] - ys[i - 1]) * (x - xs[i - 1]) / (xs[i] - xs[i - 1]);
        }
    }
    return ys[n - 1];
}

/* Vd in volts -> the AN0 reading the firmware turns back into that voltage: its Vd table
 * maps the ADC onto a 16383 scale that CI-V 15 15 reports as y * 241 / 16383 (measured: the
 * meters read 0.945 of a 255 scale), with 13 = 10 V and 241 = 16 V (CI-V reference, IC-7300
 * manual). */
static uint16_t tx_vd_adc(double v)
{
    static const double civ_v[] = { 0, 10, 16 }, civ[] = { 0, 13, 241 };
    static const double ys[] = { 0, 910, 16383 }, xs[] = { 0, 543, 869 };
    double y = tx_interp(civ_v, civ, 3, v) * 16383 / 241;

    return lrint(tx_interp(ys, xs, 3, y));
}

/* Compression in dB -> the C2 byte the CPU maps through its COMP table (0x20199bc0: 0, 50,
 * 100, 150, 200, 255 -> 0, 2093, 4550, 8828, 12105, 14253), CI-V 15 14 giving 130 = 15 dB and
 * 241 = 30 dB. */
static uint8_t tx_comp_byte(double db)
{
    static const double dbs[] = { 0, 15, 30 }, civ[] = { 0, 130, 241 };
    static const double ys[] = { 0, 2093, 4550, 8828, 12105, 14253 };
    static const double xs[] = { 0, 50, 100, 150, 200, 255 };
    double y = tx_interp(dbs, civ, 3, db) * 16383 / 241;

    return lrint(tx_interp(ys, xs, 6, y));
}

static void tx_set_adc(Transmitter *t, int ch, double v)
{
    uint16_t r = lrint(MIN(MAX(v, 0), 1023));
    char name[4] = { 'c', 'h', '0' + ch, 0 };

    if (t->adc && (!t->adc_set[ch] || t->adc_last[ch] != r)) {
        object_property_set_uint(t->adc, name, r, &error_abort);
        t->adc_last[ch] = r;
        t->adc_set[ch] = true;
    }
}

/* The PA unit, every TX_METER_FRAMES: power, current, voltage, temperature, and the ADC. */
static void tx_meters(IC7300DspState *s, bool on)
{
    Transmitter *t = &s->tx;
    FakeDsp *d = &s->dsp;
    const double dt = TX_METER_FRAMES / SSIF_FRAME_HZ;
    double gamma = (t->swr - 1) / (t->swr + 1);
    double target = 0, forl, pdiss;

    if (on) {
        /* the drive into the PA: carrier modes key it fully, SSB follows the voice peaks
         * after ALC, AM carries a quarter of the power as carrier (25 W max on the radio) */
        double full = (d->rx_freq_hz > 60000000 ? 50.0 : 100.0);
        double pocv = s->bus ? ic7300_bus_dac(s->bus, IC7300_DAC_POCV) / 255.0 : 1;

        full *= pocv * pocv;
        if (s->bus && (ic7300_bus_latch(s->bus, IC7300_MSTB1) & IC7300_MSTB1_NASBS) &&
            pocv == 0) {
            target = TX_TUNE_W;
        } else if (d->mode == 0 || d->mode == 1) {
            target = full * MIN(t->drive_env / 0.5, 1.0) * MIN(t->drive_env / 0.5, 1.0);
        } else if (d->mode == 0x0a) {
            target = full / 4;
        } else {
            target = full * t->key_env;
        }
        /* reflected power never leaves the PA: what the meter calls Po is forward */
    }
    /* fast up, slower down: the PA and its detector follow the envelope; the firmware's
     * own peak hold does the rest */
    t->po_w += (target - t->po_w) * (target > t->po_w ? 0.5 : 0.05);
    /* what comes back: through the tuner unit to the antenna (tuner.c), which also updates
     * the tuner's own detectors from this forward power */
    if (s->tuner) {
        gamma = ic7300_tuner_rf(s->tuner, MAX((double)d->rx_freq_hz - 36000, 0),
                               on ? t->po_w : 0);
        t->swr = gamma < 0.98 ? (1 + gamma) / (1 - gamma) : 99;
    }
    t->id_a = on ? 1.0 + t->po_w * 0.17 : 0;         /* 100 W: about 18 A */
    t->vd_v = 13.8 - 0.02 * t->id_a;                  /* the supply lead's drop */
    /* heat: what the PA doesn't turn into forward power, plus what comes back from a bad
     * antenna; a minutes-long time constant towards ambient + 0.3 C/W */
    pdiss = on ? t->vd_v * t->id_a - t->po_w * (1 - gamma * gamma) : 0;
    t->temp_c += (25 + 0.3 * pdiss - t->temp_c) * dt / 180;

    forl = 800 * sqrt(MAX(t->po_w, 0) / 100);
    tx_set_adc(t, 0, tx_vd_adc(t->vd_v));
    tx_set_adc(t, 1, t->id_a * 30);
    tx_set_adc(t, 2, 130 + 6 * (t->temp_c - 25));
    tx_set_adc(t, 3, forl);
    tx_set_adc(t, 4, forl * gamma);
    tx_set_adc(t, 5, on ? 100 + 500 * t->alc : 0);
    fake_dsp_set_comp(d, on ? tx_comp_byte(t->comp_db) : 0);
}

static void tx_out_flush(TxPcmOut *o)
{
    int n = qemu_chr_fe_write(&o->chr, o->q, o->qlen);

    if (n > 0) {
        memmove(o->q, o->q + n, o->qlen - n);
        o->qlen -= n;
    }
}

/* One 96 kHz frame into the TX audio stream (decimated 2:1 as the speaker's). */
static void tx_out_frame(TxPcmOut *o, double x)
{
    double y = 0;
    int16_t v;

    o->hist[o->pos] = o->hist[o->pos + SPK_FIR_TAPS] = x;
    o->pos = (o->pos + 1) % SPK_FIR_TAPS;
    o->odd = !o->odd;
    if (o->odd) {
        return;
    }
    for (int i = 0; i < SPK_FIR_TAPS; i++) {
        y += spk_fir[i] * o->hist[o->pos + i];
    }
    o->samples++;
    /* the same retry as the speaker's (see "A reader that stops reading" there): without it a
     * reader that paused once never heard txaudio or usbaf again */
    if (o->qlen + 2 > TX_OUT_QUEUE_BYTES && o->dropped % (TX_OUT_WRITE_BYTES / 2) == 0) {
        tx_out_flush(o);
    }
    if (o->qlen + 2 > TX_OUT_QUEUE_BYTES) {
        o->dropped++;
        return;
    }
    v = lrint(MIN(MAX(y, -1.0), 32767.0 / 32768) * 32768);
    o->q[o->qlen++] = v;
    o->q[o->qlen++] = (uint16_t)v >> 8;
    if (o->qlen >= TX_OUT_WRITE_BYTES) {
        tx_out_flush(o);
    }
}

/* The next microphone sample from the chardev, at the link rate (linear 2x upsampling). */
static double tx_mic_sample(Transmitter *t)
{
    t->mic_odd = !t->mic_odd;
    if (t->mic_odd) {
        t->mic_prev = t->mic_next;
        if (t->mic_n) {
            t->mic_next = t->mic[t->mic_rd] / 32768.0;
            t->mic_rd = (t->mic_rd + 1) % TX_MIC_FIFO;
            t->mic_n--;
            t->mic_samples++;
        } else {
            if (t->mic_open) {
                t->mic_underruns++;
            }
            t->mic_next = 0;
        }
        return t->mic_prev;
    }
    return (t->mic_prev + t->mic_next) / 2;
}

/*
 * One link frame of the transmitter, called as the CPU's DMA reads the mic slot (DX_REC R).
 * mic is that slot's content before MIC gain. The speech chain runs only while transmitting
 * or while someone listens to txaudio; the meters always (they are cheap, once a ms), so the
 * PA cools down and Vd reads right in receive too.
 */
static void tx_frame(IC7300DspState *s, double mic)
{
    Transmitter *t = &s->tx;
    FakeDsp *d = &s->dsp;
    bool on = fake_dsp_transmitting(d);
    double dr = 0, y = 0;

    if (t->draf_n) {
        dr = t->draf[t->draf_rd];
        t->draf_rd = (t->draf_rd + 1) % TX_DRAF_FIFO;
        t->draf_n--;
    }
    t->draf_quiet = dr != 0 ? 0 : MIN(t->draf_quiet + 1, 1u << 30);

    if (on || t->out.open) {
        unsigned comp = (d->p[0x40] >> 16) & 0xf;
        double m = mic * tx_mic_gain(d), a, g;

        /* voice band */
        m = spk_biquad(&t->hpf, m);
        m = spk_biquad(&t->lpf[1], spk_biquad(&t->lpf[0], m));
        /* speech compressor: a peak follower (1 ms attack, 150 ms release) and up to
         * 2 dB of extra gain per COMP step on the quiet parts, which is what the COMP meter
         * reads; levels as the IC-7300's 0..10 */
        a = fabs(m);
        t->comp_env += (a - t->comp_env) * (a > t->comp_env ? 0.01 : 0.00007);
        g = 1;
        if (comp) {
            g = MIN(pow(10, 2.0 * comp / 20), 0.5 / MAX(t->comp_env, 1e-4));
            g = MAX(g, 1);
        }
        t->comp_gain = g;
        m *= g;
        /* DR_AF R (voice memory): 8 kHz zero-stuffed like DR_AF L, so the same low-pass and
         * x6; MOD level 0x4b byte 1 when the firmware has set it */
        dr *= 6;
        for (int i = 0; i < SPK_DRAF_STAGES; i++) {
            dr = spk_biquad(&t->draf_lpf[i], dr);
        }
        if (t->draf_quiet < SSIF_FRAME_HZ / 20) {
            unsigned mod = (d->p[0x4b] >> 8) & 0xff;

            m = dr * (mod ? mod / 255.0 : 1.0);
        }
        /* ALC: holds the drive to 0.5 of full scale */
        a = fabs(m);
        t->alc_env += (a - t->alc_env) * (a > t->alc_env ? 0.01 : 0.0001);
        if (t->alc_env > 0.5) {
            m *= 0.5 / t->alc_env;
        }
        t->drive_env += (fabs(m) - t->drive_env) * (fabs(m) > t->drive_env ? 0.01 : 0.0002);
        if (on && tx_voice_mode(d->mode)) {
            y = m;
        }
    }
    /* FM and RTTY put out a constant carrier, CW one keyed by 0x00 bit 16 (the RF key; bit
     * 21 is the keyer's element, which also runs with break-in off), with a ~5 ms edge.
     * SSB and AM are drive-led. */
    {
        bool cw = d->mode == 2 || d->mode == 3;
        bool keyed = on && (cw ? (d->p[0x00] & 0x00010000) != 0 :
                            d->mode != 0 && d->mode != 1 && d->mode != 0x0a);

        t->key_env += ((keyed ? 1.0 : 0.0) - t->key_env) * 0.002;
        if (on && cw) {
            /* the keyed carrier, heard as a tone at the CW pitch */
            t->tone_phase += 2 * M_PI * dsp_cw_pitch(d) / SSIF_FRAME_HZ;
            y = 0.5 * t->key_env * sin(t->tone_phase);
        } else if (on && (d->mode == 4 || d->mode == 5)) {
            /* RTTY: 0x00 bit 15 is the space bit the CPU's own 45.45 Bd engine clocks out
             * (traced 2026-11-22); as AFSK at 2125 Hz mark, 170 Hz shift, phase-continuous.
             * Not swapped for RTTY-R: the CPU's bit engine seems to apply the polarity
             * itself (0x2039077e bit 1), which is unconfirmed. */
            bool space = d->p[0x00] & 0x00008000;

            t->tone_phase += 2 * M_PI * (space ? 2295 : 2125) / SSIF_FRAME_HZ;
            y = 0.5 * sin(t->tone_phase);
        }
        if (t->tone_phase > 2 * M_PI) {
            t->tone_phase -= 2 * M_PI;
        }
    }

    if (t->out.open) {
        tx_out_frame(&t->out, y);
    }
    if (++t->meter_div >= TX_METER_FRAMES) {
        t->meter_div = 0;
        /* ALC meter: how hard the speech pushes against the ALC (0.25 of full scale starts
         * it, 1.0 fills it); the COMP meter: the compressor's gain, while there is speech */
        t->alc = on ? MIN(MAX((t->alc_env - 0.25) / 0.75, 0), 1) : 0;
        t->comp_db = t->comp_env > 0.01 ? 20 * log10(t->comp_gain) : 0;
        tx_meters(s, on);
    }
}

static int tx_mic_can_receive(void *opaque)
{
    Transmitter *t = &IC7300_DSP(opaque)->tx;

    return (TX_MIC_FIFO - t->mic_n) * 2 - t->mic_have_half;
}

/* Mic bytes in. The FIFO's free space is all can_receive offers, so a sender faster than the
 * emulated clock is held back by the socket rather than losing audio. */
static void tx_mic_receive(void *opaque, const uint8_t *buf, int size)
{
    Transmitter *t = &IC7300_DSP(opaque)->tx;

    for (int i = 0; i < size; i++) {
        if (!t->mic_have_half) {
            t->mic_half_byte = buf[i];
            t->mic_have_half = true;
            continue;
        }
        t->mic_have_half = false;
        if (t->mic_n < TX_MIC_FIFO) {
            t->mic[(t->mic_rd + t->mic_n++) % TX_MIC_FIFO] =
                (int16_t)(t->mic_half_byte | buf[i] << 8);
        }
    }
}

static void tx_mic_event(void *opaque, QEMUChrEvent event)
{
    Transmitter *t = &IC7300_DSP(opaque)->tx;

    if (event == CHR_EVENT_OPENED) {
        t->mic_open = true;
        rza1h_debug("ssif", "mic: source connected");
    } else if (event == CHR_EVENT_CLOSED) {
        t->mic_open = false;
        t->mic_n = 0;
        t->mic_have_half = false;
        rza1h_debug("ssif", "mic: source gone (%" PRIu64 " samples, %" PRIu64 " underruns)",
                    t->mic_samples, t->mic_underruns);
    }
}

static void pcm_out_event(TxPcmOut *o, QEMUChrEvent event)
{
    if (event == CHR_EVENT_OPENED) {
        memset(o->hist, 0, sizeof(o->hist));
        o->pos = 0;
        o->odd = false;
        o->qlen = 0;
        o->open = true;
    } else if (event == CHR_EVENT_CLOSED) {
        o->open = false;
    }
}

static void tx_out_event(void *opaque, QEMUChrEvent event)
{
    pcm_out_event(&IC7300_DSP(opaque)->tx.out, event);
}

/*
 * The USB codec's receive audio (2026-11-23): what the radio's PCM2901 hands a program on the
 * USB port, as s16le mono 48 kHz on the "usbaf" chardev. Until now usb_link.py gave programs
 * the speaker, after AF gain and with the key beeps in it. The radio's USB audio is not that:
 * the manual sets it with its own ACC/USB AF Output Level, with ACC/USB AF SQL (default OFF,
 * open) and ACC/USB AF Beep/Speech Output (default OFF), so it is taken before AF gain, the
 * squelch and the beeps. zarthur's captures on a real IC-7300 (ic-7300_firmware, research/
 * native-receive-target-capture.md and native-receive-v2-target-capture.md, 1.42 at 7.074
 * MHz USB-D) show the DSP's receive stream to the CPU (SSIF0, DX_REC L here) the same way:
 * non-zero with AF at minimum. So this is that stream: the af source as DX_REC L carries
 * it, decimated 2:1 as the speaker is, and silent while transmitting.
 * Not known: how ACC/USB AF Output Level scales it (the 50 % default is taken as unity here)
 * and what the codec carries during a transmission (silence here). Where the codec's
 * samples really come from on the board (the DSP's own I2S output through the FPGA, most
 * likely) isn't traced either; only the level behaviour is the manual's and the captures'.
 */
static void usbaf_frame(IC7300DspState *s, double af)
{
    tx_out_frame(&s->usbaf, fake_dsp_transmitting(&s->dsp) ? 0 : af);
}

static void usbaf_event(void *opaque, QEMUChrEvent event)
{
    pcm_out_event(&IC7300_DSP(opaque)->usbaf, event);
}

/* The transmitter's part of the device reset: filters and envelopes, not the antenna or the
 * PA temperature (a reset doesn't cool the heatsink). */
static void tx_reset(Transmitter *t)
{
    spk_lpf_init(t->draf_lpf, SPK_DRAF_STAGES, 3600);
    spk_lpf_init(t->lpf, 2, 2700);
    /* 2nd-order Butterworth high-pass at 300 Hz */
    {
        double k = tan(M_PI * 300 / SSIF_FRAME_HZ), q = M_SQRT1_2, n = 1 / (1 + k / q + k * k);

        t->hpf = (SpkBiquad) {
            .b0 = n, .b1 = -2 * n, .b2 = n,
            .a1 = 2 * (k * k - 1) * n, .a2 = (1 - k / q + k * k) * n,
        };
    }
    t->draf_rd = t->draf_n = 0;
    t->draf_quiet = 1u << 30;
    t->comp_env = t->alc_env = t->drive_env = t->comp_db = t->key_env = 0;
    t->comp_gain = 1;
    t->po_w = t->id_a = t->alc = 0;
    t->vd_v = 13.8;
    t->meter_div = 0;
    memset(t->adc_set, 0, sizeof(t->adc_set));
}

/* Next 24-bit left-justified word for this channel's RX slot (the SSIF peer hook). */
static uint32_t ssif_rx_word(Object *peer, int n, int slot)
{
    IC7300DspState *s = IC7300_DSP(peer);
    SsifChannel *c = &s->ch[n];
    SsifSource *src = &s->src[n * 2 + slot];
    SsifTone *t = &src->tone;
    bool active = false;
    double x = 0;

    /* A live receiver is what the radio hears: it takes af, and fmt unless fmt was given a
     * file of its own. Its audio has its own noise, so none is added. */
    if (s->rfa.live && (src == &s->src[0] || (src == &s->src[2] && s->fmt_follows_file))) {
        x = rfa_sample(&s->rfa, src == &s->src[2]);
    } else if (src->file) {
        x = ssif_file_sample(src);
        active = true;
    } else if (t->level > 0) {
        x = t->level * sin(t->phase);
        t->phase += 2 * M_PI * t->hz / SSIF_FRAME_HZ;
        if (t->phase > 2 * M_PI) {
            t->phase -= 2 * M_PI;
        }
        active = true;
    }
    if (active) {
        c->rng = c->rng * 1103515245u + 12345u;
        x += c->noise * (((c->rng >> 8) & 0xffff) / 32768.0 - 1.0);
    }
    src->frames++;
    if (src == &s->src[1]) {
        /* the mic slot: the chardev's audio joins the tone/file, the transmitter takes it,
         * and the CPU gets it after MIC gain (see "The transmitter") */
        x += tx_mic_sample(&s->tx);
        tx_frame(s, x);
        x *= tx_mic_gain(&s->dsp);
    }
    x = MIN(MAX(x, -0.999999), 0.999999);
    if (src == &s->src[2]) {
        ssif_fsk_sample(s, x);
    } else if (src == &s->src[0]) {
        /* the announcer runs whether or not anyone listens: the CPU paces its phrases by
         * the DSP's "speaking" flag */
        double voice = voice_frame(&s->voice, &s->dsp);

        if (s->spk.open) {
            spk_frame(s, x, voice);
        }
        if (s->usbaf.open) {
            usbaf_frame(s, x);
        }
    }
    return (uint32_t)(int32_t)(x * 2147483392.0) & 0xffffff00u;
}

/* A word from the CPU (the SSIF peer hook): logged as levels, see the file comment. */
static void ssif_tx_word(Object *peer, int n, int slot, uint32_t w)
{
    IC7300DspState *s = IC7300_DSP(peer);
    SsifChannel *c = &s->ch[n];
    int32_t v = abs((int32_t)w >> 16);
    uint64_t now = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);

    /*
     * Which word is which (2026-11-23, the SDK's transmit path): the firmware's DMA buffer
     * holds each frame as {ring A, ring B} -- ring A (0x203fbcc0) is the speaker's playback,
     * ring B (0x203fbd5e) the voice memory to the transmitter (ssif0_tx_pump_dr_af
     * 0x20060778) -- but the bring-up (0x2006003c) writes one 0 to SSIFTDR straight after
     * TEN, before the DMA starts. ssif.c counts slots from TEN, so that word takes slot 0 and
     * every DMA word lands one slot later: ring A on slot 1, ring B on slot 0. Until this
     * was swapped the voice memory went to the speaker and the transmitter heard silence
     * (seen with CI-V 28 00 01: keyed, Po 0 W, ring B full of the file's tone). The radio
     * works, so its DSP takes ring B to the modulator whatever it calls the slot; this
     * follows the firmware's buffer, not a wire-level claim about L and R.
     */
    if (n == 0 && slot == 1 && s->spk.open && s->spk.draf_n < SPK_DRAF_FIFO) {
        Speaker *k = &s->spk;

        k->draf[(k->draf_rd + k->draf_n++) % SPK_DRAF_FIFO] = (int32_t)w / 2147483648.0;
    }
    if (n == 0 && slot == 0 && s->tx.draf_n < TX_DRAF_FIFO) {
        Transmitter *t = &s->tx;

        t->draf[(t->draf_rd + t->draf_n++) % TX_DRAF_FIFO] = (int32_t)w / 2147483648.0;
    }
    c->tx_peak[slot] = MAX(c->tx_peak[slot], v);
    c->tx_words++;
    if (!c->tx_seen) {
        c->tx_seen = true;
        rza1h_debug("ssif", "SSIF%d TX: first word from the CPU (%08x)", n, w);
    }
    if (now >= c->tx_log_at) {
        if (c->tx_peak[0] || c->tx_peak[1]) {
            rza1h_debug("ssif", "SSIF%d TX (%s) last 1 s: peak L %d R %d (of 32767), %" PRIu64
                        " words", n, n ? "DR_RSV" : "DR_AF", c->tx_peak[0], c->tx_peak[1],
                        c->tx_words);
        }
        c->tx_peak[0] = c->tx_peak[1] = 0;
        c->tx_words = 0;
        c->tx_log_at = now + NANOSECONDS_PER_SECOND;
    }
}

/* The audio side's part of the device reset. */
static void ic7300_dsp_audio_reset(IC7300DspState *s)
{
    memset(s->ch, 0, sizeof(s->ch));
    for (int n = 0; n < SSIF_CHANNELS; n++) {
        s->ch[n].rng = 0x7300 + n;
        s->ch[n].noise = 0.01;
    }
    if (getenv("RZA1H_AF_NOISE")) {
        s->ch[0].noise = s->ch[1].noise = atof(getenv("RZA1H_AF_NOISE"));
    }
    ssif_fsk_init(&s->fsk);
    tx_reset(&s->tx);
    /* The PA's sense lines read their receive levels from power-on, before the firmware's
     * first look: with the ADC's mid-scale default, AN4 (REFL) at 512 makes the firmware latch
     * a reflected-power fault at boot (0x2039071e bit 7, REFL >= 0xd9 in RX), and the main
     * screen's TX box stays drawn dotted (inhibited) until the first PTT redraws it. */
    tx_meters(s, false);
    /* Rewind the sources; their tone and file settings survive the reset. */
    for (int i = 0; i < SSIF_SOURCES; i++) {
        SsifSource *src = &s->src[i];

        if (src->file) {
            src->file->start -= MIN(src->file->start, src->frames);
            src->file->started = src->file->done = false;
        }
        src->frames = 0;
        src->tone.phase = 0;
    }
    rza1h_debug("ssif", "reset: DX_REC L %.0f Hz @%.2f, R %.0f Hz @%.2f; DX_FMT L %.0f Hz @%.2f",
                s->src[0].tone.hz, s->src[0].tone.level, s->src[1].tone.hz,
                s->src[1].tone.level, s->src[2].tone.hz, s->src[2].tone.level);
}

/* QOM properties: <source>-tone, <source>-file (read/write), <source>-status (read-only). The
 * opaque is the SsifSource; its index finds the device, so fmt can follow af. */
static IC7300DspState *ssif_of(Object *obj)
{
    return IC7300_DSP(obj);
}

static char *ssif_get_tone(Object *obj, Error **errp, SsifSource *src)
{
    return g_strdup(src->tone_spec);
}

static char *ssif_get_file(Object *obj, Error **errp, SsifSource *src)
{
    return g_strdup(src->file ? src->file->spec : "none");
}

static char *ssif_get_status(Object *obj, Error **errp, SsifSource *src)
{
    SsifFile *f = src->file;

    if (!f) {
        return g_strdup(src->tone.level > 0 ? "tone" : "off");
    }
    if (f->done) {
        return g_strdup("done");
    }
    if (src->frames < f->start) {
        return g_strdup_printf("waiting %.1f s", (f->start - src->frames) / SSIF_FRAME_HZ);
    }
    return g_strdup_printf("playing %.1f/%.1f s%s",
                           (src->frames - f->start) / SSIF_FRAME_HZ, (double)f->n / f->rate,
                           f->loop ? " (looped)" : "");
}

#define SSIF_PROP_ACCESSORS(i)                                                               \
    static char *ssif_get_tone_##i(Object *o, Error **e)                                     \
    { return ssif_get_tone(o, e, &ssif_of(o)->src[i]); }                                     \
    static char *ssif_get_file_##i(Object *o, Error **e)                                     \
    { return ssif_get_file(o, e, &ssif_of(o)->src[i]); }                                     \
    static char *ssif_get_status_##i(Object *o, Error **e)                                   \
    { return ssif_get_status(o, e, &ssif_of(o)->src[i]); }                                   \
    static void ssif_set_tone_##i(Object *o, const char *v, Error **e)                       \
    {                                                                                        \
        IC7300DspState *s = ssif_of(o);                                                      \
        ssif_set_tone(&s->src[i], v);                                                        \
        if (i == 0 && s->fmt_follows_tone) {                                                 \
            ssif_set_tone(&s->src[2], v);                                                    \
        } else if (i == 2) {                                                                 \
            s->fmt_follows_tone = false;                                                     \
        }                                                                                    \
    }                                                                                        \
    static void ssif_set_file_##i(Object *o, const char *v, Error **e)                       \
    {                                                                                        \
        IC7300DspState *s = ssif_of(o);                                                      \
        if (ssif_set_file(&s->src[i], v, e)) {                                               \
            if (i == 0 && s->fmt_follows_file) {                                             \
                ssif_set_file(&s->src[2], v, &error_abort);                                  \
            } else if (i == 2) {                                                             \
                s->fmt_follows_file = false;                                                 \
            }                                                                                \
        }                                                                                    \
    }
SSIF_PROP_ACCESSORS(0)
SSIF_PROP_ACCESSORS(1)
SSIF_PROP_ACCESSORS(2)
SSIF_PROP_ACCESSORS(3)

static void ssif_add_props(Object *obj, int i, char *(*gt)(Object *, Error **),
                           void (*st)(Object *, const char *, Error **),
                           char *(*gf)(Object *, Error **),
                           void (*sf)(Object *, const char *, Error **),
                           char *(*gs)(Object *, Error **))
{
    g_autofree char *tone = g_strdup_printf("%s-tone", ssif_source_names[i]);
    g_autofree char *file = g_strdup_printf("%s-file", ssif_source_names[i]);
    g_autofree char *status = g_strdup_printf("%s-status", ssif_source_names[i]);

    object_property_add_str(obj, tone, gt, st);
    object_property_add_str(obj, file, gf, sf);
    object_property_add_str(obj, status, gs, NULL);
}

/* Env settings are read once, at realize: a device reset must not undo a runtime qom-set. */
static bool ic7300_dsp_audio_realize(DeviceState *dev, Error **errp)
{
    static const char *const tone_env[SSIF_SOURCES] = {
        "RZA1H_AF_TONE", "RZA1H_MIC_TONE", "RZA1H_FMT_TONE", "RZA1H_FMT_R_TONE" };
    static const char *const file_env[SSIF_SOURCES] = {
        "RZA1H_AF_FILE", "RZA1H_MIC_FILE", "RZA1H_FMT_FILE", "RZA1H_FMT_R_FILE" };
    IC7300DspState *s = IC7300_DSP(dev);
    const char *af_tone = getenv(tone_env[0]) ? getenv(tone_env[0]) : "1000:0.25";

    s->fmt_follows_tone = !getenv(tone_env[2]);
    s->fmt_follows_file = !getenv(file_env[2]);
    for (int i = 0; i < SSIF_SOURCES; i++) {
        const char *tone = getenv(tone_env[i]);
        const char *file = getenv(file_env[i]);

        if (i == 0 || (i == 2 && s->fmt_follows_tone)) {
            tone = af_tone;
        }
        if (i == 2 && s->fmt_follows_file) {
            file = getenv(file_env[0]);
        }
        ssif_set_tone(&s->src[i], tone);
        if (file && !ssif_set_file(&s->src[i], file, errp)) {
            error_prepend(errp, "%s: ", file_env[i]);
            return false;
        }
    }
    return true;
}

/* The SCIF peer hook: every byte the CPU writes to SCIF5's FTDR. Assembles the
 * real 4-byte command scif5_bitrev_transmit_word sends, in transmit
 * order, so rza1h_scif5_dsp_ack can answer based on what was
 * actually asked instead of firing one fixed canned class always.
 * See that function's own comment for the byte-order derivation. */
static void ic7300_dsp_tx(Object *peer, uint8_t byte)
{
    IC7300DspState *s = IC7300_DSP(peer);

    if (s->scif5_cmd_pos >= 0 && s->scif5_cmd_pos < 4) {
        s->scif5_cmd_buf[s->scif5_cmd_pos++] = byte;
    } else {
        s->scif5_cmd_pos = 0;
        s->scif5_cmd_buf[s->scif5_cmd_pos++] = byte;
    }
    /* every complete word goes to the DSP model -- including the fire-and-forget ring
     * bursts (param sync, frequency), which never get a reply here */
    if (s->scif5_cmd_pos == 4) {
        uint32_t raw_le = s->scif5_cmd_buf[0] | (s->scif5_cmd_buf[1] << 8) |
                          (s->scif5_cmd_buf[2] << 16) |
                          ((uint32_t)s->scif5_cmd_buf[3] << 24);
        uint32_t w = rza1h_rbit32(raw_le);

        if ((w >> 24) == 0xe0) {
            /* an identity query: answer as the DSP and FPGA this release came with. Raw mode
             * reads no guest RAM, so there is no release to look up: the tags stay
             * fake_dsp.c's own, what the DSP's flash holds after 1.14-1.42's updates. */
            if (!s->raw) {
                const IC7300FwProfile *fw = ic7300_fw_profile(s->as, NULL);

                s->dsp.version_tag[0] = fw->dsp_tag;
                s->dsp.version_tag[1] = fw->fpga_tag;
            }
            if (s->version_tag_buf[0][0]) {
                s->dsp.version_tag[0] = s->version_tag_buf[0];
                s->dsp.version_tag[1] = s->version_tag_buf[1];
            }
        }
        fake_dsp_command(&s->dsp, w);
    }
}

static void ic7300_dsp_reset(DeviceState *dev)
{
    IC7300DspState *s = IC7300_DSP(dev);

    s->scif5_cmd_pos = 0;
    timer_del(s->raw_timer);
    s->raw_len = s->raw_pos = 0;
    /* the GPIO block resets every pin to an input, which reads high, without signalling */
    s->raw_dcsx = s->raw_dcsr = true;
    fake_dsp_reset(&s->dsp);
    fake_dsp_set_overflow(&s->dsp, s->adc_overflow);
    fake_dsp_set_vox(&s->dsp, s->vox_trip, s->anti_vox_trip);
    ptimer_transaction_begin(s->dsp_ack_timer);
    ptimer_stop(s->dsp_ack_timer);
    ptimer_transaction_commit(s->dsp_ack_timer);
    ic7300_dsp_audio_reset(s);
}

static void ic7300_dsp_realize(DeviceState *dev, Error **errp)
{
    IC7300DspState *s = IC7300_DSP(dev);

    if (s->version_tags) {
        if (strlen(s->version_tags) != 17 || s->version_tags[8] != ',') {
            error_setg(errp, "version-tags: want DSPTAG,FPGATAG, 8 characters each");
            return;
        }
        memcpy(s->version_tag_buf[0], s->version_tags, 8);
        memcpy(s->version_tag_buf[1], s->version_tags + 9, 8);
    }
    if (!ic7300_dsp_audio_realize(dev, errp)) {
        return;
    }
    if (getenv("RZA1H_SPEECH_FILE") &&
        !voice_set_file(&s->voice, getenv("RZA1H_SPEECH_FILE"), errp)) {
        return;
    }
    s->as = rza1h_bus_as(s->memory, &s->memory_as, "ic7300-dsp");
    if (qemu_chr_fe_backend_connected(&s->spk.chr)) {
        qemu_chr_fe_set_handlers(&s->spk.chr, spk_can_receive, spk_receive, spk_event, NULL,
                                 s, NULL, true);
    }
    /* the transmitter's mic in and audio out (-global ic7300-dsp.mic=ID / .txaudio=ID) */
    if (qemu_chr_fe_backend_connected(&s->tx.mic_chr)) {
        qemu_chr_fe_set_handlers(&s->tx.mic_chr, tx_mic_can_receive, tx_mic_receive,
                                 tx_mic_event, NULL, s, NULL, true);
    }
    if (qemu_chr_fe_backend_connected(&s->tx.out.chr)) {
        qemu_chr_fe_set_handlers(&s->tx.out.chr, spk_can_receive, spk_receive, tx_out_event,
                                 NULL, s, NULL, true);
    }
    /* the USB codec's receive audio (-global ic7300-dsp.usbaf=ID), see usbaf_frame */
    if (qemu_chr_fe_backend_connected(&s->usbaf.chr)) {
        qemu_chr_fe_set_handlers(&s->usbaf.chr, spk_can_receive, spk_receive, usbaf_event,
                                 NULL, s, NULL, true);
    }
    /* The PA unit's sense lines go to the SoC's ADC. Found by type rather than wired by the
     * machine: the IC-7300 has one ADC, and the DSP model is what knows the PA's state. */
    s->tx.adc = object_resolve_path_type("", TYPE_RZA1H_ADC, NULL);
    s->dsp_ack_timer = ptimer_init(rza1h_scif5_dsp_ack_timer_fire, s,
                                   PTIMER_POLICY_NO_IMMEDIATE_TRIGGER |
                                   PTIMER_POLICY_NO_IMMEDIATE_RELOAD);
    ptimer_transaction_begin(s->dsp_ack_timer);
    ptimer_set_freq(s->dsp_ack_timer, 1000000000);
    ptimer_transaction_commit(s->dsp_ack_timer);
    s->raw_timer = timer_new_ns(QEMU_CLOCK_VIRTUAL, ic7300_dsp_raw_byte, s);
}

static char *voice_get_file(Object *obj, Error **errp)
{
    return g_strdup(IC7300_DSP(obj)->voice.spec);
}

static void voice_set_file_prop(Object *obj, const char *v, Error **errp)
{
    voice_set_file(&IC7300_DSP(obj)->voice, v, errp);
}

static char *tx_get_swr(Object *obj, Error **errp)
{
    return g_strdup(IC7300_DSP(obj)->tx.swr_spec);
}

/* "antenna-swr": the antenna's SWR as the PA sees it, 1.0 (matched) up to 50 */
static void tx_set_swr(Object *obj, const char *v, Error **errp)
{
    Transmitter *t = &IC7300_DSP(obj)->tx;
    char *end;
    double swr = g_ascii_strtod(v, &end);

    if (end == v || *end || !(swr >= 1.0 && swr <= 50)) {
        error_setg(errp, "antenna-swr: a number from 1.0 to 50, not '%s'", v);
        return;
    }
    t->swr = swr;
    g_free(t->swr_spec);
    t->swr_spec = g_strdup(v);
    /* With a tuner unit the antenna is its "antenna-load"; this stays the simple control
     * it was (webpanel's /swr): a resistive antenna of that SWR on every band. */
    if (IC7300_DSP(obj)->tuner) {
        ic7300_tuner_set_swr(IC7300_DSP(obj)->tuner, swr);
    }
}

static char *tx_get_temp(Object *obj, Error **errp)
{
    return g_strdup_printf("%.1f", IC7300_DSP(obj)->tx.temp_c);
}

/* "pa-temp": the heatsink in degrees C; it then follows the PA's dissipation again */
static void tx_set_temp(Object *obj, const char *v, Error **errp)
{
    char *end;
    double c = g_ascii_strtod(v, &end);

    if (end == v || *end || !(c >= -20 && c <= 150)) {
        error_setg(errp, "pa-temp: degrees C from -20 to 150, not '%s'", v);
        return;
    }
    IC7300_DSP(obj)->tx.temp_c = c;
}

static char *tx_get_meters(Object *obj, Error **errp)
{
    IC7300DspState *s = IC7300_DSP(obj);
    Transmitter *t = &s->tx;

    return g_strdup_printf("tx=%d po=%.1fW swr=%.2f alc=%.2f comp=%.1fdB id=%.1fA vd=%.2fV "
                           "temp=%.1fC drive=%.3f", fake_dsp_transmitting(&s->dsp), t->po_w,
                           t->swr, t->alc, t->comp_db, t->id_a, t->vd_v, t->temp_c,
                           t->drive_env);
}

/*
 * "dsp-state": the receive settings the firmware has sent the DSP, decoded (fake_dsp.c's
 * fake_dsp_describe), as JSON for QMP. rf.c sends the same text to the live receiver's
 * bridge, whose IF DSP (tools/rf_dsp.py) applies them to the audio.
 */
void ic7300_dsp_describe(DeviceState *dev, char *buf, size_t n)
{
    fake_dsp_describe(&IC7300_DSP(dev)->dsp, buf, n);
}

static char *dsp_get_state(Object *obj, Error **errp)
{
    char kv[512];
    GString *j = g_string_new("{");
    g_auto(GStrv) parts = NULL;

    fake_dsp_describe(&IC7300_DSP(obj)->dsp, kv, sizeof(kv));
    parts = g_strsplit(kv, " ", -1);
    for (int i = 0; parts[i]; i++) {
        char *eq = strchr(parts[i], '=');
        char *end;

        if (!eq) {
            continue;
        }
        *eq = 0;
        strtod(eq + 1, &end);
        g_string_append_printf(j, "%s\"%s\": ", j->len > 1 ? ", " : "", parts[i]);
        if (*end || end == eq + 1) {
            g_string_append_printf(j, "\"%s\"", eq + 1);
        } else {
            g_string_append(j, eq + 1);
        }
    }
    g_string_append_c(j, '}');
    return g_string_free(j, false);
}

static bool dsp_get_overflow(Object *obj, Error **errp)
{
    return IC7300_DSP(obj)->adc_overflow;
}

static void dsp_set_overflow(Object *obj, bool v, Error **errp)
{
    IC7300DspState *s = IC7300_DSP(obj);

    s->adc_overflow = v;
    fake_dsp_set_overflow(&s->dsp, v);
}

static bool dsp_get_vox(Object *obj, Error **errp)
{
    return IC7300_DSP(obj)->vox_trip;
}

static void dsp_set_vox(Object *obj, bool v, Error **errp)
{
    IC7300DspState *s = IC7300_DSP(obj);

    s->vox_trip = v;
    fake_dsp_set_vox(&s->dsp, s->vox_trip, s->anti_vox_trip);
}

static bool dsp_get_anti_vox(Object *obj, Error **errp)
{
    return IC7300_DSP(obj)->anti_vox_trip;
}

static void dsp_set_anti_vox(Object *obj, bool v, Error **errp)
{
    IC7300DspState *s = IC7300_DSP(obj);

    s->anti_vox_trip = v;
    fake_dsp_set_vox(&s->dsp, s->vox_trip, s->anti_vox_trip);
}

static void ic7300_dsp_init(Object *obj)
{
    IC7300DspState *s = IC7300_DSP(obj);

    memory_region_init_io(&s->iomem_dsp_retry, obj, &rza1h_scif5_dsp_retry_arm_ops, s,
                          TYPE_IC7300_DSP ".dsp-retry-arm", 4);
    sysbus_init_mmio(SYS_BUS_DEVICE(obj), &s->iomem_dsp_retry);

    for (int i = 0; i < SSIF_SOURCES; i++) {
        s->src[i].name = ssif_source_names[i];
    }
    qdev_init_gpio_out_named(DEVICE(obj), &s->rtd, "rtd", 1);
    /* McASP1's frame syncs, P8_12 and P8_13 (raw mode, see "Raw answer mode") */
    qdev_init_gpio_in_named(DEVICE(obj), ic7300_dsp_raw_dcsx, "dcsx", 1);
    qdev_init_gpio_in_named(DEVICE(obj), ic7300_dsp_raw_dcsr, "dcsr", 1);
    /* raw mode: answers framed, and answers a new frame cut short */
    object_property_add_uint64_ptr(obj, "raw-answers", &s->raw_frames, OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "raw-answers-cut", &s->raw_cut, OBJ_PROP_FLAG_READ);
    /* RTTY demodulator activity: RTD level changes since reset (read-only) */
    object_property_add_uint64_ptr(obj, "rtd-edges", &s->fsk.edges, OBJ_PROP_FLAG_READ);
    /* speaker output: 48 kHz samples made, and dropped because the socket was full */
    object_property_add_uint64_ptr(obj, "audio-samples", &s->spk.samples, OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "audio-dropped", &s->spk.dropped, OBJ_PROP_FLAG_READ);
    /* live receiver audio (rf.c): re-buffers after running dry, and catch-up jumps */
    object_property_add_uint64_ptr(obj, "rf-underruns", &s->rfa.underruns, OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "rf-jumps", &s->rfa.jumps, OBJ_PROP_FLAG_READ);
    ssif_add_props(obj, 0, ssif_get_tone_0, ssif_set_tone_0, ssif_get_file_0, ssif_set_file_0,
                   ssif_get_status_0);
    ssif_add_props(obj, 1, ssif_get_tone_1, ssif_set_tone_1, ssif_get_file_1, ssif_set_file_1,
                   ssif_get_status_1);
    ssif_add_props(obj, 2, ssif_get_tone_2, ssif_set_tone_2, ssif_get_file_2, ssif_set_file_2,
                   ssif_get_status_2);
    ssif_add_props(obj, 3, ssif_get_tone_3, ssif_set_tone_3, ssif_get_file_3, ssif_set_file_3,
                   ssif_get_status_3);
    /* the transmitter: the antenna's SWR and the PA temperature (both settable, e.g. to see
     * the SWR meter and the protection work), a one-line meter summary, and the mic/txaudio
     * stream counters */
    s->tx.swr = 1.2;
    s->tx.swr_spec = g_strdup("1.2");
    s->tx.temp_c = 25;
    object_property_add_str(obj, "antenna-swr", tx_get_swr, tx_set_swr);
    object_property_add_str(obj, "pa-temp", tx_get_temp, tx_set_temp);
    object_property_add_str(obj, "tx-meters", tx_get_meters, NULL);
    object_property_add_str(obj, "dsp-state", dsp_get_state, NULL);
    object_property_add_bool(obj, "adc-overflow", dsp_get_overflow, dsp_set_overflow);
    object_property_add_bool(obj, "vox-trip", dsp_get_vox, dsp_set_vox);
    object_property_add_bool(obj, "anti-vox-trip", dsp_get_anti_vox, dsp_set_anti_vox);
    /* the voice announcer's clips (see "The voice announcer"), and phrases spoken so far */
    s->voice.spec = g_strdup("none");
    object_property_add_str(obj, "speech-file", voice_get_file, voice_set_file_prop);
    object_property_add_uint64_ptr(obj, "speech-phrases", &s->voice.phrases,
                                   OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "mic-samples", &s->tx.mic_samples, OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "mic-underruns", &s->tx.mic_underruns,
                                   OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "txaudio-samples", &s->tx.out.samples,
                                   OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "txaudio-dropped", &s->tx.out.dropped,
                                   OBJ_PROP_FLAG_READ);
}

static const Property ic7300_dsp_properties[] = {
    DEFINE_PROP_LINK("scif", IC7300DspState, scif, TYPE_DEVICE, DeviceState *),
    DEFINE_PROP_LINK("memory", IC7300DspState, memory, TYPE_MEMORY_REGION, MemoryRegion *),
    /* the speaker output (see "The speaker"); the machine's audio-chardev sets it */
    DEFINE_PROP_CHR("audio", IC7300DspState, spk.chr),
    /* the transmitter's microphone in and audio out (see "The transmitter") */
    DEFINE_PROP_CHR("mic", IC7300DspState, tx.mic_chr),
    DEFINE_PROP_CHR("txaudio", IC7300DspState, tx.out.chr),
    /* the USB codec's receive audio, before AF gain (see usbaf_frame) */
    DEFINE_PROP_CHR("usbaf", IC7300DspState, usbaf.chr),
    DEFINE_PROP_STRING("version-tags", IC7300DspState, version_tags),
    /* the machine's dsp-raw, see "Raw answer mode" */
    DEFINE_PROP_BOOL("raw", IC7300DspState, raw, false),
};

static void ic7300_dsp_class_init(ObjectClass *oc, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(oc);
    RZA1HScifPeerClass *pc = RZA1H_SCIF_PEER_CLASS(oc);
    RZA1HSsifPeerClass *ac = RZA1H_SSIF_PEER_CLASS(oc);

    dc->realize = ic7300_dsp_realize;
    device_class_set_legacy_reset(dc, ic7300_dsp_reset);
    device_class_set_props(dc, ic7300_dsp_properties);
    pc->tx = ic7300_dsp_tx;
    ac->rx_word = ssif_rx_word;
    ac->tx_word = ssif_tx_word;
    ssif_build_kernel();
    spk_build_fir();
}

static const TypeInfo ic7300_dsp_info = {
    .name          = TYPE_IC7300_DSP,
    .parent        = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(IC7300DspState),
    .instance_init = ic7300_dsp_init,
    .class_init    = ic7300_dsp_class_init,
    .interfaces    = (const InterfaceInfo[]) {
        { TYPE_RZA1H_SCIF_PEER },
        { TYPE_RZA1H_SSIF_PEER },
        { }
    },
};

static void ic7300_dsp_register_types(void)
{
    type_register_static(&ic7300_dsp_info);
}

type_init(ic7300_dsp_register_types)
