#!/usr/bin/env python3
"""Build the SDK loader into a selected stock IC-7300 container (emulator only).

    build.py [--fw RELEASE] [stock.dat] [output.dat]

Release selection defaults to HB_FW or fw_release.DEFAULT. Address profiles carry
stock hashes and discovery anchors; all patches are checked before writing. The
loader adds SD Card/MENU entry points and resident-app FUNCTION tiles (ABI v6).
"""

from __future__ import annotations

import argparse
import re
import struct
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SDK = HERE.parent
REPO = SDK.parent
sys.path.insert(0, str(HERE))
from fw_release import Profile, RELEASES  # noqa: E402
sys.path.insert(0, str(REPO / "tools"))
from icom_fw.container import pack, parse  # noqa: E402

# Release-independent menu ids and ABI layout; all stock addresses live in profiles/.
MENU_TILE_COMMAND = 0x37
FUNCTION_COMMANDS = (0x4d, 0x4e, 0x34, 0x24, 0x26, 0x53, 0x08, 0x50, 0x51, 0x0b)
FUNCTION_DOT_ZONES = (0x16e, 0x171)
REGISTRY_ORIG_COUNT = 8
APP_ROW_SLOTS = 14
FORMAT_FLAGS = 0x00010700
LABEL = b"Homebrew Apps\0"
MOV_R4_R0 = struct.pack("<I", 0xe1a04000)

CFLAGS = [
    "-mcpu=cortex-a9", "-marm", "-mfloat-abi=soft", "-Os", "-std=c11", "-Wall", "-Wextra",
    "-ffreestanding", "-fno-builtin", "-nostdlib", "-fno-pic", f"-I{SDK / 'include'}",
]


SOURCES = ["loader.c", "tx.c", "fault.S"]


def compile_loader(work: Path, profile: Profile) -> tuple[bytes, dict[str, int]]:
    elf = work / "loader.elf"
    subprocess.run(["arm-none-eabi-gcc", *CFLAGS, *profile.cflags(work), "-T", str(HERE / "loader.ld"),
                    *(str(HERE / s) for s in SOURCES), "-lgcc", "-o", str(elf)], check=True)
    blob = work / "loader.bin"
    subprocess.run(["arm-none-eabi-objcopy", "-O", "binary", str(elf), str(blob)], check=True)
    nm = subprocess.run(["arm-none-eabi-nm", str(elf)], check=True, capture_output=True,
                        text=True).stdout
    syms = {m.group(2): int(m.group(1), 16)
            for m in (re.match(r"^([0-9a-fA-F]+)\s+\S+\s+(\S+)$", l) for l in nm.splitlines()) if m}
    return blob.read_bytes(), syms


def arm_bl(site: int, target: int) -> bytes:
    off = (target - (site + 8)) >> 2
    assert -(1 << 23) <= off < (1 << 23)
    return struct.pack("<I", 0xeb000000 | (off & 0xffffff))


