/*
 * IC-9700 DV DSP (a TI C5517, which Icom's messages call the "DV DSP") as the main CPU
 * sees it: an SSI peripheral on RSPI0, plus its request line into the CPLD.
 *
 * This was ic9700_subcpu.c. The unit on RSPI0 was first taken for the STM32F030 on the
 * parts list; the firmware says otherwise (notes/bring-up.md gate 24): a wrong version
 * from it gives "DV DSP firmware version is different", and Icom's "sub CPU" is the unit
 * on SCIF3. The machine's subcpu-script and subcpu-period-ms keep their names so that
 * existing command lines and tools/panel.py go on working.
 *
 * The link, from both firmwares (main E1.50 @0x2020bf10..0x2020ea48; the DSP's
 * dispatcher at 0x925F and reply table at word 0xFE89):
 *   - SPI, main the master, full duplex, 8-bit. The DSP's idle byte is 0xFF.
 *   - Frames both ways: L, then L bytes: opcode, payload, 0xFF. The DSP takes L in
 *     2..0xA5 and keys a frame by (L << 8) | opcode; main takes L up to 0x2D and checks
 *     each opcode's L against a table (@0x2020c110).
 *   - The DSP raises its request line (CPLD +0xa bit 1, read @0x2020e2c8) while it has
 *     bytes to send, and main clocks them out with dummy 0xFF writes. Main sends its own
 *     frames whenever it likes; what comes back during one is parsed as well.
 *
 * Main -> DSP. Main keeps a shadow of every setting at 0x20664000 and a dirty bitmap at
 * 0x204113a6; a 13-step round robin (@0x2020e280) sends whatever is dirty. Almost all
 * of it is state that the DSP takes silently:
 *   03 00  status request; payload 01. Answered with op 00.
 *   08 01  operating bits (DV enable per band and the like); answered here with op 02.
 *   29 03  TX header: flags 3, RPT2 8, RPT1 8, UR 8, MY 8, MY2 4 (no CRC).
 *   03 05, 09 07, 04 40   single settings.     12 30, 0C 31   configuration, sent at init.
 *   10 70, 10 77  a 14-byte DV frame for one of two 8-deep queues (terminal/access-point
 *         style traffic: sequence, flags, 9 voice, 3 data). Acked with op 71 / 78
 *         echoing byte 0; main sends no more on that queue until the echo comes back.
 *   02 72  how much room is in the queue; answered with op 73 (free slots, 0..7).
 *   29 74, 29 76  headers for those queues.
 *   The DSP also knows 04 14/15/16, 04 C1, 07 01, 08 12 and A5 17, which main E1.50
 *   never sends; they are taken silently.
 *
 * DSP -> main, the replies main handles (the DSP also has 18, 19, 1A, C0, C1, CC and CE,
 * which main's length table rejects):
 *   00 L16  status: 0-7 a second version ("1.10-000" in E1.50's DSP), 8-15 the DSP
 *           firmware version, 16-19 four self-test flags. Main copies 8-15 into the
 *           version table (+0x2a) that the power-up check compares with "3.62" (gate 14),
 *           and 0-7 into +0x32, which nothing checks.
 *   02 L4   DSP state, two bytes (per-band receive and transmit activity).
 *   04 L2C, 75 L2C  a received header; 06, 08, 09, 0C, 41, 60  receive-side reports.
 *   71/73/78 L3  the acks above.
 * With no RF and no vocoder in the emulator, the DSP never hears anything: it reports
 * an idle state and no receive traffic, which is what a real one does on a quiet band.
 *
 * When main waits: only for the status. At power-up (@0x202080b0) main waits up to 2 s
 * for one, which the real DSP sends unprompted once it has initialised (DSP @0x18262);
 * failing that main sends 03 00 01 FF and waits 400 ms more. With no status the version
 * slot stays empty and the power-up check puts up the "DV DSP" update screen. Nothing
 * else in main's driver times out on a reply; while neither band is in DV it stops
 * talking to the DSP altogether (@0x2020c878).
 *
 * This model sends the status at reset, the way the DSP does after its own start-up,
 * and answers commands as above. Its version comes from "version" (and "version-b" for
 * bytes 0-7); four characters are padded with zeros, which is what the old default
 * script sent. "script", the machine's subcpu-script, is the old way and still wins:
 * its bytes are sent as they are at reset, and an op-00 frame in it becomes the status
 * every later 03 00 is answered with. Frames and acks are logged with
 * RZA1H_DEBUG=dvdsp, every byte with dvdspbyte.
 * SPDX-License-Identifier: GPL-2.0-or-later
 */
