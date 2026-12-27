/*
 * fpctl: the front-panel control socket, shared by the radio machines.
 *
 * Why: the radios are headed for native apps with QEMU bundled and no Python in between
 * (Brian, 22 Nov 2026). One line protocol inside QEMU, with name-level verbs agreed between
 * the IC-705, IC-9700 and IC-7300 sessions and the Mac app's PROTOCOL.md, lets one app-side
 * driver run every radio. Written for the IC-705 (machines/ic705), then moved here so each
 * machine supplies only its control tables and handlers (fpctl.h).
 *
 * Transport: -chardev socket,id=fpctl,path=/some/fp.sock,server=on,wait=off
 * ASCII lines ending in '\n'; each command gets one reply line, "ok ..." or "err <reason>".
 *   list                  ok keys=A,B,... encoders=A,B,... pots=A,B,...
 *   key NAME 1|0          press or release a key (POWER and PTT are keys where present);
 *                         on/off and down/up are taken for 1/0
 *   press NAME [MS]       press, release MS ms of guest time later (default 300); replies now
 *   hold NAME             a long press: down for the machine's long-press time (default
 *                         1500 guest ms), then up; the reply comes after the release
 *   enc NAME N [exact]    turn an encoder N counts, signed, + = clockwise; "exact" asks the
 *                         machine to deliver every count despite any acceleration ("fast",
 *                         the default, may be given too)
 *   pot NAME V            set a pot, 0..255
 *   touch X Y             touch down at LCD pixel X Y, or move; release lifts it
 *   tap X Y               touch for 150 guest ms, then lift; replies after the lift
 *   ptt 1|0, power 1|0    the PTT and POWER keys, held until 0
 * Anything else goes to the machine's "extra" handler (radio-specific verbs).
 *
 * Names are case-insensitive. '.', '/', '-' and spaces count as '_', non-ASCII is dropped
 * ("RIT/ΔTX" -> "RIT_TX"), and the machine's aliases then map to canonical ids. Holds are
 * timed in guest time, because the firmware times presses in emulated time: under -icount
 * that runs slower than the wall clock, and wall-clock holds came out short. Replies to hold
 * and tap are deferred, and input that arrives meanwhile waits, so replies stay in the order
 * the commands were sent. Only QEMU's chardev and virtual-clock timer are used, so this
 * builds on macOS and Windows too.
 *
 * Some radios cannot know when an input is done from a timer: the IC-9700's firmware drops
 * presses that come too soon or go too fast, so its machine waits on the firmware's own RAM
 * and only then answers, sometimes "ok unconfirmed". For those a callback calls
 * fpctl_defer() and answers later with fpctl_complete() (fpctl.h); the reply waits, and
 * holds back later input, exactly as hold and tap do here. The press, hold and tap ops let
 * such a radio replace the timed versions. A radio that sets none of this sees no change.
 *
 * Output is nonblocking, with an 8192-byte FIFO and writable watches. Each command
 * reserves a reply of up to 4096 bytes (including newline); larger replies become
 * "err reply too long". Input remains in the chardev while busy or short of reply
 * space. A close discards this client's pending output, but never cancels a timed
 * key/touch release. No chardev means none of this runs.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include "chardev/char-fe.h"
#include "hw/core/qdev.h"
#include "hw/core/qdev-properties.h"
#include "hw/core/qdev-properties-system.h"
#include "qapi/error.h"
#include "qemu/fifo8.h"
#include "qemu/module.h"
#include "qemu/timer.h"
#include "qom/object.h"

#include "fpctl.h"

#define TYPE_FPCTL "fpctl"
OBJECT_DECLARE_SIMPLE_TYPE(FpctlState, FPCTL)

#define LINE_MAX_LEN 160
#define NPRESS 8
#define REPLY_MAX_LEN 4096
#define REPLY_QUEUE_SIZE (2 * REPLY_MAX_LEN)
#define TOUCH_ID "\x01touch"        /* a timed tap in a press slot: ends by lifting */

struct FpctlState {
    DeviceState parent_obj;
    CharFrontend chr;
    const FpctlOps *ops;
    void *opaque;
    char line[LINE_MAX_LEN];
    unsigned len;
    struct {
        QEMUTimer *timer;
        char id[48];            /* "" = free */
        bool reply;             /* answer "ok" when it ends (hold, tap) */
        void *ctx[2];
    } press[NPRESS];
    bool busy;                  /* a deferred reply is outstanding */
    bool deferred;              /* the command being run called fpctl_defer() */
    bool waiting;               /* ... and the radio has not yet called fpctl_complete() */
    Fifo8 replies;
    guint write_watch;
    QEMUTimer *retry;
    bool receiving, host_open, discard_reply;
};

