/*
 * IC-7300 internal antenna tuner unit (2026-11-23).
 *
 * Until now nothing answered on the tuner's lines, and with the [TUNER] jack's TCON input
 * also left low (ic7300.c) the firmware took every TUNER press for an external AH-4. This is
 * the unit as the service manual draws it (IC-7300 Service Manual S-15218XZ-C1, TUNER-1
 * p. 70, TUNER-2 p. 71, the main CPU's pins p. 64), driven by the firmware through the real
 * serial path and answering through the real detector lines.
 *
 * The CPU side (confirmed: schematic, plus v1.42's own driver):
 *   - TCLK (P7_3) and TDAT (P7_4) are SCIF7 in clocked synchronous mode
 *     (tuner_relay_serial_bus_init, 0x200b3a30, writes SCSMR7 = 0x80), so the data arrives
 *     here as SCIF7's transmitted bytes, least significant bit first. The firmware sends two
 *     bytes per chip; the first four bits fall off the end of the 12-bit register.
 *   - TSTB1 (P7_1), TSTB2 (P7_2), TSTB3 (P7_5), TSTB4 (P7_6) latch IC2811, IC2821, IC2831 and
 *     IC2841, four BU2092FV 12-bit serial-in, open-drain-out drivers. TOE (P7_7) is their
 *     shared OE: high = every output off (Rohm's datasheet; R2814 pulls it up, so the coils
 *     stay quiet while the CPU is in reset).
 *   - BU2092: DATA11 is clocked in first and lands on Q11, so the last bit is Q0; a latch bit
 *     of 0 turns its output on (sinks), 1 leaves it off.
 *   - Each output drives one coil of a two-coil latching relay (EC2-9TNU), Q2k the set coil
 *     and Q2k+1 the reset coil of relay k on that chip (the N...S / N...R nets, p. 71):
 *       IC2811: NL0 .. NL5      IC2821: NL6 .. NL9, NC1, NC2
 *       IC2831: NC3 .. NC8      IC2841: NC9, NCIN, NCOUT, NCRED, NATT1, NATT2
 *     The firmware pulses a coil for 10 ms (latch, wait, latch all-ones) and keys the
 *     NATT pair the whole time it transmits; at power-on and when the tuner is switched on
 *     it pulses every reset coil (0x555 into each chip).
 *   - The unit answers on PHASEI (P7_8) and IMPI (P7_9), two comparators (IC1701), and on
 *     TPWRL (AN6) and SWRL (AN7) through the IC1901 buffers. The firmware samples all four
 *     at 0x2002c7d0 (AN6 -> +0x64, AN7 -> +0x68, P7_8 -> +0x6a bit 0, P7_9 -> bit 1 of its
 *     tuner state at 0x203d9d18) and sets IMPI's threshold through IREFV, DAC channel Ao4.
 *
 * The network (schematic, p. 71): nine series coils L2011-L2091 (NL1-NL9), each shorted
 * by its relay when reset; nine shunt capacitors (NC1-NC9) on a common bus that NCIN
 * connects to the transmitter side and NCOUT to the antenna side; NL0 (RL2211/RL2221) puts
 * a short coax (W2001) across the coils after L2011. The capacitors are drawn as series or
 * parallel pairs that make a binary ladder: 18+18 p in series = 9 p, 39+33 = 17.9 p,
 * 82+68 = 37 p, 150+150 = 75 p, 150 p, 150||150 = 300 p, 270||330 = 600 p, 1200 p,
 * 1.2n||1.2n = 2400 p. The firmware drives the relays as binary counters, the coil index
 * on NL1.. (NL0 only for index 0 on HF) and the capacitor index on NC1.. (0x2002bea4).
 *
 * Inferred, not in the manual (the coil values are not printed, only part numbers):
 *   - the coils are a binary ladder too, L2011 = 0.05 uH up to 12.8 uH for L2091 (25.5 uH
 *     in all), which covers the IC-7300's 3:1 range from 1.8 to 54 MHz;
 *   - set = in circuit, for coils (a reset relay shorts its coil, so all-reset is "through")
 *     and for the capacitor relays; NCRED adds C2281/C2282 (56 p + 56 p in series, 28 p) at
 *     the antenna side; NATT1+NATT2 put a 6 dB pad between the PA and the network;
 *   - the detectors: TPWRL = 629 counts at 10 W, as the square root of power (629 is the
 *     middle of the three points the firmware's own threshold tables are built on, for HF,
 *     0x2018d83e); SWRL = 3.37 |Gamma|^2 TPWRL, a square-law reflected-power detector, which
 *     puts the firmware's thresholds (0x2018d878: 17/93/157/180/486/530/786 at TPWRL 629)
 *     at SWR 1.2/1.5/1.75/1.8/2.8/3.0/4.0 -- 3:1 being where it refuses to start, as the
 *     manual's 3:1 matching range says; PHASEI = 1 when the network's input looks
 *     inductive; IMPI = 1 when |Zin| is above the impedance IREFV sets, where IREFV code
 *     = IREF_CAL (from the "Tune IREFV" adjustment, EEPROM adjustment block +0xa3, made
 *     128 in build_riic_eeprom_image.py) at 50 ohms and TPWRL 629. The firmware scales
 *     the code by TPWRL itself (0x2002c82c), so only the ratio matters. The two
 *     comparators' polarities are the physically obvious reading of the net names; v1.42's
 *     search converges with them on every load tuner_check.py tries, which is the only
 *     evidence for them.
 *   - the detectors see the network's input and the PA's forward power, pad or no pad.
 * The antenna is a fixed complex impedance per band ("antenna-load").
 */

