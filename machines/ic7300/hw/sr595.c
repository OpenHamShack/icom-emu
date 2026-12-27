/*
 * IC-7300 port-2 serial bus: the 74AHC595 latches behind the band switching, and the
 * R2A20169SA DAC that sets the transmitter's levels.
 *
 * Port-2 serial shift-register bus (2026-09-23, from the user's schematic
 * reading): MDAT (P2_0) = SI, MCK (P2_1) = SCK, DRESH (P2_7) = /G, latch
 * strobes MSTB1 (P2_2) -> IC1301-IC1303 (3x SN74AHC595 in series, RF-unit
 * band-pass filters etc.), PSTB (P2_5) -> IC751 (PA-unit LPF relays), MSTB2
 * (P2_3) -> IC141 (main-unit 74AHC595: AFONS/SPS/UMODS/USQLS/ASQLS/HTRAS) and DSTB
 * (P2_4) -> IC121, an R2A20169SA serial DAC rather than a shift register (IC-7300
 * Service Manual S-15218XZ-C1, pp. 63, 69, 73; checked 2026-11-23). The
 * firmware streams it by DMA (FUN_200b5dc0 -> FUN_200b5c60 writes one PSR2
 * word per half clock, MSB first).
 *
 * 2026-11-21: moved out of hw/rza1/gpio.c, where it ran on every radio, into a board device
 * on the GPIO's "port2" lines. Inputs, in order: MDAT, MCK, MSTB1, MSTB2, DSTB, PSTB, DRESH;
 * the machine wires them to P2_0..P2_5 and P2_7.
 *
 * 2026-11-23: the latches now hold state that other models read, rather than only being
 * logged (RZA1H_DEBUG=sr595 still logs each strobe, decoded):
 *
 *   - Every chip on the bus sees every clock, so one shift register stands for all of
 *     them, and a strobe copies its tail into that chip: 24 bits for the RF unit's chain,
 *     8 for IC141 and IC751, 12 for the DAC. The last bit clocked in lands on QA of the
 *     595 nearest the CPU (bit 0 here), as a 595 chain does; for the RF unit that puts
 *     B0S-B7S in IC1301 (QA-QH), IC1302 next and IC1303 (NASBS ... HATOFS) at the far end,
 *     which is what the band filters the firmware selects say (B7S at 14 MHz).
 *   - DRESH is /G on every 595 (pp. 63, 69, 73): while it is high their outputs float and
 *     read here as all off. The DAC has no output enable and ignores it.
 *   - IC121 (R2A20169SA, 12 channels, 8 bits): Renesas' datasheet (R03DS0020EJ0300, "Digital
 *     Data Format") gives a 12-bit frame, D11 first, D11-D8 the channel and D7-D0 the code,
 *     loaded on LD high; channel select code D8 D9 D10 D11 = 0001 is Ao1 ... 1100 is Ao12,
 *     i.e. D11 is the channel's least significant bit. The firmware agrees: at power-on it
 *     zeroes the twelve channels in the order 8, 4, C, 2, A, 6, E, 1, 9, 5, D, 3 as it
 *     clocks them, which is 1 to 12 read that way. Output = (code + 1) / 256 of VrefU - VrefL
 *     (code 255 = VrefU); VrefU is the 5 V rail and VrefL ground on this board.
 *   - The DAC's outputs, from the schematic (p. 63; the 100 ohm arrays R121-R123):
 *       Ao1 HFID1V, Ao2 HFID2V   PA final bias (Q131/Q132 idling)
 *       Ao3 DIDV                 drive amplifier bias (Q121)
 *       Ao4 IREFV                the tuner's impedance-comparator reference (tuner.c)
 *       Ao5 POCV                 the power set point: the RF unit's APC amplifier (IC1501,
 *                                p. 69) compares it through D1561 with the forward power
 *                                detector (FORLP) and the ALC holds the two equal
 *       Ao6 ICCV                 the drain-current limit, against IDL (same op-amp pair)
 *       Ao7 FANV                 fan speed (buffered by IC125B)
 *       Ao8 BANV                 to the [ACC] socket (BAND voltage, through IC791)
 *       Ao9 REFV                 the reference oscillator's trim: through R1201 (33k) to
 *                                X1201's VCONT, so the 41.344 MHz master clock (SM p. 67;
 *                                the REF ADJUST setting). Earlier read as a reflected-power
 *                                reference; the Icom Docs session caught it on the schematic.
 *       Ao10 DRIV                drive level, buffered by IC125A to the RF unit
 *       Ao11, Ao12               test points CP122 and CP121
 *     What the firmware writes (v1.42, 2026-11-23): all twelve zeroed at power-on, then BANV
 *     and POCV; POCV every time RF POWER changes (through the calibration at adjustment
 *     block +0x24, see dsp.c: RF POWER 13/128/255 of 255 gives POCV 51/181/255 with the
 *     emulator's EEPROM image) and 0 for a tune; FANV on each key-up and a few seconds after (114, 76, 0); IREFV during a tune.
 *     The rest are written too, but only when their code changes, and with the tracked
 *     EEPROM image's adjustment items at 0 most never do (2026-12-27; seeded, see
 *     notes/ic7300-signal-chain.md "What the firmware writes to IC121"): HFID1V/HFID2V/DIDV
 *     at each key-down (adjustment block +0x94..+0x96) and 0 at key-up, DRIV and ICCV per
 *     band and RF POWER, REFV from REF Adjust (REF OSC in ADJUST MODE). Nothing here reads
 *     them; they are kept for the "dac" property.
 *
 * Bit names, with the firmware's behaviour seen at 14.1 MHz where it settles a reading:
 *   MSTB1, IC1301 QA-QH: B0S-B7S, the receive/transmit band-pass filters (B7S = 10-14.99 MHz);
 *          IC1302: B8S-B11S, B11TXS, B12S, B12TXS (the 50 and 70 MHz transmit variants);
 *          IC1303: NASBS (set while the tuner is switched on, in receive and transmit;
 *          it switches part of the APC's reference in the RF unit, p. 69), AMS,
 *          HPR2S/HPR1S (preamp 2/1; P.AMP1 sets HPR1S), HPOFS (preamp off, set while
 *          transmitting), HATTS/HATOFS (attenuator in/out).
 *   MSTB2, IC141: AFONS, SPS, UMODS, USQLS, ASQLS, HTRAS (QA-QF; QG/QH unused). Receive
 *          sets AFONS SPS USQLS ASQLS HTRAS; transmit clears ASQLS and HTRAS.
 *   PSTB, IC751: L1S-L7S, the PA's low-pass filters (bit 3 = 7.3-14.35 MHz at 14.1 MHz).
 * Nothing here switches the TX/RX relay (RL801): that is the PA's own key line.
 */

