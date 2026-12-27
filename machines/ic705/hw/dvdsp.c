/*
 * IC-705 DV DSP (IC602, TMS320C5517, D-STAR) as the main CPU sees it on RSPI0.
 *
 * The link (705E140) is full duplex. The CPU runs fixed 45-byte transactions: DMAC ch13
 * sends, ch5 receives into 0x205da160, and DMAINT5 runs 0x201fff08. In both directions a
 * message is
 *     len, type, data..., 0xFF
 * where len counts the bytes after itself, terminator included. 0xFF between messages is
 * idle. The receiver (0x201fff08) checks the terminator. 0x201ffe0c then checks len against
 * a per-type table (type 0 is 22), and 0x201ffc0c files the message by type.
 *
 * The CPU clocks a transaction only when it has something to send, or when the DSP raises
 * P3_8, its "data waiting" line (sampled at 0x20201f98). The model holds P3_8 high while a
 * reply is queued and starts a reply only at the first byte of a transaction, so a message
 * never straddles two.
 *
 * Version: at power-up 0x201fb8e8 waits for the DSP to report. If nothing comes, it sends a
 * type-0 request (03 00 xx FF) and waits again. The type-0 reply carries 20 data bytes,
 * copied to 0x205d9f4a. Bytes 8-11 become S2+0x37, which the boot check (0x200799f0) compares
 * with "1.41"; bytes 12-15 become S2+0x3b. What the other bytes mean is not known, so they
 * are spaces.
 *
 * Power-on report (2026-11-22, boot-speed work): the first wait is the firmware listening for a
 * DSP that announces itself, and it gives up only after 2 s (literal 0x1e8480 at 0x201fbd50,
 * in microseconds of its timer). A model that only answers requests sat out that whole timeout
 * on every boot: about 25 s of host time under -icount, a fifth of the boot. So the DSP now
 * queues the same type-0 report by itself BOOT_REPORT_NS after reset, as a booted DSP would,
 * and holds P3_8 until the CPU clocks it in. The firmware takes it in the first wait and skips
 * the request; the request path is unchanged and still answered. The delay is a timer rather
 * than the reset handler because gpio's reset runs after this device's and would put P3_8
 * back to its idle level.
 *
 * Every message from the CPU is logged under RZA1H_DEBUG=dvdsp.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include "hw/ssi/ssi.h"
#include "hw/core/irq.h"
#include "hw/core/qdev.h"
#include "hw/core/qdev-properties.h"
#include "qapi/error.h"
#include "qemu/module.h"
#include "qemu/ctype.h"
#include "qemu/timer.h"
#include "qom/object.h"

#include "rza1h_debug.h"

#define TYPE_IC705_DVDSP "ic705-dvdsp"
OBJECT_DECLARE_SIMPLE_TYPE(IC705DvDspState, IC705_DVDSP)

#define MSG_MAX 0x2e
#define OUT_MAX 256
/* A C5517 booting from its own flash is up well inside this; the firmware only reaches its
 * first wait several hundred ms of virtual time after reset, so the value is not critical. */
#define BOOT_REPORT_NS (100 * SCALE_MS)

struct IC705DvDspState {
    SSIPeripheral parent_obj;
    qemu_irq attn;              /* P3_8: high while a reply is queued */
    uint8_t in[MSG_MAX];        /* message being received: in[0] = len */
    unsigned in_len;
    uint8_t out[OUT_MAX];       /* queued reply bytes */
    unsigned out_head, out_count;
    unsigned sending;           /* bytes left in this transaction's one message */
    bool first;                 /* next byte is the first of a transaction */
    QEMUTimer *boot_timer;      /* the power-on report, see the file comment */
    char *version;              /* "version", "X.YY"; NULL is 705E140's "1.41" */
    uint8_t config[0x41][39];    /* accepted main-CPU configuration payloads */
    uint8_t state[2];           /* type 02 report; byte 0 bit 3 is RX active */
    bool sleeping;             /* P7_14, driven high outside DV mode */
    uint64_t configurations;
    uint64_t commands, events;
};

static void dvdsp_update_attn(IC705DvDspState *s)
{
    qemu_set_irq(s->attn, s->out_count > 0);
}

