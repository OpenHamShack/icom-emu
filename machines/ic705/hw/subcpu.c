/*
 * IC-705 sub CPU (IC901, STM32L051R8) at the far end of the main CPU's SCIF3, as a SCIF peer.
 *
 * What is known (notes/bring-up.md gate 15):
 *   - Framing: FC start, FE end, FF n escapes a data byte n + 0xF0. The main CPU's receive
 *     parser (705E140 0x20120cac) copies a frame's payload into a 54-byte status mirror at
 *     driver+0x73: the first payload byte is the offset (< 0x36), the rest the data. Any FE
 *     clears the driver's busy flag; frames reaching a decoded length of 0x38 are dropped.
 *   - The STM32 side (aux2 image) sends from USART1 in fixed 4-byte bursts, one per change
 *     its poll loop detects, and pulses its SCACK pin (PA10, main P7_9) after each burst. A
 *     4-byte burst is exactly FC <offset> <value> FE: the sub CPU reports one status byte at
 *     a time, as it changes.
 *   - The link is clock-synchronous (SCIF3 SMR = 0x80) with the main CPU clocking. This model
 *     does not reproduce the clocking. It hands bytes over one at a time through the SCIF peer
 *     API, which is what the main CPU's receive path consumes either way.
 * Delivery: one byte per RXI, the next only once the main CPU has taken the previous one
 * (rza1h_scif_rx_pending), and spaced by a real timer. The IC-7300 front panel found that
 * synchronous or bottom-half delivery lets a driver's FIFO-drain loop swallow bytes
 * (machines/ic7300/hw/frontpanel.c); the same applies here.
 *
 * With the SCACK handshake and the two version strings below the main CPU accepts the sub
 * CPU and moves on to its DSP/FPGA version check. The other bytes' meanings (keys, dial,
 * pots) are still being decoded.
 *
 * Behaviour: after reset, and every 50 ms after that, the whole status block goes out byte by
 * byte; in between, any byte that changes. What the 54 bytes mean is still being decoded. The firmware shows "sub CPU not
 * operating normally" until both the handshake and the version strings were right. Every byte is
 * settable at run time over QOM, which allows
 * experiments without a rebuild:
 *     qom-set /machine/subcpu status "00:39,02:01,..."   (offset:value pairs, hex)
 * Frames from the main CPU are logged (RZA1H_DEBUG=subcpu), not yet answered.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include "hw/core/irq.h"
#include "hw/core/qdev.h"
#include "hw/core/qdev-properties.h"
#include "hw/core/sysbus.h"
#include "qapi/error.h"
#include "qemu/module.h"
#include "qemu/timer.h"
#include "qom/object.h"

#include "rz_a1h.h"
#include "rza1h_debug.h"

#define TYPE_IC705_SUBCPU "ic705-subcpu"
OBJECT_DECLARE_SIMPLE_TYPE(IC705SubCpuState, IC705_SUBCPU)

#define STATUS_LEN   0x36
#define BYTE_NS      100000     /* paced delivery, see the file comment */
#define TXQ_LEN      1024
/* Full refresh period. The real sub CPU reports as its inputs change, and with live ADCs
 * (battery, pots) something always changes; a radio whose report stops looks dead. A report
 * sent before the main CPU's driver is listening is simply lost, as at power-on. */
#define REFRESH_NS   (50 * SCALE_MS)

struct IC705SubCpuState {
    SysBusDevice parent_obj;
    DeviceState *scif;
    QEMUTimer *timer;
    QEMUTimer *refresh;
    qemu_irq scack;
    bool req;               /* P7_11 asserted (low) by the main CPU */
    bool scack_high;
    QEMUTimer *rearm_timer;
    uint8_t status[STATUS_LEN];
    uint8_t sent[STATUS_LEN];
    bool sent_valid[STATUS_LEN];
    uint8_t txq[TXQ_LEN];
    unsigned txq_head, txq_count;
    uint8_t frame[64];
    unsigned frame_len;
    bool in_frame;
    uint64_t frames_rx, frames_tx;
    char *version;          /* "version": report bytes 3-8, NULL keeps "1.20-E00" */
    char *version2;         /* "version2": report bytes 9-14, NULL keeps "1.01-E00" */
};

