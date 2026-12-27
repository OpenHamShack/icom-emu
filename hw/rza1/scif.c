/*
 * RZ/A1H SCIF (Serial Communication Interface with FIFO) -- Extension-
 * roadmap item 4. No emu/peripherals/ Python original exists for this one
 * (genuinely new work, not a port) -- register offsets/widths/bit layout
 * confirmed via rza1.svd (the same SVD every other peripheral
 * in this directory cites), a real Renesas FIFO-capable SCIF, distinct
 * from the byte-addressed non-FIFO "SCI" QEMU already ships a model for
 * (hw/char/renesas_sci.c, for the RX62N family) -- that device's register
 * map doesn't match this SoC's SCIF at all, though its CharBackend wiring
 * idiom (qemu_chr_fe_write_all() on transmit, qemu_chr_fe_set_handlers()
 * for receive) is the pattern this file follows.
 *
 * Eight real instances exist (SCIF0 at 0xE8007000 through SCIF7 at
 * 0xE800A800, each +0x800 apart) -- notes/ic7300-signal-chain.md has
 * confirmed real roles for several on the IC-7300: SCIF0 is the [REMOTE]
 * CI-V UART, SCIF1 the USB port's own CI-V UART (rz_a1h.h says how that was
 * settled), SCIF3 the front-panel link, SCIF5 the DSP link. All eight are wired identically here (see rz_a1h.c) since nothing
 * in this device's own logic depends on which channel it is beyond a
 * `channel` property used only to label log output.
 *
 * Deliberately minimal, matching this roadmap item's own scope ("SCIF UART
 * output", not "a fully interrupt-driven SCIF driver"): no baud-rate-
 * accurate transmit pacing (bytes go out immediately, unlike
 * renesas_sci.c's own timer-paced send_byte()). FSR's TDFE/TEND (transmit-
 * FIFO-empty/transmit-end) bits are always reported set so any
 * polling-based transmit driver never blocks; FDR always reports both
 * FIFOs empty for the same reason.
 *
 * 2026-09-09 (third pass): a real TXI (transmit-complete) IRQ output was
 * added, found needing this by live testing -- body.bin's SCIF3 driver
 * (scif3_driver_pump_tick) sets a software "busy" flag before a send and
 * only an interrupt handler ever clears it (confirmed: nothing else in the
 * whole image touches it), so with no line ever raised, every send after
 * the first permanently wedged the driver. See rz_a1h.h's
 * RZA1H_SCIF_TXI_BASE0 comment for the GIC-ID derivation (independently
 * cross-checked against a real 0xec literal in the firmware's own
 * IRQ-enable call) and this file's own REG_SCR/REG_FTDR/REG_FSR write
 * cases for the three real bugs found getting a *reliable* signal out of
 * it (level- vs. edge-triggered, a redundant-raise-is-a-no-op gotcha, and
 * an emulator-only lost-edge artifact) -- verified end-to-end via a real
 * register-write trace, see machines/ic7300/README-history.md's 2026-09-09
 * section.
 *
 * 2026-09-09 (fourth to sixth passes): two virtual responders were added here, gated by
 * channel number -- the IC-7300's front panel on channel 3 and its IF-DSP link on channel 5.
 * Both precompute what the firmware's own RX state machine would hold in RAM at the
 * IC-7300 v1.42 addresses of its driver structures, then deliver the last byte through the
 * real FRDR/RXI path. On another radio's image those addresses hold something else, so on
 * 2026-11-21 (the SoC split) both moved to machines/ic7300/hw/ -- frontpanel.c and dsp.c,
 * which carry their full derivations -- behind a generic hook:
 *   - "peer": a link to an object implementing TYPE_RZA1H_SCIF_PEER, told every byte the
 *     CPU writes to FTDR, at the moment of the write. The peer answers through
 *     rza1h_scif_rx_pending()/rza1h_scif_rx_push() (rz_a1h.h).
 *   - "chardev": the -serial backend, as before (CI-V uses SCIF0 that way). TX goes to
 *     both; RX comes from either.
 *   - "echo": a single-wire bus, where every transmitted byte comes back into the
 *     receiver when its byte time ends -- the IC-7300's CI-V jack (see
 *     rza1h_scif_tx_complete).
 *   - "rxd" (GPIO out, 2026-11-22): the receive wire as other pins see it. Each byte the
 *     chardev delivers pulses it low then high. A board whose UART line also reaches an IRQ
 *     pin or a port bit (the IC-9700's CI-V busy sense, CBSY/UDBSY) connects it there. While
 *     it is connected, a byte that arrives with SCR.RE off is taken and dropped, as on the
 *     wire, instead of being held back until RE: the IC-9700 sleeps in software standby with
 *     its CI-V receivers off and wakes on that IRQ (CI-V 18 01, power on).
 * With none of them a channel is a plain UART that transmits into the void. */