static bool dvdsp_queue(IC705DvDspState *s, uint8_t type, const uint8_t *data, unsigned n)
{
    uint8_t msg[MSG_MAX];
    unsigned i;

    assert(n + 3 <= 45);
    if (s->out_count + n + 3 > OUT_MAX) {
        return false;
    }
    msg[0] = n + 2;
    msg[1] = type;
    memcpy(&msg[2], data, n);
    msg[n + 2] = 0xff;
    for (i = 0; i < n + 3; i++) {
        s->out[(s->out_head + s->out_count++) % OUT_MAX] = msg[i];
    }
    dvdsp_update_attn(s);
    return true;
}

/* Payload sizes from the E140 senders, 0x202019f4..0x20201f48.
 * These settings have no individual ACK opcode in the receive dispatcher.
 * Accept them and report current state (02), rather than echoing command types
 * that the CPU would interpret as received headers or slow data. */
static int dvdsp_config_size(uint8_t type)
{
    switch (type) {
    case 0x01: return 6;
    case 0x03: return 39;
    case 0x05: return 1;
    case 0x07: return 7;
    case 0x30: return 16;
    case 0x31: return 10;
    case 0x40: return 2;
    default: return -1;
    }
}

/* Inject already-decoded DSP reports, not over-the-air GMSK/AMBE. */
static void dvdsp_set_event(Object *obj, const char *value, Error **errp)
{
    IC705DvDspState *s = IC705_DVDSP(obj);
    uint8_t msg[43];
    unsigned n = 0, expected;
    const char *p = value;

    while (*p) {
        while (qemu_isspace(*p)) {
            p++;
        }
        if (!*p) {
            break;
        }
        if (n == sizeof(msg) || !qemu_isxdigit(p[0]) ||
            !qemu_isxdigit(p[1]) || (p[2] && !qemu_isspace(p[2]))) {
            error_setg(errp, "ic705-dvdsp: event needs space-separated hex bytes");
            return;
        }
        msg[n++] = (g_ascii_xdigit_value(p[0]) << 4) |
                   g_ascii_xdigit_value(p[1]);
        p += 2;
    }
    if (!n) {
        error_setg(errp, "ic705-dvdsp: empty event");
        return;
    }
    switch (msg[0]) {
    case 0x02: expected = 2; break;
    case 0x04: expected = 42; break;
    case 0x08: expected = 7; break;
    case 0x0c: expected = 2; break;
    default:
        error_setg(errp, "ic705-dvdsp: unsupported RX event %02x", msg[0]);
        return;
    }
    if (n != expected + 1) {
        error_setg(errp, "ic705-dvdsp: event %02x needs %u payload bytes",
                   msg[0], expected);
        return;
    }
    if (s->sleeping) {
        error_setg(errp, "ic705-dvdsp: select DV mode before injecting RX events");
        return;
    }
    if (!dvdsp_queue(s, msg[0], msg + 1, expected)) {
        error_setg(errp, "ic705-dvdsp: reply queue full");
        return;
    }
    if (msg[0] == 0x02) {
        memcpy(s->state, msg + 1, 2);
    } else if (msg[0] == 0x0c) {
        s->state[0] &= ~8;
    }
    s->events++;
    rza1h_debug("dvdsp", "RX event %02x (%u bytes)", msg[0], expected);
}

static bool dvdsp_enabled(Object *obj, Error **errp)
{
    return !IC705_DVDSP(obj)->sleeping;
}

static void dvdsp_sleep(void *opaque, int n, int level)
{
    IC705DvDspState *s = opaque;

    s->sleeping = level;
    if (level) {
        memset(s->state, 0, sizeof(s->state));
    }
}

static void dvdsp_queue_version(IC705DvDspState *s)
{
    /* Only bytes 8-11 are checked; see the file comment. */
    char ver[21] = "        1.41        ";

    if (s->version) {
        memcpy(&ver[8], s->version, 4);
    }
    dvdsp_queue(s, 0x00, (const uint8_t *)ver, 20);
}

static void dvdsp_boot_report(void *opaque)
{
    IC705DvDspState *s = opaque;

    rza1h_debug("dvdsp", "power-on version report");
    dvdsp_queue_version(s);
}

static void dvdsp_message(IC705DvDspState *s)
{
    uint8_t type = s->in[1];
    unsigned n = s->in[0] - 2;
    g_autofree char *hex = NULL;
    GString *g = g_string_new(NULL);

    for (unsigned i = 0; i <= s->in[0]; i++) {
        g_string_append_printf(g, " %02x", s->in[i]);
    }
    hex = g_string_free(g, false);
    rza1h_debug("dvdsp", "msg%s", hex);

    s->commands++;
    if (type == 0x00 && n == 1) {
        dvdsp_queue_version(s);
    } else if (n == dvdsp_config_size(type)) {
        memcpy(s->config[type], s->in + 2, n);
        s->configurations++;
        dvdsp_queue(s, 0x02, s->state, sizeof(s->state));
    }
}

