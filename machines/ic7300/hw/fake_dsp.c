/*
 * IF-DSP behavioural model -- see fake_dsp.h and notes/dsp-protocol.md.
 *
 * What is modelled (from the DSP Program v3.11 code):
 *   - TX slot selection, exactly as the McASP1 ISR does it:
 *       C0 if its word changed; else C3 if its stamp changed; else C6 if its stamp changed;
 *       else C5 while inside a firmware write (update_flag == 0); else C4 while the
 *       Total Gain measurement runs (never, here: only the service adjustment mode starts it,
 *       with 0x6b); else C1 or C2 by bit 23 of P[0x00].
 *   - Slot classes are fixed per slot (C0=0 C1=1 C2=2 C3=7 C4=8 C5=E C6=F).
 *   - 0xE0 identity replies from the three version tags (DSP Program compiled in, FPGA and
 *     DSP Data read from the DSP's flash on the real board).
 *   - 0xE2/0xE3 bracket a firmware write (update_flag), 0x10 RX frequency, P[] per opcode.
 *   - C1's S-meter reading (fake_dsp_set_s_level) and, in FM, its noise sample (fm_noise_sample).
 * What is NOT: audio, the other meters (C0, C2..C4 stay at their init values unless
 * RZA1H_DSP_SLOT / RZA1H_DSP_SWEEP or dsp.c set them), firmware-page checksums (C5 is
 * never updated, so a firmware update through the emulator would fail verification).
 *
 * Logging (RZA1H_DEBUG=dsp): every command whose word differs from that opcode's previous
 * one (the real handlers mostly act only on change), first sight of each opcode, opcodes the
 * real DSP ignores, and a per-opcode count summary every FAKE_DSP_SUMMARY_EVERY words.
 */
#include "fake_dsp.h"
#include "rza1h_debug.h"
#include <math.h>

/* summary every N link frames: commands are rare (a whole boot sends ~50 words, only on
 * change), frames are ~90/s of emulated steady state */
#define FAKE_DSP_SUMMARY_EVERY 2000

/* One line per opcode the DSP Program's dispatch table (RAM 0x11818100) implements. NULL =
 * default handler (a bare return: the real DSP ignores the word). Meanings are the notes'
 * best reading; "?" = mechanics known, purpose not. */
static const char *const dsp_op_name[256] = {
    [0x00] = "ctrl (bit23 picks C1/C2 fallback; bit9/5/13/12 mode+reset)",
    [0x01] = "slew enable/dir? (bit2)",
    [0x10] = "RX frequency (+36 kHz IF), 2 words by bit23",
    [0x20] = "filter coeffs A (PBT/notch-like, two 9-bit fields)",
    [0x21] = "filter shape preset (6-bit idx + 12-bit signed)",
    [0x22] = "operating mode / demod select (byte1)",
    [0x23] = "gain/reference context (byte1, nibble)",
    [0x24] = "3..7 (kHz?) param + tables",
    [0x25] = "IF filter width/shape (10-bit mag, sign, 2-bit type)",
    [0x27] = "? (store only)",
    [0x40] = "? (store only)",
    [0x41] = "decay/smoothing rate (16 steps)",
    [0x42] = "two levels (byte1, byte2)",
    [0x43] = "tone generator (byte1 on, byte2 freq)",
    [0x44] = "commit of 0x42",
    [0x48] = "effect block reset/level",
    [0x49] = "two log-taper levels",
    [0x4a] = "two log-taper levels (alt)",
    [0x4b] = "? (store only)",
    [0x4c] = "time-constant preset (nibble)",
    [0x4d] = "? (store only)",
    [0x4e] = "? (store only)",
    [0x4f] = "? (store only)",
    [0x61] = "rate (52 steps) + signed fine offset",
    [0x62] = "shape selector (nibble)",
    [0x6b] = "? (bit1: math path / merge into P[0])",
    [0x80] = "? (store only)",
    [0x81] = "? (store only)",
    [0xa0] = "DSP-flash store page byte (0x28000 area)",
    [0xb0] = "firmware page data (3 bytes/word)",
    [0xe0] = "identity query",
    [0xe1] = "erase DSP-flash store 0x28000-0x4ffff",
    [0xe2] = "begin firmware write (page address)",
    [0xe3] = "end firmware write",
};

