/*
 * RZ/A1H MTU2 (Multi-Function Timer Pulse Unit 2): all five channels'
 * counters, compare matches, overflow and counter-clear, with level IRQs.
 *
 * Why a general model replaced the per-event one (21 Nov 2026)
 * -------------------------------------------------------------
 * Until now this file modelled exactly the events the IC-7300 v1.42 boot
 * path was found waiting on (TGI3A, TGI1A, TGI4A-D and three polled
 * channel-0 "deadlines"). Each had its own arming rule fitted to how that
 * firmware happens to program it. For example, TGI4A was armed only by a
 * TGRA_4 write and never when the timer started, because on the 7300, CST4
 * goes high long before TGRA_4 matters. The IC-705 uses the same peripheral
 * differently. Its system tick is TGI4A with TGRA_4=8000 written before
 * CST4, and a boot-time wait (0x201209a0 in 705E140) times out on TSR_0
 * TGFB. Under the 7300 rules neither ever happened, and the 705 hung. A
 * shared SoC model has to behave like the part, not like one firmware's
 * usage, so this is now the part:
 *
 *   - TCNT is derived from QEMU_CLOCK_VIRTUAL at P0phi / TPSC prescale and
 *     reads back live.
 *   - Every TGR compare match sets its TSR flag, as does overflow
 *     (0xffff -> 0, TCFV). CCLR clears the counter on its selected TGR.
 *   - TSR flags clear by reading 1 then writing 0, as the manual says;
 *     an event between the read and the write survives the write. An IRQ
 *     line is high while flag AND enable are both set (level; the 7300
 *     work confirmed GICD_ICFGR says level for 154/159/161).
 *
 * Cost under -icount
 * ------------------
 * The earlier version's worst problem was a callback storm: a re-firing
 * ptimer at 62.5 kHz per event, with every expiry a vCPU <-> main-loop
 * handoff, which made boot 12x slower (bench_boot.py). Here a channel arms
 * one QEMUTimer, and only for the next match that would raise an IRQ:
 * a flag whose enable bit is set and which is currently clear. Polled flags
 * (the channel-0 timeouts both radios spin on) are never scheduled. They
 * are computed lazily from elapsed time whenever TSR or TCNT is read. So a
 * channel nobody listens to costs nothing, and an enabled one costs one
 * callback per real interrupt.
 *
 * Register map
 * ------------
 * Offsets come from Renesas' RZ/A1H iodefine (struct st_mtu2): channels 3/4
 * share a byte-interleaved bank at 0x200, TSTR is 0x280 with CST3/CST4 at
 * bits 6/7, ch0 is at 0x300, ch1 at 0x380, ch2 at 0x000. Note TGRC_4 is
 * 0x228 and TGRD_4 0x22a; the old file had TGRC_4 at 0x224, which is
 * really TGRC_3.
 *
 * Interrupt IDs are the INTC table's contiguous MTU2 block, GIC 139
 * (TGI0A) to 163 (TCI4V); every ID the 7300 work confirmed live (146, 154,
 * 159-162) falls where that table puts it. Sysbus IRQ indices 0-5 keep
 * their old meaning (TGI3A, TGI4A-D, TGI1A) so existing machine wiring is
 * unchanged; the rest follow, see rza1h_mtu2_irq_gic[].
 *
 * TGRE_0/TGRF_0 (0x320/0x322) compare like TGRA-D and set TGFE/TGFF in TSR2_0
 * (0x325, read-1/write-0-to-clear like TSR). The IC-9700 needs them: main @0x200060b4 sets
 * TGRF_0 = TCNT_0 + n to space out its CPLD writes, and the next write polls
 * TGFF (9700E150 hung on the second front-panel key without it). Their
 * interrupts (TIER2_0, TGI0E/TGI0F) are not wired: only polling is modelled.
 *
 * Phase-counting mode (TMDR MD = 4-7, channels 1 and 2) stops the internal clock, and the
 * counter moves only through the named GPIO input "phase" (line 0 = ch1, line 1 = ch2). Its
 * level is a signed step, applied once per call: qemu_set_irq(line, +1) counts up, -1 down.
 * TCFD follows the direction, and TCFV/TCFU are set on a wrap. The IC-705's main dial is
 * MTU2 ch1 in this mode (TCNT_1 read at 0x200062e0). Counting it on the internal clock
 * "tuned" the radio by a different amount on every boot.
 *
 * Not modelled (stored only): external clock inputs and cascade (treated as
 * stopped), TGI0E/TGI0F interrupts, buffer/PWM modes (CCLR
 * still clears, which is what PWM modes rely on), synchronous clearing,
 * output pins, A/D start triggers.
 */

