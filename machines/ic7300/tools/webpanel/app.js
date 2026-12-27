'use strict';
// The IC-7300 emulator's front panel (webpanel.py serves this beside index.html).
// Every URL is relative: the page may be served under a path prefix.
const $ = id => document.getElementById(id);
const lcd = $('lcd');
// One id per open page, so the server can tell this page's PTT and microphone from another's.
const client = Math.random().toString(36).slice(2, 10);

// One request at a time, in order: the server is threaded, so a tap's release could
// otherwise overtake its touch and leave the panel touched. Only PTT and the microphone
// go round this queue (see there).
let chain = Promise.resolve();
function post(p, b) {
  const r = chain.then(() => fetch(p, {method: 'POST', body: JSON.stringify(b || {})}));
  chain = r.catch(() => {});
  return r;
}
async function getJSON(p) {
  const r = await fetch(p, {cache: 'no-store'});
  if (!r.ok) throw new Error(r.status);
  return r.json();
}
function chip(id, text, cls, title) {
  const c = $(id); c.hidden = !text; c.textContent = text || '';
  c.className = 'chip' + (cls ? ' ' + cls : ''); if (title !== undefined) c.title = title;
}

// ---- The screen ---------------------------------------------------------------------------
async function refresh() {
  try {
    const r = await fetch('screen.png?' + Date.now());
    if (r.ok) {
      const u = URL.createObjectURL(await r.blob()), old = lcd.src;
      lcd.src = u; if (old) URL.revokeObjectURL(old);
      chip('s-net', '');
    }
  } catch (e) { chip('s-net', 'lost contact with the emulator', 'warn'); }
  setTimeout(refresh, document.hidden ? 2000 : 250);
}
refresh();
function xy(e) {
  const b = lcd.getBoundingClientRect();
  return {x: Math.round((e.clientX - b.left) * 480 / b.width), y: Math.round((e.clientY - b.top) * 272 / b.height)};
}
let touching = false, lastMove = 0;
lcd.addEventListener('pointerdown', e => { touching = true; lcd.setPointerCapture(e.pointerId); post('touch', xy(e)); });
lcd.addEventListener('pointermove', e => {
  if (!touching) return; const t = Date.now(); if (t - lastMove < 50) return; lastMove = t; post('touch', xy(e));
});
const lift = () => { if (!touching) return; touching = false; post('release'); };
lcd.addEventListener('pointerup', lift); lcd.addEventListener('pointercancel', lift);
lcd.addEventListener('wheel', e => { e.preventDefault(); turn('dial', e.deltaY < 0 ? 5 : -5); }, {passive: false});

// ---- Keys ---------------------------------------------------------------------------------
// Keys go down when pressed and up when let go, as on the radio, so holding one is a long
// press (M.SCOPE held 0.5 s opens the SPECTRUM SCOPE screen; a tap toggles the mini scope).
// The server lets a key go by itself after 10 s if the release never arrives.
const heldKeys = new Map();     // button -> release function
function holdable(b, down, up) {
  const release = () => { if (!heldKeys.has(b)) return; heldKeys.delete(b); b.classList.remove('held'); up(); };
  b.addEventListener('pointerdown', e => {
    if (e.button > 0) return;
    b.setPointerCapture(e.pointerId); b.classList.add('held'); heldKeys.set(b, release); down();
  });
  b.addEventListener('pointerup', release);
  b.addEventListener('pointercancel', release);
  b.addEventListener('lostpointercapture', release);
  b.addEventListener('contextmenu', e => e.preventDefault());
}
document.querySelectorAll('button[data-key]').forEach(b => holdable(b,
  () => post('key', {key: b.dataset.key, down: true}),
  () => post('key', {key: b.dataset.key, down: false})));
// POWER as on the radio: a push switches it on, two seconds held switches it off.
holdable($('power'), () => post('power', {down: true}), () => post('power', {down: false}));
// A page that is hidden mid-press (a phone locked, a tab switched) lets every key go.
function releaseAll() { [...heldKeys.values()].forEach(f => f()); }