#include "qemu/osdep.h"
#include "hw/core/qdev.h"
#include "qapi/error.h"
#include "qemu/module.h"
#include "qom/object.h"

#include "rza1h_debug.h"
#include "ic7300.h"

OBJECT_DECLARE_SIMPLE_TYPE(IC7300Sr595State, IC7300_SR595)

enum { SR_MDAT, SR_MCK, SR_MSTB1, SR_MSTB2, SR_DSTB, SR_PSTB, SR_DRESH, SR_NUM_IN };

struct IC7300Sr595State {
    DeviceState parent_obj;
    uint32_t shift;
    uint8_t level;               /* last level of each input, bit = enum above */
    uint32_t latch[IC7300_NUM_LATCHES];
    /* [1..12] = Ao1..Ao12, as the datasheet numbers them. Zero at power-on, as the DAC's
     * own reset leaves them; nothing resets this device (it hangs off no bus), which only
     * matters until the firmware's first load, and it reloads everything at boot. */
    uint8_t dac[13];
};

static const char *const sr_mstb1_names[24] = {
    "B0S", "B1S", "B2S", "B3S", "B4S", "B5S", "B6S", "B7S",
    "B8S", "B9S", "B10S", "B11S", "B11TXS", "B12S", "B12TXS", NULL,
    "NASBS", "AMS", "HPR2S", "HPR1S", "HPOFS", "HATTS", "HATOFS", NULL,
};
static const char *const sr_mstb2_names[8] = {
    "AFONS", "SPS", "UMODS", "USQLS", "ASQLS", "HTRAS", NULL, NULL,
};
static const char *const sr_pstb_names[8] = {
    "LPF0.03-2", "LPF2-4", "LPF4-7.3", "LPF7.3-14.35", "LPF14.35-21.45",
    "LPF21.45-33", "LPF33-76", NULL,
};
static const char *const dac_names[13] = {
    NULL, "HFID1V", "HFID2V", "DIDV", "IREFV", "POCV", "ICCV", "FANV", "BANV", "REFV",
    "DRIV", "CP122", "CP121",
};

static const struct {
    const char *strobe;
    int bits;
    const char *const *names;
} latch_info[IC7300_NUM_LATCHES] = {
    [IC7300_MSTB1] = { "MSTB1(IC1301-1303)", 24, sr_mstb1_names },
    [IC7300_MSTB2] = { "MSTB2(IC141)", 8, sr_mstb2_names },
    [IC7300_PSTB] = { "PSTB(IC751)", 8, sr_pstb_names },
};