#include "qemu/osdep.h"
#include "chardev/char-fe.h"
#include "hw/core/irq.h"
#include "hw/core/ptimer.h"
#include "hw/core/qdev-properties.h"
#include "hw/core/qdev-properties-system.h"
#include "hw/core/sysbus.h"
#include "qemu/module.h"
#include "qom/object.h"

#include "rz_a1h.h"
#include "rza1h_debug.h"

OBJECT_DECLARE_SIMPLE_TYPE(RZA1HScifState, RZA1H_SCIF)

struct RZA1HScifState {
    SysBusDevice parent_obj;
    MemoryRegion iomem;
    CharFrontend chr;
    qemu_irq irq_tx; /* TXI (transmit-complete) */
    qemu_irq irq_rx; /* RXI (receive-data-full) */
    uint32_t channel; /* 0-7, log-label only -- see this file's own comment */
    Object *peer;     /* "peer", see the file comment */
    RZA1HScifPeerClass *peer_class;
    bool echo;        /* "echo", see the file comment */
    qemu_irq rxd;     /* "rxd", see the file comment */

    uint16_t smr;
    uint8_t  brr;
    uint16_t scr;
    uint16_t fcr;
    uint16_t sptr;
    uint16_t lsr;
    uint16_t emr;

    uint8_t  frdr;
    bool     rx_pending;
    bool     peer_rxi; /* legacy peer delivery enable for the pending byte */

    /* Real baud-rate-accurate TX pacing (2026-09-10) -- see this file's own
     * module comment ("no baud-rate-accurate transmit pacing") and
     * scif_byte_time_ns()'s own comment for the formula/assumptions.
     * tx_busy mirrors real hardware's TDFE/TEND=0 window; tx_timer fires
     * once the real byte time elapses and puts it back to the ready state,
     * re-raising TXI if TIE is still enabled (level-triggered, matching
     * this file's own already-established TXI semantics). */
    ptimer_state *tx_timer;
    bool     tx_busy;

    /* Receive pacing (2026-11-21): a host chardev (CI-V over TCP) hands over a whole frame
     * at once, and can_receive() alone let it in as fast as the firmware emptied FRDR,
     * several bytes at one instant of virtual time. About one CI-V command in eight then
     * got no reply. A real line can't deliver faster than one byte per byte time, so a
     * chardev byte now holds the receiver for scif_byte_time_ns() before the next is
     * accepted. That fixed the dropped commands. Peer bytes (rza1h_scif_rx_push) are not
     * paced; their responders already model their own timing. */
    ptimer_state *rx_timer;
    bool     rx_pacing;

    /* Bus logger (2026-09-20) -- generic per-channel TX frame assembly for
     * observability, deliberately independent of the channel-3/5 virtual-
     * responder state above (which drives real reply behavior and is
     * already fragile enough per this file's own comments -- this is
     * logging-only, touches nothing behavioral). Every channel here uses
     * the same 0xFE/.../0xFD framing convention (CI-V/SCIF0, USB CI-V/
     * SCIF1, front-panel/SCIF3, DSP-link/SCIF5 all confirmed sharing one
     * driver template -- notes/ic7300-signal-chain.md), so this applies
     * uniformly rather than being gated to specific channels. See
     * scif_bus_log_tx()'s own comment for how to enable it. */
    uint8_t  bus_tx_buf[40];
    int      bus_tx_len; /* -1 = idle (waiting for 0xFE) */

