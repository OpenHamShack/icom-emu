/*
 * IC-7300 virtual front panel: the RL78 front CPU (IC501) at the far end of SCIF3, as a
 * SCIF peer. Moved out of hw/rza1/scif.c on 2026-11-21 (the SoC split): it pokes the
 * IC-7300 v1.42 SCIF3 driver's structures at fixed RAM addresses, which on another radio's
 * image hold something else. What it does, and why it works this way, follows unchanged.
 *
 * The SCIF's roles on this board (notes/ic7300-signal-chain.md): SCIF0 is the [REMOTE] CI-V
 * UART, SCIF1 the USB port's CI-V UART, SCIF3 the front-panel link, SCIF5 the DSP link.
 *
 * 2026-09-09 (fourth pass, same day): a minimal virtual front-panel
 * responder, gated to channel 3 only (the confirmed real front-panel
 * link, see the roles list above). With TXI now real,
 * scif3_frontpanel_identify_handshake's outbound 0xF0 "identify" frame
 * (0xFE, 0xF0, 0xFD) genuinely transmits, but the handshake's own
 * *reply-wait* still blocks forever -- confirmed via a live hardware
 * watchpoint that its own 75-count timeout fallback counter never gets a
 * single write in 120 real seconds either, so waiting it out isn't a real
 * option; only a genuine reply unblocks it. `scif3_frame_dispatch_by_type`
 * (0x20036bb8, body.bin) needs nothing more than a first-content-byte of
 * 0xF0 or 0xF1 to clear the handshake's own busy flag.
 *
 * Getting a reply recognized took two real designs. The first tried to
 * model the exchange faithfully: recognize the complete outbound frame on
 * TX, then feed a canned 3-byte 0xFE/0xF0/0xFD reply back byte-by-byte
 * through the normal frdr/rx_pending/RXI path, exactly like a real
 * chardev byte would arrive. `scif3_frame_rx_statemachine` (0x20036c68,
 * confirmed via a created Ghidra function + full decompile, not just raw
 * disassembly) polls real FDR/FRDR/FSR/LSR/SCR registers directly (not a
 * software ring buffer as the raw listing alone first suggested) and
 * keeps only the *last* byte read across its own internal drain loop
 * (`while (FDR & 0x1f) { byte = FRDR; }`) -- real hardware never has more
 * than one byte in that FIFO at a time (serial bytes arrive with real,
 * far-longer-than-one-loop-iteration timing gaps), so this is harmless
 * there, but it makes correctly modeling "exactly one byte visible per
 * real RXI" essential here, and repeatedly not reliable: a synchronous
 * next-byte delivery let the drain loop consume all 3 in one pass (only
 * the trailing 0xFD's value was ever examined, with no 0xFE ever seen to
 * mark a frame in progress); switching to a QEMUBH did not fix it either
 * (confirmed via a live register-write trace: the next byte still became
 * visible before the guest's own next FDR poll -- a scheduled BH can
 * still run interleaved within the same guest loop that scheduled it, at
 * least in this single-threaded TCG configuration); a real QEMUTimer
 * (even a 1ns one) *looked* like it fixed the interleaving in the trace,
 * but the very first live single-step trace of an actual exchange still
 * showed all 3 bytes already consumed by the time the first RXI was even
 * serviced -- this project's own TCG build processes pending timers far
 * more eagerly than "the guest's own next few instructions" guarantees,
 * and no delay short of a real, much-larger-than-instruction-count gap
 * reliably avoids it. Not worth chasing further: modeling a UART's real
 * byte-at-a-time timing has never been this project's goal.
 *
 * Second, and final, design: don't try to out-race the drain loop at
 * all. Precompute the *end state* scif3_frame_rx_statemachine would have
 * reached after genuinely processing 0xFE then 0xF0 one at a time --
 * frame buffer byte 0 = 0xF0 (the type byte, confirmed from the decompile
 * to land at `*DAT_20037584`), byte-count field = 2, and the driver's own
 * status "frame in progress" bit cleared -- and write that directly into
 * guest RAM via address_space_write() (using the real firmware pointer
 * *values*, read live via address_space_read(), never hardcoded -- these
 * live in a per-boot dynamically-placed struct at a fixed literal-pool
 * *address*, not a fixed *value*, the same pointer-indirection shape this
 * whole investigation kept tripping over). With that state already in
 * place, delivering *only* the single terminator byte (0xFD) through the
 * completely normal FRDR/RXI path is enough: scif3_frame_rx_statemachine
 * sees byte-count >= 2 and the frame-in-progress bit already clear,
 * exactly as if 0xFE and 0xF0 had each been its own real interrupt, and
 * calls scif3_frame_dispatch_by_type for real. One byte, one RXI, no
 * timing race of any kind -- and the real firmware code still parses its
 * own reply through its own real state machine, just with two of its
 * three inputs delivered by direct memory write instead of by (thoroughly
 * unreliable, in this environment) emulated serial timing. Matches this
 * project's established permissive-peripheral philosophy (mmc.c's virtual
 * SD card, riic.c's virtual EEPROM) -- a plausible canned ACK is enough,
 * no real front-panel-MCU protocol fidelity (an actual version string,
 * real key states, real per-byte timing) is needed just to unblock boot.
 * RXI's GIC ID (235, see RZA1H_SCIF_RXI_BASE0) was already enabled by
 * firmware alongside TXI3, confirmed live -- no extra firmware-side
 * arming needed.
 *
 * 2026-09-09 (fifth pass, same day): with the identify handshake's ACK
 * working, live testing found a real *second* layer needing the same
 * treatment -- the handshake's own second wait loop (right after the
 * first, in scif3_frontpanel_identify_handshake) blocks on a genuinely
 * different signal (status bit 0x04, set only by an *ordinary*
 * type-0x00-0x1F frame's own successful dispatch, confirmed by reading
 * that loop's real disassembly directly), and boot reaches it as soon as
 * the identify ACK lets the first loop through -- confirmed live via a
 * real outbound 33-byte status/data frame (type 0x00) that had never
 * been seen transmitted before this session. `rza1h_scif3_frontpanel_ack`
 * below handles both shapes now. One real bug found extending it, same
 * family as the ping-pong loop above: the identify ACK's own status bits
 * (0x60) include bit 0x40, which `scif3_driver_pump_tick` reads as "send
 * a keepalive ping" -- ACKing *that* resulting 0xF1 frame the same way
 * re-armed the same bit right back, producing a genuine, unbounded
 * fe/f1/fd loop (confirmed: tens of thousands of frames in the first
 * dozen real seconds). Fixed by simply never ACKing type 0xF1 -- real
 * hardware's own ping is presumably paced by something (a real timer, or
 * a front panel that doesn't reply instantly) this project hasn't needed
 * to find yet; not ACKing it sidesteps needing to model that pacing at
 * all, since pump_tick clears the ping-request bit itself before sending
 * and nothing else sets it again.
 *
 * 2026-09-24 onwards: the responder grew into a whole virtual front panel -- the 32-byte
 * report the RL78 presents, a paced queue of frames to deliver, the fpctl control socket
 * (tools/fp.py, webpanel.py) and the QEMU window's mouse and keyboard; see each function.
 *
 * 2026-11-22: the control socket itself moved to the shared hw/parts/fpctl.c, which takes the
 * name-level verbs every radio speaks; ic7300_fpctl.c maps those names onto this report. What
 * stays here is the report and the byte-level verbs (ic7300_frontpanel_command), which act on
 * it directly and which fp.py, webpanel.py and the tools still use.
 *
 * 2026-12-26: "raw" (the machine's fp-raw=on) sends every frame as real bytes and touches no
 * guest RAM, for a guest that drives SCIF3 itself instead of stock's driver; see "Raw byte
 * mode" below, which also has the 0xFF escape rule from the firmware.
 */

