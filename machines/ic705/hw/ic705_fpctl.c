/*
 * IC-705 controls for the shared front-panel control socket (hw/parts/fpctl.c).
 *
 * This file is the 705's half: which controls exist, and how each one acts. Everything goes
 * through the machine's existing QOM properties:
 *   - keys: /machine/subcpu "status" report bytes 0x33/0x34;
 *   - POWER: power-press; PTT: ptt; KEY: key (straight key on the KEY jack);
 *   - encoders: dial, knob-*;
 *   - touch: /machine/touch.
 * The models stay the single source of truth.
 *
 * The 705 has no pots (AF/RF-SQL is an encoder), so "pot" answers err. Its encoders deliver
 * every count, so "exact" changes nothing. A long press is 1500 guest ms (the firmware's is
 * 1 s).
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include "hw/core/qdev.h"
#include "qapi/error.h"
#include "qom/object.h"
#include "qemu/cutils.h"

#include "fpctl.h"
#include "ic705_fpctl.h"

/* Front-panel keys in the sub CPU's report (bytes 0x33/0x34, bit set = held), from the
 * firmware's front-check and key-code tables (notes/bring-up.md). */
static const struct { const char *id; uint8_t off, bit; } ic705_keymap[] = {
    { "PBT_PUSH", 0x33, 0 }, { "MULTI_PUSH", 0x33, 1 }, { "RIT_DTX", 0x33, 2 },
    { "MENU", 0x33, 3 }, { "AF_RF_SQL_PUSH", 0x33, 4 }, { "CALL_DR", 0x33, 5 },
    { "VOX_BK_IN", 0x33, 6 }, { "FUNCTION", 0x33, 7 },
    { "M_SCOPE", 0x34, 0 }, { "QUICK", 0x34, 1 }, { "EXIT", 0x34, 2 },
    { "SPEECH_LOCK", 0x34, 3 }, { "AUTO_TUNE", 0x34, 4 }, { "SCAN", 0x34, 5 },
    { "MPAD", 0x34, 6 }, { "XFC", 0x34, 7 },
};

static const char *const ic705_keys[] = {
    "PBT_PUSH", "MULTI_PUSH", "RIT_DTX", "MENU", "AF_RF_SQL_PUSH", "CALL_DR", "VOX_BK_IN",
    "FUNCTION", "M_SCOPE", "QUICK", "EXIT", "SPEECH_LOCK", "AUTO_TUNE", "SCAN", "MPAD", "XFC",
    "POWER", "PTT", "KEY", NULL,
};

static const char *const ic705_encoders[] = { "MAIN_DIAL", "PBT", "AF_RF_SQL", "MULTI", NULL };
static const char *const ic705_encoder_props[] = { "dial", "knob-pbt", "knob-af", "knob-multi" };

/* The Mac app's 3D model labels some controls with the panel's longer names. */
static const char *const ic705_aliases[] = {
    "RIT_DELTA_TX", "RIT_DTX", "TWIN_PBT_PUSH", "PBT_PUSH", "TWIN_PBT", "PBT",
    "AF_PUSH", "AF_RF_SQL_PUSH", "AF", "AF_RF_SQL", NULL,
};

typedef struct {
    uint8_t keys[2];            /* report bytes 0x33, 0x34 as set from the socket */
} IC705Fpctl;

