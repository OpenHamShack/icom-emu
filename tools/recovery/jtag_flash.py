#!/usr/bin/env python3
"""Read and write an IC-7300's boot flash over a debugger, for recovering a bricked radio.

The RZ/A1H reads its boot flash (IC391, an 8 MiB EN25Q64) through SPIBSC0, and nothing stock
-- OpenOCD included -- can program flash behind that controller. This loads a small flasher
(flasher/, a RAM-resident stub) into on-chip RAM through any GDB remote-protocol server and
drives it one command at a time: write the mailbox, point PC at the stub, resume, wait for its
breakpoint, read the result.

The same script drives QEMU's gdbstub (the rehearsal, rehearse.sh) and OpenOCD's GDB server on
a real radio (docs/RECOVERY-IC7300.md). Nothing in it may depend on which: it uses only memory
reads and writes, single-register p/P, breakpoints, continue, and one monitor command for the
reset-halt, which is the only thing that differs and is a flag (--reset-cmd).

Commands:
  id                    JEDEC ID and status register
  dump OUT.bin          read flash to a file (+ OUT.bin.sha256)
  write IN.bin          erase + program + verify, skipping 4 KiB sectors already identical
  verify IN.bin         compare flash with a file (CRC-32 per 4 KiB sector, computed on-chip)
  erase --addr --len    erase a range (used by the rehearsal to brick on purpose)
  reboot                reset the target and let it run (--run-cmd)

Safety rails, in order of how much damage they prevent:
  - write and erase refuse to run unless --backup names a full dump made by `dump` (checked
    against its .sha256), or --i-have-a-backup is given.
  - write refuses an image whose first 64 KiB is not a base loader when it starts at 0, since
    that region has one copy and a wrong one bricks the radio (--force-image overrides).
  - the flash must answer with the EN25Q64's ID (--any-flash overrides).
  - reads through the stub are checked against the same bytes read through the XIP window
    before anything trusts them, and every block written is verified before moving on.
  - --dry-run does everything except erase and program, and prints the plan.

Usage (rehearsal): jtag_flash.py --target 127.0.0.1:PORT --reset-cmd system_reset dump out.bin
Usage (real radio, OpenOCD running): jtag_flash.py dump ic7300-flash.bin
"""

from __future__ import annotations

import argparse
import hashlib
import struct
import sys
import time
import zlib
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "machines" / "ic7300" / "tools"))
from gdbrsp import GdbRsp, GdbRspError  # noqa: E402

STUB = HERE / "flasher" / "flasher.bin"

# struct flasher_header / flasher_mailbox / the command and status enums (flasher/flasher.h).
HEADER_OFFSET = 0x20
HEADER_FIELDS = ("magic", "version", "load_addr", "entry", "done", "fault", "mailbox", "buf",
                 "buf_size", "stack_top", "bss_start", "bss_end")
FLASHER_MAGIC, FLASHER_VERSION = 0x4653484F, 1
MB_CMD, MB_STATUS, MB_RESULT, MB_FAULT = 0, 24, 28, 32
CMD_PING, CMD_ID, CMD_RDSR, CMD_READ, CMD_ERASE_4K, CMD_ERASE_64K = 1, 2, 3, 4, 5, 6
CMD_PROGRAM, CMD_CRC, CMD_WRSR, CMD_XIP = 7, 8, 9, 10
FLAG_BYTEWISE = 1
STATUS_NAMES = {1: "bad command", 2: "bad arguments", 3: "SPIBSC transfer never ended",
                4: "flash stayed busy", 5: "write enable did not latch",
                6: "chip select stuck asserted", 0xFFFFFFFF: "stub did not finish"}
STATUS_UNSET = 0x0BADF00D
VECTOR_NAMES = {1: "undefined instruction", 2: "SVC", 3: "prefetch abort", 4: "data abort",
                5: "reserved vector", 6: "IRQ", 7: "FIQ"}

# ARM state, SVC mode, IRQ/FIQ/async aborts masked: what the stub expects at _entry.
CPSR_SVC_MASKED = 0x1D3

