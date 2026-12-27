#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Convert neutral C55x boot-table JSON to an address-correct ELF32 container."""

import argparse
import json
from pathlib import Path
import struct


U32_MAX = (1 << 32) - 1
WORD_ADDR_MAX = U32_MAX // 2
SHN_ABS = 0xFFF1
ELF_HEADER = struct.Struct("<16sHHIIIIIHHHHHH")
PROGRAM_HEADER = struct.Struct("<IIIIIIII")
SECTION_HEADER = struct.Struct("<IIIIIIIIII")
SYMBOL = struct.Struct("<IIIBBH")


def integer(value, name, maximum):
    # bool is an int in Python, but is not an address or payload word in JSON.
    if type(value) is not int or not 0 <= value <= maximum:
        raise ValueError(f"{name} must be an integer in 0..{maximum}")
    return value


def validate(document, machine):
    integer(machine, "machine", 0xFFFF)
    if not isinstance(document, dict):
        raise ValueError("input must be a JSON object")
    if not isinstance(document.get("image"), str):
        raise ValueError("image must be a string label")
    if type(document.get("word_bits")) is not int or document["word_bits"] != 16:
        raise ValueError("word_bits must be 16")
    integer(document.get("entry_word"), "entry_word", WORD_ADDR_MAX)
    sections = document.get("sections")
    if not isinstance(sections, list):
        raise ValueError("sections must be a list")
    # Keep ordinary ELF indexes; extended section numbering is unnecessary here.
    if len(sections) + 4 >= 0xFF00:
        raise ValueError("too many sections for ordinary ELF32 section indexes")
    for index, section in enumerate(sections):
        name = f"sections[{index}]"
        if not isinstance(section, dict):
            raise ValueError(f"{name} must be an object")
        addr = integer(section.get("addr_word"), f"{name}.addr_word", WORD_ADDR_MAX)
        words = section.get("words")
        if not isinstance(words, list):
            raise ValueError(f"{name}.words must be a list")
        if len(words) * 2 > U32_MAX or (addr + len(words)) * 2 > 1 << 32:
            raise ValueError(f"{name} byte range exceeds ELF32 address space")
        for offset, word in enumerate(words):
            integer(word, f"{name}.words[{offset}]", 0xFFFF)
    regs = document.get("regs", [])
    if not isinstance(regs, list):
        raise ValueError("regs must be a list")
    for index, reg in enumerate(regs):
        if not isinstance(reg, dict):
            raise ValueError(f"regs[{index}] must be an object")
        integer(reg.get("addr"), f"regs[{index}].addr", WORD_ADDR_MAX)
        integer(reg.get("value"), f"regs[{index}].value", 0xFFFF)