// ---- Knobs --------------------------------------------------------------------------------
// AF and RF/SQL are pots: the page says where they point (0-255 over 300 degrees). The others
// are encoders: the page says how far they turned, one count per DEG_PER_COUNT degrees.
// Turns are coalesced while a request is in flight, so a fast drag costs a few requests a
// second rather than one per pointer event, and nothing piles up behind a slow emulator.
const DEG_PER_COUNT = {dial: 4, multi: 15, 'pbt-in': 12, 'pbt-out': 12};
const POT_STEP = 8, POT_SWEEP = 300;
const STEP_LIMIT = {dial: 2000, multi: 100, 'pbt-in': 100, 'pbt-out': 100};
const rings = {};   // name -> {kind, el, angle, value, knob}
const pend = {};
let knobBusy = false;
function turn(name, n) { pend[name] = (pend[name] || 0) + n; spin(name, n * (DEG_PER_COUNT[name] || 10)); flushKnobs(); }
function setPot(name, v) {
  const r = rings[name]; r.value = Math.min(255, Math.max(0, Math.round(v)));
  pend[name] = r.value; draw(name); flushKnobs();
}
async function flushKnobs() {
  if (knobBusy) return; knobBusy = true;
  try {
    for (;;) {
      const name = Object.keys(pend)[0]; if (name === undefined) break;
      let body;
      if (rings[name] && rings[name].kind === 'pot') { body = {knob: name, v: pend[name]}; delete pend[name]; }
      else {
        const lim = STEP_LIMIT[name], n = Math.max(-lim, Math.min(lim, pend[name]));
        pend[name] -= n; if (!pend[name]) delete pend[name];
        if (!n) continue; body = {knob: name, n};
      }
      await post('knob', body).catch(() => {});
    }
  } finally { knobBusy = false; }
}
function spin(name, deg) { const r = rings[name]; if (r && r.kind === 'rel') { r.angle += deg; draw(name); } }
function draw(name) {
  const r = rings[name];
  const a = r.kind === 'pot' ? -POT_SWEEP / 2 + r.value / 255 * POT_SWEEP : r.angle;
  r.el.style.transform = `rotate(${a}deg)`;
  const k = r.knob; if (k.val && k.sel === name && r.kind === 'pot') k.val.textContent = r.value;
}
function selectRing(k, name) {
  k.sel = name;
  k.names.forEach(n => rings[n].el.classList.toggle('sel', n === name && k.names.length > 1));
  k.box.querySelectorAll('[data-pick]').forEach(b => b.setAttribute('aria-pressed', b.dataset.pick === name));
  if (rings[name].kind === 'pot') draw(name); else if (k.val) k.val.textContent = '';
}
function step(k, n) {
  const name = k.sel, r = rings[name];
  if (r.kind === 'pot') setPot(name, r.value + n * POT_STEP); else turn(name, n);
}
document.querySelectorAll('.knob').forEach(el => {
  const defs = el.dataset.rings.split(',').map(s => s.split(':'));
  // the first ring named is the inner one, as AF sits inside RF/SQL on the radio
  const k = {el, box: el.closest('.knobbox'), names: defs.map(d => d[0]), sel: defs[0][0], val: null};
  const outer = document.createElement('div'); outer.className = 'ring outer'; el.appendChild(outer);
  let inner = null;
  if (defs.length > 1) { inner = document.createElement('div'); inner.className = 'ring inner'; el.appendChild(inner); }
  else el.classList.add('single');
  [outer, inner].forEach(r => { if (r) { const m = document.createElement('div'); m.className = 'mark'; r.appendChild(m); } });
  defs.forEach(([name, kind], i) => {
    rings[name] = {kind, el: defs.length > 1 && i === 0 ? inner : outer, angle: 0, value: 128, knob: k};
  });
  if (defs[0][1] === 'pot') { k.val = document.createElement('div'); k.val.className = 'val'; el.appendChild(k.val); }
  selectRing(k, k.sel);
  k.box.querySelectorAll('[data-pick]').forEach(b => b.addEventListener('click', () => selectRing(k, b.dataset.pick)));
  k.box.querySelectorAll('[data-step]').forEach(b => b.addEventListener('click', () => step(k, +b.dataset.step)));
  // Drag round the centre to turn. Near the edge is the outer ring, inside 62% the inner.
  let drag = null;
  const geom = e => {
    const b = el.getBoundingClientRect(), dx = e.clientX - b.left - b.width / 2, dy = e.clientY - b.top - b.height / 2;
    return {a: Math.atan2(dx, -dy) * 180 / Math.PI, r: Math.hypot(dx, dy) / (b.width / 2)};
  };
  el.addEventListener('pointerdown', e => {
    const g = geom(e); el.setPointerCapture(e.pointerId);
    const name = inner && g.r < 0.62 ? k.names[0] : k.names[k.names.length - 1];
    selectRing(k, name); drag = {name, last: g.a, acc: 0};
  });
  el.addEventListener('pointermove', e => {
    if (!drag) return;
    const g = geom(e); if (g.r < 0.12) return;      // too near the centre to read an angle
    let d = g.a - drag.last; drag.last = g.a;
    if (d > 180) d -= 360; else if (d < -180) d += 360;
    const r = rings[drag.name];
    if (r.kind === 'pot') { drag.acc += d * 255 / POT_SWEEP; const n = Math.trunc(drag.acc);
      if (n) { drag.acc -= n; setPot(drag.name, r.value + n); } }
    else { drag.acc += d; const per = DEG_PER_COUNT[drag.name], n = Math.trunc(drag.acc / per);
      if (n) { drag.acc -= n * per; turn(drag.name, n); } }
  });
  const end = () => { drag = null; };
  el.addEventListener('pointerup', end); el.addEventListener('pointercancel', end);
  el.addEventListener('wheel', e => { e.preventDefault(); step(k, e.deltaY < 0 ? 1 : -1); }, {passive: false});
});
// Where the pots really point (a script, or the page before a reload, may have moved them).
async function syncPots() {
  try {
    const p = await getJSON('knobs');
    for (const [n, v] of Object.entries(p)) if (rings[n] && !(n in pend)) { rings[n].value = v; draw(n); }
  } catch (e) {}
}
syncPots(); setInterval(() => { if (!document.hidden) syncPots(); }, 10000);

