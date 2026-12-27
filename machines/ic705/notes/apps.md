# ICAP apps on the emulated IC-705: SAT tracking, FT8 decoding, APRS

Work of 22 Nov 2026 on branch feature/705-apps. Firmware is SQ6EMM's patched 705E140
(20261119v14, and v8 for SAT); how it is built, how the apps load and what they are is in
notes/sdcard.md ("ICAP apps") and notes/sq6emm.md. Screenshots are in
`private/ic705/apps-evidence/`: they show Icom's UI, so they stay private. No firmware,
app binary, orbital data or generated audio is in the repo.

## Results

| App | Firmware | Result |
| --- | --- | --- |
| SAT.app 0.36 (Podly27) | v8 | Tracks the ISS through a pass: Doppler-corrected downlink on VFO A, uplink on B, AZ/EL/range, pass countdown. AZ/EL/range match an independent SGP4 calculation to the displayed digit, Doppler to about 60 Hz. |
| FT8.APP (SQ6EMM v14 bundle) | v14 | Decodes all four signals of a test recording, every period, at the SNRs they were made with (-3, -8, -12, -15 dB), DT 0.0 (0.3 for the one made at +0.3 s). An owner-confirmed CQ reply is captured and verified below. |
| APRS.APP (v14 bundle) | v14 | With GPS TX Mode = APRS, decodes every packet of a 1200 Bd AFSK recording: RX HISTORY shows the station, locator, bearing and distance, and APRS.LOG on the card has each frame. |

## What had to change in the machine: the radio's clock was frozen

705E140 reads the RX8130 RTC once at boot (about 9.7 s), sets its update interrupt (Control0
0x1E = 0x20, UIE), and from then on keeps its clock by that interrupt, re-reading the time
registers once a second. The machine had no interrupt, so the clock stood still at the boot
second: the status bar read 12:00 two minutes in, and RAM dumps at 30, 60 and 90 s all held
second 9 in the time struct at 0x20380653 (yy mm dd wday hh mm ss). That is what
notes/sdcard.md called "the RTC runs slow under icount". It stopped both apps that care: FT8
captures on a 15 s edge of the radio clock, and SAT needs time to pass.

Fix, commit "ic705 rx8130: the update interrupt on IRQ0": the RX8130 model pulses /IRQ low for
7.8 ms at every RTC second while UIE is set, wired to IRQ0.

- IRQ0 because the firmware sets ICR1 = 0x0001 (IRQ0, falling edge) at 1.8 s, the RTC driver
  (0x200e3798) puts P8_2 on its IRQ0 function, and the service manual's CPU symbol has
  RTC_IRQ by P8_2.
- A pulse, not a level held until UF is cleared: the firmware clears IRQRR but never UF, and
  the held-level version got exactly one interrupt.
- With it the firmware reads the RTC every second and the clock runs (12:00 at 30 s, 12:01 at
  75 s). `regress_boot.sh` still passes (its screen is taken at 12:00).

Radio UTC is therefore `-rtc base=` plus guest time. Under `-icount shift=3,sleep=off` guest
time runs at roughly a quarter of host time on the build host once booted (a 200 s guest session
took 10-15 minutes). Timing inside the guest (audio, the clock, FT8 periods) is all in
guest time and consistent.

## The driver: app_run.py, app_demo.sh

- `tools/app_run.py` boots the machine headless and plays a script of steps (tap, key, af,
  af-on-period, shot, shots, hmp, wait/until), timed in guest milliseconds.
  `af-on-period SPEC 15` sets the audio source within a few ms of a 15 s boundary of the radio
  clock and prints the error.
- `--gps LAT,LON[,ALT]` puts a GPS receiver on SCIF2, where 705E140 drives a Sony
  CXD5603-style module. The firmware sends `@GSTP`, `@GVI`, `@GSOP 1 1000 0`, `@GSBA 1`,
  `@BSSL 0x000040EF`, `@ABPT 60`, `@ABUP 1`, `@AEPS 1`, `@PSPM 0x1`, `@GNS 0x09` and `@GSP`, and
  waits for `[CMD] Done` after each; the reply strings sit in the image next to the command
  table (0x2030c174). Every command is answered; GGA, GSA, RMC and ZDA follow once a second of
  radio time. The radio then shows the GPS icon, and GPS POSITION reads 56°00.00'N
  3°12.00'W, IO86JA, ALT 50 m.
- The C GNSS model now offers the same sentences without a Python receiver:
  `-global ic705-gnss.lat=56 -global ic705-gnss.lon=-3.2
  -global ic705-gnss.alt=50 -global ic705-gnss.fix=on`, or
  `webpanel.py --gps 56,-3.2,50`. QMP `/machine/gnss` and fpctl `gps LAT LON ALT`
  can move the fix at runtime (bring-up.md, "Native position"). `app_run.py --gps`
  and `app_demo.sh sat` keep their external chardev route; an attached SCIF2
  chardev takes precedence over the built-in receiver.
- The scripts are in `tools/app_scripts/` (`sat.txt`, `ft8.txt`, `aprs.txt`,
  `clock_check.txt`). Coordinates are those of the 480x272 LCD.