def convert(document, machine=0):
    """Return (ELF bytes, JSON-compatible map); never parse a private image."""
    validate(document, machine)
    sections = document["sections"]
    count = len(sections)
    entry = document["entry_word"] * 2
    strtab_index, shstrtab_index = count + 2, count + 3
    names = [f".sec{index:02d}" for index in range(count)]
    shstrtab = bytearray(b"\0")
    name_offsets = {}
    for name in names + [".symtab", ".strtab", ".shstrtab"]:
        name_offsets[name] = len(shstrtab)
        shstrtab.extend(name.encode("ascii") + b"\0")

    data = bytearray(ELF_HEADER.size + count * PROGRAM_HEADER.size)
    headers = [(0,) * 10]  # ELF section zero is the mandatory null section.
    programs = []
    mapped = []
    strtab = bytearray(b"\0")
    symbols = bytearray(SYMBOL.size)

    def append(blob, alignment):
        data.extend(b"\0" * (-len(data) % alignment))
        offset = len(data)
        if offset + len(blob) > U32_MAX:
            raise ValueError("output file exceeds ELF32 offsets")
        data.extend(blob)
        return offset

    def symbol(name, value, size, section_index):
        name_offset = len(strtab)
        strtab.extend(name.encode("ascii") + b"\0")
        # Global NOTYPE symbols give navigation anchors without claiming a type.
        symbols.extend(SYMBOL.pack(name_offset, value, size, 0x10, 0, section_index))

    entry_section = SHN_ABS
    for index, (name, section) in enumerate(zip(names, sections), start=1):
        addr = section["addr_word"] * 2
        words = section["words"]
        payload = struct.pack(f"<{len(words)}H", *words)
        size = len(payload)
        offset = append(payload, 2)
        # Boot tables supply no permissions. RWX keeps both code and data visible.
        headers.append((name_offsets[name], 1, 7, addr, offset, size, 0, 0, 2, 0))
        programs.append((1, offset, addr, addr, size, size, 7, 2))
        symbol(f"sec_{section['addr_word']:x}", addr, size, index)
        if entry_section == SHN_ABS and addr <= entry < addr + size:
            entry_section = index
        mapped.append({"name": name, "addr_word": section["addr_word"],
                       "addr_byte": addr, "end_byte": addr + size,
                       "size_words": len(words), "size_bytes": size})

    symbol("_entry", entry, 0, entry_section)
    offset = append(symbols, 4)
    # Only symbol zero is local: sh_info names the first global symbol.
    headers.append((name_offsets[".symtab"], 2, 0, 0, offset, len(symbols),
                    strtab_index, 1, 4, SYMBOL.size))
    offset = append(strtab, 1)
    headers.append((name_offsets[".strtab"], 3, 0, 0, offset, len(strtab), 0, 0, 1, 0))
    offset = append(shstrtab, 1)
    headers.append((name_offsets[".shstrtab"], 3, 0, 0, offset, len(shstrtab),
                    0, 0, 1, 0))
    shoff = append(b"".join(SECTION_HEADER.pack(*header) for header in headers), 4)

    # EM_NONE is deliberate: this is a navigation container, not a decoder target.
    ident = b"\x7fELF\x01\x01\x01" + b"\0" * 9
    ELF_HEADER.pack_into(data, 0, ident, 2, machine, 1, entry,
                         ELF_HEADER.size if count else 0, shoff, 0,
                         ELF_HEADER.size, PROGRAM_HEADER.size, count,
                         SECTION_HEADER.size, len(headers), shstrtab_index)
    for index, header in enumerate(programs):
        PROGRAM_HEADER.pack_into(data, ELF_HEADER.size + index * PROGRAM_HEADER.size,
                                 *header)

    summary = {"image": document["image"], "word_bits": 16, "machine": machine,
               "entry_word": document["entry_word"], "entry_byte": entry,
               "sections": mapped,
               "regs": [{"addr_word": reg["addr"], "addr_byte": reg["addr"] * 2,
                         "value": reg["value"]} for reg in document.get("regs", [])]}
    return bytes(data), summary


def machine_number(text):
    try:
        return integer(int(text, 0), "machine", 0xFFFF)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="neutral boot-table JSON")
    parser.add_argument("-o", "--output", type=Path, required=True, help="output ELF32")
    parser.add_argument("--machine", type=machine_number, default=0,
                        help="ELF e_machine (decimal or 0x hex; default: 0 / EM_NONE)")
    args = parser.parse_args(argv)
    map_path = args.input.with_suffix(".map.json")
    try:
        paths = [path.resolve() for path in (args.input, args.output, map_path)]
        if len(set(paths)) != 3:
            raise ValueError("input, ELF output, and map output must be different paths")
        document = json.loads(args.input.read_text(encoding="utf-8"))
        elf, summary = convert(document, args.machine)
        map_text = json.dumps(summary, indent=2, sort_keys=True, ensure_ascii=True) + "\n"
        args.output.write_bytes(elf)
        map_path.write_text(map_text, encoding="utf-8")
    except (OSError, UnicodeError, ValueError) as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
