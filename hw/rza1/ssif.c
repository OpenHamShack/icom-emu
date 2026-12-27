/*
 * RZ/A1H SSIF (Serial Sound Interface) channels 0-5 -- the CPU end of an I2S link. The IC-7300
 * uses SSIF0/1; the IC-705 SSIF0 (DCX_REC), SSIF3 and SSIF5 (DCX_LAN), and its boot waits for
 * all three to report idle (705E140 0x200ff4c8), so all six channels are mapped. Spec
 * for the IC-7300's use of it: notes/dsp-protocol.md, "The CPU <-> DSP audio link, both
 * directions" (2026-09-24).
 *
 * The IC-7300's link is I2S, two 32-bit slots, 24-bit left-justified data, 96 kHz frames
 * clocked by the FPGA (the machine gives the GPIO the word-select clock the bring-up counts).
 * The firmware moves every word by DMA (dmac.c: ch3 SSIF0 RX, ch4 SSIF0 TX, ch5 SSIF1 RX,
 * register-set ping-pong), so the data registers are only ever touched by the DMAC. Each
 * data-register access is one slot, alternating L, R.
 *
 * What is at the far end of the link is the machine's: a "peer", a link to an object
 * implementing TYPE_RZA1H_SSIF_PEER (rz_a1h.h), asked for every receive word and given every
 * transmit word, with its channel and slot (0 = L, 1 = R; up to 7 when SSICR.CHNL asks for
 * more words per frame). Without a peer the receiver reads
 * silence and transmitted words go nowhere. Until the 2026-11-21 SoC split this file also
 * held the IC-7300 fake DSP's side of the link -- tones, stimulus files, the RTTY
 * demodulator driving P8_7 -- which is now machines/ic7300/hw/dsp.c.
 *
 * Registers modelled: SSICR (stored; TEN bit1 / REN bit0), SSISR (IIRQ bit 25 and IDST bit 0 read 1 while
 * the channel is idle -- the IC-7300's stop path, FUN_200604c4, waits for it), SSIFRDR/SSIFTDR
 * as above. A TEN or REN change restarts the slot count at L. Everything else is plain
 * storage. No SSIF interrupts: the IC-7300 firmware never uses them.
 */

#include "qemu/osdep.h"
#include "hw/core/qdev-properties.h"
#include "hw/core/sysbus.h"
#include "qemu/module.h"
#include "qom/object.h"

#include "rz_a1h.h"
#include "rza1h_debug.h"

OBJECT_DECLARE_SIMPLE_TYPE(RZA1HSsifState, RZA1H_SSIF)

#define SSIF_CH_STRIDE 0x800
#define SSIF_CHANNELS  6
#define SSIF_SSICR   0x00
#define SSIF_SSISR   0x04
#define SSIF_SSIFTDR 0x18
#define SSIF_SSIFRDR 0x1c
#define SSICR_TEN (1u << 1)
#define SSICR_REN (1u << 0)
#define SSISR_IIRQ (1u << 25)
#define SSISR_IDST (1u << 0)

typedef struct SsifChannel {
    uint8_t regs[SSIF_CH_STRIDE];
    uint64_t rx_slot, tx_slot;   /* slot counters, even = L, odd = R */
} SsifChannel;

struct RZA1HSsifState {
    SysBusDevice parent_obj;
    MemoryRegion iomem;
    SsifChannel ch[SSIF_CHANNELS];
    Object *peer;                /* "peer", see the file comment */
    RZA1HSsifPeerClass *peer_class;
};

/* Words per frame: 2 x (SSICR.CHNL + 1), i.e. 2 for plain I2S (the IC-7300) and 4, 6 or 8
 * for multi-channel or TDM framing. */
static int ssif_slots(SsifChannel *c)
{
    uint32_t cr;

    memcpy(&cr, &c->regs[SSIF_SSICR], 4);
    return 2 * (((cr >> 22) & 3) + 1);
}

static uint64_t rza1h_ssif_read(void *opaque, hwaddr offset, unsigned size)
{
    RZA1HSsifState *s = RZA1H_SSIF(opaque);
    int n = offset / SSIF_CH_STRIDE;
    SsifChannel *c = &s->ch[n];
    hwaddr off = offset % SSIF_CH_STRIDE;
    uint64_t val = 0;

    if (off == SSIF_SSIFRDR) {
        int slot = c->rx_slot++ % ssif_slots(c);

        return s->peer ? s->peer_class->rx_word(s->peer, n, slot) : 0;
    }
    if (off == SSIF_SSISR) {
        uint32_t cr;
        memcpy(&cr, &c->regs[SSIF_SSICR], 4);
        return (cr & (SSICR_TEN | SSICR_REN)) ? 0 : (SSISR_IIRQ | SSISR_IDST);
    }
    memcpy(&val, &c->regs[off], size);
    return val;
}

