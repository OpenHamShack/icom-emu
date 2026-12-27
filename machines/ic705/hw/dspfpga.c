/*
 * IC-705 radio side on the main CPU's RSPI3: the far end of its 4-byte command/reply link to
 * the IF DSP (ADSP-21478) and/or the FPGA (10CL025). Which chip answers is not settled (it may be
 * the FPGA relaying to the DSP); this models the link, not a chip.
 *
 * Protocol (705E140, notes/bring-up.md gate 16; the same word protocol as the IC-7300's DSP link,
 * notes/dsp-protocol.md): every exchange is 32-bit words, MSB first on the wire, the top byte a
 * command class. The main CPU queues words through 0x20118d80 and writes them to SPDR a byte at
 * a time (0x20118e00); RSPI0, which carries DMA, is the DV DSP's link instead (hw/dvdsp.c).
 * Replies are class-tagged words that come back in later
 * transfers, not in the same slot as their command.
 *
 * Identity (version) queries: 0xE0000000 | record << 1 | half (0x201195b0). The reply is a class-F
 * word that 0x2011955c formats as byte2 '.' byte1 byte0 followed by the low nibble of byte 3 as two
 * decimal digits, into the record's version string (half 1 at +6). The boot check (0x200799f0)
 * needs record 0 = "3.06", record 1 = "3.00", record 2 = "3.00" in the first four characters.
 * Those values are this model's answers; the second halves and the trailing digits are not
 * checked, and are given as "000" and 0.
 *
 * Replies are not clocked out alongside commands. The DSP raises a "data for you" line (P7_6,
 * output "attn" here) while it has words queued; the CPU's poll state machine (0x20118e68) sees it
 * and clocks out FF FF FF FF, and only the word read during that transfer is parsed (0x2011913c
 * in state 6, then 0x20118fa4, which files it by class: class F at 0x20498770+0x3C with the
 * "reply received" flag at +0x41). With the line low the CPU sends 0x80000000 polls instead.
 * After each read it samples the line again and reads once more while it stays high.
 *
 * Band scope. The FPGA streams the RF spectrum to the CPU on SSIF3's right slot (audio.c asks
 * dspfpga_scope_word() for each word). The receiver is 0x201204d8; it checks only word 0 of
 * each 36-word DMA block. A frame is seven consecutive blocks:
 *   - a header word: bits 31:30 = 01, bits 19:16 = the configuration tag, bits 15:8 = the
 *     index where data starts (1);
 *   - 238 data words: bits 31:30 = 10, two 9-bit points per word (bits 16:8 point 2k,
 *     bits 25:17 point 2k+1), 475 points used;
 *   - padding to the end of the seventh block.
 * Zero words between frames are idle. The tag is the low nibble the CPU puts in bits 23:20
 * of its 0x30xxxxxx scope-configuration word on this link. It is bumped on every setting
 * change, and a header with a stale tag is ignored, so the model echoes the latest one.
 * 0x201203b4 maps each point to the 0-160 display scale (raw + REF offset). Frames go out
 * every SCOPE_PERIOD_BLOCKS blocks (44 x 750 us, about 30 per second) so the CPU converts
 * one before the next arrives. The raw levels allow for the CPU's REF offset: at the default
 * (u16 0x203e1bb6 = 200) it subtracts 40, so a raw 62-75 floor shows as 22-35 of 160.
 *
 * The band. A short fixed list of carriers at absolute RF frequencies (band[] below) stands
 * in for what the antenna hears, over a noise floor of NOISE_DBM. Everything the receiver
 * reports is derived from it and from what the CPU last told the DSP:
 *   - 0x13xxxxxx: the receive frequency, bits 23:0 in 100 Hz (14.100.20 sends 0x130226ca;
 *     a 10 Hz step sends nothing, so the DSP evidently does not need finer than 100 Hz).
 *   - 0x12xxxxxx: the scope window's midpoint offset from receive frequency in Hz, signed
 *     24-bit (0x2011fc24 builds it with the 0x30/0x31 pair). In CENTER, 1500 in USB is the
 *     default "filter centre" type. In FIX it is (lower edge + upper edge) / 2 - receive
 *     frequency; the CPU changes it when tuning, keeping the edges fixed. The CPU also
 *     resolves SCROLL-C/SCROLL-F into this offset and width, moving the window at an edge.
 *     There is no separate DSP mode or pair of absolute edge words to decode.
 *   - 0x30xxxxxx: bits 17:8 the full width in kHz (5..1000 for CENTER's +-2.5..500 kHz),
 *     bits 23:20 the tag above, bits 4:3 sweep SPEED (0 FAST, 1 MID, 2 SLOW). Other low
 *     bits are control/filter flags, not CENTER/FIX/SCROLL. 0x31xxxxxx describes the
 *     span-dependent DSP decimation/gain, not the waterfall speed or reference level.
 * The scope draws each carrier in that resolved RF window. Sweep SPEED divides the model's
 * synthetic 30 Hz frame rate by 1/2/4. REF and Waterfall Speed are applied by the CPU and
 * must not be applied to the samples again. The S-meter is the in-passband power: carriers within
 * PASSBAND_HZ of the passband centre (USB's, see dspfpga_passband_hz), or the "af" source's
 * own level if that is louder, sent
 * as class-1 words (bits 25:16, IC705_SMETER_RAW_* scale; 0x2011e024 files them at
 * 0x203e1ea6, 0x200b45cc maps them through the EEPROM's S-meter adjustment, the three u16
 * points at 0x203ebd97 + band * 6, onto the meter's 0/8191/16383 = S0/S9/S9+60). With "af" off
 * the receive audio is the carriers' beat notes (audio.c), so what the meter shows is also
 * what is heard. Receive mode is not decoded: the passband is symmetric about its centre and
 * every beat is |carrier - frequency|.
 *
 * Transmit (22 Nov 2026, notes/bring-up.md "Transmit"). Of what the CPU sends at key-up, two
 * words matter to the model:
 *   - 0x00xxxxxx: bit 23 is "transmitting" (00400106 in receive; 00000100, 00800100 and
 *     00800510 at key-up, the same bit the IC-7300's DSP gets). An inhibited PTT never sets it.
 *   - 0x58xxxxxx: bits 7:0 are microphone gain, zero in receive. For the
 *     steady full-drive SSB tone below, nonzero gain enables drive. This byte
 *     is independent of RF POWER; the previous model confused the two.
 * RF POWER controls channel 1 of the serial DAC on P6_0/1/3, modelled by the
 * "pa" GPIO inputs. The firmware applies its supply limit (5 W on battery)
 * and voltage/temperature protection before writing the APC voltage.
 * The PA unit answers on the CPU's ADC, not on this link: AN2 (P1_10) FORL and AN3 (P1_11) REFL,
 * read at 0x2011df28 only while transmitting, and AN1 (P1_9) IDL, the drain current. Its ALC
 * line goes to the sub CPU, whose report carries it as the fifth 14-bit reading (bytes 39/40,
 * 0x203e1dcc; the meter table at 0x20302e98 maps the ALC meter to it through 0x200b5aa4).
 * The model drives them (QOM links "adc" and "subcpu") as a PA into a matched load would:
 * forward power from the APC voltage, FORL from its detector curve, REFL a small
 * fraction of it, drain current rising with output, and
 * ALC inside its zone. Nothing models the microphone, so in SSB this is the PA's output with a
 * steady tone at full drive. In CW/CW-R (0x22 TX mode byte = 2/3), 0x00 bit 21 is the
 * keyer element and bit 16 gates RF, including the firmware's keying tail. PTT alone must
 * therefore produce no carrier, even after an SSB transmission left a 0x58 drive value.
 * CW sends no 0x58 word; its level is the same APC DAC as SSB's. (The CW work was written
 * before APC was decoded and carried a "cw-rf-power" stand-in; merging the two dropped it.)
 * Class-0 feedback bits 4/5 follow the keyer element and bit 15 the RF gate; the CPU uses
 * these for CW TX release (0x2011e194, 0x2010a6bc). Report them over the normal reply link,
 * never by changing the firmware's TX state directly.
 *
 * Every word the main CPU sends is logged (RZA1H_DEBUG=dspfpga), since the rest of the command set
 * (mode, frequency, scope, audio) is the next thing to decode.
 * Speaker controls (705E140, 24 Nov 2026): 0x50 low byte is AF level (0..255,
 * builder 0x2011a810, agrees with CI-V 14 01 while turning knob-af). 0x01 bit 11
 * is the speaker squelch gate: 01845e50 open, 01845650 closed, confirmed with
 * CI-V 14 03 / 15 01. This differs from the 7300's 0x42 / 0x00 bit 10.
 * The optional audio.c speaker stream also mutes during TX (0x00 bit 23).
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include <math.h>
#include "qemu/bitops.h"
#include "qemu/cutils.h"
#include "hw/ssi/ssi.h"
#include "hw/core/irq.h"
#include "hw/core/qdev.h"
#include "hw/core/qdev-properties.h"
#include "qapi/error.h"
#include "qemu/module.h"
#include "qom/object.h"

#include "rza1h_debug.h"
#include "audio.h"

#define TYPE_IC705_DSPFPGA "ic705-dspfpga"
OBJECT_DECLARE_SIMPLE_TYPE(IC705DspFpgaState, IC705_DSPFPGA)

#define OUTQ 64

#define NOISE_DBM       -125.0
#define PASSBAND_HZ     1500        /* either side of the passband centre */
#define SMETER_EVERY    16          /* polls (0x80000000, about 1 kHz) per S-meter report */