def build(container_in: Path, container_out: Path, fw: str | None = None) -> Profile:
    profile = Profile(fw)
    a = profile.addresses
    catalog_index = profile.data["catalog_index"]
    stock = container_in.read_bytes()
    body = bytearray(parse(stock).body.decompressed)
    profile.validate(stock, body)  # Refuse the wrong release before compiling or writing.
    FUNCTION_HANDLERS = tuple(a[f"FUNCTION_HANDLERS_{i}"] for i in range(10))
    FUNCTION_ZONE_RECTS = tuple(a[f"FUNCTION_ZONE_RECTS_{i}"] for i in range(11))
    ZONE_COMMAND_COUNT = (a["ZONE_COMMAND_END"] - a["ZONE_COMMAND_TABLE"]) // 4
    work = HERE / "build"
    work.mkdir(exist_ok=True)
    loader, syms = compile_loader(work, profile)
    action, idle, inp = syms["hb_menu_action"], syms["hb_idle_hook"], syms["hb_input_hook"]
    audio = syms["hb_audio_hook"]
    menu_draw, menu_cmd = syms["hb_menu_draw"], syms["hb_menu_cmd"]
    txr = syms["hb_txr_hook"]
    dabt, pabt = syms["hb_dabt_entry"], syms["hb_pabt_entry"]
    power = syms["hb_rf_power_hook"]
    assert len(loader) <= 0x10000, "loader outgrew its 64 KB (hb/abi.h's map)"
    print(f"loader.c -> {len(loader)} bytes at {a['LOADER_ADDR']:#x} "
          f"(hb_menu_action {action:#x}, hb_idle_hook {idle:#x})")


    def at(addr: int, n: int) -> bytes:
        return bytes(body[addr - a["BODY_BASE"]:addr - a["BODY_BASE"] + n])

    def put(addr: int, data: bytes) -> None:
        body[addr - a["BODY_BASE"]:addr - a["BODY_BASE"] + len(data)] = data

    def word(addr: int) -> int:
        return struct.unpack("<I", at(addr, 4))[0]

    # Stock identity and hook hashes were checked before compilation.
    assert word(a["MENU_TILE_ENTRY"]) == MENU_TILE_COMMAND and \
        word(a["MENU_TILE_ENTRY"] + 4) == a["MENU_TILE_HANDLER_ORIG"], "command 0x37 entry mismatch"
    assert at(a["FUNCTION_ZONE_ENTRY"], 8) == struct.pack("<2I", a["FUNCTION_ZONE_LIST"], 11), \
        "FUNCTION zone registry mismatch"
    assert at(a["FUNCTION_ZONE_LIST"], 44) == struct.pack("<11I", *FUNCTION_ZONE_RECTS), \
        "FUNCTION zone list mismatch"
    for cmd, handler in zip(FUNCTION_COMMANDS, FUNCTION_HANDLERS):
        assert at(a["COMMAND_TABLE"] + 8 * cmd, 8) == struct.pack("<2I", cmd, handler), \
            f"FUNCTION command {cmd:#x} mismatch"
    for zone in FUNCTION_DOT_ZONES:
        assert 0 < zone < ZONE_COMMAND_COUNT, "FUNCTION dot zone outside the stock table"
        assert word(a["ZONE_COMMAND_TABLE"] + 4 * zone) == 0, "FUNCTION dot zone already used"
    assert at(a["MENU_DOT_ENTRY"], 8) == struct.pack("<2I", 0x38, a["MENU_DOT_HANDLER_ORIG"]), \
        "MENU dot handler mismatch"
    assert word(a["VECTOR_DABT"]) == a["VECTOR_DABT_ORIG"], "data abort vector mismatch -- wrong version?"
    assert word(a["VECTOR_PABT"]) == a["VECTOR_PABT_ORIG"], "prefetch abort vector mismatch -- wrong version?"
    assert word(a["REGISTRY_SD_CARD"]) == REGISTRY_ORIG_COUNT, "SD CARD registry count mismatch"
    assert word(a["REGISTRY_SD_CARD"] + 4) == a["REGISTRY_ORIG_LIST"], "SD CARD registry list mismatch"
    assert a["NEW_LABEL_ADDR"] + len(LABEL) <= a["GAP_END"]
    assert at(a["NEW_CATALOG_RECORD"], a["GAP_END"] - a["NEW_CATALOG_RECORD"]).count(0) == a["GAP_END"] - a["NEW_CATALOG_RECORD"], \
        "padding gap not empty"

    put(a["IDLE_CALL_SITE"], arm_bl(a["IDLE_CALL_SITE"], idle))
    put(a["INPUT_CALL_SITE"], arm_bl(a["INPUT_CALL_SITE"], inp))
    put(a["AUDIO_CALL_SITE"], arm_bl(a["AUDIO_CALL_SITE"], audio))
    put(a["MENU_DRAW_CALL_SITE"], arm_bl(a["MENU_DRAW_CALL_SITE"], menu_draw))
    put(a["MENU_TILE_ENTRY"] + 4, struct.pack("<I", menu_cmd))
    put(a["FUNCTION_DRAW_CALL_SITE"], arm_bl(a["FUNCTION_DRAW_CALL_SITE"], syms["hb_func_draw"]))
    put(a["FUNCTION_ZONE_ENTRY"], struct.pack("<I", syms["g_func_zones"]))
    for slot, cmd in enumerate(FUNCTION_COMMANDS):
        put(a["COMMAND_TABLE"] + 8 * cmd + 4, struct.pack("<I", syms[f"hb_func_cmd_{slot}"]))
    for slot, zone in enumerate(FUNCTION_DOT_ZONES):
        put(a["ZONE_COMMAND_TABLE"] + 4 * zone, struct.pack("<HBB", 0x38, slot, 0))
    put(a["MENU_DOT_ENTRY"] + 4, struct.pack("<I", syms["hb_func_page_cmd"]))
    put(a["TXR_CALL_SITE"], arm_bl(a["TXR_CALL_SITE"], txr))
    put(a["POWER_LOAD_SITE"], arm_bl(a["POWER_LOAD_SITE"], power) + MOV_R4_R0)
    put(a["VECTOR_DABT"], struct.pack("<I", dabt))
    put(a["VECTOR_PABT"], struct.pack("<I", pabt))

    new_list = at(a["REGISTRY_ORIG_LIST"], 4 * REGISTRY_ORIG_COUNT) + struct.pack("<I", 3 | (catalog_index << 16))
    put(a["NEW_LIST_ADDR"], new_list)
    put(a["NEW_LABEL_ADDR"], LABEL)
    put(a["NEW_CATALOG_RECORD"], struct.pack("<5I", action, 0, FORMAT_FLAGS, a["NEW_LABEL_ADDR"], a["NEW_LABEL_ADDR"]))
    put(a["REGISTRY_SD_CARD"], struct.pack("<2I", REGISTRY_ORIG_COUNT + 1, a["NEW_LIST_ADDR"]))

    pad = a["LOADER_ADDR"] - a["BODY_BASE"] - len(body)
    assert pad > 0
    new_body = bytes(body) + bytes(pad) + loader
    out = pack(stock, new_body)
    container_out.write_bytes(out)
    print(f"wrote {container_out} ({len(out)} bytes), IC-7300 {profile.version}")
    return profile


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--fw", choices=RELEASES, help="stock release (default HB_FW or the current release)")
    ap.add_argument("source", nargs="?", type=Path)
    ap.add_argument("output", nargs="?", type=Path)
    args = ap.parse_args()
    profile = Profile(args.fw)
    src, dst = args.source or profile.stock, args.output or profile.output
    dst.parent.mkdir(parents=True, exist_ok=True)
    build(src, dst, profile.version)
