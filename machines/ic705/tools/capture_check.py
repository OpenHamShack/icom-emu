#!/usr/bin/env python3
"""Exercise stock 705E140's Screen Capture through its menus and POWER key.

Creates a fresh SDHC card, saves PNG and/or BMP, extracts the firmware's files
with mtools at the 4 MiB partition offset, and compares decoded RGB pixels with
a QMP screendump. All generated files stay private. QMP uses stdio, so this
check needs neither network sockets nor systemd.

Usage: python3 machines/ic705/tools/capture_check.py
Requires a built QEMU, stock flash.bin and out/dsp.image.bin under private/ic705,
Pillow, NumPy, dosfstools and mtools. Exit 0 means every requested format passes.
SPDX-License-Identifier: GPL-2.0-or-later
"""

from __future__ import annotations

import argparse
import json
import queue
import subprocess
import tempfile
import threading
import time
from pathlib import Path

import numpy as np
from PIL import Image

import build_sdcard
import probe_boot


class Qmp:
    """One bounded QMP request at a time over QEMU's standard I/O."""

    def __init__(self, proc: subprocess.Popen, timeout: float):
        self.proc = proc
        self.timeout = timeout
        self.messages: queue.Queue = queue.Queue()

        def read() -> None:
            try:
                for line in proc.stdout:
                    self.messages.put(json.loads(line))
            finally:
                self.messages.put(None)

        threading.Thread(target=read, daemon=True).start()
        self.receive()
        self.cmd("qmp_capabilities")

    def receive(self) -> dict:
        deadline = time.monotonic() + self.timeout
        while True:
            msg = self.messages.get(timeout=max(0, deadline - time.monotonic()))
            if msg is None:
                raise RuntimeError("QEMU closed QMP; see qemu.log")
            if "event" not in msg:
                if "error" in msg:
                    raise RuntimeError(f"QMP: {msg['error']}")
                return msg

    def cmd(self, execute: str, **arguments):
        self.proc.stdin.write((json.dumps(dict(execute=execute, arguments=arguments)) + "\n").encode())
        self.proc.stdin.flush()
        return self.receive().get("return")


class Panel:
    def __init__(self, q: Qmp, out: Path, timeout: float):
        self.q, self.out, self.timeout = q, out, timeout

    def clock(self) -> int:
        return self.q.cmd("qom-get", path="/machine", property="vclock-ms")

    def wait(self, ms: int) -> None:
        end = self.clock() + ms
        deadline = time.monotonic() + self.timeout
        while self.clock() < end:
            if time.monotonic() > deadline:
                raise TimeoutError(f"guest failed to reach {end} ms")
            time.sleep(0.05)

    def set(self, path: str, prop: str, value) -> None:
        self.q.cmd("qom-set", path=path, property=prop, value=value)

    def key(self, name: str) -> None:
        if name == "POWER":
            self.set("/machine", "power-press", 300)
        else:
            off, bit = {"MENU": (0x33, 3), "EXIT": (0x34, 2)}[name]
            self.set("/machine/subcpu", "status", f"{off:02x}:{1 << bit:02x}")
            self.wait(300)
            self.set("/machine/subcpu", "status", f"{off:02x}:00")
        self.wait(500)

    def tap(self, x: int, y: int) -> None:
        self.set("/machine/touch", "x", x)
        self.set("/machine/touch", "y", y)
        self.set("/machine/touch", "pressed", True)
        self.wait(200)
        self.set("/machine/touch", "pressed", False)
        self.wait(500)

    def shot(self, name: str) -> Path:
        path = self.out / f"{name}.ppm"
        self.q.cmd("screendump", filename=str(path))
        with Image.open(path) as im:
            im.save(path.with_suffix(".png"))
        return path

    def settings(self, first: bool) -> None:
        self.key("MENU")
        self.tap(430, 175)       # SET, page 1
        self.tap(170, 118)       # Function
        if first:
            for _ in range(9):
                self.tap(449, 160)  # Function page 10/10 (remembered until reset)
            self.tap(180, 55)       # Screen Capture [POWER] Switch
            self.tap(150, 118)      # ON

    def main_screen(self) -> None:
        for _ in range(3):
            self.key("EXIT")


