#!/usr/bin/env python3
"""Execute 705E140's SCIF drivers in isolation, using synthetic peer data.

Usage: /path/to/emu-venv/bin/python3 check_scif_drivers.py MAIN_IMAGE

Requires Unicorn and a user-supplied decoded main image loaded at 0x20005000.
This is an isolated driver check, not a radio boot: register storage starts at
zero except PM and SCFSR; the FIFO hook supplies one synthetic received byte.
Interrupts are dispatched explicitly by calling the guest handlers. No firmware
bytes or disassembly are emitted. Keep any firmware inputs in ignored private/.
"""
import argparse
import hashlib
import json
from pathlib import Path

from unicorn import Uc, UC_ARCH_ARM, UC_MODE_ARM, UC_HOOK_MEM_UNMAPPED
from unicorn import UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE
from unicorn.arm_const import (UC_ARM_REG_CPSR, UC_ARM_REG_SP, UC_ARM_REG_LR,
                               UC_ARM_REG_PC, UC_ARM_REG_R0, UC_ARM_REG_R1,
                               UC_ARM_REG_R2)


class Driver:
    def __init__(self, image):
        self.cpu = u = Uc(UC_ARCH_ARM, UC_MODE_ARM)
        u.mem_map(0x20000000, 0xa00000)
        u.mem_write(0x20005000, image)
        u.mem_map(0xe8000000, 0x20000)
        u.mem_map(0xfcfe0000, 0x20000)
        for port in range(1, 12):
            u.mem_write(0xfcfe3300 + 4 * port, b"\xff\xff")
        for channel in (1, 5):
            u.mem_write(0xe8007010 + channel * 0x800, b"\x60\x00")
        self.writes, self.reads, self.rx = [], [], []
        u.hook_add(UC_HOOK_MEM_UNMAPPED, self.map_register)
        u.hook_add(UC_HOOK_MEM_WRITE, self.write)
        u.hook_add(UC_HOOK_MEM_READ, self.read)

    def map_register(self, cpu, access, address, size, value, opaque):
        cpu.mem_map(address & ~4095, 4096)
        return True

    def write(self, cpu, access, address, size, value, opaque):
        self.writes.append((cpu.reg_read(UC_ARM_REG_PC), address, size, value))

    def read(self, cpu, access, address, size, value, opaque):
        self.reads.append(address)
        if address == 0xe800781c:
            cpu.mem_write(address, len(self.rx).to_bytes(2, "little"))
        elif address == 0xe8007814 and self.rx:
            cpu.mem_write(address, bytes([self.rx.pop(0)]))

    def call(self, entry, *arguments):
        u = self.cpu
        u.reg_write(UC_ARM_REG_CPSR, 0x13)
        u.reg_write(UC_ARM_REG_SP, 0x209ff000)
        u.reg_write(UC_ARM_REG_LR, 0x20900000)
        for reg, value in zip((UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2), arguments):
            u.reg_write(reg, value)
        u.emu_start(entry, 0x20900000, count=100000)
        assert u.reg_read(UC_ARM_REG_PC) == 0x20900000, "guest did not return"
        return u.reg_read(UC_ARM_REG_R0)

    def value(self, address, size=2):
        return int.from_bytes(self.cpu.mem_read(address, size), "little")

    def tx(self, address):
        return [value for _, a, _, value in self.writes if a == address]


def check(image):
    assert hashlib.md5(image).hexdigest() == "62fbe39f29bcf0b3cc341b861912047d", "requires stock 705E140"
    tuner = Driver(image)
    tuner.call(0x2010c5c4, 0, 0, 0)  # Build command 0, initialize SCIF1, start TX.
    for _ in range(5):
        tuner.call(0x2010c0a0)
    assert tuner.tx(0xe800780c) == [0xfe, 0xfe, 0, 0, 0xfd]
    assert tuner.value(0xe8007800) == 2
    assert tuner.value(0xe8007804, 1) == 0x67
    assert tuner.value(0xfcfe3410) & 0x3000 == 0x3000
    assert tuner.value(0xfcfe3510) & 0x3000 == 0
    assert tuner.value(0xfcfe3610) & 0x3000 == 0x3000
    assert tuner.value(0xfcfe3a10) & 0x3000 == 0x3000
    for byte in (0xfe, 0xfe, 0, 0, 0xfd):
        tuner.rx = [byte]
        tuner.call(0x2010c134)
    assert bytes(tuner.cpu.mem_read(0x204021c0, 3)) == b"\x01\x00\x00"
    tuner.call(0x2010c874)
    assert tuner.value(0xe8007808) == 0
    assert tuner.value(0xfcfe3410) & 0x3000 == 0
    assert tuner.value(0xfcfe0424, 1) & 0x40
    # The service identifier and payload here are synthetic inputs, not captured traffic.
    diagnostic = Driver(image)
    diagnostic.cpu.mem_write(0x203892db, b"SX-4075 DV Check")
    assert diagnostic.call(0x20021f94) == 0
    assert diagnostic.value(0x2038040e, 1) == 1
    assert diagnostic.value(0xe8009800) == 0x82
    assert diagnostic.value(0xe8009804, 1) == 0xcf
    assert diagnostic.value(0xe8009808) == 0
    assert diagnostic.value(0xfcfe342c) & 0x0e00 == 0x0600
    assert diagnostic.value(0xfcfe352c) & 0x0600 == 0
    assert diagnostic.value(0xfcfe362c) & 0x0600 == 0x0600
    assert diagnostic.value(0xfcfe3a2c) & 0x0600 == 0
    diagnostic.cpu.mem_write(0x203812c0, b"\x40")
    diagnostic.cpu.mem_write(0x205d9f0b, bytes([1, 2, 4, 8, 16, 128]))
    diagnostic.call(0x201fdcc4)
    assert diagnostic.tx(0xe800980c) == [128, 64, 32, 16, 8, 1]
    assert 0xe8009814 not in diagnostic.reads
    diagnostic.call(0x201ff99c)
    assert diagnostic.value(0xe8009808) == 0
    assert diagnostic.value(0xfcfe0424, 1) & 4
    return {
        "result": "PASS: SCIF1 command TX/RX and SCIF5 diagnostic TX/shutdown",
        "scope": "isolated Unicorn execution; synthetic FIFO, no automatic IRQ dispatch",
        "scif1_smr_brr": [2, 0x67], "scif1_tx_command0": tuner.tx(0xe800780c),
        "scif5_smr_brr": [0x82, 0xcf], "scif5_synthetic_tx": diagnostic.tx(0xe800980c),
        "scif1_mmio_writes": [[hex(pc), hex(a), size, hex(v)] for pc, a, size, v in tuner.writes
                              if a >= 0xe8000000],
        "scif5_mmio_writes": [[hex(pc), hex(a), size, hex(v)] for pc, a, size, v in diagnostic.writes
                              if a >= 0xe8000000],
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("main_image", type=Path)
    args = parser.parse_args()
    print(json.dumps(check(args.main_image.read_bytes()), indent=2))
