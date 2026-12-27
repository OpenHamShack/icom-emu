/*
 * IC-9700: the unit at the far end of SCIF3, as the main CPU sees it.
 *
 * Which chip this is has not been settled. The service manual labels its ready line
 * (P0_5) CPLD_INT, so it may be the FPGA by way of the CPLD; it is named after its bus
 * until that is known. (The IC-705 also sends its SCIF3 frames by DMAC ch15.)
 *
 * What it is needed for: at power-up main @0x20104a58 sends this unit a register block and
 * reads back its own, from which it takes two version strings into the version table at
 * 0x204799dc (+0 and +8). The power-up check @0x200698a8 raises alarm 0, the "SUB CPU is
 * not working" dialog, while +8 still holds its "0.00-000" placeholder, and alarm 1 unless
 * +0 is "2.10-E00" (notes/bring-up.md gate 16).
 *
 * The link, from 9700E150 (main @0x201042ec send, @0x2010453c receive, @0x201045c8 RX ISR):
 *   frames   FC <offset> <data...> FE; a byte >= 0xFB goes as FF, byte - 0xF0.
 *            Main -> unit: offset 0, 0x13 bytes (the unit's control registers).
 *            Unit -> main: offset + up to 0x34 bytes, landing at main's 0x204b8020+0x62+offset.
 *   P0_5     unit -> main, "ready": main waits for it high before a send, then drops P5_5
 *            and waits for P0_5 low (the unit's ack) before sending the frame by DMA ch15.
 *   P5_5     main -> unit, request (low while main wants to send).
 *   P5_4     the unit's TX line (main's RxD3). The unit holds it low to say a reply is
 *            waiting; main polls PPR5 bit 4 about 2 ms after a send.
 *   P5_3     main's TxD3, switched to a GPIO and driven low to say "send it now"; driven
 *            high again once main's ISR has the reply's FE.
 * So each exchange is: ready, request, ack, frame in, reply-waiting, send-now, frame out.
 *
 * Main's register block, as far as known: byte 5 bit 0 is transmit. Main writes `05 01 01`
 * (offset 5, two bytes) when the radio starts transmitting and `05 00 00` when it stops, in
 * every mode and however the key-down came (notes/bring-up.md gate 23); nothing else in the
 * block changes with it. The unit keeps main's block and drives its "transmit" output from
 * that bit, for the parts of the radio that need to know (the USB codec's modulation input,
 * ic9700_audio.c). [inferred: the bit's meaning, from those two writes only.]
 *
 * Reply contents, as main reads them (offsets into the unit's 0x34-byte block):
 *   0x00..0x02  copied to 0x20479e40 (meaning unknown; zero)
 *   0x03..0x08  version for table +0 as "XYYZZZ" -> "X.YY-ZZZ" ("version-a")
 *   0x09..0x0e  version for table +8, same form ("version-b")
 *   0x0f..0x26  copied to 0x20479e44 (unknown; zero)
 *   0x27..0x2e  read as 7-bit pairs by main @0x20104d98 (unknown; zero)
 * SPDX-License-Identifier: GPL-2.0-or-later
 */
#include "qemu/osdep.h"
#include "qapi/error.h"
#include "hw/core/irq.h"
#include "hw/core/qdev-properties.h"
#include "hw/core/sysbus.h"
#include "qemu/timer.h"
#include "qom/object.h"
#include "rz_a1h.h"
#include "rza1h_debug.h"
#include "ic9700.h"

OBJECT_DECLARE_SIMPLE_TYPE(IC9700Scif3UnitState, IC9700_SCIF3UNIT)

#define UNIT_REPLY_LEN   0x34
#define UNIT_FRAME_MAX   0x40
#define UNIT_CTL_TX      0x05       /* main's block: bit 0 transmit */
#define UNIT_KEY_CONTACTS 0x33      /* reply byte: bits 0/1 = key-jack contacts, active-low (1=open/idle) */
/* Reply-waiting goes low this long after a frame ends (main looks after ~2 ms), and a
 * reply byte goes out at most this often (the SCIF holds one byte; see rx_pending). */
