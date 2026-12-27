/*
 * RZ/A1H DMAC (Direct Memory Access Controller) -- channel 0 real transfer +
 * real IRQ. Every other register/channel in this device's window keeps this
 * project's usual plain-storage fallback (`regs[]` passthrough, same
 * approach as mtu2.c's untouched channels) -- nothing traced needs more.
 *
 * Why channel 0, and the derivation behind every constant below: qemu-
 * machine/README.md's Status section and README-history.md's newest
 * section, 2026-09-09. Short version: right after mtu2.c's channel 3
 * unblocks `cold_boot_hw_init`'s first task-readiness wait, the very next
 * call in the same init chain (`FUN_200b5be0(); FUN_200b5ea4();`) hits a
 * second busy-wait -- gated on GIC ID 41, confirmed (the same "ICDISRn
 * register-index*32+bit" SVD formula used throughout this project,
 * register index 1, bit 9) to be `DMAINT0`, DMA controller channel 0's
 * completion interrupt.
 *
 * Register offsets confirmed against rza1.svd's own DMAC
 * peripheral block (base 0xE8200000, matching RZA1H_DMAC_BASE): `N0SA_0`
 * (source address) = 0x00, `N0DA_0` (dest address) = 0x04, `N0TB_0`
 * (transfer byte count) = 0x08, `CHSTAT_0` = 0x24, `CHCTRL_0` = 0x28,
 * `CHCFG_0` = 0x2c, `CHITVL_0` = 0x30, `CHEXT_0` = 0x34, `DCTRL_0_7`
 * (shared, channels 0-7) = 0x300 -- all cross-checked directly against a
 * real natural boot's own writes (`FUN_200b5be0`/`FUN_200b5dc0`, full
 * disassembly trace in README-history.md): `CHCTRL_0` gets `|= 0x62`
 * (channel enable, real firmware bits, not interpreted further here) and
 * `CHCFG_0` gets a real, firmware-chosen configuration word (0x00222160,
 * likewise stored but not interpreted); the transfer itself is armed by
 * writing `N0SA_0`/`N0DA_0`/`N0TB_0` in that exact order, confirmed via
 * live register reads to be a real RAM buffer -> a GPIO-region destination
 * address, not guessed.
 *
 * GIC ID 41 confirmed live to be edge-triggered (`GICD_ICFGR2` bits
 * 18-19), unlike MTU2's level-triggered `TGI3A` -- so this device uses
 * `ostm.c`'s simpler `qemu_irq_pulse()` pattern, not `mtu2.c`'s
 * raise-and-hold one. Checked live before assuming this, per this
 * project's own established discipline (see `mtu2.c`'s own comment for
 * why that discipline exists).
 *
 * Simplification, deliberate (same philosophy as `ostm.c`/`mtu2.c`'s own
 * file comments -- not a faithful DMAC, just real enough for what this
 * boot path's own ISR needs): the real transfer is performed synchronously
 * via `address_space_read()`/`address_space_write()` (the same real-
 * firmware-pointer-values approach `scif.c`'s virtual front-panel
 * responder already established) as soon as `N0TB_0` -- the last of the
 * three "arm" registers this firmware always writes, confirmed via the
 * live disassembly order -- is written, with the completion IRQ fired
 * from a short one-shot delay rather than instantly: real DMA is
 * asynchronous, and nothing traced needs the transfer to take any
 * particular real time, just to not complete synchronously from inside
 * the triggering write itself. `CHCTRL_0`/`CHCFG_0`/`CHITVL_0`/`CHEXT_0`/
 * `CHSTAT_0`/`DCTRL_0_7` and every channel but 0 are plain stored/
 * read-back state, not interpreted -- nothing traced reads them back in a
 * way that depends on real bit-level DMAC semantics (in particular,
 * `CHSTAT_0`'s real transfer-end/error bits are not modeled -- the ISR
 * this project traced, `FUN_200b5b90`, doesn't consult them either, only
 * this project's own busy-wait flag).
 *
 * FIXED, 2026-09-09 -- a real `-icount` bug, not a value tuning issue: this
 * device originally used a raw `QEMUTimer` (`timer_new_ns`/`timer_mod`
 * against `QEMU_CLOCK_VIRTUAL`) for the completion delay below, unlike
 * `ostm.c`/`mtu2.c`'s `ptimer`-based devices. Confirmed live (a longer
 * boot trial once the job-ring-overflow fix was in, see machines/ic7300/
 * README-history.md's newest sections) that this specific busy-wait
 * (`FUN_200b5ea4`, this device's own real completion IRQ target) genuinely
 * stalls forever under `-icount shift=auto` -- the guest CPU spinning at
 * ~91% real host CPU the whole time (confirmed via `ps`, not idle/WFE),
 * meaning the raw `QEMUTimer`'s callback never fired even though the guest
 * kept executing plenty of real instructions in its own busy-wait. `ostm.c`/
 * `mtu2.c`'s `ptimer`-based devices don't have this problem (confirmed --
 * OSTM's own real GIC IRQ is what the whole ring-overflow fix depends on
 * and demonstrably keeps working under icount). Ported to `ptimer` the same
 * way, as a one-shot delay line (a fixed 1GHz internal tick rate so the
 * limit value is directly the delay in nanoseconds -- `ptimer_run(timer,
 * 1)`'s own `oneshot` argument handles "fire once per arm", not a policy
 * flag).
 *
 * CORRECTED, 2026-09-10 -- the `ptimer` port above genuinely fixed the
 * "never fires" symptom, but a session that concluded from that fix (plus
 * host-side dmac.c print correlation and one GDB breakpoint at the ISR's
 * own entry) that the whole busy-wait "genuinely completes in under 1ms,
 * 8/8 trials" and filed the remaining mystery as a pure QEMU gdbstub
 * reliability artifact was WRONG -- it never independently checked the
 * actual RAM flag firmware itself reads, only that the device model's own
 * internal chain (arm -> ptimer -> IRQ -> ISR entry) runs fast. A fully
 * GDB-free direct read of that flag (0x203906EE, via QMP's
 * `human-monitor-command` -> `xp`, zero gdbstub involvement at all) on a
 * real natural boot showed it permanently stuck non-zero, confirmed across
 * multiple independent trials -- `FUN_200b5ea4` really does hang forever,
 * and (since it's `cold_boot_hw_init`'s very next call after DMAC and
 * shares the identical control struct) so does its sibling `FUN_200b5f38`,
 * which is never even reached.
 *
 * The real bug: `FUN_200b5dc0` (this firmware's own low-level "arm"
 * routine, shared by all 6 real callers of channel 0) writes `N0TB_0` --
 * the exact write this model treats as "start the completion ptimer" --
 * and only ONE instruction later marks its own struct busy (`strb r0,
 * [r2,#2]`, i.e. sets the very flag `FUN_200b5ea4`/`FUN_200b5f38` poll).
 * With the delay short enough (the original 1000ns, under `-icount`'s own
 * virtual-time pacing), the ptimer callback -- and the guest ISR it
 * triggers, which correctly clears that same flag -- can run to completion
 * in the single-instruction gap between the arm write and the firmware's
 * own busy=1 write. The firmware's delayed busy=1 then silently overwrites
 * an already-correct completion, permanently (the transfer is done, so
 * nothing will ever clear it again). Confirmed directly: raising
 * `DMAC_COMPLETE_DELAY_NS` alone (still 100% GDB-free QMP reads, no
 * breakpoint anywhere near the race) took the flag from permanently stuck
 * at 0x01 to reliably 0x00, 5/5 trials, at both 10ms and 100us -- real DMA
 * can't outrun the CPU's own very next instruction the way a sub-microsecond
 * model can, so this was always a self-inflicted emulation race, not a real
 * hardware race and not a GDB artifact. `DMAC_COMPLETE_DELAY_NS` raised to
 * 100us below (still an arbitrary, not-real-clock-accurate value, same
 * rationale as before -- see the manual-clock-domain research two
 * paragraphs up -- just comfortably clear of this specific race instead of
 * landing right inside its danger zone). With the fix in, boot progresses
 * well past this point for the first time since the `ptimer` port, straight
 * into the already-known `0x200b93fc` job-ring-overflow trap (reproduced
 * 2/2 fresh trials, ~20-45s in) -- see machines/ic7300/README.md's Status
 * section for why that trap's own prior "confirmed clean under -icount"
 * finding needs a fresh look given it was never actually tested together
 * with a genuinely working DMAC channel 0 before now.
 *
 * Channels 1-7 (2026-09-24, fake FPGA, notes/fpga-link.md): the band scope's
 * sweep read uses ch1 (RSPI2 SPDR -> RAM, 475 bytes) and ch2 (a fixed 0x00 ->
 * SPDR, the clocks) together. Unlike ch0 these start on CHCTRL_n.SETEN (bit 0),
 * after N0SA/N0DA/N0TB are set. CHCTRL_n is write-only command bits here
 * (reads 0): the DMA-end ISRs do CHCTRL |= 0x62 by read-modify-write, and a
 * stored SETEN would restart the transfer. Only channels with SPDR2 on one
 * side are performed; any other SETEN on ch1-7 is logged and ignored, which
 * keeps whatever those channels did before (nothing). Transfers run from one
 * ptimer, RSPI2_BYTE_NS per byte after the SETEN, peripheral-bound (fixed
 * destination) channels first, so ch2's writes clock the FPGA's bytes into
 * rspi2.c's RX queue before ch1 reads them. Then DMAINTn (GIC 41+n) pulses.
 * A SETEN while others are pending may bring that shared expiry forward but never
 * pushes it back (2026-11-22): restarting it for the newest channel let the IC-9700's
 * 40000-byte ch6 copy (160 ms here), armed from the DMAINT0 ISR just after the SCIF3
 * frame's ch15 SETEN (main @0x201042ec), hold that 22-byte frame past the firmware's
 * own MTU2 ch4 timeout. The sender gave up, rebuilt the buffer for its next frame
 * and re-armed ch15, so only the second frame of the pair ever reached the unit.
 * Everything pending still completes together, which the RSPI TX/RX pairs rely on.
 *
 * Streaming channels (2026-09-24, SSIF audio link, notes/dsp-protocol.md): a ch1-7 SETEN whose
 * CHCFG has REN (bit 30, one continuation) and SSIF0/1 FIFO data on one side streams,
 * alternating register sets N0/N1 (RSW), one set per DMAC_STREAM_PERIOD (72 frames of the
 * 96 kHz I2S clock = the firmware's 0x240-byte buffers). Each completion sets CHSTAT END
 * (bit 5, unless DEM masks it), TC (bit 6), and SR (bit 7) = the set now selected (1 = N1, i.e. N0 just finished). The firmware
 * polls CHSTAT from its 250 us tick, takes the finished buffer and clears END with CHCTRL CLREND.
 * CHSTAT EN (bit 0) reads 1 while streaming; the pumps redo the whole SSIF bring-up if it
 * doesn't. Software re-arms REN and DEM for each half. DMAINTn is not pulsed when
 * CHCFG DEM (bit 24) masks that completion; DEM then self-clears. One
 * ptimer serves every stream, so it's one expiry per 750 us, not one per word.
 *
 * SDHI channels (2026-09-24, SD card, sdhi.c): a ch1-7 SETEN with SDHI0 on one side waits
 * for sdhi.c's DMA request ("sdhi-dreq", up while a block is buffered or the buffer is
 * free), moves one 512-byte block through SD_BUF0 per request, and at N0TB sets CHSTAT END
 * and pulses DMAINTn (unless DEM). The move is immediate (sdhi.c already delays the block),
 * with no timer of its own: under -icount every extra timer hop while the guest idles in
 * WFE costs a main-loop wake-up, and chained hops stalled SD mounts. */