- `tools/app_demo.sh ft8|sat|aprs` does a whole run: build the card, boot, play the script, and
  copy the card's app folder back.

```
machines/ic705/tools/app_demo.sh ft8
machines/ic705/tools/app_demo.sh sat
machines/ic705/tools/app_demo.sh aprs
```

Two lessons for runs on the build host:

- The runner copies files left at the top of `$TMPDIR` home. A 4 GiB card there made a run
  spend half an hour copying it back. app_demo.sh keeps the card in `$TMPDIR/app-demo/`.
- After adding a WAV or TLE under `private`, run the build host's private-asset sync.

### UI paths found (v14 and v8 alike)

- **MENU:** page 1 has SET at (428, 206). The page 2 dot is at (275, 243). Page 2 has CD
  (RX History) at (240, 90) and GPS at (145, 185).
- **SET:** the down arrow (450, 160) steps one page; the up arrow does not wrap from page 1.
  Page 4 lists Others, Transverter and Apps (row 3, y 180).
- **Apps list:** the first row is "N apps, tap to rescan", or "STOP <app> (auto)" while an
  autostarted app runs. Apps follow at y 117, 180 and so on.
- **Mode button** (43, 39): opens MODE (SSB, CW, RTTY, AM / FM, DV, WFM, DATA).
  - The panel closes on every choice.
  - RTTY at (238, 192) steps RTTY, RTTY-R, FT8, JT4, PI4, Q65, WSPR when pressed again in
    RTTY.
  - FM is at (52, 241).
- **GPS (MENU page 2):** GPS Set, GPS TX Mode (row 2, y 115), GPS Information, GPS Position
  (row 4).
  - GPS TX Mode lists OFF, D-PRS, NMEA and APRS.
  - The EXIT key is not taken on these list screens. Use the back button at (450, 240).

## SAT.app

- **Inputs** (all in `private/ic705/apps/sat-run/`):
  - SAT.APP. This is Podly27's 0.36 SAT.app with header flag 0x2 (autostart) added. The CRC
    covers only image and relocations, so the header edit is safe.
  - His SAT.CFG (ISS, SO-50, AO-91, AO-123, SO-131).
  - SAT.TLE.
  - AUTORUN.CFG holding `SAT.APP`.
- **SAT.TLE** was made with the repo's own tool, from CelesTrak (AMSAT fallback; SO-131 as OMM
  CSV), at 07:52 UTC on 22 Nov 2026. Epochs were 2026-11-21 10:10 to 22:34. The app accepts
  records up to 7 days old against radio UTC, and the radio clock was set to 22 Nov.

  ```
  git clone https://github.com/Podly27/sat-tracker-for-icom   # MIT, scratch dir
  python3 tools/update_tle.py --config .../SAT.CFG --output .../SAT.TLE --max-age-hours 72
  ```
- **Position.** SAT reads no file for it. It waits for a fix ("WAIT FOR GPS",
  "%02u:%02u:%02u UTC GPS FIX"), so it needs `--gps`; a manual position was not tried. Used
  56.0 N 3.2 W (IO86JA, central Scotland).
- **Time.** `--rtc 2026-11-22T16:46:30`, 20 s into an ISS pass over that point: AOS 16:46:10,
  LOS 16:56:40, maximum elevation 33 degrees. The pass came from SGP4 on the same SAT.TLE
  (python sgp4 in a scratch venv).
- **What it does.** The loader starts it 15 s after boot. It then takes over the radio:
  - FM, SPLIT, FIL1;
  - VFO A on the 437.800 downlink with Doppler correction;
  - VFO B on the 145.990 uplink;
  - CTCSS 67.0;
  - "RX: ISS 9:49" under the frequency, counting down to LOS.

  MENU > SET > Apps > SAT.APP shows its window. At 16:48:06 it read:

  ```
  ISS / FM REPEATER IN RANGE
  16:48:06 UTC  GPS FIX
  AZ 235 EL +09  1524km
  RX A 437.809.235
  TX B 145.986.921 SPLIT
  ISS pass: 8:41 left
  CTCSS 67.0 Hz / priority 1
  ```
- **Check against SGP4.** The independent calculation for the same TLE and place (python
  sgp4, simple spherical-earth topocentric code) agrees exactly on geometry:

  | UTC | Radio AZ / EL / range | SGP4 AZ / EL / range |
  | --- | --- | --- |
  | 16:48:06 | 235 / +9 / 1524 km | 235.0 / 9.4 / 1524 km |
  | 16:48:36 | 231 / +12 / 1339 km | 231.3 / 12.6 / 1339 km |
  | 16:49:21 | 223 / +18 / 1080 km | 223.0 / 18.4 / 1080 km |

  The Doppler agrees within about 60 Hz at 437 MHz. At 16:46:50 the radio showed
  437.809.66 / 145.986.77 and the calculation gives 437.80966 / 145.98678. At 16:48:06 the
  radio showed RX 437.809.235 against a computed 437.80918; it updates the VFO in steps.
- **Dependencies.** A GPS fix (NMEA on SCIF2), a running RTC, and TLEs within 7 days of radio
  UTC.
  - With no fix it holds at "WAIT FOR GPS".
  - With no TLE (the earlier card) it stops at "No usable orbit / update SD".
  - It also wants WLAN to refresh orbits at start. There is none here ("NET: OFFLINE"), so it
    uses the card's SAT.TLE.
  - It never keys PTT.
