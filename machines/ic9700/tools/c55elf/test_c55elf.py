# SPDX-License-Identifier: MIT
"""Offline synthetic tests: python3 -m unittest -v (from this directory)."""

import copy
import json
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest

import bt2elf


SCRIPT = Path(__file__).with_name("bt2elf.py")


class ElfReader:
    """Read ELF independently: do not reuse the emitter's layouts or constants."""

    def __init__(self, data):
        self.data = data
        header = struct.unpack_from("<16sHHIIIIIHHHHHH", data)
        (self.ident, self.type, self.machine, self.version, self.entry,
         phoff, shoff, self.flags, ehsize, phsize, phnum, shsize, shnum,
         shstrndx) = header
        assert self.ident == b"\x7fELF\x01\x01\x01" + b"\0" * 9
        assert (ehsize, phsize, shsize) == (52, 32, 40)
        assert shoff % 4 == 0 and shoff + shnum * 40 <= len(data)
        assert phoff + phnum * 32 <= len(data)
        self.programs = []
        for index in range(phnum):
            values = struct.unpack_from("<8I", data, phoff + 32 * index)
            self.programs.append(dict(zip(
                ("type", "offset", "vaddr", "paddr", "filesz", "memsz", "flags", "align"),
                values)))
        self.sections = []
        for index in range(shnum):
            values = struct.unpack_from("<10I", data, shoff + 40 * index)
            section = dict(zip(("name_offset", "type", "flags", "addr", "offset",
                                "size", "link", "info", "align", "entsize"), values))
            assert section["offset"] + section["size"] <= len(data)
            self.sections.append(section)
        strings = self.payload(self.sections[shstrndx])
        for section in self.sections:
            section["name"] = self.string(strings, section["name_offset"])
        self.by_name = {section["name"]: section for section in self.sections}
        table = self.by_name[".symtab"]
        assert table["type"] == 2 and table["entsize"] == 16
        assert table["size"] % 16 == 0
        strings = self.payload(self.sections[table["link"]])
        self.symbols = []
        for offset in range(table["offset"], table["offset"] + table["size"], 16):
            name, value, size, info, other, shndx = struct.unpack_from("<IIIBBH", data, offset)
            self.symbols.append({"name": self.string(strings, name), "value": value,
                                 "size": size, "info": info, "other": other, "shndx": shndx})

    @staticmethod
    def string(data, offset):
        return data[offset:data.index(b"\0", offset)].decode("ascii")

    def payload(self, section):
        return self.data[section["offset"]:section["offset"] + section["size"]]


def synthetic():
    return {"image": "main", "word_bits": 16, "entry_word": 0x1021,
            "regs": [{"addr": 0x15, "value": 0xCAFE}, {"addr": 0x15, "value": 7}],
            "sections": [{"addr_word": 0x1020, "words": [0x1234, 0, 0xFFFF, 0xABCD]},
                         {"addr_word": 0x23456, "words": [0x0102, 0x8000, 0xFF]}]}