#include "qemu/osdep.h"
#include "hw/core/irq.h"
#include "hw/core/qdev.h"
#include "hw/core/sysbus.h"
#include "qapi/error.h"
#include "qemu/bswap.h"
#include "qemu/module.h"
#include "qemu/timer.h"
#include "qom/object.h"

#include "rz_a1h.h"
#include "rza1h_debug.h"

OBJECT_DECLARE_SIMPLE_TYPE(RZA1HMtu2State, RZA1H_MTU2)

/* P0phi, schematic-derived (see ostm.c): channels count at this / TPSC. */
#define MTU2_FREQ_HZ 32000000

#define MTU2_TSTR 0x280
#define MTU2_NCH  5

#define TSR_TGFA 0x01
#define TSR_TCFV 0x10
#define MTU2_TSR2_0 0x325
/* mtu2_step() reports TGRE/TGRF matches in these bits of its flags; TSR2_0 bits 0/1. */
#define FLAG_TGFE 0x100
/* TCFD (bit 7, count direction = up) and bit 6 read as 1 on the part. */
#define TSR_RESET 0xc0

typedef struct Mtu2ChanInfo {
    hwaddr tcr, tier, tsr, tcnt;
    hwaddr tgr[6];          /* A..D, then E and F (ch0 only); 0 = absent */
    uint8_t cst_bit;
    uint8_t chclass;        /* 0, 1, 2 or 34: selects TPSC/CCLR decoding */
} Mtu2ChanInfo;

static const Mtu2ChanInfo mtu2_chan[MTU2_NCH] = {
    { 0x300, 0x304, 0x305, 0x306, { 0x308, 0x30a, 0x30c, 0x30e, 0x320, 0x322 }, 1 << 0, 0 },
    { 0x380, 0x384, 0x385, 0x386, { 0x388, 0x38a, 0, 0 },         1 << 1, 1 },
    { 0x000, 0x004, 0x005, 0x006, { 0x008, 0x00a, 0, 0 },         1 << 2, 2 },
    { 0x200, 0x208, 0x22c, 0x210, { 0x218, 0x21a, 0x224, 0x226 }, 1 << 6, 34 },
    { 0x201, 0x209, 0x22d, 0x212, { 0x21c, 0x21e, 0x228, 0x22a }, 1 << 7, 34 },
};

/* One entry per sysbus IRQ: channel, TSR/TIER bit, GIC ID. */
typedef struct Mtu2Irq {
    uint8_t ch, bit;
    uint16_t gic;
} Mtu2Irq;

static const Mtu2Irq mtu2_irqs[RZA1H_MTU2_NUM_IRQS] = {
    /* 0-5: the indices machines/ic7300 already wires */
    { 3, 0, 154 }, { 4, 0, 159 }, { 4, 1, 160 }, { 4, 2, 161 }, { 4, 3, 162 },
    { 1, 0, 146 },
    /* 6..: everything else, in INTC order */
    { 0, 0, 139 }, { 0, 1, 140 }, { 0, 2, 141 }, { 0, 3, 142 }, { 0, 4, 143 },
    { 1, 1, 147 }, { 1, 4, 148 },
    { 2, 0, 150 }, { 2, 1, 151 }, { 2, 4, 152 },
    { 3, 1, 155 }, { 3, 2, 156 }, { 3, 3, 157 }, { 3, 4, 158 },
    { 4, 4, 163 },
};

uint16_t rza1h_mtu2_irq_gic(unsigned index)
{
    return index < RZA1H_MTU2_NUM_IRQS ? mtu2_irqs[index].gic : 0;
}