#include "qemu/osdep.h"
#include "hw/core/ptimer.h"
#include "hw/core/qdev-properties.h"
#include "hw/core/sysbus.h"
#include "qemu/module.h"
#include "qemu/timer.h"
#include "qom/object.h"
#include "ui/input.h"
#include "standard-headers/linux/input-event-codes.h"

#include "rz_a1h.h"
#include "rza1h_debug.h"
#include "rza1_bus.h"
#include "ic7300.h"
#include "fw_profile.h"

OBJECT_DECLARE_SIMPLE_TYPE(IC7300FrontPanelState, IC7300_FRONTPANEL)

#define FP_HOLD_SLOTS 8

struct IC7300FrontPanelState {
    SysBusDevice parent_obj;
    DeviceState *scif;           /* "scif": the SCIF3 this answers through */
    MemoryRegion *memory;        /* "memory": the SoC's bus, for the RAM pokes */
    AddressSpace memory_as;
    AddressSpace *as;

    /* Tracks the outbound frame currently being assembled on the TX side just enough to
     * recognize a complete 0xFE/<type>/.../0xFD frame and capture its
     * type byte; frame *contents* beyond the type byte are not parsed
     * (not needed for the one canned reply this model sends). */
    int      tx_frame_pos;   /* -1 = idle (waiting for 0xFE); 0 = next byte
                               * is the type byte; >0 = mid-frame */
    uint8_t  tx_frame_type;
    /* The main CPU's output to the front panel (2026-11-22): a frame fe <off> <data> fd with
     * off < 0x20 writes data into the panel's control bytes from off. Byte 1 bit 0 is the
     * POWER LED: set by "fe 01 01 fd" as the radio comes up, cleared by the "fe 01 00 00 00
     * fd" power_state_pwrk_wait_and_bringup sends on the way into standby. Kept so the
     * "power-led" property can say whether the radio is on, as the LED does on the radio. */
    uint8_t  tx_data[32];
    uint8_t  ctl[32];

    /* Real pacing for the virtual front-panel responder's own ack -- 2026-09-10,
     * for-fun/entertainment experiment per the user's own request. See
     * FRONTPANEL_ACK_DELAY_NS's own comment. */
    ptimer_state *frontpanel_ack_timer;

    /* Virtual front panel (2026-09-24): the 32-byte report the RL78 front CPU
     * presents (g_scif3_rx_status_buffer layout, see rza1h_scif3_fp_reset), a queue of frames
     * still to deliver (snapshots, [offset][data...]), and the
     * mouse-as-touchscreen input handler. frontpanel_ack_timer paces the queue. */
    uint8_t  fp[32];
    bool     fp_booted;      /* the full report has been sent */
    uint8_t  fpq[16][34];
    uint8_t  fpq_len[16];
    int      fpq_head, fpq_count;
    bool     fpq_timer_armed;
    QemuInputHandlerState *fp_input;
    int      fp_mouse_x, fp_mouse_y;
    bool     fp_mouse_down, fp_mouse_dirty;
    bool     fp_shift, fp_ctrl;   /* modifier state, for the wheel */
    /* Guest time each key byte and the touch tag were last reported (FP_MIN_REPORT_NS). */
    int64_t  fp_reported_ns[0x14];
    /* fpctl "hold": keys to release after a given time on the guest's clock. */
    struct {
        QEMUTimer *timer;
        int off, bit;
    } fp_hold[FP_HOLD_SLOTS];
    /* Named encoder turns still to deliver, in counts, by report offset (fp_turn_step). */
    int      turn_left[0x20], turn_sent[0x20];
    int64_t  turn_window_ns;
    QEMUTimer *turn_timer;

    /* "raw" (fp-raw=on, see "Raw byte mode" below): the frame on the wire, already escaped,
     * the next byte to send, and the byte-time timer that sends it. raw_tx_esc is the
     * guest-to-panel side's pending FF. */
    bool     raw;
    uint8_t  raw_buf[2 + 2 * 34];
    int      raw_len, raw_pos;
    QEMUTimer *raw_timer;
    bool     raw_tx_esc;
};

/* Fixed literal-pool addresses (not the buffers themselves -- each holds
 * a per-boot dynamically-placed *pointer value*, read live) that
 * body.bin's own SCIF3 driver uses. Confirmed live via GDB against a
 * v1.42 boot; see this file's own comment and README-history.md's
 * 2026-09-09 section for the full derivation. Only used by the virtual
 * front-panel responder below (channel 3). These are 1.42's; the responder uses the running
 * release's own, from fw_profile.c. */
#define SCIF3_FRAME_BUF_PTR_ADDR 0x20037584 /* -> RX frame assembly buffer;
                                              * byte 0 is the dispatched
                                              * frame's "type" */
#define SCIF3_DESC_PTR_ADDR      0x2003758c /* -> shared TX/RX descriptor;
                                              * byte 0 is the RX byte count
                                              * scif3_frame_rx_statemachine
                                              * itself maintains */
#define SCIF3_STATUS_PTR_ADDR    0x20037588 /* -> shared driver status
                                              * flags; bit 0 is the RX
                                              * "frame in progress" flag */

/* Virtual front-panel responder -- see this file's own
 * comment for the full derivation of why this precomputes state directly
 * in guest RAM instead of feeding a reply through frdr one byte at a
 * time. Called once a complete outbound frame is seen on the TX side.
 *
 * Two shapes, both ending with the caller delivering one real terminator
 * byte (0xFD) through the normal FRDR/RXI path -- see ic7300_frontpanel_tx()
 * below:
 *   - type 0xF0 (the boot-time identify request): a bare ACK, no payload
 *     -- matches the real 0xFE/0xF0/0xFD frame this model's own TX side
 *     sends for the same request, and is all `scif3_frame_dispatch_by_type`
 *     needs to clear the handshake's busy flag.
 *   - type 0x00-0x1F (an ordinary status/data frame -- the handshake's
 *     own *second* wait loop, reached once the identify ACK above lets it
 *     continue, blocks on one of these next, confirmed live): a 1-byte
 *     dummy-payload echo of the same type. Real front-panel-MCU protocol
 *     fidelity (an actually meaningful reply payload) isn't needed, only
 *     enough real structure for scif3_frame_dispatch_by_type's own length
 *     check to accept it and set its "real frame received" status bit. */