// ---- PTT ----------------------------------------------------------------------------------
// Held, never toggled: the radio transmits only while a finger is on a PTT button. The press
// is a 3 s lease renewed every second (webpanel.py PttLease), so a page that dies mid-press
// stops transmitting by itself; and every way the page can lose the finger (release, cancel,
// lost capture, hidden, blurred, closed) sends "off" at once. PTT skips the post() queue so
// that "off" is never stuck behind a slow request; each carries a sequence number, so the
// server can drop an "on" that arrives after the "off" that followed it.
const LEASE_S = 3;
let pttSeq = 0, pttOn = false, pttTimer = null;
const pttButtons = document.querySelectorAll('[data-ptt]');
function pttSend(on) {
  return fetch('ptt', {method: 'POST', keepalive: !on,
    body: JSON.stringify({on, lease: LEASE_S, client, seq: ++pttSeq})});
}
function pttPress() {
  if (pttOn) return; pttOn = true;
  pttButtons.forEach(b => b.classList.add('held'));
  pttSend(true).then(r => r.ok ? r.json() : r.text().then(t => Promise.reject(t)))
    .then(j => { if (j.reply === 'fa') micNote('The radio refused to transmit (FA).'); })
    .catch(t => micNote('PTT: ' + t));
  pttTimer = setInterval(() => { if (pttOn) pttSend(true).catch(() => {}); }, 1000);
  pollTx();
}
function pttRelease(beacon) {
  if (!pttOn) return; pttOn = false; clearInterval(pttTimer);
  pttButtons.forEach(b => b.classList.remove('held'));
  const body = JSON.stringify({on: false, client, seq: ++pttSeq});
  if (beacon && navigator.sendBeacon) navigator.sendBeacon('ptt', body);
  else fetch('ptt', {method: 'POST', keepalive: true, body}).catch(() => navigator.sendBeacon && navigator.sendBeacon('ptt', body));
  pollTx();
}
pttButtons.forEach(b => {
  b.addEventListener('pointerdown', e => { if (e.button > 0) return; b.setPointerCapture(e.pointerId); pttPress(); });
  ['pointerup', 'pointercancel', 'lostpointercapture'].forEach(ev => b.addEventListener(ev, () => pttRelease()));
  b.addEventListener('contextmenu', e => e.preventDefault());
});
document.addEventListener('visibilitychange', () => { if (document.hidden) { pttRelease(true); releaseAll(); } });
window.addEventListener('pagehide', () => { pttRelease(true); releaseAll(); micStop(true); });
window.addEventListener('blur', () => pttRelease());