#include "qemu/osdep.h"
#include "hw/core/irq.h"
#include "hw/core/ptimer.h"
#include "hw/core/qdev.h"
#include "hw/core/sysbus.h"
#include "qapi/error.h"
#include "qemu/main-loop.h"
#include "qemu/module.h"
#include "qemu/timer.h"
#include "qom/object.h"
#include "hw/core/qdev-properties.h"

#include "rz_a1h.h"
#include "rza1h_debug.h"
#include "rza1_bus.h"

OBJECT_DECLARE_SIMPLE_TYPE(RZA1HDmacState, RZA1H_DMAC)

struct RZA1HDmacState {
    SysBusDevice parent_obj;
    MemoryRegion iomem;
    MemoryRegion *memory;       /* the bus transfers go over, see rza1_bus.h */
    AddressSpace memory_as;
    AddressSpace *as;
    qemu_irq irq0;              /* channel 0's DMAINT0, GIC ID 41 */
    ptimer_state *complete_timer;
    qemu_irq irq[RZA1H_DMAC_CHANNELS];  /* ch1..7 -> DMAINT1..7; [0] unused */
    ptimer_state *periph_timer;
    uint16_t periph_pending;     /* channels armed by SETEN, bit n = channel n */
    ptimer_state *stream_timer;
    uint16_t stream_active;      /* streaming channels, bit n = channel n */
    bool stream_running;        /* stream_timer is running */
    uint8_t stream_set[RZA1H_DMAC_CHANNELS];   /* active register set, latched on load */
    uint32_t chstat[RZA1H_DMAC_CHANNELS];      /* ch1-7 CHSTAT (EN, END, SR) */
    uint64_t stream_blocks[RZA1H_DMAC_CHANNELS];
    uint64_t stream_overruns[RZA1H_DMAC_CHANNELS]; /* END still set at the next block */
    uint16_t sdhi_armed;         /* SETEN'd channels with SDHI0 on one side */
    bool sdhi_req;              /* sdhi.c's DMA request line */
    bool in_sdhi_tick;          /* inside rza1h_dmac_sdhi_move (re-entry guard) */
    uint32_t sdhi_done[RZA1H_DMAC_CHANNELS];   /* bytes moved so far */
    bool rspi_rate;             /* property "rspi-rate": pace RSPI transfers by SPBR */