/*
 * The PA. TX_FULL_W is full output on the internal battery, where the Po scale reads
 * "100% (5W)" (the model's supply; ic705.c). The firmware turns FORL into Po through a
 * calibration curve (the default one: blank EEPROM, first power-up record), which the model
 * inverts so the meter reads the power the PA is putting out. forl_cal[] is that curve as
 * measured at the main screen, AN2 held at each value during a PTT and the Po bar read off
 * the screen: Po % against FORL. It is not a square law (30% at 250, 46% at 300), so it is
 * interpolated rather than fitted; 100% is extrapolated from the last two points.
 * REFL at 2% of FORL is a return loss of 34 dB, SWR 1.04: the meter's "1.0".
 */
#define TX_FULL_W       5.0
static const double forl_cal_pct[] = { 0, 7.2, 14.4, 20.2, 30.3, 46.2, 75.2, 88.3, 100 };
static const double forl_cal_raw[] = { 0, 100, 150, 200, 250, 300, 400, 442, 480 };
#define TX_GAMMA        0.02
/* IDL: the Id meter read 2.35 A with AN1 at 512, so about 218 counts per ampere if it is
 * linear from 0 (one point; the slope is not checked). The PA draws ID_IDLE_A keyed and about
 * 0.25 A more per watt out (5 W from a 7.4 V battery at roughly half efficiency). */
