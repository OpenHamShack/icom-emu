/*
 * Behavioural model of the IC-7300's IF-DSP (TMS320C6745) as seen over the CPU's SCIF5 link.
 *
 * Built from the DSP Program's own code (notes/dsp-protocol.md): the CPU sends 32-bit command
 * words whose top byte is an opcode (the DSP's 256-entry dispatch table), and every link frame
 * carries one DSP word back, chosen from 7 class-tagged TX slots C0..C6 by the same
 * change-stamp priority the DSP's McASP1 ISR (0x11811e78) uses. This model keeps that slot
 * machinery, a per-opcode "latest word" table like the DSP's P[] array, and logs the command
 * traffic so we can see which opcodes the firmware really uses.
 *
 * Pure C, no QEMU device state: dsp.c owns the link timing and calls in here.
 */
#ifndef FAKE_DSP_H
#define FAKE_DSP_H

#include "qemu/osdep.h"

#define FAKE_DSP_SLOTS 7
#define FAKE_DSP_QUEUE 64
/* frames between a command's arrival and its effect: >= 2 (the CPU discards the first two
 * reads after a query), <= ~19 (it gives up after 18 more) */
#define FAKE_DSP_CMD_LATENCY_FRAMES 2
#define FAKE_DSP_SPEECH_QUEUE 16

typedef struct FakeDsp {
    /* DSP-side state */
    uint32_t p[256];          /* latest command word per opcode (DSP P[] at 0x11817b20) */
    uint32_t c_word[FAKE_DSP_SLOTS], c_stamp[FAKE_DSP_SLOTS];  /* TX slots C0..C6 */
    uint32_t l_word[FAKE_DSP_SLOTS], l_stamp[FAKE_DSP_SLOTS];  /* last sent copies */
    uint32_t queue[FAKE_DSP_QUEUE];       /* commands received since the last frame (see next_word) */
    uint8_t  queue_frames[FAKE_DSP_QUEUE]; /* frames left until each takes effect */
    unsigned queued;
    uint8_t  update_flag;     /* DSP DP+0x1eb: 0xFF normal, 0 inside a firmware write (E2..E3) */
    /* What the DSP Program and FPGA identify as, 8 chars each ("31101070"): those the
     * running release's update file installed (fw_profile.c). NULL = 1.42's. */
    const char *version_tag[2];
    /* The demodulator mode the DSP was last told (opcode 0x22 byte 1: 0 USB, 1 LSB, 2 CW,
     * 4 RTTY, 5 RTTY-R, 0x0a AM, 0x0c FM; 0xff = none yet). The audio side (dsp.c's RTTY
     * demodulator driving the RTD pin) reads it. Was the global fake_dsp_mode until the
     * 2026-11-21 SoC split: a second radio in the same QEMU would have shared it. */
    uint8_t  mode;
    uint32_t rx_freq_hz;      /* opcode 0x10, incl. the 36 kHz IF offset the CPU adds */
    /* Which of 0x20 (passband edges) and 0x21 (narrow/FM preset) came last: each one's
     * handler resets the other's P[] slot on the DSP, so the newer one is the filter. */
    uint8_t  filter_op;
    /* voice announcer: 0x48 phrase words waiting for dsp.c to speak them (see fake_dsp.c) */
    uint32_t speech[FAKE_DSP_SPEECH_QUEUE];
    unsigned speech_rd, speech_n;
    bool speech_stop;         /* a 0x48 with phrase 0: drop what is playing */
    /* FM noise answer: C1 byte 1, one step per new sample (fake_dsp.c, fm_noise_sample) */
    uint8_t  fm_noise_seq;
    bool     fm_noise_on;     /* C1 carries it now (cleared again out of FM) */

    /* observability */
    uint32_t last_seen[256];  /* for change-only logging (P[] lags by the queue) */
    uint32_t log_freq_hz;     /* 0x10 as seen on arrival, for the log */
    uint32_t count[256];
    uint64_t total;           /* command words */
    uint64_t frames;          /* DSP words sent (CPU one-word reads) */
    uint32_t slot_sent[FAKE_DSP_SLOTS];
    uint64_t next_summary;

    /* experiment: ramp a bitfield of one slot every 16 replies (RZA1H_DSP_SWEEP) */
    int      sweep_slot;      /* -1 = off */
    int      sweep_lo, sweep_width;
    uint32_t sweep_val;
    uint32_t replies;
} FakeDsp;

/*
 * Transmit state as the firmware tells the DSP (measured 2026-11-22, RZA1H_DEBUG=dsp, PTT by
 * the TRANSMIT key and by CI-V 1C 00): every PTT clears 0x01 bit 7 and sends 0x4a (byte 0 =
 * MIC gain, 0..255) and 0x00 with bit 10 clear. Only when the firmware lets the transmitter
 * really key (not TX-inhibited: band edge, PA protection) does 0x00 bit 23 follow, a few ms
 * later -- the same bit that makes the DSP answer from C2 instead of C1, and C2 byte 2 is
 * what the CPU shows as the COMP meter. An inhibited PTT never sets it, so this is the
 * "RF is coming out" bit. Back in receive 0x00 returns to 0x00400506.
 */
static inline bool fake_dsp_transmitting(const FakeDsp *d)
{
    return d->p[0x00] & 0x00800000;
}