typedef struct Mtu2Chan {
    int64_t origin_ns;   /* virtual time of the last rate/start change */
    uint64_t consumed;   /* counts already applied since origin_ns */
    uint32_t rate;       /* counts per second; 0 = not counting */
    uint16_t cnt;        /* TCNT as of origin_ns + consumed */
    QEMUTimer *timer;
    struct RZA1HMtu2State *dev;
    int idx;
} Mtu2Chan;

struct RZA1HMtu2State {
    SysBusDevice parent_obj;
    MemoryRegion iomem;
    Mtu2Chan ch[MTU2_NCH];
    qemu_irq irq[RZA1H_MTU2_NUM_IRQS];
    uint32_t irq_level;     /* bit i: the level irq[i] was last set to */
    /*
     * Diagnostics for chasing a missed TGI4A (the IC-705's audio refill
     * tick), off unless something sets the "debug" property. Recording them
     * on every MMIO write would put a cost on all three radios' busiest
     * peripheral for an investigation only one of them needs, so the write
     * path pays a single untaken branch when it is off.
     */
    bool debug;
    uint16_t read_flags[MTU2_NCH]; /* flags read as 1 since their last event:
                                      bits 0-5 TSR, 8-9 TSR2_0 (ch0 only) */
    int64_t tgra4_write_ns;
    uint16_t tgra4_write_cnt, tgra4_old, tgra4_new;
    /* The last TSR_4 0-write that the read-1 rule refused, and the read it used. */
    int64_t tsr4_read_ns, protected_clear_ns, protected_read_ns;
    uint64_t protected_clears;
    uint8_t tsr4_read_value, protected_flags, protected_read_value, protected_write_value;
    uint8_t regs[RZA1H_MTU2_SIZE];
};

static uint16_t reg16(RZA1HMtu2State *s, hwaddr off)
{
    return lduw_le_p(&s->regs[off]);
}

/*
 * Set the flags for events on channel c (TSR bits in the low byte, TSR2_0's
 * TGFE/TGFF in the high byte). Every status flag in the RZ/A1H manual's MTU2
 * TSR description clears only "when 0 is written to it after reading it as
 * 1", and a new event after that read needs a new read before a 0 write
 * clears it (10.3.5, note 2). So an event also forgets any earlier read of
 * its flag: the firmware's read-modify-write of one flag, built on a TSR
 * value read before this event, must not erase it.
 */
static void mtu2_latch_flags(RZA1HMtu2State *s, int c, uint16_t flags)
{
    s->regs[mtu2_chan[c].tsr] |= flags & 0xff;
    if (c == 0) {
        s->regs[MTU2_TSR2_0] |= flags >> 8;
    }
    s->read_flags[c] &= ~flags;
}

static uint32_t mtu2_prescale(const Mtu2ChanInfo *ci, uint8_t tcr)
{
    /* RZ/A1H manual, TPSC tables. 0 = external clock or cascade: not
     * modelled, the channel is treated as stopped. */
    static const uint16_t ch0[8]  = { 1, 4, 16, 64, 0, 0, 0, 0 };
    static const uint16_t ch1[8]  = { 1, 4, 16, 64, 0, 0, 256, 0 };
    static const uint16_t ch2[8]  = { 1, 4, 16, 64, 0, 0, 0, 1024 };
    static const uint16_t ch34[8] = { 1, 4, 16, 64, 256, 1024, 0, 0 };
    unsigned tpsc = tcr & 7;

    switch (ci->chclass) {
    case 0:  return ch0[tpsc];
    case 1:  return ch1[tpsc];
    case 2:  return ch2[tpsc];
    default: return ch34[tpsc];
    }
}

/* Index (0-3) of the TGR that clears TCNT, or -1. */
static int mtu2_clear_source(const Mtu2ChanInfo *ci, uint8_t tcr)
{
    if (ci->chclass == 1 || ci->chclass == 2) {
        switch ((tcr >> 5) & 3) {
        case 1: return 0;
        case 2: return 1;
        default: return -1;     /* none, or synchronous clear */
        }
    }
    switch (tcr >> 5) {
    case 1: return 0;
    case 2: return 1;
    case 5: return 2;
    case 6: return 3;
    default: return -1;
    }
}