#define IDL_PER_A       218
#define ID_IDLE_A       0.25
#define ID_A_PER_W      0.25
/* ALC, in the sub CPU's 14-bit reading: the meter swept 50-800 stays inside its ALC zone, and
 * 300 sits about a third of the way in, where a voice peak at the default MIC GAIN would. */
#define ALC_TX          300

struct IC705DspFpgaState {
    SSIPeripheral parent_obj;
    uint32_t in_word;
    unsigned in_bytes;          /* bytes of in_word received since chip select */
    uint32_t outq[OUTQ];
    unsigned out_head, out_count;
    uint32_t out_word;
    unsigned out_bytes;         /* bytes of out_word still to shift out */
    uint64_t words_rx;
    qemu_irq attn;              /* P7_6: high while replies are queued */
    uint8_t scope_tag;          /* from the CPU's 0x30xxxxxx word, echoed in each header */
    uint32_t scope_pos;         /* right-slot words since SSIF3 started */
    uint32_t scope_frame[7 * 36];
    uint32_t rng;
    Object *audio;
    uint64_t rx_hz;             /* 0x13 word */
    int32_t scope_off_hz;       /* 0x12 word: resolved window midpoint relative to RX */
    uint32_t span_hz;           /* 0x30 word */
    uint8_t scope_speed;        /* 0x30 bits 4:3: FAST/MID/SLOW */
    uint32_t polls;
    Object *adc;                /* the CPU's ADC, for the PA's FORL/REFL/IDL lines */
    Object *subcpu;             /* the sub CPU, which reads the PA's ALC line */
    bool tx;                    /* 0x00 word bit 23 */
    bool rx_open;               /* 0x01 word bit 11: speaker squelch gate */
    uint8_t tx_drive;           /* 0x58: microphone drive, not RF POWER */
    uint8_t apc;                /* channel 1 of the first serial DAC */
    bool pa_data, pa_clock, pa_cs;
    uint16_t pa_word;
    unsigned pa_bits;
    bool cw;                    /* 0x22 TX mode byte = CW/CW-R */
    bool cw_element;            /* 0x00 bit 21: keyer element */
    bool cw_rf;                 /* 0x00 bit 16: RF key, including the keying tail */
    uint32_t repeat[8];         /* debug: words sent with every S-meter report */
    unsigned n_repeat;
    char *version;              /* "version": "3.06/3.00/3.00", see dspfpga_realize */
    char ident[3][5];           /* identity records 0-2, "X.YZ" */
};