def compare(capture: Path, reference: Path) -> dict:
    with Image.open(capture) as im:
        im.load()
        fmt, size = im.format, im.size
        actual = np.asarray(im.convert("RGB"), dtype=np.int16)
    with Image.open(reference) as im:
        expected = np.asarray(im.convert("RGB"), dtype=np.int16)
    if size != (480, 272) or actual.shape != expected.shape:
        raise ValueError(f"wrong dimensions: capture {size}, reference {expected.shape}")
    delta = np.abs(actual - expected)
    # The firmware expands RGB565 by shifting, while VDC5's QMP display
    # scales each channel to 255. White on the card is (248,252,248).
    quantized = expected & np.array([0xf8, 0xfc, 0xf8], dtype=np.int16)
    return dict(file=capture.name, format=fmt, width=size[0], height=size[1],
                bytes=capture.stat().st_size, mean_error=float(delta.mean()),
                max_error=int(delta.max()), changed_pixels=int(np.any(delta, axis=2).sum()),
                quantized_equal=bool(np.array_equal(actual, quantized)))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", type=Path, help="new or empty private evidence directory")
    ap.add_argument("--format", choices=("png", "bmp", "both"), default="both")
    ap.add_argument("--timeout", type=float, default=600, help="wall seconds per guest wait/QMP reply")
    a = ap.parse_args()
    if a.out is None:
        parent = probe_boot.PRIVATE / "capture-check"
        parent.mkdir(parents=True, exist_ok=True)
        a.out = Path(tempfile.mkdtemp(dir=parent))
    a.out = a.out.resolve()
    a.out.mkdir(parents=True, exist_ok=True)
    if any(a.out.iterdir()):
        ap.error("--out must be empty (the check creates its own card)")
    card = a.out / "card.img"
    build_sdcard.build(card, 4096, False, None, None, [])
    qemu = next(p for p in probe_boot.QEMU_CANDIDATES if p.is_file())
    cmd = [str(qemu), "-M", "icom-ic705", "-display", "none", "-serial", "none",
           "-monitor", "none", "-qmp", "stdio", "-kernel", str(probe_boot.PRIVATE / "flash.bin"),
           "-drive", f"if=sd,format=raw,file={card}", *probe_boot.board_args()]
    formats = ["png", "bmp"] if a.format == "both" else [a.format]
    references, after = {}, {}
    with (a.out / "qemu.log").open("w") as log:
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log)
        try:
            q = Qmp(proc, a.timeout)
            panel = Panel(q, a.out, a.timeout)
            panel.wait(15000)
            panel.shot("boot-main")
            for i, fmt in enumerate(formats):
                panel.settings(first=i == 0)
                panel.tap(180, 118)       # Screen Capture File Type
                panel.tap(150, 55 if fmt == "png" else 118)
                panel.shot(f"settings-{fmt}")
                panel.main_screen()
                references[fmt] = panel.shot(f"reference-{fmt}")
                panel.key("POWER")
                panel.shot(f"chooser-{fmt}")
                panel.tap(180, 165)       # SCREEN OFF / CAPTURE > Screen Capture
                panel.wait(4000)
                after[fmt] = panel.shot(f"after-{fmt}")
                print(f"captured {fmt.upper()} at guest {panel.clock()} ms", flush=True)
            q.cmd("quit")
            proc.wait(timeout=20)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
    results = []
    for fmt in formats:
        build_sdcard.mtools("mcopy", f"::/IC-705/Capture/*.{fmt}", str(a.out), img=card)
        files = list(a.out.glob(f"*.{fmt}"))
        # QMP evidence is PNG too; only the firmware's date-named files count.
        files = [f for f in files if f.stem[:8].isdigit()]
        if len(files) != 1:
            raise ValueError(f"expected one firmware {fmt.upper()}, found {files}")
        result = compare(files[0], references[fmt])
        after_result = compare(files[0], after[fmt])
        result["after_mean_error"] = after_result["mean_error"]
        result["after_quantized_equal"] = after_result["quantized_equal"]
        result["ok"] = (result["format"] == fmt.upper() and
                        result["mean_error"] < 1 and result["after_mean_error"] < 1 and
                        result["quantized_equal"] and result["after_quantized_equal"])
        results.append(result)
        print(json.dumps(result), flush=True)
    (a.out / "results.json").write_text(json.dumps(results, indent=2) + "\n")
    print(f"evidence: {a.out}")
    ok = all(r["ok"] for r in results)
    print(f"{'PASS' if ok else 'FAIL'}: IC-705 SD screen capture ({', '.join(formats)})")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
