#!/bin/bash
# Idempotent setup for the Icom RZ/A1 QEMU machines: clone QEMU at the pinned
# tag (if not already present), link our sources into it, apply the small
# Kconfig/meson.build patch, configure, and build just the arm-softmmu target.
#
# Why this shape (a patch onto a gitignored vendored checkout, not a fork or a
# full multi-arch build): see machines/ic7300/README.md. The three radios share
# one qemu-system-arm: hw/rza1/ holds the common RZ/A1 SoC models, hw/parts/
# holds board parts more than one radio carries (attached by machines), and each
# machines/<radio>/hw/ holds one radio's machine and board models.
#
# Linking: qemu-src/hw/arm/icom/ is a real directory this script regenerates
# on every run. It holds a symlink `rza1` -> hw/rza1, one symlink per radio ->
# machines/<radio>/hw (any machines/*/hw with a meson.build is picked up, so a
# new radio needs no edit here), and a generated meson.build that subdir()s
# them. Linking whole directories replaced jeskko's per-file symlink list,
# which once went out of sync with meson.build and only showed up on a fresh
# checkout. Each worktree has its own qemu-src, so the relative links always
# resolve into the worktree that is being built.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/.." && pwd)"
QEMU_SRC="$HERE/qemu-src"
QEMU_TAG="v11.1.1"  # jeskko pinned this to match his distro's qemu-system-arm

if [ ! -d "$QEMU_SRC" ]; then
    echo "Cloning QEMU $QEMU_TAG (shallow)..."
    git clone --branch "$QEMU_TAG" --depth 1 https://gitlab.com/qemu-project/qemu.git "$QEMU_SRC"
fi

echo "Applying hw/arm build patch..."
if git -C "$QEMU_SRC" apply --reverse --check "$HERE/patches/hw-arm-build.patch" 2>/dev/null; then
    echo "  (already applied)"
else
    git -C "$QEMU_SRC" apply "$HERE/patches/hw-arm-build.patch"
fi