/* Real pacing for the virtual front-panel ack (2026-09-10) -- added for fun/entertainment, per
 * the user's own request, to see what effect it has on the earlier hotblocks heat-map's SCIF3
 * cluster. Exactly the same idiom and the same honest caveat as DSP_ACK_DELAY_NS in
 * dsp.c: no real IC501 datasheet round-trip-time exists to derive this from (this is a
 * virtual responder, not a modeled physical RL78), so this is a deliberately arbitrary
 * placeholder, not a datasheet-derived value. Deliberately a full order of magnitude above
 * DSP_ACK_DELAY_NS (50us) -- 1ms is a round, easily-reasoned stand-in for "an embedded 8/16-bit
 * MCU's own interrupt-latency-plus-one-scheduler-tick" turnaround, not a tuned/measured value.
 * First tried at 200us (2026-09-10): live-verified harmless to real boot behavior (identical
 * trap/r0/timing, 3/3 unplugged trials) but the effect on a *profiled* capture was itself
 * confounded by the profiling plugin's own overhead (see README-history.md's newest section) --
 * raised here per the user's own follow-up request, to separate this value more clearly from
 * DSP_ACK_DELAY_NS. Even if this exceeds the identify handshake's own loop-2 timeout margin (12
 * ticks -- see scif3_frontpanel_identify_handshake's own decompile in README-history.md), that's
 * confirmed harmless: loop 2's own timeout fallback just returns without further action, and
 * scif3_frontpanel_init_and_latch_version's version-latch copy is unconditional either way (see
 * this file's own front-panel-responder comment and README.md's heat-map Status section). */
#define FRONTPANEL_ACK_DELAY_NS 1000000

/* The shortest time a key or the touch report stays as reported before the next change to the
 * same byte goes out (2026-11-22). The firmware doesn't take events from this report: it polls
 * it, once per main-loop pass, and a touch is a level it samples (front-panel-report.md, "Touch").
 * A press and its release that reach it a millisecond apart fall between two polls and never
 * happened. Host-side minimums (webpanel's 150 ms taps) don't prevent that: whenever the guest
 * runs behind the host -- paused, or a slow -icount timeline -- frames queued 150 ms apart on the
 * host's clock still go out FRONTPANEL_ACK_DELAY_NS apart on the guest's. A real panel can't do
 * that either, since its MCU scans the switches and the touch controller periodically, so this
 * holds each report on the guest's clock. 100 ms: about the shortest finger tap, and a few
 * main-loop passes of the UI; not a measured RL78 scan period. */
#define FP_MIN_REPORT_NS 100000000

/* (rza1h_scif3_frontpanel_ack, the original one-frame precompute, was folded into
 * rza1h_scif3_deliver_frame below on 2026-09-24.) */

/* Deliver one complete inbound frame, [type/offset][data...], to the firmware: precompute what
 * scif3_frame_rx_statemachine would hold after 0xFE and those bytes (frame buffer, byte count =
 * 1 + len, "escape pending" bit clear) and deliver only the 0xFD terminator through the real
 * FRDR/RXI path -- the technique rza1h_scif3_frontpanel_ack pioneered (see its comment). The
 * state machine accepts up to 33 bytes after 0xFE, i.e. offset + 32 data bytes. */
static void rza1h_scif3_deliver_frame(IC7300FrontPanelState *s, const uint8_t *f, int len)
{
    AddressSpace *as = s->as;
    /* the 1.42 addresses above, as the running release has them (fw_profile.c) */
    const IC7300FwProfile *fw = ic7300_fw_profile(as, NULL);
    uint32_t frame_buf, desc, status_addr;
    uint8_t byte, status;

    address_space_read(as, fw->scif3_frame_buf_ptr, MEMTXATTRS_UNSPECIFIED, &frame_buf, 4);
    address_space_read(as, fw->scif3_desc_ptr, MEMTXATTRS_UNSPECIFIED, &desc, 4);
    address_space_read(as, fw->scif3_status_ptr, MEMTXATTRS_UNSPECIFIED, &status_addr, 4);
    address_space_write(as, frame_buf, MEMTXATTRS_UNSPECIFIED, f, len);
    byte = len + 1;
    address_space_write(as, desc, MEMTXATTRS_UNSPECIFIED, &byte, 1);
    address_space_read(as, status_addr, MEMTXATTRS_UNSPECIFIED, &status, 1);
    status &= 0xFE;
    address_space_write(as, status_addr, MEMTXATTRS_UNSPECIFIED, &status, 1);

    rza1h_scif_rx_push(s->scif, 0xFD);
}

/*
 * Raw byte mode (fp-raw=on, 2026-12-26). OpenHamShack puts its own code on the 7300 and that
 * code owns SCIF3, so none of stock's driver RAM exists for rza1h_scif3_deliver_frame to fill
 * in: a guest like that saw only the stray 0xFD terminators. With "raw" set the panel sends
 * each frame as a real one would, FE <offset> <data...> FD, every byte through the SCIF's
 * ordinary receive path (rza1h_scif_rx_wire: RIE-gated, as a chardev byte is) one SCIF3 byte
 * time apart at whatever SMR/BRR the guest has set, and it never reads or writes guest RAM.
 * What it sends, and when, is otherwise unchanged: the same queue, the same coalescing and
 * FP_MIN_REPORT_NS holds, the same replies to the guest's frames (ic7300_frontpanel_tx), so
 * a guest sees exactly the frames stock's state machine was handed. Off by default; stock
 * firmware can't take it (its ISR keeps only the last byte of whatever FRDR holds, the race
 * this file's header describes), which is why the shortcut exists at all.
 *
 * The 0xFF escape, from v1.42's own code (body.bin disassembly, 26 Dec 2026):
 *   - receive, scif3_frame_rx_statemachine 0x20036c68: FF inside a frame sets "escape
 *     pending" (status bit 0); the next byte must be 0x0D..0x0F (`sub r6, r4, #13; cmp r6, #3`)
 *     and is stored as byte + 0xF0 (`add r2, r4, #240`); any other byte after FF, a second FF,
 *     or an FD while the escape is pending, drops the frame. So FD, FE and FF in a frame
 *     travel as FF 0D, FF 0E and FF 0F, and those three values are the only ones it can carry.
 *   - transmit, the TX byte step at 0x20036e34: a frame byte >= 0xFD goes out as FF and then
 *     byte & 0x0F, the same rule from the other side.
 * notes/front-panel-report.md said "next byte - 0x10" until this change; the IC-9700 session
 * found the same misreading the hard way on its front unit (machines/ic9700/notes/
 * front-panel.md: front_cpu.py's b - 0x10 never arrived) and decoded the same FF 0D..0F rule
 * from its firmware (12-front-usb-io.md 2.1). Values 0xFD..0xFF are common in the report:
 * 0x13 is 0xFF with no finger down, and the dial counter and pots pass through them.
 *
 * Pacing: a byte lands in FRDR one byte time after the previous one, and not before the guest
 * has read the previous one and has RE on: this SCIF's FIFO is one byte deep, so a byte sent
 * into a full one would overwrite (a real line would overrun). Each wait retries a byte time
 * later. Frames still go out FRONTPANEL_ACK_DELAY_NS apart at most, as before; the queue timer
 * waits for the frame on the wire to finish rather than for the terminator to be read.
 */