static void subcpu_queue(IC705SubCpuState *s, uint8_t b)
{
    if (s->txq_count < TXQ_LEN) {
        s->txq[(s->txq_head + s->txq_count++) % TXQ_LEN] = b;
    }
}

static void subcpu_queue_data(IC705SubCpuState *s, uint8_t b)
{
    if (b >= 0xFB) {
        subcpu_queue(s, 0xFF);
        subcpu_queue(s, b - 0xF0);
    } else {
        subcpu_queue(s, b);
    }
}

/* Queue a 4-byte report frame for every status byte not yet sent at its current value. */
static void subcpu_report_changes(IC705SubCpuState *s)
{
    for (unsigned i = 0; i < STATUS_LEN; i++) {
        if (s->sent_valid[i] && s->sent[i] == s->status[i]) {
            continue;
        }
        subcpu_queue(s, 0xFC);
        subcpu_queue_data(s, i);
        subcpu_queue_data(s, s->status[i]);
        subcpu_queue(s, 0xFE);
        s->sent[i] = s->status[i];
        s->sent_valid[i] = true;
        s->frames_tx++;
    }
}

static void subcpu_kick(IC705SubCpuState *s)
{
    if (s->txq_count && !timer_pending(s->timer)) {
        timer_mod(s->timer, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) + BYTE_NS);
    }
}

static void subcpu_tick(void *opaque)
{
    IC705SubCpuState *s = opaque;

    if (s->txq_count && s->scif && !rza1h_scif_rx_pending(s->scif)) {
        rza1h_scif_rx_push(s->scif, s->txq[s->txq_head]);
        s->txq_head = (s->txq_head + 1) % TXQ_LEN;
        s->txq_count--;
    }
    subcpu_kick(s);
}

#define REARM_NS 5000   /* SCACK stays high this long after a frame before a held request re-acks */

static void subcpu_set_scack(IC705SubCpuState *s, bool high)
{
    s->scack_high = high;
    qemu_set_irq(s->scack, high);
}

/* The re-arm window has passed: a request still held is a new one. */
static void subcpu_rearm(void *opaque)
{
    IC705SubCpuState *s = opaque;

    if (s->req && s->scack_high) {
        subcpu_set_scack(s, false);
    }
}

static void subcpu_req(void *opaque, int n, int level)
{
    IC705SubCpuState *s = opaque;
    bool req = !level;

    if (req == s->req) {
        return;
    }
    s->req = req;
    rza1h_debug("subcpu", "P7_11 %s", req ? "request" : "release");
    if (req && s->scack_high && !timer_pending(s->rearm_timer)) {
        subcpu_set_scack(s, false);         /* acknowledge */
    } else if (!req) {
        timer_del(s->rearm_timer);
        subcpu_set_scack(s, true);          /* idle */
    }
}

/* A byte the main CPU wrote to SCIF3's FTDR. */
static void subcpu_tx(Object *peer, uint8_t byte)
{
    IC705SubCpuState *s = IC705_SUBCPU(peer);

    rza1h_debug("subcpuraw", "main -> sub %02x", byte);
    if (byte == 0xFC) {
        s->in_frame = true;
        s->frame_len = 0;
    }
    if (s->in_frame && s->frame_len < sizeof(s->frame)) {
        s->frame[s->frame_len++] = byte;
    }
    if (s->in_frame && byte == 0xFE) {
        char hex[3 * sizeof(s->frame) + 1];
        int n = 0;

        for (unsigned i = 0; i < s->frame_len; i++) {
            n += snprintf(hex + n, sizeof(hex) - n, "%s%02x", i ? " " : "", s->frame[i]);
        }
        s->in_frame = false;
        s->frames_rx++;
        /* Frame taken: ready again, whether or not the main CPU has released P7_11 yet. It
         * sometimes starts its next send with P7_11 still low and first waits for SCACK
         * high (0x201209a0), then for the drop that acknowledges the request. */
        subcpu_set_scack(s, true);
        timer_mod(s->rearm_timer, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) + REARM_NS);
        /* Answer at once. The main CPU's bring-up (0x201211b4) sends a command and waits a
         * bounded time for a frame back before it formats the version; leaving it to the 50 ms
         * refresh made the "sub CPU not working" verdict depend on luck. */
        s->sent_valid[0] = false;
        subcpu_report_changes(s);
        subcpu_kick(s);
        rza1h_debug("subcpu", "main -> sub frame #%" PRIu64 ": %s", s->frames_rx, hex);
    }
}

