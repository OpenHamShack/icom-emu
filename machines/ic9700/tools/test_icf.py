"""Run: python3 -m unittest discover -s machines/ic9700/tools -p test_icf.py -v

The optional local fixture stays in ref/. Any file outputs live in ignored
scratch/ and are removed when each CLI test finishes.
"""
import hashlib
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import icf

REPO = Path(__file__).resolve().parents[3]
SAMPLE = REPO / "ref" / "saved.icf"
SCRIPT = Path(icf.__file__).resolve()


def checksum(data):
    """Compute independently from wire bytes, including addresses and lengths."""
    records = data.split(b"\r\n")[4:-2]
    return hashlib.md5(bytes.fromhex("33 99 11 33 39 13") + b"".join(
        bytes.fromhex(line.decode("ascii")) for line in records
    )).hexdigest().upper().encode("ascii")


class CodecTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Deterministic synthetic data, with no reference to radio bytes.
        cls.image = bytes((i * 29 + (i >> 8)) & 255 for i in range(0x39200))
        cls.encoded = icf.encode(cls.image)

    def test_synthetic_round_trip(self):
        self.assertEqual(icf.decode(self.encoded), self.image)
        self.assertEqual(icf.encode(icf.decode(self.encoded)), self.encoded)
        lines = self.encoded.split(b"\r\n")
        self.assertEqual(len(self.encoded), 555801)
        self.assertEqual(lines[:4], [b"39130001", b"#Comment=", b"#MapRev=7",
                                     b"#EtcData=00000000"])
        for index, line in enumerate(lines[4:-2]):
            record = bytes.fromhex(line.decode("ascii"))
            self.assertEqual(record[:5], (index * 32).to_bytes(4, "big") + b"\x20")
            self.assertEqual(record[5:], self.image[index * 32:(index + 1) * 32])
        self.assertEqual(lines[-2], b"#CD=" + checksum(self.encoded))

    def test_bad_cd(self):
        lines = self.encoded.split(b"\r\n")
        lines[-2] = b"#CD=" + b"0" * 32
        self.assertNotEqual(checksum(self.encoded), b"0" * 32)
        with self.assertRaisesRegex(ValueError, "#CD MD5 mismatch"):
            icf.decode(b"\r\n".join(lines))

    def test_payload_corruption(self):
        lines = self.encoded.split(b"\r\n")
        lines[4] = lines[4][:10] + b"FF" + lines[4][12:]
        with self.assertRaisesRegex(ValueError, "#CD MD5 mismatch"):
            icf.decode(b"\r\n".join(lines))

    def test_bad_records(self):
        for replacement, message in (
            (b"00000020" + self.encoded.split(b"\r\n")[4][8:], "expected offset"),
            (b"000000001F" + b"00" * 32, "expected length"),
            (b"0000000020" + b"GG" * 32, "hex characters"),
            (b"0000000020" + b"00" * 31, "hex characters"),
        ):
            with self.subTest(message=message, replacement=replacement[:10]):
                lines = self.encoded.split(b"\r\n")
                lines[4] = replacement
                with self.assertRaisesRegex(ValueError, message):
                    icf.decode(b"\r\n".join(lines))

    def test_incomplete_or_extra_image(self):
        lines = self.encoded.split(b"\r\n")
        for records in (lines[:4] + lines[5:], lines[:4] + [lines[4]] + lines[4:]):
            with self.assertRaises(ValueError):
                icf.decode(b"\r\n".join(records))
        for image in (self.image[:-1], self.image + b"\0", self.image.ljust(0x40000, b"\0")):
            with self.assertRaisesRegex(ValueError, "image bytes"):
                icf.encode(image)

    def test_bad_headers_and_line_endings(self):
        for old, new in ((b"39130001", b"39120001"),
                         (b"#MapRev=7", b"#MapRev=5"),
                         (b"#EtcData=00000000", b"#EtcData=XYZ00000"),
                         (b"#CD=", b"#XX="),
                         (b"\r\n", b"\n")):
            with self.subTest(header=old):
                with self.assertRaises(ValueError):
                    icf.decode(self.encoded.replace(old, new))

    def test_maprev6_accepted(self):
        # Real radios (E1.50) write #MapRev=6; it is structurally identical to 7.
        self.assertEqual(icf.decode(self.encoded.replace(b"#MapRev=7", b"#MapRev=6")),
                         self.image)
        self.assertIn(b"#MapRev=6\r\n", icf.encode(self.image, map_rev=6))
        with self.assertRaises(ValueError):
            icf.encode(self.image, map_rev=5)

    def test_metadata(self):
        encoded = icf.encode(self.image, comment="synthetic", etc_data=0x1234ABCD)
        self.assertEqual(icf.decode(encoded), self.image)
        self.assertIn(b"#Comment=synthetic\r\n", encoded)
        self.assertIn(b"#EtcData=1234ABCD\r\n", encoded)
        self.assertEqual(checksum(encoded), checksum(self.encoded))
        for comment in ("a\nb", "a\rb", "\N{SNOWMAN}"):
            with self.assertRaises(ValueError):
                icf.encode(self.image, comment=comment)
        for etc_data in (-1, 0x100000000):
            with self.assertRaises(ValueError):
                icf.encode(self.image, etc_data=etc_data)

    def run_cli_round_trip(self, encoded):
        scratch = REPO / "scratch"
        scratch.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="icf-test-", dir=scratch) as directory:
            source = Path(directory) / "saved.icf"
            image = Path(directory) / "image.bin"
            output = Path(directory) / "roundtrip.icf"
            source.write_bytes(encoded)
            for command, src, dst in (("decode", source, image), ("encode", image, output)):
                run = subprocess.run([sys.executable, str(SCRIPT), command, str(src), str(dst)],
                                     capture_output=True, text=True)
                self.assertEqual(run.returncode, 0, run.stderr)
            self.assertEqual(image.read_bytes(), icf.decode(encoded))
            self.assertEqual(len(image.read_bytes()), 0x39200)
            self.assertEqual(output.read_bytes(), encoded)
            source.write_bytes(encoded.replace(b"#CD=", b"#CD=0", 1))
            output.write_bytes(b"keep existing output")
            run = subprocess.run([sys.executable, str(SCRIPT), "decode", str(source), str(output)],
                                 capture_output=True, text=True)
            self.assertEqual(run.returncode, 2)
            self.assertIn("#CD", run.stderr)
            self.assertEqual(output.read_bytes(), b"keep existing output")

    def test_synthetic_cli(self):
        self.run_cli_round_trip(self.encoded)

    @unittest.skipUnless(SAMPLE.is_file(), "local ref/saved.icf not supplied")
    def test_sample_round_trip_and_cd(self):
        sample = SAMPLE.read_bytes()
        image = icf.decode(sample)
        self.assertEqual(len(image), 0x39200)
        self.assertEqual(icf.encode(image), sample)
        self.assertEqual(sample.split(b"\r\n")[-2], b"#CD=" + checksum(sample))
        lines = sample.split(b"\r\n")
        first_digit = b"0" if lines[-2][4:5] != b"0" else b"1"
        lines[-2] = b"#CD=" + first_digit + lines[-2][5:]
        with self.assertRaisesRegex(ValueError, "#CD MD5 mismatch"):
            icf.decode(b"\r\n".join(lines))
        self.run_cli_round_trip(sample)


if __name__ == "__main__":
    unittest.main()
