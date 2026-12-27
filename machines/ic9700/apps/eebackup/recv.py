#!/usr/bin/env python3
"""Receive an EEBACKUP stream over TCP and write its files to a directory.

    recv.py [--bind 0.0.0.0] [--port 50777] [--once] OUTDIR

Put host=<this machine> and port=<port> in IC-9700\\Apps\\EEBACKUP.CFG and run the app. The stream
is a sequence of "EEBACKUP1 <name> <size>\\n" + <size bytes>, ending with "END\\n"; the manifest
comes last and carries the SHA-256 of every file, which this checks before it says "ok". Plain
TCP: the IC-9700's network has no TLS, so use it on a network you trust.
"""
from __future__ import annotations

import argparse
import hashlib
import re
import socket
from pathlib import Path


def read_line(f) -> bytes:
    line = f.readline(512)
    if not line.endswith(b"\n"):
        raise ValueError("stream ended inside a header")
    return line[:-1]


def receive(conn: socket.socket, outdir: Path, log=print) -> list[str]:
    """Take one stream apart; returns the problems found (empty = every hash matched)."""
    outdir.mkdir(parents=True, exist_ok=True)
    f = conn.makefile("rb")
    got: dict[str, str] = {}
    manifest = b""
    while True:
        hdr = read_line(f)
        if hdr == b"END":
            break
        m = re.fullmatch(rb"EEBACKUP1 ([A-Za-z0-9_.-]{1,48}) (\d+)", hdr)
        if not m:
            raise ValueError(f"bad header {hdr[:80]!r}")
        name, size = m.group(1).decode(), int(m.group(2))
        data = f.read(size)
        if len(data) != size:
            raise ValueError(f"{name}: {len(data)} of {size} bytes")
        (outdir / name).write_bytes(data)
        got[name] = hashlib.sha256(data).hexdigest()
        log(f"{name}: {size} bytes")
        if name.startswith("MANIFEST-"):
            manifest = data
    problems = []
    for line in manifest.decode(errors="replace").splitlines():
        m = re.match(r"file (\S+) size=\d+ crc32=\S+ sha256=([0-9a-f]{64})", line)
        if m and m.group(1) in got and got[m.group(1)] != m.group(2):
            problems.append(f"{m.group(1)}: sha256 differs from the manifest")
    if not manifest:
        problems.append("no manifest received")
    return problems


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("outdir")
    ap.add_argument("--bind", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=50777)
    ap.add_argument("--once", action="store_true", help="exit after one backup")
    a = ap.parse_args()
    srv = socket.create_server((a.bind, a.port))
    print(f"listening on {a.bind}:{a.port}")
    while True:
        conn, peer = srv.accept()
        with conn:
            print(f"connection from {peer[0]}")
            try:
                problems = receive(conn, Path(a.outdir))
            except (ValueError, OSError) as e:
                problems = [str(e)]
        print("ok: every file matches the manifest" if not problems else "PROBLEM: " + "; ".join(problems))
        if a.once:
            return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