static void ic7300_fp_raw_byte(void *opaque)
{
    IC7300FrontPanelState *s = opaque;
    int64_t now = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);
    int64_t byte_ns = rza1h_scif_byte_time_ns(s->scif);

    if (s->raw_pos >= s->raw_len) {
        return;
    }
    if (rza1h_scif_rx_ready(s->scif)) {
        rza1h_scif_rx_wire(s->scif, s->raw_buf[s->raw_pos++]);
    }
    if (s->raw_pos < s->raw_len) {
        timer_mod_ns(s->raw_timer, now + byte_ns);
    } else {
        rza1h_debug("scif3fp", "raw: frame of %d bytes on the wire", s->raw_len);
    }
}

static void ic7300_fp_raw_frame(IC7300FrontPanelState *s, const uint8_t *f, int len)
{
    int n = 0;

    s->raw_buf[n++] = 0xFE;
    for (int i = 0; i < len; i++) {
        if (f[i] >= 0xFD) {
            s->raw_buf[n++] = 0xFF;
            s->raw_buf[n++] = f[i] & 0x0F;
        } else {
            s->raw_buf[n++] = f[i];
        }
    }
    s->raw_buf[n++] = 0xFD;
    s->raw_len = n;
    s->raw_pos = 0;
    /* the first byte arrives a byte time from now, as if it had just started on the line */
    timer_mod_ns(s->raw_timer, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) +
                               rza1h_scif_byte_time_ns(s->scif));
}

/* in_cb: called from the timer's own callback, which ptimer already runs inside a transaction
 * (a nested ptimer_transaction_begin asserts -- the crash a fast mouse-wheel burst hit). */
static void rza1h_scif3_fp_arm_ns(IC7300FrontPanelState *s, bool in_cb, int64_t ns)
{
    if (s->fpq_timer_armed) {
        return;
    }
    s->fpq_timer_armed = true;
    if (!in_cb) {
        ptimer_transaction_begin(s->frontpanel_ack_timer);
    }
    ptimer_set_count(s->frontpanel_ack_timer, MAX(ns, 1));
    ptimer_run(s->frontpanel_ack_timer, 1);
    if (!in_cb) {
        ptimer_transaction_commit(s->frontpanel_ack_timer);
    }
}

static void rza1h_scif3_fp_arm_cb(IC7300FrontPanelState *s, bool in_cb)
{
    rza1h_scif3_fp_arm_ns(s, in_cb, FRONTPANEL_ACK_DELAY_NS);
}

static void rza1h_scif3_fp_arm(IC7300FrontPanelState *s)
{
    rza1h_scif3_fp_arm_cb(s, false);
}

/* Queue a frame: 0xF0 (identify reply) when off == 0xF0, else [off][fp[off..off+n-1]] as they
 * are now. Touch, dial, knob and pot frames (off >= 0x13) carry absolute values, so one still
 * waiting for the same offset is replaced rather than queued again -- drags and fast wheel
 * spins coalesce instead of overflowing the queue. Key frames (0x0d-0x11) always queue, so a
 * press and its release both reach the firmware.
 *
 * Only the newest queued frame is replaced (2026-11-22). Replacing any waiting frame for the
 * offset reordered taps whenever the firmware fell behind the queue: with the guest paused,
 * "touch A, release, touch B, release" reached it as "touch B, release" -- tap A was lost
 * and B's release merged into A's, ahead of B -- and on a busy host (-icount off, UI ticks
 * 10-50/s) the MODE popup's tiles looked dead. A touch and its release are different
 * lengths (5 and 1 bytes), so a drag's moves still coalesce, but never across a release. */
static void rza1h_scif3_fp_queue(IC7300FrontPanelState *s, int off, int n)
{
    uint8_t f[34];
    int len = 1;

    f[0] = off;
    if (off != 0xF0) {
        n = MIN(n, 32 - off);
        memcpy(f + 1, s->fp + off, n);
        len += n;
    }
    if (off >= 0x13 && off < 0x20 && s->fpq_count) {
        int k = (s->fpq_head + s->fpq_count - 1) % 16;
        if (s->fpq[k][0] == off && s->fpq_len[k] == len) {
            memcpy(s->fpq[k], f, len);
            return;
        }
    }
    if (s->fpq_count == 16) {
        rza1h_debug("scif", "scif3: front-panel queue full, dropping frame at %#x", off);
        return;
    }
    memcpy(s->fpq[(s->fpq_head + s->fpq_count) % 16], f, len);
    s->fpq_len[(s->fpq_head + s->fpq_count) % 16] = len;
    s->fpq_count++;
    rza1h_scif3_fp_arm(s);
}

/* The queue's pacing timer (FRONTPANEL_ACK_DELAY_NS between frames): deliver the next frame
 * once the firmware has taken the previous terminator byte. */
static void rza1h_scif3_frontpanel_ack_timer_fire(void *opaque)
{
    IC7300FrontPanelState *s = IC7300_FRONTPANEL(opaque);
    int k = s->fpq_head;

    s->fpq_timer_armed = false;
    if (!s->fpq_count) {
        return;
    }
    if (s->raw ? s->raw_pos < s->raw_len : rza1h_scif_rx_pending(s->scif)) {
        rza1h_scif3_fp_arm_cb(s, true);
        return;
    }
    if (s->fpq[k][0] >= 0x0d && s->fpq[k][0] <= 0x13) {
        int64_t now = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);
        int64_t due = s->fp_reported_ns[s->fpq[k][0]] + FP_MIN_REPORT_NS;

        if (now < due) {
            rza1h_scif3_fp_arm_ns(s, true, due - now);
            return;
        }
        s->fp_reported_ns[s->fpq[k][0]] = now;
    }
    rza1h_debug("scif3fp", "deliver frame at %#x, %d data bytes", s->fpq[k][0],
                s->fpq_len[k] - 1);
    if (s->raw) {
        ic7300_fp_raw_frame(s, s->fpq[k], s->fpq_len[k]);
    } else {
        rza1h_scif3_deliver_frame(s, s->fpq[k], s->fpq_len[k]);
    }
    s->fpq_head = (s->fpq_head + 1) % 16;
    s->fpq_count--;
    if (s->fpq_count) {
        rza1h_scif3_fp_arm_cb(s, true);
    }
}

/* Power-on report: version text, no touch, knobs at rest, pots from env. Layout (field map
 * from body.bin, notes in machines/ic7300/README.md "front panel"): 0x01-0x0c version ASCII (1-3
 * shown as d.dd), 0x0d-0x11 key bits, 0x13 touch tag (0 = touching), 0x14/0x16 touch X/Y BE16
 * pixels, 0x18 main dial BE16 counter, 0x1b/0x1c TWIN PBT counters, 0x1d MULTI counter,
 * 0x1e AF pot, 0x1f RF/SQL pot. */