/*
 * Advance a counter by n counts from *cnt, OR-ing the flags that fire into
 * *flags. If stop_mask is non-zero, stop at the first event that sets a bit
 * in it and return the counts consumed to reach it (or UINT64_MAX if none
 * within two full cycles). Otherwise consume all n and return n.
 */
static uint64_t mtu2_step(RZA1HMtu2State *s, int c, uint16_t *cnt,
                          uint16_t *flags, uint64_t n, uint8_t stop_mask)
{
    const Mtu2ChanInfo *ci = &mtu2_chan[c];
    uint8_t tcr = s->regs[ci->tcr];
    int clr = mtu2_clear_source(ci, tcr);
    uint16_t tgr[6];
    uint64_t done = 0;
    bool steady = false;
    int i;

    for (i = 0; i < 6; i++) {
        tgr[i] = ci->tgr[i] ? reg16(s, ci->tgr[i]) : 0;
    }

    while (done < n) {
        uint32_t d, best = 0x10000 - *cnt;      /* to the wrap */
        uint16_t hit = 0;
        uint16_t next;

        if (clr >= 0 && *cnt == tgr[clr]) {
            best = 1;                           /* match count, then clear */
        }
        for (i = 0; i < 6; i++) {
            if (!ci->tgr[i]) {
                continue;
            }
            d = (uint16_t)(tgr[i] - *cnt);
            if (d == 0) {
                d = 0x10000;
            }
            if (d < best) {
                best = d;
            }
        }
        if (n - done < best) {
            *cnt += n - done;
            return n;
        }
        done += best;
        if (clr >= 0 && *cnt == tgr[clr] && best == 1) {
            next = 0;
        } else {
            next = *cnt + best;
            if (next == 0) {
                hit |= TSR_TCFV;
            }
        }
        *cnt = next;
        for (i = 0; i < 6; i++) {
            if (ci->tgr[i] && tgr[i] == *cnt) {
                hit |= i < 4 ? TSR_TGFA << i : FLAG_TGFE << (i - 4);
            }
        }
        *flags |= hit;
        if (hit & stop_mask) {
            return done;
        }
        /*
         * After a full wrap the counter is in its steady cycle and every
         * flag that can fire has fired, so skip whole cycles. Bounds the
         * loop for a guest that leaves a counter unread for minutes.
         */
        if (!steady && done >= 0x10000) {
            uint32_t cycle = (clr >= 0 && *cnt <= tgr[clr]) ? tgr[clr] + 1u : 0x10000;

            steady = true;
            if (stop_mask) {
                return UINT64_MAX;
            }
            done = n - ((n - done) % cycle);
        }
    }
    return done;
}

/* Bring channel c's TCNT and TSR up to the current virtual time. */
static void mtu2_sync(RZA1HMtu2State *s, int c, int64_t now)
{
    Mtu2Chan *ch = &s->ch[c];
    uint64_t total;
    uint16_t flags = 0;

    if (!ch->rate) {
        ch->origin_ns = now;
        ch->consumed = 0;
        return;
    }
    total = muldiv64(now - ch->origin_ns, ch->rate, NANOSECONDS_PER_SECOND);
    if (total > ch->consumed) {
        mtu2_step(s, c, &ch->cnt, &flags, total - ch->consumed, 0);
        ch->consumed = total;
        mtu2_latch_flags(s, c, flags);
    }
}

/* Re-derive the counting rate after TSTR or TCR changes (sync first). */
static void mtu2_set_rate(RZA1HMtu2State *s, int c, int64_t now)
{
    const Mtu2ChanInfo *ci = &mtu2_chan[c];
    Mtu2Chan *ch = &s->ch[c];
    uint32_t div = mtu2_prescale(ci, s->regs[ci->tcr]);

    if ((ci->chclass == 1 || ci->chclass == 2) && (s->regs[ci->tcr + 1] & 0xf) >= 4) {
        div = 0;                /* phase counting: driven by the "phase" input only */
    }
    ch->rate = ((s->regs[MTU2_TSTR] & ci->cst_bit) && div) ? MTU2_FREQ_HZ / div : 0;
    ch->origin_ns = now;
    ch->consumed = 0;
}