    /* Bus echo ("echo"; the IC-7300's CI-V on channel 0, 2026-09-24): the last transmitted
     * byte, fed back into RX when its byte time ends -- see rza1h_scif_tx_complete. */
    int      echo_byte;   /* -1 = none */
};

#define REG_SMR  0x00
#define REG_BRR  0x04
#define REG_SCR  0x08
#define REG_FTDR 0x0C
#define REG_FSR  0x10
#define REG_FRDR 0x14
#define REG_FCR  0x18
#define REG_FDR  0x1C
#define REG_SPTR 0x20
#define REG_LSR  0x24
#define REG_EMR  0x28

/* FSR bit positions, confirmed via the SVD (see this file's own comment). */
#define FSR_DR   (1 << 0)
#define FSR_RDF  (1 << 1)
#define FSR_TDFE (1 << 5)
#define FSR_TEND (1 << 6)

/* SCR bit positions (same SVD). */
#define SCR_RE  (1 << 4)
#define SCR_RIE (1 << 6)
#define SCR_TIE (1 << 7)

static uint16_t scif_fsr(RZA1HScifState *s)
{
    return (s->tx_busy ? 0 : (FSR_TDFE | FSR_TEND)) |
           (s->rx_pending ? (FSR_DR | FSR_RDF) : 0);
}

/* Interrupt requests are levels: flag AND enable, including when SCR is rewritten
 * with data still pending. Masking RIE must lower RXI without consuming FRDR;
 * unmasking must raise it again. This also covers the IC-9700's former rxi_owed
 * case (a chardev byte received with RIE off), without a separate arrival latch.
 * Legacy board peers may deliver before RIE is set (see the IC-7300 boot
 * compatibility rule in rx_push). Preserve that delivery enable for the pending
 * peer byte; chardev and echo bytes always use the guest's RIE.
 * TXI uses TDFE, not TEND: neither a TEND interrupt nor ERI/BRI/error flags are
 * modeled here. All modeled FIFO/status changes use this same calculation. */
static void scif_update_irqs(RZA1HScifState *s, bool rearm_tx)
{
    uint16_t fsr = scif_fsr(s);
    bool tx_level = (s->scr & SCR_TIE) && (fsr & FSR_TDFE);

    /* Retain the existing SCR re-arm transition for the firmware's per-byte
     * TXI driver, but only when the transmitter really is ready. */
    if (rearm_tx && tx_level) {
        qemu_irq_lower(s->irq_tx);
    }
    qemu_set_irq(s->irq_tx, tx_level);
    qemu_set_irq(s->irq_rx, ((s->scr & SCR_RIE) || s->peer_rxi) &&
                           (fsr & (FSR_RDF | FSR_DR)));
}

/* Bus logger (2026-09-20), per the user's own request for a per-bus-selectable serial
 * traffic log, starting with the front-panel bus (channel 3). Layered on top of
 * rza1h_debug.h's existing name-matching (see that header's own comment): `RZA1H_DEBUG=scif`
 * still means "every SCIF channel" as before, and `RZA1H_DEBUG=scif<N>` (e.g. `scif3` for the
 * front panel, `scif0` for CI-V) now additionally selects one channel on its own -- pass
 * either or both (comma-separated) to rza1h_debug.h's own existing syntax. Deliberately TX-
 * side only for now: the RX side's virtual responders (channel 3/5, above) precompute their
 * replies directly into guest RAM rather than feeding them through FRDR byte-by-byte (see
 * their own comments for why -- real, hard-won timing this logger has no business touching),
 * so a generic byte-level RX accumulator can't see full reply frames the same way; TX is the
 * genuinely uncomplicated direction and is what "what gets sent to the front panel" asks for
 * first anyway. */
/* The tag to log this channel under, or NULL when neither "scif<N>" nor "scif" is enabled.
 * rza1h_debug() re-checks the tag it's given, so logging under "scif<N>" when only "scif"
 * was asked for printed nothing (2026-11-21): RZA1H_DEBUG=scif logged no TX at all. */
static const char *scif_log_tag(RZA1HScifState *s, char *buf, size_t len)
{
    snprintf(buf, len, "scif%u", s->channel);
    if (rza1h_debug_enabled(buf)) {
        return buf;
    }
    return rza1h_debug_enabled("scif") ? "scif" : NULL;
}