// The transmitter's meters, and the TX/RX indicator, from the radio itself: it shows red
// whatever keyed it (this PTT, TRANSMIT, the tuner, VOX, a logging program over CI-V).
let txTimer = null, swrInit = false;
const METERS = [['po', 'Po'], ['swr', 'SWR'], ['alc', 'ALC'], ['comp', 'COMP'], ['id', 'Id'], ['vd', 'Vd'], ['temp', 'Temp']];
async function pollTx() {
  clearTimeout(txTimer);
  let tx = false;
  try {
    const m = await getJSON('tx');
    tx = m.tx === '1';
    $('meters').innerHTML = METERS.map(([k, l]) => m[k] !== undefined ? `<div><span>${l}</span> ${m[k]}</div>` : '').join('');
    if (!swrInit && m.swr) { swrInit = true; $('swr').value = parseFloat(m.swr); $('swrv').textContent = parseFloat(m.swr).toFixed(1); }
    $('p-tx').hidden = false;
  } catch (e) { if (String(e.message) === '404') { $('p-tx').hidden = true; return; } }
  document.body.classList.toggle('tx', tx);
  $('s-tx').textContent = tx ? 'TX' : 'RX';
  $('ptt').textContent = tx ? 'Transmitting · let go to receive' : pttOn ? 'Keying…' : 'Hold to talk';
  txTimer = setTimeout(pollTx, document.hidden ? 5000 : tx || pttOn ? 300 : 1000);
}
pollTx();
let swrT = null;
$('swr').addEventListener('input', () => {
  $('swrv').textContent = (+$('swr').value).toFixed(1);
  clearTimeout(swrT); swrT = setTimeout(() => post('swr', {swr: +$('swr').value}), 150);
});

// ---- Power, emulator speed ----------------------------------------------------------------
let radioOn = null;
async function pollPower() {
  try {
    const p = await getJSON('power');
    radioOn = p.on;
    document.body.classList.toggle('on', p.on);
    $('lcdoff').hidden = p.on;
    const file = p.eeprom ? p.eeprom.split('/').pop() : null;
    chip('s-power', (p.on ? 'Radio on' : 'Radio off') + ' · ' + (file ? 'settings saved to ' + file : 'settings not kept'),
      p.on ? 'ok' : '', p.eeprom || 'Start webpanel.py with --eeprom FILE to keep settings across restarts');
  } catch (e) {}
  setTimeout(pollPower, document.hidden ? 10000 : 3000);
}
pollPower();
async function pollSpeed() {
  if (radioOn && !document.hidden) {
    try {
      const s = (await getJSON('speed')).speed, pc = Math.round(s * 100);
      chip('s-speed', 'radio clock ' + pc + '%', pc < 90 ? 'warn' : 'ok');
    } catch (e) { chip('s-speed', ''); }
  } else chip('s-speed', '');
  setTimeout(pollSpeed, 5000);
}
pollSpeed();

// ---- Sound --------------------------------------------------------------------------------
// The speaker and the transmitter's audio are raw s16le mono 48 kHz streams on the
// emulator's clock, played as scheduled AudioBuffers. Browsers only start audio from a tap,
// hence the buttons. The stream's clock is the emulator's, not ours, so the queue ahead of
// the play head is held near TARGET: below LOW it has run dry (the emulator is slower than
// real time) and restarts TARGET ahead, above HIGH the emulator has run ahead and chunks are
// dropped until it is back at TARGET.
const RATE = 48000, CHUNK = 2400, TARGET = 0.2, LOW = 0.05, HIGH = 0.4;
let actx = null;
function audioCtx() {
  if (!actx) {
    // 48 kHz where the browser allows, so neither the streams nor the mic need resampling
    try { actx = new AudioContext({sampleRate: RATE}); }
    catch (e) { actx = new (window.AudioContext || window.webkitAudioContext)(); }
  }
  return actx;
}
function player(url, label, onStatus) {
  let abort = null, playAt = 0, gaps = 0, trim = false, got = 0, since = 0, speed = '';
  function play(f) {
    const now = actx.currentTime, ahead = playAt - now;
    // how fast the emulator runs, from samples per wall second over ~5 s: below real time the
    // gaps are the emulator's, not the network's, and the label says so
    if (!since) since = now; got += f.length;
    if (now - since > 5) { const r = got / RATE / (now - since); speed = r < 0.95 || r > 1.05 ? ' · emulator at ' + Math.round(r * 100) + '% speed' : ''; got = 0; since = now; }
    if (ahead < LOW) { if (playAt) gaps++; playAt = now + TARGET; }
    if (ahead > HIGH) trim = true;
    if (trim) { if (ahead > TARGET) return; trim = false; }
    const b = actx.createBuffer(1, f.length, RATE); b.copyToChannel(f, 0);
    const n = actx.createBufferSource(); n.buffer = b; n.connect(actx.destination); n.start(playAt);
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
      label.textContent = 'reconnecting'; await new Promise(r => setTimeout(r, 1000)); playAt = 0;
    }
  }
  return {
    get on() { return !!abort; },
    async start() { audioCtx(); await actx.resume(); playAt = 0; gaps = 0; since = 0; got = 0; speed = ''; abort = new AbortController(); listen(abort); },
    stop() { if (abort) abort.abort(); abort = null; label.textContent = ''; if (onStatus) onStatus(null); },
  };
}
function toggleButton(btn, p) {
  btn.addEventListener('click', async () => {
    if (p.on) { p.stop(); btn.setAttribute('aria-pressed', 'false'); }
    else { await p.start(); btn.setAttribute('aria-pressed', 'true'); }
  });
}
const speaker = player('audio.pcm', $('snd'), (ms, gaps) =>
  chip('s-audio', ms === null ? '' : 'audio ' + ms + ' ms' + (gaps ? ' · ' + gaps + ' gaps' : ''), gaps ? 'warn' : ''));
