// The microphone tap: hands the page the mic's samples in blocks of 2048 (about 43 ms),
// rather than in the audio thread's 128-frame quanta, which would be 375 messages a second.
// app.js resamples to 48 kHz, applies the level and sends them to the radio.
class MicTap extends AudioWorkletProcessor {
  constructor() { super(); this.buf = new Float32Array(2048); this.n = 0; }
  process(inputs) {
    const ch = inputs[0] && inputs[0][0];
    if (ch) {
      for (let i = 0; i < ch.length; i++) {
        this.buf[this.n++] = ch[i];
        if (this.n === this.buf.length) { this.port.postMessage(this.buf); this.buf = new Float32Array(2048); this.n = 0; }
      }
    }
    return true;
  }
}
registerProcessor('mic-tap', MicTap);