static void ic705_fp_key(void *opaque, const char *id, bool down, Error **errp)
{
    IC705Fpctl *f = opaque;
    Object *m = qdev_get_machine();

    if (!strcmp(id, "PTT")) {
        object_property_set_bool(m, "ptt", down, errp);
        return;
    }
    if (!strcmp(id, "KEY")) {
        object_property_set_bool(m, "key", down, errp);
        return;
    }
    if (!strcmp(id, "POWER")) {
        /* power-press holds the key until N guest ms pass: long for down, shortest for up. */
        object_property_set_uint(m, "power-press", down ? 30000 : 1, errp);
        return;
    }
    for (int i = 0; i < ARRAY_SIZE(ic705_keymap); i++) {
        if (!strcmp(id, ic705_keymap[i].id)) {
            unsigned b = ic705_keymap[i].off - 0x33;
            Object *sub = object_resolve_path("/machine/subcpu", NULL);
            g_autofree char *st = NULL;

            if (down) {
                f->keys[b] |= 1 << ic705_keymap[i].bit;
            } else {
                f->keys[b] &= ~(1 << ic705_keymap[i].bit);
            }
            st = g_strdup_printf("%02x:%02x", ic705_keymap[i].off, f->keys[b]);
            if (sub) {
                object_property_set_str(sub, "status", st, errp);
            }
            return;
        }
    }
    error_setg(errp, "no key %s", id);
}

static void ic705_fp_enc(void *opaque, const char *id, int steps, bool exact, Error **errp)
{
    for (int i = 0; ic705_encoders[i]; i++) {
        if (!strcmp(id, ic705_encoders[i])) {
            object_property_set_int(qdev_get_machine(), ic705_encoder_props[i], steps, errp);
            return;
        }
    }
    error_setg(errp, "no encoder %s", id);
}

static void ic705_fp_touch(void *opaque, int x, int y, bool down, Error **errp)
{
    Object *t = object_resolve_path("/machine/touch", NULL);

    if (!t) {
        error_setg(errp, "no touch panel");
        return;
    }
    if (down && (!object_property_set_uint(t, "x", MIN(MAX(x, 0), 479), errp) ||
                 !object_property_set_uint(t, "y", MIN(MAX(y, 0), 271), errp))) {
        return;
    }
    object_property_set_bool(t, "pressed", down, errp);
}

/* gps LAT LON ALT sets a complete fix; gps on/off keeps the stored position.
 * Validate the whole tuple before changing any property. QMP uses the same QOM
 * setters on /machine/gnss (also reachable at the old /machine/bt path). */
static char *ic705_fp_extra(void *opaque, int argc, char **argv)
{
    static const char *const props[] = { "lat", "lon", "alt" };
    static const double low[] = { -90, -180, -10000 };
    static const double high[] = { 90, 180, 100000 };
    Object *gps = object_resolve_path("/machine/gnss", NULL);
    Error *err = NULL;
    bool fix;

    if (g_ascii_strcasecmp(argv[0], "gps")) {
        return NULL;
    }
    if (argc == 2 && (!g_ascii_strcasecmp(argv[1], "off") ||
                      !g_ascii_strcasecmp(argv[1], "on"))) {
        fix = !g_ascii_strcasecmp(argv[1], "on");
    } else if (argc == 4) {
        double value[3];

        for (int i = 0; i < 3; i++) {
            if (qemu_strtod_finite(argv[i + 1], NULL, &value[i]) ||
                value[i] < low[i] || value[i] > high[i]) {
                return g_strdup_printf("err %s must be in [%g, %g]",
                                       props[i], low[i], high[i]);
            }
        }
        for (int i = 0; i < 3; i++) {
            if (!object_property_parse(gps, props[i], argv[i + 1], &err)) {
                break;
            }
        }
        fix = true;
    } else {
        return g_strdup("err usage: gps LAT LON ALT | gps on | gps off");
    }
    if (!err) {
        object_property_set_bool(gps, "fix", fix, &err);
    }
    if (err) {
        char *reply = g_strdup_printf("err %s", error_get_pretty(err));

        error_free(err);
        return reply;
    }
    return g_strdup("ok");
}

static const FpctlOps ic705_fpctl_ops = {
    .keys = ic705_keys,
    .encoders = ic705_encoders,
    .aliases = ic705_aliases,
    .long_press_ms = 1500,
    .key = ic705_fp_key,
    .enc = ic705_fp_enc,
    .touch = ic705_fp_touch,
    .extra = ic705_fp_extra,
};

void ic705_fpctl_attach(Object *machine, Chardev *chr)
{
    fpctl_create(machine, chr, &ic705_fpctl_ops, g_new0(IC705Fpctl, 1));
}
