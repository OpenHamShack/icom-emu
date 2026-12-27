/*
 * Front-panel control socket, shared by the radio machines (fpctl.c).
 *
 * A machine describes its controls and how to act on them, and the shared part does the
 * rest: the chardev, line parsing, name folding and aliases, timed presses in guest time,
 * deferred and ordered replies. See fpctl.c for the protocol.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#ifndef HW_PARTS_FPCTL_H
#define HW_PARTS_FPCTL_H

#include "chardev/char.h"
#include "qapi/error.h"

typedef struct FpctlOps {
    /* Canonical control ids, upper case with '_', NULL-terminated. Keys include "POWER" and
     * "PTT" when the radio has them; the ptt/power verbs are those keys. */
    const char *const *keys;
    const char *const *encoders;
    const char *const *pots;        /* NULL or empty when the radio has none */
    const char *const *aliases;     /* alias, id pairs, NULL-terminated; may be NULL */
    unsigned long_press_ms;         /* guest ms "hold" keeps a key down (0 = 1500) */

    void (*key)(void *opaque, const char *id, bool down, Error **errp);
    void (*enc)(void *opaque, const char *id, int steps, bool exact, Error **errp);
    void (*pot)(void *opaque, const char *id, int value, Error **errp);    /* may be NULL */
    void (*touch)(void *opaque, int x, int y, bool down, Error **errp);    /* may be NULL */
    /*
     * Optional radio-specific verbs (e.g. the IC-7300's byte-level get/w/bit). Called for a
     * verb the shared set does not know, with the line split into words. Return a newly
     * allocated reply line without "\n" ("ok ...", "err ..."), or NULL for "not mine".
     */
    char *(*extra)(void *opaque, int argc, char **argv);

    /*
     * Optional: a radio's own press, hold and tap, in place of the shared ones timed in
     * guest time (press: key down, up MS later; hold: down for long_press_ms; tap: touch
     * for 150 ms). For a radio that confirms each step against its firmware instead. The
     * id is already checked against keys. press's ms is 0 when none was given and -1 when
     * the one given is not a positive number; the radio picks its default and range.
     */
    void (*press)(void *opaque, const char *id, int ms, Error **errp);
    void (*hold)(void *opaque, const char *id, Error **errp);
    void (*tap)(void *opaque, int x, int y, Error **errp);
} FpctlOps;

/* Create, attach to chr and realize; parent it under the machine as "fpctl". */
DeviceState *fpctl_create(Object *parent, Chardev *chr, const FpctlOps *ops, void *opaque);

/*
 * Replying later. Any callback above (key, enc, pot, touch, extra, press, hold, tap) may
 * call fpctl_defer() to say that it has started something that ends later, and must then
 * not set errp (extra returns any non-NULL string, which is ignored). The command gets no
 * reply until the radio calls fpctl_complete() with the whole reply line, without "\n":
 * "ok", "ok unconfirmed", "err <reason>". Input that arrives meanwhile waits, as it does
 * behind hold and tap, so replies stay in command order. fpctl_complete() may be called
 * from inside the callback itself, if the work turned out to need no waiting; after the
 * reply has gone it is ignored.
 *
 * One reply per command: call fpctl_complete() at most once for each fpctl_defer(), and
 * never defer twice for one command. A second defer before the completion has no slot of
 * its own, so the first command's reply would be lost.
 */
void fpctl_defer(DeviceState *fpctl);
void fpctl_complete(DeviceState *fpctl, const char *reply);

#endif