static void mtu2_update(RZA1HMtu2State *s, int c, int64_t now)
{
    const Mtu2ChanInfo *ci = &mtu2_chan[c];
    Mtu2Chan *ch = &s->ch[c];
    uint8_t tsr = s->regs[ci->tsr], tier = s->regs[ci->tier];
    uint8_t want = tier & ~tsr & 0x1f;
    unsigned i;

    for (i = 0; i < RZA1H_MTU2_NUM_IRQS; i++) {
        if (mtu2_irqs[i].ch == c) {
            uint8_t b = 1 << mtu2_irqs[i].bit;
            uint32_t mask = 1u << i;
            uint32_t level = (tsr & tier & b) ? mask : 0;

            /*
             * Only on a change: this runs for every TSR read, and the
             * firmware's busy-waits read TSR_0 about a million times a
             * guest second (speed work, 22 Nov 2026). The GIC ignores a
             * repeated level, but not before the call has cost more than
             * the read itself.
             */
            if ((s->irq_level & mask) != level) {
                s->irq_level ^= mask;
                qemu_set_irq(s->irq[i], level != 0);
            }
        }
    }

    timer_del(ch->timer);
    if (ch->rate && want) {
        uint16_t cnt = ch->cnt;
        uint16_t flags = 0;
        uint64_t d = mtu2_step(s, c, &cnt, &flags, UINT64_MAX, want);

        rza1h_debug("mtu2", "ch%d want %02x cnt %04x arm in %" PRIu64 " counts",
                    c, want, ch->cnt, d);
        if (d != UINT64_MAX) {
            /* +1 ns so rounding never lands us just short of the match. */
            timer_mod(ch->timer, ch->origin_ns +
                      muldiv64(ch->consumed + d, NANOSECONDS_PER_SECOND, ch->rate) + 1);
        }
    }
}

static void mtu2_sync_all(RZA1HMtu2State *s, int64_t now)
{
    int c;

    for (c = 0; c < MTU2_NCH; c++) {
        mtu2_sync(s, c, now);
        stw_le_p(&s->regs[mtu2_chan[c].tcnt], s->ch[c].cnt);
    }
}

static void mtu2_timer_cb(void *opaque)
{
    Mtu2Chan *ch = opaque;
    int64_t now = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);

    mtu2_sync(ch->dev, ch->idx, now);
    mtu2_update(ch->dev, ch->idx, now);
}

static bool overlaps(hwaddr off, unsigned size, hwaddr reg, unsigned rsize)
{
    return off < reg + rsize && reg < off + size;
}

static uint64_t rza1h_mtu2_read(void *opaque, hwaddr offset, unsigned size)
{
    RZA1HMtu2State *s = RZA1H_MTU2(opaque);
    int64_t now = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);
    uint64_t val = 0;
    int c;

    /*
     * Only the registers that move with time need bringing up to date: a
     * channel's TCNT and TSR (and TSR2_0 for channel 0). Syncing one
     * channel is the same computation whenever it is done, so leaving the
     * others for their own reads changes no value the guest sees, and the
     * busy-waits on TSR_0 no longer pay for all five channels.
     */
    for (c = 0; c < MTU2_NCH; c++) {
        const Mtu2ChanInfo *ci = &mtu2_chan[c];
        bool tsr = overlaps(offset, size, ci->tsr, 1) ||
                   (c == 0 && overlaps(offset, size, MTU2_TSR2_0, 1));
        uint8_t old_tsr = s->regs[ci->tsr];

        if (!tsr && !overlaps(offset, size, ci->tcnt, 2)) {
            continue;
        }
        mtu2_sync(s, c, now);
        stw_le_p(&s->regs[ci->tcnt], s->ch[c].cnt);
        /*
         * A lazily computed flag may have just come up: raise its IRQ now
         * rather than waiting for the (unscheduled) timer. If TSR did not
         * change, neither did the IRQ levels or the next match the timer
         * is armed for, so there is nothing to update.
         */
        if (overlaps(offset, size, ci->tsr, 1) && s->regs[ci->tsr] != old_tsr) {
            mtu2_update(s, c, now);
        }
        /* What the guest sees as 1 now becomes clearable by a 0 write. */
        if (overlaps(offset, size, ci->tsr, 1)) {
            s->read_flags[c] = (s->read_flags[c] & 0xff00) | (s->regs[ci->tsr] & 0x3f);
            if (c == 4 && s->debug) {
                s->tsr4_read_ns = now;
                s->tsr4_read_value = s->regs[ci->tsr];
            }
        }
        if (c == 0 && overlaps(offset, size, MTU2_TSR2_0, 1)) {
            s->read_flags[0] = (s->read_flags[0] & 0xff) |
                               ((s->regs[MTU2_TSR2_0] & 3) << 8);
        }
    }
    memcpy(&val, &s->regs[offset], size);
    return val;
}