# Core TCG fixes the radios need, one patch each, applied the same idempotent way.
# contextidr-asid-only: the Icom RTOS writes its task number to CONTEXTIDR.PROCID on
# every context switch; stock QEMU flushes the whole TLB and jump cache on any change,
# though only the ASID byte matters. 2026-11-22: +31% emulated speed on the 9700.
# icount-clamp-sleep-warp: with -icount sleep=on, an idle CPU's warp added however much host
# time had passed to the virtual clock, past the next timer deadline; on a loaded host the
# radios' periodic ticks then fired late and skipped a counter wrap (2026-11-22: 12% of
# IC-9700 audio blocks lost, ticks at 3106/s instead of 4000/s).
# icount-io-tb-split: under -icount an MMIO access that is not the last insn of its TB is
# unwound and re-run alone every time; the firmware's register-polling loops paid that on
# every pass. The patch splits the TB at the access once, so the loop chains. 2026-11-22:
# -29% host CPU per guest second on the 7300's main screen (the speed work).
# icount-notify-active: each timer deadline the vCPU reached woke every AioContext's thread
# (the main loop and the QMP iothread) though none has a virtual timer. -11% on the 7300.
# icount-nosleep-vcpu-warp: under sleep=off a WFI handed the clock jump to the main loop and
# back, two thread hand-offs per idle period; the vCPU thread now jumps itself. -19%.
# poll-submillisecond: hosts without ppoll() (macOS) waited a whole millisecond for every
# sub-millisecond timer. Changes nothing on Linux, which has ppoll().
# gic-enabled-scan: the GIC looked through all 608 IRQs for the best pending one on every
# state change; it now walks those ever enabled. -4% host instructions on all three radios.
# icount-align-nosleep: lets sleep=off take align=on, so an exact-timing run is held to real
# time when the host gets ahead (opt-in until 2026-11-22; on by default now that sleep=off
# can keep up, see machines/ic7300/README.md open issue 6). Relaxes an option check;
# icount-align-idle-warp below supplies the idle pacing this combination also needs.
# ats-short-par-attrs: ATS1C* with the short-descriptor format left PAR's memory-attribute
# bits empty; SQ6EMM's ICAP runtime checks them before loading ICAPCOLD (FT8 row taps).
# rt-clock-hold: without -icount, lets a machine cap how far the clock runs ahead of a vCPU
# the host is not running (cpu_clock_set_rt_hold); off unless a machine asks (the IC-9700
# does: a descheduled emulator's timer burst crashes its firmware, bring-up.md gate 29).
# tlb-default-4k-entries: the softmmu TLB starts at 4096 entries, not 256. It is resized only
# on a flush, and the radios never flush once booted, so it stayed at 256 for good: the 9700's
# scope screen refilled 385,000 entries per emulated second. 2026-11-23: -22% host instructions.
# jmp-cache-64k: the per-vCPU jump cache has 65536 slots, not 4096; the 9700's indirect branches
# missed it 1.5 million times per emulated second. (On the 7300 alone, 22 Nov, it showed no
# CPU-time change; on the 9700 it does, see the commit.)
# gic-dist-write-one-update: a 16- or 32-bit GIC distributor write recomputes the CPU interface
# outputs once, not once per byte; the 9700 masks and unmasks IRQs with word writes ~40,000/s.
# pmu-el-change-off: with the PMU globally off (PMCR.E clear, no EL2) the PMU's hooks on every
# exception entry and return have nothing to account and return at once. -3% host instructions.
# cpsr-hflags-on-change: an MSR to the CPSR rebuilds the cached TB flags only when M, E or IL
# changed (it did twice per write, ~200,000 writes an emulated second on the 9700). -3.5%.
# gic-enabled-list: gic-enabled-scan's walk over an array of the ever-enabled IRQs, rebuilt when
# one is first enabled, instead of find_next_bit() per IRQ. -7% host instructions on the 9700.
# icount-nosleep-idle-loop: under sleep=off the idle vCPU warps again while it stays idle rather
# than waking the main loop (an eventfd write, a BH, the BQL taken away) after a deadline that
# raised no interrupt: vCPU-thread futex calls 1,850/s -> 220/s, eventfd writes 2,560 -> 330/s.
# tb-chain-cross-page: TBs chain straight to TBs on other guest pages, and every TLB flush unlinks
# all chains first (a mapping can only change with one); ARM runs without CF_PCREL so each TB has
# one virtual PC. Halves the 9700's TB lookups; -15% host instructions, +20% speed on the build host.
# icount-align-idle-warp: with align=on,sleep=off, defer each exact idle warp until its host
# deadline, using a VIRTUAL_RT timer with the BQL released. Unpaced WFI warps otherwise build
# a huge lead that cpu-exec repays in one sleep on wakeup, freezing POWER's release timer.
for p in contextidr-asid-only icount-clamp-sleep-warp icount-io-tb-split icount-notify-active \
         icount-nosleep-vcpu-warp poll-submillisecond gic-enabled-scan icount-align-nosleep \
         ats-short-par-attrs rt-clock-hold tlb-default-4k-entries jmp-cache-64k \
         gic-dist-write-one-update pmu-el-change-off cpsr-hflags-on-change gic-enabled-list \
         icount-nosleep-idle-loop tb-chain-cross-page icount-align-idle-warp; do
    # A patch can be applied and still fail its reverse check, once a later one rewrote lines it
    # added (gic-enabled-list over gic-enabled-scan, icount-nosleep-idle-loop over
    # icount-nosleep-vcpu-warp; 2026-11-23). So each patch that is applied, or found applied,
    # is noted in qemu-src/.icom-patches, and one that neither reverses nor applies is taken as
    # applied only if it is noted there. Anything else still stops the build.
    if git -C "$QEMU_SRC" apply --reverse --check "$HERE/patches/$p.patch" 2>/dev/null; then
        echo "  $p (already applied)"
    elif git -C "$QEMU_SRC" apply --check "$HERE/patches/$p.patch" 2>/dev/null; then
        git -C "$QEMU_SRC" apply "$HERE/patches/$p.patch"
    elif grep -qx "$p" "$QEMU_SRC/.icom-patches" 2>/dev/null; then
        echo "  $p (already applied, since changed by a later patch)"
    else
        echo "error: $p neither applies nor is applied" >&2
        exit 1
    fi
    grep -qx "$p" "$QEMU_SRC/.icom-patches" 2>/dev/null || echo "$p" >> "$QEMU_SRC/.icom-patches"