static void scif_bus_log_tx(RZA1HScifState *s, uint8_t byte)
{
    char buf[16];
    const char *tag = scif_log_tag(s, buf, sizeof(buf));

    if (!tag) {
        return;
    }

    if (byte == 0xFE) {
        s->bus_tx_len = 0;
    } else if (s->bus_tx_len >= 0 && s->bus_tx_len < (int)sizeof(s->bus_tx_buf)) {
        s->bus_tx_buf[s->bus_tx_len++] = byte;
    }

    if (byte == 0xFD && s->bus_tx_len > 0) {
        /* bus_tx_buf already holds [type, payload..., 0xFD] -- the leading 0xFE isn't
         * stored (it only resets the accumulator above), so "fe " is prepended here but
         * the trailing 0xFD is already the buffer's own last byte, not appended again. */
        GString *hex = g_string_new("fe ");
        int i;

        for (i = 0; i < s->bus_tx_len; i++) {
            g_string_append_printf(hex, "%02x ", s->bus_tx_buf[i]);
        }
        rza1h_debug(tag, "scif%u: TX frame type=0x%02x [%s] (%d bytes)",
                   s->channel, s->bus_tx_buf[0], g_strchomp(hex->str), s->bus_tx_len + 1);
        g_string_free(hex, TRUE);
        s->bus_tx_len = -1;
    }
}

/* SCIF byte time from SMR and BRR, the RZ/A1H's SCIF baud-rate generator (manual ch. 20):
 *   asynchronous (SMR.C/A = 0):      B = Pφ / (64 * 2^(2n-1) * (N+1)), 10 bits a byte (8N1)
 *   clock synchronous (SMR.C/A = 1): B = Pφ / ( 8 * 2^(2n-1) * (N+1)),  8 bits a byte
 * with n = SMR.CKS[1:0] and N = BRR. Every SCIF driver traced in this project is 8N1 when
 * asynchronous.
 *
 * Pφ is P1φ = 64 MHz. Until 4 Dec 2026 this took P0φ = 32 MHz, the OSTM/MTU2 clock, on the
 * assumption that SCIF shared it; that was never checked, and it made every SCIF twice as
 * slow as the radio. Two firmware points pin 64 MHz, and 32 MHz fits neither: the IC-9700's
 * front panel on SCIF4 is set to 38400 baud with CKS 0, BRR 0x33 (front_scif4_init,
 * scif_set_baud(38400)); and its sub-CPU link on SCIF3 runs clock synchronous at 2 Mbit/s with
 * SCSMR 0x80, BRR 7 (a separate clean-room project's 63 snapshots of a real radio). The clock tree agrees: CKIO
 * 128 MHz, P0φ = CKIO/4, P1φ = CKIO/2. The synchronous branch is new with the same change;
 * before it, SCIF3 on the 9700 ran its 2 Mbit/s link about 20 times too slowly. */
#define SCIF_PCLK_HZ 64000000

static uint64_t scif_byte_time_ns(RZA1HScifState *s)
{
    int n = s->smr & 0x3;
    bool sync = s->smr & 0x80;
    /* 64 * 2^(2n-1) = 32 * 4^n; 8 * 2^(2n-1) = 4 * 4^n (integer-safe forms) */
    uint64_t divisor = (sync ? 4ULL : 32ULL) << (2 * n);
    uint64_t bit_ns = divisor * (s->brr + 1) * 1000000000ULL / SCIF_PCLK_HZ;

    return bit_ns * (sync ? 8 : 10);
}

