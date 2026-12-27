/*
 * IC-7300 controls for the shared front-panel control socket (hw/parts/fpctl.c).
 *
 * This file is the 7300's half: which controls exist, and how each one acts. Keys, encoders,
 * pots and touch are the front CPU's report (frontpanel.c, through ic7300.h); POWER is the
 * machine's power key (pwrk-hold-ms / pwrk-pressed); PTT is the TRANSMIT key, pushed until
 * the radio is in the state asked for (see ic7300_fp_ptt). The byte-level verbs the socket
 * has always taken here (get, w, bit, add8, add16, hold OFF BIT MS) still work: fpctl.c hands
 * any verb it doesn't know to "extra", and frontpanel.c answers them as before. "status" is
 * the 7300's own, as on the IC-9700.
 *
 * Ids are fp.py's KEYS legends folded the shared way (P.AMP/ATT -> P_AMP_ATT), except two
 * the Mac app's panel protocol names differently: the delta in "ΔTX" would be dropped by the
 * fold, so it is DELTA_TX, and the MULTI knob's push is MULTI_PUSH, because MULTI is the
 * encoder. Aliases take fp.py's shorter spellings.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include "hw/core/qdev.h"
#include "qapi/error.h"
#include "qemu/timer.h"
#include "qom/object.h"

#include "fpctl.h"
#include "ic7300.h"
#include "rza1h_debug.h"

/* Report key bits, from fp.py's KEYS (bytes 0x0d-0x11, bit set = held). */
static const struct { const char *id; uint8_t off, bit; } ic7300_keymap[] = {
    { "TRANSMIT", 0x0d, 0 }, { "TUNER", 0x0d, 1 }, { "VOX_BK_IN", 0x0d, 2 },
    { "MENU", 0x0d, 3 }, { "FUNCTION", 0x0d, 4 }, { "M_SCOPE", 0x0d, 5 },
    { "QUICK", 0x0d, 6 }, { "XFC", 0x0d, 7 },
    { "P_AMP_ATT", 0x0e, 0 }, { "NOTCH", 0x0e, 1 }, { "NB", 0x0e, 2 }, { "NR", 0x0e, 3 },
    { "EXIT", 0x0e, 4 }, { "AUTO_TUNE", 0x0e, 5 }, { "SPEECH_LOCK", 0x0e, 6 },
    { "MPAD", 0x0e, 7 },
    { "A_B", 0x0f, 0 }, { "V_M", 0x0f, 1 }, { "M_CH_UP", 0x0f, 2 }, { "M_CH_DN", 0x0f, 3 },
    { "RIT", 0x0f, 4 }, { "DELTA_TX", 0x0f, 5 }, { "CLEAR", 0x0f, 6 }, { "SPLIT", 0x0f, 7 },
    { "MULTI_PUSH", 0x10, 2 }, { "PBT_CLR", 0x10, 3 },
    { "EXT1", 0x11, 5 }, { "EXT2", 0x11, 4 }, { "EXT3", 0x11, 3 }, { "EXT4", 0x11, 2 },
    { "MIC_UP", 0x11, 7 }, { "MIC_DN", 0x11, 6 },
};

static const char *const ic7300_keys[] = {
    "TRANSMIT", "TUNER", "VOX_BK_IN", "MENU", "FUNCTION", "M_SCOPE", "QUICK", "XFC",
    "P_AMP_ATT", "NOTCH", "NB", "NR", "EXIT", "AUTO_TUNE", "SPEECH_LOCK", "MPAD",
    "A_B", "V_M", "M_CH_UP", "M_CH_DN", "RIT", "DELTA_TX", "CLEAR", "SPLIT",
    "MULTI_PUSH", "PBT_CLR", "EXT1", "EXT2", "EXT3", "EXT4", "MIC_UP", "MIC_DN",
    "POWER", "PTT", NULL,
};

/* Report offsets: MAIN DIAL is a BE16 counter at 0x18, the rest u8 counters (frontpanel.c). */
static const char *const ic7300_encoders[] = { "MAIN_DIAL", "MULTI", "PBT_IN", "PBT_OUT", NULL };
static const uint8_t ic7300_encoder_off[] = { 0x18, 0x1d, 0x1b, 0x1c };

static const char *const ic7300_pots[] = { "AF", "RF_SQL", NULL };
static const uint8_t ic7300_pot_off[] = { 0x1e, 0x1f };