#include "qemu/osdep.h"
#include "hw/core/irq.h"
#include "hw/core/qdev-properties.h"
#include "hw/ssi/ssi.h"
#include "qom/object.h"
#include "qemu/timer.h"
#include "rza1h_debug.h"
#include "ic9700.h"

OBJECT_DECLARE_SIMPLE_TYPE(IC9700DvDspState, IC9700_DVDSP)

#define DVDSP_LEN_MIN    2
#define DVDSP_LEN_MAX    0xa5           /* the DSP's own limit; A5 17 is its bulk frame */
#define DVDSP_TXQ        1024           /* replies waiting; the DSP's own ring is 256 */
#define DVDSP_STATUS_LEN 20
#define DVDSP_TXQ_SLOTS  7              /* op 73 when a DV-frame queue is empty */

/* Frame keys, (L << 8) | opcode, main -> DSP. */
enum {
    KEY_STATUS   = 0x0300,
    KEY_MODE     = 0x0801,
    KEY_DVQ_A    = 0x1070,
    KEY_ROOM     = 0x0272,
    KEY_DVQ_B    = 0x1077,
};

struct IC9700DvDspState {
    SSIPeripheral parent_obj;
    qemu_irq req;
    char *version, *version_b, *script;
    uint32_t status_period_ms;
    QEMUTimer *status_timer;

    uint8_t status[DVDSP_STATUS_LEN];   /* op-00 payload */
    uint8_t *script_bytes;
    int script_len;

    /* Replies on their way to main. */
    uint8_t txq[DVDSP_TXQ];
    int tx_head, tx_count;

    /* The frame coming in from main. */
    uint8_t rx[DVDSP_LEN_MAX + 1];      /* L and the L bytes after it */
    int rx_len;
    bool rx_resync;                     /* after a bad frame, wait for an idle 0xFF */

    uint8_t state[2];                   /* what op 02 reports: idle */
    bool state_sent;
};

static void dvdsp_update_req(IC9700DvDspState *s)
{
    qemu_set_irq(s->req, s->tx_count > 0);
}

static void dvdsp_log_frame(const char *what, const uint8_t *f, int n)
{
    if (rza1h_debug_enabled("dvdsp")) {
        g_autoptr(GString) hex = g_string_new(NULL);

        for (int i = 0; i < n; i++) {
            g_string_append_printf(hex, " %02x", f[i]);
        }
        rza1h_debug("dvdsp", "%s%s", what, hex->str);
    }
}

static void dvdsp_queue_bytes(IC9700DvDspState *s, const uint8_t *b, int n)
{
    if (s->tx_count + n > DVDSP_TXQ) {
        rza1h_debug("dvdsp", "reply queue full: %d bytes dropped", n);
        return;
    }
    for (int i = 0; i < n; i++) {
        s->txq[(s->tx_head + s->tx_count++) % DVDSP_TXQ] = b[i];
    }
    dvdsp_update_req(s);
}

/* One frame, L op payload FF, L counting from op to FF. */
static void dvdsp_reply(IC9700DvDspState *s, uint8_t op, const uint8_t *payload, int n)
{
    uint8_t f[DVDSP_STATUS_LEN + 3];

    assert(n + 3 <= (int)sizeof(f));
    f[0] = n + 2;
    f[1] = op;
    memcpy(f + 2, payload, n);
    f[n + 2] = 0xff;
    dvdsp_log_frame("dsp  ->", f, n + 3);
    dvdsp_queue_bytes(s, f, n + 3);
}

static void dvdsp_send_status(IC9700DvDspState *s)
{
    dvdsp_reply(s, 0x00, s->status, sizeof(s->status));
}