class ConverterTests(unittest.TestCase):
    def check_container(self, document, machine=0):
        blob, summary = bt2elf.convert(document, machine)
        elf = ElfReader(blob)
        self.assertEqual((elf.type, elf.machine, elf.version, elf.flags), (2, machine, 1, 0))
        self.assertEqual(elf.entry, document["entry_word"] * 2)
        count = len(document["sections"])
        self.assertEqual(len(elf.sections), count + 4)
        self.assertEqual(len(elf.programs), count)
        self.assertEqual(len(elf.symbols), count + 2)
        self.assertEqual(elf.sections[0]["type"], 0)
        self.assertEqual(elf.by_name[".symtab"]["info"], 1)
        self.assertEqual(elf.sections[elf.by_name[".symtab"]["link"]]["name"], ".strtab")
        self.assertEqual(elf.symbols[0], {"name": "", "value": 0, "size": 0,
                                          "info": 0, "other": 0, "shndx": 0})
        entry_index = 0xFFF1
        for index, source in enumerate(document["sections"]):
            with self.subTest(section=index):
                name = f".sec{index:02d}"
                section = elf.by_name[name]
                segment = elf.programs[index]
                addr = source["addr_word"] * 2
                expected = b"".join(word.to_bytes(2, "little") for word in source["words"])
                self.assertEqual((section["type"], section["flags"], section["align"]), (1, 7, 2))
                self.assertEqual((section["addr"], section["size"]), (addr, len(expected)))
                actual = elf.payload(section)
                self.assertEqual(actual, expected)
                self.assertEqual([int.from_bytes(actual[i:i + 2], "little")
                                  for i in range(0, len(actual), 2)], source["words"])
                self.assertEqual(segment, {"type": 1, "offset": section["offset"],
                                           "vaddr": addr, "paddr": addr,
                                           "filesz": len(expected), "memsz": len(expected),
                                           "flags": 7, "align": 2})
                self.assertEqual(segment["offset"] % 2, addr % 2)
                self.assertEqual(blob[segment["offset"]:segment["offset"] + segment["filesz"]],
                                 expected)
                self.assertEqual(elf.symbols[index + 1], {
                    "name": f"sec_{source['addr_word']:x}", "value": addr,
                    "size": len(expected), "info": 0x10, "other": 0, "shndx": index + 1})
                self.assertEqual(summary["sections"][index], {
                    "name": name, "addr_word": source["addr_word"], "addr_byte": addr,
                    "end_byte": addr + len(expected), "size_words": len(source["words"]),
                    "size_bytes": len(expected)})
                if entry_index == 0xFFF1 and addr <= elf.entry < addr + len(expected):
                    entry_index = index + 1
        self.assertEqual(elf.symbols[-1], {"name": "_entry", "value": elf.entry, "size": 0,
                                         "info": 0x10, "other": 0, "shndx": entry_index})
        self.assertEqual(summary["entry_byte"], elf.entry)
        self.assertEqual(summary["entry_word"], document["entry_word"])
        self.assertEqual(summary["machine"], machine)
        self.assertEqual(summary["image"], document["image"])
        self.assertEqual(summary["word_bits"], 16)
        self.assertEqual(summary["regs"], [
            {"addr_word": reg["addr"], "addr_byte": reg["addr"] * 2, "value": reg["value"]}
            for reg in document.get("regs", [])])
        for name in (".symtab", ".strtab", ".shstrtab"):
            self.assertEqual(elf.by_name[name]["flags"], 0)
        return blob, summary

    def test_synthetic_sections_and_symbols(self):
        self.check_container(synthetic())

    def test_all_payload_words(self):
        document = synthetic()
        document["sections"] = [{"addr_word": 0x8001, "words": list(range(65536))}]
        self.check_container(document)

    def test_empty_section_and_single_word(self):
        document = synthetic()
        document.pop("regs")
        document["entry_word"] = 0
        document["sections"] = [{"addr_word": 0x10, "words": []},
                                {"addr_word": 0, "words": [0xA15E]}]
        self.check_container(document)

    def test_only_empty_section(self):
        document = synthetic()
        document["entry_word"] = 0x10
        document["sections"] = [{"addr_word": 0x10, "words": []}]
        self.check_container(document)

    def test_no_sections(self):
        document = synthetic()
        document["sections"] = []
        self.check_container(document)

    def test_last_word_of_elf32_address_space(self):
        document = synthetic()
        document["entry_word"] = 0x7FFFFFFF
        document["sections"] = [{"addr_word": 0x7FFFFFFF, "words": [0x5678]}]
        self.check_container(document)

    def test_overlap_and_duplicate_addresses_preserve_order(self):
        document = synthetic()
        document["sections"].append({"addr_word": 0x1020, "words": [7, 8]})
        self.check_container(document)

    def test_machine_override_and_determinism(self):
        document = synthetic()
        original = copy.deepcopy(document)
        first = self.check_container(document, 0x1234)
        self.assertEqual(first, bt2elf.convert(document, 0x1234))
        self.assertEqual(document, original)
        for value in (-1, 65536, True, "0"):
            with self.subTest(machine=value), self.assertRaises(ValueError):
                bt2elf.convert(document, value)

    def test_invalid_contract(self):
        edits = [("image", None), ("word_bits", 8), ("word_bits", 16.0),
                 ("entry_word", -1), ("entry_word", 1 << 31), ("entry_word", True),
                 ("sections", None), ("sections", [None]),
                 ("sections", [{"addr_word": -1, "words": []}]),
                 ("sections", [{"addr_word": 1 << 31, "words": []}]),
                 ("sections", [{"addr_word": 0, "words": None}]),
                 ("sections", [{"addr_word": 0, "words": [True]}]),
                 ("sections", [{"addr_word": 0, "words": [1.0]}]),
                 ("sections", [{"addr_word": 0, "words": [-1]}]),
                 ("sections", [{"addr_word": 0, "words": [65536]}]),
                 ("sections", [{"addr_word": 0x7FFFFFFF, "words": [1, 2]}]),
                 ("regs", None), ("regs", [None]),
                 ("regs", [{"addr": -1, "value": 0}]),
                 ("regs", [{"addr": 0, "value": 65536}])]
        for key, value in edits:
            document = synthetic()
            document[key] = value
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                bt2elf.convert(document)
        for key in ("image", "word_bits", "entry_word", "sections"):
            document = synthetic()
            del document[key]
            with self.subTest(missing=key), self.assertRaises(ValueError):
                bt2elf.convert(document)
        with self.assertRaises(ValueError):
            bt2elf.convert([])
        document = synthetic()
        document["sections"] = [{}] * (0xFF00 - 4)
        with self.assertRaisesRegex(ValueError, "too many sections"):
            bt2elf.convert(document)


