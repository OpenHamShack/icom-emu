#!/usr/bin/env python3
"""Run the IC-705 emulator headless and serve its screen and controls as a web page.

Why: Brian drives these sessions from his phone, and the Mac app needs a programmatic way to
press keys, touch and tune. This boots the same machine as probe_boot.py and takes the LCD
through QMP screendump. Every control goes through QOM properties the machine already has:
  - touch:      /machine/touch x, y, pressed
  - keys:       /machine/subcpu status, the 16 front-panel key bits in report bytes 51/52
                (0x33/0x34; notes/bring-up.md)
  - MAIN DIAL:  /machine dial (signed counts; 10 Hz each at the default step)
  - knobs:      /machine knob-pbt, knob-af, knob-multi (signed counts, quadrature on port 8)
  - POWER:      /machine power-press (ms of emulated time; the machine releases it)
  - PTT:        /machine ptt (the microphone's PTT line, P5_5)
  - CW key:     /machine key (KEY tip, ADC E; select Straight in CW-KEY SET)
  - RX audio:   /machine/audio af (off, tone:HZ:LEVEL, file:PATH)

    webpanel.py [--bind 127.0.0.1] [--port 8805] [--af tone:1000:0.25] [--sd card.img]
                [--flash flash.bin] [--civ SOCK] [--audio] [--gps LAT,LON[,ALT]] [--no-gps-fix]

CI-V: `--civ SOCK` puts the radio's USB "Serial Port A (CI-V)" on a unix socket at SOCK (the
firmware's own USB stack, enumerated by hw/rza1/usb.c's host stand-in; notes/bring-up.md
"CI-V over USB"). The radio's address is A4. For hamlib, which wants a tty:
`socat pty,link=/tmp/ic705,raw,echo=0 unix-connect:SOCK`, then `rigctl -m 3085 -r /tmp/ic705`.

HTTP API (JSON bodies):
  POST /key    {"on": true|false[, "lease": S]}   hold/release the CW straight key;
               optional wall-clock lease, no minimum hold (CW, BK-IN, CW-KEY SET: Straight)
  GET  /                  the page
  GET  /audio.pcm         speaker audio, s16le mono 48 kHz (--audio)
  GET  /screen.png        the LCD, 480x272
  GET  /controls          the control manifest: keys, touch size, dial, af
  POST /touch  {"x":, "y":[, "hold_ms":]}       a tap
  POST /press  {"key": "M.SCOPE"[, "long": true][, "hold_ms":]} a front-panel key. Holds are
               in the radio's own (emulated) time: 300 ms by default, 1500 ms with "long"
               (M.SCOPE long = full scope screen, short = mini scope).
  POST /dial   {"steps": N}                      turn MAIN DIAL
  POST /knob   {"knob": "PBT"|"AF/RF-SQL"|"MULTI", "steps": N}  turn a knob; returns once
               the turn has been played out (+ = clockwise, the firmware's count going up)
  POST /power  {"hold_ms": N}                    press POWER for N ms of emulated time
               (default 300; 1500 or more is a long press, which switches the radio off)
  POST /gps    {"lat":56.0,"lon":-3.2,"alt":50,"fix":true} position/fix
  POST /af     {"spec": "tone:1000:0.25"}        change the receive-audio source
  POST /ptt    {"on": true|false[, "lease": S]}   hold or release the microphone PTT. With
               "lease" the PTT lets go by itself S seconds (wall clock) after the last "on",
               so a page that vanishes mid-transmission stops transmitting; the page's button
               renews it while held. Without it, PTT stays down until "off". A press is held
               at least PTT_MIN_MS of emulated time, longer than the firmware's debounce.

There is no authentication, so bind to a private network address (the default) or localhost,
never to the LAN. The radio takes about 110 s of host time to reach its main screen under
-icount. The page shows whatever is on the LCD meanwhile.
"""

from __future__ import annotations

import argparse
import io
import json
import math
import queue
import socket
import shlex
import signal
import subprocess
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from PIL import Image

import probe_boot

