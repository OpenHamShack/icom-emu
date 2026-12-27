// Execute the page's player with a stalled Web Audio clock and bursty PCM.
// SPDX-License-Identifier: GPL-2.0-or-later
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const page = fs.readFileSync(0, 'utf8');
const nodes = [];
let deliver;
const reader = {read: () => new Promise(resolve => { deliver = resolve; })};
class AudioContext {
  constructor() { this.currentTime = 10; }
  async resume() {}
  createBuffer(channels, length, rate) {
    return {length, rate, copyToChannel(data) { this.data = data.slice(); }};
  }
  createBufferSource() {
    const node = {
      stopped: false,
      connect() {}, disconnect() {},
      start(at) { this.at = at; },
      stop() { this.stopped = true; if (this.onended) this.onended(); },
    };
    nodes.push(node);
    return node;
  }
}
const sandbox = {
  AudioContext, AbortController, Uint8Array, Float32Array, DataView,
  Image: class {},
  document: {getElementById: () => ({addEventListener() {}}), querySelectorAll: () => []},
  fetch: url => url === 'audio.pcm'
    ? Promise.resolve({ok: true, body: {getReader: () => reader}})
    : new Promise(() => {}),
};
vm.createContext(sandbox);
vm.runInContext(page.match(/<script>([\s\S]*?)<\/script>/)[1], sandbox);

async function main() {
  const player = sandbox.player('audio.pcm', {});
  await player.start();
  await new Promise(setImmediate);
  for (let sample = 1; sample <= 1000; sample++) {
    const pcm = Buffer.alloc(480 * 2);
    for (let i = 0; i < pcm.length; i += 2) pcm.writeInt16LE(sample, i);
    // Fragment every sample block after its first low byte.
    for (const value of [pcm.subarray(0, 1), pcm.subarray(1)]) {
      assert.equal(typeof deliver, 'function');
      const reply = deliver; deliver = null;
      reply({value, done: false});
      await new Promise(setImmediate);
    }
    const live = nodes.filter(n => !n.stopped);
    assert.ok(live.length > 0);
    for (const n of live) assert.ok(n.at + n.buffer.length / n.buffer.rate - 10 <= 0.040000001);
    assert.equal(live.at(-1).buffer.data[0], sample / 32768);
  }
  assert.ok(nodes.some(n => n.stopped), 'old scheduled audio must be cancelled');
  player.stop();
  assert.ok(nodes.every(n => n.stopped), 'Sound off must cancel queued playback');
  console.log('PASS: browser keeps newest PCM within 40 ms and preserves fragmented samples');
}
main().catch(error => { console.error(error); process.exitCode = 1; });