static void subcpu_refresh(void *opaque)
{
    IC705SubCpuState *s = opaque;

    if (s->txq_count < TXQ_LEN / 2) {
        memset(s->sent_valid, 0, sizeof(s->sent_valid));
        subcpu_report_changes(s);
        subcpu_kick(s);
    }
    timer_mod(s->refresh, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) + REFRESH_NS);
}

/*
 * SCACK handshake (705E140 frame builder 0x20120960): with SCACK (P7_9) high, the main CPU
 * pulls P7_11 low to request a transfer, then waits for SCACK to drop as the sub CPU's
 * acknowledgement, and only then sends; if SCACK stays high it times out and the send fails
 * (returns 1), which is why the main CPU never transmitted while SCACK was a fixed idle-high
 * pin. Here SCACK is the sub CPU's state, not a copy of P7_11: high when idle, low to acknowledge
 * a request, high again once a whole frame has arrived (or P7_11 is released), and low again
 * REARM_NS later if P7_11 is still held, which counts as the next request. The real part pulses SCACK after each 4-byte burst too (aux2,
 * PA10); that refinement isn't needed for the main CPU to talk.
 */

static char *subcpu_get_status(Object *obj, Error **errp)
{
    IC705SubCpuState *s = IC705_SUBCPU(obj);
    GString *str = g_string_new("");

    for (unsigned i = 0; i < STATUS_LEN; i++) {
        if (s->status[i]) {
            g_string_append_printf(str, "%s%02x:%02x", str->len ? "," : "", i, s->status[i]);
        }
    }
    return g_string_free(str, false);
}

/* "off:val,off:val" in hex; offsets not named keep their value. */
static void subcpu_set_status(Object *obj, const char *value, Error **errp)
{
    IC705SubCpuState *s = IC705_SUBCPU(obj);
    g_auto(GStrv) parts = g_strsplit(value, ",", -1);

    for (int i = 0; parts[i]; i++) {
        unsigned off, val;

        if (!*parts[i]) {
            continue;
        }
        if (sscanf(parts[i], "%x:%x", &off, &val) != 2 || off >= STATUS_LEN || val > 0xff) {
            error_setg(errp, "status: bad entry '%s' (want off:val in hex, off < 0x36)",
                       parts[i]);
            return;
        }
        s->status[off] = val;
    }
    subcpu_report_changes(s);
    subcpu_kick(s);
}

static void subcpu_reset(DeviceState *dev)
{
    IC705SubCpuState *s = IC705_SUBCPU(dev);

    memset(s->sent_valid, 0, sizeof(s->sent_valid));
    s->txq_head = s->txq_count = 0;
    s->in_frame = false;
    s->req = false;
    timer_del(s->rearm_timer);
    subcpu_set_scack(s, true);
    subcpu_report_changes(s);   /* the power-on report */
    subcpu_kick(s);
    timer_mod(s->refresh, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) + REFRESH_NS);
}