- **Evidence:** `sat-tracking-iss-1646.png`, `-1647`, `-1649`, `sat-window-164806.png`,
  `sat-window-164921.png`, `sat-apps-list-auto.png`, `sat-montage.png`.

### External GNSS check (25 Nov 2026)

Ran `app_demo.sh sat` locally in the container with SQ6EMM v8, the supplied
`sdcard-sat.img` app/config, and the external `app_run.Gps` SCIF2 receiver.
The invented fix was 56°N, 3.2°W, 50 m; RTC base was
`2026-11-25T15:59:10,clock=vm`. No guest memory writes or CI-V setting commands.
`sat.txt` now also reads firmware GPS position/time with CI-V `23 00`, and
captures GPS POSITION after hiding the app. All images and decoded inputs stay
private; no firmware or image crops are stored here.

The supplied card had SAT.app and SAT.CFG but no SAT.TLE or AUTORUN.CFG.
Extracted its Apps folder into private scratch `ic705/apps/sat-run`, set the
app header's autostart flag as above, and added AUTORUN.CFG naming SAT.APP.
Used the documented upstream MIT `tools/update_tle.py` (repository commit
`914db8b1e98098df8c4b425dbe5ee64c623e3b6f`) with that unchanged SAT.CFG and
`--max-age-hours 72`. It fetched all five configured objects from its public
orbital-element sources; epochs were 23–24 Nov. The combined SAT.TLE SHA-256 is
`9f39f109498a0add044c5d40a3697f68facc524e5aad31f64a5261eda7c716d0`.
The cache copied back from the run's card has the same hash. Unlike the older
22 Nov run above, this check uses the supplied app binary and new elements;
the old pass times must not be reused with them.

`sat_pass_check.py` compares transcribed screenshot readings against independent
Python sgp4 2.25 (MIT), using a WGS84 geodetic observer, Earth rotation and radial
velocity for Doppler. For these elements the ISS pass is 15:58:43–16:09:16 UTC,
maximum elevation 36.8°. Detailed window readings agree to the displayed degree
and kilometre; RX differs by at most 39 Hz and TX by 14 Hz in these samples:

| UTC | SAT AZ / EL / km | SGP4 AZ / EL / km | SAT RX / TX (Hz) |
| --- | --- | --- | --- |
| 16:00:47 | 242 / +9 / 1525 | 242.16 / 9.42 / 1525.44 | 437809380 / 145986872 |
| 16:01:17 | 239 / +12 / 1337 | 238.81 / 12.63 / 1336.53 | 437809061 / 145986978 |
| 16:01:32 | 237 / +14 / 1245 | 236.71 / 14.46 / 1244.96 | 437808832 / 145987055 |

The app says GPS FIX, FM REPEATER IN RANGE, and SPLIT. Its cached countdown
predicts LOS at 16:09:27, about 11 s late: treat that as an approximate pass
window, separately from its accurate instantaneous geometry. The checker allows
30 s for that countdown (see the build host re-run below), 1°/2 km for geometry, and 100/40 Hz for RX/TX updates.
This is a screenshot review plus an independent numerical check; the orbit
checker does not OCR images or establish that an on-air satellite is operating.

**Which elements.** The `SAT.TLE` above (SHA-256 `9f39f109…`) exists only in an isolated container. `private/ic705/apps/sat-run/` on the test hosts still holds the 22 Nov
elements (SHA-256 `9614b561…`), for which `app_demo.sh sat`'s default `--rtc
2026-11-22T16:46:30` is inside the pass. A sample only means something against the
`SAT.TLE` that was on the card; `card-apps/SAT.TLE` in the run's output is that file.

**A build host re-run at integration (25 Nov 2026)**, 22 Nov elements, default RTC:
CI-V `23 00` read 56°00.00'N 3°12.00'W, 50 m, fix valid, at 16:47:09 and 16:49:32,
and GPS POSITION showed 56°00.00'N, 3°12.00'W, IO86JA, 50 m. Transcribed windows:

| UTC | SAT AZ / EL / km | SGP4 AZ / EL / km | SAT RX / TX (Hz) | SGP4 RX / TX |
| --- | --- | --- | --- | --- |
| 16:48:22 | 233 / +11 / 1424 | 233.17 / 11.06 / 1424.18 | 437809007 / 145986997 | 437809007 / 145986997 |
| 16:48:52 | 229 / +14 / 1244 | 228.79 / 14.49 / 1243.61 | 437808559 / 145987146 | 437808540 / 145987152 |
| 16:49:22 | 223 / +18 / 1075 | 222.74 / 18.55 / 1075.06 | 437807815 / 145987394 | 437807816 / 145987394 |

SGP4 puts LOS at 16:56:30; SAT's countdown (8:25 left at 16:48:22) says 16:56:47,
17 s late. With the 11 s above, that is why the checker allows 30 s on the countdown
and not 15. The same samples with the fix moved to London fail on azimuth.

Commands, from a workstation worktree (push first):

```sh
machines/ic705/tools/app_demo.sh sat
bash -c '"$PY" machines/ic705/tools/webpanel_gps_check.py --out "$RUNNER_OUT"'
machines/ic705/tools/regress_boot.sh
# The orbit check is host maths, run anywhere sgp4 is importable (it is not in the
# runner's venv). Transcribe each sat-window-NN.png's UTC and readings:
pip install --target /tmp/sgp4lib sgp4==2.25
PYTHONPATH=/tmp/sgp4lib emu/.venv/bin/python3 machines/ic705/tools/sat_pass_check.py \
    --tle ~/.cache/icom-emu/<run>/card-apps/SAT.TLE \
    --sample 2026-11-22T16:48:22,233,11,1424,437809007,145986997,505 \
    --sample 2026-11-22T16:48:52,229,14,1244,437808559,145987146,475 \
    --sample 2026-11-22T16:49:22,223,18,1075,437807815,145987394,445
