/*
 * IC-705 IC1131 (Hosiden HRM1016) on SCIF4, 38400 8N1.
 * Control frames and CI-V share the UART. See notes/bring-up.md, "Bluetooth module".
 * This is a local serial peer, with no host Bluetooth or RF access.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */
#include "qemu/osdep.h"
#include "hw/core/irq.h"
#include "hw/core/qdev.h"
#include "hw/core/qdev-properties.h"
#include "hw/core/qdev-properties-system.h"
#include "hw/core/sysbus.h"
#include "chardev/char-fe.h"
#include "qemu/fifo8.h"
#include "qemu/module.h"
#include "qemu/timer.h"
#include "qapi/error.h"
#include "qom/object.h"
#include "rz_a1h.h"
#include "rza1h_debug.h"

#define TYPE_IC705_BT "ic705-btmodule"
OBJECT_DECLARE_SIMPLE_TYPE(IC705BtState, IC705_BT)
#define BYTE_NS DIV_ROUND_UP(10 * NANOSECONDS_PER_SECOND, 38400)
#define FRAME_MAX 256
#define QUEUE_SIZE 4096

struct IC705BtState {
    SysBusDevice parent_obj;
    DeviceState *scif;
    CharFrontend chr;
    QEMUTimer *timer;
    qemu_irq cts;
    Fifo8 txq;
    Fifo8 hostq;                 /* radio CI-V waiting for the client */
    guint write_watch;
    bool power, nreset, ready, enabled;
    bool host_open, connected;
    int64_t serial_event_ns;
    uint8_t radio[FRAME_MAX], client[FRAME_MAX];
    unsigned radio_len, client_len;
    char name[16];
    uint64_t commands, civ_rx, civ_tx, civ_dropped;
};

/* Locally administered synthetic addresses, never a host adapter's address. */
static const uint8_t bt_addr[] = { 0x02, 0x00, 0x00, 0x07, 0x05, 0x01 };
static const uint8_t peer_addr[] = { 0x02, 0x00, 0x00, 0x07, 0x05, 0x02 };

static void bt_schedule(IC705BtState *s)
{
    if (!timer_pending(s->timer)) {
        timer_mod(s->timer, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) + BYTE_NS);
    }
}

/* P5_8 is checked before the firmware starts a frame. Reserve enough room
 * for that entire frame, including bytes already in flight on SCIF4. */
static void bt_update_cts(IC705BtState *s)
{
    qemu_set_irq(s->cts, s->ready && fifo8_num_free(&s->hostq) >= FRAME_MAX);
}

static void bt_flush(IC705BtState *s);

static gboolean bt_writable(void *chan, GIOCondition cond, void *opaque)
{
    IC705BtState *s = opaque;

    s->write_watch = 0;
    if (cond & G_IO_OUT) {
        bt_flush(s);
    }
    return G_SOURCE_REMOVE;
}

static void bt_flush(IC705BtState *s)
{
    if (s->write_watch) {
        bt_update_cts(s);
        return;
    }
    while (s->host_open && !fifo8_is_empty(&s->hostq)) {
        uint32_t n;
        const uint8_t *data = fifo8_peek_bufptr(&s->hostq,
                                              fifo8_num_used(&s->hostq), &n);
        int written = qemu_chr_fe_write(&s->chr, data, n);

        if (written > 0) {
            fifo8_drop(&s->hostq, written);
        } else {
            if (!written || errno == EAGAIN) {
                s->write_watch = qemu_chr_fe_add_watch(&s->chr, G_IO_OUT | G_IO_HUP,
                                                      bt_writable, s);
            }
            /* Some backends cannot supply a watch. The existing UART timer
             * also retries, so such backends do not strand queued output. */
            bt_schedule(s);
            break;
        }
    }
    bt_update_cts(s);
}

static void bt_queue(IC705BtState *s, const uint8_t *data, unsigned len)
{
    if (fifo8_num_free(&s->txq) < len) {
        rza1h_debug("btmodule", "drop %u bytes: UART queue full", len);
        return;
    }
    fifo8_push_all(&s->txq, data, len);
    bt_schedule(s);
}