static void fp_receive(void *opaque, const uint8_t *buf, int size);

static void fp_flush(void *opaque);

static void fp_accept_input(FpctlState *s)
{
    if (!s->receiving) {
        qemu_chr_fe_accept_input(&s->chr);
    }
}

static gboolean fp_writable(void *chan, GIOCondition cond, void *opaque)
{
    FpctlState *s = opaque;

    s->write_watch = 0;
    if (cond & G_IO_OUT) {
        fp_flush(s);
    }
    return G_SOURCE_REMOVE;
}

static void fp_flush(void *opaque)
{
    FpctlState *s = opaque;

    if (s->write_watch) {
        return;
    }
    while (s->host_open && !fifo8_is_empty(&s->replies)) {
        uint32_t n;
        const uint8_t *data = fifo8_peek_bufptr(&s->replies,
                                              fifo8_num_used(&s->replies), &n);
        int written = qemu_chr_fe_write(&s->chr, data, n);

        if (written > 0) {
            fifo8_drop(&s->replies, written);
        } else {
            if (!written || errno == EAGAIN) {
                s->write_watch = qemu_chr_fe_add_watch(&s->chr, G_IO_OUT | G_IO_HUP,
                                                      fp_writable, s);
            }
            if (!s->write_watch) {
                timer_mod(s->retry, qemu_clock_get_ms(QEMU_CLOCK_VIRTUAL) + 10);
            }
            break;
        }
    }
    fp_accept_input(s);
}

static bool fp_in(const char *const *list, const char *id)
{
    for (; list && *list; list++) {
        if (!strcmp(*list, id)) {
            return true;
        }
    }
    return false;
}

/* Fold a user-supplied name to a canonical id (see the file comment). */
static void fp_norm(FpctlState *s, const char *in, char *out, size_t n)
{
    size_t o = 0;

    for (const unsigned char *p = (const unsigned char *)in; *p && o + 1 < n; p++) {
        if (*p >= 0x80) {
            continue;
        }
        out[o++] = (*p == '.' || *p == '/' || *p == '-' || *p == ' ') ? '_' : toupper(*p);
    }
    out[o] = 0;
    for (const char *const *a = s->ops->aliases; a && a[0]; a += 2) {
        if (!strcmp(out, a[0])) {
            g_strlcpy(out, a[1], n);
            break;
        }
    }
}

static void fp_reply(FpctlState *s, const char *fmt, ...) G_GNUC_PRINTF(2, 3);
static void fp_reply(FpctlState *s, const char *fmt, ...)
{
    va_list ap;
    g_autofree char *msg = NULL;
    size_t len;

    if (!s->host_open || s->discard_reply) {
        return;
    }

    va_start(ap, fmt);
    msg = g_strdup_vprintf(fmt, ap);
    va_end(ap);
    len = strlen(msg);
    if (len >= REPLY_MAX_LEN) {
        g_free(msg);
        msg = g_strdup("err reply too long");
        len = strlen(msg);
    }
    /* Input reserves one whole reply before executing any command. Deferred
     * commands keep that reservation until they complete. */
    assert(fifo8_num_free(&s->replies) >= len + 1);
    fifo8_push_all(&s->replies, (const uint8_t *)msg, len);
    fifo8_push(&s->replies, '\n');
    fp_flush(s);
}

/* A deferred reply has gone out: run the input that waited behind it. */
static void fp_resume(FpctlState *s)
{
    s->busy = false;
    s->discard_reply = false;
    fp_accept_input(s);
}

static void fp_release(FpctlState *s, const char *id)
{
    if (!strcmp(id, TOUCH_ID)) {
        if (s->ops->touch) {
            s->ops->touch(s->opaque, -1, -1, false, NULL);
        }
    } else {
        s->ops->key(s->opaque, id, false, NULL);
    }
}

static void fp_press_done(void *opaque)
{
    void **ctx = opaque;
    FpctlState *s = ctx[0];
    int slot = (int)(intptr_t)ctx[1];
    bool reply = s->press[slot].reply;

    if (!s->press[slot].id[0]) {
        return;
    }
    fp_release(s, s->press[slot].id);
    s->press[slot].id[0] = 0;
    s->press[slot].reply = false;
    if (reply) {
        fp_reply(s, "ok");
        fp_resume(s);
    }
}