```

In a container with its own QEMU build and venv, run the same scripts with
that Python and `RUNNER_OUT`/`--out` outside the tree, e.g.
`PY=python3 RUNNER_OUT=/tmp/ic705-sat app_demo.sh sat
--rtc 2026-11-25T15:59:10` with the 25 Nov elements. Host scheduling can move a
screenshot by a second; transcribe the UTC the app displays, not the file time.
The webpanel check starts headless on loopback with an ephemeral HTTP port, exercises
`--gps` and HTTP updates, and checks both CI-V and GPS-screen pixel hashes; the
hashes matched on the build host's build as they did in the container's.

## FT8

- **Recording:** `tools/make_ft8_wav.py` (commit "make_ft8_wav.py").
  - WSJT-X's `ft8sim` (Debian wsjtx 2.7.0, on the workstation's PATH) makes each signal clean (snr 99).
    The script mixes them, adds one white-noise floor so each SNR is exact, resamples to
    48 kHz with an FFT so the loop joins cleanly, and writes exactly 15.000 s.
  - `--check` decodes a 12 kHz copy with `jt9 -8`. All four decoded at -3, -8, -12 and
    -15 dB.

  ```
  make_ft8_wav.py -o private/ic705/audio/ft8-test.wav --check \
    --sig "CQ GM4BRI IO86:600:-3" --sig "GM4BRI SQ6EMM JO81:1100:-8" \
    --sig "CQ DX K1ABC FN42:1500:-12:0.3" --sig "SP5XYZ G4ABC -05:2000:-15"
  ```
- **Run** (`app_demo.sh ft8`): v14, the full v14 app bundle, `--rtc 2026-11-22T12:00:00`.
  - The mode button and RTTY three times give FT8 and the FT8 DECODE screen.
  - The WAV is set at guest 44 997 ms, radio 12:00:44.997, 3 ms before the boundary.
- **Decoded**, in every period from the first:

  ```
  120045 -3 0.1  600 ~ CQ GM4BRI IO86
  120045 -8 0.1 1100 ~ GM4BRI SQ6EMM JO81
  120045 -12 0.4 1500 ~ CQ DX K1ABC FN42
  120045 -15 0.1 2000 ~ SP5XYZ G4ABC -05
  ...
  120145 -3 0.0  600 ~ CQ GM4BRI IO86        (likewise 120115, 120130)
  ```

  The first period's DT is 0.1 high: the app's capture opened a little after the edge it
  had just seen. From the second period on, the DT is the one the signals were made with.
- **Audio path.** The radio's ICAP audio is 8 kHz from the SSIF0 ring. 48 kHz in, the
  firmware's decimation and the app's own capture all work as is. The S-meter rises with the
  file's level, and the waterfall shows the four tracks.
- **Timing.** Alignment needs the clock fix above. Without it no capture ever starts, because
  the app waits for the second edge of `:00/:15/:30/:45`.
- **Reproduced** with `app_demo.sh ft8`. The second run (a build host 1122-101210) gave the same
  four lines in every period; K1ABC came out at -13 once.
- **Card contents.** The app's capture file `FT8CAPB.PCM` was still empty when the run quit
  mid-capture, and no `FT8DEC.TXT` had been written yet. The screen is the record.
- **Evidence:** `ft8-decode-screen.png`, `ft8-waterfall-first-period.png`,
  `ft8-decodes-120045.png`, `ft8-decodes-120145.png`, `ft8-montage.png`.

### FT8 transmit (24 Nov 2026)

`tools/ft8_tx_check.py` reproduces ten consecutive QSO replies, each from a fresh boot
and SD image (`--captures 1` selects a single investigative capture). It uses QMP stdio,
guest-timed touches and an SDHC image from `build_sdcard.py`; no sockets, host sound device,
network or radio hardware. Firmware, apps, WAVs and screenshots stay under `private/`.

```
emu/.venv/bin/python3 machines/ic705/tools/ft8_tx_check.py \
    --firmware private/ic705/patched/705E_20261119v14 \
    --apps private/ic705/apps/705E-20261119v14 \
    --out private/ic705/ft8-tx-check