static uint64_t rza1h_scif_read(void *opaque, hwaddr offset, unsigned size)
{
    RZA1HScifState *s = RZA1H_SCIF(opaque);

    switch (offset) {
    case REG_SMR:
        return s->smr;
    case REG_BRR:
        return s->brr;
    case REG_SCR:
        return s->scr;
    case REG_FTDR:
        return 0; /* write-only on real hardware */
    case REG_FSR:
        /* TDFE/TEND now real (2026-09-10) -- 0 while `tx_timer` is counting
         * down a genuine, baud-rate-derived byte time (see
         * scif_byte_time_ns()), same as real hardware between writing
         * FTDR and the byte actually finishing transmission. Any driver
         * that correctly polls TDFE/TEND before its next FTDR write (every
         * traced SCIF driver in this project does) is now genuinely paced;
         * DR/RDF reflect whether a real received byte (from the chardev
         * backend, or a peer such as the IC-7300's front panel) is waiting in
         * frdr. */
        return scif_fsr(s);
    case REG_FRDR: {
        uint8_t val = s->frdr;
        s->rx_pending = false; /* reading consumes the byte, real hardware too */
        s->peer_rxi = false;
        scif_update_irqs(s, false);
        /* Pace the next chardev byte from this read, not from the last byte's arrival
         * (2026-11-22). The IC-9700's SCIF4 ISR (main @0x2007b684) reads FRDR until FDR
         * says empty and keeps only the last byte. Paced from arrival, a byte whose
         * interrupt came late had its byte time used up already, so the read below let
         * the next byte in at once, the ISR's loop read it too, and the first was lost:
         * one 4-byte front-panel frame in fifteen, some landing in the wrong registers.
         * A real line cannot hand over the next byte sooner than a byte time after this
         * one is taken either, if the sender waits for each to go. rx_paced() accepts. */
        if (qemu_chr_fe_backend_connected(&s->chr)) {
            s->rx_pacing = true;
            ptimer_transaction_begin(s->rx_timer);
            ptimer_set_count(s->rx_timer, scif_byte_time_ns(s));
            ptimer_run(s->rx_timer, 1);
            ptimer_transaction_commit(s->rx_timer);
        }
        return val;
    }
    case REG_FCR:
        return s->fcr;
    case REG_FDR:
        /* Both FIFOs always empty except the RX count this model tracks
         * for a pushed or chardev byte (see REG_FRDR) -- real hardware's
         * low 5 bits are the RX count, matching FUN_20360b34's `& 0x1f`
         * mask on this exact register in scif3_frame_rx_statemachine. */
        return s->rx_pending ? 1 : 0;
    case REG_SPTR:
        return s->sptr;
    case REG_LSR:
        return s->lsr;
    case REG_EMR:
        return s->emr;
    default:
        return 0;
    }
}

static void rza1h_scif_write(void *opaque, hwaddr offset, uint64_t value,
                             unsigned size)
{
    RZA1HScifState *s = RZA1H_SCIF(opaque);
    uint8_t byte;

    switch (offset) {
    case REG_SMR:
        s->smr = value;
        break;
    case REG_BRR:
        s->brr = value;
        break;
    case REG_SCR:
        s->scr = value;
        scif_update_irqs(s, true);
        return;
    case REG_FTDR:
        byte = value;
        /* Always surfaced, chardev or not -- the whole point of this
         * roadmap item is *observability*, and most testing won't bother
         * wiring a real -chardev per channel. Per-channel-selectable (see
         * scif_bus_log_tx's own comment) -- RZA1H_DEBUG=scif still means
         * every channel, RZA1H_DEBUG=scif<N> selects just one. */
        {
            char buf[16];
            const char *tag = scif_log_tag(s, buf, sizeof(buf));

            if (tag) {
                rza1h_debug(tag, "scif%u: TX %02x ('%c')",
                           s->channel, byte, (byte >= 0x20 && byte < 0x7f) ? byte : '.');
            }
        }
        scif_bus_log_tx(s, byte);
        /* On a single-wire bus the host hears the byte with the radio, when its byte time
         * ends (rza1h_scif_tx_complete), not as the CPU writes it. */
        if (!s->echo && qemu_chr_fe_backend_connected(&s->chr)) {
            qemu_chr_fe_write_all(&s->chr, &byte, 1);
        }
        /* Real baud-rate pacing (2026-09-10): TDFE/TEND genuinely go low
         * now and only come back (re-raising TXI, if TIE is enabled, from
         * rza1h_scif_tx_complete()) once a real byte time has elapsed --
         * see scif_byte_time_ns(). A write that lands while a previous byte is still
         * "in flight" (a driver that doesn't poll TDFE first, e.g. the
         * DSP-link's own arm-sequence path -- see this file's own comment
         * on scope) just restarts the timer for a fresh byte time, the
         * simplest reasonable behavior given this model's no-FIFO-depth
         * convention (matching FDR always reporting empty). */
        s->tx_busy = true;
        scif_update_irqs(s, false);
        if (s->echo) {
            s->echo_byte = byte;
        }
        ptimer_transaction_begin(s->tx_timer);
        ptimer_set_count(s->tx_timer, scif_byte_time_ns(s));
        ptimer_run(s->tx_timer, 1); /* oneshot */
        ptimer_transaction_commit(s->tx_timer);
        if (s->peer) {
            s->peer_class->tx(s->peer, byte);
        }
        break;
    case REG_FSR:
        /* Keep the model's derived flags: RX clears when FRDR is consumed;
         * TX clears on FTDR and becomes ready when the byte timer expires.
         * Firmware's FSR bookkeeping must not cancel that completion IRQ.
         * Recompute the lines below from those flags and the current SCR. */
        break;
    case REG_FCR:
        s->fcr = value;
        break;
    case REG_FDR:
        break; /* read-only on real hardware */
    case REG_SPTR:
        s->sptr = value;
        break;
    case REG_LSR:
        s->lsr = value;
        break;
    case REG_EMR:
        s->emr = value;
        break;
    default:
        break;
    }
    scif_update_irqs(s, false);
}