static void bt_reply(IC705BtState *s, uint8_t cmd, const uint8_t *args, unsigned len)
{
    uint8_t frame[FRAME_MAX];
    unsigned n = 0;

    frame[n++] = 0xfe;
    frame[n++] = 0xf1;
    frame[n++] = cmd;
    /* Binary control fields escape FA..FF as FF 0A..0F. */
    for (unsigned i = 0; i < len; i++) {
        if (args[i] >= 0xfa) {
            frame[n++] = 0xff;
            frame[n++] = args[i] & 0x0f;
        } else {
            frame[n++] = args[i];
        }
    }
    frame[n++] = 0xfd;
    rza1h_debug("btmodule", "reply/event %02x (%u data bytes)", cmd, len);
    bt_queue(s, frame, n);
}

static void bt_tick(void *opaque)
{
    IC705BtState *s = opaque;

    if (!s->power || !s->nreset) {
        return;
    }
    if (!s->ready) {
        const uint8_t ok = 0;

        s->ready = true;
        bt_update_cts(s);
        bt_reply(s, 0x15, &ok, 1); /* reset complete */
    }
    if (fifo8_is_empty(&s->txq) && s->connected != (s->enabled && s->host_open)) {
        s->connected = s->enabled && s->host_open;
        /* The firmware's serial-link notifications. These go through its parser
         * and manager; no guest RAM is changed by the model. */
        if (s->connected) {
            uint8_t args[7] = { 0 };

            memcpy(args, peer_addr, sizeof(peer_addr));
            bt_reply(s, 0x16, args, sizeof(args)); /* profile connected */
            s->serial_event_ns = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) + 100 * SCALE_MS;
        } else {
            bt_reply(s, 0x20, peer_addr, sizeof(peer_addr));
        }
    }
    if (s->serial_event_ns && qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) >= s->serial_event_ns) {
        s->serial_event_ns = 0;
        if (s->connected) {
            bt_reply(s, 0x1f, peer_addr, sizeof(peer_addr)); /* serial channel open */
        }
    }
    if (!fifo8_is_empty(&s->txq)) {
        if (!rza1h_scif_rx_pending(s->scif)) {
            rza1h_scif_rx_push(s->scif, fifo8_pop(&s->txq));
        }
        bt_schedule(s);
    } else if (s->serial_event_ns) {
        timer_mod(s->timer, s->serial_event_ns);
    }
    bt_flush(s);
    if (s->host_open && !fifo8_is_empty(&s->hostq) && !s->write_watch) {
        bt_schedule(s);
    }
    qemu_chr_fe_accept_input(&s->chr);
}

static void bt_command(IC705BtState *s)
{
    uint8_t *f = s->radio;
    uint8_t args[64] = { 0 };
    unsigned len = 1;
    uint8_t cmd = f[2];

    s->commands++;
    rza1h_debug("btmodule", "command %02x (%u bytes)", cmd, s->radio_len);
    switch (cmd) {
    case 0x00:                    /* idle/status: 0 = not busy */
        break;
    case 0x01:                    /* enable: 1 = Bluetooth on */
        if (s->radio_len != 5) {
            return;
        }
        s->enabled = f[3] == 1;
        break;
    case 0x03:                    /* inquiry control */
        break;
    case 0x0c:                    /* paired devices: one synthetic data client */
        /* Provision the synthetic pairing whenever btciv is configured, so a
         * socket client may attach after the radio has already initialised. */
        if (qemu_chr_fe_backend_connected(&s->chr)) {
            args[0] = args[1] = 1; /* record 1 of 1 */
            args[2] = 1;         /* data device */
            memcpy(args + 3, peer_addr, sizeof(peer_addr));
            memcpy(args + 17, "Emulated CI-V   ", 16);
            len = 33;
        } else {
            len = 2;             /* empty list */
        }
        break;
    case 0x0d:
        len = 2;
        break;
    case 0x0e:                    /* remembered peer, status 1 = none */
        args[0] = 1;
        args[1] = f[3];
        len = 2;
        break;
    case 0x0f:                    /* local name, exactly 16 bytes */
        memcpy(args, s->name, sizeof(s->name));
        len = sizeof(s->name);
        break;
    case 0x12:                    /* local identity: address, class, fields, name */
        memcpy(args, bt_addr, sizeof(bt_addr));
        memcpy(args + 11, s->name, sizeof(s->name));
        len = 27;
        break;
    case 0x13:                    /* set local name */
        memset(s->name, ' ', sizeof(s->name));
        memcpy(s->name, f + 3, MIN(s->radio_len - 4, sizeof(s->name)));
        len = 2;
        break;
    case 0x14:
        break;
    case 0x18:                    /* profile configuration complete */
        len = 0;
        break;
    case 0x09:                    /* settings with no receive handler in E140 */
    case 0x0a:
    case 0x24:
    case 0x80:
    case 0x85:
        return;
    default:
        rza1h_debug("btmodule", "unmodelled command %02x", cmd);
        return;
    }
    bt_reply(s, cmd, args, len);
}