static const char *op_name(uint8_t op)
{
    if (op >= 0xa0 && op <= 0xaf) {
        return dsp_op_name[0xa0];
    }
    if (op >= 0xb0 && op <= 0xbf) {
        return dsp_op_name[0xb0];
    }
    return dsp_op_name[op];
}

/* Version tags, 4 chars per half: DSP Program (compiled into the DSP image, "31101070"),
 * FPGA (first 8 bytes of the FPGA image, "31601130"; on the real board the reply comes from
 * digits the DSP reads back, assumed equal), DSP Data (its trailing tag "20001000"). These
 * are what 1.14-1.42's update files install; d->version_tag overrides the first two for the
 * older releases, whose main CPU checks for their own (1.11 wants DSP 3.09, FPGA 3.13). */
static const char dsp_version_tag[3][9] = { "31101070", "31601130", "20001000" };

static uint32_t hexval(char c)
{
    if (c >= '0' && c <= '9') {
        return c - '0';
    }
    if ((c >= 'A' && c <= 'F') || (c >= 'a' && c <= 'f')) {
        return (c - 7) & 0xf;
    }
    return 0;
}

/* DSP 0xE0 handler (0x11804728): bit0 = half, bits 2..1 = record (2 and 3 both = DSP Data).
 * Bytes 2..0 = 3 ASCII chars, low nibble of byte 3 = hex value of the 4th, class stays F. */
static void identity_reply(FakeDsp *d, uint32_t w)
{
    unsigned rec = (w >> 1) & 3;
    const char *tag = rec < 2 && d->version_tag[rec] ? d->version_tag[rec]
                                                     : dsp_version_tag[rec > 2 ? 2 : rec];
    const char *t = tag + ((w & 1) ? 4 : 0);

    d->c_word[6] = 0xF0000000 | (hexval(t[3]) << 24) |
                   ((uint32_t)(uint8_t)t[0] << 16) | ((uint32_t)(uint8_t)t[1] << 8) |
                   (uint8_t)t[2];
    d->c_stamp[6]++;
}

static void log_summary(FakeDsp *d)
{
    char buf[1024];
    int n = 0;

    for (int op = 0; op < 256 && n < (int)sizeof(buf) - 16; op++) {
        if (d->count[op]) {
            n += snprintf(buf + n, sizeof(buf) - n, " %02x:%u", op, d->count[op]);
        }
    }
    rza1h_debug("dsp", "summary: %" PRIu64 " frames, slots sent C0..C6 = %u %u %u %u %u %u %u; "
                "%" PRIu64 " command words, per opcode:%s", d->frames,
                d->slot_sent[0], d->slot_sent[1], d->slot_sent[2], d->slot_sent[3],
                d->slot_sent[4], d->slot_sent[5], d->slot_sent[6], d->total, buf);
}

/* 0x10 handler (0x11809fb8): bit23=0 -> bits 10..0 are freq bits 26..16; bit23=1 -> low 16 */
static uint32_t freq_merge(uint32_t f, uint32_t w)
{
    if (w & 0x00800000) {
        return (f & 0xffff0000) | (w & 0xffff);
    }
    return (f & ~0x07ff0000u) | ((w & 0x7ff) << 16);
}