static const MemoryRegionOps rza1h_scif_ops = {
    .read = rza1h_scif_read,
    .write = rza1h_scif_write,
    .valid.min_access_size = 1,
    .valid.max_access_size = 2,
    .endianness = DEVICE_LITTLE_ENDIAN,
};

static int rza1h_scif_can_receive(void *opaque)
{
    RZA1HScifState *s = RZA1H_SCIF(opaque);

    if (!(s->scr & SCR_RE)) {
        return s->rxd && !s->rx_pacing ? 1 : 0;
    }
    return (!s->rx_pending) && (!s->rx_pacing) ? 1 : 0;
}

static void rza1h_scif_rx_paced(void *opaque)
{
    RZA1HScifState *s = RZA1H_SCIF(opaque);

    s->rx_pacing = false;
    qemu_chr_fe_accept_input(&s->chr);
}

static void rza1h_scif_receive(void *opaque, const uint8_t *buf, int size)
{
    RZA1HScifState *s = RZA1H_SCIF(opaque);

    /* No overrun modeling (LSR.ORER) -- can_receive() already refuses a
     * new byte until the previous one is read, so QEMU's chardev core
     * won't call this while one is still pending. */
    {
        char tagbuf[16];
        const char *tag = scif_log_tag(s, tagbuf, sizeof(tagbuf));

        if (tag) {
            rza1h_debug(tag, "scif%u: RX %02x (on the wire)", s->channel, buf[0]);
        }
    }
    s->frdr = buf[0];
    s->rx_pending = true;
    s->peer_rxi = false;
    s->rx_pacing = true;
    ptimer_transaction_begin(s->rx_timer);
    ptimer_set_count(s->rx_timer, scif_byte_time_ns(s));
    ptimer_run(s->rx_timer, 1);
    ptimer_transaction_commit(s->rx_timer);
    scif_update_irqs(s, false);
}

/* The chardev's handler: the wire first (each byte a low pulse on "rxd"), then the UART,
 * which only takes the byte while its receiver is on. The echo path calls
 * rza1h_scif_receive directly and does not pulse the line. */
static void rza1h_scif_chr_receive(void *opaque, const uint8_t *buf, int size)
{
    RZA1HScifState *s = RZA1H_SCIF(opaque);

    for (int i = 0; i < size; i++) {
        if (s->rxd) {
            qemu_set_irq(s->rxd, 0);
            qemu_set_irq(s->rxd, 1);
        }
    }
    if (s->scr & SCR_RE) {
        rza1h_scif_receive(s, buf, size);
    } else {
        /* Lost on the wire, but it still took a byte time to go by: the CI-V preamble's
         * length (5..119 FE by speed) is what buys the radio its wake-up time. */
        s->rx_pacing = true;
        ptimer_transaction_begin(s->rx_timer);
        ptimer_set_count(s->rx_timer, scif_byte_time_ns(s));
        ptimer_run(s->rx_timer, 1);
        ptimer_transaction_commit(s->rx_timer);
    }
}