/*
 * 0x00 bit 10: the receiver's audio is open. The CPU makes the squelch decision itself (CI-V
 * 15 01 reads it back) and sets this bit while the squelch is open, clears it when it closes
 * (SSB with the S-meter squelch above the signal, FM with the noise squelch shut) and for the
 * whole of a transmission. Measured by moving SQL over CI-V 14 03 in USB and FM.
 */
static inline bool fake_dsp_af_open(const FakeDsp *d)
{
    return d->p[0x00] & 0x00000400;
}

/* The C2 slot's byte 2: the COMP meter reading (the CPU stores it at 0x203df19e and maps it
 * through its 6-point COMP table). C2 goes out whenever nothing else is pending while 0x00
 * bit 23 is set, i.e. all through a transmission, so it needs no change stamp. */
static inline void fake_dsp_set_comp(FakeDsp *d, uint8_t v)
{
    d->c_word[2] = (d->c_word[2] & 0xff00ffffu) | ((uint32_t)v << 16);
}

/*
 * The ADC overflow flag (2026-12-27): C1 bit 31, which turns the class-1 word into class 9.
 * READ in DSP Program 3.11: the McASP receive code (0x11812574-0x118125d4) ORs bit 0 of
 * status nibble 15 from the FPGA's tagged aux byte (the nibble table at 0x1181ec68, whose
 * other entries are the FPGA version digits the 0xE0 identity reply sends) over 7 audio
 * blocks and latches it into C1 bit 31. READ in 1.42: scif5_classify_reply (0x200b0dc4)
 * files class 9 as class 1; 0x200b4fa4 copies bit 31 to 0x203df1ce while receiving (TX
 * record flag 0x204159c0 clear) with 0x2039077e bit 6 set; 0x20052ba4 copies that to
 * 0x20390314, which CI-V 15 07 reads (0x2000f6b8) and the screen's status block shows
 * (0x20039df8). The notes had it down as a possible VOX trip; it is the OVF indicator.
 * Kept a flag of its own so the S-meter and FM noise writes, which mask their own fields
 * of C1, leave it alone; C1 is idle rotation and needs no stamp.
 */
static inline void fake_dsp_set_overflow(FakeDsp *d, bool on)
{
    d->c_word[1] = on ? d->c_word[1] | 0x80000000u : d->c_word[1] & ~0x80000000u;
}

/*
 * The VOX detector's two flags (2026-12-27): C0 byte 0 bit 5 = voice over the VOX threshold,
 * bit 4 = speaker audio over the anti-VOX threshold. READ in DSP Program 3.11, 0x11800148-
 * 0x1180020c: compares a level against the thresholds the 0x49/0x4a handlers derive
 * (DP+1376/1380/1384, the 0xFF "off" flags DP+1388/1389) and writes the two bits into C0.
 * READ in 1.42: 0x200b50a8 copies them to 0x203def54/55 on every reply; 0x2006c698 turns
 * them into 0x203904c8 bit 5 (trip, unless the anti-VOX hold, bit 6, is set, and only after
 * the 20-tick hold-off of bit 7); 0x20065580 reads that (0x2006c794) and sets bit 14 of the
 * TX request word, with 1A 05 0191 (VOX delay, setting 0x203de74a) as the hang time after
 * it drops. The real DSP raises them from mic and speaker audio; the model has no VOX
 * detector, so these are set from outside. C0 goes out on any change, so no stamp here.
 */
static inline void fake_dsp_set_vox(FakeDsp *d, bool trip, bool anti)
{
    d->c_word[0] = (d->c_word[0] & ~0x30u) | (trip ? 0x20u : 0) | (anti ? 0x10u : 0);
}

/* The voice announcer's "speaking" flag: C0 bit 8, which the CPU unpacks to 0x203df205 and
 * waits on between the phrases of an announcement (0x20060d38). C0 goes out on any change. */
static inline void fake_dsp_set_speaking(FakeDsp *d, bool on)
{
    uint32_t w = on ? d->c_word[0] | 0x100 : d->c_word[0] & ~0x100u;

    if (w != d->c_word[0]) {
        d->c_word[0] = w;
        d->c_stamp[0]++;
    }
}

/* The next queued 0x48 phrase word, or 0 if none. */
static inline uint32_t fake_dsp_next_phrase(FakeDsp *d)
{
    uint32_t w;

    if (!d->speech_n) {
        return 0;
    }
    w = d->speech[d->speech_rd];
    d->speech_rd = (d->speech_rd + 1) % FAKE_DSP_SPEECH_QUEUE;
    d->speech_n--;
    return w;
}

void fake_dsp_reset(FakeDsp *d);
/* A complete command word from the CPU (already un-bit-reversed). */
void fake_dsp_command(FakeDsp *d, uint32_t w);
/* The DSP's next TX word for this frame (consumes the change it reports). */
uint32_t fake_dsp_next_word(FakeDsp *d);
/*
 * The receive signal level the S-meter shows (2026-11-22): `raw` 0..1023 goes out in C1
 * bits 25..16, which the CPU unpacks to 0x203df100+0xcc and maps through the 3-point S0 /
 * S9 / S9+60 calibration at 0x203dee04 (see fake_dsp.c, fake_dsp_set_s_level). -1 puts
 * back the init value (0).
 */
void fake_dsp_set_s_level(FakeDsp *d, int raw);
/*
 * The receive settings the firmware has sent, decoded into the radio's own units as
 * "key=value ..." (the keys are rf_dsp.py's DspSettings.from_kv): see fake_dsp.c.
 */
void fake_dsp_describe(const FakeDsp *d, char *buf, size_t n);

#endif