    uint8_t regs[RZA1H_DMAC_SIZE]; /* plain backing store for every offset
                                     * this device doesn't special-case */
};

#define DMAC_N0SA_0  0x00
#define DMAC_N0DA_0  0x04
#define DMAC_N0TB_0  0x08
#define DMAC_CHCFG_0 0x2c
#define DMAC_CHCFG_SAD (1u << 20)  /* source address fixed */
#define DMAC_CHCFG_DAD (1u << 21)  /* destination address fixed */
#define DMAC_CH_STRIDE 0x40
#define DMAC_CHCTRL    0x28
#define DMAC_CHCTRL_SETEN 1u
/* ch1+ transfers are paced by their peripheral; the only one modelled is RSPI2 at
 * ~2 Mbit/s (see rspi2.c). */
#define DMAC_PERIPH_BYTE_NS 4000
#define DMAC_N1SA 0x0c
#define DMAC_N1DA 0x10
#define DMAC_N1TB 0x14
#define DMAC_CHSTAT 0x24
/* CHSTAT_n: bit 5 is END and bit 6 TC in the RZ/A1H manual, and a finished transfer sets
 * both. Until 2026-11-21 this file called bit 6 END and had no name for bit 5 (the IC-9700
 * session added END5 when its firmware polled bit 5); now they carry the manual's names, and
 * every completion sets both. */
#define DMAC_CHSTAT_EN  (1u << 0)
#define DMAC_CHSTAT_END (1u << 5)
#define DMAC_CHSTAT_TC  (1u << 6)
#define DMAC_CHSTAT_SR  (1u << 7)
#define DMAC_CHCTRL_CLREN  (1u << 1)
#define DMAC_CHCTRL_SWRST  (1u << 3)
#define DMAC_CHCTRL_CLREND (1u << 5)
#define DMAC_CHCFG_DEM (1u << 24)
#define DMAC_CHCFG_REN (1u << 30)
#define DMAC_CHCFG_RSW (1u << 29)
#define DMAC_CHCFG_RSEL (1u << 28)
#define DMAC_CHCFG_DMS (1u << 31)
/* 72 frames of 96 kHz = one 0x240-byte SSIF buffer (see file comment). */
#define DMAC_STREAM_PERIOD_NS 750000

/* Real DMA is asynchronous -- an arbitrary short delay, same rationale as
 * ostm.c/mtu2.c's own frequency constants: not real-clock-accurate, just
 * enough that this doesn't look like a synchronous same-instruction
 * completion, and short enough that a boot-time busy-wait resolves in a
 * reasonable wall-clock testing time. See the FIXED note above for why
 * this is now delivered via `ptimer` at a fixed 1GHz tick rate (1 tick =
 * 1ns) rather than a raw `QEMUTimer`. Raised from the original 1000ns to
 * 100us, 2026-09-10 (see the CORRECTED note above) -- 1000ns was short
 * enough to race the firmware's own next instruction under `-icount`;
 * 100us confirmed clear of that race, 5/5 trials (also confirmed at 10ms,
 * kept at 100us as the smaller value that still tested clean). */
#define DMAC_COMPLETE_DELAY_NS 100000
#define DMAC_TIMER_FREQ_HZ 1000000000
/* SDHI channels move one SD block per request. */
#define DMAC_SDHI_BLOCK 512

/* Channels 0-7 sit at n*0x40 with DCTRL_0_7 at 0x300; channels 8-15 repeat
 * the same layout from 0x400 (DCTRL_8_15 at 0x700). */
static hwaddr dmac_ch_base(int ch)
{
    return (ch < 8 ? 0 : 0x400) + (ch & 7) * DMAC_CH_STRIDE;
}

/* Channel whose register block contains offset, or -1 for the DCTRL/DSTAT area. */
static int dmac_offset_ch(hwaddr offset)
{
    hwaddr in_bank = offset & 0x3ff;

    if (in_bank >= 8 * DMAC_CH_STRIDE) {
        return -1;
    }
    return (offset >= 0x400 ? 8 : 0) + in_bank / DMAC_CH_STRIDE;
}

static uint64_t rza1h_dmac_read(void *opaque, hwaddr offset, unsigned size)
{
    RZA1HDmacState *s = RZA1H_DMAC(opaque);
    int ch = dmac_offset_ch(offset);
    uint64_t val = 0;

    if (ch >= 0 && offset % DMAC_CH_STRIDE == DMAC_CHSTAT && size == 4) {
        uint32_t cfg;

        memcpy(&cfg, &s->regs[dmac_ch_base(ch) + DMAC_CHCFG_0], sizeof(cfg));
        return (s->chstat[ch] & ~DMAC_CHSTAT_SR) |
               ((cfg & DMAC_CHCFG_RSEL) ? DMAC_CHSTAT_SR : 0);
    }
    memcpy(&val, &s->regs[offset], size);
    return val;
}

static uint32_t dmac_reg32(RZA1HDmacState *s, hwaddr off)
{
    uint32_t v;

    memcpy(&v, &s->regs[off], 4);
    return v;
}

/*
 * Moving a block between memory and one fixed peripheral register (2026-11-22, the speed
 * work). The audio streams move 144 words per SSIF buffer every 750 us on each of three
 * channels, some 576,000 words a guest second on the 7300, and each word used to be an
 * address_space_read() plus an address_space_write(): two flat-view lookups and an
 * access check per word. Now the memory side is one bulk access, and the register is
 * translated once per block and then dispatched to word by word, which is what
 * address_space_read/write did for it after their lookup. The register still sees one
 * access per unit, in order, so a FIFO or a slot counter behind it can't tell; and the
 * guest is not running during the transfer, so it can't see the memory side filled at
 * once rather than word by word. Either side not being what that assumes (the memory side
 * not plain RAM, the register not plain MMIO, or an access size the region would split)
 * keeps the word-by-word path.
 */