/* ptimer callback for the real baud-rate pacing above -- fires once a real byte time has
 * elapsed since the triggering REG_FTDR write, putting TDFE/TEND back to the ready state and
 * re-raising TXI (level-triggered, same as every other TXI transition in this file) if TIE is
 * still enabled. */
static void rza1h_scif_tx_complete(void *opaque)
{
    RZA1HScifState *s = RZA1H_SCIF(opaque);

    s->tx_busy = false;
    /* CI-V is a single-wire bus: on the real [REMOTE] jack every byte the radio sends comes
     * straight back into its own receiver, and the firmware's CI-V transmitter waits for
     * that echo (collision detection, cf. the 0xFC jam handling in
     * civ_frame_rx_statemachine) before sending the next byte. Without it a reply stalls
     * after its first 0xFE. A byte the host is sending at the same moment wins; the echo
     * is then lost, as in a real collision.
     * The host (the chardev, the rest of the bus) gets the byte here too, at the end of its
     * byte time, and no sooner (2026-11-23). It used to get it as the CPU wrote FTDR, a byte
     * time before the radio heard its own echo, so a program answering the radio's last FD
     * at once (hamlib through the CI-V hub) landed its first FE while the radio was still
     * waiting for that echo: the radio saw a collision, jammed (FC) and repeated its answer,
     * and hamlib took the repeat for the answer to its next command (14.1 MHz read as
     * 141 kHz). A real wire can't deliver the end of a byte before the byte has ended. */
    if (s->echo && s->echo_byte >= 0) {
        uint8_t b = s->echo_byte;

        s->echo_byte = -1;
        if (qemu_chr_fe_backend_connected(&s->chr)) {
            qemu_chr_fe_write_all(&s->chr, &b, 1);
        }
        if (!s->rx_pending && (s->scr & SCR_RE)) {
            rza1h_scif_receive(s, &b, 1);
        }
    }
    scif_update_irqs(s, false);
}

/* The peer's side (see the file comment and rz_a1h.h). Preserve the board peers'
 * legacy RIE-independent delivery (the IC-7300 boot is pinned to it). A push
 * while a byte is still pending overwrites it, so a peer checks rx_pending first. */
bool rza1h_scif_rx_pending(DeviceState *dev)
{
    return RZA1H_SCIF(dev)->rx_pending;
}

void rza1h_scif_rx_push(DeviceState *dev, uint8_t byte)
{
    RZA1HScifState *s = RZA1H_SCIF(dev);

    s->frdr = byte;
    s->rx_pending = true;
    s->peer_rxi = true;
    scif_update_irqs(s, false);
}

/* Wire bytes from a peer (2026-12-26). rx_push above is the IC-7300 front panel's shortcut:
 * it only ever carries the last byte of a frame whose state the panel wrote straight into
 * stock firmware's RAM, so it bypasses RIE to match what that firmware was pinned to. A guest
 * that runs its own SCIF driver (OpenHamShack's code on the 7300's SCIF3) has none of that
 * RAM, and needs every byte as a line would deliver it: RIE-gated and logged as received,
 * exactly as a chardev byte is, so it goes through rza1h_scif_receive. The peer paces itself
 * with byte_time_ns and waits for rx_ready, because this model's receive FIFO is one byte
 * deep and a push while one is waiting would overwrite it; a real 16-byte FIFO with a guest
 * that keeps up would never show the difference. */
uint64_t rza1h_scif_byte_time_ns(DeviceState *dev)
{
    return scif_byte_time_ns(RZA1H_SCIF(dev));
}

bool rza1h_scif_rx_ready(DeviceState *dev)
{
    RZA1HScifState *s = RZA1H_SCIF(dev);

    return (s->scr & SCR_RE) && !s->rx_pending;
}

void rza1h_scif_rx_wire(DeviceState *dev, uint8_t byte)
{
    rza1h_scif_receive(RZA1H_SCIF(dev), &byte, 1);
}