#define UNIT_REPLY_DELAY_NS  (500 * SCALE_US)
#define UNIT_BYTE_NS         (100 * SCALE_US)

struct IC9700Scif3UnitState {
    SysBusDevice parent_obj;
    DeviceState *scif;
    char *version_a, *version_b;
    qemu_irq ready, attn;           /* P0_5, P5_4 */
    qemu_irq transmit;              /* main's block byte 5 bit 0, see the file comment */
    uint8_t ctl[UNIT_FRAME_MAX];    /* main's register block, as last written */
    bool req, sendnow;              /* last levels of P5_5, P5_3 (low = asserted) */
    bool key_down;                  /* test input: key-jack contacts closed (see "key-down") */
    /* Frame being received from main. */
    uint8_t in[UNIT_FRAME_MAX];
    int in_len;
    bool in_frame, in_esc;
    /* Frame going to main, already escaped. */
    uint8_t out[2 * UNIT_REPLY_LEN + 4];
    int out_len, out_pos;
    bool reply_waiting;
    uint8_t regs[UNIT_REPLY_LEN];
    QEMUTimer *timer;
};

static void unit_build_reply(IC9700Scif3UnitState *s)
{
    int n = 0;

    s->out[n++] = 0xfc;
    s->out[n++] = 0x00;
    for (int i = 0; i < UNIT_REPLY_LEN; i++) {
        uint8_t b = s->regs[i];

        if (b >= 0xfb) {
            s->out[n++] = 0xff;
            b -= 0xf0;
        }
        s->out[n++] = b;
    }
    s->out[n++] = 0xfe;
    s->out_len = n;
    s->out_pos = 0;
}

static void unit_timer(void *opaque)
{
    IC9700Scif3UnitState *s = opaque;
    int64_t now = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);

    if (!s->sendnow) {
        /* A frame from main has ended: say a reply is waiting. */
        if (!s->reply_waiting && s->out_len) {
            s->reply_waiting = true;
            qemu_irq_lower(s->attn);
            rza1h_debug("scif3unit", "reply waiting");
        }
        return;
    }
    if (s->out_pos < s->out_len) {
        if (!rza1h_scif_rx_pending(s->scif)) {
            rza1h_scif_rx_push(s->scif, s->out[s->out_pos++]);
        }
        if (s->out_pos < s->out_len) {
            timer_mod(s->timer, now + UNIT_BYTE_NS);
            return;
        }
        /* Forget the reply as soon as its FE is handed over, not a tick later. Main's
         * RX ISR (@0x201045c8) raises P5_3 the moment it has the FE, so on the next tick
         * this function used to see "send-now released, reply still queued", announce the
         * same reply again on P5_4, and then, when main's poller (@0x20104ff4) answered
         * by dropping P5_3, find nothing left to send. Main's link state (0x204b8020+0x4e)
         * then stayed at 2, receiving, for good; its RX timeout (@0x20104168) only
         * re-arms the receiver. Nothing shows while the radio runs, but the power-off
         * loop (@0x20069148) waits for that state to be 0 (@0x20104228), so POWER OFF
         * never finished and the settings were never saved. */
        rza1h_debug("scif3unit", "reply sent (%d bytes)", s->out_len);
        s->out_len = 0;
    }
}