```

The default ten-capture check writes `capture-01/` through `capture-10/`, with a
summary `result.json`. A phase failure retains that capture's complete measurement
and the next capture still runs; any failed capture makes the whole check fail.

`--firmware` is a v14 `build_flash.py --out-dir` directory (`flash.bin`,
`fpga-flash.bin`, `info.json`), built from SQ6EMM's patched E140 .dat as described in
sq6emm.md. The app directory is the complete `ICAP-apps-705E-20261119v14.zip` bundle.
In the offline cache that ZIP is available as the cached SQ6EMM repository's git object
`HEAD:docs/apps/ICAP-apps-705E-20261119v14.zip`, even when its docs directory is absent.

The script sets these through the radio's UI, without firmware RAM writes:

- SET > My Station > My Call Sign: hold MY1, Edit, enter the test identity `ZZ0EMU`,
  ENT, then select MY1. `call=` / `loc=` in FT8.CFG alone do **not** satisfy the QSO handler.
- MENU page 2 > GPS > GPS Set: GPS Select = Manual; hold Manual Position, Edit,
  enter 56 degrees N, 3 degrees 12.00 minutes W, Write > Yes (IO86).
  Numeric position fields keep their selection: the right arrow moves from degrees to
  minutes, and minutes are entered in hundredths (`1200` for 12.00).
- SET page 2 > Connectors > page 2 > MOD Input > DATA MOD = WLAN.
- Select RTTY, RTTY-R, then FT8. Selecting FT8 establishes the runtime's USB-D state;
  pressing DATA afterwards leaves FT8. The radio clock is seeded at 2026-11-22 12:00 UTC
  and runs from the RTC update interrupt. FT8.CFG keeps `beacon=0`.
- Receive `CQ GM4BRI IO86` at 600 Hz, tap its first decode row (150,176), wait at least
  one second, then tap `TX? GM4BRI ZZ0EMU IO86` (160,193). That second deliberate tap
  enables this one transmission; the app says `QSO: TX armed`.

There is no WSJT-X `jt9` / `ft8sim` or ft8_lib decoder in this container. By default the
script makes a clean, continuous-phase CQ fixture, starting 0.5 s into a 15 s WAV. Its
packing, CRC14 and modulation are Python; the public LDPC(174,91) generator table is read
from the private v14 FT8.APP, with no app bytes copied into the repo. The app decodes that
fixture at DT 0.0. `--wav PATH` accepts the earlier mixed test recording instead.

The WAV tap is the opt-in QOM string `/machine/audio` **tx-wav**. Set it to a filename to
start, and to the empty string to stop and finalize the RIFF lengths. Normal QMP quit
also finalizes it. It records SSIF0's L/R slots as stereo PCM16 at 48 kHz, taking the
top 16 bits of each left-justified 24-bit word. It retains idle samples and is independent
of PTT; SSIF3/5 are excluded. **tx-wav-start-ns** reports the first captured frame's
virtual timestamp. DMA delivers frames in 0.75 ms blocks, which bounds its timestamp
uncertainty. Nothing is opened or written by default.

The check compares all 79 measured symbol frequencies with a separately packed expected
message, including all three Costas blocks, the 77 message bits, CRC14 and all LDPC parity
bits. It checks 8-FSK at 6.25 Hz spacing, a 12.64 s symbol body (allowing interpolation
tails), a half-second start within a 15 s slot, opposite RX/TX slot parity, and firmware
TX state/status `3/BE` throughout the audio, followed by RX `0/40`. It never presses the
machine's PTT input. If `jt9` is installed it also decodes a period-aligned 12 kHz copy.
`--analyse WAV --start-ns N` repeats the tone analysis without booting.
`--verify DIR --out DIR` rechecks a completed run's WAV, timing and PTT evidence.

Verified by a fresh unattended run in this container (`private/ic705/ft8-tx-pass`):
CQ at 12:01:45, reply `GM4BRI ZZ0EMU IO86` at
12:02:30.509, in the opposite slot. SSIF0 **L** carries the audio; R is zero.
Measured tone zero 600.000 Hz, fitted spacing 6.25005 Hz, largest tone-grid error
0.0026 Hz; all 79 symbols, CRC14 `090a` and LDPC parity match. The measured burst is
12.64004 s (79 x 160 ms = 12.64 s). PTT samples show `3/BE` from guest 150.268 to
162.934 s and RX `0/40` at 163.193 s. No anomalous cycle intervals were detected in
its symbol-centre windows.

An earlier completed capture (`private/ic705/ft8-tx-final`) had six anomalous
cycle intervals in four symbol-centre windows (17, 22, 60, 74), and a 12.651 s burst.
The old analyser allowed these by fitting the longest uninterrupted run of zero
crossings. That remains useful for measuring tones, but can no longer establish
a pass: the independent phase measurement below is required. The origin of the
earlier discontinuities is **not established**. The earlier pass establishes only
message and timing, not phase continuity.
The exact measured tone sequence is:

```
3140652273047240677730723207402533303140652606365211257142234200156654413140652
```

Validation: the SSIF0 capture check passes; the analyser rejects a changed parity
symbol and incorrect tone spacing; `regress_boot.sh` passes with its existing hash
(`93441cb9...`). No shared hw/rza1 or hw/parts changes.

#### Original strict phase case (first attempt, 24 Nov 2026)

`ft8_tx_phase.py` measures splices between consecutive samples, including the
regions omitted by the 80 ms symbol-centre tone fits. Two independent two-sample
sine/cosine fits, one on each side of a splice, extrapolate half a sample to the
same instant. The carrier is the midpoint of the **measured** tone frequencies;
normal carrier advance is removed. No filtering, resampling, expected-message
phase, sample repair, or WSJT-X decoder tolerance enters this measurement.

The required bound is **0.05 rad (2.86 degrees)**. A single lost/duplicated sample
at 600 Hz represents 0.07854 rad. The short fits have a small frequency-dependent
bias; synthetic tests cover both extreme-tone transitions, arbitrary carrier
phases, abrupt continuous-phase FSK and smooth GFSK. The reported value is the
local phase-step estimate, not a claim of zero estimator error.

Each `result.json` reports `phase.max_step_rad`, its absolute WAV frame index,
all **78** boundary maxima (within +/-20 ms of nominal boundaries), and all
**79** remaining symbol-interior maxima. Those regions cover every measured
splice. Events above the bound retain their sample ranges and maxima. Internal
low-amplitude intervals fail as well, so a silent DMA buffer cannot pass as zero
phase. At the two endpoints only, phase is poorly conditioned near silence:
contiguous ramps below `max(1000, peak/3)` PCM units (see below) are excluded, with the exact
counts and measured first/last frame explicitly reported. These exclusions are
a measurement limitation; continuity below that floor is not certified. The two
outermost samples also lack both independent pairs.

Firmware-free behavioural tests generate their own waveforms and a toy encoder
matrix. They exercise single-sample drops/duplicates at 36/72-frame boundaries,
symbol boundaries and interiors, phase resets, silence, amplitude ramps, and a
full 79-symbol WAV that passes tone/payload/CRC/parity comparisons but must fail
the required phase case after a dropped sample:

```
bash -c \
    '"$PY" -m unittest discover -s machines/ic705/tools -p "test_ft8_tx_*.py" -v'