/* A command's effect on the DSP state (the handler). */
static void apply(FakeDsp *d, uint32_t w)
{
    uint8_t op = w >> 24;

    d->p[op] = w;
    switch (op) {
    case 0x10:
        d->rx_freq_hz = freq_merge(d->rx_freq_hz, w);
        break;
    case 0x20:
    case 0x21:
        d->filter_op = op;
        break;
    case 0x22:
        d->mode = (w >> 16) & 0xff;
        break;
    case 0x48:
        /* The voice announcer (traced 2026-11-22: one SPEECH press = one word per phrase,
         * bits 21..8 the phrase, bit 22 fast, bit 23 the other language, byte 0 the level).
         * Phrase 0 is the handler's "reset the decoder" case, i.e. stop. dsp.c plays them. */
        if (((w >> 8) & 0x3fff) == 0) {
            d->speech_n = 0;
            d->speech_stop = true;
        } else if (d->speech_n < FAKE_DSP_SPEECH_QUEUE) {
            d->speech[(d->speech_rd + d->speech_n++) % FAKE_DSP_SPEECH_QUEUE] = w;
        }
        break;
    case 0xe0:
        identity_reply(d, w);
        break;
    case 0xe2:
        d->update_flag = 0;
        break;
    case 0xe3:
        d->update_flag = 0xff;
        break;
    default:
        break;
    }
}

/* Called once per frame, after the frame's word was picked: commands whose latency has run
 * out take effect (FIFO, all with the same latency, so always a prefix of the queue). */
static void apply_queued(FakeDsp *d)
{
    unsigned n = 0;

    for (unsigned i = 0; i < d->queued; i++) {
        if (--d->queue_frames[i] == 0) {
            apply(d, d->queue[i]);
            n = i + 1;
        }
    }
    memmove(d->queue, d->queue + n, sizeof(d->queue[0]) * (d->queued - n));
    memmove(d->queue_frames, d->queue_frames + n, sizeof(d->queue_frames[0]) * (d->queued - n));
    d->queued -= n;
}

void fake_dsp_command(FakeDsp *d, uint32_t w)
{
    uint8_t op = w >> 24;
    uint32_t prev = d->last_seen[op];
    bool first = d->count[op] == 0;
    const char *name = op_name(op);

    d->count[op]++;
    d->total++;
    d->last_seen[op] = w;
    /* fire-and-forget bursts can bring many words between frames; apply the oldest early
     * rather than drop anything (state order is preserved either way) */
    if (d->queued == FAKE_DSP_QUEUE) {
        apply(d, d->queue[0]);
        memmove(d->queue, d->queue + 1, sizeof(d->queue[0]) * (FAKE_DSP_QUEUE - 1));
        memmove(d->queue_frames, d->queue_frames + 1,
                sizeof(d->queue_frames[0]) * (FAKE_DSP_QUEUE - 1));
        d->queued--;
    }
    d->queue[d->queued] = w;
    d->queue_frames[d->queued++] = FAKE_DSP_CMD_LATENCY_FRAMES;

    if (!name) {
        rza1h_debug("dsp", "cmd %08x: opcode %02x ignored by the real DSP (default handler)",
                    w, op);
    } else if (first || w != prev) {
        if (op == 0x10) {
            d->log_freq_hz = freq_merge(d->log_freq_hz, w);
            rza1h_debug("dsp", "cmd %08x [%02x %s]%s f=%u Hz (dial %u Hz)", w, op, name,
                        first ? " FIRST" : "", d->log_freq_hz, d->log_freq_hz - 36000);
        } else {
            rza1h_debug("dsp", "cmd %08x [%02x %s]%s", w, op, name, first ? " FIRST" : "");
        }
    }
}

static void sweep_step(FakeDsp *d)
{
    uint32_t mask;

    /* one step per 16 replies: a slot that changes every frame (C0 especially) would
     * otherwise win every frame, and class 0 never resolves a pending CPU command */
    if (d->sweep_slot < 0 || (d->replies++ & 15) != 0) {
        return;
    }
    mask = (d->sweep_width >= 32 ? 0xffffffffu : ((1u << d->sweep_width) - 1)) << d->sweep_lo;
    d->sweep_val++;
    d->c_word[d->sweep_slot] = (d->c_word[d->sweep_slot] & ~mask) |
                               ((d->sweep_val << d->sweep_lo) & mask);
    d->c_stamp[d->sweep_slot]++;
}

