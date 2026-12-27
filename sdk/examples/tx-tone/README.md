# tx-tone: a tone burst through `hb/tx.h`

The SDK's transmit path in one screen. The design and every interlock are in
[`../../api/tx.md`](../../api/tx.md).

> **Transmits.** Only on a frequency you may use, into a dummy load, and with your hand near the
> radio. So far it has only ever run in the emulator.

Put the radio in **USB** on a frequency you may use, then start TX TONE from Homebrew Apps.

| Button | Does |
|---|---|
| ARM | Asks you, on the radio's own popup, to allow this app to transmit: at most 10 % power, 5 s at a time, in USB, until it exits |
| 1 TONE | 1500 Hz for 3 s |
| 2 TONE | 700 + 1900 Hz for 3 s (the two-tone test) |
| LONG | 1500 Hz with no end. The loader's duration limit stops it at 4 s |
| STALL | 1 s of 1500 Hz, then no more audio. The loader's watchdog stops it 0.5 s later |
| X (or EXIT) | Quits, which also ends any transmission and the permission |

Any key, or a touch anywhere, stops a transmission at once. The bottom lines show what the loader
reports: the state, the power in force against your RF POWER setting, and why the last
transmission ended.

## Test

`test_emu.py` boots the emulator with the modulator's audio on a socket and checks every
interlock from the outside, through the PA's meters, the power set point and the transmit
audio's spectrum. It also checks a deliberately crashing app,
[`../../loader/test_apps/txcrash`](../../loader/test_apps/txcrash/main.c). Run it on the build host:

```
bash -c '"$PY" sdk/examples/tx-tone/test_emu.py --shots "$RUNNER_OUT/shots"'
```