/* Start a timed release in a free slot; false (after replying err) if none is free. */
static bool fp_timed(FpctlState *s, const char *id, int ms, bool reply)
{
    int slot;

    for (slot = 0; slot < NPRESS && s->press[slot].id[0]; slot++) {
    }
    if (slot == NPRESS) {
        fp_reply(s, "err too many timed presses at once");
        return false;
    }
    g_strlcpy(s->press[slot].id, id, sizeof(s->press[slot].id));
    s->press[slot].reply = reply;
    s->busy |= reply;
    timer_mod(s->press[slot].timer,
              qemu_clock_get_ms(QEMU_CLOCK_VIRTUAL) + MIN(MAX(ms, 1), 30000));
    return true;
}

static void fp_list(FpctlState *s)
{
    const char *const *lists[] = { s->ops->keys, s->ops->encoders, s->ops->pots };
    static const char *const names[] = { "keys", "encoders", "pots" };
    GString *g = g_string_new("ok");

    for (int i = 0; i < 3; i++) {
        g_string_append_printf(g, " %s=", names[i]);
        for (const char *const *p = lists[i]; p && *p; p++) {
            g_string_append_printf(g, "%s%s", p == lists[i] ? "" : ",", *p);
        }
    }
    fp_reply(s, "%s", g->str);
    g_string_free(g, true);
}

/* "1"/"on"/"down" or "0"/"off"/"up"; -1 for anything else. */
static int fp_level(const char *a)
{
    if (!strcmp(a, "1") || !g_ascii_strcasecmp(a, "on") || !g_ascii_strcasecmp(a, "down")) {
        return 1;
    }
    if (!strcmp(a, "0") || !g_ascii_strcasecmp(a, "off") || !g_ascii_strcasecmp(a, "up")) {
        return 0;
    }
    return -1;
}

/* Offer a line to the machine's own verbs; false if it is not one of them. */
static bool fp_extra(FpctlState *s, int n, char **w)
{
    g_autofree char *r = s->ops->extra ? s->ops->extra(s->opaque, n, w) : NULL;

    if (r && !s->deferred) {
        fp_reply(s, "%s", r);
    }
    return r != NULL;
}