static void latch_describe(uint32_t v, int nbits, const char *const *names, char *buf,
                           size_t n)
{
    for (int i = 0; i < nbits; i++) {
        if ((v >> i & 1) && names[i]) {
            g_strlcat(buf, " ", n);
            g_strlcat(buf, names[i], n);
        }
    }
}

uint32_t ic7300_bus_latch(DeviceState *dev, IC7300Latch which)
{
    IC7300Sr595State *s = IC7300_SR595(dev);

    /* /G high: the 595s' outputs float, which every load on them reads as off */
    return (s->level & 1 << SR_DRESH) ? 0 : s->latch[which];
}

uint8_t ic7300_bus_dac(DeviceState *dev, int ao)
{
    return ao >= 1 && ao <= 12 ? IC7300_SR595(dev)->dac[ao] : 0;
}

/* R2A20169SA: the frame's 4-bit channel field arrives least significant bit first */
static void dac_load(IC7300Sr595State *s)
{
    uint32_t w = s->shift & 0xfff;
    int ch = (w >> 11 & 1) | (w >> 9 & 2) | (w >> 7 & 4) | (w >> 5 & 8);

    if (ch < 1 || ch > 12) {     /* "don't care" codes: no channel is loaded */
        rza1h_debug("sr595", "DSTB frame %03x: channel code %d selects nothing", w, ch);
        return;
    }
    s->dac[ch] = w & 0xff;
    rza1h_debug("sr595", "DSTB(IC121) Ao%d %s = %u", ch, dac_names[ch], w & 0xff);
}

static void sr595_set(void *opaque, int n, int level)
{
    IC7300Sr595State *s = IC7300_SR595(opaque);
    bool rise = level && !(s->level & (1 << n));
    IC7300Latch which;

    s->level = level ? s->level | (1 << n) : s->level & ~(1 << n);
    if (!rise) {
        return;
    }
    switch (n) {
    case SR_MCK:                 /* shift in MDAT */
        s->shift = s->shift << 1 | (s->level & 1);
        return;
    case SR_DSTB:
        dac_load(s);
        return;
    case SR_MSTB1:
        which = IC7300_MSTB1;
        break;
    case SR_MSTB2:
        which = IC7300_MSTB2;
        break;
    case SR_PSTB:
        which = IC7300_PSTB;
        break;
    default:
        return;
    }
    s->latch[which] = s->shift & ((1u << latch_info[which].bits) - 1);
    if (rza1h_debug_enabled("sr595")) {
        char line[256] = "";

        latch_describe(s->latch[which], latch_info[which].bits, latch_info[which].names,
                       line, sizeof(line));
        rza1h_debug("sr595", "%s latch %0*x:%s", latch_info[which].strobe,
                    (latch_info[which].bits + 3) / 4, s->latch[which], line);
    }
}

/* "latches": each latch's outputs by name, e.g. "MSTB1=B7S,HPR1S,HATOFS MSTB2=... PSTB=..."
 * (empty after "=" when nothing is on), as the loads see them (DRESH included) */
static char *sr595_get_latches(Object *obj, Error **errp)
{
    GString *out = g_string_new("");

    for (int i = 0; i < IC7300_NUM_LATCHES; i++) {
        char line[256] = "";

        latch_describe(ic7300_bus_latch(DEVICE(obj), i), latch_info[i].bits,
                       latch_info[i].names, line, sizeof(line));
        g_strdelimit(line + 1, " ", ',');
        g_string_append_printf(out, "%s%.*s=%s", i ? " " : "",
                               (int)strcspn(latch_info[i].strobe, "("), latch_info[i].strobe,
                               line[0] ? line + 1 : "");
    }
    return g_string_free(out, false);
}

/* "dac": IC121's twelve codes by net name, "HFID1V=0 HFID2V=0 ... CP121=0" */
static char *sr595_get_dac(Object *obj, Error **errp)
{
    IC7300Sr595State *s = IC7300_SR595(obj);
    GString *out = g_string_new("");

    for (int ch = 1; ch <= 12; ch++) {
        g_string_append_printf(out, "%s%s=%u", ch > 1 ? " " : "", dac_names[ch], s->dac[ch]);
    }
    return g_string_free(out, false);
}

static void sr595_init(Object *obj)
{
    qdev_init_gpio_in(DEVICE(obj), sr595_set, SR_NUM_IN);
    object_property_add_str(obj, "latches", sr595_get_latches, NULL);
    object_property_add_str(obj, "dac", sr595_get_dac, NULL);
}

static const TypeInfo sr595_info = {
    .name          = TYPE_IC7300_SR595,
    .parent        = TYPE_DEVICE,
    .instance_size = sizeof(IC7300Sr595State),
    .instance_init = sr595_init,
};

static void sr595_register_types(void)
{
    type_register_static(&sr595_info);
}

type_init(sr595_register_types)