static void rza1h_scif3_fp_reset(IC7300FrontPanelState *s)
{
    const char *ver = getenv("RZA1H_FP_VERSION");
    const char *e;

    memset(s->fp, 0, sizeof(s->fp));
    memset(s->fp + 1, ' ', 12);
    ver = ver ? ver : "100";
    memcpy(s->fp + 1, ver, MIN(strlen(ver), 12));
    s->fp[0x13] = 0xFF;
    s->fp[0x1e] = (e = getenv("RZA1H_FP_AF")) ? strtol(e, NULL, 0) : 0x80;
    s->fp[0x1f] = (e = getenv("RZA1H_FP_RFSQL")) ? strtol(e, NULL, 0) : 0x60;
    s->fp_booted = false;
    s->fpq_head = s->fpq_count = 0;
    for (int i = 0; i < ARRAY_SIZE(s->fp_reported_ns); i++) {
        s->fp_reported_ns[i] = -FP_MIN_REPORT_NS;
    }
    s->fpq_timer_armed = false;
}

/* A held key's time is up: clear its bit, which queues the release frame. The slots share
 * this callback; an occupied slot whose timer is no longer pending is one that has fired. */
static void rza1h_scif3_fp_hold_expire(void *opaque)
{
    IC7300FrontPanelState *s = opaque;

    for (int i = 0; i < FP_HOLD_SLOTS; i++) {
        if (s->fp_hold[i].off >= 0 && !timer_pending(s->fp_hold[i].timer)) {
            s->fp[s->fp_hold[i].off] &= ~(1 << s->fp_hold[i].bit);
            rza1h_scif3_fp_queue(s, s->fp_hold[i].off, 1);
            s->fp_hold[i].off = -1;
        }
    }
}

/* The byte-level verbs of the control socket (hw/parts/fpctl.c hands them over through
 * ic7300_fpctl.c's "extra" hook): get | w OFF HEX | bit OFF BIT 0/1 | hold OFF BIT MS |
 * add8 OFF N | add16 OFF N | touch X Y | release. OFF is hex, N, MS and X/Y decimal. They
 * act on the report directly, so they reach anything in it, named or not; tools/fp.py,
 * webpanel.py and many tools speak them, which is why their syntax and replies have not
 * changed since the socket was this file's own. Returns NULL for a verb that isn't one.
 *
 * "hold" (2026-11-22) sets a key bit now and clears it MS milliseconds later on the guest's
 * virtual clock, replying at once (the client polls "get" to see the release). A client that
 * slept between "bit 1" and "bit 0" timed the press on the host's clock instead, and under
 * -icount the guest runs several times slower than that: with shift=1 a 3 s sleep was under the
 * firmware's 1 s long-press threshold, so M.SCOPE held for the SPECTRUM SCOPE screen only ever
 * toggled the mini scope. Holding on the guest's clock makes a press the length it says on any
 * -icount setting. */
char *ic7300_frontpanel_command(DeviceState *dev, int argc, char **argv)
{
    IC7300FrontPanelState *s = IC7300_FRONTPANEL(dev);
    char reply[80] = "ok";

    if (!argc) {
        return NULL;
    }
    if (!strcmp(argv[0], "get")) {
        int n = snprintf(reply, sizeof(reply), "ok ");
        for (int i = 0; i < 32; i++) {
            n += snprintf(reply + n, sizeof(reply) - n, "%02x", s->fp[i]);
        }
    } else if (!strcmp(argv[0], "w") && argc == 3) {
        int off = strtol(argv[1], NULL, 16), n = strlen(argv[2]) / 2;
        if (off < 0 || off + n > 32 || !n) {
            snprintf(reply, sizeof(reply), "err range");
        } else {
            for (int i = 0; i < n; i++) {
                char h[3] = { argv[2][2 * i], argv[2][2 * i + 1], 0 };
                s->fp[off + i] = strtol(h, NULL, 16);
            }
            rza1h_scif3_fp_queue(s, off, n);
        }
    } else if (!strcmp(argv[0], "bit") && argc == 4) {
        int off = strtol(argv[1], NULL, 16), bit = atoi(argv[2]);
        if (off < 0 || off >= 32 || bit < 0 || bit > 7) {
            snprintf(reply, sizeof(reply), "err range");
        } else {
            s->fp[off] = atoi(argv[3]) ? s->fp[off] | (1 << bit) : s->fp[off] & ~(1 << bit);
            rza1h_scif3_fp_queue(s, off, 1);
        }
    } else if (!strcmp(argv[0], "hold") && argc == 4) {
        int off = strtol(argv[1], NULL, 16), bit = atoi(argv[2]), ms = atoi(argv[3]);
        int slot = -1;

        for (int i = 0; i < FP_HOLD_SLOTS; i++) {
            if (s->fp_hold[i].off == off && s->fp_hold[i].bit == bit) {
                slot = i;           /* the same key again: restart its time */
                break;
            }
            if (s->fp_hold[i].off < 0 && slot < 0) {
                slot = i;
            }
        }
        if (off < 0 || off >= 32 || bit < 0 || bit > 7 || ms <= 0 || ms > 60000) {
            snprintf(reply, sizeof(reply), "err range");
        } else if (slot < 0) {
            snprintf(reply, sizeof(reply), "err busy");
        } else {
            s->fp[off] |= 1 << bit;
            rza1h_scif3_fp_queue(s, off, 1);
            s->fp_hold[slot].off = off;
            s->fp_hold[slot].bit = bit;
            timer_mod(s->fp_hold[slot].timer, qemu_clock_get_ms(QEMU_CLOCK_VIRTUAL) + ms);
        }
    } else if ((!strcmp(argv[0], "add8") || !strcmp(argv[0], "add16")) && argc == 3) {
        int off = strtol(argv[1], NULL, 16), n = atoi(argv[2]);
        bool w16 = argv[0][3] == '1';
        if (off < 0 || off + (w16 ? 2 : 1) > 32) {
            snprintf(reply, sizeof(reply), "err range");
        } else if (w16) {
            uint16_t v = (s->fp[off] << 8 | s->fp[off + 1]) + n;
            s->fp[off] = v >> 8;
            s->fp[off + 1] = v;
            rza1h_scif3_fp_queue(s, off, 2);
        } else {
            s->fp[off] += n;
            rza1h_scif3_fp_queue(s, off, 1);
        }
    } else if (!strcmp(argv[0], "touch") && argc == 3) {
        ic7300_frontpanel_touch(dev, atoi(argv[1]), atoi(argv[2]), true);
    } else if (!strcmp(argv[0], "release")) {
        ic7300_frontpanel_touch(dev, 0, 0, false);
    } else {
        return NULL;
    }
    rza1h_debug("scif3fp", "fpctl: %s -> %s", argv[0], reply);
    return g_strdup(reply);
}

/* The named controls (ic7300_fpctl.c). A key is its report bit; the report carries levels, so
 * down and up are just the bit, and FP_MIN_REPORT_NS keeps even a 1 ms press long enough for
 * the firmware's poll to see. */
void ic7300_frontpanel_key(DeviceState *dev, int off, int bit, bool down)
{
    IC7300FrontPanelState *s = IC7300_FRONTPANEL(dev);

    s->fp[off] = down ? s->fp[off] | (1 << bit) : s->fp[off] & ~(1 << bit);
    rza1h_scif3_fp_queue(s, off, 1);
}