static bool dmac_is_ram_range(AddressSpace *as, hwaddr a, hwaddr len, bool is_write)
{
    hwaddr xlat, l = len;
    MemoryRegion *mr;

    RCU_READ_LOCK_GUARD();
    mr = address_space_translate(as, a, &xlat, &l, is_write, MEMTXATTRS_UNSPECIFIED);
    return l >= len && memory_access_is_direct(mr, is_write, MEMTXATTRS_UNSPECIFIED);
}

/* n bytes between buf and the register at `reg`, `unit` bytes per access. */
static bool dmac_reg_block(AddressSpace *as, hwaddr reg, unsigned unit, uint8_t *buf,
                           uint32_t n, bool is_write)
{
    hwaddr xlat, l = unit;
    MemoryRegion *mr;
    unsigned max;

    RCU_READ_LOCK_GUARD();
    mr = address_space_translate(as, reg, &xlat, &l, is_write, MEMTXATTRS_UNSPECIFIED);
    max = mr->ops && mr->ops->valid.max_access_size ? mr->ops->valid.max_access_size : 4;
    if (l < unit || memory_access_is_direct(mr, is_write, MEMTXATTRS_UNSPECIFIED) ||
        unit > max || (xlat & (unit - 1)) || !bql_locked()) {
        return false;
    }
    /*
     * The device's own read/write callback, word by word, without the dispatch around it
     * (2026-11-23, the IC-9700 speed work). Its seven audio streams are 1.3 million SSIF data
     * register accesses per emulated second, 69% of all the MMIO dispatches on its scope
     * screen, and for a plain little-endian device whose callbacks take this size directly
     * the dispatch only re-checks what was checked above, adjusts nothing and calls the same
     * callback. Anything else -- another endianness or host, a size the device wants split,
     * attribute-taking callbacks, an accepts() check, ioeventfds, a subpage -- goes through
     * the dispatch as before.
     */
    unsigned imin = mr->ops->impl.min_access_size ? mr->ops->impl.min_access_size : 1;
    unsigned imax = mr->ops->impl.max_access_size ? mr->ops->impl.max_access_size : 4;
    bool direct = !HOST_BIG_ENDIAN && mr->ops->endianness == DEVICE_LITTLE_ENDIAN &&
                  unit >= imin && unit <= imax && !mr->subpage && !mr->ioeventfd_nb &&
                  !mr->ops->valid.accepts &&
                  (is_write ? mr->ops->write != NULL : mr->ops->read != NULL);

    for (uint32_t i = 0; i + unit <= n; i += unit) {
        uint64_t v = 0;

        if (direct) {
            if (is_write) {
                mr->ops->write(mr->opaque, xlat, ldn_he_p(buf + i, unit), unit);
            } else {
                stn_he_p(buf + i, unit, mr->ops->read(mr->opaque, xlat, unit));
            }
            continue;
        }
        if (is_write) {
            v = ldn_he_p(buf + i, unit);
            memory_region_dispatch_write(mr, xlat, v, size_memop(unit),
                                         MEMTXATTRS_UNSPECIFIED);
        } else {
            memory_region_dispatch_read(mr, xlat, &v, size_memop(unit),
                                        MEMTXATTRS_UNSPECIFIED);
            stn_he_p(buf + i, unit, v);
        }
    }
    return true;
}

/*
 * One block between memory at `mem` and the register at `reg`, as dmac_reg_block() above;
 * false (nothing moved) when it can't be done that way.
 */
static bool dmac_block_fast(AddressSpace *as, hwaddr mem, hwaddr reg, unsigned unit,
                            uint32_t n, bool to_reg)
{
    g_autofree uint8_t *buf = NULL;

    n -= n % unit;
    if (!n || !dmac_is_ram_range(as, mem, n, !to_reg)) {
        return false;
    }
    buf = g_malloc(n);
    if (to_reg) {
        address_space_read(as, mem, MEMTXATTRS_UNSPECIFIED, buf, n);
        return dmac_reg_block(as, reg, unit, buf, n, true);
    }
    if (!dmac_reg_block(as, reg, unit, buf, n, false)) {
        return false;
    }
    address_space_write(as, mem, MEMTXATTRS_UNSPECIFIED, buf, n);
    return true;
}

/* Move channel ch's register set `set` (N0 or N1): TB bytes from SA to DA as its CHCFG says. */
static void rza1h_dmac_transfer_set(RZA1HDmacState *s, int ch, int set, bool quiet)
{
    AddressSpace *as = s->as;
    hwaddr base = dmac_ch_base(ch) + (set ? DMAC_N1SA : DMAC_N0SA_0);
    uint32_t src = dmac_reg32(s, base);
    uint32_t dst = dmac_reg32(s, base + 4);
    uint32_t count = dmac_reg32(s, base + 8);
    uint32_t cfg = dmac_reg32(s, dmac_ch_base(ch) + DMAC_CHCFG_0);

    if (!quiet) {
        rza1h_debug("dmac", "ch%d complete: src=%#x dst=%#x count=%u cfg=%08x, "
                   "pulsing DMAINT%d", ch, src, dst, count, cfg, ch);
    }

    if (count > 0 && (cfg & (DMAC_CHCFG_SAD | DMAC_CHCFG_DAD))) {
        /* A fixed peripheral address on either side (2026-09-23): the
         * band-switch shift-register driver (FUN_200b5dc0) streams a buffer
         * of PSR2 words into 0xFCFE3108, one 32-bit word per MTU2 ch2
         * request. Moving it as one block used to spill the words into
         * PSR3.. instead. Unit = the fixed side's size code (DDS/SDS). */
        int code = (cfg & DMAC_CHCFG_DAD) ? (cfg >> 16) & 0xf : (cfg >> 12) & 0xf;
        uint32_t unit = code <= 2 ? 1u << code : 4;
        bool sad = cfg & DMAC_CHCFG_SAD, dad = cfg & DMAC_CHCFG_DAD;
        uint8_t w[4];

        if (sad != dad && (dad ? dmac_block_fast(as, src, dst, unit, count, true)
                               : dmac_block_fast(as, dst, src, unit, count, false))) {
            return;
        }
        for (uint32_t i = 0; i + unit <= count; i += unit) {
            hwaddr sa = src + ((cfg & DMAC_CHCFG_SAD) ? 0 : i);
            hwaddr da = dst + ((cfg & DMAC_CHCFG_DAD) ? 0 : i);
            address_space_read(as, sa, MEMTXATTRS_UNSPECIFIED, w, unit);
            address_space_write(as, da, MEMTXATTRS_UNSPECIFIED, w, unit);
        }
    } else if (count > 0) {
        g_autofree uint8_t *buf = g_malloc(count);

        if (address_space_read(as, src, MEMTXATTRS_UNSPECIFIED,
                               buf, count) == MEMTX_OK) {
            address_space_write(as, dst, MEMTXATTRS_UNSPECIFIED, buf, count);
        }
    }
}