/* What the antenna hears: a few steady carriers at fixed RF frequencies, as dBm at the
 * receiver input. Around 14.1 MHz, where the radio starts, but none within the passband
 * of 14.100.00 itself, so a freshly booted radio reads S0 and stays quiet until tuned. */
static const struct { uint64_t hz; double dbm; } band[] = {
    {  7074000, -70 },
    { 14088000, -85 },
    { 14093500, -100 },
    { 14105000, -60 },          /* S9+13 */
    { 14112300, -79 },          /* S8 */
    { 14117500, -97 },          /* S0 */
    { 21074000, -75 },
    { 28074000, -88 },
};

#define SCOPE_BLOCK 36
#define SCOPE_FRAME_BLOCKS 7
#define SCOPE_PERIOD_BLOCKS 44
#define SCOPE_POINTS 475

static void dspfpga_update_attn(IC705DspFpgaState *s)
{
    qemu_set_irq(s->attn, s->out_count || s->out_bytes);
}

/* "X.YZ" as a class-F identity reply word: byte2 'X', byte1 'Y', byte0 'Z'. */
static uint32_t ident_word(const char *v)
{
    return 0xF0000000u | (uint8_t)v[0] << 16 | (uint8_t)v[2] << 8 | (uint8_t)v[3];
}

static void dspfpga_reply(IC705DspFpgaState *s, uint32_t w)
{
    if (s->out_count < OUTQ) {
        s->outq[(s->out_head + s->out_count++) % OUTQ] = w;
    }
    dspfpga_update_attn(s);
}

/*
 * The receive passband's centre. Receive mode is not decoded, so this is USB's, the mode the radio
 * starts in: 1.5 kHz above the carrier point. The CPU's 0x12 offset says the same in USB,
 * but it is only sent while the scope is on (and as 0 during boot), so the meter and audio
 * cannot rely on it; the scope, which only runs when it has been sent, does.
 */
#define USB_CENTRE_HZ 1500

static uint64_t dspfpga_passband_hz(IC705DspFpgaState *s)
{
    return s->rx_hz + USB_CENTRE_HZ;
}

/* All four UI modes use the same DSP window. Keep the subtraction signed: a wide
 * CENTER window at the low end of the receiver can have a lower edge below zero. */
static int64_t dspfpga_scope_lower_hz(IC705DspFpgaState *s)
{
    return (int64_t)s->rx_hz + s->scope_off_hz - s->span_hz / 2;
}

/* Hand the in-passband carriers to the audio side as beat notes (heard when "af" is off). */
static void dspfpga_update_band(IC705DspFpgaState *s)
{
    double hz[ARRAY_SIZE(band)], dbm[ARRAY_SIZE(band)];
    int n = 0;

    for (unsigned i = 0; i < ARRAY_SIZE(band); i++) {
        int64_t d = (int64_t)(band[i].hz - dspfpga_passband_hz(s));

        if (d >= -PASSBAND_HZ && d <= PASSBAND_HZ) {
            hz[n] = fabs((double)(int64_t)(band[i].hz - s->rx_hz));
            dbm[n++] = band[i].dbm;
        }
    }
    if (s->audio) {
        ic705_audio_set_carriers(s->audio, n, hz, dbm);
    }
}

/* In-passband power plus the noise floor, or the "af" source's level if louder, in dBm. */
static double dspfpga_signal_dbm(IC705DspFpgaState *s)
{
    double mw = pow(10, NOISE_DBM / 10);
    double af;

    for (unsigned i = 0; i < ARRAY_SIZE(band); i++) {
        int64_t d = (int64_t)(band[i].hz - dspfpga_passband_hz(s));

        if (d >= -PASSBAND_HZ && d <= PASSBAND_HZ) {
            mw += pow(10, band[i].dbm / 10);
        }
    }
    /* A tone or file played as "af" stands for a station being received: full scale 0.25
     * reads S9, and every 6 dB down is one S unit less. */
    af = s->audio ? ic705_audio_af_level(s->audio) : 0;
    if (af > 0) {
        mw = MAX(mw, pow(10, (-73 + 20 * log10(af / 0.25)) / 10));
    }
    return 10 * log10(mw);
}