void ic7300_frontpanel_touch(DeviceState *dev, int x, int y, bool down)
{
    IC7300FrontPanelState *s = IC7300_FRONTPANEL(dev);

    if (down) {
        x = MIN(MAX(x, 0), 479);
        y = MIN(MAX(y, 0), 271);
        s->fp[0x13] = 0;
        s->fp[0x14] = x >> 8; s->fp[0x15] = x;
        s->fp[0x16] = y >> 8; s->fp[0x17] = y;
        rza1h_scif3_fp_queue(s, 0x13, 5);
    } else {
        s->fp[0x13] = 0xFF;
        rza1h_scif3_fp_queue(s, 0x13, 1);
    }
}

void ic7300_frontpanel_pot(DeviceState *dev, int off, int value)
{
    IC7300FrontPanelState *s = IC7300_FRONTPANEL(dev);

    s->fp[off] = MIN(MAX(value, 0), 255);
    rza1h_scif3_fp_queue(s, off, 1);
}

void ic7300_frontpanel_report(DeviceState *dev, uint8_t out[32])
{
    memcpy(out, IC7300_FRONTPANEL(dev)->fp, 32);
}

/*
 * Named encoder turns ("enc", 2026-11-22). The report carries each encoder as a running
 * counter and the firmware takes the difference between two polls, clamped: MAIN DIAL to
 * +-255 a read, TWIN PBT to +-15 (notes/front-panel-report.md). A turn of more than that in
 * one frame loses the rest, and two frames that land between the same two polls add up
 * before the clamp, so no encoder moves by more than its clamp in any FP_TURN_GAP_NS of guest
 * time (100 ms: a few UI passes), and the rest follows in the next window. MULTI's clamp isn't known; 10 a step is what fp.py has always used.
 * Every count arrives this way, so "exact" has nothing more to do on this radio. A small turn
 * that fits in the current window goes out at once, so a client streaming small deltas (the
 * Mac app coalesces 50 ms of them) sees no added latency.
 */
#define FP_TURN_GAP_NS 100000000

static void rza1h_scif3_fp_knob(IC7300FrontPanelState *s, int off, int n);

static int fp_turn_chunk(int off)
{
    return off == 0x18 ? 200 : off == 0x1d ? 10 : 15;
}

/* Send what each encoder still owes, up to its step size per FP_TURN_GAP_NS window. Counts
 * are summed regardless of direction within a window, which errs on the safe side. */
static void fp_turn_step(void *opaque)
{
    IC7300FrontPanelState *s = opaque;
    int64_t now = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);
    bool more = false;

    if (now >= s->turn_window_ns + FP_TURN_GAP_NS) {
        s->turn_window_ns = now;
        memset(s->turn_sent, 0, sizeof(s->turn_sent));
    }
    for (int off = 0x18; off <= 0x1d; off++) {
        int room = fp_turn_chunk(off) - s->turn_sent[off];
        int n = MIN(MAX(s->turn_left[off], -room), room);

        if (n) {
            s->turn_left[off] -= n;
            s->turn_sent[off] += abs(n);
            rza1h_scif3_fp_knob(s, off, n);
        }
        more |= s->turn_left[off] != 0;
    }
    if (more) {
        timer_mod_ns(s->turn_timer, s->turn_window_ns + FP_TURN_GAP_NS);
    }
}

void ic7300_frontpanel_turn(DeviceState *dev, int off, int n)
{
    IC7300FrontPanelState *s = IC7300_FRONTPANEL(dev);

    s->turn_left[off] += n;
    if (!timer_pending(s->turn_timer)) {
        fp_turn_step(s);
    }
}

/* Window input -> front panel (2026-09-24). Mouse: left button down/drag/up = touch/move/
 * release in LCD pixels (console absolute 0..0x7fff scaled to 480x272). Wheel: MAIN DIAL
 * (FP_WHEEL_DIAL counts per notch); with shift MULTI, with ctrl TWIN PBT inner, with
 * ctrl+shift PBT outer. Keyboard: the table below; keys are held while held (so holding =
 * long press), knob keys step once per press. tools/run_gui.py prints the same map -- keep
 * them in sync. RZA1H_FP_NO_MOUSE / RZA1H_FP_NO_KEYS drop the mouse or keyboard part. */
#define FP_WHEEL_DIAL 5

typedef struct FpKey {
    unsigned code;       /* Linux KEY_* */
    int8_t   off, bit;   /* report byte/bit for a push key; bit < 0 = knob step below */
    int16_t  step;       /* knob: signed step (add16 for off 0x18, add8/absolute otherwise) */
} FpKey;

static const FpKey fp_keymap[] = {
    { KEY_T, 0x0d, 0 }, { KEY_U, 0x0d, 1 }, { KEY_V, 0x0d, 2 }, { KEY_M, 0x0d, 3 },
    { KEY_F, 0x0d, 4 }, { KEY_S, 0x0d, 5 }, { KEY_Q, 0x0d, 6 }, { KEY_X, 0x0d, 7 },
    { KEY_P, 0x0e, 0 }, { KEY_N, 0x0e, 1 }, { KEY_B, 0x0e, 2 }, { KEY_R, 0x0e, 3 },
    { KEY_ESC, 0x0e, 4 }, { KEY_O, 0x0e, 5 }, { KEY_K, 0x0e, 6 }, { KEY_D, 0x0e, 7 },
    { KEY_W, 0x0f, 0 }, { KEY_E, 0x0f, 1 }, { KEY_PAGEUP, 0x0f, 2 }, { KEY_PAGEDOWN, 0x0f, 3 },
    { KEY_I, 0x0f, 4 }, { KEY_J, 0x0f, 5 }, { KEY_C, 0x0f, 6 }, { KEY_L, 0x0f, 7 },
    { KEY_ENTER, 0x10, 2 }, { KEY_Z, 0x10, 3 },
    { KEY_F1, 0x11, 5 }, { KEY_F2, 0x11, 4 }, { KEY_F3, 0x11, 3 }, { KEY_F4, 0x11, 2 },
    { KEY_UP, 0x11, 7 }, { KEY_DOWN, 0x11, 6 },
    /* knobs: left/right = main dial -1/+1, +/- = AF, ]/[ = RF/SQL */
    { KEY_LEFT, 0x18, -1, -1 }, { KEY_RIGHT, 0x18, -1, 1 },
    { KEY_EQUAL, 0x1e, -1, 8 }, { KEY_KPPLUS, 0x1e, -1, 8 },
    { KEY_MINUS, 0x1e, -1, -8 }, { KEY_KPMINUS, 0x1e, -1, -8 },
    { KEY_RIGHTBRACE, 0x1f, -1, 8 }, { KEY_LEFTBRACE, 0x1f, -1, -8 },
};

/* Step a knob: 0x18 is the BE16 main-dial counter; 0x1b-0x1d wrapping u8 counters; 0x1e/0x1f
 * absolute pots (clamped 0..255). */