static void rza1h_scif_reset(DeviceState *dev)
{
    RZA1HScifState *s = RZA1H_SCIF(dev);

    s->smr = 0;
    s->brr = 0xff; /* real reset value -- slowest possible rate until set */
    s->scr = 0;
    s->fcr = 0;
    s->sptr = 0;
    s->lsr = 0;
    s->emr = 0;
    s->frdr = 0;
    s->rx_pending = false;
    s->peer_rxi = false;
    s->bus_tx_len = -1;
    s->tx_busy = false;
    s->echo_byte = -1;
    ptimer_transaction_begin(s->tx_timer);
    ptimer_stop(s->tx_timer);
    ptimer_transaction_commit(s->tx_timer);
    s->rx_pacing = false;
    ptimer_transaction_begin(s->rx_timer);
    ptimer_stop(s->rx_timer);
    ptimer_transaction_commit(s->rx_timer);
    scif_update_irqs(s, false);
}

static void rza1h_scif_realize(DeviceState *dev, Error **errp)
{
    RZA1HScifState *s = RZA1H_SCIF(dev);

    qemu_chr_fe_set_handlers(&s->chr, rza1h_scif_can_receive,
                             rza1h_scif_chr_receive, NULL, NULL, s, NULL, true);

    s->tx_timer = ptimer_init(rza1h_scif_tx_complete, s,
                              PTIMER_POLICY_NO_IMMEDIATE_TRIGGER |
                              PTIMER_POLICY_NO_IMMEDIATE_RELOAD);
    ptimer_transaction_begin(s->tx_timer);
    ptimer_set_freq(s->tx_timer, 1000000000); /* 1 tick = 1ns, matching dmac.c's own idiom */
    ptimer_transaction_commit(s->tx_timer);

    s->rx_timer = ptimer_init(rza1h_scif_rx_paced, s,
                              PTIMER_POLICY_NO_IMMEDIATE_TRIGGER |
                              PTIMER_POLICY_NO_IMMEDIATE_RELOAD);
    ptimer_transaction_begin(s->rx_timer);
    ptimer_set_freq(s->rx_timer, 1000000000);
    ptimer_transaction_commit(s->rx_timer);

    if (s->peer) {
        s->peer_class = RZA1H_SCIF_PEER_GET_CLASS(s->peer);
    }
}

static void rza1h_scif_init(Object *obj)
{
    SysBusDevice *sbd = SYS_BUS_DEVICE(obj);
    RZA1HScifState *s = RZA1H_SCIF(obj);

    memory_region_init_io(&s->iomem, obj, &rza1h_scif_ops, s,
                          TYPE_RZA1H_SCIF, 0x2C);
    sysbus_init_mmio(sbd, &s->iomem);
    sysbus_init_irq(sbd, &s->irq_tx);
    sysbus_init_irq(sbd, &s->irq_rx);
    qdev_init_gpio_out_named(DEVICE(obj), &s->rxd, "rxd", 1);

}

static const Property rza1h_scif_properties[] = {
    DEFINE_PROP_CHR("chardev", RZA1HScifState, chr),
    DEFINE_PROP_UINT32("channel", RZA1HScifState, channel, 0),
    DEFINE_PROP_LINK("peer", RZA1HScifState, peer, TYPE_RZA1H_SCIF_PEER, Object *),
    DEFINE_PROP_BOOL("echo", RZA1HScifState, echo, false),
};

static void rza1h_scif_class_init(ObjectClass *oc, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(oc);

    dc->realize = rza1h_scif_realize;
    device_class_set_legacy_reset(dc, rza1h_scif_reset);
    device_class_set_props(dc, rza1h_scif_properties);
}

static const TypeInfo rza1h_scif_info = {
    .name          = TYPE_RZA1H_SCIF,
    .parent        = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(RZA1HScifState),
    .instance_init = rza1h_scif_init,
    .class_init    = rza1h_scif_class_init,
};

static const TypeInfo rza1h_scif_peer_info = {
    .name          = TYPE_RZA1H_SCIF_PEER,
    .parent        = TYPE_INTERFACE,
    .class_size    = sizeof(RZA1HScifPeerClass),
};

static void rza1h_scif_register_types(void)
{
    type_register_static(&rza1h_scif_info);
    type_register_static(&rza1h_scif_peer_info);
}

type_init(rza1h_scif_register_types)