/* Resynchronise on FE, retaining the two-byte CI-V preamble. An overlong or
 * incomplete frame cannot overrun a buffer or leak control bytes to the client. */
static bool bt_frame(uint8_t *buf, unsigned *len, uint8_t byte)
{
    if (byte == 0xfe) {
        if (*len == 2 && buf[1] == 0xfe) {
            return false;
        } else if (*len == 1 && buf[0] == 0xfe) {
            buf[(*len)++] = byte;
        } else {
            buf[0] = byte;
            *len = 1;
        }
    } else if (*len) {
        if (*len == FRAME_MAX) {
            *len = 0;
        } else {
            buf[(*len)++] = byte;
            return byte == 0xfd;
        }
    }
    return false;
}

static void bt_tx(Object *peer, uint8_t byte)
{
    IC705BtState *s = IC705_BT(peer);

    if (!s->ready || !bt_frame(s->radio, &s->radio_len, byte)) {
        return;
    }
    if (s->radio_len >= 4 && s->radio[1] == 0xf1) {
        bt_command(s);
    } else if (s->enabled && s->radio_len >= 6 && s->radio[1] == 0xfe) {
        s->civ_tx++;
        if (fifo8_num_free(&s->hostq) >= s->radio_len) {
            fifo8_push_all(&s->hostq, s->radio, s->radio_len);
            bt_flush(s);
        } else {
            /* A sender ignoring P5_8 cannot grow host memory without bound.
             * Drop whole frames only; expose the count for diagnostics. */
            s->civ_dropped++;
            rza1h_debug("btmodule", "drop CI-V frame: client queue full");
        }
    }
    s->radio_len = 0;
}

static int bt_can_receive(void *opaque)
{
    IC705BtState *s = opaque;

    return s->ready && s->enabled && s->connected && !s->serial_event_ns &&
           fifo8_num_free(&s->txq) >= FRAME_MAX ? 1 : 0;
}

static void bt_receive(void *opaque, const uint8_t *buf, int size)
{
    IC705BtState *s = opaque;

    for (int i = 0; i < size; i++) {
        if (bt_frame(s->client, &s->client_len, buf[i])) {
            if (s->client_len >= 6 && s->client[1] == 0xfe) {
                s->civ_rx++;
                bt_queue(s, s->client, s->client_len);
            }
            s->client_len = 0;
        }
    }
}

static void bt_clear(IC705BtState *s)
{
    timer_del(s->timer);
    fifo8_reset(&s->txq);
    fifo8_reset(&s->hostq);
    if (s->write_watch) {
        g_source_remove(s->write_watch);
        s->write_watch = 0;
    }
    s->ready = s->enabled = false;
    s->connected = false;
    s->serial_event_ns = 0;
    qemu_set_irq(s->cts, 0);
    s->radio_len = s->client_len = 0;
}

static void bt_pin(void *opaque, int n, int level)
{
    IC705BtState *s = opaque;
    bool was_running = s->power && s->nreset;

    if (n == 0) {
        s->power = level;
    } else {
        s->nreset = level;
    }
    if (!(s->power && s->nreset)) {
        bt_clear(s);
    } else if (!was_running) {
        rza1h_debug("btmodule", "power/reset released");
        timer_mod(s->timer, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) + 50 * SCALE_MS);
    }
}

static void bt_reset(DeviceState *dev)
{
    IC705BtState *s = IC705_BT(dev);

    bt_clear(s);
    s->power = s->nreset = false;
    s->commands = s->civ_rx = s->civ_tx = s->civ_dropped = 0;
}