/* Register-mode completion, Rev.7 9.4.7/9.4.9 and 9.6.2: REN grants
 * one continuation, then self-clears. Software must re-arm it during the next
 * set. RSW toggles RSEL; without RSW, the same set can be repeated. */
static bool rza1h_dmac_reg_complete(RZA1HDmacState *s, int ch)
{
    hwaddr off = dmac_ch_base(ch) + DMAC_CHCFG_0;
    uint32_t cfg = dmac_reg32(s, off);
    bool again = !(cfg & DMAC_CHCFG_DMS) && (cfg & DMAC_CHCFG_REN);

    s->chstat[ch] |= DMAC_CHSTAT_TC;
    if (!(cfg & DMAC_CHCFG_DEM)) {
        s->chstat[ch] |= DMAC_CHSTAT_END;
    }
    if (!(cfg & DMAC_CHCFG_DMS)) {
        uint32_t next = cfg & ~(DMAC_CHCFG_REN | DMAC_CHCFG_DEM);

        if (cfg & DMAC_CHCFG_RSW) {
            next ^= DMAC_CHCFG_RSEL;
        }
        memcpy(&s->regs[off], &next, sizeof(next));
        s->stream_set[ch] = !!(next & DMAC_CHCFG_RSEL);
    }
    if (!again) {
        s->chstat[ch] &= ~DMAC_CHSTAT_EN;
    }
    if (!(cfg & DMAC_CHCFG_DEM)) {
        qemu_irq_pulse(ch ? s->irq[ch] : s->irq0);
    }
    return again;
}

static uint64_t dmac_rspi_byte_ns(RZA1HDmacState *s, uint32_t spdr);

static uint64_t dmac_periph_ns(RZA1HDmacState *s, int ch)
{
    hwaddr base = dmac_ch_base(ch) + (s->stream_set[ch] ? DMAC_N1SA : DMAC_N0SA_0);
    uint32_t src = dmac_reg32(s, base);
    uint32_t dst = dmac_reg32(s, base + 4);
    uint32_t count = dmac_reg32(s, base + 8);
    uint64_t byte_ns = DMAC_PERIPH_BYTE_NS;

    if (s->rspi_rate) {
        /* Only RSPI addresses have SPDR at +4 in this range. */
        for (int i = 0; i < 5; i++) {
            uint32_t spdr = 0xE800C804 + i * 0x800;

            if (src == spdr || dst == spdr) {
                byte_ns = dmac_rspi_byte_ns(s, spdr);
                break;
            }
        }
    }
    return (uint64_t)MAX(count, 1u) * byte_ns;
}

/* SSIFTDR/SSIFRDR (+0x18/+0x1c) of any of SSIF0-5. The IC-7300 streams SSIF0/1; the IC-705
 * also SSIF3 and SSIF5 (705E140 sets up 288-byte receive blocks on ch8 and ch12). */
static bool dmac_is_ssif_data(uint32_t a)
{
    uint32_t off = (a - RZA1H_SSIF_BASE) % 0x800;

    return a >= RZA1H_SSIF_BASE && a < RZA1H_SSIF_BASE + 6 * 0x800 &&
           (off == 0x18 || off == 0x1c);
}

static void rza1h_dmac_stream_tick(void *opaque)
{
    RZA1HDmacState *s = RZA1H_DMAC(opaque);

    for (int ch = 1; ch < RZA1H_DMAC_CHANNELS; ch++) {
        int set = s->stream_set[ch];

        if (!(s->stream_active & (1u << ch))) {
            continue;
        }
        if (s->chstat[ch] & DMAC_CHSTAT_TC) {
            s->stream_overruns[ch]++;   /* the firmware hasn't taken the previous buffer */
        }
        rza1h_dmac_transfer_set(s, ch, set, true);
        if (!rza1h_dmac_reg_complete(s, ch)) {
            s->stream_active &= ~(1u << ch);
        }
        if (++s->stream_blocks[ch] % 1000 == 1) {
            rza1h_debug("dmac", "ch%d stream: block %" PRIu64 " (set N%d), %" PRIu64
                       " overruns so far", ch, s->stream_blocks[ch], set, s->stream_overruns[ch]);
        }
    }
    if (!s->stream_active) {
        /* The callback already runs inside the ptimer transaction. */
        ptimer_stop(s->stream_timer);
        s->stream_running = false;
    }
}

static void rza1h_dmac_stream_update(RZA1HDmacState *s)
{
    ptimer_transaction_begin(s->stream_timer);
    if (s->stream_active && !s->stream_running) {
        ptimer_set_limit(s->stream_timer, DMAC_STREAM_PERIOD_NS, 1);
        ptimer_run(s->stream_timer, 0);   /* periodic */
        s->stream_running = true;
    } else if (!s->stream_active && s->stream_running) {
        ptimer_stop(s->stream_timer);
        s->stream_running = false;
    }
    ptimer_transaction_commit(s->stream_timer);
}

static void rza1h_dmac_ch0_complete(void *opaque)
{
    RZA1HDmacState *s = RZA1H_DMAC(opaque);

    rza1h_dmac_transfer_set(s, 0, s->stream_set[0], false);
    if (rza1h_dmac_reg_complete(s, 0)) {
        ptimer_set_count(s->complete_timer, DMAC_COMPLETE_DELAY_NS);
        ptimer_run(s->complete_timer, 1);
    }
}

static void rza1h_dmac_periph_complete(void *opaque)
{
    RZA1HDmacState *s = RZA1H_DMAC(opaque);
    uint16_t pending = s->periph_pending;

    s->periph_pending = 0;
    /* Writes to a peripheral first (they produce what the reads collect). */
    for (int pass = 0; pass < 2; pass++) {
        for (int ch = 1; ch < RZA1H_DMAC_CHANNELS; ch++) {
            bool to_periph = dmac_reg32(s, dmac_ch_base(ch) + DMAC_CHCFG_0) &
                             DMAC_CHCFG_DAD;

            if ((pending & (1u << ch)) && to_periph == (pass == 0)) {
                rza1h_dmac_transfer_set(s, ch, s->stream_set[ch], false);
                if (rza1h_dmac_reg_complete(s, ch)) {
                    s->periph_pending |= 1u << ch;
                }
            }
        }
    }
    if (s->periph_pending) {
        uint64_t ns = UINT64_MAX;

        for (int ch = 1; ch < RZA1H_DMAC_CHANNELS; ch++) {
            if (s->periph_pending & (1u << ch)) {
                ns = MIN(ns, dmac_periph_ns(s, ch));
            }
        }
        ptimer_set_count(s->periph_timer, ns);
        ptimer_run(s->periph_timer, 1);
    }
}