/*
 * FM noise (2026-12-27). Read in stock 1.42's code, not seen on a radio: scif5_classify_reply
 * (0x200b0dc4) looks at bits 27..26 of every class-1 word. When they are 2 and byte 1 differs
 * from the last one it saw (u16 0x203906c6, 0x100 = none yet), byte 0 is a new FM noise
 * sample: it is pushed (0x200b5338) into a 10-entry ring at 0x20414d91, once per step of
 * byte 1 (up to 9, so samples lost between answers are made up with the newest), and only
 * while byte 0x203906eb != 0. 0x200b53b8 runs the ring through
 *     y = (min(s, 64) * 0xa7feb + y * 64192) >> 16          (0x200b537c)
 * which settles at about 512 s, into 0x203df1d2 (0x200b510c), in FM only (0x200b1740: bit
 * 6 of 0x20414cea and byte 0x20414cf5 = 11, 12, 13 or 16; any other mode copies u16
 * 0x203df1b4). 0x20044124 copies that to 0x2039024c, and the squelch decision (0x2004424c),
 * in FM, keeps the audio open only while 0x2039024c >> 6 <= a threshold from the table at
 * 0x20199c38: for FIL1 212 at SQL 42 falling linearly to 12 at SQL 84, 12 from 85 up (where
 * the S-meter must clear its own threshold as well), and +32 while open (hysteresis);
 * entries 1 and 2 (taken to be FIL2/3) start at 192/122. SQL under 42 is always open. In
 * sample units (/8) FIL1 opens at s <= 26 for SQL 42, s <= 2 for SQL 84 and s <= 1 above.
 *
 * Before this, C1's low half and bits 27..26 stayed 0, so no sample ever arrived and
 * 0x2039024c held 0x428f (>> 6 = 266, closed for every FM SQL from 42 up, whatever the signal).
 *
 * The sample is the emulator's choice, as nobody has measured the real curve: from the
 * S-meter reading C1 already carries (bits 25..16, 8 per dB, 0 = -140 dBm; rf.c), the SNR
 * over a -127 dBm noise floor (the S0 point rf.c calibrates), and an FM discriminator's
 * output noise amplitude above threshold, which falls one dB per dB of SNR:
 *     s = 64 * 10^(-SNR / 20), clamped to 0..64
 * so no signal is 64, 10 dB is 20, 20 dB is 6 and 30 dB is 2: FIL1 SQL 42 opens about 8 dB
 * over the floor and SQL 84 about 30 dB over. With no source the reading is 0, all noise.
 *
 * Cadence: one new sample in every C1 answer (byte 1 + 1), i.e. whenever the idle rotation
 * goes out; the filter's time constant is ~49 samples, and the squelch followed a step of
 * the source in 0.1-0.4 guest s (fm_noise_squelch_check.py). The real DSP's sample rate is
 * not known; byte 1 stepping by more per answer would be how to model a faster one.
 * Only in the DSP's FM modes (0x22 byte 1 = 0x0b..0x0d, the modes the DSP Program's DX_FMT
 * path treats as one family); in every other mode C1's low half and bits 27..26 stay as
 * they were, so nothing else changes.
 */
#define FM_NOISE_FLOOR_RAW (8 * (-127 + 140))

static void fm_noise_sample(FakeDsp *d)
{
    uint32_t w = d->c_word[1];
    int raw = (w >> 16) & 0x3ff;
    double snr_db = (raw - FM_NOISE_FLOOR_RAW) / 8.0;
    long s;

    if (d->mode < 0x0b || d->mode > 0x0d) {
        if (d->fm_noise_on) {   /* out of FM: back to the plain S-meter word */
            d->c_word[1] = w & ~0x0c00ffffu;
            d->fm_noise_on = false;
        }
        return;
    }
    d->fm_noise_on = true;
    s = snr_db <= 0 ? 64 : lrint(64.0 * pow(10.0, -snr_db / 20.0));
    d->fm_noise_seq++;
    d->c_word[1] = (w & ~0x0c00ffffu) | 0x08000000u | ((uint32_t)d->fm_noise_seq << 8) |
                   (uint32_t)MIN(s, 64);
}