static void rza1h_mtu2_write(void *opaque, hwaddr offset, uint64_t value,
                             unsigned size)
{
    RZA1HMtu2State *s = RZA1H_MTU2(opaque);
    int64_t now = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);
    uint8_t old_tsr[MTU2_NCH], old_tstr = s->regs[MTU2_TSTR];
    uint8_t old_tsr2 = s->regs[MTU2_TSR2_0];
    uint16_t old_tgra4 = s->debug ? reg16(s, mtu2_chan[4].tgr[0]) : 0;
    int c;

    mtu2_sync_all(s, now);
    for (c = 0; c < MTU2_NCH; c++) {
        old_tsr[c] = s->regs[mtu2_chan[c].tsr];
    }
    memcpy(&s->regs[offset], &value, size);
    if (s->debug && overlaps(offset, size, mtu2_chan[4].tgr[0], 2)) {
        s->tgra4_write_ns = now;
        s->tgra4_write_cnt = s->ch[4].cnt;
        s->tgra4_old = old_tgra4;
        s->tgra4_new = reg16(s, mtu2_chan[4].tgr[0]);
    }
    if (overlaps(offset, size, MTU2_TSR2_0, 1)) {
        uint8_t clear = (s->read_flags[0] >> 8) & ~s->regs[MTU2_TSR2_0] & 3;

        s->regs[MTU2_TSR2_0] = (old_tsr2 & ~clear) | TSR_RESET;
        s->read_flags[0] &= ~((uint16_t)clear << 8);
    }

    for (c = 0; c < MTU2_NCH; c++) {
        const Mtu2ChanInfo *ci = &mtu2_chan[c];
        bool touched = false;

        if (overlaps(offset, size, ci->tsr, 1)) {
            /*
             * A 0 clears only a flag read as 1 since its last event; software
             * can never set one. Until 25 Nov 2026 any 0 cleared, and a
             * TGI4A compare landing between the IC-705's TSR_4 read and its
             * write-back was erased: no refill IRQ until TCNT wrapped
             * 2.048 ms later, and DMA replayed stale TX buffers.
             */
            uint8_t clear = s->read_flags[c] & ~s->regs[ci->tsr] & 0x3f;

            if (c == 4 && s->debug) {
                uint8_t kept = old_tsr[c] & ~s->regs[ci->tsr] & ~s->read_flags[c] & 0x3f;

                if (kept) {
                    s->protected_clears++;
                    s->protected_clear_ns = now;
                    s->protected_flags = kept;
                    s->protected_read_ns = s->tsr4_read_ns;
                    s->protected_read_value = s->tsr4_read_value;
                    s->protected_write_value = s->regs[ci->tsr];
                }
            }
            s->regs[ci->tsr] = (old_tsr[c] & ~clear) | TSR_RESET;
            s->read_flags[c] &= ~clear;
            touched = true;
        }
        if (overlaps(offset, size, ci->tcnt, 2)) {
            s->ch[c].cnt = reg16(s, ci->tcnt);
            s->ch[c].origin_ns = now;
            s->ch[c].consumed = 0;
            touched = true;
        }
        if (overlaps(offset, size, ci->tcr, 1) ||
            ((ci->chclass == 1 || ci->chclass == 2) && overlaps(offset, size, ci->tcr + 1, 1)) ||
            (offset <= MTU2_TSTR && MTU2_TSTR < offset + size &&
             ((old_tstr ^ s->regs[MTU2_TSTR]) & ci->cst_bit))) {
            mtu2_set_rate(s, c, now);
            rza1h_debug("mtu2", "ch%d %s, %u counts/s", c,
                        s->ch[c].rate ? "counting" : "stopped", s->ch[c].rate);
            touched = true;
        }
        if (overlaps(offset, size, ci->tier, 1) ||
            overlaps(offset, size, ci->tgr[0], 2) || overlaps(offset, size, ci->tgr[1], 2) ||
            (ci->tgr[2] && overlaps(offset, size, ci->tgr[2], 2)) ||
            (ci->tgr[3] && overlaps(offset, size, ci->tgr[3], 2)) ||
            (ci->tgr[4] && overlaps(offset, size, ci->tgr[4], 2)) ||
            (ci->tgr[5] && overlaps(offset, size, ci->tgr[5], 2))) {
            touched = true;
        }
        if (touched) {
            mtu2_update(s, c, now);
        }
    }
}