# Front-panel keys in the sub CPU's report: (byte offset, bit). Bit set = held. From the
# firmware's front-check table (0x202da0a6) and key-code table (0x202e2a66), notes/bring-up.md.
KEYS = {
    "PBT PUSH": (0x33, 0), "MULTI PUSH": (0x33, 1), "RIT/ΔTX": (0x33, 2), "MENU": (0x33, 3),
    "AF/RF-SQL PUSH": (0x33, 4), "CALL/DR": (0x33, 5), "VOX/BK-IN": (0x33, 6),
    "FUNCTION": (0x33, 7),
    "M.SCOPE": (0x34, 0), "QUICK": (0x34, 1), "EXIT": (0x34, 2), "SPEECH/LOCK": (0x34, 3),
    "AUTO TUNE": (0x34, 4), "SCAN": (0x34, 5), "MPAD": (0x34, 6), "XFC": (0x34, 7),
}
LCD_W, LCD_H = 480, 272
# The three rotary encoders (machine properties, signed counts) and how long one count
# takes to play out on the pins in emulated ms (ic705.c: 5 ms an edge; 2 edges a count for
# PBT and AF/RF-SQL, 4 for MULTI). A request waits that long so turns stay in order.
KNOBS = {"PBT": ("knob-pbt", 10), "AF/RF-SQL": ("knob-af", 10), "MULTI": ("knob-multi", 20)}
KNOB_MAX = 1000
POWER_LONG_MS = 1500
# Shortest PTT press, emulated ms: 0x201095f8 needs the line held for a count of 35 before it
# asks to transmit, and an "on" then "off" from a script must not fall inside that.
PTT_MIN_MS = 300