/* fp.py's short names, the halves of the two-legend keys, and the panel's longer names. */
static const char *const ic7300_aliases[] = {
    "SCOPE", "M_SCOPE", "DTX", "DELTA_TX", "RIT_DELTA_TX", "DELTA_TX",
    "P_AMP", "P_AMP_ATT", "ATT", "P_AMP_ATT", "VOX", "VOX_BK_IN", "BK_IN", "VOX_BK_IN",
    "SPEECH", "SPEECH_LOCK", "LOCK", "SPEECH_LOCK", "TUNE", "AUTO_TUNE",
    "M_CH_DOWN", "M_CH_DN", "MIC_DOWN", "MIC_DN", "TWIN_PBT_CLR", "PBT_CLR",
    "DIAL", "MAIN_DIAL", "PBT_INNER", "PBT_IN", "PBT_OUTER", "PBT_OUT",
    "TWIN_PBT_IN", "PBT_IN", "TWIN_PBT_OUT", "PBT_OUT", "AF_GAIN", "AF", "RFSQL", "RF_SQL",
    NULL,
};

/*
 * PTT. The 7300's TRANSMIT key is a toggle, and the emulator has no PTT line (no mic or ACC
 * SEND input is modelled), so "ptt 1|0" pushes TRANSMIT -- but only when the radio isn't
 * already in the state asked for, read back from what the firmware has told the DSP
 * (ic7300_dsp_ptt), and then again after PTT_SETTLE_MS until it is, up to PTT_TRIES pushes.
 * That makes ptt a state, as webpanel.py's /ptt (CI-V 1C 00) is: "ptt 0" always ends a
 * transmission, however it started and whatever was lost on the way, and never starts one.
 * CI-V itself isn't an option in here: the CI-V UART's far end is the host's hub, and
 * injecting a frame into its receiver could land in the middle of one of the hub's.
 * The 9700's provisional ptt toggles on its own idea of the state, which a missed push or
 * a transmission ended elsewhere (CI-V, the TOT) leaves inverted; reading it back avoids that.
 */
#define PTT_SETTLE_MS 600       /* guest ms for a push to reach the DSP: a few UI passes */
#define PTT_TRIES 4

typedef struct {
    DeviceState *fp, *dsp;
    QEMUTimer *ptt_timer;
    bool ptt_want;
    int ptt_tries;
} IC7300Fpctl;

/* In transmit: the DSP's word, and only while the radio is on, since the word keeps its last
 * value through standby. */
static bool ic7300_fp_in_tx(IC7300Fpctl *f)
{
    return object_property_get_bool(OBJECT(f->fp), "power-led", NULL) && ic7300_dsp_ptt(f->dsp);
}

static void ic7300_fp_ptt_check(void *opaque)
{
    IC7300Fpctl *f = opaque;

    if (ic7300_fp_in_tx(f) == f->ptt_want) {
        return;
    }
    if (f->ptt_tries++ >= PTT_TRIES) {
        rza1h_debug("fpctl", "ptt %d: the radio didn't follow %d TRANSMIT pushes, giving up",
                    f->ptt_want, PTT_TRIES);
        return;
    }
    /* Down and up at once: the report holds the press for FP_MIN_REPORT_NS of guest time. */
    ic7300_frontpanel_key(f->fp, 0x0d, 0, true);
    ic7300_frontpanel_key(f->fp, 0x0d, 0, false);
    timer_mod(f->ptt_timer, qemu_clock_get_ms(QEMU_CLOCK_VIRTUAL) + PTT_SETTLE_MS);
}

static void ic7300_fp_key(void *opaque, const char *id, bool down, Error **errp)
{
    IC7300Fpctl *f = opaque;
    Object *m = qdev_get_machine();

    if (!strcmp(id, "PTT")) {
        f->ptt_want = down;
        f->ptt_tries = 0;
        timer_del(f->ptt_timer);
        ic7300_fp_ptt_check(f);
        return;
    }
    if (!strcmp(id, "POWER")) {
        /* A down is a 30 s guest-timed hold, so a client that never sends the up doesn't
         * leave the key held for ever; the up ends it (ic7300.c, pwrk-hold-ms). */
        if (down) {
            object_property_set_uint(m, "pwrk-hold-ms", 30000, errp);
        } else {
            object_property_set_bool(m, "pwrk-pressed", false, errp);
        }
        return;
    }
    for (int i = 0; i < ARRAY_SIZE(ic7300_keymap); i++) {
        if (!strcmp(id, ic7300_keymap[i].id)) {
            ic7300_frontpanel_key(f->fp, ic7300_keymap[i].off, ic7300_keymap[i].bit, down);
            return;
        }
    }
    error_setg(errp, "no key %s", id);
}