/* Phase-counting input: line 0 steps ch1, line 1 steps ch2, by the signed level. */
static void mtu2_phase(void *opaque, int n, int level)
{
    RZA1HMtu2State *s = opaque;
    int c = n + 1;
    const Mtu2ChanInfo *ci = &mtu2_chan[c];
    int64_t now = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);
    int32_t next;

    if (!level || !(s->regs[MTU2_TSTR] & ci->cst_bit)) {
        return;
    }
    mtu2_sync(s, c, now);
    next = (int32_t)s->ch[c].cnt + level;
    if (next > 0xffff) {
        mtu2_latch_flags(s, c, TSR_TCFV);
    } else if (next < 0) {
        mtu2_latch_flags(s, c, 0x20);       /* TCFU */
    }
    s->regs[ci->tsr] = (s->regs[ci->tsr] & ~0x80) | (level > 0 ? 0x80 : 0);    /* TCFD */
    s->ch[c].cnt = next;
    stw_le_p(&s->regs[ci->tcnt], s->ch[c].cnt);
    mtu2_update(s, c, now);
}

static const MemoryRegionOps rza1h_mtu2_ops = {
    .read = rza1h_mtu2_read,
    .write = rza1h_mtu2_write,
    .valid.min_access_size = 1,
    .valid.max_access_size = 4,
    .endianness = DEVICE_LITTLE_ENDIAN,
};

static void rza1h_mtu2_reset(DeviceState *dev)
{
    RZA1HMtu2State *s = RZA1H_MTU2(dev);
    int64_t now = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);
    int c;

    memset(s->regs, 0, sizeof(s->regs));
    s->regs[MTU2_TSR2_0] = TSR_RESET;
    for (c = 0; c < MTU2_NCH; c++) {
        s->regs[mtu2_chan[c].tsr] = TSR_RESET;
        s->ch[c].cnt = 0;
        s->ch[c].rate = 0;
        s->ch[c].origin_ns = now;
        s->ch[c].consumed = 0;
        timer_del(s->ch[c].timer);
    }
    for (c = 0; c < RZA1H_MTU2_NUM_IRQS; c++) {
        qemu_irq_lower(s->irq[c]);
    }
    s->irq_level = 0;
    memset(s->read_flags, 0, sizeof(s->read_flags));
    s->tgra4_write_ns = 0;
    s->tgra4_write_cnt = s->tgra4_old = s->tgra4_new = 0;
    s->tsr4_read_ns = s->protected_clear_ns = s->protected_read_ns = 0;
    s->protected_clears = 0;
    s->tsr4_read_value = s->protected_flags = 0;
    s->protected_read_value = s->protected_write_value = 0;
}

