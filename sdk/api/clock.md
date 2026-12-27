# Clock

Current state (December 2026). `hb/input.h` gives apps two clocks:

| Call | Unit | Wraps | Use it for |
|---|---|---|---|
| `hb_millis()` | RTOS ticks (1.00003 ms) | 49 days | timeouts, frame pacing, anything coarse |
| `hb_clock32()` | P0φ counts, `HB_CLOCK32_HZ` = 32 MHz | 134 s | intervals under a millisecond, rates, profiling |

Both are monotonic. Take differences as `uint32_t` (or compare them as `int32_t`); never compare
raw readings. `hb_clock32()` is safe in interrupt context (the audio hook uses it) and costs a
handful of peripheral reads, about a microsecond.

## Don't read OSTM0 or OSTM1 yourself

Neither is a free-running counter on the radio.

- **OSTM0** is RTX's tick, in interval mode (R01UH0403EJ0700 ch. 11): CNT counts *down* from
  CMP (32000 in 1.40–1.42) at 32 MHz, reloads at the bottom and raises GIC 134, so a tick is
  CMP + 1 = 32001 counts. Two reads of CNT more than a tick apart say nothing.
- **OSTM1** is the firmware's busy-wait timer (`ostm1_busywait_delay_us`, `notes/kernel-rtos.md`):
  started from zero for each delay, then stopped (TT) and clock-gated (STBCR5), so it stands
  still most of the time.

The SDK read OSTM0's CNT as a free-running up-counter until December 2026, because the
emulator's OSTM model counted that way. The model now does what the silicon does
(`hw/rza1/ostm.c`), and everything in the SDK that measured time with CNT uses
`hb_clock32()`: the audio ISR's lost-block detection (`runtime/audio.c`), the probe's
benchmark, sample-rate and clock lines (`examples/probe/measure.c`).

## How `hb_clock32()` works

`sdk/runtime/clock.c` has the full reasoning. In short:

    clock = ticks × (CMP + 1) + (CMP − CNT)

with `ticks` the firmware's tick count (`fw_tick_ms`, RTX's `os_time`) and CMP read from OSTM0
at every call rather than assumed. Both parts come from the same counter, so they never drift
apart, and the result counts P0φ exactly.

The race is at the reload: CNT starts the new tick before the tick handler has incremented
`os_time`, and for that moment the sum is a whole tick behind. From the 1.42 listing, the tick is
owed while GIC 134 is pending, while it is active, and for about 100 instructions after the EOI
until `rt_systick` increments `os_time` (with interrupts enabled, so another ISR can land there).
`hb_clock32()` reads the first two from the GIC's set-pending and active registers, and catches
the third from its own previous reading: if the tick count hasn't moved since a reading that was
further into the tick, the counter must have reloaded in between. The GIC is not trusted while
CNT reads 0 (an interrupt raised as the counter reaches 0, before it reloads, would otherwise put
the clock a tick ahead); the remembered reading only in the first half of a tick, so a wrong
correction cannot feed itself. A reading whose tick count changed under it, or whose counter
reloaded between the counter read and the GIC read, is retried.

Limits, said plainly:

- the very first reading after the app starts, if it lands in the ~1 µs after the EOI with no
  earlier reading in that tick, can be one tick late; it is never earlier than a reading before it;
- an interrupt held off for more than a tick (two reloads owed) is not handled; the RTOS loses
  time then too. The emulator without `-icount` does that on a busy host (its timers run late),
  so there the clock follows the RTOS's lost time rather than the virtual clock;
- P0φ = 32 MHz is the firmware's clock setting, read from the emulator and inferred on the radio
  (the probe's `clk` line); the clock is as accurate as the radio's crystal.

## Tested

- `sdk/loader/test_clock.py` (in `sdk/tools/test_sdk_emu.sh`): the test app
  `loader/test_apps/clock` reads the clock back to back in the UI loop and at every audio block in
  the tick ISR, for 20 guest seconds. Every reading must be later than the one before it and
  within its tick-count window; the GIC correction must have fired; and the clock must advance as
  far as QEMU's virtual clock.
  A build host run 1203-193605-6cf481, on each of 1.40, 1.41 and 1.42: about 26 700 ISR and 8 M UI
  readings, 84 GIC and 3-5 remembered-reading corrections, no backward step, and the clock within
  0.25 ms of the virtual clock over 20 s. The probe test, without `-icount`, saw thousands of GIC
  corrections (QEMU's timers run late on a busy host) and still no backward step.
- On a radio: not yet. The probe's `clk` line reports backward steps (`clock_back_tick`,
  `clock_back_ui`) and how often each correction fired (`clock_owed_gic`, `clock_owed_seen`), so
  its first run on silicon answers that.
