# Transmit (`hb/tx.h`, ABI v5)

Current state (2026-11-23). Proven in the emulator only; nothing here has keyed a real radio.

An app can send audio over the air: FT8, WSPR, a two-tone test, later an SWR sweep. It never
keys the radio itself. It hands audio to the loader, and the loader passes it to the
**firmware's own voice-memory keyer**, the code behind T1–T8 on the VOICE screen and CI-V
`28 00 0n`. The firmware does all the keying, so every protection it has stays in force: band
edges and the market version's transmit ranges, TX inhibit, the time-out timer, power limits,
SWR and temperature protection, the TX/RX switching sequence. On top of that, the loader adds
the interlocks below. They run in the loader, which is flashed once, and not in the app's
runtime, which is the app's own code.

```c
#include "hb/tx.h"

hb_tx_params p = { .max_ms = 15000, .max_power_pct = 10, .mode = HB_TX_MODE_USB };
if (hb_tx_arm(&p) != HB_TX_OK) return 0;        // the operator said NO
if (hb_tx_begin(&p) == HB_TX_OK) {              // RF is up
    while (have_audio) {
        if (hb_tx_write(buf, n) < 0) break;      // ended: hb_tx_status() says why
        hb_yield();
    }
    hb_tx_end();                                 // plays out the queue, then unkeys
}
```

| Call | What it does |
|---|---|
| `hb_tx_arm(p)` | Shows the radio's own YES/NO popup with the app's name and limits, and waits. `HB_TX_OK` means the operator allowed this app, up to these limits, until it exits. |
| `hb_tx_begin(p)` | Starts one transmission and waits until RF is up, or until it is refused. `p` must be within what was armed, and the radio must already be in `p.mode`. |
| `hb_tx_write(s, n)` | Queues up to `n` samples (8 kHz mono int16) and returns how many it took. It never blocks. It returns `HB_TX_ERR_ENDED` once the transmission is over. |
| `hb_tx_end()` | Plays out the queue, then unkeys, and returns in receive. It is also how to wait for the end when something else ended the transmission. |
| `hb_tx_abort()` | Stops at once. |
| `hb_tx_status(&s)` | Gives the state, whether armed, why the last transmission ended, the firmware's refusal code, samples sent, time on air, late samples, and the power in force against the operator's RF POWER. |

