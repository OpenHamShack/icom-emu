# `probe`: what the emulator can't tell us, measured on the radio

A read-only homebrew app for the day there is a real IC-7300. It measures the things the
emulator can only guess (clock settings, CPU load, which RAM the firmware really leaves
alone, the RX-audio tap's real rate, the internal links, the radio's identity) and reports
every 10 seconds, twice: as CI-V frames on the radio's CI-V port and as lines appended to
`\homebrew\probe.log` on the SD card. A small status page on the screen shows it is running.

The step-by-step procedure for the radio (backup, install, run, uninstall, recovery) is
[`docs/PROBE-IC7300.md`](../../../docs/PROBE-IC7300.md). This file is the app's reference.

## Build

```
python3 sdk/tools/build_app.py --keep sdk/examples/probe/build -o PROBE.BIN sdk/examples/probe/*.c
```

Copy `PROBE.BIN` to `\homebrew\` on the card and start it from MENU > SET > SD Card >
Homebrew Apps (loader firmware needed: [`sdk/loader/`](../../loader/)).

## On the screen

| | |
|---|---|
| **EXIT** (button, or the EXIT key) | stop: the last window is written, the screen comes back |
| **CIV ON / CIV OFF** | send the lines on CI-V too, or only to the SD log |
| **RADIO 30S** | hide the page for 30 s so the radio's own screen and keys work (switch the scope on or off, close the squelch), then it comes back. The probe keeps measuring meanwhile |

![status page](screenshots/status.png)

## What it measures

Each kind of line has a tag, and at start the probe writes one `<tag>.why` line per tag
saying what it tells us. "Emulator" says what the line reads in the emulator, and so whether
the number means anything before it has come from a radio.

| Tag | Reads | Tells us | Emulator |
|---|---|---|---|
| `id` | the running image's `IC-7300 Ver` literal; the DSP program, DSP data and FPGA versions the DSP reported (`0x203def00` +0/+0xd/+0x1a); the front panel's identify reply (`0x203dca96` +1..3, raw); the diode-matrix scan and region code (`0x20390214`, `0x20390212`); the CI-V address; a CRC-32 of the EEPROM settings mirror (`0x203de4cc`, 0x5e0 bytes); which flash slot booted (the marker at `0x187f0000`, through the XIP window) | which firmware, DSP, FPGA and front-panel code this radio runs, its region and diodes, a fingerprint of its settings, and whether slot A or B is live. Written at start and again at exit, so a changed EEPROM CRC shows a setting changed meanwhile | the emulator's own tags and diodes; real on a radio |
| `clk` | FRQCR / FRQCR2 (CPG, `0xFCFE0010/14`); a fixed loop timed with `hb_clock32()` (`bench_ostm`); every window, `hb_clock32()` counts per RTOS tick (`ostm_per_ms`), OSTM0 CMP (`ostm_cmp`), the clock's backward steps in the tick ISR and the UI loop (`clock_back_tick`, `clock_back_ui`) and how often it caught a tick the RTOS had not counted yet (`clock_owed_gic`, `clock_owed_seen`; `sdk/api/clock.md`) | the CPU, image, bus and peripheral clocks the firmware set. The PLL itself can't be read (EXTAL x 30 or USB_X1 / 4 x 32, by a pin), so `pll_hz` is inferred from P0 = 32 MHz. Nothing on the radio checks that premise (the tick and OSTM0 both run from P0); the log's timestamps against the receiving PC's clock can. `ostm_per_ms` = `ostm_cmp` + 1 (within a few counts) and `clock_back_*` = 0 check the SDK's clock on silicon; `bench_ostm` gives the radio's speed against the emulator's | FRQCR is whatever the firmware wrote to plain RAM (the CPG is not modelled); the bench is the host's speed |
| `cpu` | at each 1333/s tick (the loader's audio hook), which RTX task was running (`os_tsk.run`, `0x20390a70`); the idle task is the one with priority 0 | how busy the radio is: idle share over the window, split by whether the scope was on (`g_scope_state_mode`) | the emulator's idle share, which depends on the host; meaningful only on a radio |
| `tasks` | the same samples, by RTX task id | which tasks use the CPU. Task ids map to entries in the `stack` lines | as above |
| `mem` | a copy of 0x205DD000-0x205FFFFF taken at start, compared every window; and a 192 KiB pattern the probe lays in its own heap, checked every window | whether anything writes RAM the homebrew loader relies on being free. The gap is read only; the pattern is only in the app's heap, so the probe never writes outside its own memory | should be all zero changes; real hardware (DMA, the GPU) is the test |
| `heap` | the firmware's C heap free list (head `0x20390b00`, block +0 size, +4 next) | free bytes, fragments and the largest block, over time | the emulator's heap use |
| `stack` | each task's TCB (`os_active_TCB`, `0x204201a4`): stack base and size, RTX's magic word at the bottom, and the lowest non-zero word | each task's deepest stack use. RTX here fills no pattern (`rt_init_stack` writes only the magic word), so this assumes the stacks started zeroed, as the pool is after boot; it can only overstate use, never understate it | the emulator's task stacks |
| `audio` | its own audio hook: blocks, samples, sum of squares and peak per window, `hb_clock32()` at the first and last block; the squelch-open flag at each block, the SQL level and the AF pot | the RX-audio tap's real sample rate (48000 expected) against `hb_clock32()` and against the RTOS tick, the level (RMS and peak of int16; `read_probe.py` adds dBFS), and whether blocks keep coming with the squelch closed | the DSP model's audio; the rate is the emulator's |
| `link` | SCIF3 (front panel) and SCIF5 (DSP) registers, read at each tick: FDR (FIFO counts), FSR, LSR (overrun), and SMR/BRR/EMR | the firmware keeps no byte or frame counters on these links (none found in the 1.42 listing), and the only way to count bytes read-only would be to read FRDR, which takes the byte from the firmware. So this samples link activity (share of ticks with RX data waiting or TX busy), overruns, and the baud rate the registers set | the models' FIFO behaviour is simplified (no TX FIFO), so the shares mean little; the baud is real |
| `start`, `exit` | | the probe's version and ABI; at exit, counts of lines, CI-V frames (and skipped ones), SD appends and failures | |

## Reading the output

**A line** is plain ASCII:

```
P <n> <ms> <tag> key=value key=value ...
P <n> <ms> <tag>.why <free text>
```

`<n>` counts lines from 1 since the probe started (a gap is a lost line); `<ms>` is the
radio's millisecond clock (the RTOS tick). On the card every line ends CR LF, and a restarted
probe carries on the same file, starting again from `P 1`.

**On CI-V** each line is one or more frames:

```
FE FE F0 <radio> 7F <kind> <seq> <up to 88 text bytes> FD
```

- `F0` is the destination: an address no Icom radio or controller uses (radios are
  0x02-0xA4, controllers conventionally 0xE0-0xEF, 0x00 is broadcast).
- `<radio>` is the radio's own CI-V address (0x94 by default).
- `7F` is a command byte outside the radio's table (0x00-0x2A).
- `<kind>` is `C` when the line continues in the next frame and `L` on a line's last frame.
- `<seq>` is 0x30 + a frame counter mod 64, so a lost frame shows.

**Why frames rather than raw ASCII.** The only safe way out of the CI-V port is the
firmware's own reply path: `civ_tx_pump` sends what a CI-V command handler stages, through
the echo-checked, collision-handling sender. Raw ASCII would mean writing SCIF0's transmit
register directly, past that sender and against the probe's no-peripheral-writes rule. On a
`[REMOTE]` bus shared with an amplifier or tuner, an unframed burst is exactly what the
collision handling exists to prevent. A frame to an address nobody uses, with a command
nobody sends, is what CI-V software already ignores: hamlib and the logging programs keep
only frames addressed to their own controller address. The probe stages a frame only when the
reply path is idle, so a real command always goes first. It gives up on a line after 2 s of
a busy bus, and counts it (`civ_skipped` in the exit line). The SD log always has every line.
Even so, close CAT software while the probe runs: a program that reads every frame would see
unknown ones.

**`read_probe.py`** reads either copy and prints one row per line, with the `.why` text as a
heading the first time each tag appears:

```
read_probe.py --serial /dev/ttyUSB0 --baud 115200 --save civ.bin   # the radio's USB port
read_probe.py --unix SOCKET                                         # the emulator's CI-V
read_probe.py --log probe.log                                       # the SD card copy
read_probe.py --raw civ.bin --lines                                 # replay a capture, verbatim
```

**From the emulator** (`test_emu.py`, workstation at load 55, 23 Nov 2026), one row of each,
via `read_probe.py --log`:

```
 61.339s  id     main=1.42 main_at=0x20069680 dsp_prog=3.11001.0700 dsp_data=2.00001.0000 fpga=3.16001.1300 front_raw=31.30.30
 61.340s  clk    frqcr=0x00001035 frqcr2=0x00000001 pll_hz=384 MHz cpu_hz=384 MHz g_hz=256 MHz ... p0_hz=32 MHz bench_ostm=3737
 61.344s  mem    gap=0x205dd000 gap_bytes=140.0 KiB gap_zero_bytes=140.0 KiB gap_ff_bytes=0 ...
 61.350s  stack  id=1 prio=6 entry=0x201871f1 base=0x204161a0 size=800 max_used=152 headroom=644 magic=ok running=no
 81.378s  cpu    samples=12093 idle_pct=54.200 ... scope_mode=0 screen=99
 81.379s  tasks  t255=54.200 t2=44.900 t10=0.800
 81.379s  audio  blocks=12093 samples=435348 sps_ostm=43221 sps_tick=43534 rms=5795 peak=8520 zero_blocks=0 blocks_sql_closed=0 ...
 81.379s  link   ch=scif3-front ... baud=38461
 81.381s  heap   free_bytes=102.2 KiB free_blocks=79 largest=102480 arena_bytes=340.0 KiB list=ok