static int pick(FakeDsp *d)
{
    if (d->c_word[0] != d->l_word[0] || d->c_stamp[0] != d->l_stamp[0]) {
        return 0;
    }
    if (d->c_stamp[3] != d->l_stamp[3]) {
        return 3;
    }
    if (d->c_stamp[6] != d->l_stamp[6]) {
        return 6;
    }
    if (d->update_flag == 0) {
        return 5;
    }
    /* C4 (class 8) would go here while the DSP's Total Gain measurement runs (its state word
     * at 0x118185d0, the notes' old "L[18]"): started and stopped by 0x6b, which only the
     * service adjustment mode sends (notes/dsp-protocol.md "Gaps closed"), so never here. */
    return (d->p[0x00] & 0x00800000) ? 2 : 1;
}

/* One link frame: the DSP's ISR picks the word from the slots as they are *now* and marks it
 * sent. A command takes effect only FAKE_DSP_CMD_LATENCY_FRAMES frames after it arrived,
 * because on the real DSP it goes through the RX ring to the main loop, which drains it
 * between audio blocks. The CPU side is built for that: scif5_arm_retry_timer is a "receive
 * one word" (line turnaround + one-word read), and e.g. dsp_identity_query_cmd0 transmits the
 * query, throws away 2 reads, then waits up to 18 more for the class-F answer. An answer in
 * either of the first two frames is lost (both eager and 1-frame-lag versions of this model
 * failed exactly that way: "DSP is not working correctly"). */
uint32_t fake_dsp_next_word(FakeDsp *d)
{
    int k;
    uint32_t w;

    sweep_step(d);
    k = pick(d);
    d->l_word[k] = d->c_word[k];
    d->l_stamp[k] = d->c_stamp[k];
    if (k == 1) {
        fm_noise_sample(d);
    }
    w = d->c_word[k];
    d->slot_sent[k]++;
    apply_queued(d);
    if (++d->frames >= d->next_summary) {
        d->next_summary = d->frames + FAKE_DSP_SUMMARY_EVERY;
        log_summary(d);
    }
    return w;
}

/*
 * The S-meter (2026-11-22, found with a GDB write watchpoint on the meter value the squelch
 * code reads, 0x2039023a): FUN_2004424c takes the u16 at 0x203df100+0xcc, which
 * FUN_200b4f4c fills from class-1 words' bits 25..16 (notes/dsp-protocol.md), and maps it
 * piecewise-linearly (0x2000621c) from the 3-entry x table at 0x203dee04 onto 0 / 0x1fff /
 * 0x3fff, i.e. S0, S9 and S9+60 on the bar. So the level is a 10-bit DSP reading in the
 * idle-rotation C1 word, which goes out on every link frame that has nothing newer to say.
 * The earlier "planting C1 changed nothing" was the x table: it is radio calibration
 * (the adjustment block 0x203dee00.., loaded from EEPROM), all zero in the emulator, and a
 * table of three zeros maps every reading to S9. rf.c fills it while a live source is on.
 * Bits 26/27 (the 0x22 mode code's 2-bit status) and the low half are left alone here; in
 * FM they carry the noise sample (fm_noise_sample), which is made from this reading.
 */
void fake_dsp_set_s_level(FakeDsp *d, int raw)
{
    uint32_t v = raw < 0 ? 0 : MIN(raw, 0x3ff);

    d->c_word[1] = (d->c_word[1] & ~0x03ff0000u) | (v << 16);
}

/* RZA1H_DSP_SLOT="k=0xWORD[,k=0xWORD...]" sets slot k's initial word (class nibble forced to
 * the slot's own). RZA1H_DSP_SWEEP="k:lo:width" ramps bits lo..lo+width-1 of slot k by one every
 * 16 replies -- for finding which slot/field drives which on-screen meter. */
static const uint32_t slot_class[FAKE_DSP_SLOTS] = {
    0x00000000, 0x10000000, 0x20000000, 0x70000000, 0x80000000, 0xE0000000, 0xF0000000,
};