toggleButton($('sound'), speaker);
toggleButton($('txlisten'), player('txaudio.pcm', $('txsnd')));

// ---- Microphone ---------------------------------------------------------------------------
// getUserMedia, tapped by mic-worklet.js, resampled to 48 kHz if the browser would not give
// us a 48 kHz context, scaled by the level slider, and sent as 100 ms POSTs (a browser can't
// stream an upload over HTTP/1.1; webpanel.py MicSink). If the emulator is slow to take it,
// at most half a second waits here and the oldest goes first: late speech is worse than lost.
// It streams whenever it is on, not only during PTT, so VOX works as on the radio.
const MIC_SEND = 4800, MIC_KEEP = 24000;
let mic = null;
function micNote(t) { $('micnote').hidden = !t; $('micnote').textContent = t || ''; }
if (!window.isSecureContext || !navigator.mediaDevices) {
  $('mic').disabled = true;
  micNote('The microphone needs this page over HTTPS (or on localhost): browsers only give a page the mic in a secure context. webpanel.py --tls-cert/--tls-key serves HTTPS.');
}
async function micStart() {
  const ac = audioCtx(); await ac.resume();
  const stream = await navigator.mediaDevices.getUserMedia({audio: {channelCount: 1, echoCancellation: false, noiseSuppression: false, autoGainControl: false}});
  if (!ac.micModule) { await ac.audioWorklet.addModule('mic-worklet.js'); ac.micModule = true; }
  const src = ac.createMediaStreamSource(stream), node = new AudioWorkletNode(ac, 'mic-tap');
  // a node is only run while something downstream pulls it; a silent gain to the speakers does
  const mute = ac.createGain(); mute.gain.value = 0;
  src.connect(node); node.connect(mute); mute.connect(ac.destination);
  mic = {stream, src, node, mute, out: new Int16Array(MIC_KEEP), n: 0, busy: false, pos: 0, prev: 0, ratio: ac.sampleRate / RATE, peak: 0};
  node.port.onmessage = e => micData(e.data);
}
function micData(f) {
  if (!mic) return;
  const g = $('miclevel').value / 100;
  // linear resampling from the context's rate to 48 kHz (a no-op step of 1 at 48 kHz)
  for (; mic.pos < f.length; mic.pos += mic.ratio) {
    const i = Math.floor(mic.pos), t = mic.pos - i;
    const a = i === 0 ? mic.prev : f[i - 1], b = f[i];
    let v = (a + (b - a) * t) * g;
    v = Math.max(-1, Math.min(1, v)); mic.peak = Math.max(mic.peak * 0.9995, Math.abs(v));
    if (mic.n === MIC_KEEP) { mic.out.copyWithin(0, MIC_SEND); mic.n -= MIC_SEND; }
    mic.out[mic.n++] = v * 32767;
  }
  mic.pos -= f.length; mic.prev = f[f.length - 1];
  $('micvu').value = mic.peak;
  micSend();
}
async function micSend() {
  if (!mic || mic.busy || mic.n < MIC_SEND) return;
  const m = mic, body = m.out.slice(0, m.n); m.n = 0; m.busy = true;
  try {
    const r = await fetch('mic.pcm?id=' + client, {method: 'POST', body: body.buffer});
    if (r.status === 409) micNote('The microphone is in use by another page.');
    else if (!r.ok) micNote('Mic: ' + await r.text());
  } catch (e) {}
  m.busy = false; micSend();
}
function micStop(beacon) {
  if (!mic) return;
  mic.stream.getTracks().forEach(t => t.stop()); mic.node.disconnect(); mic.src.disconnect(); mic.mute.disconnect();
  mic = null; $('micvu').value = 0; $('mic').setAttribute('aria-pressed', 'false');
  // give the radio's mic up now rather than after the server's idle time
  if (beacon && navigator.sendBeacon) navigator.sendBeacon('mic.pcm?end=1&id=' + client, new Blob([]));
  else fetch('mic.pcm?end=1&id=' + client, {method: 'POST', keepalive: true}).catch(() => {});
}
$('mic').addEventListener('click', async () => {
  if (mic) return micStop();
  try { await micStart(); $('mic').setAttribute('aria-pressed', 'true'); micNote(''); }
  catch (e) { micNote('Microphone: ' + (e.message || e.name)); }
});