#include "qemu/osdep.h"
#include "qapi/error.h"
#include "hw/core/irq.h"
#include "hw/core/qdev.h"
#include "hw/core/qdev-properties.h"
#include "qemu/module.h"
#include "qom/object.h"
#include <math.h>

#include "rz_a1h.h"
#include "rza1h_debug.h"
#include "ic7300.h"

OBJECT_DECLARE_SIMPLE_TYPE(IC7300TunerState, IC7300_TUNER)

enum { TU_TSTB1, TU_TSTB2, TU_TSTB3, TU_TSTB4, TU_TOE, TU_NUM_IN };
enum { R_NL0 = 0, R_NL1 = 1, R_NC1 = 10, R_NC9 = 18, R_CIN, R_COUT, R_RED, R_ATT1, R_ATT2,
       NUM_RELAYS };

#define L1_HENRY        0.05e-6
#define RED_FARAD       28e-12
#define PAD_GAMMA       0.25        /* a 6 dB pad: |Gamma| through it and back */
#define TPWRL_10W       629.0       /* AN6 counts at 10 W (see the file comment) */
#define SWRL_K          3.37        /* SWRL = K |Gamma|^2 TPWRL */
#define IREF_CAL        128.0       /* IREFV code at 50 ohms and TPWRL 629 */
#define MAX_LOADS       16

static const double nc_farad[9] = {
    9e-12, 17.875e-12, 37.17e-12, 75e-12, 150e-12, 300e-12, 600e-12, 1200e-12, 2400e-12,
};
static const char *const relay_names[NUM_RELAYS] = {
    "NL0", "NL1", "NL2", "NL3", "NL4", "NL5", "NL6", "NL7", "NL8", "NL9",
    "NC1", "NC2", "NC3", "NC4", "NC5", "NC6", "NC7", "NC8", "NC9",
    "NCIN", "NCOUT", "NCRED", "NATT1", "NATT2",
};

typedef struct { double re, im; } Cx;

static Cx cx_add(Cx a, Cx b) { return (Cx){ a.re + b.re, a.im + b.im }; }
static Cx cx_mul(Cx a, Cx b) { return (Cx){ a.re * b.re - a.im * b.im, a.re * b.im + a.im * b.re }; }
static Cx cx_inv(Cx a)
{
    double d = a.re * a.re + a.im * a.im;

    return d > 0 ? (Cx){ a.re / d, -a.im / d } : (Cx){ 1e30, 0 };
}
static double cx_abs(Cx a) { return hypot(a.re, a.im); }

/* a shunt admittance y across impedance z */
static Cx cx_shunt(Cx z, Cx y) { return cx_inv(cx_add(cx_inv(z), y)); }