static void parse_env(FakeDsp *d)
{
    const char *e = getenv("RZA1H_DSP_SLOT");
    int k, lo, width;

    while (e && *e) {
        unsigned long v;
        char *end;

        k = strtol(e, &end, 0);
        if (*end != '=' || k < 0 || k >= FAKE_DSP_SLOTS) {
            break;
        }
        v = strtoul(end + 1, &end, 0);
        d->c_word[k] = slot_class[k] | (v & 0x0fffffff);
        d->c_stamp[k]++;
        e = (*end == ',') ? end + 1 : end;
    }

    e = getenv("RZA1H_DSP_SWEEP");
    if (e && sscanf(e, "%d:%d:%d", &k, &lo, &width) == 3 &&
        k >= 0 && k < FAKE_DSP_SLOTS && lo >= 0 && width > 0 && lo + width <= 28) {
        d->sweep_slot = k;
        d->sweep_lo = lo;
        d->sweep_width = width;
    }
}

void fake_dsp_reset(FakeDsp *d)
{
    memset(d, 0, sizeof(*d));
    /* initial P[] values from the DSP's init (0x118131f8): each slot holds its own opcode */
    for (int op = 0; op < 256; op++) {
        d->p[op] = d->last_seen[op] = (uint32_t)op << 24;
    }
    d->p[0x20] = d->p[0x21] = 0xffffffff;
    d->p[0x22] = 0x22ffffff;
    d->mode = 0xff;
    d->p[0x40] = 0x40005555;
    memcpy(d->c_word, slot_class, sizeof(d->c_word));
    memcpy(d->l_word, slot_class, sizeof(d->l_word));
    d->update_flag = 0xff;  /* .cinit value */
    d->sweep_slot = -1;
    d->next_summary = FAKE_DSP_SUMMARY_EVERY;
    parse_env(d);
    /* the env overrides count as changes only for C0/C3/C6 (the stamp-checked slots);
     * C1/C2 are the idle rotation and go out regardless */
    for (int k = 1; k < FAKE_DSP_SLOTS; k++) {
        if (k != 3 && k != 6) {
            d->l_stamp[k] = d->c_stamp[k];
        }
    }
}

/* ---- the receive settings, decoded (fake_dsp_describe) ------------------------------- */

/*
 * Decoded 2026-11-22 from civ_dsp_sweep.py --table dsp (every receive control swept across
 * its range in each mode; notes/dsp-protocol.md "Receive settings"), fitted against the
 * values the radio shows. The live receiver's IF DSP (tools/rf_dsp.py) applies them.
 *
 * Filter: 0x20 carries the passband actually in force, twin PBT included: bits 8..0 = L,
 * bits 17..9 = H, in 25 Hz steps, upper edge = 25 L Hz and lower = 25 H - 8000 Hz, as
 * audio frequencies (SSB FIL2 2.4k: 300..2700; AM 9k: -4500..4500; CW 600 Hz at a 600 Hz
 * pitch: 300..900; RTTY 2.4k: 1000..3400). Bit 23 = SOFT, bit 22 = the inverted sideband
 * (LSB, and CW and RTTY, which the radio receives on LSB by default). Widths of 500 Hz and
 * under, and FM, come as 0x21 instead: bits 5..0 a preset (1..10 = 50..500 Hz; FM 39/29/23
 * = 15/10/7 kHz), bits 23..12 the passband centre in 10 Hz (SSB 1500, CW the pitch, RTTY
 * 2210), bit 9 the sideband. Whichever of the two came last is in force.
 * AGC: 0x23 bits 7..0 index one time-constant table for every mode (below; SSB FAST/MID/
 * SLOW = 2/7/12, AM 9/11/13), 0x00 bit 8 = AGC on; 0x23 byte 1 = RF gain.
 * NB: 0x00 bit 14; 0x24 byte 0 level, byte 1 width (0..255 for the menu's 1..100), bits
 * 19..16 depth (0..9 for 1..10). NR: 0x00 bit 13, 0x4c level 0..15. Auto notch 0x00 bit 12.
 * Manual notch: 0x00 bit 6; 0x25 bits 9..0 and sign bit 23 = the frequency in 5 Hz
 * (POSITION 128 = 1500 Hz, 4 steps = 20 Hz per POSITION step), bits 17..16 width (2 WIDE,
 * 1 MID, 0 NAR). CW pitch: 0x41 byte 1; twin peak filter 0x41 bit 7. RX tone: 0x40 byte 0,
 * bass low nibble, treble high (0..10 for -5..+5). TX bandwidth: 0x22 byte 0 (0x13 WIDE,
 * 0x19 MID, 0x1c NAR) -- transmit only, reported, not applied.
 */