static void fp_command(FpctlState *s, char *line)
{
    g_auto(GStrv) w = g_strsplit_set(g_strstrip(line), " \t", -1);
    unsigned n = g_strv_length(w);
    const FpctlOps *o = s->ops;
    Error *err = NULL;
    char id[48] = "";
    const char *v = n ? w[0] : "";

    if (!n || !*v) {
        return;
    }
    s->deferred = false;
    if (n >= 2) {
        fp_norm(s, w[1], id, sizeof(id));
    }
    if (!g_ascii_strcasecmp(v, "list") && n == 1) {
        fp_list(s);
        return;
    } else if ((!g_ascii_strcasecmp(v, "ptt") || !g_ascii_strcasecmp(v, "power")) && n == 2) {
        char *k = g_ascii_strup(v, -1);
        int lv = fp_level(w[1]);

        /* Not a level ("power auto"): the machine's own verb, if it has one. */
        if (lv < 0 && fp_extra(s, n, w)) {
            g_free(k);
            return;
        }
        if (!fp_in(o->keys, k)) {
            fp_reply(s, "err this radio has no %s key", k);
            g_free(k);
            return;
        }
        o->key(s->opaque, k, lv < 0 ? atoi(w[1]) != 0 : lv, &err);
        g_free(k);
    } else if (!g_ascii_strcasecmp(v, "key") && n == 3) {
        int lv = fp_level(w[2]);

        if (!fp_in(o->keys, id)) {
            fp_reply(s, "err unknown key %s", w[1]);
            return;
        }
        o->key(s->opaque, id, lv < 0 ? atoi(w[2]) != 0 : lv, &err);
    } else if (((!g_ascii_strcasecmp(v, "press") && (n == 2 || n == 3) && o->press) ||
                (!g_ascii_strcasecmp(v, "hold") && n == 2 && o->hold))) {
        if (!fp_in(o->keys, id)) {
            fp_reply(s, "err unknown key %s", w[1]);
            return;
        }
        if (!g_ascii_strcasecmp(v, "hold")) {
            o->hold(s->opaque, id, &err);
        } else {
            char *end = NULL;
            gint64 ms = n == 3 ? g_ascii_strtoll(w[2], &end, 10) : 0;

            if (n == 3 && (end == w[2] || *end || ms < 1 || ms > INT_MAX)) {
                ms = -1;
            }
            o->press(s->opaque, id, ms, &err);
        }
    } else if ((!g_ascii_strcasecmp(v, "press") && (n == 2 || n == 3)) ||
               (!g_ascii_strcasecmp(v, "hold") && n == 2)) {
        bool hold = !g_ascii_strcasecmp(v, "hold");
        int ms = hold ? (o->long_press_ms ? o->long_press_ms : 1500)
                      : (n == 3 ? atoi(w[2]) : 300);

        if (!fp_in(o->keys, id)) {
            fp_reply(s, "err unknown key %s", w[1]);
            return;
        }
        o->key(s->opaque, id, true, &err);
        if (!err) {
            if (!fp_timed(s, id, ms, hold)) {
                o->key(s->opaque, id, false, NULL);
                return;
            }
            if (hold) {
                return;         /* replied when the key comes up */
            }
        }
    } else if (!g_ascii_strcasecmp(v, "enc") &&
               (n == 3 || (n == 4 && (!g_ascii_strcasecmp(w[3], "exact") ||
                                      !g_ascii_strcasecmp(w[3], "fast"))))) {
        if (!fp_in(o->encoders, id)) {
            fp_reply(s, "err unknown encoder %s", w[1]);
            return;
        }
        o->enc(s->opaque, id, atoi(w[2]), n == 4 && !g_ascii_strcasecmp(w[3], "exact"), &err);
    } else if (!g_ascii_strcasecmp(v, "pot") && n == 3) {
        if (!o->pot || !o->pots || !o->pots[0]) {
            fp_reply(s, "err this radio has no pots");
            return;
        }
        if (!fp_in(o->pots, id)) {
            fp_reply(s, "err unknown pot %s", w[1]);
            return;
        }
        o->pot(s->opaque, id, MIN(MAX(atoi(w[2]), 0), 255), &err);
    } else if (!g_ascii_strcasecmp(v, "tap") && n == 3 && o->tap) {
        o->tap(s->opaque, atoi(w[1]), atoi(w[2]), &err);
    } else if ((!g_ascii_strcasecmp(v, "touch") || !g_ascii_strcasecmp(v, "tap")) && n == 3) {
        if (!o->touch) {
            fp_reply(s, "err this radio has no touch panel");
            return;
        }
        o->touch(s->opaque, atoi(w[1]), atoi(w[2]), true, &err);
        if (!err && !g_ascii_strcasecmp(v, "tap")) {
            if (fp_timed(s, TOUCH_ID, 150, true)) {
                return;         /* replied when the touch lifts */
            }
            o->touch(s->opaque, -1, -1, false, NULL);
            return;             /* fp_timed has replied */
        }
    } else if (!g_ascii_strcasecmp(v, "release") && n == 1 && o->touch) {
        o->touch(s->opaque, -1, -1, false, &err);
    } else {
        if (!fp_extra(s, n, w)) {
            fp_reply(s, "err unknown command (list, key, press, hold, enc, pot, touch, tap, "
                     "release, ptt, power)");
        }
        return;
    }
    if (s->deferred && s->waiting && err) {
        /* Against the contract (fpctl.h), but answer now rather than leave the client
         * waiting on a reply the radio may never send. */
        s->waiting = false;
        s->busy = false;
    } else if (s->deferred) {
        error_free(err);
        return;                 /* answered, or to be, through fpctl_complete() */
    }
    if (err) {
        fp_reply(s, "err %s", error_get_pretty(err));
        error_free(err);
    } else {
        fp_reply(s, "ok");
    }
}

static int fp_can_receive(void *opaque)
{
    FpctlState *s = opaque;

    /* A one-byte allowance prevents a batch containing many short commands
     * from consuming the space reserved for the next reply. The chardev
     * retains later commands, including input behind a deferred operation. */
    return !s->busy && fifo8_num_free(&s->replies) >= REPLY_MAX_LEN ? 1 : 0;
}