/*
 * A passive diagnostic snapshot: unlike MMIO reads of TCNT/TSR this must not
 * advance counters, assert IRQs or re-arm timers while observing a missed tick.
 * The live fields (cnt, tsr, irq_level, deadline) are always valid and cost
 * nothing until read; the tgra_* and protected_* history (a 0 write the
 * read-1 rule refused) is zero unless "debug" was set.
 */
static char *mtu2_debug_ch4(Object *obj, Error **errp)
{
    RZA1HMtu2State *s = RZA1H_MTU2(obj);
    Mtu2Chan *ch = &s->ch[4];
    const Mtu2ChanInfo *ci = &mtu2_chan[4];

    return g_strdup_printf("{\"cnt\":%u,\"tsr\":%u,\"tier\":%u,\"rate\":%u,"
                           "\"irq_level\":%u,\"deadline_ns\":%" PRId64 ","
                           "\"origin_ns\":%" PRId64 ",\"consumed\":%" PRIu64 ","
                           "\"tgra_write_ns\":%" PRId64 ",\"tgra_write_cnt\":%u,"
                           "\"tgra_old\":%u,\"tgra_new\":%u,"
                           "\"protected_clears\":%" PRIu64 ","
                           "\"protected_clear_ns\":%" PRId64 ",\"protected_flags\":%u,"
                           "\"protected_read_ns\":%" PRId64 ",\"protected_read_value\":%u,"
                           "\"protected_write_value\":%u}",
                           ch->cnt, s->regs[ci->tsr], s->regs[ci->tier], ch->rate,
                           s->irq_level, timer_expire_time_ns(ch->timer),
                           ch->origin_ns, ch->consumed, s->tgra4_write_ns,
                           s->tgra4_write_cnt, s->tgra4_old, s->tgra4_new,
                           s->protected_clears, s->protected_clear_ns, s->protected_flags,
                           s->protected_read_ns, s->protected_read_value,
                           s->protected_write_value);
}

static bool mtu2_get_debug(Object *obj, Error **errp)
{
    return RZA1H_MTU2(obj)->debug;
}

/* Settable at run time over QMP, so a trace can be armed just before TX. */
static void mtu2_set_debug(Object *obj, bool value, Error **errp)
{
    RZA1H_MTU2(obj)->debug = value;
}

static void rza1h_mtu2_init(Object *obj)
{
    SysBusDevice *sbd = SYS_BUS_DEVICE(obj);
    RZA1HMtu2State *s = RZA1H_MTU2(obj);
    int i;

    object_property_add_str(obj, "debug-ch4", mtu2_debug_ch4, NULL);
    object_property_add_bool(obj, "debug", mtu2_get_debug, mtu2_set_debug);
    object_property_set_description(obj, "debug",
        "Record MTU4 compare-write and refused-clear history for debug-ch4 "
        "(off: no write-path cost)");
    memory_region_init_io(&s->iomem, obj, &rza1h_mtu2_ops, s,
                          TYPE_RZA1H_MTU2, RZA1H_MTU2_SIZE);
    sysbus_init_mmio(sbd, &s->iomem);
    for (i = 0; i < RZA1H_MTU2_NUM_IRQS; i++) {
        sysbus_init_irq(sbd, &s->irq[i]);
    }
    qdev_init_gpio_in_named(DEVICE(obj), mtu2_phase, "phase", 2);
    for (i = 0; i < MTU2_NCH; i++) {
        s->ch[i].dev = s;
        s->ch[i].idx = i;
        s->ch[i].timer = timer_new_ns(QEMU_CLOCK_VIRTUAL, mtu2_timer_cb, &s->ch[i]);
    }
}

static void rza1h_mtu2_class_init(ObjectClass *oc, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(oc);

    device_class_set_legacy_reset(dc, rza1h_mtu2_reset);
}

static const TypeInfo rza1h_mtu2_info = {
    .name          = TYPE_RZA1H_MTU2,
    .parent        = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(RZA1HMtu2State),
    .instance_init = rza1h_mtu2_init,
    .class_init    = rza1h_mtu2_class_init,
};

static void rza1h_mtu2_register_types(void)
{
    type_register_static(&rza1h_mtu2_info);
}

type_init(rza1h_mtu2_register_types)