static void ic7300_fp_enc(void *opaque, const char *id, int steps, bool exact, Error **errp)
{
    IC7300Fpctl *f = opaque;

    /* Every count is delivered either way (frontpanel.c, "Named encoder turns"). */
    for (int i = 0; ic7300_encoders[i]; i++) {
        if (!strcmp(id, ic7300_encoders[i])) {
            ic7300_frontpanel_turn(f->fp, ic7300_encoder_off[i], steps);
            return;
        }
    }
    error_setg(errp, "no encoder %s", id);
}

static void ic7300_fp_pot(void *opaque, const char *id, int value, Error **errp)
{
    IC7300Fpctl *f = opaque;

    for (int i = 0; ic7300_pots[i]; i++) {
        if (!strcmp(id, ic7300_pots[i])) {
            ic7300_frontpanel_pot(f->fp, ic7300_pot_off[i], value);
            return;
        }
    }
    error_setg(errp, "no pot %s", id);
}

static void ic7300_fp_touch(void *opaque, int x, int y, bool down, Error **errp)
{
    ic7300_frontpanel_touch(((IC7300Fpctl *)opaque)->fp, x, y, down);
}

/* status: ok radio=ic7300 power-led=0|1 ptt=0|1 transmitting=0|1 keys=A,B|- touch=X,Y|-
 * vms=<guest ms>. ptt is the firmware's transmit state (inhibited or not), transmitting
 * whether RF is coming out; keys are the report's held keys. */
static char *ic7300_fp_status(IC7300Fpctl *f)
{
    uint8_t r[32];
    GString *keys = g_string_new("");
    g_autofree char *touch = NULL;
    char *out;

    ic7300_frontpanel_report(f->fp, r);
    for (int i = 0; i < ARRAY_SIZE(ic7300_keymap); i++) {
        if (r[ic7300_keymap[i].off] & (1 << ic7300_keymap[i].bit)) {
            g_string_append_printf(keys, "%s%s", keys->len ? "," : "", ic7300_keymap[i].id);
        }
    }
    touch = r[0x13] ? g_strdup("-")
                    : g_strdup_printf("%d,%d", r[0x14] << 8 | r[0x15], r[0x16] << 8 | r[0x17]);
    out = g_strdup_printf("ok radio=ic7300 power-led=%d ptt=%d transmitting=%d keys=%s "
                          "touch=%s vms=%" PRId64,
                          object_property_get_bool(OBJECT(f->fp), "power-led", NULL),
                          ic7300_fp_in_tx(f), ic7300_dsp_transmitting(f->dsp),
                          keys->len ? keys->str : "-", touch,
                          qemu_clock_get_ms(QEMU_CLOCK_VIRTUAL));
    g_string_free(keys, true);
    return out;
}

static char *ic7300_fp_extra(void *opaque, int argc, char **argv)
{
    IC7300Fpctl *f = opaque;

    if (argc == 1 && !g_ascii_strcasecmp(argv[0], "status")) {
        return ic7300_fp_status(f);
    }
    return ic7300_frontpanel_command(f->fp, argc, argv);
}

static const FpctlOps ic7300_fpctl_ops = {
    .keys = ic7300_keys,
    .encoders = ic7300_encoders,
    .pots = ic7300_pots,
    .aliases = ic7300_aliases,
    .long_press_ms = 1500,      /* the firmware's long press is 1 s */
    .key = ic7300_fp_key,
    .enc = ic7300_fp_enc,
    .pot = ic7300_fp_pot,
    .touch = ic7300_fp_touch,
    .extra = ic7300_fp_extra,
};

void ic7300_fpctl_attach(Object *machine, Chardev *chr, DeviceState *fp, DeviceState *dsp)
{
    IC7300Fpctl *f = g_new0(IC7300Fpctl, 1);

    f->fp = fp;
    f->dsp = dsp;
    f->ptt_timer = timer_new_ms(QEMU_CLOCK_VIRTUAL, ic7300_fp_ptt_check, f);
    fpctl_create(machine, chr, &ic7300_fpctl_ops, f);
}