struct IC7300TunerState {
    DeviceState parent_obj;
    DeviceState *bus;            /* "bus": the port-2 serial bus, for IREFV */
    Object *adc;
    qemu_irq phasei, impi;

    uint16_t shift;              /* the four BU2092s' common shift register */
    uint16_t latch[4];
    uint8_t level;               /* TSTB1..4, TOE */
    bool relay[NUM_RELAYS];      /* true = set */
    uint64_t pulses;             /* coil pulses that changed a relay */

    /* "antenna-load" */
    char *load_spec;
    int nloads;
    double load_mhz[MAX_LOADS];  /* from this frequency up, until the next entry */
    Cx load_z[MAX_LOADS];
    Cx load_default;

    /* the last rf() step, for "status" */
    double freq_hz, fwd_w;
    Cx zin;
    double gamma, an6, an7;
    bool out_phase, out_imp;
};

/* Each output that is on and enabled pulses its coil; a relay whose two coils are both
 * pulsed stays where it was (the firmware never does it). */
static void tuner_coils(IC7300TunerState *s)
{
    if (s->level & 1 << TU_TOE) {
        return;
    }
    for (int c = 0; c < 4; c++) {
        for (int k = 0; k < 6; k++) {
            bool set = !(s->latch[c] >> (2 * k) & 1), reset = !(s->latch[c] >> (2 * k + 1) & 1);
            int r = c * 6 + k;

            if (set != reset && s->relay[r] != set) {
                s->relay[r] = set;
                s->pulses++;
                rza1h_debug("tuner", "%s %s", relay_names[r], set ? "set" : "reset");
            }
        }
    }
}

static void tuner_set(void *opaque, int n, int level)
{
    IC7300TunerState *s = IC7300_TUNER(opaque);
    bool rise = level && !(s->level & 1 << n);

    s->level = level ? s->level | 1 << n : s->level & ~(1 << n);
    if (n <= TU_TSTB4 && rise) {
        s->latch[n] = s->shift & 0xfff;
        rza1h_debug("tuner", "TSTB%d latch %03x", n + 1, s->latch[n]);
    }
    tuner_coils(s);
}

/* SCIF7 in clocked synchronous mode: TDAT, least significant bit first */
static void tuner_tx(Object *peer, uint8_t byte)
{
    IC7300TunerState *s = IC7300_TUNER(peer);

    for (int i = 0; i < 8; i++) {
        s->shift = (s->shift << 1 | (byte >> i & 1)) & 0xfff;
    }
}

static Cx tuner_load(IC7300TunerState *s, double mhz)
{
    Cx z = s->load_default;
    double best = -1;

    for (int i = 0; i < s->nloads; i++) {
        if (s->load_mhz[i] <= mhz && s->load_mhz[i] > best) {
            best = s->load_mhz[i];
            z = s->load_z[i];
        }
    }
    return z;
}

/* The network's input impedance at freq_hz, as its relays stand now. */
static Cx tuner_zin(IC7300TunerState *s, double freq_hz)
{
    double w = 2 * M_PI * MAX(freq_hz, 1e5), l = 0, c = 0;
    Cx z = tuner_load(s, freq_hz / 1e6), yc;
    bool cin = s->relay[R_CIN], cout = s->relay[R_COUT];

    for (int k = 1; k <= 9; k++) {
        /* NL0 puts the coax across NL2..NL9; L2011 (NL1) is outside it */
        if (s->relay[R_NL0 + k] && (k == 1 || !s->relay[R_NL0])) {
            l += L1_HENRY * (1 << (k - 1));
        }
    }
    for (int k = 0; k < 9; k++) {
        c += s->relay[R_NC1 + k] ? nc_farad[k] : 0;
    }
    yc = (Cx){ 0, w * c };
    if (s->relay[R_RED]) {
        z = cx_shunt(z, (Cx){ 0, w * RED_FARAD });
    }
    if (cin && cout) {
        /* both ends on one bus: the bus shorts the coils, the capacitors hang across */
        return cx_shunt(z, yc);
    }
    if (cout) {
        z = cx_shunt(z, yc);
    }
    z = cx_add(z, (Cx){ 0, w * l });
    if (cin) {
        z = cx_shunt(z, yc);
    }
    return z;
}