static void rza1h_scif3_fp_knob(IC7300FrontPanelState *s, int off, int n)
{
    if (off == 0x18) {
        uint16_t v = (s->fp[0x18] << 8 | s->fp[0x19]) + n;
        s->fp[0x18] = v >> 8;
        s->fp[0x19] = v;
        rza1h_scif3_fp_queue(s, 0x18, 2);
    } else if (off >= 0x1e) {
        s->fp[off] = MIN(MAX(s->fp[off] + n, 0), 255);
        rza1h_scif3_fp_queue(s, off, 1);
    } else {
        s->fp[off] += n;
        rza1h_scif3_fp_queue(s, off, 1);
    }
}

static void rza1h_scif3_fp_input_event(DeviceState *dev, QemuConsole *src, QemuInputEvent *evt)
{
    IC7300FrontPanelState *s = IC7300_FRONTPANEL(dev);

    if (evt->type == INPUT_EVENT_KIND_ABS) {
        int *v = evt->abs.axis == INPUT_AXIS_X ? &s->fp_mouse_x : &s->fp_mouse_y;
        *v = qemu_input_scale_axis(evt->abs.value, INPUT_EVENT_ABS_MIN, INPUT_EVENT_ABS_MAX,
                                   0, evt->abs.axis == INPUT_AXIS_X ? 479 : 271);
        s->fp_mouse_dirty |= s->fp_mouse_down;
    } else if (evt->type == INPUT_EVENT_KIND_BTN) {
        InputButton b = evt->btn.button;

        if (b == INPUT_BUTTON_LEFT && !getenv("RZA1H_FP_NO_MOUSE")) {
            s->fp_mouse_down = evt->btn.down;
            s->fp_mouse_dirty = true;
        } else if ((b == INPUT_BUTTON_WHEEL_UP || b == INPUT_BUTTON_WHEEL_DOWN) &&
                   evt->btn.down) {
            int dir = b == INPUT_BUTTON_WHEEL_UP ? 1 : -1;
            if (s->fp_ctrl) {
                rza1h_scif3_fp_knob(s, s->fp_shift ? 0x1c : 0x1b, dir);
            } else if (s->fp_shift) {
                rza1h_scif3_fp_knob(s, 0x1d, dir);
            } else {
                rza1h_scif3_fp_knob(s, 0x18, dir * FP_WHEEL_DIAL);
            }
        }
    } else if (evt->type == INPUT_EVENT_KIND_KEY && !getenv("RZA1H_FP_NO_KEYS")) {
        unsigned code = evt->key.key;
        bool down = evt->key.down;

        if (code == KEY_LEFTSHIFT || code == KEY_RIGHTSHIFT) {
            s->fp_shift = down;
            return;
        }
        if (code == KEY_LEFTCTRL || code == KEY_RIGHTCTRL) {
            s->fp_ctrl = down;
            return;
        }
        for (size_t i = 0; i < ARRAY_SIZE(fp_keymap); i++) {
            const FpKey *k = &fp_keymap[i];
            if (k->code != code) {
                continue;
            }
            if (k->bit >= 0) {
                bool on = s->fp[k->off] & (1 << k->bit);
                if (on != down) {   /* ignore autorepeat */
                    s->fp[k->off] ^= 1 << k->bit;
                    rza1h_scif3_fp_queue(s, k->off, 1);
                    rza1h_debug("scif3fp", "key %u %s -> %#x.%d", code, down ? "down" : "up",
                                k->off, k->bit);
                }
            } else if (down) {
                rza1h_scif3_fp_knob(s, k->off, k->step);
            }
            return;
        }
    }
}

static void rza1h_scif3_fp_input_sync(DeviceState *dev)
{
    IC7300FrontPanelState *s = IC7300_FRONTPANEL(dev);

    if (!s->fp_mouse_dirty) {
        return;
    }
    s->fp_mouse_dirty = false;
    if (s->fp_mouse_down) {
        s->fp[0x13] = 0;
        s->fp[0x14] = s->fp_mouse_x >> 8; s->fp[0x15] = s->fp_mouse_x;
        s->fp[0x16] = s->fp_mouse_y >> 8; s->fp[0x17] = s->fp_mouse_y;
        rza1h_scif3_fp_queue(s, 0x13, 5);
    } else {
        s->fp[0x13] = 0xFF;
        rza1h_scif3_fp_queue(s, 0x13, 1);
    }
}

static const QemuInputHandler rza1h_scif3_fp_input_handler = {
    .name  = "IC-7300 front panel",
    .mask  = INPUT_EVENT_MASK_BTN | INPUT_EVENT_MASK_ABS | INPUT_EVENT_MASK_KEY,
    .event = rza1h_scif3_fp_input_event,
    .sync  = rza1h_scif3_fp_input_sync,
};


/* The SCIF peer hook: every byte the CPU writes to SCIF3's FTDR. Tracks byte position within
 * the outbound frame just enough to capture the type byte and recognize the
 * terminator; doesn't otherwise parse frame contents (real 0xFF
 * escape sequences in longer, unrelated frame types could confuse
 * this simple tracking, but the only frame this model ever acts
 * on -- the bare 3-byte 0xF0 identify request -- never contains
 * one, so this is a deliberately narrow, sufficient
 * simplification, not a general frame parser).
 *
 * Only 0xF0 (not 0xF1) is ever ACKed -- found needing this
 * restriction the hard way, live: `scif3_frame_dispatch_by_type`'s
 * own 0xF0 ACK sets status bits 0x60, and bit 0x40 of that same
 * byte is exactly what `scif3_driver_pump_tick` reads as "send a
 * 0xF1 keepalive ping" -- with no real serial timing to pace it,
 * ACKing that resulting 0xF1 the same way re-set bit 0x40 right
 * back, producing a genuine, self-sustaining fe/f1/fd ping-pong
 * that never stopped on its own (confirmed: 65k+ frames in the
 * first 12 real seconds alone). On real hardware this ping is
 * presumably paced by something real (an actual timer, or a
 * front panel that doesn't reply instantly) this project hasn't
 * needed to find yet -- simply never ACKing 0xF1 sidesteps the
 * whole question without needing to model that pacing: pump_tick
 * clears bit 0x40 itself before sending, so with nothing setting
 * it again, the ping fires exactly once and the driver settles. */
