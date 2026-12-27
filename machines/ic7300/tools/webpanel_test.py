#!/usr/bin/env python3
"""The web panel's server side without an emulator: the parts that decide what reaches the radio.

    webpanel_test.py

A second or two, no QEMU. Runs webpanel.py's real handler on a local port against a stand-in
for the Emulator that records what would have gone to the front panel, CI-V and the mic, and
checks:
  1. PTT is a lease: "on" keys once and renewals don't re-key; the watchdog sends "off" when
     the renewals stop; "off" is always obeyed; an "on" older than the page's last request
     is ignored, so a reordered request can't key the radio after the release.
  2. The microphone: a page's short POSTs share one connection to the DSP; a second page gets
     409 while the first is sending and the mic once the first has gone quiet; ?end=1 gives
     it up at once.
  3. /knob reaches the right report byte the right way (pots absolute, encoders relative and
     limited to a safe turn), and GET /knobs reads the pots back.
  4. Static files: the page and its scripts are served; nothing outside the folder is.
The browser end (the page itself) is checked on a running emulator by webpanel_check.py.
Exits 0 when all pass.
"""

from __future__ import annotations

import json
import socket
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import webpanel  # noqa: E402

failures = []


def check(cond, what):
    print(("ok   " if cond else "FAIL ") + what, flush=True)
    if not cond:
        failures.append(what)


class FakeEmu:
    """What the handler needs of an Emulator, recording instead of driving QEMU."""

    def __init__(self, mic_path: Path):
        self.fp_lines: list[str] = []
        self.report = bytearray(32)
        self.report[0x1E], self.report[0x1F] = 77, 200
        self.keyed: list[bool] = []
        self.audio = True
        self.rf = None
        self.mic = webpanel.MicSink(mic_path)
        self.ptt_lease = webpanel.PttLease(self._key)

    def _key(self, on: bool) -> bytes:
        self.keyed.append(on)
        return b"\xfb"

    def fp_raw(self, line: str) -> str:
        self.fp_lines.append(line)
        return "ok"

    def fp_get(self) -> bytes:
        return bytes(self.report)


def request(base, path, body=None, raw=None):
    data = raw if raw is not None else (None if body is None else json.dumps(body).encode())
    try:
        with urllib.request.urlopen(urllib.request.Request(base + path, data=data), timeout=5) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def main():
    tmp = Path(tempfile.mkdtemp(prefix="webpanel-test-"))
    # the DSP's mic socket, as QEMU would listen on it: count connections and bytes
    mic_path = tmp / "mic.sock"
    lsock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    lsock.bind(str(mic_path))
    lsock.listen(4)
    mic = {"conns": 0, "bytes": 0}

    def mic_server():
        while True:
            c, _ = lsock.accept()
            mic["conns"] += 1
            threading.Thread(target=lambda c=c: [mic.__setitem__("bytes", mic["bytes"] + len(d))
                                                 for d in iter(lambda: c.recv(65536), b"")],
                             daemon=True).start()
    threading.Thread(target=mic_server, daemon=True).start()

    emu = FakeEmu(mic_path)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), webpanel.make_handler(emu))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}/"

    # 1. PTT
    request(base, "ptt", {"on": True, "lease": 1, "client": "a", "seq": 1})
    request(base, "ptt", {"on": True, "lease": 1, "client": "a", "seq": 2})
    check(emu.keyed == [True], "PTT: on keys the radio once; a renewal doesn't key it again")
    time.sleep(1.6)
    check(emu.keyed == [True, False], "PTT: the watchdog unkeys when the renewals stop")
    request(base, "ptt", {"on": True, "lease": 3, "client": "a", "seq": 3})
    request(base, "ptt", {"on": False, "client": "a", "seq": 5})
    st, body = request(base, "ptt", {"on": True, "lease": 3, "client": "a", "seq": 4})
    check(emu.keyed == [True, False, True, False] and json.loads(body)["reply"] == "",
          "PTT: an 'on' that arrives after a later 'off' is ignored")
    request(base, "ptt", {"on": True, "lease": 3, "client": "b", "seq": 1})
    check(emu.keyed[-1] is True, "PTT: another page's sequence is its own")
    request(base, "ptt", {"on": False})
    check(emu.keyed[-1] is False, "PTT: 'off' with no sequence (a script) is obeyed")

    # 2. Microphone
    chunk = b"\x01\x00" * 4800
    for _ in range(3):
        st, _ = request(base, "mic.pcm?id=p1", raw=chunk)
    time.sleep(0.2)
    check(st == 200 and mic["conns"] == 1 and mic["bytes"] == 3 * len(chunk),
          f"mic: three posts from one page, one connection ({mic})")
    st, _ = request(base, "mic.pcm?id=p2", raw=chunk)
    check(st == 409, "mic: a second page is refused while the first is sending")
    time.sleep(webpanel.MicSink.IDLE_S + 0.2)
    st, _ = request(base, "mic.pcm?id=p2", raw=chunk)
    check(st == 200 and mic["conns"] == 2, "mic: the second page gets it once the first is quiet")
    request(base, "mic.pcm?id=p2&end=1", raw=b"")
    st, _ = request(base, "mic.pcm?id=p3", raw=chunk)
    check(st == 200, "mic: ?end=1 gives it up at once")
    time.sleep(0.2)
    before = mic["bytes"]
    st, _ = request(base, "mic.pcm?id=p3", raw=b"\x01\x00\x02")
    time.sleep(0.2)
    check(st == 200 and mic["bytes"] - before == 2,
          "mic: an odd-length post sends whole samples only, keeping the stream in step")

    # 3. Knobs
    emu.fp_lines.clear()
    request(base, "knob", {"knob": "af", "v": 300})
    request(base, "knob", {"knob": "rfsql", "v": 16})
    request(base, "knob", {"knob": "pbt-in", "n": -3})
    request(base, "knob", {"knob": "multi", "n": 500})
    request(base, "knob", {"knob": "dial", "n": 25})
    check(emu.fp_lines == ["w 1e ff", "w 1f 10", "add8 1b -3", "add8 1d 100", "add16 18 25"],
          f"knob: pots written, encoders turned and limited ({emu.fp_lines})")
    st, _ = request(base, "knob", {"knob": "volume", "v": 1})
    check(st == 400, "knob: an unknown knob is refused")
    st, body = request(base, "knobs")
    check(json.loads(body) == {"af": 77, "rfsql": 200}, "knobs: the pots read back")

    # 4. Static files
    st, body = request(base, "")
    check(st == 200 and b"app.js" in body, "static: / is the page")
    st, _ = request(base, "app.js")
    check(st == 200, "static: app.js is served")
    for bad in ("../webpanel.py", "..%2Fwebpanel.py", ".hidden.js", "webpanel_test.py"):
        st, _ = request(base, bad)
        check(st == 404, f"static: {bad} is not served")

    srv.shutdown()
    print("PASS" if not failures else f"FAIL: {len(failures)} check(s)")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