/* A whole frame from main: f[0] = L, f[1] = opcode, payload, f[L] = 0xFF. */
static void dvdsp_command(IC9700DvDspState *s, const uint8_t *f)
{
    unsigned key = f[0] << 8 | f[1];
    uint8_t b;

    dvdsp_log_frame("main ->", f, f[0] + 1);
    switch (key) {
    case KEY_STATUS:
        dvdsp_send_status(s);
        break;
    case KEY_MODE:
        /* The DSP reports its state whenever it changes. Here it never does, but the
         * first configuration is the point at which a real one has something to say,
         * so main gets the (idle) state once. */
        if (!s->state_sent) {
            dvdsp_reply(s, 0x02, s->state, sizeof(s->state));
            s->state_sent = true;
        }
        break;
    case KEY_DVQ_A:
    case KEY_DVQ_B:
        /* Queued and gone: with nothing on air the queue never fills, so every frame
         * is acked. The ack is the frame's own first byte, which main matches. */
        dvdsp_reply(s, key == KEY_DVQ_A ? 0x71 : 0x78, f + 2, 1);
        break;
    case KEY_ROOM:
        b = DVDSP_TXQ_SLOTS;
        dvdsp_reply(s, 0x73, &b, 1);
        break;
    case 0x2903: case 0x0305: case 0x0907: case 0x1230: case 0x0c31: case 0x0440:
    case 0x2974: case 0x2976:
    case 0x0414: case 0x0415: case 0x0416: case 0x04c1: case 0x0701: case 0x0812:
    case 0xa517:
        break;                          /* settings: taken without a word */
    default:
        rza1h_debug("dvdsp", "unknown frame %04x ignored", key);
        break;
    }
}

/* The DSP's receive parser (DSP @0x9623): idle 0xFF, a length, then that many bytes of
 * which the last must be 0xFF. Anything else throws the frame away and waits for idle. */
static void dvdsp_rx_byte(IC9700DvDspState *s, uint8_t b)
{
    if (s->rx_resync) {
        s->rx_resync = b != 0xff;
        return;
    }
    if (!s->rx_len) {
        if (b == 0xff) {
            return;
        }
        if (b < DVDSP_LEN_MIN || b > DVDSP_LEN_MAX) {
            rza1h_debug("dvdsp", "bad length %02x", b);
            s->rx_resync = true;
            return;
        }
    }
    s->rx[s->rx_len++] = b;
    if (s->rx_len <= s->rx[0]) {
        return;
    }
    s->rx_len = 0;
    if (b != 0xff) {
        dvdsp_log_frame("main -> (no terminator)", s->rx, s->rx[0] + 1);
        s->rx_resync = true;
        return;
    }
    dvdsp_command(s, s->rx);
}

static uint32_t dvdsp_transfer(SSIPeripheral *dev, uint32_t mosi)
{
    IC9700DvDspState *s = IC9700_DVDSP(dev);
    uint8_t miso = 0xff;

    if (s->tx_count) {
        miso = s->txq[s->tx_head];
        s->tx_head = (s->tx_head + 1) % DVDSP_TXQ;
        s->tx_count--;
    }
    rza1h_debug("dvdspbyte", "mosi %02x miso %02x", mosi & 0xff, miso);
    /* The reply to this byte, if it ends a frame, goes after what is already queued. */
    dvdsp_rx_byte(s, mosi);
    dvdsp_update_req(s);
    return miso;
}

static void dvdsp_status_tick(void *opaque)
{
    IC9700DvDspState *s = opaque;

    if (!s->tx_count) {
        dvdsp_send_status(s);
    }
    timer_mod(s->status_timer, qemu_clock_get_ms(QEMU_CLOCK_VIRTUAL) + s->status_period_ms);
}

/* "X.YY" or "X.YY-ZZZ" into an 8-byte field; short strings are zero-padded, so "3.62"
 * gives the frame the old default script sent. */
static void dvdsp_put_version(uint8_t *field, const char *v)
{
    memset(field, 0, 8);
    if (v) {
        memcpy(field, v, MIN(strlen(v), 8));
    }
}