static void subcpu_init(Object *obj)
{
    IC705SubCpuState *s = IC705_SUBCPU(obj);

    s->timer = timer_new_ns(QEMU_CLOCK_VIRTUAL, subcpu_tick, s);
    s->refresh = timer_new_ns(QEMU_CLOCK_VIRTUAL, subcpu_refresh, s);
    s->rearm_timer = timer_new_ns(QEMU_CLOCK_VIRTUAL, subcpu_rearm, s);
    qdev_init_gpio_in_named(DEVICE(obj), subcpu_req, "req", 1);
    qdev_init_gpio_out_named(DEVICE(obj), &s->scack, "scack", 1);
    s->status[0] = 0x39;
    /* Two version strings, ASCII, formatted by 0x201213b4 into S2 (0x203e1b30) as
     * "X.YY-ZZZ": report bytes 3-8 -> S2+0, which 0x20079a28 requires to be "1.20-E00" (a J
     * radio takes another branch), and bytes 9-14 -> S2+8, where "0.00-000" (the default when
     * no report arrived) means "sub CPU not working" and "0.01-000" is refused too. 1.01 is
     * the sub CPU version in Icom's 705 firmware release notes. */
    memcpy(&s->status[3], "120E00", 6);
    memcpy(&s->status[9], "101E00", 6);
    /* Bytes 31-48 are nine 14-bit readings, 7 bits per byte, high first (0x201215b4). The
     * seventh, bytes 43/44, lands in 0x203e1dd0, and 0x200607dc inhibits transmit whenever it
     * is 6 or less or 983 or more (0x203806f6 bit 0; the TX icon turns grey); 0x2000bbcc
     * raises an error state from 382 up, and CI-V scales it by 255/1023, so it is a 10-bit
     * ADC reading. Which sensor it is is not known. 0 made the radio refuse to transmit;
     * 150 sits inside every limit, and the icon shows the red outline of normal receive. */
    s->status[43] = 150 >> 7;
    s->status[44] = 150 & 0x7f;
    object_property_add_str(obj, "status", subcpu_get_status, subcpu_set_status);
    /* IC705_SUBCPU_STATUS="off:val,..." seeds the power-on report, for experiments on what
     * the main CPU checks at boot (the QOM property is too late for that). */
    if (getenv("IC705_SUBCPU_STATUS")) {
        subcpu_set_status(obj, getenv("IC705_SUBCPU_STATUS"), &error_fatal);
    }
}

/* "X.YY-ZZZ" into the six report bytes the main CPU formats back into that shape. */
static bool subcpu_put_version(uint8_t *dst, const char *v, const char *prop, Error **errp)
{
    if (strlen(v) != 8 || v[1] != '.' || v[4] != '-') {
        error_setg(errp, "ic705-subcpu: %s must look like 1.20-E00, not '%s'", prop, v);
        return false;
    }
    memcpy(dst, (const char[6]){ v[0], v[2], v[3], v[5], v[6], v[7] }, 6);
    return true;
}

/*
 * Every firmware release checks the version strings against literals of its own (705E140:
 * "1.20-E00" at 0x20079c88; the J releases "1.20-J00"), so a model hard-wired to one release
 * makes the others show "sub CPU firmware is wrong version". The properties let a launcher
 * report what the release being run expects (build_flash.py reads it from the .dat header);
 * left unset, the report is today's, so a plain launch is unchanged. Applied at realize so
 * IC705_SUBCPU_STATUS seeding in instance_init still works and can be overridden here.
 */
static void subcpu_realize(DeviceState *dev, Error **errp)
{
    IC705SubCpuState *s = IC705_SUBCPU(dev);

    if (s->version && !subcpu_put_version(&s->status[3], s->version, "version", errp)) {
        return;
    }
    if (s->version2) {
        subcpu_put_version(&s->status[9], s->version2, "version2", errp);
    }
}

static const Property subcpu_props[] = {
    DEFINE_PROP_LINK("scif", IC705SubCpuState, scif, TYPE_DEVICE, DeviceState *),
    DEFINE_PROP_STRING("version", IC705SubCpuState, version),
    DEFINE_PROP_STRING("version2", IC705SubCpuState, version2),
};

static void subcpu_class_init(ObjectClass *oc, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(oc);
    RZA1HScifPeerClass *pc = RZA1H_SCIF_PEER_CLASS(oc);

    device_class_set_props(dc, subcpu_props);
    dc->realize = subcpu_realize;
    device_class_set_legacy_reset(dc, subcpu_reset);
    pc->tx = subcpu_tx;
}

static const TypeInfo subcpu_info = {
    .name          = TYPE_IC705_SUBCPU,
    .parent        = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(IC705SubCpuState),
    .instance_init = subcpu_init,
    .class_init    = subcpu_class_init,
    .interfaces    = (const InterfaceInfo[]) {
        { TYPE_RZA1H_SCIF_PEER },
        { }
    },
};

static void subcpu_register_types(void)
{
    type_register_static(&subcpu_info);
}

type_init(subcpu_register_types)