static uint16_t dspfpga_smeter_raw(IC705DspFpgaState *s)
{
    double dbm = dspfpga_signal_dbm(s), raw;

    if (dbm < -73) {
        raw = IC705_SMETER_RAW_S9 +
              (dbm + 73) * (IC705_SMETER_RAW_S9 - IC705_SMETER_RAW_S0) / 24;
    } else {
        raw = IC705_SMETER_RAW_S9 +
              (dbm + 73) * (IC705_SMETER_RAW_S9P60 - IC705_SMETER_RAW_S9) / 60;
    }
    return MIN(MAX(raw, 0), 1023);
}

static void dspfpga_set_adc(IC705DspFpgaState *s, const char *ch, double v)
{
    if (s->adc) {
        object_property_set_uint(s->adc, ch, lrint(MIN(MAX(v, 0), 1023)), &error_abort);
    }
}

/* The PA's sense lines for the current key state and drive; see the file comment. */
static void dspfpga_tx_update(IC705DspFpgaState *s)
{
    /* The PA's APC voltage-to-power curve. These points invert the default HF
     * adjustment (0, 3, 13, 26, 64, 128, 255 on the radio's 10 W scale).
     * The firmware applies the battery limit and its own feedback before the DAC.
     * Keeping that loop on the pins also allows RF POWER to change during TX. */
    static const double apc_code[] = { 0, 30, 63, 102, 147, 215, 255 };
    static const double apc_w[] = { 0, 0.5, 1, 2.5, 5, 10, 10 };
    double w = 0;
    /* What lets the carrier out: in SSB a nonzero 0x58 (the modelled steady tone at full
     * drive), in CW the 0x00 word's bit 16 RF gate. CW sends no 0x58 at all, and an SSB
     * transmission's leftover 0x58 must not turn a CW PTT into a carrier. The level is
     * APC in both modes, so RF POWER from the menu sets CW output too. */
    bool rf = s->cw ? s->cw_rf : s->tx_drive != 0;

    if (s->tx && rf) {
        for (unsigned i = 1; i < ARRAY_SIZE(apc_code); i++) {
            if (s->apc <= apc_code[i]) {
                w = apc_w[i - 1] + (apc_w[i] - apc_w[i - 1]) *
                    (s->apc - apc_code[i - 1]) / (apc_code[i] - apc_code[i - 1]);
                break;
            }
        }
    }
    double pct = MIN(100.0, 100 * w / TX_FULL_W), forl = 0;

    for (unsigned i = 1; i < ARRAY_SIZE(forl_cal_pct); i++) {
        if (pct <= forl_cal_pct[i]) {
            forl = forl_cal_raw[i - 1] + (forl_cal_raw[i] - forl_cal_raw[i - 1]) *
                   (pct - forl_cal_pct[i - 1]) / (forl_cal_pct[i] - forl_cal_pct[i - 1]);
            break;
        }
    }

    dspfpga_set_adc(s, "ch2", forl);
    dspfpga_set_adc(s, "ch3", forl * TX_GAMMA);
    dspfpga_set_adc(s, "ch1", s->tx ? (ID_IDLE_A + ID_A_PER_W * w) * IDL_PER_A : 0);
    if (s->subcpu) {
        unsigned alc = w > 0 ? ALC_TX : 0;
        g_autofree char *st = g_strdup_printf("27:%02x,28:%02x", alc >> 7, alc & 0x7f);

        object_property_set_str(s->subcpu, "status", st, &error_abort);
    }
    rza1h_debug("dspfpga", "tx %s%s, APC %u: %.2f W, FORL %.0f", s->tx ? "on" : "off",
                s->cw ? " CW" : "", s->apc, w, forl);
}

static uint32_t dspfpga_cw_feedback(IC705DspFpgaState *s)
{
    return s->cw ? (s->cw_rf && s->tx ? BIT(15) : 0) |
                   (s->cw_element ? BIT(4) | BIT(5) : 0) : 0;
}

/* First 8-channel, 8-bit serial DAC: P6_0 data, P6_1 clock, P6_3 /CS.
 * 705E140's 0x2011ed38 sends a four-bit channel (1..8, LSB first), then
 * eight data bits MSB first. 0x2011ec88 builds the PSR6 stream for DMAC ch10.
 * Channel 1 is APC (0x2011b974); channel 2 is the other gain control.
 * Apply only complete words, on /CS rising, never a relay or another DAC's word. */