PAGE = """<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>IC-705 Emulator</title>
<style>
:root{--bg:#111;--fg:#eee;--btn:#2a2a2a;--btnb:#444}
body{background:var(--bg);color:var(--fg);font:14px system-ui,sans-serif;margin:0;padding:12px}
#lcd{width:100%;max-width:480px;image-rendering:pixelated;border:1px solid #333;touch-action:none;display:block}
.keys{display:flex;flex-wrap:wrap;gap:6px;margin:10px 0;max-width:480px}
button{background:var(--btn);color:var(--fg);border:1px solid var(--btnb);border-radius:6px;padding:8px 10px;font-size:13px}
button:active{background:#555}.row{display:flex;gap:6px;align-items:center;max-width:480px;flex-wrap:wrap}
input{background:#222;color:var(--fg);border:1px solid #444;border-radius:6px;padding:7px;flex:1;min-width:0}
</style></head><body>
<img id="lcd" src="screen.png" alt="IC-705 screen">
<div class="row" style="margin-top:8px">
 <button data-d="-100">&laquo;</button><button data-d="-10">&lsaquo;</button>
 <span>MAIN DIAL</span>
 <button data-d="10">&rsaquo;</button><button data-d="100">&raquo;</button>
</div>
<div class="row" style="margin-top:8px" id="knobs"></div>
<div class="keys" id="keys"></div>
<div class="row"><button id="ptt" style="min-width:90px">PTT</button>
<span style="font-size:12px;color:#999">hold to transmit (5 W max on the battery; into a dummy load, nothing radiates)</span></div>
<div class="row"><button id="key" style="min-width:90px">CW KEY</button>
<span style="font-size:12px;color:#999">CW, BK-IN, CW-KEY SET: Straight; hold for key-down</span></div>
<div class="row"><button id="pwr">POWER</button>
<span style="font-size:12px;color:#999">hold over 0.6 s to switch off (1.5 s press)</span></div>
<div style="font-size:12px;color:#999;max-width:480px">Hold a key over 0.6 s for a long press (e.g. M.SCOPE long = full scope).</div>
<div class="row"><input id="af" placeholder="RX audio: off | tone:1000:0.25 | file:/path.wav">
<button id="afset">Set</button></div>
<div class="row"><button id="sound" aria-pressed="false">Sound</button><span id="snd"></span></div>
<div class="row" style="margin-top:8px">
 <input id="gpslat" type="number" min="-90" max="90" step="any" placeholder="Latitude">
 <input id="gpslon" type="number" min="-180" max="180" step="any" placeholder="Longitude">
 <input id="gpsalt" type="number" min="-10000" max="100000" step="any" value="0" aria-label="Altitude in metres">
 <label><input id="gpsfix" type="checkbox">GPS fix</label><button id="gpsset">Set GPS</button>
</div>
<script>
let chain=Promise.resolve();
const post=(p,b)=>(chain=chain.then(()=>fetch(p,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(b)})).catch(()=>{}));
const lcd=document.getElementById('lcd');
function refresh(){const i=new Image();i.onload=()=>{lcd.src=i.src;setTimeout(refresh,400)};
 i.onerror=()=>setTimeout(refresh,1500);i.src='screen.png?'+Date.now()}
refresh();
lcd.addEventListener('pointerdown',e=>{const r=lcd.getBoundingClientRect();
 post('touch',{x:Math.round((e.clientX-r.left)*480/r.width),y:Math.round((e.clientY-r.top)*272/r.height)})});
lcd.addEventListener('wheel',e=>{e.preventDefault();post('dial',{steps:e.deltaY<0?10:-10})},{passive:false});
document.querySelectorAll('[data-d]').forEach(b=>b.onclick=()=>post('dial',{steps:+b.dataset.d}));
fetch('controls').then(r=>r.json()).then(c=>{const k=document.getElementById('keys');
 c.keys.forEach(n=>{const b=document.createElement('button');b.textContent=n;let t0=0;
  b.onpointerdown=()=>{t0=Date.now()};
  b.onpointerup=()=>post('press',{key:n,long:Date.now()-t0>600});k.appendChild(b)})});
fetch('controls').then(r=>r.json()).then(c=>{const k=document.getElementById('knobs');
 Object.keys(c.knobs||{}).forEach(n=>{const d=document.createElement('div');d.className='row';
  [-5,-1].forEach(v=>{const b=document.createElement('button');b.textContent=v==-5?'\u00ab':'\u2039';b.onclick=()=>post('knob',{knob:n,steps:v});d.appendChild(b)});
  const l=document.createElement('span');l.textContent=n;d.appendChild(l);
  [1,5].forEach(v=>{const b=document.createElement('button');b.textContent=v==5?'\u00bb':'\u203a';b.onclick=()=>post('knob',{knob:n,steps:v});d.appendChild(b)});
  k.appendChild(d)})});
{const p=document.getElementById('pwr');let t0=0;p.onpointerdown=()=>{t0=Date.now()};
 p.onpointerup=()=>post('power',{hold_ms:Date.now()-t0>600?1500:300})}
['ptt','key'].forEach(id=>{const p=document.getElementById(id);let t=null;
 const on=()=>{post(id,{on:true,lease:2});p.style.background='#b00'};
 const off=()=>{if(t){clearInterval(t);t=null;post(id,{on:false});p.style.background=''}};
 p.onpointerdown=e=>{p.setPointerCapture(e.pointerId);on();t=setInterval(on,500)};
 p.onpointerup=off;p.onpointercancel=off;p.onlostpointercapture=off});
document.getElementById('gpsset').onclick=()=>post('gps',{
 lat:+document.getElementById('gpslat').value,lon:+document.getElementById('gpslon').value,
 alt:+document.getElementById('gpsalt').value,fix:document.getElementById('gpsfix').checked});
fetch('controls').then(r=>r.json()).then(c=>{if(c.gps){
 document.getElementById('gpslat').value=c.gps.lat;document.getElementById('gpslon').value=c.gps.lon;
 document.getElementById('gpsalt').value=c.gps.alt;document.getElementById('gpsfix').checked=c.gps.fix}});
document.getElementById('afset').onclick=()=>post('af',{spec:document.getElementById('af').value||'off'});
const RATE = 48000, CHUNK = 480, TARGET = 0.01, LOW = 0, HIGH = 0.03;
let actx = null;
function audioCtx() {
  if (!actx) {
    // Request the stream rate where the browser allows it.
    try { actx = new AudioContext({sampleRate: RATE}); }
    catch (e) { actx = new (window.AudioContext || window.webkitAudioContext)(); }
  }
  return actx;
}
function player(url, label, onStatus) {
  let abort = null, playAt = 0, gaps = 0, got = 0, since = 0, speed = '';
  const scheduled = new Set();
  function clearAudio() {
    for (const n of scheduled) { n.stop(); n.disconnect(); }
    scheduled.clear(); playAt = 0;
  }
  function play(f) {
    const now = actx.currentTime, ahead = playAt - now;
    // how fast the emulator runs, from samples per wall second over ~5 s: below real time the
    // gaps are the emulator's, not the network's, and the label says so
    if (!since) since = now; got += f.length;
    if (now - since > 5) { const r = got / RATE / (now - since); speed = r < 0.95 || r > 1.05 ? ' · emulator at ' + Math.round(r * 100) + '% speed' : ''; got = 0; since = now; }
    // Discard already scheduled old audio when a burst overtakes playback.
    if (ahead > HIGH) clearAudio();
    if (!playAt || playAt - now < LOW) { if (playAt) gaps++; playAt = now + TARGET; }
    const b = actx.createBuffer(1, f.length, RATE); b.copyToChannel(f, 0);
    const n = actx.createBufferSource(); n.buffer = b; n.connect(actx.destination); n.start(playAt);
    scheduled.add(n); n.onended = () => scheduled.delete(n);
    playAt += f.length / RATE;
    const ms = Math.round((playAt - now) * 1000);
    label.textContent = ms + ' ms' + (gaps ? ' · ' + gaps + ' gaps' : '') + speed;
    if (onStatus) onStatus(ms, gaps);
  }
  async function listen(ac) {
    while (abort === ac) {
      try {
        const r = await fetch(url, {signal: ac.signal});
        if (!r.ok) { label.textContent = 'no audio (start with --audio)'; break; }
        const rd = r.body.getReader(); let carry = new Uint8Array(0), acc = new Float32Array(CHUNK), n = 0;
        for (;;) {
          const {value, done} = await rd.read(); if (done) break;
          let u = value; if (carry.length) { u = new Uint8Array(carry.length + value.length); u.set(carry); u.set(value, carry.length); }
          const whole = u.length & ~1, dv = new DataView(u.buffer, u.byteOffset, whole);
          for (let i = 0; i < whole; i += 2) { acc[n++] = dv.getInt16(i, true) / 32768; if (n === CHUNK) { play(acc); acc = new Float32Array(CHUNK); n = 0; } }
          carry = u.slice(whole);
        }
      } catch (e) { if (abort !== ac) return; }
      clearAudio(); label.textContent = 'reconnecting'; await new Promise(r => setTimeout(r, 1000));
    }
  }
  return {
    get on() { return !!abort; },
    async start() { audioCtx(); await actx.resume(); playAt = 0; gaps = 0; since = 0; got = 0; speed = ''; abort = new AbortController(); listen(abort); },
    stop() { if (abort) abort.abort(); abort = null; clearAudio(); label.textContent = ''; if (onStatus) onStatus(null); },
  };
}
function toggleButton(btn, p) {
  btn.addEventListener('click', async () => {
    if (p.on) { p.stop(); btn.setAttribute('aria-pressed', 'false'); }
    else { await p.start(); btn.setAttribute('aria-pressed', 'true'); }
  });
}
toggleButton(document.getElementById('sound'), player('audio.pcm', document.getElementById('snd')));
</script></body></html>"""