static void tuner_set_adc(IC7300TunerState *s, int ch, double v)
{
    char name[4] = { 'c', 'h', '0' + ch, 0 };

    if (s->adc) {
        object_property_set_uint(s->adc, name, lrint(MIN(MAX(v, 0), 1023)), &error_abort);
    }
}

double ic7300_tuner_rf(DeviceState *dev, double freq_hz, double fwd_w)
{
    IC7300TunerState *s = IC7300_TUNER(dev);
    Cx zin = tuner_zin(s, freq_hz);
    Cx num = { zin.re - 50, zin.im }, den = { zin.re + 50, zin.im };
    double gamma = cx_abs(cx_mul(num, cx_inv(den)));
    double an6 = fwd_w > 0 ? TPWRL_10W * sqrt(fwd_w / 10) : 0;
    double zabs = cx_abs(zin);
    double imp = IREF_CAL * an6 / TPWRL_10W * 2 * zabs / (zabs + 50);
    double irefv = s->bus ? ic7300_bus_dac(s->bus, IC7300_DAC_IREFV) : 0;
    bool phase = an6 > 0 && zin.im > 0;
    bool high = an6 > 0 && imp > irefv;

    s->freq_hz = freq_hz;
    s->fwd_w = fwd_w;
    s->zin = zin;
    s->gamma = gamma;
    s->an6 = an6;
    s->an7 = SWRL_K * gamma * gamma * an6;
    tuner_set_adc(s, 6, s->an6);
    tuner_set_adc(s, 7, s->an7);
    if (phase != s->out_phase) {
        s->out_phase = phase;
        qemu_set_irq(s->phasei, phase);
    }
    if (high != s->out_imp) {
        s->out_imp = high;
        qemu_set_irq(s->impi, high);
    }
    return s->relay[R_ATT1] && s->relay[R_ATT2] ? gamma * PAD_GAMMA : gamma;
}

/* "R", "R+Xj" or "R-Xj", ohms */
static bool tuner_parse_z(const char *p, Cx *z)
{
    char *end;

    z->re = g_ascii_strtod(p, &end);
    z->im = 0;
    if (end == p || !(z->re > 0 && z->re < 1e5)) {
        return false;
    }
    if (*end == '+' || *end == '-') {
        p = end;
        z->im = g_ascii_strtod(p, &end);
        if (end == p || *end++ != 'j') {
            return false;
        }
    }
    return *end == 0 && fabs(z->im) < 1e5;
}

static char *tuner_get_load(Object *obj, Error **errp)
{
    return g_strdup(IC7300_TUNER(obj)->load_spec);
}

/*
 * "antenna-load": the antenna's impedance, "R+Xj" ohms on every band, or a comma-separated
 * list "60, 7=30-25j, 14=85+40j": an entry MHZ=Z applies from MHZ up to the next entry's
 * frequency, the bare one below the first.
 */
static void tuner_set_load(Object *obj, const char *v, Error **errp)
{
    IC7300TunerState *s = IC7300_TUNER(obj);
    g_auto(GStrv) parts = g_strsplit(v, ",", -1);
    Cx def = { 50, 0 }, z[MAX_LOADS];
    double mhz[MAX_LOADS];
    int n = 0;

    for (int i = 0; parts[i]; i++) {
        char *p = g_strstrip(parts[i]), *eq = strchr(p, '='), *end;
        Cx zz;

        if (!*p) {
            continue;
        }
        if (eq) {
            *eq = 0;
            if (n == MAX_LOADS) {
                error_setg(errp, "antenna-load: at most %d bands", MAX_LOADS);
                return;
            }
            mhz[n] = g_ascii_strtod(p, &end);
            if (end == p || *end || mhz[n] < 0 || !tuner_parse_z(eq + 1, &zz)) {
                error_setg(errp, "antenna-load: '%s=%s' is not MHZ=R+Xj", p, eq + 1);
                return;
            }
            z[n++] = zz;
        } else if (tuner_parse_z(p, &zz)) {
            def = zz;
        } else {
            error_setg(errp, "antenna-load: '%s' is not R, R+Xj or R-Xj ohms", p);
            return;
        }
    }
    s->load_default = def;
    s->nloads = n;
    memcpy(s->load_mhz, mhz, sizeof(mhz[0]) * n);
    memcpy(s->load_z, z, sizeof(z[0]) * n);
    g_free(s->load_spec);
    s->load_spec = g_strdup(v);
}