static void rza1h_ssif_write(void *opaque, hwaddr offset, uint64_t value, unsigned size)
{
    RZA1HSsifState *s = RZA1H_SSIF(opaque);
    int n = offset / SSIF_CH_STRIDE;
    SsifChannel *c = &s->ch[n];
    hwaddr off = offset % SSIF_CH_STRIDE;

    /*
     * Opt-in complete write trace, including every DMA data word, for audio-path
     * research (the 705's af_gain_trace.py reads it). This is the one hot path that
     * calls the debug helper, so it differs from the other call sites in two ways.
     * The decision is made once per process: rza1h_debug_enabled() does a getenv()
     * and a string scan, and SSIFTDR is written tens of thousands of times a second
     * per channel. And it needs the name itself: RZA1H_DEBUG=all is what people use to
     * find a stall, and a line per audio sample would bury that and slow the guest.
     */
    static int trace_writes = -1;
    if (trace_writes < 0) {
        const char *env = getenv("RZA1H_DEBUG");
        trace_writes = env && strcmp(env, "all") != 0 && rza1h_debug_enabled("ssif-reg");
    }
    if (trace_writes) {
        rza1h_debug("ssif-reg", "SSIF%d +%03" PRIx64 " /%u <- %08" PRIx64,
                    n, (uint64_t)off, size, value);
    }

    if (off == SSIF_SSIFTDR) {
        int slot = c->tx_slot++ % ssif_slots(c);

        if (s->peer) {
            s->peer_class->tx_word(s->peer, n, slot, value);
        }
        return;
    }
    if (off == SSIF_SSICR) {
        uint32_t old;
        memcpy(&old, &c->regs[SSIF_SSICR], 4);
        if ((old ^ value) & (SSICR_TEN | SSICR_REN)) {
            rza1h_debug("ssif", "SSIF%d SSICR=%08x (TEN=%d REN=%d)", n, (uint32_t)value,
                        !!(value & SSICR_TEN), !!(value & SSICR_REN));
            c->rx_slot = c->tx_slot = 0;
        }
    }
    memcpy(&c->regs[off], &value, size);
}

static const MemoryRegionOps rza1h_ssif_ops = {
    .read = rza1h_ssif_read,
    .write = rza1h_ssif_write,
    .valid.min_access_size = 1,
    .valid.max_access_size = 4,
    .endianness = DEVICE_LITTLE_ENDIAN,
};

static void rza1h_ssif_reset(DeviceState *dev)
{
    RZA1HSsifState *s = RZA1H_SSIF(dev);

    memset(s->ch, 0, sizeof(s->ch));
}

static void rza1h_ssif_realize(DeviceState *dev, Error **errp)
{
    RZA1HSsifState *s = RZA1H_SSIF(dev);

    if (s->peer) {
        s->peer_class = RZA1H_SSIF_PEER_GET_CLASS(s->peer);
    }
}

static void rza1h_ssif_init(Object *obj)
{
    RZA1HSsifState *s = RZA1H_SSIF(obj);

    memory_region_init_io(&s->iomem, obj, &rza1h_ssif_ops, s, TYPE_RZA1H_SSIF,
                          RZA1H_SSIF_SIZE);
    sysbus_init_mmio(SYS_BUS_DEVICE(obj), &s->iomem);
}

static const Property rza1h_ssif_properties[] = {
    DEFINE_PROP_LINK("peer", RZA1HSsifState, peer, TYPE_RZA1H_SSIF_PEER, Object *),
};

static void rza1h_ssif_class_init(ObjectClass *oc, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(oc);

    dc->realize = rza1h_ssif_realize;
    device_class_set_legacy_reset(dc, rza1h_ssif_reset);
    device_class_set_props(dc, rza1h_ssif_properties);
}

static const TypeInfo rza1h_ssif_info = {
    .name          = TYPE_RZA1H_SSIF,
    .parent        = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(RZA1HSsifState),
    .instance_init = rza1h_ssif_init,
    .class_init    = rza1h_ssif_class_init,
};

static const TypeInfo rza1h_ssif_peer_info = {
    .name          = TYPE_RZA1H_SSIF_PEER,
    .parent        = TYPE_INTERFACE,
    .class_size    = sizeof(RZA1HSsifPeerClass),
};

static void rza1h_ssif_register_types(void)
{
    type_register_static(&rza1h_ssif_info);
    type_register_static(&rza1h_ssif_peer_info);
}

type_init(rza1h_ssif_register_types)