static void dspfpga_pa_pin(void *opaque, int pin, int level)
{
    IC705DspFpgaState *s = opaque;
    bool high = !!level;

    switch (pin) {
    case 0:
        s->pa_data = high;
        break;
    case 1:
        if (high && !s->pa_clock && !s->pa_cs) {
            s->pa_word = (s->pa_word << 1) | s->pa_data;
            s->pa_bits++;
        }
        s->pa_clock = high;
        break;
    case 2:
        if (!high && s->pa_cs) {
            s->pa_word = 0;
            s->pa_bits = 0;
        } else if (high && !s->pa_cs && s->pa_bits == 12 &&
                   (s->pa_word >> 8) == 8) {
            s->apc = s->pa_word & 0xff;
            dspfpga_tx_update(s);
        }
        s->pa_cs = high;
        break;
    }
}

static void dspfpga_command(IC705DspFpgaState *s, uint32_t w)
{
    if (w == 0xffffffffu) {
        return;                 /* a read transfer, not a command */
    }
    s->words_rx++;
    rza1h_debug("dspfpga", "cmd %08x", w);
    switch (w >> 24) {
    case 0x00:
        if (s->audio) {
            ic705_audio_set_rx_open(s->audio, s->rx_open && !(w & BIT(23)));
        }
        if (s->tx != !!(w & BIT(23)) || s->cw_rf != !!(w & BIT(16)) ||
            s->cw_element != !!(w & BIT(21))) {
            s->tx = !!(w & BIT(23));
            s->cw_rf = !!(w & BIT(16));
            s->cw_element = !!(w & BIT(21));
            dspfpga_tx_update(s);
        }
        break;
    case 0x22: {
        bool cw = ((w >> 8) & 0xff) == 2 || ((w >> 8) & 0xff) == 3;

        if (s->cw != cw) {
            s->cw = cw;
            dspfpga_tx_update(s);
        }
        break;
    }
    case 0x01:
        s->rx_open = !!(w & BIT(11));
        if (s->audio) {
            ic705_audio_set_rx_open(s->audio, s->rx_open && !s->tx);
        }
        break;
    case 0x50:
        if (s->audio) {
            ic705_audio_set_gain_word(s->audio, w);
        }
        break;
    case 0x58:
        if (s->tx_drive != (w & 0xff)) {
            s->tx_drive = w & 0xff;
            dspfpga_tx_update(s);
        }
        break;
    case 0x12:
        s->scope_off_hz = sextract32(w, 0, 24);
        dspfpga_update_band(s);
        break;
    case 0x13:
        s->rx_hz = (uint64_t)(w & 0xffffff) * 100;
        dspfpga_update_band(s);
        break;
    case 0x30:
        s->scope_tag = (w >> 20) & 0xf;
        if ((w >> 8) & 0x3ff) {
            s->span_hz = ((w >> 8) & 0x3ff) * 1000;
        }
        if (s->scope_speed != MIN(extract32(w, 3, 2), 2)) {
            s->scope_speed = MIN(extract32(w, 3, 2), 2);
            /* A new tag invalidates the old sweep. Start a complete frame at the
             * new speed instead of changing the period halfway through one. */
            s->scope_pos = 0;
        }
        break;
    case 0x80:
        /* Offer telemetry in the idle-poll window, including CW feedback. Raising
         * P7_6 in response to a command races the CPU's next queued write: E140's
         * 0x20118edc abandons that write if P7_6 is already high. In particular an
         * immediate key-down report can swallow the following key-up or RF gate.
         * The poll is where the CPU explicitly checks for data (0x20119280).
         * E140's parser (0x2011908c) also ends a read burst on class 1, so CW
         * status must precede the S-meter; otherwise P7_6 stays high when the
         * CPU dequeues its next write. Sample the current state here rather
         * than queueing stale key edges. */
        if (++s->polls % SMETER_EVERY == 0 && !s->out_count && !s->out_bytes) {
            if (s->cw) {
                dspfpga_reply(s, dspfpga_cw_feedback(s));
            }
            dspfpga_reply(s, 0x10000000u | (uint32_t)dspfpga_smeter_raw(s) << 16);
            for (unsigned i = 0; i < s->n_repeat; i++) {
                dspfpga_reply(s, s->repeat[i]);
            }
        }
        break;
    }
    if ((w >> 24) == 0xE0 && (w & 0x00fffff8) == 0) {
        unsigned rec = (w >> 1) & 3, half = w & 1;

        dspfpga_reply(s, rec < 3 && !half ? ident_word(s->ident[rec])
                                          : 0xF0000000u | '0' << 16 | '0' << 8 | '0');
    }
}

/*
 * One frame's points, 9-bit raw values: noise around a floor, plus each carrier in the span.
 * Raw levels are 1.6 per dB above a floor of 68 at NOISE_DBM, which puts S9 (-73 dBm) at 151,
 * 111 of 160 on the display at the default REF. A carrier peaks in its own point and leaks
 * 18 a point into three either side, as the fixed carriers drawn before tuning was modelled.
 */