/* SCIFn transmit FIFO data register (FTDR, +0x0c). The IC-705 sends its
 * SCIF3 link frames this way (DMAC ch15, 705E140), then waits for DMAINT15
 * before the next frame. The bytes reach the SCIF model through its own
 * register writes, so whatever sits on that link sees them in order. Paced
 * like RSPI2 rather than at the SCIF baud rate: nothing has needed the real
 * line rate yet, only that completion is asynchronous. */
static bool dmac_is_scif_ftdr(uint32_t a)
{
    return a >= RZA1H_SCIF0_BASE && a < RZA1H_SCIF0_BASE + RZA1H_SCIF_COUNT * RZA1H_SCIF_STRIDE &&
           (a & (RZA1H_SCIF_STRIDE - 1)) == 0x0c;
}

/* GPIO port set/reset registers PSRn (0xFCFE3100 + 4n). The IC-9700
 * (9700E150) clocks a 19-word waveform into PSR10 on DMAC ch10, paced by
 * DMARS 0x4b, then waits for DMAINT10 before sending the next byte of a
 * bit-banged serial link (main @0x20102a18). Each word sets or clears port
 * pins through gpio.c's PSR write, so the waveform is observable there.
 * Paced like RSPI2 rather than at the real trigger's rate: the firmware
 * only needs the completion to be asynchronous. */
static bool dmac_is_gpio_psr(uint32_t a)
{
    return a >= RZA1H_GPIO_BASE + 0x100 && a < RZA1H_GPIO_BASE + 0x100 + 12 * 4;
}

/* Memory on either side of a memory-to-memory copy: external-bus SDRAM or
 * SRAM (CS0-CS3), the SPI flash XIP windows, and on-chip RAM. The IC-9700
 * copies 40000 bytes from on-chip RAM to its CS3 SDRAM on ch6 (9700E150,
 * after the first screen). Its DMARS lives outside this block, so the
 * address pair is what identifies such a copy here. */
/* SPDR of any RSPI channel (RSPI0-4 at 0xE800C800 + 0x800*n, SPDR at +4).
 * The IC-9700 (9700E150) runs 4-byte RSPI0 transactions on DMAC ch14 (TX)
 * and ch13 (RX) after its main screen comes up. */
static bool dmac_is_rspi_spdr(uint32_t a)
{
    return a >= 0xE800C804 && a < 0xE800C804 + 5 * 0x800 && (a & 0x7ff) == 0x004;
}

static bool dmac_is_mem(uint32_t a)
{
    return a < 0x10000000 || (a >= 0x18000000 && a < 0x20000000) ||
           (a >= RZA1H_RAM_BASE && a < RZA1H_RAM_BASE + RZA1H_RAM_SIZE);
}

static bool dmac_is_sdhi(uint32_t a)
{
    return a >= RZA1H_SDHI0_BASE && a < RZA1H_SDHI0_BASE + 0x100;
}

/* One SD block between SD_BUF0 and memory per sdhi.c request (2026-09-24, the
 * SD driver's ch7 reads: N0SA = 0xE804E000, the SDHI base the manual names for
 * 64-byte-unit DMA). Every word goes through SD_BUF0 whatever the channel's
 * address mode says, so the SDHI side needs no address decoding. */
static void rza1h_dmac_sdhi_move(RZA1HDmacState *s)
{
    AddressSpace *as = s->as;
    const hwaddr buf0 = RZA1H_SDHI0_BASE + 0x30;

    if (s->in_sdhi_tick) {
        return;     /* re-entered via the SD_BUF0 accesses below */
    }
    s->in_sdhi_tick = true;
    for (int ch = 1; ch < RZA1H_DMAC_CHANNELS && s->sdhi_req; ch++) {
        hwaddr base = dmac_ch_base(ch);
        hwaddr set_base = base + (s->stream_set[ch] ? DMAC_N1SA : DMAC_N0SA_0);
        uint32_t src = dmac_reg32(s, set_base);
        uint32_t dst = dmac_reg32(s, set_base + 4);
        uint32_t count = dmac_reg32(s, set_base + 8);
        uint32_t cfg = dmac_reg32(s, base + DMAC_CHCFG_0);
        bool from_sdhi = dmac_is_sdhi(src);
        bool fast = false;
        uint32_t n;
        uint8_t w[4];

        if (!(s->sdhi_armed & (1u << ch))) {
            continue;
        }
        n = MIN(DMAC_SDHI_BLOCK, count - s->sdhi_done[ch]);
        /* The block through SD_BUF0 at once when memory is plain RAM (dmac_block_fast). */
        if (n % 4 == 0 && (from_sdhi
                ? !(cfg & DMAC_CHCFG_DAD) &&
                  dmac_block_fast(as, dst + s->sdhi_done[ch], buf0, 4, n, false)
                : !(cfg & DMAC_CHCFG_SAD) &&
                  dmac_block_fast(as, src + s->sdhi_done[ch], buf0, 4, n, true))) {
            fast = true;
        }
        for (uint32_t i = 0; !fast && i < n; i += 4) {
            uint32_t off = s->sdhi_done[ch] + i;

            if (from_sdhi) {
                address_space_read(as, buf0, MEMTXATTRS_UNSPECIFIED, w, 4);
                address_space_write(as, dst + ((cfg & DMAC_CHCFG_DAD) ? 0 : off),
                                    MEMTXATTRS_UNSPECIFIED, w, 4);
            } else {
                address_space_read(as, src + ((cfg & DMAC_CHCFG_SAD) ? 0 : off),
                                   MEMTXATTRS_UNSPECIFIED, w, 4);
                address_space_write(as, buf0, MEMTXATTRS_UNSPECIFIED, w, 4);
            }
        }
        s->sdhi_done[ch] += n;
        if (s->sdhi_done[ch] >= count) {
            rza1h_debug("dmac", "ch%d SDHI transfer done: %u bytes %s %#x", ch, count,
                       from_sdhi ? "to" : "from", from_sdhi ? dst : src);
            if (rza1h_dmac_reg_complete(s, ch)) {
                s->sdhi_done[ch] = 0;
            } else {
                s->sdhi_armed &= ~(1u << ch);
            }
        }
        break;      /* one block per request */
    }
    s->in_sdhi_tick = false;
}