static void unit_frame(IC9700Scif3UnitState *s)
{
    if (rza1h_debug_enabled("scif3unit")) {
        g_autoptr(GString) hex = g_string_new(NULL);

        for (int i = 0; i < s->in_len; i++) {
            g_string_append_printf(hex, " %02x", s->in[i]);
        }
        rza1h_debug("scif3unit", "main ->%s", hex->str);
    }
    qemu_irq_raise(s->ready);
    if (s->in_len >= 2) {
        int off = s->in[0], n = MIN(s->in_len - 1, UNIT_FRAME_MAX - off);
        bool was = s->ctl[UNIT_CTL_TX] & 1;

        if (n > 0) {
            memcpy(&s->ctl[off], &s->in[1], n);
        }
        if ((s->ctl[UNIT_CTL_TX] & 1) != was) {
            rza1h_debug("scif3unit", "transmit %s", was ? "off" : "on");
            qemu_set_irq(s->transmit, !was);
        }
    }
    /* Every register-block write is answered with the unit's block; what main does with
     * the short FB commands (@0x20104248, types 0 and 1) is not known, so they are not. */
    if (s->in_len >= 1) {
        unit_build_reply(s);
        timer_mod(s->timer, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) + UNIT_REPLY_DELAY_NS);
    }
}

static void unit_tx(Object *peer, uint8_t b)
{
    IC9700Scif3UnitState *s = IC9700_SCIF3UNIT(peer);

    if (b == 0xfc) {
        s->in_frame = true;
        s->in_esc = false;
        s->in_len = 0;
    } else if (b == 0xfb || !s->in_frame) {
        rza1h_debug("scif3unit", "main -> %02x (outside a register frame)", b);
        s->in_frame = false;
    } else if (b == 0xfe) {
        s->in_frame = false;
        unit_frame(s);
    } else if (b == 0xff) {
        s->in_esc = true;
    } else if (s->in_len < UNIT_FRAME_MAX) {
        s->in[s->in_len++] = s->in_esc ? b + 0xf0 : b;
        s->in_esc = false;
    }
}

static void unit_set_req(void *opaque, int n, int level)
{
    IC9700Scif3UnitState *s = opaque;

    if (s->req && !level) {
        qemu_irq_lower(s->ready);   /* ack: main may send */
    } else if (!s->req && level) {
        qemu_irq_raise(s->ready);
    }
    s->req = level;
}

static void unit_set_sendnow(void *opaque, int n, int level)
{
    IC9700Scif3UnitState *s = opaque;
    bool falling = !s->sendnow && !level;

    s->sendnow = !level;
    if (falling && s->reply_waiting) {
        s->reply_waiting = false;
        qemu_irq_raise(s->attn);    /* release the line; the bytes follow */
        timer_mod(s->timer, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) + UNIT_BYTE_NS);
    }
}

/* "X.YY-ZZZ" or "XYYZZZ" into the six bytes main expects. */
static void unit_put_version(uint8_t *dst, const char *ver, Error **errp)
{
    const char *v = ver;
    char digits[7];
    int n = 0;

    for (; *v && n < 6; v++) {
        if (*v != '.' && *v != '-') {
            digits[n++] = *v;
        }
    }
    if (n != 6 || *v) {
        error_setg(errp, "ic9700-scif3-unit: version \"%s\" is not X.YY-ZZZ", ver);
        return;
    }
    memcpy(dst, digits, 6);
}

static void unit_realize(DeviceState *dev, Error **errp)
{
    IC9700Scif3UnitState *s = IC9700_SCIF3UNIT(dev);

    if (!s->scif) {
        error_setg(errp, "ic9700-scif3-unit: \"scif\" link not set");
        return;
    }
    unit_put_version(&s->regs[0x03], s->version_a, errp);
    unit_put_version(&s->regs[0x09], s->version_b, errp);
    /* Reply byte 0x33 bits 0/1 are the key jack's two contacts, active-low: 1 = open
     * (idle), 0 = closed (keyed). The block is otherwise zero, and main's subcpu_tick
     * (@0x20104e34) stores the inverse, so leaving these 0 reads as a held key: main then
     * runs the keyer and TX sequencer at idle (0x204101d1 = 0xc0, 0x204101d2 cycling,
     * 0x204105fa oscillating). Idle the contacts open; a real key event would drive them 0.
     * (Zero is not idle for active-low inputs in this block.) */
    s->regs[UNIT_KEY_CONTACTS] |= 0x03;
    s->timer = timer_new_ns(QEMU_CLOCK_VIRTUAL, unit_timer, s);
}