static void bt_event(void *opaque, QEMUChrEvent event)
{
    IC705BtState *s = opaque;

    if (event == CHR_EVENT_OPENED || event == CHR_EVENT_CLOSED) {
        s->host_open = event == CHR_EVENT_OPENED;
        s->client_len = 0;
        if (s->write_watch) {
            g_source_remove(s->write_watch);
            s->write_watch = 0;
        }
        /* Preserve accepted output across a client reconnect; power/reset
         * deliberately discards it along with the other module state. */
        bt_flush(s);
        if (s->ready) {
            bt_schedule(s);
        }
    }
}

static void bt_realize(DeviceState *dev, Error **errp)
{
    IC705BtState *s = IC705_BT(dev);

    if (!s->scif) {
        error_setg(errp, "ic705-btmodule needs a SCIF peer link");
        return;
    }
    qemu_chr_fe_set_handlers(&s->chr, bt_can_receive, bt_receive, bt_event,
                             NULL, s, NULL, true);
}

static bool bt_ready(Object *obj, Error **errp)
{
    return IC705_BT(obj)->ready;
}

static bool bt_enabled(Object *obj, Error **errp)
{
    return IC705_BT(obj)->enabled;
}

static bool bt_connected(Object *obj, Error **errp)
{
    return IC705_BT(obj)->connected;
}

static bool bt_output_blocked(Object *obj, Error **errp)
{
    return fifo8_num_free(&IC705_BT(obj)->hostq) < FRAME_MAX;
}

static void bt_finalize(Object *obj)
{
    IC705BtState *s = IC705_BT(obj);

    timer_free(s->timer);
    if (s->write_watch) {
        g_source_remove(s->write_watch);
    }
    fifo8_destroy(&s->txq);
    fifo8_destroy(&s->hostq);
}

static void bt_init(Object *obj)
{
    IC705BtState *s = IC705_BT(obj);

    s->timer = timer_new_ns(QEMU_CLOCK_VIRTUAL, bt_tick, s);
    fifo8_create(&s->txq, QUEUE_SIZE);
    fifo8_create(&s->hostq, QUEUE_SIZE);
    memcpy(s->name, "ICOM BT(IC-705)  ", sizeof(s->name));
    qdev_init_gpio_in(DEVICE(obj), bt_pin, 2); /* BTPWS, BTRST (active low) */
    qdev_init_gpio_out_named(DEVICE(obj), &s->cts, "cts", 1);
    object_property_add_bool(obj, "ready", bt_ready, NULL);
    object_property_add_bool(obj, "enabled", bt_enabled, NULL);
    object_property_add_bool(obj, "connected", bt_connected, NULL);
    object_property_add_bool(obj, "output-blocked", bt_output_blocked, NULL);
    object_property_add_uint64_ptr(obj, "commands", &s->commands, OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "civ-rx", &s->civ_rx, OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "civ-tx", &s->civ_tx, OBJ_PROP_FLAG_READ);
    object_property_add_uint64_ptr(obj, "civ-dropped", &s->civ_dropped, OBJ_PROP_FLAG_READ);
}

static const Property bt_props[] = {
    DEFINE_PROP_LINK("scif", IC705BtState, scif, TYPE_DEVICE, DeviceState *),
    DEFINE_PROP_CHR("chardev", IC705BtState, chr),
};

static void bt_class_init(ObjectClass *oc, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(oc);

    dc->realize = bt_realize;
    device_class_set_legacy_reset(dc, bt_reset);
    device_class_set_props(dc, bt_props);
    RZA1H_SCIF_PEER_CLASS(oc)->tx = bt_tx;
}

static const TypeInfo bt_info = {
    .name = TYPE_IC705_BT,
    .parent = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(IC705BtState),
    .instance_init = bt_init,
    .instance_finalize = bt_finalize,
    .class_init = bt_class_init,
    .interfaces = (const InterfaceInfo[]) { { TYPE_RZA1H_SCIF_PEER }, { } },
};

static void bt_register_types(void)
{
    type_register_static(&bt_info);
}
type_init(bt_register_types)