static void rza1h_dmac_sdhi_dreq(void *opaque, int n, int level)
{
    RZA1HDmacState *s = RZA1H_DMAC(opaque);
    bool rising = level && !s->sdhi_req;

    if (level != s->sdhi_req) {
        rza1h_debug("dmacsdhi", "SDHI dreq %d (armed %02x)", level, s->sdhi_armed);
    }
    s->sdhi_req = level;
    if (rising) {
        rza1h_dmac_sdhi_move(s);
    }
}

/*
 * Per-byte time of a transfer with RSPIn's SPDR on one side, from that channel's programmed
 * bit rate (2026-11-22, IC-705 boot speed). Off unless the machine sets "rspi-rate": the
 * fixed DMAC_PERIPH_BYTE_NS (2 Mbit/s, the 7300's RSPI2) is what every radio was tuned
 * against, and the IC-7300 and IC-9700 keep it.
 *
 * Why the 705 needs it: 705E140 loads its FPGA by DMA of 0x7FFF8 bytes from RSPI4 at SPBR 1,
 * BRDV 0, which is 16.7 Mbit/s, about 0.25 s on the part. At the fixed rate the same DMA
 * took 2.1 s of virtual time, and the firmware spends it polling CONF_DONE through a timer
 * register: under -icount every one of those polls is an I/O exit, so the 2.1 s cost about
 * 30 s of host time, a quarter of the boot. The rate is the RSPI's own formula
 * (rspi_v2.c's bit_ns): Pphi / (2 * (SPBR + 1) * 2^BRDV), 8 bits per byte. SPBR (+0x0a)
 * and SPCMD0 (+0x10) are plain registers on both RSPI models, so reading them here has no
 * side effects.
 */
#define RSPI_PCLK_HZ 66666667
static uint64_t dmac_rspi_byte_ns(RZA1HDmacState *s, uint32_t spdr)
{
    hwaddr base = spdr - 4;
    uint8_t spbr = 0;
    uint16_t spcmd0 = 0;
    uint64_t div;

    address_space_read(s->as, base + 0x0a, MEMTXATTRS_UNSPECIFIED, &spbr, 1);
    address_space_read(s->as, base + 0x10, MEMTXATTRS_UNSPECIFIED, &spcmd0, 2);
    div = 2ull * (spbr + 1) << ((le16_to_cpu(spcmd0) >> 2) & 3);
    return MAX(muldiv64(8 * div, NANOSECONDS_PER_SECOND, RSPI_PCLK_HZ), 1);
}

static void rza1h_dmac_seten(RZA1HDmacState *s, int ch)
{
    hwaddr base = dmac_ch_base(ch);
    uint32_t cfg = dmac_reg32(s, base + DMAC_CHCFG_0);
    int set = !!(cfg & DMAC_CHCFG_RSEL);
    hwaddr set_base = base + (set ? DMAC_N1SA : DMAC_N0SA_0);
    uint32_t src = dmac_reg32(s, set_base);
    uint32_t dst = dmac_reg32(s, set_base + 4);
    uint32_t count = dmac_reg32(s, set_base + 8);
    uint64_t ns;

    if (s->chstat[ch] & DMAC_CHSTAT_EN) {
        return;
    }
    s->stream_set[ch] = set;
    if (dmac_is_ssif_data(src) || dmac_is_ssif_data(dst)) {
        if (!(s->stream_active & (1u << ch))) {
            rza1h_debug("dmac", "ch%d stream start: src=%#x dst=%#x count=%u", ch, src,
                       dst, count);
        }
        s->stream_active |= 1u << ch;
        s->chstat[ch] = DMAC_CHSTAT_EN;
        rza1h_dmac_stream_update(s);
        return;
    }
    if (dmac_is_sdhi(src) || dmac_is_sdhi(dst)) {
        rza1h_debug("dmac", "ch%d SDHI transfer armed: src=%#x dst=%#x count=%u", ch, src,
                   dst, count);
        s->sdhi_armed |= 1u << ch;
        s->sdhi_done[ch] = 0;
        s->chstat[ch] = DMAC_CHSTAT_EN;
        rza1h_dmac_sdhi_move(s);
        return;
    }
    if (!dmac_is_rspi_spdr(src) && !dmac_is_rspi_spdr(dst) && !dmac_is_scif_ftdr(dst) &&
        !dmac_is_gpio_psr(dst) && !(dmac_is_mem(src) && dmac_is_mem(dst))) {
        rza1h_debug("dmac", "ch%d SETEN ignored (src=%#x dst=%#x count=%u): "
                   "not an RSPI2, SCIF TX, GPIO PSR or memory-to-memory transfer",
                   ch, src, dst, count);
        return;
    }
    ns = dmac_periph_ns(s, ch);
    /* Earlier, never later, than what is already pending: see file comment. */
    ptimer_transaction_begin(s->periph_timer);
    if (!s->periph_pending || ns < ptimer_get_count(s->periph_timer)) {
        ptimer_set_count(s->periph_timer, ns);
        ptimer_run(s->periph_timer, 1);
    }
    ptimer_transaction_commit(s->periph_timer);
    s->periph_pending |= 1u << ch;
    s->chstat[ch] = DMAC_CHSTAT_EN;
}