class AudioHub:
    """Fan the machine's speaker socket out to any number of HTTP listeners.

    QEMU's socket chardev takes one client, and the machine computes the mix only while one is
    connected, so the hub connects when the first listener arrives and lets go when the last
    leaves: an idle panel costs the emulator nothing. A listener that falls behind loses its
    oldest audio rather than holding the others (or QEMU) back.
    """

    CHUNK = 1920            # bytes read per recv: 20 ms of s16le at 48 kHz
    BACKLOG = 2             # at most 40 ms; a slow listener receives the newest chunks

    def __init__(self, path: Path):
        self.path = path
        self.lock = threading.Lock()
        self.listeners: list[queue.Queue] = []
        self.thread: threading.Thread | None = None

    def listen(self) -> queue.Queue:
        q: queue.Queue = queue.Queue(self.BACKLOG)
        with self.lock:
            self.listeners.append(q)
            if self.thread is None:
                self.thread = threading.Thread(target=self._run, daemon=True, name="audio-hub")
                self.thread.start()
        return q

    def leave(self, q: queue.Queue) -> None:
        with self.lock:
            if q in self.listeners:
                self.listeners.remove(q)

    def _run(self) -> None:
        up = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            up.connect(str(self.path))
            up.settimeout(1.0)
            carry = b""
            while True:
                with self.lock:
                    if not self.listeners:
                        # decided under the lock, so a listener arriving now starts a new thread
                        self.thread = None
                        return
                    targets = list(self.listeners)
                try:
                    data = up.recv(self.CHUNK)
                except socket.timeout:
                    continue        # paused guest: keep the connection, check for listeners
                if not data:
                    break
                data = carry + data
                whole = len(data) & ~1
                carry = data[whole:]
                if whole:
                    for q in targets:
                        self._offer(q, data[:whole])
        except OSError:
            pass
        finally:
            up.close()
        # QEMU went away (or never listened): end every stream; a page will retry
        with self.lock:
            self.thread = None
            for q in self.listeners:
                self._offer(q, None)
            self.listeners.clear()

    @staticmethod
    def _offer(q: queue.Queue, item) -> None:
        while True:
            try:
                q.put_nowait(item)
                return
            except queue.Full:
                try:
                    q.get_nowait()
                except queue.Empty:
                    pass