static void ic7300_frontpanel_tx(Object *peer, uint8_t byte)
{
    IC7300FrontPanelState *s = IC7300_FRONTPANEL(peer);

    /* In raw mode the guest is not stock firmware and may send anything, so undo the FF
     * escape (see "Raw byte mode") before tracking the frame: stock only ever escapes bytes
     * >= 0xFD, which its identify and LED frames never contain, so the stock path below
     * was left as it was rather than risk the boot it is pinned to. */
    if (s->raw) {
        if (s->raw_tx_esc) {
            s->raw_tx_esc = false;
            if (byte == 0xFE) {
                s->tx_frame_pos = 0;    /* a new frame starts; the broken one is lost */
                return;
            }
            if (byte < 0x0D || byte > 0x0F) {
                s->tx_frame_pos = -1;   /* as stock's receiver: any other escape drops it */
                return;
            }
            byte += 0xF0;
            if (s->tx_frame_pos == 0) {
                s->tx_frame_type = byte;
                s->tx_frame_pos = 1;
            } else if (s->tx_frame_pos >= 1 && s->tx_frame_pos <= sizeof(s->tx_data)) {
                s->tx_data[s->tx_frame_pos++ - 1] = byte;
            }
            return;
        }
        if (byte == 0xFF && s->tx_frame_pos >= 0) {
            s->raw_tx_esc = true;
            return;
        }
    }

    if (byte == 0xFE) {
        s->tx_frame_pos = 0;
    } else if (s->tx_frame_pos == 0) {
        s->tx_frame_type = byte;
        s->tx_frame_pos = 1;
    } else if (s->tx_frame_pos >= 1) {
        if (byte != 0xFD && s->tx_frame_pos <= sizeof(s->tx_data)) {
            s->tx_data[s->tx_frame_pos++ - 1] = byte;
        } else if (byte == 0xFD && s->tx_frame_type < sizeof(s->ctl)) {
            int n = MIN(s->tx_frame_pos - 1, (int)sizeof(s->ctl) - s->tx_frame_type);

            memcpy(&s->ctl[s->tx_frame_type], s->tx_data, n);
            rza1h_debug("fpled", "control bytes %02x+%d, POWER LED %s", s->tx_frame_type, n,
                        s->ctl[1] & 1 ? "on" : "off");
        }
        if (byte == 0xFD) {
            if (s->tx_frame_type == 0xF0 || s->tx_frame_type < 0x20) {
                rza1h_debug("scif",
                    "scif3: front-panel responder: canned "
                    "ACK for outbound type %#x (delayed %uns, "
                    "for-fun experiment -- see FRONTPANEL_ACK_"
                    "DELAY_NS's own comment)",
                    s->tx_frame_type,
                    (unsigned)FRONTPANEL_ACK_DELAY_NS);
                /* 2026-09-24: through the front-panel queue. The first data
                 * frame gets the full power-on report (that's what latches the
                 * version and ends the no-touch/zero state); later ones get a
                 * 1-byte echo of the model's own byte, not a 0 (a 0 at 0x13
                 * reads as a touch, at 0x1e as AF = 0). */
                if (s->tx_frame_type == 0xF0) {
                    rza1h_scif3_fp_queue(s, 0xF0, 0);
                } else if (!s->fp_booted) {
                    s->fp_booted = true;
                    rza1h_scif3_fp_queue(s, 0, 32);
                } else {
                    rza1h_scif3_fp_queue(s, s->tx_frame_type, 1);
                }
            }
            s->tx_frame_pos = -1;
        }
    }
}

static void ic7300_frontpanel_reset(DeviceState *dev)
{
    IC7300FrontPanelState *s = IC7300_FRONTPANEL(dev);

    s->tx_frame_pos = -1;
    s->tx_frame_type = 0;
    memset(s->ctl, 0, sizeof(s->ctl));
    ptimer_transaction_begin(s->frontpanel_ack_timer);
    ptimer_stop(s->frontpanel_ack_timer);
    ptimer_transaction_commit(s->frontpanel_ack_timer);
    for (int i = 0; i < FP_HOLD_SLOTS; i++) {
        timer_del(s->fp_hold[i].timer);
        s->fp_hold[i].off = -1;
    }
    timer_del(s->turn_timer);
    timer_del(s->raw_timer);
    s->raw_len = s->raw_pos = 0;
    s->raw_tx_esc = false;
    memset(s->turn_left, 0, sizeof(s->turn_left));
    memset(s->turn_sent, 0, sizeof(s->turn_sent));
    s->turn_window_ns = INT64_MIN / 2;
    rza1h_scif3_fp_reset(s);
}

static void ic7300_frontpanel_realize(DeviceState *dev, Error **errp)
{
    IC7300FrontPanelState *s = IC7300_FRONTPANEL(dev);

    s->as = rza1h_bus_as(s->memory, &s->memory_as, "ic7300-frontpanel");
    s->frontpanel_ack_timer = ptimer_init(rza1h_scif3_frontpanel_ack_timer_fire, s,
                                          PTIMER_POLICY_NO_IMMEDIATE_TRIGGER |
                                          PTIMER_POLICY_NO_IMMEDIATE_RELOAD);
    ptimer_transaction_begin(s->frontpanel_ack_timer);
    ptimer_set_freq(s->frontpanel_ack_timer, 1000000000);
    ptimer_transaction_commit(s->frontpanel_ack_timer);

    for (int i = 0; i < FP_HOLD_SLOTS; i++) {
        s->fp_hold[i].timer = timer_new_ms(QEMU_CLOCK_VIRTUAL, rza1h_scif3_fp_hold_expire, s);
        s->fp_hold[i].off = -1;
    }
    s->turn_timer = timer_new_ns(QEMU_CLOCK_VIRTUAL, fp_turn_step, s);
    s->raw_timer = timer_new_ns(QEMU_CLOCK_VIRTUAL, ic7300_fp_raw_byte, s);
    s->fp_input = qemu_input_handler_register(dev, &rza1h_scif3_fp_input_handler);
    qemu_input_handler_activate(s->fp_input);
}

static bool ic7300_frontpanel_get_power_led(Object *obj, Error **errp)
{
    return IC7300_FRONTPANEL(obj)->ctl[1] & 1;
}

static const Property ic7300_frontpanel_properties[] = {
    DEFINE_PROP_LINK("scif", IC7300FrontPanelState, scif, TYPE_DEVICE, DeviceState *),
    DEFINE_PROP_LINK("memory", IC7300FrontPanelState, memory, TYPE_MEMORY_REGION,
                     MemoryRegion *),
    /* the machine's fp-raw, see "Raw byte mode" */
    DEFINE_PROP_BOOL("raw", IC7300FrontPanelState, raw, false),
};

static void ic7300_frontpanel_class_init(ObjectClass *oc, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(oc);
    RZA1HScifPeerClass *pc = RZA1H_SCIF_PEER_CLASS(oc);

    dc->realize = ic7300_frontpanel_realize;
    device_class_set_legacy_reset(dc, ic7300_frontpanel_reset);
    device_class_set_props(dc, ic7300_frontpanel_properties);
    pc->tx = ic7300_frontpanel_tx;
    object_class_property_add_bool(oc, "power-led", ic7300_frontpanel_get_power_led, NULL);
    object_class_property_set_description(oc, "power-led",
                                          "The POWER LED, as the main CPU last set it");
}

static const TypeInfo ic7300_frontpanel_info = {
    .name          = TYPE_IC7300_FRONTPANEL,
    .parent        = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(IC7300FrontPanelState),
    .class_init    = ic7300_frontpanel_class_init,
    .interfaces    = (const InterfaceInfo[]) {
        { TYPE_RZA1H_SCIF_PEER },
        { }
    },
};

static void ic7300_frontpanel_register_types(void)
{
    type_register_static(&ic7300_frontpanel_info);
}

type_init(ic7300_frontpanel_register_types)