static void fp_receive(void *opaque, const uint8_t *buf, int size)
{
    FpctlState *s = opaque;

    s->receiving = true;
    for (int i = 0; i < size; i++) {
        if (buf[i] == '\n' || buf[i] == '\r') {
            if (s->len) {
                s->line[s->len] = 0;
                fp_command(s, s->line);
                s->len = 0;
            }
        } else if (s->len + 1 < LINE_MAX_LEN) {
            s->line[s->len++] = buf[i];
        }
    }
    s->receiving = false;
}

static void fp_event(void *opaque, QEMUChrEvent event)
{
    FpctlState *s = opaque;

    if (event != CHR_EVENT_OPENED && event != CHR_EVENT_CLOSED) {
        return;
    }
    s->host_open = event == CHR_EVENT_OPENED;
    if (s->write_watch) {
        g_source_remove(s->write_watch);
        s->write_watch = 0;
    }
    timer_del(s->retry);
    if (!s->host_open) {
        fifo8_reset(&s->replies);
        s->len = 0;
        /* Timed key/touch releases still run after disconnect. Their reply
         * belongs to the old client, even if another connects meanwhile. */
        s->discard_reply = s->busy;
        /* This reset is what keeps a new client from reading the last one's
         * replies, so it needs a backend that reports CLOSED (a socket does).
         * A pipe or pty never does: there, a client that reopens it can read
         * output still queued for whoever had it before. No panel uses one. */
    } else {
        fp_accept_input(s);
    }
}

static void fp_realize(DeviceState *dev, Error **errp)
{
    FpctlState *s = FPCTL(dev);

    if (!s->ops) {
        error_setg(errp, "fpctl: create it with fpctl_create()");
        return;
    }
    s->retry = timer_new_ms(QEMU_CLOCK_VIRTUAL, fp_flush, s);
    for (int i = 0; i < NPRESS; i++) {
        s->press[i].ctx[0] = s;
        s->press[i].ctx[1] = (void *)(intptr_t)i;
        s->press[i].id[0] = 0;
        s->press[i].timer = timer_new_ms(QEMU_CLOCK_VIRTUAL, fp_press_done, s->press[i].ctx);
    }
    qemu_chr_fe_set_handlers(&s->chr, fp_can_receive, fp_receive, fp_event, NULL, s, NULL, true);
}

static void fp_finalize(Object *obj)
{
    FpctlState *s = FPCTL(obj);

    if (s->write_watch) {
        g_source_remove(s->write_watch);
    }
    if (s->retry) {
        timer_free(s->retry);
    }
    for (int i = 0; i < NPRESS; i++) {
        if (s->press[i].timer) {
            timer_free(s->press[i].timer);
        }
    }
    fifo8_destroy(&s->replies);
}

static void fp_init(Object *obj)
{
    fifo8_create(&FPCTL(obj)->replies, REPLY_QUEUE_SIZE);
}

static const Property fp_props[] = {
    DEFINE_PROP_CHR("chardev", FpctlState, chr),
};

static void fp_class_init(ObjectClass *oc, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(oc);

    dc->realize = fp_realize;
    device_class_set_props(dc, fp_props);
}

static const TypeInfo fp_info = {
    .name          = TYPE_FPCTL,
    .parent        = TYPE_DEVICE,
    .instance_size = sizeof(FpctlState),
    .instance_init = fp_init,
    .instance_finalize = fp_finalize,
    .class_init    = fp_class_init,
};

static void fp_register_types(void)
{
    type_register_static(&fp_info);
}

type_init(fp_register_types)

void fpctl_defer(DeviceState *fpctl)
{
    FpctlState *s = FPCTL(fpctl);

    s->deferred = true;
    s->waiting = true;
    s->busy = true;
}

void fpctl_complete(DeviceState *fpctl, const char *reply)
{
    FpctlState *s = FPCTL(fpctl);

    if (!s->waiting) {
        return;
    }
    s->waiting = false;
    fp_reply(s, "%s", reply);
    fp_resume(s);
}

DeviceState *fpctl_create(Object *parent, Chardev *chr, const FpctlOps *ops, void *opaque)
{
    DeviceState *dev = qdev_new(TYPE_FPCTL);

    FPCTL(dev)->ops = ops;
    FPCTL(dev)->opaque = opaque;
    qdev_prop_set_chr(dev, "chardev", chr);
    object_property_add_child(parent, "fpctl", OBJECT(dev));
    qdev_realize_and_unref(dev, NULL, &error_fatal);
    return dev;
}