def gps_position(spec: str) -> tuple[float, float, float]:
    try:
        values = tuple(float(v) for v in spec.split(","))
        if len(values) == 2:
            values += (0.0,)
        if len(values) != 3 or any(not math.isfinite(v) or not low <= v <= high
                                 for v, low, high in zip(values, (-90, -180, -10000),
                                                         (90, 180, 100000))):
            raise ValueError
        return values
    except ValueError:
        raise argparse.ArgumentTypeError("GPS needs LAT,LON[,ALT]: degrees within +/-90, "
                                         "+/-180; altitude -10000..100000 metres") from None


class Radio:
    """One emulator run, with every control serialized through one QMP connection."""

    def __init__(self, af: str | None, extra: str, flash: Path | None = None,
                 fpga_flash: Path | None = None, audio: bool = False,
                 gps: tuple[float, float, float] | None = None, gps_fix: bool | None = None):
        qemu = next(p for p in probe_boot.QEMU_CANDIDATES if p.exists())
        self.dir = Path(tempfile.mkdtemp(prefix="ic705-web-"))
        sock = self.dir / "qmp.sock"
        cmd = [str(qemu), "-M", "icom-ic705", "-display", "none",
               "-kernel", str(flash or probe_boot.PRIVATE / "flash.bin"),
               "-serial", "none", "-monitor", "none", "-qmp", f"unix:{sock},server,nowait",
               *probe_boot.board_args(probe_boot.ICOUNT_REALTIME, fpga_flash, flash),
               *shlex.split(extra)]
        self.audio = None
        if audio:
            audio_path = self.dir / "audio.sock"
            cmd += ["-chardev", f"socket,id=audio,path={audio_path},server=on,wait=off"]
            self.audio = AudioHub(audio_path)
        if gps is not None:
            for name, value in zip(("lat", "lon", "alt"), gps):
                cmd += ["-global", f"ic705-gnss.{name}={value}"]
        if gps is not None or gps_fix is not None:
            cmd += ["-global", f"ic705-gnss.fix={'on' if gps_fix is not False else 'off'}"]
        info = (flash.parent / "info.json") if flash else None
        self.firmware = "705E140 (stock)"
        if info and info.exists():
            d = json.loads(info.read_text())
            self.firmware = f"{d.get('version', '?')} {d.get('region', '?')} ({d.get('build', '?')})"
        self.proc = subprocess.Popen(
            probe_boot.scoped_command(cmd),
            stdout=open(self.dir / "qemu.log", "w"), stderr=subprocess.STDOUT)
        self.qmp = probe_boot.Qmp(sock)
        self.lock = threading.Lock()
        self.keys = {0x33: 0, 0x34: 0}
        # One action at a time: a tap or key is press-wait-release, and two interleaved
        # actions (parallel HTTP requests from a phone) could release before they press.
        self.action = threading.Lock()
        self.ptt_on = False
        self.ptt_since = 0          # emulated ms at the press
        self.ptt_until = 0.0        # wall-clock time a lease runs out; 0 = no lease
        self.key_on = False
        self.key_until = 0.0
        threading.Thread(target=self._ptt_watchdog, daemon=True, name="ptt-lease").start()
        if af:
            self.set("/machine/audio", "af", af)

    def hmp(self, line: str) -> str:
        with self.lock:
            return self.qmp.hmp(line)

    def set(self, path: str, prop: str, value) -> dict:
        with self.lock:
            return self.qmp.cmd("qom-set", path=path, property=prop, value=value)

    def gps(self) -> dict:
        with self.lock:
            return {p: self.qmp.cmd("qom-get", path="/machine/gnss", property=p)["return"]
                    for p in ("lat", "lon", "alt", "fix")}

    def set_gps(self, body: dict) -> None:
        position = None
        if any(p in body for p in ("lat", "lon", "alt")):
            try:
                position = gps_position(",".join(str(body[p]) for p in ("lat", "lon", "alt")))
            except argparse.ArgumentTypeError as e:
                raise ValueError(str(e)) from e
        fix = body["fix"]
        if not isinstance(fix, bool):
            raise ValueError("fix must be true or false")
        with self.action, self.lock:
            properties = dict(zip(("lat", "lon", "alt"), position)) if position else {}
            properties["fix"] = fix
            for name, value in properties.items():
                reply = self.qmp.cmd("qom-set", path="/machine/gnss", property=name, value=value)
                if "error" in reply:
                    raise ValueError(reply["error"]["desc"])

    def screen_png(self) -> bytes:
        ppm = self.dir / "screen.ppm"
        with self.lock:
            self.qmp.cmd("screendump", filename=str(ppm))
        buf = io.BytesIO()
        Image.open(ppm).save(buf, "PNG")
        return buf.getvalue()

    def vclock_ms(self) -> int:
        with self.lock:
            return int(self.qmp.cmd("qom-get", path="/machine", property="vclock-ms")["return"])

    def hold(self, ms: int) -> None:
        """Wait until the guest's own clock has advanced by ms.

        The firmware times presses in emulated time, which runs slower than the wall clock
        under -icount. Sleeping in wall-clock time made long presses (M.SCOPE held for 1 s
        opens the full scope screen) come out short, and quick taps could fall between the
        firmware's samples. The wall-clock cap stops a stalled guest from hanging a request.
        """
        start = self.vclock_ms()
        deadline = time.time() + 30
        while self.vclock_ms() - start < ms and time.time() < deadline:
            time.sleep(0.02)

    def touch(self, x: int, y: int, hold_ms: int = 150) -> None:
        with self.action:
            self.set("/machine/touch", "x", max(0, min(LCD_W - 1, x)))
            self.set("/machine/touch", "y", max(0, min(LCD_H - 1, y)))
            self.set("/machine/touch", "pressed", True)
            self.hold(hold_ms)
            self.set("/machine/touch", "pressed", False)

    def _keys(self, off: int) -> None:
        self.set("/machine/subcpu", "status", f"{off:02x}:{self.keys[off]:02x}")

    def press(self, key: str, hold_ms: int = 300) -> None:
        """Hold a key for hold_ms of guest time. 1500 or more is a long press (the firmware's
        hold is 1 s); below that, the action happens on release."""
        off, bit = KEYS[key]
        with self.action:
            self.keys[off] |= 1 << bit
            self._keys(off)
            self.hold(hold_ms)
            self.keys[off] &= ~(1 << bit)
            self._keys(off)

    def knob(self, name: str, steps: int) -> None:
        """Turn a knob; returns once the machine has played the turn out on the pins."""
        prop, ms_per_count = KNOBS[name]
        steps = max(-KNOB_MAX, min(KNOB_MAX, steps))
        with self.action:
            self.set("/machine", prop, steps)
            self.hold(abs(steps) * ms_per_count + 20)

    def power(self, hold_ms: int) -> None:
        """Press POWER for hold_ms of emulated time. The machine releases it on its own clock
        ("power-press"), so a stalled request cannot leave the key held; the wait here only
        keeps requests in order."""
        hold_ms = max(1, min(30000, hold_ms))
        with self.action:
            self.set("/machine", "power-press", hold_ms)
            self.hold(hold_ms)

    def ptt(self, on: bool, lease: float | None = None) -> None:
        """Hold or release the microphone PTT. A release waits until the press has lasted
        PTT_MIN_MS of emulated time, so the firmware has seen it."""
        with self.action:
            self.ptt_until = time.time() + lease if on and lease else 0.0
            if on == self.ptt_on:
                return
            if on:
                self.ptt_since = self.vclock_ms()
            else:
                self.hold(self.ptt_since + PTT_MIN_MS - self.vclock_ms())
            self.set("/machine", "ptt", on)
            self.ptt_on = on

    def _ptt_watchdog(self) -> None:
        while True:
            time.sleep(0.2)
            if self.ptt_on and self.ptt_until and time.time() > self.ptt_until:
                print("PTT lease ran out: back to receive", flush=True)
                self.ptt(False)
            if self.key_on and self.key_until and time.time() > self.key_until:
                print("CW key lease ran out: key up", flush=True)
                self.key(False)

    def key(self, on: bool, lease: float | None = None) -> None:
        """Drive the straight key without stretching the user's CW elements."""
        with self.action:
            self.key_until = time.time() + lease if on and lease else 0.0
            self.set("/machine", "key", on)
            self.key_on = on

    def close(self) -> None:
        try:
            with self.lock:
                self.qmp.cmd("quit")
        except OSError:
            pass
        time.sleep(0.5)
        if self.proc.poll() is None:
            self.proc.kill()