static void dspfpga_scope_build(IC705DspFpgaState *s)
{
    uint16_t p[SCOPE_POINTS + 1];
    double lo = dspfpga_scope_lower_hz(s);
    double step = (double)s->span_hz / (SCOPE_POINTS - 1);
    unsigned i, k;

    for (i = 0; i <= SCOPE_POINTS; i++) {
        s->rng = s->rng * 1103515245u + 12345u;
        p[i] = 62 + ((s->rng >> 16) % 14);
    }
    for (k = 0; k < ARRAY_SIZE(band); k++) {
        int at = lround((band[k].hz - lo) / step);
        int height = 68 + lround((band[k].dbm - NOISE_DBM) * 1.6);

        for (int d = -3; d <= 3; d++) {
            int v = height - 18 * abs(d);

            if (at + d >= 0 && at + d < SCOPE_POINTS && v > p[at + d]) {
                p[at + d] = MIN(v, 0x1ff);
            }
        }
    }
    s->scope_frame[0] = 0x40000000u | (s->scope_tag & 0xf) << 16 | 1 << 8;
    for (k = 0; k < (SCOPE_POINTS + 1) / 2; k++) {
        s->scope_frame[1 + k] = 0x80000000u | (p[2 * k + 1] & 0x1ff) << 17 | (p[2 * k] & 0x1ff) << 8;
    }
    for (k = 1 + (SCOPE_POINTS + 1) / 2; k < ARRAY_SIZE(s->scope_frame); k++) {
        s->scope_frame[k] = 0x80000000u;
    }
}

/* SSIF3 right-slot word, one per DMA'd frame (see the file comment). */
static uint32_t dspfpga_scope_word(void *opaque)
{
    IC705DspFpgaState *s = opaque;
    uint32_t period = (SCOPE_PERIOD_BLOCKS * SCOPE_BLOCK) << s->scope_speed;
    uint32_t pos = s->scope_pos;

    s->scope_pos = (pos + 1) % period;

    if (pos == 0) {
        dspfpga_scope_build(s);
    }
    return pos < SCOPE_FRAME_BLOCKS * SCOPE_BLOCK ? s->scope_frame[pos] : 0;
}

void ic705_dspfpga_attach_scope(DeviceState *dev, Object *audio)
{
    IC705DspFpgaState *s = IC705_DSPFPGA(dev);

    s->audio = audio;
    ic705_audio_set_scope(audio, dspfpga_scope_word, s);
    dspfpga_update_band(s);
}

static uint32_t dspfpga_transfer(SSIPeripheral *dev, uint32_t mosi)
{
    IC705DspFpgaState *s = IC705_DSPFPGA(dev);
    uint8_t miso;

    /* A reply goes out only in a read transfer (MOSI FF FF FF FF), starting at a word boundary. */
    if (!s->out_bytes && !s->in_bytes && (mosi & 0xff) == 0xff && s->out_count) {
        s->out_word = s->outq[s->out_head];
        s->out_head = (s->out_head + 1) % OUTQ;
        s->out_count--;
        s->out_bytes = 4;
    }
    if (s->out_bytes) {
        miso = s->out_word >> (8 * --s->out_bytes);
        if (!s->out_bytes) {
            dspfpga_update_attn(s);
        }
    } else {
        miso = 0;
    }

    s->in_word = s->in_word << 8 | (mosi & 0xff);
    if (++s->in_bytes == 4) {
        dspfpga_command(s, s->in_word);
        s->in_bytes = 0;
        s->in_word = 0;
    }
    return miso;
}

static int dspfpga_set_cs(SSIPeripheral *dev, bool select)
{
    IC705DspFpgaState *s = IC705_DSPFPGA(dev);

    if (select) {
        s->in_bytes = 0;    /* words are aligned to the start of each transfer */
        s->in_word = 0;
    }
    return 0;
}

/* Debug: queue raw reply words ("f0333036,10200000"), to see what the CPU does with a class. */
static void dspfpga_set_inject(Object *obj, const char *value, Error **errp)
{
    IC705DspFpgaState *s = IC705_DSPFPGA(obj);
    g_auto(GStrv) words = g_strsplit(value, ",", -1);

    for (int i = 0; words[i]; i++) {
        dspfpga_reply(s, strtoul(words[i], NULL, 16));
    }
}