# in an isolated container, which has its own QEMU build and venv:
python3 -m unittest discover \
    -s machines/ic705/tools -p 'test_ft8_tx_*.py' -v
```

All seven host tests pass (24 Nov 2026), including the default ten-capture CLI
loop with mocked VM/SD operations and a failed third capture. Syntax compilation
and `git diff --check` also pass. These are synthetic tests, not firmware captures.

`audio_tx_check.py` additionally sends 2105 distinct stereo frames through the
real QOM/MMIO capture callbacks, crossing stdio buffer lengths and interleaving
QMP requests at 36-frame boundaries. This checks the tap's sample order; a stopped
CPU test does **not** establish DMA scheduling or app provenance.

The first attempt (24 Nov) did not run ten SQ6EMM/FT8.APP captures, the
extended MMIO check or a fresh boot regression; that was done on 25 Nov, below.
Historical results above do not prove phase continuity or attribute a fault to
FT8.APP. The commands are under "Reproduce" at the end of the next section.

Keep WAVs, screenshots and diagnostic RAM/DMA evidence private. If glitches
remain, compare the app's source PCM buffer, the firmware's interpolated TX
buffer, and the SSIF0 words around the reported frame; correlate those with DMA
register-set switches and **virtual** timestamps before blaming the app. The tap
itself stores incoming words without resampling or host-time pacing, but that
source-path observation alone does not rule out a model/DMA scheduling bug.

#### Phase jumps: MTU2 status-clear race (25 Nov 2026)

The large jumps are caused by the emulator's MTU2 status clearing. A compare
between a TSR read and its stale write lost TGFA, suppressing the 250 us refill
tick until the 16-bit counter wrapped (2.048 ms). DMA continued at 750 us and
replayed unrefilled TX buffers. The firmware-free `mtu2_race_check.py` fails on
the old model with TGFA lost and the next deadline at 2,048,063 ns; it passes on
the fixed model, including a new match after an earlier read-1.
[confirmed: `private/ic705/ft8-phase2-validation/mtu-before.txt`, `mtu-after.txt`]

The fix implements the read-1/write-0 acknowledgement and invalidates an older
read when a new condition occurs, for TSR, TSR2_0 and phase-counter overflow.
This follows [R01UH0403EJ0700, 10.3.5 notes 1/2, pp. 10-33/34](https://www.renesas.com/en/document/mah/rza1h-group-rza1m-group-users-manual-hardware#page=425).
A real TX trace observes TSR = `d2` at guest 152.253023625 s and a stale `d2`
write 24 ns later, with fresh TGFA preserved. TGRA writes were timely: the
control's `late_compare_writes` is empty. Changing instruction speed was an
unsuccessful workaround (a second shift=2 capture still failed); the fixed
validation uses the original `shift=3,sleep=off`.
[confirmed: `private/ic705/ft8-phase2-fixed/capture-01/tx.wav.dma.jsonl`,
`private/ic705/ft8-phase2-late-compare/dma-result.json`,
`private/ic705/ft8-phase2-final/capture-02/result.json`, fixed `command.txt`]

`tx-dma-trace` is opt-in and opens `tx.wav.dma.jsonl` with the WAV. At each DMA
batch it independently reads the selected source RAM, records N0/N1, count,
CHCFG/CHSTAT, SSIF control/status/FIFO registers, CPU PC/CPSR, OSTM and a passive
MTU4 snapshot. `ft8_tx_dma.py RUN` checks every stereo sample and records each
phase event's WAV frame/byte offset, source word, contributing descriptors and
source/emission guest timestamps. Timestamps describe atomic callback batches;
there is no per-word FIFO drain in this model. SSIF FIFO status remains stored
state, not a measured hardware FIFO depth.
[confirmed: `private/ic705/ft8-phase2-late-compare/tx.wav.dma.jsonl`, `dma-result.json`]

In that unfixed control, **all 1,214,099 stereo frames match guest RAM exactly**
(PCM SHA256 `0a21e311b01713d712e5c6503557513ab31ba67b12b99a9c53c0cccb9dd553d2`).
Capture starts on the right slot: one initial unpaired word is skipped, and one
trailing left word remains pending. Cross-batch pairs are accounted for; there
is no internal word loss or slot reset. DMA ch4 alternates N0 `20400a40` and N1
`20400b60`, 288 bytes / 36 frames each, at 750,000 +/-7 ns. The following are
all seven above-bound event groups; the set/word identify the reported maximum,
and the full eight-sample source window is retained in `phase_window_dma`.
[confirmed: the control's `result.json` and `dma-result.json`]

| WAV frame | Emission guest s | Set | Source word (0-based) | CHSTAT hex | Step rad |
|---:|---:|:---:|---:|:---:|---:|
| 607320 | 151.695031413 | N0 | 1 | 61 | 0.504926 |
| 754416 | 154.759531413 | N0 | 1 | 61 | 0.631493 |
| 811689 | 155.952031413 | N0 | 67 | 61 | 0.075901 |
| 811692 | 155.952781413 | N1 | 1 | e1 | 0.442047 |
| 970234 | 159.255031413 | N0 | 69 | 61 | 0.393594 |
| 1137994 | 162.750031413 | N0 | 69 | 61 | 0.542416 |
| 1150742 | 163.016281413 | N1 | 5 | e1 | 0.852264 |

Every group lies within three frames of a 36-frame DMA edge, with an unserviced
completion (`61`/`e1`). SSICR = `3c2b0033`, SSISR = `0`, SSIFCR = `cc`, SSIFSR = `0`
throughout this table. Matching RAM/WAV bytes excludes host capture flushes as
the source. Byte-identical same-set replays establish a 72-frame buffer age;
at 600 Hz its phase residue is 0.628318 rad (independent fit 0.628339). Another
control's near-pi recovery edge at frame 1059948 is 3.004098 rad at 637.500158 Hz,
matching one 36-frame quantum (3.004149 rad). These fits diagnose sample counts;
they do not determine a passing phase verdict.
[confirmed: the control's `dma-result.json`, `sample-counts.json`, and
`private/ic705/ft8-phase2-irq/sample-counts.json`]

The bound remains **0.05 rad** with no guest-artifact exception. Four samples
per side replace the original two-point phase fits: the latter produced
periodic false alarms around 0.05003 rad on ~2188-peak interpolated PCM. Endpoint
ramps use `max(1000, peak/3)` and eight consecutive reliable splices; exact
exclusions are reported, and interior low amplitude still fails. Generated
low-level bandlimited GFSK and all-carrier-phase drop/duplicate tests exercise
these changes. Both old controls still fail on their large jumps under this
measurement. RAM equality alone did not establish an FT8.APP fault; the timer
race is an emulator cause, so no claim of a radio/app artifact is made.
[confirmed: `private/ic705/ft8-phase2-validation/host-tests.txt`,
`private/ic705/ft8-phase2-timing/result.json` and `tx.wav`, controls'
`analysis4.json` / `result.json` and `dma-result.json`]

Reproduce on the build host from a workstation worktree (the branch must exist locally;
run the build host's private-asset sync once if the v14 firmware or apps under
`private/ic705` are new). The firmware and app defaults are
`private/ic705/patched/705E_20261119v14` and `private/ic705/apps/705E-20261119v14`:

```
bash -c '"$PY" machines/ic705/tools/mtu2_race_check.py'
bash -c \
    '"$PY" machines/ic705/tools/ft8_tx_check.py --captures 10 --out "$RUNNER_OUT/ft8"'
