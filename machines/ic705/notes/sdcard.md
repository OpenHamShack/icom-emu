# IC-705 microSD card and ICAP apps

Firmware 705E140 unless marked otherwise. Addresses are main-image addresses. Screenshots
are in `private/ic705/sdcard-evidence/`. They are private because they show Icom's UI.

## Which controller, which pins

- **SDHI0.** Board init calls Renesas' SD library as `sd_init(0, 0xE804E000, work)` at
  0x2007ace0, which is port 0 and SDHI0's base. No other SDHI or MMCIF base appears in the
  image. BI1BIF's J140 trace of an empty slot shows the same controller: 18 init writes,
  then `SD_INFO1` bit 5 polled.
- **Pins.** These come from the service manual's CPU symbol (MAIN UNIT 6/8, PDF pp. 45, 53
  and 175), read from the vector text with each label paired to its wire by position and
  checked against 600 dpi renders (27 Dec 2026). An earlier reading of the plain text export
  put every signal one pin too high. In the export the label `SD_CD` sits nearer `P11_5` than
  `P11_4`. The bottom wire, P11_0, fixes the alignment, and the socket's own wiring agrees.
  - P11_11 SD_D2, P11_10 SD_D3, P11_9 SD_CMD, P11_8 SD_CLK, P11_7 SD_D0, P11_6 SD_D1.
  - P11_4 SD_CD, through 22 Ω to the socket, pulled up 47 kΩ to the slot supply.
  - P11_3 SDPWS: it drives Q801/Q802, which power the slot (high = powered).
  - P11_5 has no net, only 100 kΩ to ground; presumably SD_WP held low (inferred).
  - P4_8-P4_13 are SDHI0's other pin group on the RZ/A1H. They are not used for SD here
    (P4_13 is EKEY, the external tuner's Key line; the mic PTT is P5_5).
- **Card detect.** It comes from SDHI0's own SD_CD function, not a GPIO. The firmware reads
  `SD_INFO1` bit 5 (INFO5, card present) and takes the INFO3/INFO4 insert/remove
  interrupts.
- **Write protect.** A microSD socket has no WP switch, and the schematic has no SD_WP net.
  `SD_INFO1` bit 7 (INFO7) reads "writable" unless the drive is read-only. Use
  `-drive if=sd,readonly=on,...` to model a locked card.

**Machine wiring: none needed.** `rza1_soc.c` already maps SDHI0 and attaches QEMU's
sd-card to `-drive if=sd` (unit "sd-unit", 0 by default). The 705 machine inherits that
from the SoC, so `ic705.c` is unchanged.

## The one model fix (hw/rza1/sdhi.c, commit 03af69a)

The 705 reads the FAT boot sector with a single CMD18 of 8 sectors, armed as one
4096-byte transfer on DMAC ch7. dmac.c moves one block per rising edge of sdhi.c's
"dma-req" line. sdhi.c only re-evaluated that line from its timer, so it stayed high
after the first block was drained, and the second block never got an edge.

The result: one sector arrived, then a 2-second guest timeout, SD_STOP, a card re-init,
three attempts, and an unmounted card. Now the line drops as soon as a block completes.
The IC-7300 reads one block per transfer (CMD17), so it never met the bug. It still
passes `regress_boot.sh`, and with a card attached it reads 2014 blocks in 60 s as
before.

## What the firmware does with a card (verified)

Card: `tools/build_sdcard.py -o private/ic705/sdcard.img` (4 GiB SDHC), booted with
`probe_boot.py --extra "-drive if=sd,format=raw,file=..."` or
`webpanel.py --sd private/ic705/sdcard.img`.

- **Bring-up.** CMD0, CMD8, ACMD41 (HCS), CMD2/3/9/7/16, then ACMD6 (4-bit bus), ACMD42,
  ACMD13, ACMD51, and CMD6 to switch to high speed. After that, CMD17 for the MBR and
  CMD18/CMD25 through DMA ch7.
- **Mount.** The SD icon appears in the status bar. The firmware creates missing folders:
  `IC-705\Reply` and `Picture\Private\{Rx,Tx}`, dated from the RTC.
- **MENU > SET > SD Card.** The menu runs to three pages, ending with Firmware Update,
  Firmware Update (AH-705), Format and Unmount.
  - SD Card Info: "Free space 4,083.8MB (REC:74h20m), Capacity 4,083.9MB"
    (`sd-card-info.png`).
  - Save Setting > New File: the firmware wrote `IC-705\Setting\Set20261121_01.icf`
    (589,697 bytes), which mtools reads back.
- **Screen capture:** PNG and BMP through POWER; see below.
- **Not tried:** Format, hot-plug (QMP `eject` /
  `blockdev-change-medium` should raise INFO3/INFO4).

### Save Setting: fixed (22 Nov 2026)

The UI used to stop after Save Setting: the main task waited in 0x20078b34 for 0x2011604c,
which needs the WLAN manager idle (busy byte 0x20380afa = 0, queues at 0x20498711 and
0x2049871d empty). That manager, not the RSPI3 DSP link as first thought, had been stuck on
its "start" command since boot, because nothing modelled the CC3120. hw/cc3120.c now answers
the SimpleLink host driver (notes/bring-up.md, "WLAN module"), and Save Setting runs to the
end, returns to the SD CARD list and leaves the radio responsive.

Under `-icount shift=1` guest time runs about 1/5 of host time once booted. A touch needs
a hold of about 400 ms of host time to register (the webpanel default of 150 ms is
often missed).

## Red dot beside the SD icon

**It is the QSO recording indicator, not an SD error.** PTT Auto REC is ON with the
emulator's blank EEPROM. The first transmit starts recording, which continues after PTT is
released. MENU > RECORD > <<REC Stop>> clears it without powering off. MENU > RECORD >
Recorder Set > PTT Auto REC > OFF prevents another PTT from starting it.

705E140 firmware trace (24 Nov 2026; main image loaded at 0x20005000):

- **Setting:** `0x203eb0f2`, 0 = OFF, 1 = ON; descriptor at `0x202f4c80`, PTT Auto REC
  label reference at `0x202f4ca4`. `0x200bcdb8` reads it. The adjacent `0x203eb0f3` is
  **PRE-REC for PTT Auto REC**, default 2 (10 s), not the enable switch.
- **PTT path:** `0x200bd00c` requires the enable setting to equal 1; `0x200bd0ac` tests
  TX status `0x203809a1 & 0x10`. The store at `0x200bd1f4` sets auto-record state
  `0x20380611 = 2` (start pending). Once the recorder can start, `0x200bd254` calls
  `0x200bcac0` / `0x200bca6c`, setting active byte `0x20380610 = 1`; `0x200bd260` sets
  the auto-record state to 1.
- **Indicator flag:** recorder service `0x200bfa00` publishes status at `0x200bfb40` to
  `0x20380638`: 0 = hidden, 1 = red disc, 2 = pause. `0x200c10dc(0)` reads it;
  `0x20096218` / `0x2009621c` copy it into display state `0x204bab5c + 0x39`.
- **Drawing:** `0x2015bc90` redraws that field. Table `0x20319808` selects logical icon
  `0x1d` for status 1 and `0x1e` for status 2, passed to `0x201421e8` at `0x2015bd28`.
  Resource mapping `0x2031b100` resolves these to bitmap IDs `0x1f` / `0x20` in pointer
  table `0x203151ac`: headers `0x184e7820` / `0x184e8400` (add `0x5f0000` for slot B).
  Both are 13 x 12 pixels: a red disc and a grey pause symbol, respectively.

**Emulator evidence:** stock E1.40, writable 4 GiB FAT32 card, fixed RTC, GPIO PTT only.
Before PTT the flag is 0 and the dot is absent. A breakpoint at `0x200bd1f4` at guest
25,174 ms sees TX request `0x400` and writes pending state 2; at 25,254 ms `0x200bfb40`
stores 1 to the indicator flag. The dot remains after release, and QSO RECORDER shows
`<<REC Stop>>`. Changing PTT Auto REC through the touch menu changed `0x203eb0f2` from
1 to 0; after stopping recording, another PTT left both the active and indicator bytes
zero and the dot absent. Selecting ON again restored the setting to 1.

After recording stopped, mtools read `IC-705/Voice/20261121/20261121_120014.wav`
(162,069 bytes): valid RIFF/WAVE, PCM mono, 8,000 Hz, 16 bits, 161,784 audio bytes
(10.1115 s), followed by Icom's LIST/INFO metadata. Other TX/RX segments were separate WAVs
(File Split was ON). Screens, trace and extracted WAV stay private under
`private/ic705/evidence/`. No model change is needed.

**Not cross-checked against the manual:** no 705 manual was available to the task. The icon
and setting identification above are from the firmware and its running UI.

## Voice recorder: received audio to WAV (24 Nov 2026)

`tools/voice_recorder_check.py` records known receive audio through stock 705E140's
MENU > RECORD, closes the recordings, extracts them from the card with mtools and
checks their PCM content. It needs the usual QEMU build and firmware paths, numpy,
Pillow, dosfstools and mtools. QMP uses stdio, so Unix sockets and systemd are not
needed. Run from the repo root:

```
emu/.venv/bin/python3 machines/ic705/tools/voice_recorder_check.py
```

The script creates a fresh sparse 4 GiB FAT32 card in a new private run directory.
It selects Recorder Set > RX REC Condition > Always, File Split > OFF and
PTT Auto REC > OFF through touch inputs. Always avoids squelch-dependent pauses;
File Split OFF gives one WAV per start/stop. It then selects `/machine/audio af`
first as `tone:1000:0.25`, then as `file:PATH`, with PATH pointing to a generated
48 kHz, 16-bit mono WAV containing the same sine. Each source is recorded for about
five guest seconds with <<REC Start>> / <<REC Stop>>. Recorder-active and indicator
bytes are read to confirm the operations; no guest RAM is written and no PTT is used.
The red-dot identification above already came from the separate SD-red-dot task
(commit d8014a8); this check does not repeat its transmit investigation.

After stopping and allowing the firmware to close each file, the script quits QEMU
and waits for it to exit before reading the card. It requires exactly one WAV per
source below `IC-705/Voice/`, extracts them, checks the actual WAV header and data
length, and measures frequency and RMS level in every complete half-second window
between the first and last half-second. Non-audio RIFF chunks, including Icom's
trailing LIST/INFO metadata, are excluded by Python's WAV reader. Frequency is the
Hann-windowed power-spectrum centroid; reported level is RMS times sqrt(2), the
sine-equivalent peak relative to full scale. Per-window limits are max(2 Hz, 0.5%)
frequency error, 0.5 dB level error, at least 85% spectral power within 20 Hz of the
source, DC below 0.005 FS and at most 0.5% samples failing the sine recurrence by
more than 1% of source peak. Duration must be within one second of the requested
hold, allowing the touch/debounce and file-close timing.

Verified with the pinned QEMU build, fixed RTC and blank EEPROMs:

| Source (1 kHz, peak 0.25 FS) | Card path under `IC-705/Voice/` | Duration | Mean frequency | Sine-equivalent peak |
|---|---|---:|---:|---:|
| AF tone | `20261121/20261121_120021.wav` | 5.6565 s | 1000.173 Hz | 0.249990 FS |
| 48 kHz WAV | `20261121/20261121_120030.wav` | 5.6160 s | 1000.111 Hz | 0.249968 FS |

Both outputs are **PCM mono, 8,000 Hz, 16 bits**, consistent with the firmware's
6:1 decimation from the 48 kHz DCX_REC stream. Worst half-second frequency errors
were 1.985 Hz and 0.785 Hz; worst level errors were 0.00036 dB and 0.00111 dB.
There are sparse phase discontinuities: the recurrence check counted 3 and 5
nonconforming samples, respectively, across the nine analysed windows per file.
The frequency and level checks pass, but this is not a claim of sample-perfect
continuity. Their cause is not established; no audio or shared hardware model was
changed. The analyser reports these counts explicitly rather than fitting one
coherent sine across a phase jump and misreporting its level.

Evidence is in `private/ic705/voice-verified/`: `card.img`, input `source.wav`,
extracted `tone.wav` / `wav.wav`, settings/start/stop screenshots, `voice-files.txt`,
QEMU launch command/log and per-window `analysis.json`. All remain private.
`--out DIR` selects a new evidence directory; `--source tone|wav|both`, `--hz`,
`--level` and `--duration` control the experiment. `--analyse FILE` checks an
already extracted recording against those frequency, level and duration arguments.
The default experiment uses a generated sine WAV, not arbitrary speech.

Validation: both source recordings pass; IC-705 `regress_boot.sh` passes with its
existing EXPECTED hash. In this container the regression used `ICOM_QMP_PIPE=1`
and an external `systemd-run` shim that launches QEMU directly (systemd is absent).
The analyser's four synthetic tests cover trailing RIFF metadata, wrong sample
rate/frequency/level/duration, interior silence and a reported sparse phase jump:

```
emu/.venv/bin/python3 -m unittest discover \
    -s machines/ic705/tools -p test_voice_recorder_check.py

## Screen capture (705E140)

The firmware's UI gives the complete trigger:

1. MENU > SET > Function > page **10/10** > **Screen Capture [POWER] Switch** > ON.
2. **Screen Capture File Type**, on the same page: PNG (default) or BMP.
3. Return to the main screen and briefly press POWER (300 guest ms works).
4. POWER now opens **SCREEN OFF / CAPTURE**. Touch **Screen Capture**, the second
   row. The firmware saves the underlying screen, without the chooser or completion
   message, and reports **SCREEN CAPTURE Completed.** A short POWER press alone
   does not save a file. With the switch OFF it retains its screen-off function.

The manuals were absent from this checkout's supplied private references; these
steps were verified against stock E140's menus and the files it writes.

### Blocker: OpenVG readback, not the card

SDHI and DMA already mount and write correctly. The files initially decoded but
contained stale, upside-down UI fragments. `RZA1H_DEBUG=openvg,openvgop` showed the
readback destination rejected as `unknown surface format 81 at reg 10`.

The capture is a GPU **D8 image draw** from RGB565 (`0x03`) to BGRA8888 (`0x81`,
little-endian bytes A,R,G,B). Its source has a negative stride (the graphics
surface runs opposite to the encoded image), and the texture origin at register
`0x80c` is **two** floats, `[0.5, 0.5]`. Ordinary image draws write three floats,
`[tx, ty, 1.0]`. The model previously used that third word to distinguish images
from vector paths, so accepting the format alone still painted an old path into
the buffer instead of copying the display. Paths also use two-word origins:
the new interpretation is restricted to BGRA readback targets.

`hw/rza1/openvg.c` now accepts BGRA8888 and two-word image origins behind
**readback-bgra**, default false. `machines/ic705/hw/ic705.c` enables it for the
705. No SDHI, DMA or timing changes. The 7300 and 9700 retain their previous
graphics behavior. `hw/rza1/tests/test_openvg_readback.py` drives qtest over stdio,
with no firmware: padded rows, positive/negative strides, 565/BGRA round trips,
the two-word D8 readback, unchanged ARGB conversion, and the default-off gate.
It also checks that two-word origins on ordinary paths retain their behavior.

### Reproducible check

With QEMU built and stock `private/ic705/flash.bin` and
`private/ic705/out/dsp.image.bin` available:

```
emu/.venv/bin/python3 machines/ic705/tools/capture_check.py
python3 hw/rza1/tests/test_openvg_readback.py
```

`capture_check.py` creates a fresh 4 GiB SDHC image with `build_sdcard.py`, attaches
it with `-drive if=sd,format=raw,file=...`, navigates only through key and touch
inputs, and checks **both** formats (`--format png|bmp` selects one). QMP uses
stdio, without sockets or systemd. All holds and waits use the guest clock, with
bounded host timeouts. `--out DIR` selects an empty private evidence directory;
the default is a new directory under `private/ic705/capture-check/`.

After QEMU exits and closes the card, mtools extracts
`IC-705/Capture/YYYYMMDD_HHMMSS.png` and `.bmp` from the partition at **4194304**
bytes. Pillow must fully decode each file to 480x272 RGB and confirm its format.
The decoded pixels are compared with QMP screendumps immediately before the
POWER chooser and after completion, bracketing the same static main screen.
No pixels are masked. Each comparison must have mean absolute channel error
below 1 on the 0..255 scale. It must also be **pixel-exact** after quantizing the
reference channels with R/B `& 0xf8`, G `& 0xfc`: the firmware expands RGB565 by
shifting rather than scaling to 255 (white is 248,252,248). `results.json` records
the filename, format, size, errors and pass/fail; PNG evidence and raw QMP PPMs
stay beside the card.

Verified 24 Nov 2026, stock E140, fixed RTC starting 2026-11-21 12:00:00:

| Card file | Encoding | Bytes | Mean channel error | Maximum |
|---|---|---:|---:|---:|
| `20261121_120031.png` | PNG, 480x272 RGB | 9,617 | 0.32753 | 7 |
| `20261121_120043.bmp` | BMP, 480x272, 24-bit | 391,734 | 0.32753 | 7 |

The decoded PNG and BMP are identical, and both match both bracketing QMP frames
exactly after that RGB565 quantization. The capture run uses no RAM pokes or
firmware patches. Evidence: `private/ic705/screen-capture-evidence/`.

Validation: the firmware-free readback qtest passes; all three
`machines/ic{705,7300,9700}/tools/regress_boot.sh` checks pass. The 705 and 7300
retain their original expected hashes; the 9700 matches its reference with zero
pixels different outside its existing clock mask. This container lacks systemd
and denies Unix socket binds, so the existing boot probes ran with a local FIFO
transport adapter; the capture check and qtest use stdio directly.

For manual inspection, after QEMU has closed the image:

```
mdir -i CARD.img@@4194304 ::/IC-705/Capture
mcopy -i CARD.img@@4194304 '::/IC-705/Capture/*' OUTPUT_DIR/
```

## Card layout (tools/build_sdcard.py)

- MBR, one FAT32 partition (type 0x0C) at sector 8192, volume label IC-705.
- The tree uses the firmware's own folder names: `IC-705\{AH-705, Capture, Csv\{GpsMemory,
  MemoryCh, RptList, ScanEdge, YourMemory}, Decode\{Psk,Rtty}, Gps, OpeningPicture,
  Picture, QsoLog, RptMoni, RxLog, Setting, Voice, VoiceTx}`. The firmware adds `Reply` and
  `Picture\Private`.
- `--apps DIR` fills `IC-705\Apps`. `--dat` puts a firmware file in `IC-705\`.
  `--put SRC=DEST` adds anything else.

## ICAP apps

**What they are.** SQ6EMM's in-radio app platform. An `*.APP` file is a relocatable ARM
image with a CRC-checked header. The patched firmware loads it into a sandboxed,
lowest-priority RTX task. Its API (`icap.h`) covers:

- an 8-line text window;
- SD file I/O;
- radio state and the RTC;
- 8 kHz RX audio;
- the native DECODE screen;
- gated TX;
- WLAN sockets.

The loader looks in `\IC-705\Apps\`, and apps are started from MENU > SET > Apps.
Decoder apps also register modes that appear when you cycle the MODE screen's RTTY
button.

**Where they come from, and the licence.** All three sources below are MIT. Copies are in
`private/ic705/apps/`, with each licence beside them. The binaries stay private by the
hard rule, even though the licence would allow redistribution.

- **SDK and reference app sources:** github.com/sq6emm/icap-sdk (MIT). Local copy:
  internal reverse-engineering notes
- **Release bundles** (FT8, JT4, PI4, Q65, WSPR, APRS, CLOCK, SYSINFO, plus the runtime
  files ICAPCOLD.BIN and ICAPSPOT.BIN): github.com/sq6emm/icom-custom-firmware (MIT),
  `docs/apps/ICAP-apps-705E-20261119v14.zip`.
- **SAT.app:** Podly27/sat-tracker-for-icom (MIT). It requires firmware
  `705E140_20261119v8`.

**What the firmware needs.** Stock 705E140 has no loader. BI1BIF found no app entry point
in J140 either, and the SET menu here has no Apps item. The apps need SQ6EMM's patched
image, made locally from Icom's .dat with his MIT patcher:

```
python3 icom_patch.py patches/705E140_20261119v14.json 705E140.dat 705E_20261119v14.dat
# output MD5 70af0dea75a3b6cc3c555cbe35d21c36, "byte-identical to the tested build"
build_flash.py 705E_20261119v14.dat private/ic705/patched/flash-v14.bin
```

The firmware and the app bundle must come from the same release.

**Boot quirk.** The patched loader treats POWER held at power-on as "switch slot". It
waits in the loader at 0x20004b04-0x20004b10, with the screen black, until PWRK is
released: `qom-set /machine pwrk-pressed false`. The stock firmware needs the machine's
default of holding PWRK. After release, the patched image boots to the normal main
screen.

**How far it gets** (webpanel `--flash .../flash-v14.bin --sd .../sdcard-apps.img`):

- **SET menu:** page 4 now has **Transverter** and **Apps** (`v14-set-apps-item.png`).
- **Apps menu:** "8 apps, tap to rescan" and the list read from the card
  (`v14-apps-list.png`).
- **CLOCK.APP runs:** "CLOCK test, ABI 3 / clock yes audio yes tx yes /
  2026-11-21 12:00:13 Sat" (`v14-clock-app-running.png`). EXIT hides it, and STOP ends it.
- **SYSINFO.APP runs:** "SYSINFO v1.1 on IC-0705, VFP ok NEON ok, Tasks 25/56, Heap free
  116288, CPU idle ~98.0%" (`v14-sysinfo-app*.png`).
- **FT8.APP starts** from the list ("FT8 monitor").
- **Decoder modes:** the MODE > RTTY button cycles RTTY-R, FT8, JT4, PI4, Q65, WSPR
  (`v14-decoder-modes.png`). FT8 opens the native "FT8 DECODE" screen, and its mini-scope
  shows the 1 kHz test tone fed through `/machine/audio af` (`v14-ft8-decode-mode.png`).
  - Nothing was decoded then. There was no FT8 recording, and the radio's clock was frozen
    (it was not just slow: no RTC update interrupt). Both are fixed. FT8 now decodes, SAT
    tracks and APRS decodes: see notes/apps.md.
- **SAT.APP on v8** (`flash-v8.bin`, `sdcard-sat.img`): it loads and runs, then stops at
  "No usable orbit / update SD" (`v8-sat-app.png`).
  - It wants `SAT.TLE`, dated within 7 days of radio UTC. It fetches that over WLAN (not
    modelled), or it can be made on a PC with the repo's `tools/update_tle.py`.
  - It also wants a GPS position. There is no GPS model, so a manual position is needed.

**Not tried:** APRS (it needs GPS TX Mode = APRS and a position), TX of any kind, network
services (@SPOT, `icap_net_*`; no CC3120 model), and AUTORUN.CFG.