class CliTests(unittest.TestCase):
    def run_cli(self, source, output, *extra):
        return subprocess.run([sys.executable, str(SCRIPT), str(source), "-o", str(output),
                               *extra], capture_output=True, text=True)

    def test_json_to_elf_and_input_named_sidecar(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "bt.json"
            output = root / "out.elf"
            source.write_text(json.dumps(synthetic()), encoding="utf-8")
            input_bytes = source.read_bytes()
            result = self.run_cli(source, output, "--machine", "0x1234")
            self.assertEqual(result.returncode, 0, result.stderr)
            elf = ElfReader(output.read_bytes())
            self.assertEqual((elf.machine, elf.entry), (0x1234, 0x2042))
            map_path = root / "bt.map.json"
            self.assertEqual(json.loads(map_path.read_text()), bt2elf.convert(synthetic(), 0x1234)[1])
            first = output.read_bytes(), map_path.read_bytes()
            result = self.run_cli(source, output, "--machine", "4660")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(first, (output.read_bytes(), map_path.read_bytes()))
            self.assertEqual(source.read_bytes(), input_bytes)

    def test_invalid_input_and_machine_leave_no_outputs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, output = root / "bt.json", root / "out.elf"
            for contents, extra in (("{", ()), ("[]", ()),
                                    (json.dumps(synthetic()), ("--machine", "65536")),
                                    (json.dumps(synthetic()), ("--machine", "-1"))):
                with self.subTest(contents=contents, extra=extra):
                    source.write_text(contents)
                    result = self.run_cli(source, output, *extra)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertNotIn("Traceback", result.stderr)
                    self.assertFalse(output.exists())
                    self.assertFalse((root / "bt.map.json").exists())

    def test_input_output_path_collisions(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "bt.json"
            source.write_text(json.dumps(synthetic()))
            original = source.read_bytes()
            for output in (source, root / "bt.map.json"):
                with self.subTest(output=output):
                    result = self.run_cli(source, output)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertEqual(source.read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