bash -c '"$PY" machines/ic705/tools/audio_tx_check.py'
machines/ic705/tools/regress_boot.sh
```

In an isolated container, with its pinned QEMU build (`qemu/setup.sh`) and venv:

```
python3 machines/ic705/tools/mtu2_race_check.py
python3 machines/ic705/tools/ft8_tx_check.py \
    --captures 10 --out private/ic705/ft8-phase2-fixed
python3 machines/ic705/tools/audio_tx_check.py
PATH=.venv/bin:$PATH machines/ic705/tools/regress_boot.sh
```

`ft8_tx_check.py` turns on the shared MTU2 model's opt-in `debug` property
(`/machine/soc/mtu2`) before arming `tx-dma-trace`, so the trace's MTU4
snapshot carries the TGRA_4 write and refused-clear history; without it those
fields read zero.

Validation completed on 25 Nov: **ten consecutive fresh-boot captures pass**
at the original instruction clock. Maximum step is **0.0409830073 rad**, with
all 79 symbols, CRC/LDPC, opposite-slot timing and PTT checks passing in every
run. All **12,116,042 stereo frames / 336,557 DMA blocks** match independent RAM
reads; there are zero overruns, slot resets or descriptor-alternation errors.
[confirmed: `private/ic705/ft8-phase2-fixed/result.json`, `audit.json`, and each
`capture-*/result.json` / `dma-result.json`]

All 11 host tests, the generated MTU race check, the 2105-frame MMIO check and
IC-705/IC-7300/IC-9700 `regress_boot.sh` pass after the fix. The missing IC-9700
reference was established before the functional change; the fixed model matches
it with zero differing pixels. This container lacks systemd-run, so that launcher
used a temporary exec shim with the same 8 GiB ceiling (`ulimit -v 8388608`);
the IC-7300 used its existing pipe fallback.
[confirmed: `private/ic705/ft8-phase2-validation/host-tests.txt`,
`host-dma-tests.txt`, `mtu-after.txt`, `audio-tx.txt`, `boot-705.txt`, `boot-7300.txt`,
`boot-9700-baseline.txt`, `boot-9700.txt`, `systemd-run.sh`]

Evidence is `result.json`, `tx.wav`, incremental `capture.json` / `ptt.jsonl`, and
`mycall.png`, `manual-position.png`, `data-mod-wlan.png`, `cq.png`, `proposal.png`,
`armed.png`, `ptt.png`, `after-tx.png` in the selected output directory. Generated audio
and firmware-rendered screens are private. The standalone `tools/audio_tx_check.py`
uses a stopped CPU and blank flash to verify signed stereo samples, slot boundaries,
excluded links, failed opens, explicit stop and QMP-quit finalization.

## APRS

- **Recording:** `tools/make_aprs_wav.py`. Dire Wolf's `gen_packets` (Debian direwolf, on
  PATH) makes 1200 Bd Bell 202 packets at 48 kHz. The script spaces them with 3 s of silence
  and checks them with Dire Wolf's `atest`; both packets decode:

  ```
  make_aprs_wav.py -o private/ic705/audio/aprs-test.wav --check \
    "MM0ABC-9>APRS,WIDE1-1:!5557.00N/00311.40W>IC-705 emulator test" \
    "GB7XYZ>APRS:=5600.50N/00320.10W#Digi test"
  ```
- **Run** (`app_demo.sh aprs`):
  1. GPS > GPS TX Mode = APRS, which makes the loader run APRS.APP.
  2. FM.
  3. `af file:` with the recording.
  4. MENU page 2 > CD (RX HISTORY).
- **Result:** every packet decodes, each time the loop comes round. The file was set at
  12:00:48.8, and the first frame was logged at 12:00:52.
  - `Apps\APRS.LOG`, read back from the card by app_demo.sh, starts:

    ```
    2026-11-22 12:00:52 14.1000 MM0ABC-9>APRS,WIDE1-1:!5557.00N/00311.40W>IC-705 emulator test | 55.95000N 003.19000W IO85jw car "IC-705 emulator test"
    2026-11-22 12:00:56 14.1000 GB7XYZ>APRS:=5600.50N/00320.10W#Digi test | 56.00833N 003.33500W IO86ha digi "Digi test"
    ```
  - RX HISTORY (MENU page 2 > CD) shows "GB7XYZ /APRS -> IO86ha, RPT: DIRECT, 2026/11/22
    12:00:56". Its compass and 8440 m are right for that position seen from the GPS fix at
    56.0 N 3.2 W (8.45 km, a little north of west).
  - The dial sat at 14.100 FM. The audio model plays the file in any mode, so the frequency
    does not matter here.
  - Nothing was transmitted. The beacon needs MYCALL and owner-enabled TX.
- **Evidence:** `aprs-gps-tx-mode.png`, `aprs-rx-history.png`, `APRS.LOG`,
  `gps-position-io86ja.png`.

## Still open

- **FT8 beacon, repeated CQ calling and later QSO exchanges.** One owner-confirmed
  answer to a CQ is verified above; the rest of the QSO sequence has not been exercised.
- **The RX8130 change belongs to whoever owns rx8130.c and ic705.c.** It was made here because
  the apps needed it. It has no IC-7300 addresses.
- **GPS stand-in.** The GPS is answered from the tool, not the machine. A machine model would
  let the web panel show a fix too.
- **SAT orbit refresh.** SAT's own over-the-air refresh needs WLAN (CC3120), which another
  branch is bringing up.

## App touch (ICAPCOLD), 22 Nov 2026

Taps inside the ICAP apps need SQ6EMM's runtime to have loaded ICAPCOLD.BIN. That depends on
QEMU filling the memory-attribute bits of PAR after a short-descriptor ATS. The IC-9700
session found and fixed this in QEMU (qemu/patches/ats-short-par-attrs.patch, on main as
b057b9e). Before the fix ICAPCOLD silently never loaded, and app taps did nothing.

Check: `machines/ic705/tools/app_demo.sh ft8tap` taps the first FT8
decode row. With no MY call set, the app prints "QSO: set MY call and position" in the decode
list (a build host, 22 Nov 2026, SQ6EMM v14).
