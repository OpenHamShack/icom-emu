#!/usr/bin/env python3
"""Drive a headless Chromium over the DevTools protocol, with nothing but the standard library.

Why: webpanel_check.py needs a real browser on the page (pointer events, Web Audio, a fake
microphone, screenshots at phone and desktop sizes), and this venv has neither Playwright
nor a websocket package; a host may have no route out to install one. The protocol needs
only a websocket client for text frames, which is short enough to keep here.

    with Browser(extra_args=["--use-fake-device-for-media-stream"]) as b:
        b.viewport(390, 844, mobile=True)
        b.goto("http://127.0.0.1:18731/")
        b.eval("document.title")
        b.screenshot("phone.png")
"""

from __future__ import annotations

import base64
import json
import os
import shutil
import socket
import struct
import subprocess
import tempfile
import time
import urllib.request


class WebSocket:
    """A client for text frames, enough for CDP (RFC 6455; no extensions)."""

    def __init__(self, url: str):
        assert url.startswith("ws://")
        hostport, _, path = url[5:].partition("/")
        host, _, port = hostport.partition(":")
        self.sock = socket.create_connection((host, int(port or 80)), timeout=30)
        key = base64.b64encode(os.urandom(16)).decode()
        self.sock.sendall((f"GET /{path} HTTP/1.1\r\nHost: {hostport}\r\nUpgrade: websocket\r\n"
                           f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\n"
                           "Sec-WebSocket-Version: 13\r\n\r\n").encode())
        head = b""
        while b"\r\n\r\n" not in head:
            head += self.sock.recv(1)
        if b" 101 " not in head.split(b"\r\n")[0]:
            raise ConnectionError(head.decode(errors="replace"))

    def _read(self, n: int) -> bytes:
        buf = b""
        while len(buf) < n:
            d = self.sock.recv(n - len(buf))
            if not d:
                raise ConnectionError("websocket closed")
            buf += d
        return buf

    def send(self, text: str) -> None:
        data = text.encode()
        mask = os.urandom(4)
        n = len(data)
        head = bytes([0x81]) + (bytes([0x80 | n]) if n < 126 else
                                bytes([0x80 | 126]) + struct.pack(">H", n) if n < 65536 else
                                bytes([0x80 | 127]) + struct.pack(">Q", n))
        self.sock.sendall(head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))

    def recv(self) -> str:
        msg = b""
        while True:
            b0, b1 = self._read(2)
            n = b1 & 0x7F
            if n == 126:
                n = struct.unpack(">H", self._read(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._read(8))[0]
            payload = self._read(n)
            op = b0 & 0x0F
            if op == 0x9:       # ping
                continue
            if op == 0x8:
                raise ConnectionError("websocket closed")
            msg += payload
            if b0 & 0x80:
                return msg.decode()


class Browser:
    def __init__(self, extra_args=(), chromium=None):
        self.exe = chromium or shutil.which("chromium") or shutil.which("chromium-browser")
        self.extra = list(extra_args)

    def __enter__(self):
        self.profile = tempfile.mkdtemp(prefix="cdp-profile-", dir=os.environ.get("XDG_RUNTIME_DIR"))
        self.proc = subprocess.Popen(
            [self.exe, "--headless=new", "--remote-debugging-port=0", f"--user-data-dir={self.profile}",
             "--no-first-run", "--no-default-browser-check", "--autoplay-policy=no-user-gesture-required",
             *self.extra, "about:blank"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        port_file = os.path.join(self.profile, "DevToolsActivePort")
        t0 = time.time()
        while not os.path.exists(port_file) or not open(port_file).read().strip():
            if time.time() - t0 > 30:
                raise TimeoutError("chromium didn't start")
            time.sleep(0.1)
        port = int(open(port_file).read().split()[0])
        targets = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/json"))
        page = next(t for t in targets if t["type"] == "page")
        self.ws = WebSocket(page["webSocketDebuggerUrl"])
        self.next_id = 0
        self.events: list[dict] = []
        self.call("Page.enable")
        self.call("Runtime.enable")
        return self

    def __exit__(self, *exc):
        self.proc.terminate()
        try:
            self.proc.wait(10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
        shutil.rmtree(self.profile, ignore_errors=True)

    def call(self, method: str, **params) -> dict:
        self.next_id += 1
        my = self.next_id
        self.ws.send(json.dumps({"id": my, "method": method, "params": params}))
        while True:
            m = json.loads(self.ws.recv())
            if m.get("id") == my:
                if "error" in m:
                    raise RuntimeError(f"{method}: {m['error']}")
                return m.get("result", {})
            self.events.append(m)

    def viewport(self, w: int, h: int, mobile=False, scale=None):
        self.call("Emulation.setDeviceMetricsOverride", width=w, height=h, mobile=mobile,
                  deviceScaleFactor=scale or (3 if mobile else 1))
        self.call("Emulation.setTouchEmulationEnabled", enabled=mobile)

    def goto(self, url: str, settle: float = 2.0):
        self.call("Page.navigate", url=url)
        time.sleep(settle)

    def eval(self, expr: str, await_promise=True):
        r = self.call("Runtime.evaluate", expression=expr, awaitPromise=await_promise,
                      returnByValue=True, userGesture=True)
        if "exceptionDetails" in r:
            raise RuntimeError(r["exceptionDetails"].get("exception", {}).get("description")
                               or r["exceptionDetails"])
        return r["result"].get("value")

    def centre(self, selector: str) -> tuple[float, float]:
        """Scroll an element into view and return its centre in viewport pixels."""
        return tuple(self.eval(f"""(()=>{{const e=document.querySelector({json.dumps(selector)});
            e.scrollIntoView({{block:'center'}});const b=e.getBoundingClientRect();
            return [b.left+b.width/2,b.top+b.height/2]}})()"""))

    def mouse(self, kind: str, x: float, y: float, buttons=1):
        self.call("Input.dispatchMouseEvent", type=kind, x=x, y=y, button="left",
                  buttons=buttons if kind != "mouseReleased" else 0, clickCount=1)

    def screenshot(self, path: str, full_page=False):
        params = {"format": "png"}
        if full_page:
            params["captureBeyondViewport"] = True
            m = self.call("Page.getLayoutMetrics")["cssContentSize"]
            params["clip"] = {"x": 0, "y": 0, "width": m["width"], "height": m["height"], "scale": 1}
        data = self.call("Page.captureScreenshot", **params)["data"]
        with open(path, "wb") as f:
            f.write(base64.b64decode(data))