static const double agc_tc_s[] = {
    0.1, 0.2, 0.3, 0.5, 0.8, 1.2, 1.6, 2.0, 2.5, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0,
};

static const char *describe_mode(uint8_t m)
{
    switch (m) {
    case 0x00: return "USB";
    case 0x01: return "LSB";
    case 0x02: return "CW";
    case 0x03: return "CW-R";
    case 0x04: return "RTTY";
    case 0x05: return "RTTY-R";
    case 0x0a: return "AM";
    case 0x0b:                  /* FM with FIL2/3 */
    case 0x0c: return "FM";
    default:   return "USB";
    }
}

static int sext(uint32_t v, int bits)
{
    return (int)(v << (32 - bits)) >> (32 - bits);
}

void fake_dsp_describe(const FakeDsp *d, char *buf, size_t n)
{
    const char *mode = describe_mode(d->mode);
    bool fm = !strcmp(mode, "FM");
    uint32_t w20 = d->p[0x20], w21 = d->p[0x21], ctl = d->p[0x00];
    double lo = 300, hi = 2700;
    bool soft = false, inv = false;
    unsigned agc = d->p[0x23] & 0xff, nb = d->p[0x24], notch = d->p[0x25];
    int notch5 = (notch & 0x3ff) * ((notch & 0x00800000) ? -1 : 1);

    if (fm || (d->filter_op == 0x21 && w21 != 0xffffffff && (w21 & 0x3f) >= 1 &&
               (w21 & 0x3f) <= 10)) {
        unsigned idx = w21 & 0x3f;
        double width = fm ? (idx == 23 ? 7000 : idx == 29 ? 10000 : 15000) : 50.0 * idx;
        double centre = fm ? 0 : 10.0 * sext(w21 >> 12, 12);

        lo = centre - width / 2;
        hi = centre + width / 2;
        inv = w21 & 0x200;
    } else if (w20 != 0xffffffff) {
        hi = 25.0 * (w20 & 0x1ff);
        lo = 25.0 * ((w20 >> 9) & 0x1ff) - 8000;
        soft = w20 & 0x00800000;
        inv = w20 & 0x00400000;
    }
    snprintf(buf, n,
             "mode=%s side=%d lo=%.0f hi=%.0f sharp=%d agc=%.1f rfg=%.3f "
             "nb=%d nbl=%.3f nbd=%u nbw=%u nr=%d nrl=%.3f anf=%d "
             "mn=%d mnf=%d mnw=%u pitch=%u tpf=%d bass=%u treble=%u tbw=%02x",
             mode, inv ? -1 : 1, lo, hi, !soft,
             (ctl & 0x100) ? agc_tc_s[MIN(agc, ARRAY_SIZE(agc_tc_s) - 1)] : 0.0,
             ((d->p[0x23] >> 8) & 0xff) / 255.0,
             !!(ctl & 0x4000), (nb & 0xff) / 255.0, ((nb >> 16) & 0xf) + 1,
             1 + ((nb >> 8) & 0xff) * 99 / 255,
             !!(ctl & 0x2000), (d->p[0x4c] & 0xf) / 15.0, !!(ctl & 0x1000),
             !!(ctl & 0x40), 5 * notch5, 2 - MIN((notch >> 16) & 3, 2),
             300 + 5 * ((d->p[0x41] >> 8) & 0xff), !!(d->p[0x41] & 0x80),
             d->p[0x40] & 0xf, (d->p[0x40] >> 4) & 0xf, d->p[0x22] & 0xff);
}