done

echo "Linking hw/rza1, hw/parts and machines/*/hw into hw/arm/icom..."
ICOM="$QEMU_SRC/hw/arm/icom"
rm -rf "$ICOM"
mkdir -p "$ICOM"
ln -s "../../../../../hw/rza1" "$ICOM/rza1"
ln -s "../../../../../hw/parts" "$ICOM/parts"
machines=()
for d in "$REPO"/machines/*/hw; do
    [ -f "$d/meson.build" ] || continue
    m="$(basename "$(dirname "$d")")"
    ln -s "../../../../../machines/$m/hw" "$ICOM/$m"
    machines+=("$m")
done
{
    echo "# Generated by qemu/setup.sh -- do not edit."
    echo "# icom_dep puts hw/rza1 and every machine directory on the include path."
    echo "# Meson merges a source set's include paths, so hw/rza1 can see the board"
    echo "# headers too; setup.sh refuses to build if it includes one."
    printf "icom_inc = include_directories('rza1', 'parts'"
    for m in "${machines[@]}"; do printf ", '%s'" "$m"; done
    echo ")"
    echo "icom_dep = declare_dependency(include_directories: icom_inc)"
    echo "subdir('rza1')"
    echo "subdir('parts')"
    for m in "${machines[@]}"; do echo "subdir('$m')"; done
} > "$ICOM/meson.build"
echo "  machines: ${machines[*]}"

# hw/rza1 is the chip, shared by every radio: it must not include a machine's board header
# (2026-11-21, the SoC split took the last ones out). Meson can't enforce that -- all of
# hw/arm/icom is one source set, whose include paths are merged -- so check it here.
for h in "$REPO"/machines/*/hw/*.h; do
    if grep -l "#include \"$(basename "$h")\"" "$REPO"/hw/rza1/*.[ch]; then
        echo "error: the hw/rza1 file(s) above include $h, a board header" >&2
        exit 1
    fi
done

mkdir -p "$QEMU_SRC/build"
cd "$QEMU_SRC/build"
# Configure options (2026-11-22, the speed work, measured with tools/speed_bench.py --insns):
#   --enable-lto              link-time optimisation: -12% host instructions per guest second
#                             on all three radios (with the next option), the 7300's idle
#                             main screen 0.89 -> 0.82 CPU-s per guest-s. Plain -flto, which
#                             GCC and clang (Apple's included) both take; nothing host-specific.
#   --disable-qom-cast-debug  the run-time type check in every QOM cast (object_dynamic_cast_
#                             assert was 1.5% of the vCPU thread, on every MMIO access).
# Tried and left out: -O3 (does not build: QEMU builds with -Werror and -O3 raises new
# warnings), --disable-stack-protector (-2% instructions, no CPU-time change measurable; not
# worth dropping a hardening flag), a 64k-entry jump cache (-4% instructions, no CPU-time
# change), -accel tcg,tb-size (the 7300 uses 12 MB of the 1 GB default and never flushes).
# A build directory configured with other options is reconfigured (a full rebuild, once).
CONFIGURE_ARGS=(--target-list=arm-softmmu --disable-qom-cast-debug --enable-lto)
if [ ! -f build.ninja ] || [ "$(cat icom-configure-args 2>/dev/null)" != "${CONFIGURE_ARGS[*]}" ]; then
    echo "Configuring (arm-softmmu only): ${CONFIGURE_ARGS[*]}"
    ../configure "${CONFIGURE_ARGS[@]}"
    echo "${CONFIGURE_ARGS[*]}" > icom-configure-args
fi

echo "Building qemu-system-arm..."
ninja qemu-system-arm

echo "Done: $QEMU_SRC/build/qemu-system-arm"