/* Hex bytes, comma separated or run together ("0371..."): a value given through -M
 * needs the latter, as -M splits on commas. */
static void dvdsp_parse_script(IC9700DvDspState *s)
{
    const char *e = s->script;

    s->script_bytes = g_malloc(strlen(e) / 2 + 1);
    if (!strchr(e, ',')) {
        for (; e[0] && e[1]; e += 2) {
            char b[3] = { e[0], e[1], 0 };
            s->script_bytes[s->script_len++] = strtoul(b, NULL, 16);
        }
        return;
    }
    while (e && *e) {
        s->script_bytes[s->script_len++] = strtoul(e, NULL, 16);
        e = strchr(e, ',');
        e = e ? e + 1 : NULL;
    }
}

/* An op-00 frame in the script is the status from then on. */
static void dvdsp_script_status(IC9700DvDspState *s)
{
    const uint8_t *b = s->script_bytes;

    for (int i = 0; i < s->script_len; ) {
        int len = b[i];

        if (len == 0xff) {
            i++;
            continue;
        }
        if (i + len >= s->script_len) {
            break;
        }
        if (len == DVDSP_STATUS_LEN + 2 && b[i + 1] == 0x00 && b[i + len] == 0xff) {
            memcpy(s->status, b + i + 2, DVDSP_STATUS_LEN);
        }
        i += len + 1;
    }
}

static void dvdsp_realize(SSIPeripheral *dev, Error **errp)
{
    IC9700DvDspState *s = IC9700_DVDSP(dev);

    qdev_init_gpio_out_named(DEVICE(dev), &s->req, "req", 1);
    dvdsp_put_version(s->status, s->version_b);
    dvdsp_put_version(s->status + 8, s->version);
    if (s->script && *s->script) {
        dvdsp_parse_script(s);
        dvdsp_script_status(s);
    }
    if (s->status_period_ms) {
        s->status_timer = timer_new_ms(QEMU_CLOCK_VIRTUAL, dvdsp_status_tick, s);
        timer_mod(s->status_timer,
                  qemu_clock_get_ms(QEMU_CLOCK_VIRTUAL) + s->status_period_ms);
    }
}

static void dvdsp_reset(DeviceState *dev)
{
    IC9700DvDspState *s = IC9700_DVDSP(dev);

    s->tx_head = s->tx_count = 0;
    s->rx_len = 0;
    s->rx_resync = false;
    memset(s->state, 0, sizeof(s->state));
    s->state_sent = false;
    /* What the DSP says once it is up, before main asks (DSP @0x18262). */
    if (s->script_len) {
        dvdsp_log_frame("dsp  -> (script)", s->script_bytes, s->script_len);
        dvdsp_queue_bytes(s, s->script_bytes, s->script_len);
    } else {
        dvdsp_send_status(s);
    }
    dvdsp_update_req(s);
}

static const Property dvdsp_props[] = {
    DEFINE_PROP_STRING("version", IC9700DvDspState, version),
    DEFINE_PROP_STRING("version-b", IC9700DvDspState, version_b),
    DEFINE_PROP_STRING("script", IC9700DvDspState, script),
    DEFINE_PROP_UINT32("status-period-ms", IC9700DvDspState, status_period_ms, 0),
};

static void dvdsp_class_init(ObjectClass *oc, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(oc);
    SSIPeripheralClass *k = SSI_PERIPHERAL_CLASS(oc);

    k->realize = dvdsp_realize;
    k->transfer = dvdsp_transfer;
    /* SSL is not wired: the DSP is the only device on RSPI0. */
    k->cs_polarity = SSI_CS_NONE;
    device_class_set_legacy_reset(dc, dvdsp_reset);
    device_class_set_props(dc, dvdsp_props);
}

static const TypeInfo dvdsp_info = {
    .name = TYPE_IC9700_DVDSP,
    .parent = TYPE_SSI_PERIPHERAL,
    .instance_size = sizeof(IC9700DvDspState),
    .class_init = dvdsp_class_init,
};

static void dvdsp_register(void)
{
    type_register_static(&dvdsp_info);
}
type_init(dvdsp_register)