static void rza1h_dmac_write(void *opaque, hwaddr offset, uint64_t value,
                             unsigned size)
{
    RZA1HDmacState *s = RZA1H_DMAC(opaque);
    int ch = dmac_offset_ch(offset);

    if (ch >= 1 && offset % DMAC_CH_STRIDE == DMAC_CHCTRL) {
        if (value & DMAC_CHCTRL_SWRST) {
            s->chstat[ch] &= DMAC_CHSTAT_EN;
        }
        if (value & DMAC_CHCTRL_CLREND) {
            /* both: the firmware clears what was the "END" (bit 6, TC) this way */
            s->chstat[ch] &= ~(DMAC_CHSTAT_END | DMAC_CHSTAT_TC);
        }
        if (value & DMAC_CHCTRL_CLREN) {
            if (s->stream_active & (1u << ch)) {
                rza1h_debug("dmac", "ch%d stream stop", ch);
            }
            s->stream_active &= ~(1u << ch);
            s->periph_pending &= ~(1u << ch);
            s->sdhi_armed &= ~(1u << ch);
            s->chstat[ch] &= ~DMAC_CHSTAT_EN;
            rza1h_dmac_stream_update(s);
        }
        if (value & DMAC_CHCTRL_SETEN) {
            rza1h_dmac_seten(s, ch);
        }
        return;     /* command bits, not stored -- see file comment */
    }
    /* Channel 0 starts on CHCTRL_0.SETEN too (2026-11-22). It used to start on the N0TB_0
     * write, one instruction before FUN_200b5dc0 marks its struct busy, and only the 100 us
     * delay kept the completion behind that busy write. Without -icount on a loaded host (load
     * 76 on 16 cores) the vCPU thread can be off the CPU for longer than that: the completion
     * ISR ran first, the busy write then stuck, and the radio hung at 0x200b5f28 while powering
     * back on from standby. SETEN comes after the busy write in program order, as on the chip,
     * where nothing moves before the channel is enabled, so no host timing can reorder them.
     * Not stored, as for ch1-7: SETEN read back by the firmware's read-modify-write helper
     * would start a second transfer. */
    if (ch == 0 && offset == DMAC_CHCTRL) {
        if (value & DMAC_CHCTRL_CLREND) {
            s->chstat[0] &= ~(DMAC_CHSTAT_END | DMAC_CHSTAT_TC);
        }
        if (value & DMAC_CHCTRL_CLREN) {
            s->chstat[0] &= ~DMAC_CHSTAT_EN;
            ptimer_transaction_begin(s->complete_timer);
            ptimer_stop(s->complete_timer);
            ptimer_transaction_commit(s->complete_timer);
        }
        if (!(value & DMAC_CHCTRL_SETEN) || (s->chstat[0] & DMAC_CHSTAT_EN)) {
            return;
        }
        s->stream_set[0] = !!(dmac_reg32(s, DMAC_CHCFG_0) & DMAC_CHCFG_RSEL);
        s->chstat[0] = DMAC_CHSTAT_EN;
        rza1h_debug("dmac", "ch0 armed: SETEN, count=%u -- ptimer set for %d ns",
                   dmac_reg32(s, DMAC_N0TB_0), DMAC_COMPLETE_DELAY_NS);
        ptimer_transaction_begin(s->complete_timer);
        ptimer_set_count(s->complete_timer, DMAC_COMPLETE_DELAY_NS);
        ptimer_run(s->complete_timer, 1); /* oneshot */
        ptimer_transaction_commit(s->complete_timer);
        return;
    }
    memcpy(&s->regs[offset], &value, size);
}

static const MemoryRegionOps rza1h_dmac_ops = {
    .read = rza1h_dmac_read,
    .write = rza1h_dmac_write,
    .valid.min_access_size = 1,
    .valid.max_access_size = 4,
    .endianness = DEVICE_LITTLE_ENDIAN,
};

static void rza1h_dmac_reset(DeviceState *dev)
{
    RZA1HDmacState *s = RZA1H_DMAC(dev);

    memset(s->regs, 0, sizeof(s->regs));
    ptimer_transaction_begin(s->complete_timer);
    ptimer_stop(s->complete_timer);
    ptimer_transaction_commit(s->complete_timer);
    s->periph_pending = 0;
    s->stream_active = 0;
    s->stream_running = false;
    memset(s->chstat, 0, sizeof(s->chstat));
    ptimer_transaction_begin(s->stream_timer);
    ptimer_stop(s->stream_timer);
    ptimer_transaction_commit(s->stream_timer);
    ptimer_transaction_begin(s->periph_timer);
    ptimer_stop(s->periph_timer);
    ptimer_transaction_commit(s->periph_timer);
    s->sdhi_armed = 0;
}

static void rza1h_dmac_init(Object *obj)
{
    SysBusDevice *sbd = SYS_BUS_DEVICE(obj);
    RZA1HDmacState *s = RZA1H_DMAC(obj);

    memory_region_init_io(&s->iomem, obj, &rza1h_dmac_ops, s,
                          TYPE_RZA1H_DMAC, RZA1H_DMAC_SIZE);
    sysbus_init_mmio(sbd, &s->iomem);
    sysbus_init_irq(sbd, &s->irq0);
    for (int ch = 1; ch < RZA1H_DMAC_CHANNELS; ch++) {
        sysbus_init_irq(sbd, &s->irq[ch]);   /* sysbus IRQ index ch */
    }
    qdev_init_gpio_in_named(DEVICE(obj), rza1h_dmac_sdhi_dreq, "sdhi-dreq", 1);
}

static void rza1h_dmac_realize(DeviceState *dev, Error **errp)
{
    RZA1HDmacState *s = RZA1H_DMAC(dev);

    s->as = rza1h_bus_as(s->memory, &s->memory_as, "rza1h-dmac");
    s->complete_timer = ptimer_init(rza1h_dmac_ch0_complete, s,
                                    PTIMER_POLICY_NO_IMMEDIATE_TRIGGER |
                                    PTIMER_POLICY_NO_IMMEDIATE_RELOAD);
    ptimer_transaction_begin(s->complete_timer);
    ptimer_set_freq(s->complete_timer, DMAC_TIMER_FREQ_HZ);
    ptimer_transaction_commit(s->complete_timer);

    s->periph_timer = ptimer_init(rza1h_dmac_periph_complete, s,
                                  PTIMER_POLICY_NO_IMMEDIATE_TRIGGER |
                                  PTIMER_POLICY_NO_IMMEDIATE_RELOAD);
    ptimer_transaction_begin(s->periph_timer);
    ptimer_set_freq(s->periph_timer, DMAC_TIMER_FREQ_HZ);
    ptimer_transaction_commit(s->periph_timer);

    s->stream_timer = ptimer_init(rza1h_dmac_stream_tick, s,
                                  PTIMER_POLICY_NO_IMMEDIATE_TRIGGER |
                                  PTIMER_POLICY_NO_IMMEDIATE_RELOAD);
    ptimer_transaction_begin(s->stream_timer);
    ptimer_set_freq(s->stream_timer, DMAC_TIMER_FREQ_HZ);
    ptimer_transaction_commit(s->stream_timer);
}

static const Property rza1h_dmac_properties[] = {
    DEFINE_PROP_LINK("memory", RZA1HDmacState, memory, TYPE_MEMORY_REGION, MemoryRegion *),
    DEFINE_PROP_BOOL("rspi-rate", RZA1HDmacState, rspi_rate, false),
};

static void rza1h_dmac_class_init(ObjectClass *oc, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(oc);

    dc->realize = rza1h_dmac_realize;
    device_class_set_legacy_reset(dc, rza1h_dmac_reset);
    device_class_set_props(dc, rza1h_dmac_properties);
}

static const TypeInfo rza1h_dmac_info = {
    .name          = TYPE_RZA1H_DMAC,
    .parent        = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(RZA1HDmacState),
    .instance_init = rza1h_dmac_init,
    .class_init    = rza1h_dmac_class_init,
};

static void rza1h_dmac_register_types(void)
{
    type_register_static(&rza1h_dmac_info);
}

type_init(rza1h_dmac_register_types)