The sample rate, `HB_TX_RATE` (8000), is the keyer's own. Audio is usable up to about 3.6 kHz
(the DSP's interpolation filter), which covers FT8, WSPR and voice. The loader queues up to
`HB_TX_QUEUE` (4096) samples, 512 ms, ahead.

## The route: the voice-memory keyer

Traced in v1.42 with the emulator and the disassembly (2026-11-23; addresses in
`hb/firmware.h`, "The voice-memory keyer"):

1. **Start.** CI-V `28 00 0n` (handler `0x20010664`) runs `fw_voice_tx_check(slot)`
   (`0x2004b638`), then `fw_voice_tx_busy()`, then `fw_voice_tx_start(slot)` (`0x2004b724`).
   The check is where the firmware refuses. It returns 3 for anything `0x2001344c` calls TX
   inhibited (a frequency outside the transmit ranges, the inhibit flags), for a DATA mode, for
   the modes its mode-group table puts in groups 1 and 2, and for a missing file. It returns 1
   and 2 for two conditions not traced further (`0x20059a10(14)`, `0x203902d8` bit 5).
2. **Keying.** The supervisor `0x2004b8e8`, a firmware task, steps a state machine in
   `0x203902c9[2]`. Its states are: 1 check the file, 2 open it with the audio player
   (`0x20047c68`), 3 and 4 raise the PTT request (`[3]`) and wait for the radio to be in
   transmit, 5 play, then end. The **PTT arbiter** (`0x200653c8`, in `main_idle_loop`) turns the
   request into a key-up through the same checks as any other PTT source. It accepts the
   voice-memory request (bit 12) only in a voice mode with DATA off.
3. **Audio.** The player decodes the WAV into a 2000-frame ring (`0x2047943c`).
   `voice_play_to_dsp_tick` (`0x20067458`, from `main_idle_loop`) moves one 36-sample frame at a
   time to **ring B** (`0x203fbd5e`) while the keyer is busy, and to ring A (the speaker)
   otherwise. The SSIF0 pump (`0x20060778`) sends ring B to the DSP's transmit input. This
   settles who owns the two 12-byte playback rings that zarthur's
   [native-playback-queues.md](https://github.com/zarthur/ic-7300_firmware/blob/main/research/native-playback-queues.md)
   (MIT) mapped but left open ("the voice/TX worker-to-ring ownership"). It confirms his push,
   pop and cursor mechanics, and the producer at `0x20067480`, which sits inside
   `voice_play_to_dsp_tick`.
4. **End.** At the end of the file the keyer drops its request and the arbiter unkeys. Every
   stock cancel path (a key, PTT, a band change, an inhibit that appears mid-transmission) calls
   `fw_voice_tx_stop()` (`0x2004b74c`).

What the loader adds (`sdk/loader/tx.c`):

- **A carrier.** The loader borrows slot T8 for the length of one transmission. It points the
  slot's file name (`0x2019e64c`) at `C:\homebrew\HBTX.WAV` and sets its "file present" flag.
  That file is a silent 8 kHz WAV, 22 s long, which the loader writes at the first arming. Both
  go back once the keyer is idle. The operator's own `voicetx8.wav` is never opened.
- **The samples.** `voice_play_to_dsp_tick`'s call to the ring-B push (`0x20067514`) becomes
  `hb_txr_hook`. While a transmission of the app's is on air (keyer state 5), each frame's
  silence is swapped for the app's queued samples. Before RF is up the frames stay silent, so
  nothing the app queued is lost to the TX/RX switching. The operator's own voice memories pass
  through untouched.
- **The power ceiling.** The firmware's set-point computation (`0x2002044c`) loads RF POWER at
  `0x20020450`. That load becomes `bl hb_rf_power_hook; mov r4, r0`, which returns the lower of
  the setting and the app's ceiling (the **Power** section below explains why there).

### The alternatives, and why not

| Route | Why not |
|---|---|
| **Key PTT ourselves** (the arbiter's request bits, CI-V `1C 00` from inside, the PA lines) and feed ring B | It is exactly what the design rules out: the app's code would decide when the radio transmits. It also skips the keyer's own sequencing, which waits for the radio to be in transmit before the audio starts. On real hardware it is not even known whether the DSP takes ring B without the keyer's state. If the voice-memory route had proved impossible, the plan was to stop and ask, not to build this. |
| **USB MOD input** (SET > Connectors > MOD Input, DATA modes) | The USB codec's audio goes into the DSP without ever passing through the main CPU, so an app has nothing to write to. |
| **The mic path** (DX_REC R) | It runs from the DSP to the CPU. The CPU only reads it (the voice recorder, the level meter). |
| **RTTY transmit** | The CPU's 45.45 Bd engine clocks one bit (`0x00` bit 15) to the DSP. It is FSK and nothing else. |
| **The CW keyer** | It keys a carrier (`0x00` bit 16). There is no audio. |
| **Write a real WAV and send it as T8** | This is fully stock, but it can't stream, so there is nothing for a watchdog to watch. It would also overwrite the operator's T8 and wait on SD-card writes before every transmission. The chosen route keeps the stock keyer and only swaps the samples. |
| **Feed the voice frame ring** (`0x2047943c`) directly | The player owns that ring and paces itself by it. Writing into it means competing with the player for cursors. Swapping samples at the push keeps the firmware's pacing exactly as it is for its own voice memories. |

### What that costs

- **No DATA modes.** The keyer refuses them, and that is the firmware's rule, so the loader
  keeps it: `hb_tx_begin` returns `HB_TX_ERR_MODE` in USB-D. FT8 or WSPR goes out in plain USB,
  through the SSB transmit chain. Turn COMP off and set TBW to WIDE.
- **The UI loop pumps the audio.** `voice_play_to_dsp_tick` runs from `main_idle_loop`, the
  same thread as the app. Ring B holds only 6 ms. An app that keeps the UI thread for tens of
  milliseconds (a full-screen redraw, say) makes the modulator go silent for that long. Yield
  often while on air. tx-tone redraws twice a second.
- **The keyer reads the carrier from the SD card as it plays.** A card that stalls stops the
  frames, and with them the app's audio. The clock limit below still ends the transmission.

## Interlocks

Each one lives in the loader (`sdk/loader/tx.c`). The app's runtime (`sdk/runtime/tx.c`) only
waits. The loader's memory is not protected from an app (there is no MMU separation between
them), so these interlocks guard against bugs, not against an app written to defeat them.

### 1. Arming

Nothing can be transmitted until the operator taps **YES** on the radio's own popup for this
app session. The popup is the stock two-button dialog "Load the preset memory?" (item `0x63`),
borrowed for its duration like the one-button dialog `ui_message_box()` uses. It reads, for
example, "TXTONE wants to transmit / up to 5 s at 10% power, USB. / Any key or touch stops it.
/ Allow until the app exits?". The **loader** shows it, and the loader hides the app's canvas
(GR3) and releases the input grab while it is up. An app can't draw over the question or answer
it for the operator. Consent covers the limits shown and no more: `hb_tx_begin` with a longer
`max_ms`, more power or another mode returns `HB_TX_ERR_PARAMS`. Consent ends when the app
exits, returns or crashes. A new app, or the same one started again, asks again.

*Tested:* a transmission asked for before arming is refused (`HB_TX_ERR_NOT_ARMED`) and never
keys. The popup comes up with the canvas hidden and the grab released, and it names the app. NO
leaves the app disarmed and restores the stock text. YES arms. The grab comes back once the
finger lifts. After the app exits, the next app gets the popup again.

### 2. Duration and the watchdog

There are three limits, and whichever comes first ends a transmission:

- **The app's `max_ms`** (up to `HB_TX_MAX_MS`, 20 s), counted in **samples sent on air**. It
  is exact whatever the timing does.
- **`max_ms` + 1 s of the firmware's own clock**, for a keyer that falls behind and stops
  taking samples.
- **The carrier file's length**, 22 s. At its end the firmware unkeys by itself, whatever the
  loader thinks.

The **watchdog** ends the transmission when the app's queue has been empty for 500 ms of air
time (`HB_TX_WATCHDOG_MS`). The gap goes out as silence, which in SSB is no RF. It watches the
audio running out rather than the time since the last `hb_tx_write`, because an app may
legitimately write half a second ahead. A hung app still ends within about one second: at most
512 ms of queue, then 500 ms of silence.

*Tested:* LONG (audio with no end, 4 s limit) and STALL (1 s of audio, then none), each ended by
the right limit and the right reason.

### 3. Power

An app's `max_power_pct` is a ceiling under the operator's RF POWER, never above it. The cap
sits where the firmware turns RF POWER into the PA's set point (POCV, through the factory
calibration), so every limit the firmware applies afterwards still applies: its own 50 % cap,
the temperature and SWR reductions. The operator's setting is never written. Writing the
setting's RAM copy was tried first and doesn't hold: the firmware reloads it from the band's
stored setting at key-up. Poking 25 still gave POCV 255 on air.

*Tested:* at RF POWER 100 % and a 10 % ceiling, POCV on air is 78 (255 at 100 %) and Po no more
than 10 W. At RF POWER 5 % and the same 10 % ceiling, the operator's 5 % holds (POCV 51). RF
POWER reads the operator's value afterwards.

### 4. Frequency

There is no frequency check of the loader's own. The firmware's check (`0x2004b638` →
`0x2001344c`) decides, with the market version's transmit ranges from the diode matrix. Its
refusal comes back as `HB_TX_ERR_REFUSED`, with the firmware's code in `status.refusal`. An
inhibit that appears mid-transmission, say from a frequency change, is the firmware's to act
on, and the transmission then ends with `HB_TX_END_FIRMWARE`.

*Tested:* at 14.400 MHz (outside 20 m) `hb_tx_begin` is refused with the firmware's code 3,
and the radio never keys.

### 5. Abort

- **A front-panel key or a touch** ends the transmission at once. The loader reads the front
  panel's register file on every UI pass, before the firmware's input handling, so it works
  whether or not the app has grabbed input. A key or finger already down when the transmission
  began counts only once it has been let go. The loader stops through the firmware's own
  cancel, the same one a key press uses.
- **PTT on the mic**, or any other PTT source, belongs to the firmware's PTT arbiter, which
  serves one source at a time. *Untested:* the emulator models no mic PTT line. The stock cancel
  at `0x2004bc18`, which looks at the PTT-source bits, reads as ending voice-memory TX when
  another source asserts, but that reading is unconfirmed.
- **App exit** ends the transmission and the consent: when the app's idle hook goes away the
  loader stops the keyer.
- **App crash.** On stock firmware a data or prefetch abort spins in the abort handler with
  IRQs masked, so the radio freezes, keyed if it was transmitting. The loader now owns those
  two vectors (`fault.S`). It runs all app code inside `hb_guard_call`. A fault from the UI
  task, with that task's stack inside the app's region (the app, or a firmware function it
  called), returns to the loader instead of the faulting instruction. The loader then takes the
  app down (hooks, input grab, canvas), stops any transmission and says so in a popup. Every
  other fault goes to the stock handler exactly as before.
  - *Not caught:* undefined instructions (the firmware's handler is also its lazy-VFP switch),
    faults in an app's `audio_hook` (it runs in an interrupt), and an app that hangs without
    faulting. For a hang, the watchdog above ends the transmission within about a second,
    provided the UI loop still runs. An app that spins without yielding stops the UI loop too,
    and nothing in the firmware watches for that: it has no hardware watchdog running. A crash
    inside a firmware call that holds a lock would leave the lock held.

*Tested:* NB mid-transmission and a touch mid-transmission each end it, with the right reason.
`TXCRASH` (`sdk/loader/test_apps/txcrash`) reads `0x30000000` a second into a transmission:
the loader records the data abort at that address, the radio unkeys, the app is torn down, a
popup says what happened, CI-V still answers, and another app starts afterwards.

### 6. No transmission at boot or load time

Only `tx_begin` starts the keyer, and only after a YES given in this app session. The flag is
cleared before an app's entry runs and again whenever no app is resident. Booting, loading
and an app's start-up therefore cannot transmit. The carrier file is written at arming, which
transmits nothing.

*Tested:* no key-up while TXTONE loads and sits idle for 4 s.

## Tests

`sdk/examples/tx-tone/test_emu.py` covers every interlock above, plus the audio itself. The
modulator's output ("txaudio", what the radio would put on the carrier) carries 1500 Hz for
1 TONE, and 700 Hz and 1900 Hz for 2 TONE, by FFT. Run it on the build host:

```
bash -c '"$PY" sdk/examples/tx-tone/test_emu.py --shots "$RUNNER_OUT/shots"'
```

It runs under `-icount shift=1,sleep=off`, with every wait in the firmware's own milliseconds,
so the counts and tones come out exact (1500 Hz, 24012 samples for 3 s, unkeyed 6 ms after a
crash). In real time (`--icount off`) on a loaded host the UI loop, which pumps the keyer,
fell far enough behind that tones came out 6 % low and the clock limit ended transmissions
before the sample count. That is the emulator's clock (machines/ic7300/README.md, "No run mode
is both real time and right"), but it also shows what an app that starves the UI loop would do
on a radio. `sdk/tools/test_sdk_emu.sh` runs it with the other SDK tests.

## On real hardware

- The DSP must take ring B to the modulator in a voice mode. It does for the stock voice
  memories, and this route uses nothing else. The emulator needed its two DR_AF words swapped
  to match (`machines/ic7300/hw/dsp.c`).
- The level: the keyer's samples pass the DSP's MOD level and the SSB chain's ALC. How loud an
  app should be for full power on a real radio is unmeasured. tx-tone uses 0.7 of full scale.
- Cache: the loader and the firmware share the queue on one core, so there is nothing to
  clean. The carrier file is written through the firmware's own file RPCs.
- The crash guard's abort-mode code is small and runs on the firmware's abort stack (256
  bytes, set by the reset handler). It has only ever run in QEMU.