107.808s  exit   windows=3 lines=65 civ_frames=115 civ_skipped=0 sd_appends=4 sd_failures=0 ...
```

How to read some of it. Task 255 is RTX's idle task, and task 2 (priority 7) is the UI task
the probe itself runs in. `front_raw` is ASCII ("100"). The DSP and FPGA strings are what the
emulator's DSP model reports. `sps_ostm` is below 48000 because the loaded host made the
emulator miss audio blocks. That run predates `hb_clock32()` (December 2026): the probe then
read OSTM0's CNT as a free-running counter, which only the emulator's old OSTM model made it, so
its `bench_ostm` and the `ostm_per_ms` of 32 500-37 000 it reported then are not comparable with
later runs. `ostm_per_ms` is now `ostm_cmp` + 1 = 32001 to within a few counts (the two ends of a
window are not read at the same instant): a build host run 1203-193605-6cf481 read 31999-32002. A clock
that slipped a tick in a window would be about 3 counts further off, and would show in `clock_back_*`.

## Why it can't change the radio

The guarantee, plainly: **the probe writes no flash, no EEPROM and no setting, never
transmits or keys PTT, and writes no peripheral register.** What it does write is listed
here, all of it:

1. **Its own memory**: its image, bss and stack in `HB_APP_REGION`, its heap, and the
   framebuffers the SDK canvas uses. The memory check's pattern is only in its own heap.
2. **The SDK's own writes**, made by the runtime on its behalf: the canvas puts VDC5
   graphics plane GR3 over the radio's UI and gives it back on exit (`sdk/runtime/gfx.c`),
   and the input grab, idle hook and audio hook are fields of the loader's API block.
3. **The CI-V reply staging** (`civ_out.c`): the bytes a real CI-V read handler writes, in
   the firmware's reply buffer (`rxbuf+0x66`, its ready flag, and bit 0x40 of the driver
   state). The firmware's own pump then sends them. Only when idle; nothing else in the CI-V
   driver is touched.
4. **One file on the SD card**, `\homebrew\probe.log` (a constant path), through the
   firmware's own file RPCs (open, seek, write, close), as the voice recorder writes its
   files.

Everything else is a read: firmware RAM, the CPG, OSTM0, and the status registers of SCIF3
and SCIF5. It never reads SCIF FRDR, which would take a byte away from the firmware. It calls
no firmware function except the SD file RPCs (directory listing, open, seek, write, close).
No CI-V command is sent to the radio, so no setting can change by that route either.

**The test that backs this**, `test_emu.py`, runs the probe in the emulator with the flash
as a file QEMU saves after every erase or program, the EEPROM as a drive it writes back after
every change, and every flash command and I2C address phase logged
(`RZA1H_DEBUG=spibsc,riic2`). From just before PROBE is tapped until just after EXIT it
checks:

- the flash file is byte-identical, and the log has no flash command;
- the EEPROM file is byte-identical except for what the launch itself writes, and the log
  has no other I2C write;
- the DSP model never reports transmit (`/machine/dsp` `tx-meters`, polled every 2 s).

Then it checks that the SD log and the CI-V capture hold the same lines, in order, with
every tag.

What the launch writes was found on the first run, not assumed. Tapping a row in the picker
makes the firmware save two things in EEPROM region 2: the tapped row's list entry (EEPROM
`0x1f58`) and the borrowed PLAYER SET screen's list cursor (`0x1da8`; the loader README's
"Picker limits" foresaw this one). Both are written before the app's first instruction, and
any app launched from the picker causes them. The test shows this rather than asserting it:
it first launches `control/main.c`, an app that only waits for EXIT, and requires exactly
those bytes and nothing else. The probe is then held to the same rule.

One emulator, about four minutes, on the build host or locally:

```
bash -c '"$PY" sdk/examples/probe/test_emu.py'
python3 sdk/examples/probe/test_emu.py [--seconds 45] [--out DIR]
python3 sdk/examples/probe/test_read_probe.py      # the reader's parsing, no emulator
```

`rehearse.py` is the radio procedure run on the emulator end to end. It installs the loader on
stock 1.42 through the radio's own SD-card firmware update, runs the probe with the same
checks, then puts stock 1.42 back the same way and compares the chip with stock, region by
region.

## Files

| File | |
|---|---|
| `main.c` | the loop, the status page, the window flush |
| `measure.c` | every measurement, and the tick sampler on the audio hook |
| `out.c`, `out.h` | line formatting and the per-window batch |
| `civ_out.c` | lines as CI-V frames, through the firmware's reply staging |
| `sdlog.c` | the append to `\homebrew\probe.log` |
| `fw142.h` | the 1.42 addresses it reads, each cited |
| `read_probe.py` | the host-side reader |
| `test_emu.py`, `probe_emu.py` | the read-only emulator test and its harness |
| `control/main.c` | the test's control app: waits for EXIT, nothing else |
| `test_read_probe.py` | the reader's frame and line parsing, without an emulator |
| `rehearse.py` | install, run, uninstall on the emulator |