/* Debug: words to send again with every S-meter report ("20800000,70001000"; "" stops), for
 * a class whose meaning shows only while it keeps arriving, as a meter's does. */
static void dspfpga_set_repeat(Object *obj, const char *value, Error **errp)
{
    IC705DspFpgaState *s = IC705_DSPFPGA(obj);
    g_auto(GStrv) words = g_strsplit(value, ",", -1);

    s->n_repeat = 0;
    for (int i = 0; words[i] && s->n_repeat < ARRAY_SIZE(s->repeat); i++) {
        if (*words[i]) {
            s->repeat[s->n_repeat++] = strtoul(words[i], NULL, 16);
        }
    }
}

static void dspfpga_init(Object *obj)
{
    IC705DspFpgaState *s = IC705_DSPFPGA(obj);

    /* Until the CPU says otherwise: where the radio starts, and the default +-25 kHz span. */
    s->rx_hz = 14100000;
    s->span_hz = 50000;
    qdev_init_gpio_in_named(DEVICE(obj), dspfpga_pa_pin, "pa", 3);
    object_property_add_str(obj, "inject", NULL, dspfpga_set_inject);
    object_property_add_str(obj, "repeat", NULL, dspfpga_set_repeat);
}

/*
 * The identity records each release expects differ (705E110 "3.00/3.00/3.00", 705E140
 * "3.06/3.00/3.00", the J108 and J109 releases "1.11/1.01/0.10" and "1.15/1.01/0.10"; the
 * .dat header carries them, and build_flash.py passes them as "version"). Unset, the model
 * answers 705E140's, as it always has. '/' separates them because ',' is QEMU's option
 * separator.
 */
static void dspfpga_realize(SSIPeripheral *dev, Error **errp)
{
    IC705DspFpgaState *s = IC705_DSPFPGA(dev);
    g_auto(GStrv) rec = g_strsplit(s->version ? s->version : "3.06/3.00/3.00", "/", -1);

    for (int i = 0; i < 3; i++) {
        if (!rec[i] || strlen(rec[i]) != 4 || rec[i][1] != '.') {
            error_setg(errp, "ic705-dspfpga: version must be three X.YZ records separated "
                       "by '/', not '%s'", s->version);
            return;
        }
        pstrcpy(s->ident[i], sizeof(s->ident[i]), rec[i]);
    }
    qdev_init_gpio_out_named(DEVICE(dev), &s->attn, "attn", 1);
}

/* The ADC model starts every channel at mid-scale, which on FORL reads as a PA putting out
 * full power whenever the firmware looks: start from "not transmitting". */
static void dspfpga_reset(DeviceState *dev)
{
    IC705DspFpgaState *s = IC705_DSPFPGA(dev);

    s->tx = false;
    s->rx_open = false;
    s->tx_drive = 0;
    if (s->audio) {
        ic705_audio_reset_output(s->audio);
    }
    s->apc = 0;
    s->pa_data = s->pa_clock = false;
    s->pa_cs = true;
    s->pa_word = 0;
    s->pa_bits = 0;
    s->cw = false;
    s->cw_element = false;
    s->cw_rf = false;
    dspfpga_tx_update(s);
}

static const Property dspfpga_props[] = {
    DEFINE_PROP_LINK("adc", IC705DspFpgaState, adc, TYPE_DEVICE, Object *),
    DEFINE_PROP_LINK("subcpu", IC705DspFpgaState, subcpu, TYPE_DEVICE, Object *),
    DEFINE_PROP_STRING("version", IC705DspFpgaState, version),
};

static void dspfpga_class_init(ObjectClass *oc, const void *data)
{
    SSIPeripheralClass *k = SSI_PERIPHERAL_CLASS(oc);
    DeviceClass *dc = DEVICE_CLASS(oc);

    device_class_set_props(dc, dspfpga_props);
    device_class_set_legacy_reset(dc, dspfpga_reset);
    k->realize = dspfpga_realize;
    k->transfer = dspfpga_transfer;
    k->set_cs = dspfpga_set_cs;
    k->cs_polarity = SSI_CS_HIGH;
}

static const TypeInfo dspfpga_info = {
    .name          = TYPE_IC705_DSPFPGA,
    .parent        = TYPE_SSI_PERIPHERAL,
    .instance_size = sizeof(IC705DspFpgaState),
    .instance_init = dspfpga_init,
    .class_init    = dspfpga_class_init,
};

static void dspfpga_register_types(void)
{
    type_register_static(&dspfpga_info);
}

type_init(dspfpga_register_types)