XIP_BASE = 0x18000000       # SPIBSC0's external address space (boot-mode-3 reset vector)
FLASH_SIZE = 8 << 20        # EN25Q64
EXPECTED_ID = 0x1C7017      # Eon EN25Q64 (cFeon), what the IC-7300 carries as IC391
SECTOR, BLOCK = 0x1000, 0x10000
BASE_LOADER_LEN = 0x10000
SR_BP_MASK = 0x3C           # BP0-BP3: block protection that silently blocks erase/program


class FlashError(RuntimeError):
    pass


def log(msg: str):
    print(msg, flush=True)


def human_rate(nbytes: int, seconds: float) -> str:
    return f"{nbytes / max(seconds, 1e-6) / 1024:.0f} KiB/s"


class Target:
    """A halted CPU behind a GDB remote-protocol server: QEMU's gdbstub or OpenOCD's."""

    def __init__(self, spec: str, timeout: float):
        host, _, port = spec.rpartition(":")
        self.rsp = GdbRsp(host or "127.0.0.1", int(port), timeout=timeout)
        self.timeout = timeout
        feats = self.rsp.query_supported()
        packet = int(feats.get("PacketSize", "400"), 16)
        # A memory reply is hex, two characters a byte, inside $...#xx; requests add the
        # address and length. Stay word-aligned and well under the server's limit.
        self.max_read = max(64, min(0x10000, (packet - 16) // 2) & ~3)
        self.max_write = max(64, min(0x10000, (packet - 48) // 2) & ~3)
        self.rsp.status()   # QEMU halts on connect; OpenOCD reports why it is halted

    def close(self):
        self.rsp.close()

    def read(self, addr: int, length: int) -> bytes:
        out = bytearray()
        while length:
            n = min(length, self.max_read)
            out += self.rsp.read_memory(addr, n)
            addr += n
            length -= n
        return bytes(out)

    def write(self, addr: int, data: bytes):
        for off in range(0, len(data), self.max_write):
            self.rsp.write_memory(addr + off, data[off:off + self.max_write])

    def u32(self, addr: int) -> int:
        return struct.unpack("<I", self.read(addr, 4))[0]

    def reset_halt(self, cmd: str):
        out = self.rsp.monitor(cmd).strip()
        # QEMU applies a reset request from its main loop, a moment after the reply; poll
        # until the PC reads as the reset vector. OpenOCD's Cortex-A reset halt can stop a
        # few instructions in, which is fine: the stub sets up everything it needs.
        deadline = time.time() + 3
        pc = self.rsp.read_register(GdbRsp.REG_PC)
        while pc != XIP_BASE and time.time() < deadline:
            time.sleep(0.05)
            pc = self.rsp.read_register(GdbRsp.REG_PC)
        log(f"reset-halt ({cmd!r}): PC={pc:#010x}" + (f"  [{out}]" if out else ""))


class Flasher:
    """The stub loaded into RAM, and the flash operations built on its commands."""

    def __init__(self, target: Target, image: bytes, flash_size: int):
        self.t = target
        self.image = image
        self.flash_size = flash_size
        hdr = struct.unpack_from("<12I", image, HEADER_OFFSET)
        self.h = dict(zip(HEADER_FIELDS, hdr))
        if self.h["magic"] != FLASHER_MAGIC or self.h["version"] != FLASHER_VERSION:
            raise FlashError("flasher.bin is not a flasher image this script understands "
                             f"(magic {self.h['magic']:#x}, version {self.h['version']})")
        self.flags = 0
        self.breakpoints = []

    # -- loading and running --------------------------------------------------------

    def load(self):
        h = self.h
        t0 = time.time()
        self.t.write(h["load_addr"], self.image)
        self.t.write(h["bss_start"], bytes(h["bss_end"] - h["bss_start"]))
        if self.t.read(h["load_addr"], len(self.image)) != self.image:
            raise FlashError(f"the stub did not read back from RAM at {h['load_addr']:#x}: is "
                             "the CPU halted, and is that RAM writable?")
        # A breakpoint on both exits. On OpenOCD the stub's own bkpt already halts the core,
        # so these are belt and braces there; QEMU turns a guest bkpt into an exception, so
        # it needs them. Hardware first (nothing patched into RAM), software if refused.
        for addr in (h["done"], h["fault"]):
            for hw in (True, False):
                if self.t.rsp.try_breakpoint(addr, hardware=hw):
                    self.breakpoints.append((addr, hw))
                    break
        if self.call(CMD_PING) != FLASHER_VERSION:
            raise FlashError("the stub ran but did not answer PING correctly")
        log(f"stub loaded at {h['load_addr']:#x} ({len(self.image)} bytes, "
            f"{time.time() - t0:.2f} s), buffer {h['buf']:#x} +{h['buf_size']:#x}")

    def unload(self):
        for addr, hw in self.breakpoints:
            self.t.rsp.clear_breakpoint(addr, hardware=hw)
        self.breakpoints = []

    def call(self, cmd: int, addr: int = 0, length: int = 0, buf: int = 0, arg: int = 0,
             timeout: float | None = None) -> int:
        h, rsp = self.h, self.t.rsp
        self.t.write(h["mailbox"], struct.pack("<8I", cmd, addr, length, buf, arg, self.flags,
                                               STATUS_UNSET, 0))
        rsp.write_register(GdbRsp.REG_CPSR, CPSR_SVC_MASKED)
        rsp.write_register(GdbRsp.REG_SP, h["stack_top"])
        rsp.write_register(GdbRsp.REG_PC, h["entry"])
        rsp.cont()
        try:
            rsp.wait_stop(timeout=timeout or self.t.timeout)
        except (TimeoutError, OSError):
            rsp.interrupt()
            rsp.wait_stop(timeout=5)
            pc = rsp.read_register(GdbRsp.REG_PC)
            raise FlashError(f"command {cmd} did not finish in time; halted it at PC={pc:#x}")
        pc = rsp.read_register(GdbRsp.REG_PC)
        if pc == h["fault"]:
            vec, lr, spsr = struct.unpack("<3I", self.t.read(h["mailbox"] + MB_FAULT, 12))
            raise FlashError(f"stub took a {VECTOR_NAMES.get(vec, vec)} exception "
                             f"(lr={lr:#x}, spsr={spsr:#x}) running command {cmd}")
        if pc != h["done"]:
            raise FlashError(f"command {cmd} stopped at unexpected PC={pc:#x}")
        status, result = struct.unpack("<2I", self.t.read(h["mailbox"] + MB_STATUS, 8))
        if status != 0:
            raise FlashError(f"command {cmd} at {addr:#x} failed: "
                             f"{STATUS_NAMES.get(status, hex(status))}")
        return result

    # -- flash operations -------------------------------------------------------------

    def jedec_id(self) -> int:
        return self.call(CMD_ID)

    def status_reg(self) -> int:
        return self.call(CMD_RDSR)

    def xip(self):
        self.call(CMD_XIP)

    def read(self, addr: int, length: int, progress=None) -> bytes:
        out = bytearray()
        step = self.h["buf_size"]
        while length:
            n = min(step, length)
            self.call(CMD_READ, addr, n, self.h["buf"])
            out += self.t.read(self.h["buf"], n)
            addr += n
            length -= n
            if progress:
                progress(len(out))
        return bytes(out)

    def crcs(self, addr: int, length: int, granule: int = SECTOR) -> list[int]:
        """zlib CRC-32 of every granule in [addr, addr+length), computed by the stub."""
        out = []
        per_call = (self.h["buf_size"] // 4) * granule
        while length:
            n = min(per_call, length)
            count = self.call(CMD_CRC, addr, n, self.h["buf"], granule, timeout=600)
            out += struct.unpack(f"<{count}I", self.t.read(self.h["buf"], count * 4))
            addr += n
            length -= n
        return out

    def erase(self, addr: int, size: int):
        self.call(CMD_ERASE_64K if size == BLOCK else CMD_ERASE_4K, addr, timeout=120)

    def program(self, addr: int, data: bytes) -> int:
        self.t.write(self.h["buf"], data)
        return self.call(CMD_PROGRAM, addr, len(data), self.h["buf"], timeout=300)

    def check_read_path(self):
        """Prove a read through the stub returns what the CPU sees through the XIP window.

        The one stub behaviour the firmware does not demonstrate on silicon is the byte order
        of a 32-bit SPIBSC read (flasher.c's header comment). Compare against XIP at a few
        places likely to hold varied data; if 32-bit reads disagree and 8-bit ones agree, use
        8-bit from here on. Disagreeing either way means nothing read can be trusted."""
        probes = [0x0, 0x10000, 0x400000, self.flash_size - 0x10000]
        probes = [p for p in probes if p + 0x400 <= self.flash_size]
        self.xip()
        xip = {p: self.t.read(XIP_BASE + p, 0x400) for p in probes}
        informative = any(len(set(v)) > 1 for v in xip.values())
        for flags in (0, FLAG_BYTEWISE):
            self.flags = flags
            if all(self.read(p, 0x400) == xip[p] for p in probes):
                mode = "8-bit" if flags else "32-bit"
                if not informative:
                    log("read path: flash looks blank at every probe, so the byte order of "
                        "reads could not be confirmed; using 32-bit transfers")
                else:
                    log(f"read path: stub reads match the XIP window ({mode} transfers)")
                return
        raise FlashError("reads through the stub do not match the XIP window in either "
                         "transfer width: not trusting this setup with a write")


# -- image checks ------------------------------------------------------------------------

def base_loader_problems(data: bytes) -> list[str]:
    """Why the first 64 KiB of an image is not a plausible IC-7300 base loader (empty: it is).

    Checks what notes/base-loader.md establishes for every release: flash 0 is an ARM vector
    table of eight `ldr pc, [pc, #imm]`, and the loader holds the two slot addresses it picks
    the firmware body from. A dump of a radio, a stock release's first 64 KiB and the
    rehearsal's images all pass; a slot-only file, an erased region or a byte-swapped image
    does not."""
    problems = []
    if len(data) < BASE_LOADER_LEN:
        return [f"only {len(data)} bytes, a base loader is {BASE_LOADER_LEN}"]
    head = data[:BASE_LOADER_LEN]
    vectors = struct.unpack_from("<8I", head)
    if not all((v & 0xFFFFF000) == 0xE59FF000 for v in vectors):
        problems.append("does not start with an ARM vector table (8 x ldr pc, [pc, #imm])")
    for slot in (0x18010000, 0x18400000):
        if struct.pack("<I", slot) not in head:
            problems.append(f"has no reference to slot address {slot:#x}")
    if head.count(0xFF) == len(head):
        problems.append("is all 0xFF (erased)")
    return problems


def check_backup(path: str | None, flash_size: int, forced: bool) -> None:
    if forced:
        log("backup check skipped (--i-have-a-backup)")
        return
    if not path:
        raise FlashError("refusing to write without a backup: run `dump` first and pass it "
                         "with --backup, or say --i-have-a-backup")
    p = Path(path)
    side = p.with_name(p.name + ".sha256")
    if not p.is_file() or p.stat().st_size != flash_size:
        raise FlashError(f"--backup {p}: not a full {flash_size}-byte dump")
    if not side.is_file():
        raise FlashError(f"--backup {p}: no {side.name} next to it (made by `dump`)")
    want = side.read_text().split()[0]
    got = hashlib.sha256(p.read_bytes()).hexdigest()
    if want != got:
        raise FlashError(f"--backup {p}: SHA-256 does not match {side.name}; the dump changed")
    log(f"backup {p} ok (sha256 {got[:16]}...)")


# -- commands ----------------------------------------------------------------------------

def open_flash(args) -> tuple[Target, Flasher]:
    t = Target(args.target, args.timeout)
    if args.no_reset:
        log("not resetting (--no-reset): assumes the CPU is halted with MMU and caches off")
    else:
        t.reset_halt(args.reset_cmd)
    f = Flasher(t, Path(args.stub).read_bytes(), args.flash_size)
    f.load()
    jid = f.jedec_id()
    sr = f.status_reg()
    log(f"flash: JEDEC ID {jid >> 16:02X} {(jid >> 8) & 0xFF:02X} {jid & 0xFF:02X}, "
        f"status {sr:#04x}")
    if jid in (0, 0xFFFFFF):
        raise FlashError("no flash answered (ID all 0s or 1s): check power and wiring")
    if jid != EXPECTED_ID and not args.any_flash:
        raise FlashError(f"expected an EN25Q64 (ID {EXPECTED_ID:06X}); pass --any-flash "
                         "only if you know this part is compatible")
    return t, f


def finish(t: Target, f: Flasher):
    """Leave the flash readable as memory and the target halted, breakpoints removed."""
    try:
        f.xip()
    finally:
        f.unload()
        t.close()


def cmd_id(args, t, f):
    return 0


def cmd_dump(args, t, f):
    length = args.len if args.len is not None else args.flash_size - args.addr
    f.check_read_path()
    t0 = time.time()
    last = [0.0]

    def progress(done):
        if time.time() - last[0] > 2 or done == length:
            last[0] = time.time()
            log(f"  {done:#09x}/{length:#09x}  {human_rate(done, time.time() - t0)}")

    data = f.read(args.addr, length, progress)
    elapsed = time.time() - t0
    # Read it twice, cheaply: the stub's CRC of each sector against the file's. A dump is
    # the thing every later step trusts, so a transfer error has to show here.
    bad = [i for i, (a, b) in enumerate(zip(f.crcs(args.addr, length), sector_crcs(data)))
           if a != b]
    if bad:
        raise FlashError(f"dump does not match the flash's own CRC at {len(bad)} sectors "
                         f"(first {args.addr + bad[0] * SECTOR:#x}); dump again")
    out = Path(args.out)
    out.write_bytes(data)
    digest = hashlib.sha256(data).hexdigest()
    out.with_name(out.name + ".sha256").write_text(f"{digest}  {out.name}\n")
    log(f"dumped {length} bytes from {args.addr:#x} to {out} in {elapsed:.1f} s "
        f"({human_rate(length, elapsed)}), sha256 {digest}")
    return 0


def sector_crcs(data: bytes) -> list[int]:
    return [zlib.crc32(data[i:i + SECTOR]) for i in range(0, len(data), SECTOR)]


def load_image(args) -> bytes:
    data = Path(args.image).read_bytes()
    if args.addr % SECTOR or len(data) % SECTOR:
        raise FlashError(f"address and length must be multiples of {SECTOR:#x} "
                         f"(got {args.addr:#x}, {len(data):#x})")
    if args.addr + len(data) > args.flash_size:
        raise FlashError("image runs past the end of the flash")
    return data


def preflight_write(args) -> bytes:
    """Every check on the files, done before the target is touched."""
    data = load_image(args)
    if args.addr == 0:
        problems = base_loader_problems(data)
        if problems and not args.force_image:
            raise FlashError("refusing: this image would replace the base loader, and its "
                             "first 64 KiB " + "; ".join(problems) +
                             " (--force-image to override)")
        for p in problems:
            log(f"WARNING (--force-image): first 64 KiB {p}")
    check_backup(args.backup, args.flash_size, args.i_have_a_backup)
    return data


def cmd_write(args, t, f):
    data = args.data
    f.check_read_path()

    t0 = time.time()
    have = f.crcs(args.addr, len(data))
    want = sector_crcs(data)
    changed = [i for i, (a, b) in enumerate(zip(have, want)) if a != b]
    log(f"compared {len(want)} sectors in {time.time() - t0:.1f} s: {len(changed)} differ")
    if not changed:
        log("flash already matches the image; nothing to write")
        return 0

    # Group changed sectors by 64 KiB block: a block with every sector changed takes one
    # block erase (much faster than sixteen sector erases on the real part), anything less
    # takes sector erases so unchanged sectors are never touched.
    per_block = BLOCK // SECTOR
    blocks: dict[int, list[int]] = {}
    for i in changed:
        blocks.setdefault((args.addr + i * SECTOR) // BLOCK, []).append(i)
    plan = []
    for blk, secs in sorted(blocks.items()):
        whole = (len(secs) == per_block)
        plan.append((blk * BLOCK, whole, secs))
    for base, whole, secs in plan:
        what = "64K block erase" if whole else f"{len(secs)} x 4K sector erase"
        log(f"  plan {base:#08x}: {what}")

    sr = f.status_reg()
    if sr & SR_BP_MASK:
        log(f"status register {sr:#04x} has block protection set; clearing it as the "
            "firmware does before every erase" + (" (skipped: dry run)" if args.dry_run else ""))
        if not args.dry_run:
            f.call(CMD_WRSR, arg=0)
            if f.status_reg() & SR_BP_MASK:
                raise FlashError("block protection would not clear")
    if args.dry_run:
        log(f"dry run: would rewrite {len(changed) * SECTOR} bytes in {len(plan)} blocks")
        return 0

    t0 = time.time()
    written = 0
    for n, (base, whole, secs) in enumerate(plan, 1):
        b0 = time.time()
        pages = 0
        if whole:
            off = base - args.addr
            f.erase(base, BLOCK)
            pages += f.program(base, data[off:off + BLOCK])
        else:
            for i in secs:
                addr = args.addr + i * SECTOR
                f.erase(addr, SECTOR)
                pages += f.program(addr, data[i * SECTOR:(i + 1) * SECTOR])
        check = f.crcs(args.addr + secs[0] * SECTOR, (secs[-1] - secs[0] + 1) * SECTOR)
        bad = [secs[0] + j for j, c in enumerate(check)
               if secs[0] + j in secs and c != want[secs[0] + j]]
        if bad:
            raise FlashError(f"block {base:#x} does not verify after programming (sector "
                             f"{args.addr + bad[0] * SECTOR:#x}). Do NOT power off; run "
                             "write again")
        written += len(secs) * SECTOR
        log(f"  [{n}/{len(plan)}] {base:#08x} {'64K' if whole else f'{len(secs)}x4K'} "
            f"erased, {pages} pages programmed, verified ({time.time() - b0:.2f} s)")
    elapsed = time.time() - t0
    log(f"wrote {written} bytes in {elapsed:.1f} s ({human_rate(written, elapsed)})")
    return verify_image(args, f, data)


def verify_image(args, f: Flasher, data: bytes) -> int:
    t0 = time.time()
    have = f.crcs(args.addr, len(data))
    bad = [args.addr + i * SECTOR for i, (a, b) in enumerate(zip(have, sector_crcs(data)))
           if a != b]
    if bad:
        log(f"VERIFY FAILED: {len(bad)} sectors differ, first at {bad[0]:#x}")
        return 1
    # The last word goes to the path the CPU boots through: the XIP window.
    f.xip()
    n = min(len(data), 0x1000)
    if f.t.read(XIP_BASE + args.addr, n) != data[:n]:
        log("VERIFY FAILED: the XIP window does not show what the stub reads")
        return 1
    log(f"verify ok: {len(data)} bytes at {args.addr:#x} match ({time.time() - t0:.1f} s)")
    return 0


def cmd_verify(args, t, f):
    data = load_image(args)
    f.check_read_path()
    return verify_image(args, f, data)


def cmd_erase(args, t, f):
    if args.dry_run:
        log(f"dry run: would erase {args.len:#x} bytes at {args.addr:#x}")
        return 0
    addr, end = args.addr, args.addr + args.len
    while addr < end:
        size = BLOCK if addr % BLOCK == 0 and end - addr >= BLOCK else SECTOR
        f.erase(addr, size)
        addr += size
    log(f"erased {args.len:#x} bytes at {args.addr:#x}")
    return 0


def cmd_reboot(args):
    t = Target(args.target, args.timeout)
    out = t.rsp.monitor(args.run_cmd).strip()
    # Detaching lets QEMU run again; OpenOCD's `reset run` already has. Either way the
    # debugger leaves no breakpoint behind.
    t.rsp.send_packet("D")
    t.rsp.read_packet()
    t.close()
    log(f"target reset and running ({args.run_cmd!r})" + (f"  [{out}]" if out else ""))
    return 0


def int_arg(s: str) -> int:
    return int(s, 0)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--target", default="127.0.0.1:3333",
                    help="GDB server: OpenOCD's (default 127.0.0.1:3333) or QEMU's -gdb port")
    ap.add_argument("--reset-cmd", default="reset halt",
                    help="monitor command that resets and halts the CPU (OpenOCD: "
                         "'reset halt', the default; QEMU: 'system_reset')")
    ap.add_argument("--run-cmd", default="reset run",
                    help="monitor command for `reboot` (OpenOCD: 'reset run'; QEMU: "
                         "'system_reset')")
    ap.add_argument("--no-reset", action="store_true",
                    help="skip the reset-halt (expert: the CPU must already be halted with "
                         "MMU and caches off)")
    ap.add_argument("--stub", default=str(STUB))
    ap.add_argument("--flash-size", type=int_arg, default=FLASH_SIZE)
    ap.add_argument("--timeout", type=float, default=30.0,
                    help="seconds to wait for one stub command (erase and CRC get more)")
    ap.add_argument("--any-flash", action="store_true",
                    help="accept a flash ID other than the EN25Q64's")
    ap.add_argument("--dry-run", action="store_true",
                    help="write/erase: do everything except erase and program")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("id")
    p = sub.add_parser("dump")
    p.add_argument("out")
    p.add_argument("--addr", type=int_arg, default=0)
    p.add_argument("--len", type=int_arg)
    for name in ("write", "verify"):
        p = sub.add_parser(name)
        p.add_argument("image")
        p.add_argument("--addr", type=int_arg, default=0)
        if name == "write":
            # Also accepted after the subcommand; SUPPRESS keeps the subparser's default
            # from overwriting a --dry-run given before it.
            p.add_argument("--dry-run", action="store_true", default=argparse.SUPPRESS)
            p.add_argument("--backup", help="a full dump of this radio made by `dump`")
            p.add_argument("--i-have-a-backup", action="store_true")
            p.add_argument("--force-image", action="store_true",
                           help="write at 0 even if the image does not look like a base loader")
    p = sub.add_parser("erase")
    p.add_argument("--dry-run", action="store_true", default=argparse.SUPPRESS)
    p.add_argument("--addr", type=int_arg, required=True)
    p.add_argument("--len", type=int_arg, required=True)
    p.add_argument("--backup")
    p.add_argument("--i-have-a-backup", action="store_true")
    sub.add_parser("reboot")
    args = ap.parse_args(argv)

    try:
        if args.cmd == "reboot":
            return cmd_reboot(args)
        if args.cmd == "write":
            args.data = preflight_write(args)
        if args.cmd == "erase":
            if args.addr % SECTOR or args.len % SECTOR or args.addr + args.len > args.flash_size:
                raise FlashError("erase range must be 4 KiB aligned and inside the flash")
            check_backup(args.backup, args.flash_size, args.i_have_a_backup)
        t, f = open_flash(args)
        try:
            return {"id": cmd_id, "dump": cmd_dump, "write": cmd_write, "verify": cmd_verify,
                    "erase": cmd_erase}[args.cmd](args, t, f)
        finally:
            finish(t, f)
    except (FlashError, GdbRspError, OSError) as e:
        log(f"ERROR: {e}")
        return 2


if __name__ == "__main__":
    sys.exit(main())