static void unit_reset(DeviceState *dev)
{
    IC9700Scif3UnitState *s = IC9700_SCIF3UNIT(dev);

    /* Both outputs idle high, which the board's pin-idle-high list also gives the GPIO,
     * so nothing needs driving here. */
    s->req = true;
    s->sendnow = false;
    s->in_frame = s->in_esc = false;
    s->in_len = s->out_len = s->out_pos = 0;
    s->reply_waiting = false;
    memset(s->ctl, 0, sizeof(s->ctl));
    qemu_irq_lower(s->transmit);
}

static bool unit_get_key_down(Object *obj, Error **errp)
{
    return IC9700_SCIF3UNIT(obj)->key_down;
}

/* `qom-set /machine/scif3-unit key-down true|false`: a test hook that closes (true) or
 * opens (false) the key-jack's two contacts in reply byte 0x33 bits 0/1. Runtime-settable:
 * the next register-block reply to main carries the new state, so main's subcpu_tick drives
 * 0x204101d1/d2 and 0x204105fa active (keyed) on close and back to 0 on open. Lets a proof
 * exercise a transmit-safety refuse (close -> keyed -> gate refuses) and recovery (open). */
static void unit_set_key_down(Object *obj, bool down, Error **errp)
{
    IC9700Scif3UnitState *s = IC9700_SCIF3UNIT(obj);

    s->key_down = down;
    if (down) {
        s->regs[UNIT_KEY_CONTACTS] &= ~0x03;    /* both contacts closed = keyed */
    } else {
        s->regs[UNIT_KEY_CONTACTS] |= 0x03;     /* open = idle */
    }
}

static void unit_init(Object *obj)
{
    IC9700Scif3UnitState *s = IC9700_SCIF3UNIT(obj);

    object_property_add_bool(obj, "key-down", unit_get_key_down, unit_set_key_down);
    qdev_init_gpio_out_named(DEVICE(obj), &s->ready, "ready", 1);
    qdev_init_gpio_out_named(DEVICE(obj), &s->attn, "attn", 1);
    qdev_init_gpio_out_named(DEVICE(obj), &s->transmit, "transmit", 1);
    qdev_init_gpio_in_named(DEVICE(obj), unit_set_req, "req", 1);
    qdev_init_gpio_in_named(DEVICE(obj), unit_set_sendnow, "sendnow", 1);
}

static const Property unit_props[] = {
    DEFINE_PROP_LINK("scif", IC9700Scif3UnitState, scif, TYPE_DEVICE, DeviceState *),
    /* What main @0x200698a8 accepts: version-a "2.10-E00" on this firmware (or a J?? other
     * than JSP); version-b anything but "0.00-000" / "0.01-000". The real radio's values
     * are not known; 1.00-000 is a stand-in. */
    DEFINE_PROP_STRING("version-a", IC9700Scif3UnitState, version_a),
    DEFINE_PROP_STRING("version-b", IC9700Scif3UnitState, version_b),
};

static void unit_class_init(ObjectClass *oc, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(oc);
    RZA1HScifPeerClass *pc = RZA1H_SCIF_PEER_CLASS(oc);

    dc->realize = unit_realize;
    device_class_set_legacy_reset(dc, unit_reset);
    device_class_set_props(dc, unit_props);
    pc->tx = unit_tx;
}

static const TypeInfo unit_info = {
    .name          = TYPE_IC9700_SCIF3UNIT,
    .parent        = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(IC9700Scif3UnitState),
    .instance_init = unit_init,
    .class_init    = unit_class_init,
    .interfaces    = (const InterfaceInfo[]) {
        { TYPE_RZA1H_SCIF_PEER },
        { }
    },
};

static void unit_register(void)
{
    type_register_static(&unit_info);
}
type_init(unit_register)