// ---- What the radio receives --------------------------------------------------------------
(async () => {
  const sel = $('rx');
  try {
    const r = await getJSON('rx');
    for (const n of r.sources) { const o = document.createElement('option'); o.value = o.textContent = n; if (n === r.current) o.selected = true; sel.appendChild(o); }
  } catch (e) {}
  sel.onchange = () => post('rx', {source: sel.value});
})();

// The live receiver behind the radio (rf_bridge.py): a preset, or any KiwiSDR by host:port.
const CUSTOM = '__custom';
let rfFilled = false, rfTimer = null;
function rfLabel(st) {
  const p = (st.presets || []).find(p => p.source === st.source);
  return p ? p.label : st.source;
}
async function pollRf() {
  clearTimeout(rfTimer);
  try {
    const st = await getJSON('rf');
    const sel = $('rfsel');
    if (!rfFilled) {
      for (const p of st.presets) { const o = document.createElement('option'); o.value = p.source; o.textContent = p.label; sel.appendChild(o); }
      const o = document.createElement('option'); o.value = CUSTOM; o.textContent = 'Other KiwiSDR…'; sel.appendChild(o);
      rfFilled = true;
    }
    if (document.activeElement !== sel && document.activeElement !== $('rfhost')) {
      const known = st.presets.some(p => p.source === st.source);
      sel.value = known ? st.source : CUSTOM;
      $('rfcustom').hidden = known;
      if (!known && st.source.startsWith('kiwi:')) $('rfhost').value = st.source.slice(5);
    }
    const lvl = st.level_dbm == null ? '' : ' · ' + st.level_dbm + ' dBm';
    chip('s-rf', st.source === 'off' ? 'RF off' : 'RF ' + rfLabel(st).replace(/ \(.*\)/, '') + ' · ' + st.state + lvl,
      st.state === 'running' ? 'ok' : '', rfLabel(st));
    const bits = [st.state, st.receiver];
    if (st.dial_hz) bits.push((st.dial_hz / 1e6).toFixed(4) + ' MHz' + (st.mode ? ' ' + st.mode : ''));
    if (st.level_dbm != null) bits.push(st.level_dbm + ' dBm');
    if (st.tune_to_scope_ms != null) bits.push('tune to scope ' + st.tune_to_scope_ms + ' ms');
    if (st.parked) bits.push('parked (the radio is outside what the receiver covers)');
    $('rfstatus').textContent = bits.filter(Boolean).join(' · ');
    $('rfbox').hidden = false;
  } catch (e) {
    if (String(e.message) === '404') { $('rfbox').hidden = true; chip('s-rf', ''); return; }
  }
  rfTimer = setTimeout(pollRf, document.hidden ? 10000 : 3000);
}
pollRf();
$('rfsel').addEventListener('change', () => {
  const v = $('rfsel').value;
  $('rfcustom').hidden = v !== CUSTOM;
  if (v === CUSTOM) { $('rfhost').focus(); return; }
  post('rf', {source: v}).then(() => setTimeout(pollRf, 500));
  $('rfsel').blur();
});
$('rfgo').addEventListener('click', () => {
  const h = $('rfhost').value.trim().replace(/^kiwi:/, '').replace(/^https?:\/\//, '').replace(/\/.*$/, '');
  if (!h) return;
  post('rf', {source: 'kiwi:' + h}).then(() => setTimeout(pollRf, 500));
  $('rfhost').blur();
});