def make_handler(radio: Radio):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):
            pass

        def _send(self, code: int, body: bytes, ctype: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            path = self.path.split("?")[0].rstrip("/") or "/"
            if path == "/":
                self._send(200, PAGE.encode(), "text/html; charset=utf-8")
            elif path.endswith("/audio.pcm"):
                self._stream_audio()
            elif path.endswith("/screen.png"):
                self._send(200, radio.screen_png(), "image/png")
            elif path.endswith("/controls"):
                manifest = {
                    "radio": "IC-705", "firmware": radio.firmware,
                    "lcd": {"width": LCD_W, "height": LCD_H},
                    "keys": list(KEYS),
                    "dial": {"unit": "count", "hz_per_count_default": 10},
                    "press": {"hold": "emulated ms; default 300, long=true gives 1500"},
                    "knobs": {n: {"unit": "count", "max_steps": KNOB_MAX,
                                  "positive": "clockwise (the firmware's count goes up)"}
                              for n in KNOBS},
                    "power": {"hold": "emulated ms; default 300",
                              "long_ms": POWER_LONG_MS,
                              "note": "a long press switches off: POWER OFF..., then the "
                                      "screen goes black and the radio is unpowered. A press "
                                      "while off (300 ms is enough) switches it on and it "
                                      "boots again (notes/bring-up.md)"},
                    "audio": radio.audio is not None,
                    "gps": radio.gps(),
                    "af": ["off", "tone:HZ:LEVEL", "file:PATH (16-bit WAV, 48 kHz)"],
                    "ptt": {"on": radio.ptt_on, "lease": "optional seconds, wall clock",
                            "min_ms": PTT_MIN_MS,
                            "note": "the PA model keys a steady carrier at RF POWER "
                                    "(no microphone audio); Po, SWR, ALC, Vd, Id meters"},
                    "key": {"on": radio.key_on, "lease": "optional seconds, wall clock",
                            "note": "KEY tip; select CW, BK-IN and CW-KEY SET: Straight"},
                    "not_modelled": ["microphone audio / modulation",
                                     "WLAN and GPS (the modules answer, but connect "
                                     "to nothing)"],
                }
                self._send(200, json.dumps(manifest, ensure_ascii=False).encode(),
                           "application/json")
            else:
                self._send(404, b"not found\n", "text/plain")

        def _stream_audio(self):
            hub = radio.audio
            if hub is None:
                self._send(404, b"start webpanel.py with --audio\n", "text/plain")
                return
            q = hub.listen()
            self.close_connection = True
            try:
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("X-Audio-Format", "s16le; rate=48000; channels=1")
                self.send_header("Transfer-Encoding", "chunked")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                while (data := q.get()) is not None:
                    self.wfile.write(b"%x\r\n%b\r\n" % (len(data), data))
                    self.wfile.flush()
                self.wfile.write(b"0\r\n\r\n")
            except OSError:
                pass
            finally:
                hub.leave(q)

        def do_POST(self):
            path = self.path.split("?")[0].rstrip("/")
            try:
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}")
                if path.endswith("/touch"):
                    radio.touch(int(body["x"]), int(body["y"]), int(body.get("hold_ms", 150)))
                elif path.endswith("/press"):
                    if body.get("key") not in KEYS:
                        self._send(400, b"unknown key; see /controls\n", "text/plain")
                        return
                    hold = 1500 if body.get("long") else 300
                    radio.press(body["key"], int(body.get("hold_ms", hold)))
                elif path.endswith("/dial"):
                    radio.set("/machine", "dial", int(body["steps"]))
                elif path.endswith("/knob"):
                    if body.get("knob") not in KNOBS:
                        self._send(400, b"unknown knob; see /controls\n", "text/plain")
                        return
                    radio.knob(body["knob"], int(body["steps"]))
                elif path.endswith("/power"):
                    radio.power(int(body.get("hold_ms", 300)))
                elif path.endswith("/ptt"):
                    lease = body.get("lease")
                    radio.ptt(bool(body["on"]), float(lease) if lease else None)
                elif path.endswith("/gps"):
                    radio.set_gps(body)
                elif path.endswith("/key"):
                    lease = body.get("lease")
                    radio.key(bool(body["on"]), float(lease) if lease else None)
                elif path.endswith("/af"):
                    reply = radio.set("/machine/audio", "af", str(body["spec"]))
                    if "error" in reply:
                        self._send(400, json.dumps(reply).encode(), "application/json")
                        return
                else:
                    self._send(404, b"not found\n", "text/plain")
                    return
            except (KeyError, ValueError, TypeError) as e:
                self._send(400, f"bad request: {e}\n".encode(), "text/plain")
                return
            self._send(200, b'{"ok":true}', "application/json")

    return Handler


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--bind", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8805)
    ap.add_argument("--audio", action="store_true",
                    help="serve speaker audio as GET /audio.pcm with a Sound button")
    ap.add_argument("--af", default=None, help="receive-audio source at start")
    ap.add_argument("--extra", default="", help="extra QEMU arguments")
    ap.add_argument("--firmware", type=Path, default=None,
                    help="a build directory from build_flash.py FILE --out-dir DIR: boots its "
                         "flash.bin with its fpga-flash.bin (any firmware version, stock or "
                         "patched)")
    ap.add_argument("--flash", type=Path, default=None,
                    help="flash image (default private/ic705/flash.bin), e.g. one built from "
                         "SQ6EMM's patched .dat")
    ap.add_argument("--sd", type=Path, default=None,
                    help="microSD card image (tools/build_sdcard.py); none = empty slot")
    ap.add_argument("--civ", type=Path, default=None,
                    help="unix socket for CI-V on the USB port (Serial Port A)")
    ap.add_argument("--gps", type=gps_position, metavar="LAT,LON[,ALT]",
                    help="native GPS position, degrees and metres MSL; enables a fix")
    ap.add_argument("--gps-fix", action=argparse.BooleanOptionalAction, default=None,
                    help="enable/disable the native GPS fix (default on with --gps)")
    a = ap.parse_args()
    extra = a.extra
    if a.civ:
        extra += " -chardev " + shlex.quote(f"socket,id=civ,path={a.civ},server=on,wait=off")
    if a.sd:
        extra += f" -drive if=sd,format=raw,file={a.sd}"
    fpga = None
    if a.firmware:
        a.flash = a.firmware / "flash.bin"
        fpga = a.firmware / "fpga-flash.bin"
    radio = Radio(a.af, extra, a.flash, fpga, audio=a.audio, gps=a.gps, gps_fix=a.gps_fix)
    server = ThreadingHTTPServer((a.bind, a.port), make_handler(radio))
    print(f"IC-705 web panel on http://{a.bind}:{server.server_port}/ (boot takes about 2 minutes)",
          flush=True)

    # `systemctl stop` sends SIGTERM. Without this the panel died without running
    # radio.close(), and its QEMU, in its own systemd scope, ran on: two orphaned
    # emulators burned two cores for seven hours on 22 Nov 2026.
    def on_term(signum, frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, on_term)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        radio.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