static uint32_t dvdsp_transfer(SSIPeripheral *dev, uint32_t mosi)
{
    IC705DvDspState *s = IC705_DVDSP(dev);
    uint8_t b = mosi, miso = 0xff;

    if (s->first) {
        s->first = false;
        /* One complete message per 45-byte exchange. In particular a queued
         * header (45 bytes itself) must not start behind a shorter reply. */
        s->sending = s->out_count ? s->out[s->out_head] + 1 : 0;
    }
    if (s->sending && s->out_count) {
        miso = s->out[s->out_head];
        s->out_head = (s->out_head + 1) % OUT_MAX;
        s->out_count--;
        if (!--s->sending) {
            dvdsp_update_attn(s);
        }
    }

    if (!s->in_len) {
        if (b >= 2 && b <= 44) {
            s->in[s->in_len++] = b;
        }
    } else {
        s->in[s->in_len++] = b;
        if (s->in_len == s->in[0] + 1u) {
            if (b == 0xff) {
                dvdsp_message(s);
            }
            s->in_len = 0;
        }
    }
    return miso;
}

static int dvdsp_set_cs(SSIPeripheral *dev, bool select)
{
    IC705DvDspState *s = IC705_DVDSP(dev);

    if (select) {
        s->first = true;
    }
    return 0;
}

static void dvdsp_realize(SSIPeripheral *dev, Error **errp)
{
    IC705DvDspState *s = IC705_DVDSP(dev);

    /* Each release compares its own literal (705E110 "1.30", 705E130 "1.32", 705E140 "1.41";
     * the .dat header carries it and build_flash.py passes it). Unset keeps "1.41". */
    if (s->version && strlen(s->version) != 4) {
        error_setg(errp, "ic705-dvdsp: version must be X.YY, not '%s'", s->version);
        return;
    }
    qdev_init_gpio_out_named(DEVICE(dev), &s->attn, "attn", 1);
    s->boot_timer = timer_new_ns(QEMU_CLOCK_VIRTUAL, dvdsp_boot_report, s);
}

static void dvdsp_reset(DeviceState *dev)
{
    IC705DvDspState *s = IC705_DVDSP(dev);

    s->in_len = 0;
    s->out_head = s->out_count = 0;
    s->sending = 0;
    s->first = false;
    s->sleeping = true;
    memset(s->config, 0, sizeof(s->config));
    memset(s->state, 0, sizeof(s->state));
    s->configurations = s->commands = s->events = 0;
    dvdsp_update_attn(s);
    timer_mod(s->boot_timer, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) + BOOT_REPORT_NS);
}

static const Property dvdsp_props[] = {
    DEFINE_PROP_STRING("version", IC705DvDspState, version),
};

static void dvdsp_init(Object *obj)
{
    IC705DvDspState *s = IC705_DVDSP(obj);

    qdev_init_gpio_in_named(DEVICE(obj), dvdsp_sleep, "sleep", 1);
    object_property_add_str(obj, "event", NULL, dvdsp_set_event);
    object_property_add_bool(obj, "enabled", dvdsp_enabled, NULL);
    object_property_add_uint64_ptr(obj, "configurations", &s->configurations,
                                   OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "commands", &s->commands,
                                   OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "events", &s->events,
                                   OBJ_PROP_FLAG_READ);
}

static void dvdsp_class_init(ObjectClass *oc, const void *data)
{
    SSIPeripheralClass *k = SSI_PERIPHERAL_CLASS(oc);

    device_class_set_props(DEVICE_CLASS(oc), dvdsp_props);

    device_class_set_legacy_reset(DEVICE_CLASS(oc), dvdsp_reset);
    k->realize = dvdsp_realize;
    k->transfer = dvdsp_transfer;
    k->set_cs = dvdsp_set_cs;
    k->cs_polarity = SSI_CS_HIGH;
}

static const TypeInfo dvdsp_info = {
    .name          = TYPE_IC705_DVDSP,
    .parent        = TYPE_SSI_PERIPHERAL,
    .instance_size = sizeof(IC705DvDspState),
    .instance_init = dvdsp_init,
    .class_init    = dvdsp_class_init,
};

static void dvdsp_register_types(void)
{
    type_register_static(&dvdsp_info);
}

type_init(dvdsp_register_types)