void ic7300_tuner_set_swr(DeviceState *dev, double swr)
{
    g_autofree char *spec = g_strdup_printf("%.4g", 50 * swr);

    tuner_set_load(OBJECT(dev), spec, &error_abort);
}

/* "status": the relays that are set, the network and the detectors at the last step */
static char *tuner_get_status(Object *obj, Error **errp)
{
    IC7300TunerState *s = IC7300_TUNER(obj);
    GString *out = g_string_new("relays=");
    int lidx = 0, cidx = 0;
    double swr = s->gamma < 1 ? (1 + s->gamma) / (1 - s->gamma) : 99;

    for (int r = 0, first = 1; r < NUM_RELAYS; r++) {
        if (s->relay[r]) {
            g_string_append_printf(out, "%s%s", first ? "" : ",", relay_names[r]);
            first = 0;
        }
    }
    for (int k = 1; k <= 9; k++) {
        lidx |= s->relay[R_NL0 + k] << (k - 1);
        cidx |= s->relay[R_NC1 + k - 1] << (k - 1);
    }
    g_string_append_printf(out, " l=%d c=%d freq=%.0f fwd=%.1fW zin=%.1f%+.1fj swr=%.2f "
                           "tpwrl=%.0f swrl=%.0f phasei=%d impi=%d pulses=%" PRIu64,
                           lidx, cidx, s->freq_hz, s->fwd_w, s->zin.re, s->zin.im, swr,
                           s->an6, s->an7, s->out_phase, s->out_imp, s->pulses);
    return g_string_free(out, false);
}

static void tuner_realize(DeviceState *dev, Error **errp)
{
    IC7300TunerState *s = IC7300_TUNER(dev);

    /* AN6/AN7 belong to the SoC's one ADC (found by type, as dsp.c finds it for AN0-AN5) */
    s->adc = object_resolve_path_type("", TYPE_RZA1H_ADC, NULL);
    tuner_set_adc(s, 6, 0);
    tuner_set_adc(s, 7, 0);
}

static void tuner_init(Object *obj)
{
    IC7300TunerState *s = IC7300_TUNER(obj);

    qdev_init_gpio_in(DEVICE(obj), tuner_set, TU_NUM_IN);
    qdev_init_gpio_out_named(DEVICE(obj), &s->phasei, "phasei", 1);
    qdev_init_gpio_out_named(DEVICE(obj), &s->impi, "impi", 1);
    /* TOE idles high (R2814): outputs off until the CPU drives it */
    s->level = 1 << TU_TOE;
    s->zin = (Cx){ 50, 0 };
    /* 60 ohms: SWR 1.2, what dsp.c's antenna-swr defaulted to before there was a tuner */
    tuner_set_load(obj, "60", &error_abort);
    object_property_add_str(obj, "antenna-load", tuner_get_load, tuner_set_load);
    object_property_add_str(obj, "status", tuner_get_status, NULL);
}

static const Property tuner_properties[] = {
    DEFINE_PROP_LINK("bus", IC7300TunerState, bus, TYPE_DEVICE, DeviceState *),
};

static void tuner_class_init(ObjectClass *oc, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(oc);
    RZA1HScifPeerClass *pc = RZA1H_SCIF_PEER_CLASS(oc);

    dc->realize = tuner_realize;
    device_class_set_props(dc, tuner_properties);
    pc->tx = tuner_tx;
}

static const TypeInfo tuner_info = {
    .name          = TYPE_IC7300_TUNER,
    .parent        = TYPE_DEVICE,
    .instance_size = sizeof(IC7300TunerState),
    .instance_init = tuner_init,
    .class_init    = tuner_class_init,
    .interfaces    = (const InterfaceInfo[]) {
        { TYPE_RZA1H_SCIF_PEER },
        { }
    },
};

static void tuner_register_types(void)
{
    type_register_static(&tuner_info);
}

type_init(tuner_register_types)
