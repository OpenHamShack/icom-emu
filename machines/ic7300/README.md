# `machines/ic7300/` — a custom QEMU machine for the IC-7300's RZ/A1H

Why this exists: `emu/` (the Unicorn-based emulator) hit a real wall — `body.bin` reaches a
genuine `WFE`-based wait loop that only a correctly-delivered periodic timer interrupt can
end, and driving Unicorn's own (already-correct) IRQ-entry code periodically via repeated
`count`-limited `emu_start` calls triggers a real, reproducible Unicorn engine bug (confirmed
independent of anything IRQ-specific — pure chunking alone corrupts ARM/Thumb state). See
`emu/README.md`'s Status section for the full story and the effort evaluation that led here.
This is not a replacement for `emu/` — that stays the fast, already-fully-working tool for
everything not interrupt-dependent (criteria 1+2 of `emu/mvp.py` need no interrupt delivery at
all) — this is the escalation path for the one thing it can't do.

See [README-history.md](README-history.md) for the full session-by-session narrative and
evidence trail behind everything below — this file carries only the current state and the
active resume point.

## Status

`machines/ic7300` boots real, unmodified IC-7300 firmware (v1.42) through the full RZ/A1H boot
sequence to a fully-drawn main screen (14.100.00 USB FIL2), reaches a stable idle steady state
on both power-on branches (auto-boot and PWRK-hold), and stays there indefinitely. Boot to main
screen: ~8 s emulated / ~12 s wall under `-icount shift=1,sleep=off` (was 97 s wall before the
2026-09-24 tick fix — see below), or ~32 s wall under plain `shift=1` (real-time paced).
Measured with `tools/bench_boot.py`.

- **The front panel is fully drivable** from the desktop window (`tools/run_gui.py`, a GTK
  window): mouse/touch, keyboard (the front-panel key map prints at start, also in `fp_keymap`
  in `src/scif.c`), and the scroll wheel (MAIN DIAL, MULTI with Shift, TWIN PBT with Ctrl).
  Verified live through QMP `input-send-event`: MENU opens/EXIT closes the on-screen menu, wheel
  notches tune. `tools/fp.py` drives the same control socket headlessly (`press`, `dial`,
  `touch`, `state`, `keys`).
- **CI-V over TCP** (2026-11-21): `tools/civ_hub.py` shares the CI-V port (SCIF0) with any number
  of TCP clients, like a CI-V bus, and `webpanel.py --civ-tcp HOST:PORT` starts one. Hamlib can
  talk to it directly (`rigctl -m 3073 -r HOST:PORT f`). For apps that speak rigctld (flrig,
  WSJT-X, loggers), run `rigctld -m 3073 -r HOST:PORT -t 4573` on top. Verified: get/set
  frequency, mode and RF power, PTT state, and three clients at once. 40 of 40 `03` reads
  answered once SCIF receive was paced at the byte time (see scif.c).
- **A real IC-7300 on USB to ham software** (2026-11-22): `webpanel.py --audio --usb` adds a
  serial port and a sound card (snd-aloop) that WSJT-X, fldigi and hamlib use as they would the
  radio's CP2102 and USB codec; WSJT-X decodes live FT8 through it and keys it over CAT. See
  "USB: the radio as ham software sees it".
- **The band scope draws**, fed by a behavioural fake-FPGA model (`src/fake_fpga.c`) of the
  RSPI2 sweep protocol — synthetic carriers visible in the spectrum and waterfall after `27 10
  01` over CI-V. Spec: `notes/fpga-link.md`. All three scope layouts draw as on a real radio
  (checked 2026-11-22 against photos of one): a push of M.SCOPE toggles the **mini scope** under
  the frequency, which is what Icom documents (basic manual p. 5-3), and a 1 s hold, or MENU >
  SCOPE, opens the **SPECTRUM SCOPE** screen with its soft keys; EXPD/SET there gives the big
  waterfall. A long press needs a key held on the firmware's clock: fpctl `hold`, which
  `fp.py`, `webpanel.py /press` and the web page's held keys use.
- **The CPU↔DSP link is modelled**: command/status over SCIF5 (`src/fake_dsp.c` — per-opcode
  state, class-tagged replies, identity replies, realistic 2-frame latency) and audio over
  SSIF0/1 (`src/ssif.c` — 96 kHz I2S; a synthetic tone reaches the firmware's own RX-audio ring
  at the right frequency and level), plus the RTTY data line (RTD, P8_7) from a fake FSK
  demodulator. Spec: `notes/dsp-protocol.md`.
- **The fake DSP plays audio stimulus files** (`src/ssif.c`, 2026-09-25) into any RX slot,
  replacing the tone: `af` = DX_REC L (RX audio: audio FFT, QSO recorder), `mic` = DX_REC R,
  `fmt` = DX_FMT L (demod output, read by the decoders), `fmt-r` = DX_FMT R. Formats: Sun .au or
  WAV, 16-bit PCM, any rate up to 96 kHz, first channel of several. Resampled to 96 kHz with a
  16-tap windowed sinc (passband 0.45 of the file's rate). Samples: `tools/gen_samples.py`
  synthesises `scratch/samples/{SSTV,RTTY,CW}.test.au` (12 kHz mono, known content).
  - Boot: `RZA1H_AF_FILE="path[,gain=G][,delay=S][,loop]"`, likewise `RZA1H_MIC_FILE`,
    `RZA1H_FMT_FILE`, `RZA1H_FMT_R_FILE`. fmt follows af unless it's set itself. A file starts S
    seconds of link time after it's armed, then plays once (silence after) or loops. The noise
    floor (`RZA1H_AF_NOISE`, 0.01) stays on.
  - Runtime, QMP on `/machine/dsp`: `qom-set` `af-file` (same syntax; re-setting restarts it,
    `none` clears it and brings the tone back), `af-tone` (`hz:level`), and read-only `af-status`
    (`waiting 1.0 s`, `playing 12.4/21.8 s (looped)`, `done`, `tone`, `off`). The same for
    `mic-`, `fmt-` and `fmt-r-`. A device reset rewinds files but keeps the settings.
  - Verified with `tools/audio_stimulus_check.py FILE [--runtime] [--gain G]`: the file arrives in
    the 48 kHz ring sample-accurately at unity gain (details in README-history.md).
  - `tools/run_gui.py --af-file/--fmt-file/--mic-file SPEC` passes the knobs through, and
    `--qmp PATH` opens a second QMP socket for `qom-set` while the window runs.
  - **RTTY decodes to text** (2026-09-25). The fake DSP's FSK demodulator (`src/ssif.c`)
    watches the fmt source while the mode is RTTY/RTTY-R. It runs mark/space tone detectors at
    `RZA1H_RTTY_MARK` (2125) and `RZA1H_RTTY_SHIFT` (170), and drives pin P8_7 (RTD; 1 = mark;
    inverted in RTTY-R). `mtu2.c` channel 1 gives the firmware its 1 ms TGI1A sampler. The
    firmware's own UART and Baudot table do the rest. QOM `/machine/dsp rtd-edges` counts RTD
    transitions.
  - `tools/decode_stimulus_test.py RTTY_FILE [--expect TEXT]` (19 checks, all pass). It shifts
    any RTTY recording to 2125/2295 Hz itself. The checks:
    - the RTTY decode screen's tuning scope peaks at mark/space and the waterfall draws;
    - the user's sample decodes to "WELCOME TO WIKIPEDIA, THE FREE ENCYCLOPEDIA THAT";
    - RTTY-R decodes the mirrored sample to the same text, and garbles the normal one;
    - the FM TSQL CTCSS detector flags 88.5 Hz and rejects 85.4/91.5/100 Hz.

    Paths: `notes/dsp-protocol.md`, "DX_FMT consumers and the RTTY receive path".
  - **Known issue: the firmware's audio pump misses DMA blocks** (found 2026-09-25 by the SSTV
    app). Even under `-icount shift=1` the emulated firmware leaves about 0.1–0.4% of the
    0.75 ms SSIF blocks untaken before the next one lands (`RZA1H_DEBUG=dmac` counts them as
    overruns), from boot on, with or without an app. Without `-icount` it's about 19%.
    Whether real hardware drops any is unknown. The SDK's audio runtime detects and fills the
    lost blocks (`sdk/runtime/audio.c`); anything else reading the rings sees the gaps.
- **Hearing the radio** (2026-11-21): the fake DSP plays the speaker out of the machine as raw
  **s16le mono 48 kHz PCM** on a chardev, `-chardev socket,id=audio,path=SOCK,server=on,wait=off
  -M audio-chardev=audio` (`hw/dsp.c`, "The speaker"). On the real radio the speaker never
  crosses the CPU, so this is the DSP's mix as far as the emulator knows it:
  - the af source (DX_REC L: the 1 kHz tone, or `af-file`), times the AF gain;
  - key beeps: the firmware doesn't send them as audio but commands the DSP's tone generator
    (opcode 0x43 byte 2 = frequency in 10 Hz units, 0 = off; 1000 Hz for keys), at the level in
    0x42 bytes 1-2;
  - AF gain: the firmware forwards the AF pot to the DSP as opcode 0x42 byte 0 (raw 0..255).
    The DSP's taper isn't known; a squared taper is used (0x80 gives 0.25);
  - DR_AF L (recorder and voice-memory playback) through a 3.6 kHz low-pass.

  Not modelled: the ADPCM voice decoder and the squelch mute. The 96 kHz mix is decimated with a
  63-tap FIR, and the stream runs on the **virtual clock**: one 750 us DMA block gives 36
  samples. Nothing is computed until a client connects, and the guest never waits for one: a full
  socket queues 200 ms, then drops (QOM `/machine/dsp audio-dropped`; `audio-samples` counts).
  A client that stops reading gets that 200 ms, a gap, then live audio once it reads again.
  - `webpanel.py --audio` serves it as `GET /audio.pcm` (chunked, no header) and adds a **Sound**
    button and an **AF** slider to the page. `--af-file SPEC` / `--af-tone HZ:LEVEL|none` set what
    the radio "receives".
  - `tools/audio_out_check.py FILE` checks it against its source (SSTV.test.au: ncc 0.9996 to
    0.9999 in every 0.5 s window, offset slope 1.00000, level 0.252 at AF 0x80; the same through
    webpanel and curl). `--beep MENU` checks the beep (12 presses, 12 bursts at 999.8 Hz).
  - **Virtual time is not wall time**, so a listener has to buffer and resync. Measured on
    the workstation under a load of 40-60 on 16 cores: `shift=1` (the default) 0.27-0.35 of real time, so
    the page plays in bursts with gaps (its label shows the emulator's speed); `shift=1,sleep=off`
    0.29-0.31; `shift=2` 0.31;
    `shift=3,align=on` 0.34-0.36; `shift=auto` 0.98-1.00; `--icount off` exactly 1.000 (all before the
    2026-11-23 speed patches; exact mode now runs ahead of real time, see known issue 6). For
    listening, `--icount off` plays without gaps; the firmware then misses about 19% of its own
    audio blocks (see the known issue above), which affects its scope and decoders, not the
    speaker.
  - **For other apps** (e.g. the Mac 3D app): read `http://HOST:PORT/audio.pcm` from a panel
    started with `--audio` (or the chardev socket itself on the same host; it takes one client).
    It's a plain byte stream of little-endian int16 at 48000 Hz, one channel, no header or
    framing, so chunk boundaries can fall inside a sample: carry an odd byte over. That is
    exactly the payload the app protocol's binary frame type 0x02 (s16le mono 48 kHz) carries.
    Keep 150-300 ms buffered, and expect the producer to run slower than real time under
    `-icount`.
- **Real HF: a live receiver behind the radio** (2026-11-22, `hw/rf.c`, `tools/rf_bridge.py`).
  A real receiver, tuned wherever the emulated radio is tuned, stands in for the missing front
  end: its audio is what the radio hears (speaker, audio scope, RTTY decoder), its spectrum is
  the band scope and waterfall, and its passband level drives the S-meter.
  - **Run it:** `webpanel.py --audio --civ-tcp 127.0.0.1:PORT --rf SOURCE`, where SOURCE is
    `kiwi:HOST[:PORT]` (a public KiwiSDR; `kiwi:` alone = SIDX on North Uist), `sdrconnect`
    (the RSPdx on the workstation through SDRconnect_headless on 5454), `file:IQ.wav` (a 2-channel I/Q
    recording, offline) or `off`. `GET /rf` gives the status and a list of presets;
    `POST /rf {"source": ...}` switches. By hand: QEMU with `-chardev
    socket,id=rf,path=SOCK,server=on,wait=off -M rf-chardev=rf`, then `rf_bridge.py
    --rf-socket SOCK --civ HOST:PORT --source ...`.
  - **How it follows the radio:** CI-V through civ_hub (transceive broadcasts, plus a 20 s
    fallback poll of 03/04; a faster poll collides with other programs on the emulated
    single-wire bus). The scope's span and centre come back from rf.c, which reports every FPGA
    register frame. The mode becomes a receiver setting in `rf_sources.plan_for`: the CW and
    RTTY offsets are placed so the tones land where the radio expects them (RTTY mark at
    2125 Hz on LSB).
  - **The S-meter** is the DSP's class-1 word, bits 25..16, mapped through the S0/S9/S9+60
    calibration at 0x203dee04 (`fake_dsp.c`, `fake_dsp_set_s_level`). That calibration is zero
    in the emulator's EEPROM, which is what pinned the bar at S9, so rf.c fills it while a
    source is live (8 counts per dB, S9 = -73 dBm), and only if it is empty.
  - **The scope:** `fake_fpga.c` maps the source's absolute-frequency spectrum onto the 475
    samples at VFO + reg1-3, taking the peak per sample. The bridge keeps the band's noise floor
    10 dB above the bottom, because per-bin noise depends on the source's bin width; signals
    keep their real height above it.
  - **Measured** on the workstation (load 60-110 on 16 cores): the scope is covered 20-70 ms after a
    retune (bridge to KiwiSDR M9PSY, and to SDRconnect). The bridge costs 1-2% of a core on a
    KiwiSDR and about 9% on SDRconnect, where it FFTs the 2 MS/s I/Q itself (SDRconnect's
    own spectrum is 512 bins across 2 MHz). Audio latency is the 250 ms jitter buffer in
    dsp.c plus the source's own.
  - **Tests:** `tools/rf_bridge_test.py` (offline, ~4 min) boots the radio, plays a generated
    I/Q recording (RTTY plus a carrier) through the file source, and checks the scope peak
    (exactly on its sample), the S-meter and the fallback, all from the firmware's own state.
    It also reports the RTTY decoder's text. That came out garbled on 22 Nov, with the host
    at load 60-110, even though the bridge's audio matches the generated bit pattern exactly.
    Live audio needs `--icount off`, which (see "Hearing the radio") costs the firmware's
    timing, so the decode is checked only with `--require-decode`.
    `tools/rf_check.py` tunes a list of frequencies on a running panel and saves a screenshot
    and WAV for each, with the latency and S-meter numbers.
  - **Manners:** one KiwiSDR channel plus its waterfall under one timestamp, identified as
    "icom-emu GM4BRI". The bridge reads the Kiwi's `/status` first and stays away from a Kiwi
    whose owner allows only browsers (`ext_api=0`, e.g. GM4RDX). It backs off from 5 s up to
    5 min, and waits 10 min when the Kiwi is full or refuses. It lets go after 10 min with
    nobody using the emulator (no speaker listener, scope off and no page requests). On
    SDRconnect it records the device, frequencies, demodulator, bandwidth, volume and
    streaming state it changes, and restores them on stop and on SIGTERM.
  - **Fallback:** with no source, or 1.5 s without data, the scope goes back to its synthetic
    carriers and the speaker to the tone or file. Without `rf-chardev` the device doesn't
    exist, and `regress_boot.sh` is unchanged.
  - **Open:** fixed scope mode isn't validated. The EEPROM has no fixed edges (every band reads
    0-0, "Scope Out of Range"), and CI-V 27 1E writes answer NG. Most bands also have no stored
    span, so the firmware programs a span of 0 until SPAN is tapped once. CI-V 27 00 can't be
    checked from here: 27 11 01 answers NG on the REMOTE jack (the manual allows it only on
    USB at 115200 baud, unlinked), although the buffer it is built from (0x203defb1) does carry
    the live sweep. The RSPdx on the workstation showed only noise on HF on 22 Nov (antenna?).
- **The SD card slot works** (`src/sdhi.c`, 2026-09-25): `body.bin` drives the card through
  **SDHI0** (`0xE804E000`, Renesas' SD driver library), not MMCIF — that's why the old `mmc.c`
  was never touched. The card is upstream QEMU's `sd-card` on the SDHI's SD bus
  (`-drive if=sd,format=raw,file=IMG`, power-of-two size; `run_gui.py`/`screenshot.py --sd IMG`,
  `tools/build_sdcard.py` builds MBR+FAT32 images). Sector transfers use DMAC ch7, paced by an
  SDHI DMA-request line. Verified live: full card bring-up, mount (SD icon shown), the firmware
  creating its `IC-7300/{Decode/Rtty,Voice,Setting,Capture,VoiceTx}` folder tree, SET > SD Card >
  SD Card Info showing the correct capacity/free space, and Save Setting writing
  `IC-7300/Setting/Set20000001_01.dat` (8224 bytes, `fsck.fat` clean). Two side fixes: the
  CS0-CS5 external bus (`0x00000000`-`0x17FFFFFF`) is now mapped as ignore-writes/read-zero (a
  voice-recorder stop routine writes through a NULL pointer on card insert, which used to be a
  fatal abort), and SD_INFO1.INFO7 = 1 means *writable* to this firmware.
  **SD under `-icount` (2026-11-22): the September "heavy mount stalls" issue does not
  reproduce.** It was reported as a mount of a card that already has the folder tree stopping
  at a random block under `-icount`. `tools/sd_mount_stress.py` boots such a card N times and
  counts the mounts that finish (each one 2021 single-block CMD17 reads through DMAC ch7):
  92 of 92 on the November tree (`shift=1`, `shift=1,sleep=off`, wall-clock RTC with the
  web panel's audio chardev, a card inserted after boot), and 24 of 24 on the September and
  October code itself (533bacf, the commit that reported the stall, and bd1f059), on a host
  at load 40-60. Also clean under `shift=1`: the logo-update rehearsal's SD firmware update
  (all seven steps), Save Setting (`Set20261122_01.dat`, `fsck.fat` clean) and the homebrew
  loader reading a 770 KB app. So `-icount shift=1` is fine for SD work. What the September
  stall was is unknown (nothing in its record says which host, display or card); if one is
  seen again, `sd_mount_stress.py` keeps each boot's `RZA1H_DEBUG=sdhi,dmac` log, and a STALL
  verdict says whether the SD host or the DMA channel was left mid-transfer.
- **The firmware's own SD-card updater works end to end** (2026-09-25): SET > SD Card >
  Firmware Update on a card holding a repacked container (`tools/icom_fw` + `build_sdcard.py`)
  runs the stock updater — MD5 check, slot-B erase/program, active-slot marker, "Firmware
  updating has completed" — then the firmware's watchdog restart, and the radio comes back up
  running the modified image (a `1.42`→`9.99` version-string edit shows on the splash and on
  SET > Others > Information > Version). New devices: `spibsc.c` (SPIBSC0 manual SPI mode + the
  EN25Q64 boot flash; `-global rza1h-spibsc.save-file=PATH` persists flash), `wdt.c`
  (watchdog reset, WOVF kept across it), `stbc.c` (STBREQ/STBACK module-standby handshake, which
  the graphics shutdown on power-off waits on). The restart path, traced: the dialog sets
  `0x20390306`, the power-off path (`power_state_pwrk_wait_and_bringup`) turns the POWER LED /
  backlight off over SCIF3 (`fe 01 00 00 00 fd`), makes `ui_graphics_lifecycle_task` tear down
  EGL (which stops the GPU via STBREQ2 bit 0 / VDC5 bit 5), writes `Fup_AutoEnd_3765` and arms
  the watchdog. The tools' GPIO path is now `/machine/gpio` (was an auto-numbered
  `device[14]`; since the 2026-11-21 SoC split, `pwrk-pressed` and `civ-bus-busy` are
  properties of `/machine` itself).
- **Power off and on work, and settings survive a restart** (2026-11-22). Holding POWER runs the
  firmware's own power-off to software standby (screen and POWER LED dark, the core halted in the
  WFI at `0x20029b14`), and a press wakes it back to the main screen. It never completed before
  because the tools held PWRK down from boot onwards, and the running radio arms power-off only
  after it has seen the key up. `qom-set /machine pwrk-hold-ms N` holds the
  key for N ms of guest time; `/machine/frontpanel` `power-led` reads the POWER LED. `webpanel.py
  --eeprom FILE` keeps the EEPROM in FILE. On SIGTERM or SIGINT it holds and releases POWER
  just like the panel button, then waits for EEPROM byte 0x3e00 bit 7 to clear before stopping
  QEMU: frequency and mode are saved only at power-off; menu settings are written as they
  change. A single `power-off:` log line reports completion or the reason it could not finish.
  The wait has a **40 s wall limit**, independent of guest speed: enough for several 10 s
  guest-timed holds and the save, with 20 s left in `TimeoutStopSec=60` for bounded child
  cleanup. A second SIGTERM/SIGINT skips the wait. Stopping during boot before the radio is
  on exits promptly. The live panel's systemd unit needs **`KillMode=mixed`**, so its initial
  SIGTERM reaches webpanel alone and QEMU remains alive to save the state; apply that in the
  7300 Emulator session. `tools/webpanel_power_check.py` checks CI-V frequency/mode over TCP
  across stop/restart, early-boot termination, second-signal cancellation and a paused guest's
  wall timeout, without audio, RF input or transmitting. Its writable EEPROM copies live in
  gitignored `scratch/`. The two tracked images differ only in the "was on" bit, which picks
  auto power-on or wait-for-POWER at the next power-up (`notes/ic7300-signal-chain.md`).
- **A modified `body.bin` repacks and boots end-to-end** in the emulator (commit 774acce) — the
  first real test that a `tools/icom_fw`-repacked custom image is accepted and runs.
- **The emulated system tick was fixed, and boot got much faster as a result**: the 250 µs tick
  (MTU2 TGI3A) was firing 8.2× too rarely because of a compare-match re-arm modelling bug that
  also caused an icount vCPU↔main-loop handoff storm under `-icount`; fixing both dropped boot
  time from 97 s to 8 s wall (see `mtu2.c`/`ostm.c`).
- Main-screen rendering (a real OpenVG rasterizer + path tessellator), the VDC5 60 Hz
  frame-timing interrupt, the RIIC2 EEPROM loaded with the firmware's own factory-default image,
  and the CI-V/frequency/band-switch-latch path are all working — see the peripheral table below
  for what backs each one.

**Open / next**: the same SD update on real hardware (`sdk/roadmap.md` Phase 0, now fully
rehearsed in the emulator), a custom-code hook, and stopping the peripheral timers in software standby (the
emulator still uses about half its idle host CPU while the radio is off). DSP-side static code analysis is done (`notes/dsp-protocol.md`,
`notes/civ-dsp-fpga-catalogue.md`); the CI-V `27 00` scope-waveform output and fixed-mode
(VFO-offset) scope behaviour are not yet checked. TX audio playback (DR_AF) and the DX_FMT
decoders are unexercised — there's no front-panel key-injection-driven recorder/voice-memory
test yet.

Older status entries and the full session-by-session narrative: [README-history.md](README-history.md).

## Confirmed peripherals

| Device | File | Status |
|---|---|---|
| GIC (Distributor + CPU I/F) | `rz_a1h.c` (QEMU's own `arm_gic`) | Real, working |
| OSTM0 / OSTM1 | `ostm.c` | Real timer + real IRQ. OSTM0 is `body.bin`'s real tick source (GIC 134, `CMP`=32000) |
| SPI boot status | `spi_boot.c` | Real — the one register `base.dat`'s SPI-ready poll needs |
| GPIO/port registers | `gpio.c` | Real masked set/clear, `PNOT` toggle, live `PPR` pin levels |
| Port-2 serial bus (board) | `sr595.c` | The 74AHC595 latches (MSTB1 RF-unit filters/preamp/attenuator/NASBS, MSTB2 IC141 audio switches, PSTB PA low-pass filters, DRESH as /G) hold their state, and DSTB loads IC121, the R2A20169SA 12-channel DAC (POCV, IREFV, FANV, BANV, ...). QOM `/machine/sr595` `latches`, `dac`; `RZA1H_DEBUG=sr595` |
| Antenna tuner unit (board) | `tuner.c` | SCIF7 (clocked sync) into four BU2092FV relay drivers, 24 latching relays, an L/C network against a per-band antenna impedance, and the detectors back on AN6/AN7, P7_8/P7_9. See "Transmit power and the internal antenna tuner" below. `RZA1H_DEBUG=tuner` |
| L2C (PL310 cache controller) | `l2c.c` | Real (`CACHE_ID`/`CACHE_TYPE`/`REG7` self-clear semantics) |
| CPG | `rz_a1h.c`'s `add_plain_ram_region()` | Plain storage, no behavior — nothing traced needs more yet |
| MTU2 | `mtu2.c` | Real: channel 3's `TGI3A` (the 250 µs system tick: TGRA_3 += 8000 at 32 MHz; GIC 154, live re-arm), channel 4's `TGI4A`/`TGI4C` (GIC 159/161), channel 1's `TGI1A` (the RTTY bit sampler, GIC 146, live TCNT_1 with TPSC prescaler), two more purely-polled compare-match events. Real 32 MHz clock. Every other channel/register plain storage |
| RIIC0-2 (I2C) | `riic.c` | Real CR2/SR2/DRT/DRR/STI/TI/TEI/RI/SPI protocol, real bit-rate-generator-paced timing. RIIC2 backs a real `hw/nvram/eeprom_at24c.c` EEPROM slave (16KB, addr 0x50) loaded with the firmware's own captured factory-default image (`tools/build_riic_eeprom_image.py`) — only RIIC2 exercised by any traced boot path so far |
| SCIF0-7 (UART) | `scif.c` | Real TX (baud-rate-accurate pacing) with per-channel level-triggered TXI; real RXI backing two virtual responders — a front-panel one on channel 3, a DSP-link one on channel 5. Per-channel bus logger: `RZA1H_DEBUG=scif<N>` |
| IF-DSP behind SCIF5 | `fake_dsp.c` | Behavioural model built from the DSP's own code: per-opcode state, the 7 class-tagged TX slots, identity replies from the version tags, realistic 2-frame command latency. `RZA1H_DEBUG=dsp` |
| FPGA behind RSPI2 | `fake_fpga.c` | Behavioural model of the band-scope sweep protocol: 7-byte register file, 475-sample sweep reply, sweep-rate knobs (`RZA1H_FPGA_SWEEP_HZ`/`_FLOOR`/`_SIGNALS`). `RZA1H_DEBUG=fpga` |
| SSIF0/1 (DSP audio, I2S) | `ssif.c`, `dsp.c` | Real register model (SSISR.IIRQ, FIFO data regs) in `ssif.c`; RX content is the fake DSP's (`dsp.c`) synthetic tone/noise or a stimulus file (`RZA1H_AF_FILE`, QOM `/machine/dsp`), TX (DR_AF) logged as peak levels. `RZA1H_DEBUG=ssif` |
| RX-8803LC RTC | `rx8803.c` | Real RIIC1 I2C slave; backs `body.bin`'s live idle-state RTC traffic |
| SPIBSC0 + boot flash | `spibsc.c` | XIP ROM plus manual SPI mode: WREN/RDSR/WRSR/RDID/read/page program/4K,64K,chip erase; the machine sets the part (`flash-size`, `jedec-id`: EN25Q64 here); optional save-file. SPIBSC1 exists too, with nothing behind it on this board |
| WDT | `wdt.c` | Keyed WTCSR/WTCNT/WRCSR, overflow → system reset with RSTE, WOVF survives the reset |
| STBREQ/STBACK | `stbc.c` | Module-standby handshake, STBACKn = STBREQn |
| SDHI0 (SD host) | `sdhi.c` | The IC-7300's SD slot: manual chapter 50 register model, upstream `sd-card` on its SD bus, card detect/WP, PIO and DMA (ch7) data, GIC 302-304 |
| MMCIF (SD/MMC host) | `mmc.c` | Standalone protocol model with its own virtual card; `body.bin` doesn't use MMCIF (its SD card is on SDHI0) |
| DMAC (DMA controller) | `dmac.c` | Real channels 0-7: honours `CHCFG.SAD/DAD` (fixed vs incrementing address), `ptimer`-based completion, streaming mode backs the SSIF audio pumps and the band-switch shift-register writes |
| RSPI2 (Serial Peripheral I/F ch.2) | `rspi2.c` | Real TX + RX: SPDR2 writes clock a byte into an RX queue, SPRI2 (GIC 277) is level-triggered; clocks the FPGA sweep protocol |
| VDC50 (LCD/display controller) + LVDS | `vdc5.c` | Register storage plus a real 60 Hz frame-timing interrupt source (output vsync/VLINE status, GIC 75-97); a QEMU graphic console composites the graphics planes GR0 < GR1 < GR2 < GR3 (read-enabled planes with DISP_SEL CURRENT/BLEND, drawn opaque) (`tools/run_gui.py`); GRn_UPDATE bits clear at each frame, as on hardware. Stock boot is pixel-identical to the reference screenshot |
| OpenVG (R-GPVG 2.6.2 graphics processor) | `openvg.c` | Completion interrupts (GIC 130-133) plus a real rasterizer: command-FIFO decoder (fills, blits, affine image draws, cover draws) and the path-tessellator command-list engine (vector paths incl. all font text, 4x4 AA non-zero fill). Fragment programs not interpreted |
| ADC (10-bit wired A/D converter) | `adc.c` | DRA-DRH are settable readings (QOM `ch0`-`ch7`, mid-scale until set); no IRQ, matching the real driver's continuous-scan/never-polls-completion behavior. The PA model drives AN0-AN5 (`dsp.c`), the tuner AN6/AN7 (`tuner.c`) |

The KEY jack's contacts (`P2_12` DSHK, `P2_13` SKYS) are modelled only as idle-high inputs.

## Transmit power and the internal antenna tuner

Both work through the hardware path the firmware drives (2026-11-23; `sr595.c`, `tuner.c`,
`dsp.c` "The transmitter"; IC-7300 Service Manual S-15218XZ-C1, pp. 63-65, 69-71).

- **RF POWER** reaches the PA as POCV, channel Ao5 of IC121 (an R2A20169SA DAC on the port-2
  serial bus). POCV is the APC's set point, so the model's PA gives 100 W (50 W on 70 MHz) times
  (POCV/255)^2. The firmware maps RF POWER to POCV through the factory calibration at
  adjustment block +0x24, which the EEPROM image now fills for that law
  (`build_riic_eeprom_image.py`): 5/50/100 % gives POCV 51/181/255 and 4.0/50.4/100 W, Po meter
  (CI-V 15 11) 15/144/213. The model no longer reads the firmware's RAM for this, so
  `fw_profile`'s `tx_rf_power` is gone.
- **The tuner** is detected (the `[TUNER]` jack's TCON, P0_4, now idles high as the board's
  inverter makes it; low meant "AH-4 connected"). TUNER toggles TUNE and CI-V 1C 01; a hold (or
  1C 01 02) runs v1.42's own tuning search to the end. The firmware drives the 24 latching relays
  over SCIF7 and TSTB1-4/TOE, and reads TPWRL/SWRL (AN6/AN7), PHASEI (P7_8) and IMPI (P7_9), with
  IMPI's threshold set through IREFV (Ao4). Measured: 25-30j ohms at 14.1 MHz tunes to SWR 1.15
  in 2.6 s, 120+50j at 7.1 MHz to 1.28 in 2.5 s, 30+35j at 28.5 MHz to 1.22 in 10 s (the 0.05 uH
  coil step is coarse at 10 m); an 8:1 load is refused and
  the tuner switched off, as the manual says it does above 3:1.
- **Properties:** `/machine/tuner` `antenna-load` ("R+Xj" ohms on every band, or
  "60, 7=30-25j, 14=85+40j": from each MHz up to the next entry; default 60 ohms, SWR 1.2 as
  before) and `status` (relays set, coil and capacitor index, Zin, SWR, detector readings).
  `/machine/dsp` `antenna-swr` still works and sets a resistive load. webpanel.py's
  `POST /swr` takes `{"load": "R+Xj"}` as well as `{"swr": X}`, and `GET /tx` adds `tuner`.
- **Test:** `tools/tuner_check.py` (a build host, about three minutes): RF POWER 5/50/100 % through
  POCV to the PA and the Po meter, then TUNE on, three tunes, the refused 8:1 load, TUNE off.
- **Confirmed** (schematic, datasheets, the firmware's own behaviour): the DAC's frame and
  channel order, every DAC net, the latch bit names, the relay drivers' wiring and polarity
  (BU2092: latch 0 = output on, OE high = off), which coil each output drives, the capacitor
  values, the detector lines and where the firmware samples them, POCV's role in the APC,
  NASBS following the tuner's on/off.
- **Inferred:** the coil values (a 0.05 uH binary ladder; the manual prints only part
  numbers), the detectors' scaling (TPWRL as the square root of power, 629 at 10 W; SWRL
  square-law, from the firmware's threshold tables), the two comparators' polarities (the
  obvious reading of the net names, and the firmware converges with them), the pad's 6 dB,
  NCRED's 28 pF, the tune carrier's power (10 W: the firmware sets POCV 0 and NASBS for a tune,
  and what floor that leaves isn't printed), and the PA's square law in POCV.
- **Not modelled:** the bias channels (HFID1V/2V, DIDV), DRIV, ICCV and REFV. The firmware
  writes them all (bias at each key-down from the adjustment block, DRIV and ICCV per band and
  RF POWER, REFV from REF Adjust; `notes/ic7300-signal-chain.md`, "What the firmware writes to
  IC121"). The tracked EEPROM image leaves the bias, DRIVE and ID APC items at 0, so those stay
  at 0. REFV follows REF Adjust, which reads 0 in that image. No model reads any of them. REFV trims the 41.344 MHz reference oscillator X1201
  (service manual p. 67), so modelling it would mean a frequency offset. Also not modelled: the external tuner on the `[TUNER]` jack, the
  attenuator pad's effect on the detectors, and the 70 MHz tuner IREFV adjustment.

## Market version: the configuration diode matrix

The firmware takes its band plan from a 3 x 8 diode matrix on port 5 that it scans at boot
(2026-11-23; `ic7300.c`, notes/diode-matrix.md and notes/band-plans.md). The machine fits the
diodes the service manual's parts list gives for one version:

- `-M region=eur` (the default: a UK radio) and `itr`, `esp` transmit on 70 MHz as well as
  HF and 50 MHz; `usa`, `jap`, `tpe`, `kor`, `exp` don't. Every version receives 0.03-74.8 MHz.
  EUR boots to the same main screen as before (regress_boot.sh).
- `-M diodes=0xNNNNNN` sets the matrix itself (bit = 8 x row + column, so D(401 + 3k + r) is
  bit 8r + k), for a board no version ships; `qom-get /machine diodes` reads what is fitted.
- Before this the rows read 0, a board with no diodes, and the firmware cut RX to 0.03-30 MHz
  and TX to 1.6-30 MHz: CI-V 05 answered FA at 50 and 70 MHz and the dial wrapped at 30 MHz.
  `diodes=0` still gives that board.
- **Test:** `tools/band_check.py` (a build host, about two minutes): EUR, USA and the no-diode board at
  once; CI-V 05/03 at 0.5-70.1 MHz, the dial across 30 MHz, and a key-up at 50.1 and 70.1 MHz.

## Directory layout

- **`src/`** — our own C sources (tracked in git): `rz_a1h.h`/`rz_a1h.c` (shared addresses, the
  machine itself), one file per peripheral in the table above, and `rza1h_debug.h` — a shared
  debug-logging helper (`RZA1H_DEBUG=<device>` or `RZA1H_DEBUG=all`) that every peripheral calls
  at its real "boundary" events (command dispatch, IRQ raise, phase transitions), not routine
  register passthrough. Deliberately separate from QEMU's own `-d unimp`/`-d guest_errors`, which
  stays a clean "genuinely unimplemented access" signal.
- **`tools/`** — the actively-used set:
  - `gdbrsp.py` — raw GDB remote-serial-protocol client (registers, memory, breakpoints,
    continue/step/interrupt); the reliable way to drive and inspect this machine dynamically.
  - `build_flash.py` — builds the flat flash image `rz_a1h.c` loads via `-kernel` (wraps
    `emu/flash_image.py`).
  - `build_riic_eeprom_image.py` — builds the RIIC2 EEPROM image from the firmware's own
    captured factory-default dump; run before any boot test that needs to reach real
    `cold_boot_hw_init`-era code.
  - `run_gui.py` — the live GTK front-panel window (`--display gtk/sdl/none`, plus the flags
    listed in the Status section's history: `--fast`, `--icount`, `--no-pwrk`, `--civ`, `--tone`,
    `--fpga-sweep-hz`, `--debug`, etc.).
  - `fp.py` — headless front-panel control client (press/dial/touch/state/keys) over the
    control socket's byte-level verbs (see "The front-panel control socket").
  - `fpctl_check.py` — every control-socket verb against a booted radio, effects read back
    over CI-V and from the screen (a build host: `bash -c '"$PY"
    machines/ic7300/tools/fpctl_check.py'`).
  - `civ.py` / `civ_dsp_sweep.py` — CI-V client tooling.
  - `screenshot.py` — boot N seconds, dump the LCD plane (or arbitrary guest surfaces) as PNG;
    supports GDB-based RAM pokes before capture (`--poke ADDR=VAL`).
  - `bench_boot.py` — wall-time-to-pixel-identical-screen benchmark, the tool used for every
    speed number in this file.
  - `build_sdcard.py` — builds a real FAT16 SD card image with an update container at the
    documented path.
  - `ram_marker_sweep.py` — which RAM does the firmware ever write? Patterns a range at reset,
    drives a feature scenario (scope, modes, menus, keyer, RTTY decode, TX, QSO recorder, SD
    save/load, and SDK apps as a positive control), and diffs after each step. Result 2026-09-25:
    `0x20601000`–`0x2080afff` is never written (`notes/memory-map.md`).
  - `qmp_read_mem.py` — general-purpose, fully GDB-free physical-memory reader via QMP.
  - `force_call_fup.py` / `test_mmc.py` / `test_irq.py` / `trial_irq.py` — standalone protocol
    and IRQ-delivery validation, reused as regression checks.
  - A large set of one-off `trace_*.py`/`test_*.py` investigation scripts from earlier debugging
    threads (ring-overflow, DMAC races, IRQ-mask tracing, OpenVG command-traffic tracing, GIC/SGI
    state, etc.) — kept for their reusable bracketing/polling patterns even though the specific
    stalls they chased are resolved; see README-history.md for what each one found.
- **`patches/`** — `hw-arm-build.patch` (registers our files in the vendored QEMU checkout;
  applied automatically by `setup.sh`). `irq-mask-trace.patch` / `rr-loop-trace.patch` are
  one-off diagnostic patches against core QEMU, NOT applied by default — reusable via their own
  `tools/apply_*.sh` scripts if a similar investigation comes up again.
- **`setup.sh`** — idempotent: clones QEMU `v11.1.1` (shallow) if missing, applies the patch,
  symlinks `src/*.c` in, configures (`arm-softmmu` only), builds.
- Gitignored: `qemu-src/`, `flash.bin`, `riic2_eeprom.img` (all regenerated by the tools above).

## Running it

```
qemu/setup.sh                                        # one-time (or after a source edit)
emu/.venv/bin/python3 machines/ic7300/tools/build_flash.py       # produces machines/ic7300/flash.bin
emu/.venv/bin/python3 machines/ic7300/tools/build_riic_eeprom_image.py  # produces riic2_eeprom.img
qemu/qemu-src/build/qemu-system-arm -M icom-ic7300 -nographic \
    -kernel machines/ic7300/flash.bin -serial none -monitor none \
    -M eeprom-image=machines/ic7300/riic2_eeprom.img \
    -icount shift=1 \   # or shift=1,sleep=off: same determinism, ~4x faster boot
    -qmp unix:/tmp/qemu.sock,server,nowait   # or -s -S for GDB
```

Or, for the live GTK window with front-panel input: `python3 machines/ic7300/tools/run_gui.py`
(see its `--help` for the flags above).

`-icount shift=1` is this machine's recommended default (2 ns/insn ≈ the real 400 MHz
Cortex-A9). Boot reaches `main_idle_loop` and a stable idle steady state on both power-on
branches (auto-boot and PWRK-hold).

Omit the `-M eeprom-image=...` line to boot with an empty virtual EEPROM instead — a
real, valid configuration, but boot will stop much earlier, at the pre-cold-boot-branch
watchdog/`wfi` point documented in README-history.md, rather than reaching the main screen.

Inspecting live state: `tools/gdbrsp.py`'s raw GDB remote-serial client (`c`/`s`/`?`/`g`/`G`/
`m`/`M`, plus `set_breakpoint`/`remove_breakpoint`) is the reliable way to both inspect and
drive execution — see `tools/test_irq.py` or `tools/test_fup_scheduling.py` for worked
examples. QMP's `human-monitor-command` → `info registers` also still works for a read-only
spot-check.

## The front-panel control socket (fpctl)

`-chardev socket,id=fpctl,path=SOCK,server=on,wait=off` gives the radio a control socket:
ASCII lines, one reply line each, `ok ...` or `err <reason>`. It is the shared
`hw/parts/fpctl.c` (the IC-705 and IC-9700 take the same name-level verbs, so one driver
runs all three), with the 7300's controls in `hw/ic7300_fpctl.c`.
`tools/fpctl_check.py` uses every verb and reads each effect back from the radio.

| Verb | Does |
|---|---|
| `list` | `ok keys=... encoders=... pots=...` (below) |
| `key NAME 1\|0` | key down / up |
| `press NAME [MS]` | down, up MS guest ms later (default 300); replies at once |
| `hold NAME` | a long press: down for 1500 guest ms (the firmware's is 1 s); replies after the release |
| `enc NAME ±N [exact]` | turn N counts, + = clockwise. Big turns go out at most one firmware clamp (dial 255, PBT 15, MULTI 10) per 100 guest ms, so every count arrives and `exact` changes nothing |
| `pot NAME 0..255` | set AF or RF/SQL |
| `touch X Y`, `release`, `tap X Y` | finger down (or move) at LCD pixel X,Y (480x272), finger up, a 150 guest ms tap that replies after the lift |
| `power 1\|0` | POWER held / let go (a held POWER lets go by itself after 30 guest s). From standby `press POWER 1000` switches on; `hold POWER` switches off |
| `ptt 1\|0` | transmit / receive. A state, not a push: TRANSMIT (a toggle) is pushed only while the radio's own state differs, and again until it matches, so `ptt 0` never keys it |
| `status` | `ok radio=ic7300 power-led=0\|1 ptt=0\|1 transmitting=0\|1 keys=A,B\|- touch=X,Y\|- vms=<guest ms>`; ptt is the firmware's transmit state (also when TX is inhibited), transmitting whether RF is coming out |
| `get`, `w OFF HEX`, `bit OFF BIT 0\|1`, `hold OFF BIT MS`, `add8 OFF N`, `add16 OFF N` | the byte-level verbs on the front CPU's 32-byte report, unchanged (see `tools/fp.py`, which speaks them, for the layout) |

Holds and taps are timed on the guest's clock, and replies stay in the order commands were
sent. Names are case-insensitive, with `.`, `/`, `-` and space read as `_`, so `M.SCOPE`,
`m_scope` and `scope` are one key. The ids, from `list`:

- keys: `TRANSMIT TUNER VOX_BK_IN MENU FUNCTION M_SCOPE QUICK XFC P_AMP_ATT NOTCH NB NR EXIT
  AUTO_TUNE SPEECH_LOCK MPAD A_B V_M M_CH_UP M_CH_DN RIT DELTA_TX CLEAR SPLIT MULTI_PUSH
  PBT_CLR EXT1 EXT2 EXT3 EXT4 MIC_UP MIC_DN POWER PTT`
- encoders: `MAIN_DIAL MULTI PBT_IN PBT_OUT`
- pots: `AF RF_SQL`

`ΔTX` is `DELTA_TX` (the fold drops the Δ; `DTX` works too) and the MULTI knob's push is
`MULTI_PUSH`, as in the Mac app's panel protocol. Other aliases: `SCOPE`, `P_AMP`, `ATT`,
`VOX`, `BK_IN`, `SPEECH`, `LOCK`, `TUNE`, `DIAL`, `PBT_INNER`/`PBT_OUTER`, `RFSQL`.

## Options for a guest with its own drivers

For code other than stock firmware on the radio (OpenHamShack owns SCIF3, SCIF5 and the SD
card); all are off by default, and stock firmware needs them off.

- `-M icom-ic7300,fp-raw=on`: the front panel sends every frame as real SCIF3 bytes,
  `FE <offset> <data> FD`, one byte time apart, with a byte 0xFD..0xFF sent as `FF`,
  `byte & 0x0F` (stock's own rule), and writes no guest RAM. Inputs (fpctl, window) and its
  replies to the guest's identify and data frames are unchanged. `frontpanel.c`, "Raw byte mode".
- `-M icom-ic7300,dsp-raw=on`: the DSP answers on SCIF5 as the board does. A rising P8_12
  (DCSX, the DSP's transmit frame sync) opens a frame, and the DSP's word then shifts in as
  4 raw bytes, `rbit32(word)` low byte first, one SCIF5 byte time apart while RE is set and
  FRDR has been read (the CPU clocks the link; no escape). A rising P8_13 (DCSR) starts a
  command word. Commands reach the DSP model as before and take effect two answer frames
  later; no guest RAM is read or written. QOM `/machine/dsp raw-answers`, `raw-answers-cut`.
  `dsp.c`, "Raw answer mode".
- `qom-set /machine/soc/sdhi stall-after-cmds N` holds the Nth SD command from then on and all
  after it (0 releases a held one); `stall-mode` is `hang` (default: never completes) or
  `timeout` (response timeout, as an empty slot); `complete-delay-ms M` holds each data
  transfer's first block M ms of virtual time; `stalled` reads whether one is held. The machine
  keeps running throughout. `hw/rza1/sdhi.c`'s file comment.

## USB: the radio as ham software sees it

A real IC-7300's USB socket is a CP2102 serial bridge (CI-V) and a PCM2901 sound card (receive
audio out, modulation in), and WSJT-X, fldigi and hamlib are set up against that pair.
`tools/usb_link.py` (2026-11-22) makes the same pair on the host for a running web panel:

```
webpanel.py --audio --usb --icount off --rf kiwi:44.31.241.13:8073 ...   # or, beside a panel already up:
usb_link.py --panel http://127.0.0.1:8799 --civ 127.0.0.1:50073
```

- **Serial port:** `$XDG_RUNTIME_DIR/icom-emu/ic7300-cat` (`/run/user/1000/...` on the workstation), a
  pseudo-terminal. `rigctl -m 3073 -r /run/user/1000/icom-emu/ic7300-cat f`. Any baud rate.
  Since 2026-11-23 it is the radio's own USB CI-V port, as on the radio: the CP2102 is wired
  to **SCIF1**, a second CI-V UART, not to the [REMOTE] bus (zarthur's ic-7300_firmware,
  research/civ-diagnostic-transport.md, found the route; `notes/kernel-rtos.md`, "SCIF1 is the
  USB port's CI-V", has the trace). The machine takes it as `-serial` number 1, after
  [REMOTE]'s (`hw/ic7300.c`, `ic7300_usb_attach`; nothing there, nothing changes), and
  `usb_link.py --uart` joins the pseudo-terminal to it byte for byte. The firmware decides
  what crosses, from SET > Connectors > CI-V:
  - **CI-V USB Port, Unlink from [REMOTE]** (the default since 1.40): the radio's answers and
    its transceive broadcasts, nothing else from the bus. **CI-V USB Echo Back** ON echoes the
    program's bytes (the firmware's own, on SCIF1). CI-V USB Baud Rate makes no difference:
    a pseudo-terminal has no speed.
  - **Link to [REMOTE]**: the firmware closes the switch between the bridge and the [REMOTE]
    line (P6_11, UCLKS) and turns SCIF1 off. The machine shows the switch as `usb-linked` (GET
    /usb on the panel), and usb_link moves the port onto the CI-V hub within a second: the
    whole bus, the program's own bytes echoed as on one wire.
  The old route, a filtered tap on [REMOTE] that sent the program's frames one at a time, is
  `webpanel.py --usb --usb-tap` for one release. `--trace` logs every byte or frame.
- **Sound card:** card `IC7300`, an ALSA loopback. Programs use **`plughw:CARD=IC7300,DEV=1`**
  for both input and output. Its capture is the radio's receive audio as the USB codec has it,
  before AF gain, squelch and beeps (GET /usbaf.pcm, `dsp.c` usbaf_frame); its playback is
  the modulation input (POST /mic.pcm), which reaches the transmitter only when SET >
  Connectors > MOD Input selects USB for the current mode: DATA OFF MOD for a plain mode, DATA
  MOD (CI-V `1A 05 0067`, `03` = USB) for USB-D and the other data modes. The defaults are
  MIC,ACC and ACC, as on a real radio, so set DATA MOD to USB once, as you would on one.
  The link asks the radio at the start of each burst and logs what it decided.
- **Keying:** CAT (CI-V `1C 00`): WSJT-X "PTT Method: CAT", fldigi and hamlib likewise. DTR/RTS
  can't be offered to a program (below), but the radio's side works: with USB SEND set to RTS
  or DTR, `qom-set /machine usb-rts` (or `usb-dtr`) `true` keys it (1C 00 reads 01) and `false`
  lets go (checked 23 Nov 2026).
- **Only while used:** the speaker stream (and so a shared KiwiSDR behind the radio) is held only
  while a program has the card's capture side open, and stops 5 s after.

**The sound card is snd-aloop**, loaded on the workstation on 22 Nov 2026 and at every boot by
`/etc/modules-load.d/icom-emu-aloop.conf`, with `/etc/modprobe.d/icom-emu-aloop.conf`:
`options snd-aloop id=IC7300 pcm_substreams=1`. Elsewhere: those two files, then
`sudo modprobe snd-aloop`. Chosen over a user PipeWire session (workstation runs neither PipeWire nor
Pulse, and a session daemon would want packages and could take the real sound cards that
other programs open directly) and over a pure userspace ALSA route (alsa-lib has no plugin
that loops one program's playback into another's capture without a server). It is one kernel
module and no daemon; nothing opens it but programs pointed at it. One usb_link per card: a
second refuses to start.

**DTR/RTS (USB SEND, USB Keying):** not available to programs. A Linux pseudo-terminal has no
modem lines at all: TIOCMGET/TIOCMBIS on it fail with ENOTTY (checked), so "PTT Method:
DTR/RTS" errors in hamlib. Offering them would take a CUSE character device implementing a
tty's ioctls, feeding the machine's `usb-rts`/`usb-dtr` (USSENI/USKI, P6_4/P6_5), which the
firmware already reads.

**The codec's level:** the capture doesn't follow the AF knob, which matches the one real-radio
observation there is (zarthur's captures show the DSP's receive stream non-zero at AF minimum).
It doesn't follow the squelch either, but that is the emulator's choice, not a measurement:
nobody has varied squelch on a radio, and notes/dsp-protocol.md lists it as open. ACC/USB AF
Output Level isn't followed yet (50 % is taken as unity), and the card is silent while
transmitting; what the real codec carries then is unknown.

**Checked on SCIF1** (23 Nov 2026, workstation, `--icount off`, the 1 kHz test tone, beside Brian's
panel through `webpanel.py --usb-port P --usb-stand-in DIR`, which leave his port name and the
IC7300 card alone): 20 fresh `rigctl -m 3073 f m` connects read 14100000 USB on the first
command, 20 of 20, unlinked, unlinked with Echo Back ON, and linked; 20 of 20 straight at the
CI-V hub too, and a rigctld on the port answered 60 of 60. `usb_link_check.py --stand-in DIR
--slots 0 --tx` passed (CAT, PTT, FT8 out at 34 W and decoded back, nothing with DATA MOD ACC);
receive was not re-run (it needs a live KiwiSDR).

**Checked** (22 Nov 2026, workstation, live 20 m FT8 through KiwiSDR M9PSY): `usb_link_check.py
--panel URL --slots 2 --tx` tunes 14.074 USB-D with rigctl through the port, decodes the card's
capture with jt9 -8 (82 to 94 decodes in two periods), transmits an ft8sim message under CAT
PTT and decodes it back off GET /txaudio.pcm (Po 32 W at -10 dBFS), and checks that with DATA
MOD = ACC nothing reaches the transmitter. `usb_link_test.py` covers the port's rules without
QEMU. WSJT-X 2.7 itself ran against it under Xvfb: rig "Icom IC-7300" on the port, PTT CAT,
audio `plughw:CARD=IC7300,DEV=1`, decoding live, Tune keying the emulator to 96 W.

**WSJT-X on the workstation:** `wsjtx --rig-name=emu` (a separate settings file) on any X display (VNC,
or `Xvfb :77 &` then `DISPLAY=:77`), then Settings > Radio: Icom IC-7300, serial port as above,
PTT CAT; Audio: `plughw:CARD=IC7300,DEV=1` both ways. The port takes one program at a time, as
a serial port does: to share it, put `rigctld -m 3073 -r /run/user/1000/icom-emu/ic7300-cat
-T 127.0.0.1 -t 4574` on it and point programs at Hamlib NET rigctl, 127.0.0.1:4574.
Point rigctld at this port rather than at the CI-V hub: the port is the radio's own USB CI-V,
with no other station's frames, while the hub is the [REMOTE] bus, where everything else on it
(rf_bridge.py's polls, other clients) is heard too.

**From a Mac:** CAT over that rigctld (WSJT-X: Rig "Hamlib NET rigctl", 127.0.0.1:4574).
Audio needs a virtual device on the Mac, such as BlackHole 2ch, and two pipes:
`curl -sN http://127.0.0.1:8799/audio.pcm | sox -t raw -r 48000 -e signed -b 16 -c 1 - -t
coreaudio "BlackHole 2ch"` for receive, and the reverse (`sox -t coreaudio "BlackHole 2ch" -t raw
-r 48000 -e signed -b 16 -c 1 - | curl -sX POST -T - http://127.0.0.1:8799/mic.pcm`) for transmit.
That transmit pipe goes straight to the mic input, so it skips the MOD-input rule and holds the
panel's microphone while it runs. Not built or tried here.

## Homebrew apps in the web panel

jeskko's SDK (`sdk/README.md`) adds a **Homebrew Apps** row to MENU > SET > SD Card and runs
C apps from `\homebrew\` on the card. To get a radio that has it, from the repo root:

```
emu/.venv/bin/python3 machines/ic7300/tools/homebrew_setup.py
emu/.venv/bin/python3 machines/ic7300/tools/webpanel.py \
    --flash machines/ic7300/flash-homebrew.bin --sd machines/ic7300/sdcard-homebrew.img
```

`homebrew_setup.py` builds the loader firmware into `flash-homebrew.bin` and a 128 MB card,
`sdcard-homebrew.img`, holding every example: ABOUT, CUBE, HELLO, MINES and SSTV (both
gitignored). It needs `arm-none-eabi-gcc` and mtools. Re-running it rebuilds both, which also
resets a card the firmware has written its folders to; a panel that is running keeps the old
files until it restarts.

The taps, on the 480×272 screen (the panel's coordinates):

| Step | Press or tap |
|---|---|
| Menu | the **MENU** key |
| SET | (430, 180) |
| SET page 2/2 | the ▼ button, (448, 170) |
| SD Card | second row, (150, 117) |
| SD Card page 3/3 | ▼ twice, (448, 170) |
| Homebrew Apps | first row, (150, 55) |
| An app | its row: y = 55, 117, 180, 240 on page 1 (ABOUT, CUBE, HELLO, MINES); ▼ for page 2 (SSTV) |

In the apps: a tap on the cube toggles wireframe and filled, and its ✕ (top right) quits;
Minesweeper digs on a tap and flags on a hold (about half a second of radio time), NEW starts
again, ✕ or the EXIT key quits; the dialogs (HELLO, ABOUT) close with OK. EXIT backs out of the
picker. Screenshots of every step from a run through the panel's HTTP API (`POST /touch`,
`/release`, `/press`) are in `shots/homebrew/` on the workstation.

`-icount`: the panel's default `shift=1` ran everything except SSTV on 21 Nov 2026, including
a second boot with a card the firmware had already filled (the "heavy mount" reported to stall
under `-icount` in September; it no longer reproduces, see the SD entry in "Status").

**SSTV** needs `--icount shift=1,sleep=off`. Under plain `shift=1` the virtual clock follows
the host's while the guest idles, and on a busy host (load 40-90 on the workstation) the 250 µs audio
tick then misses blocks: 11 615 samples per emulated second instead of 12 000, thousands of
GAPS, and in four minutes the receiver never locked. `--icount off` is worse (see "Status"). With `sleep=off`
the virtual clock advances only by instructions (idle time is skipped), and `sdk/examples/sstv-rx/test_emu.py --icount
shift=1,sleep=off` passes with no lost blocks (PSNR 34.4 dB against the host decoder). The
fake DSP plays a stimulus file when the panel starts with it in the environment;
`gen_samples.py --only sstv` writes a Scottie 2 test card to `scratch/samples/SSTV.test.au`:

```
RZA1H_AF_TONE=none RZA1H_AF_FILE=$PWD/scratch/samples/SSTV.test.au,loop \
    emu/.venv/bin/python3 machines/ic7300/tools/webpanel.py --icount shift=1,sleep=off \
    --flash machines/ic7300/flash-homebrew.bin --sd machines/ic7300/sdcard-homebrew.img
```

Start SSTV from page 2 of the picker. It shows LISTENING until the looped file's next VIS
header, then RECEIVING, SCOTTIE 2, and draws the 256 lines in about four minutes of wall time
on the workstation. The same settings suit the other apps too, but the radio's clock (and Minesweeper's
timer) then runs at whatever pace the guest manages rather than wall time.

## Extension roadmap

**Done** (full derivation for all of this in README-history.md): the GDB scripting reliability
gap (`gdbrsp.py`); finding what really arms `body.bin`'s tick source (OSTM0); porting every
peripheral above from the Unicorn/Python prototypes to real C QEMU devices; SCIF UART TX+RX with
the front-panel and DSP virtual responders; reaching a stable idle steady state on both power-on
branches; OpenVG rendering (the main screen fully draws); the fake FPGA (band scope) and fake DSP
(command + audio link); the front panel driven live from a desktop window; and the 2026-09-24
system-tick fix that took boot from 97 s to 8 s wall.

**Open:**
1. **Phase 0 on real hardware** — the firmware's own SD updater installs and boots a modified
   image in the emulator (see Status); the `-icount` stall on heavy SD mounts is still open.
2. The CI-V `27 00` scope-waveform output and fixed-mode (VFO-offset) scope behaviour are not yet
   checked against the fake FPGA.
3. **SD card drops out during Save + Load Setting.** The firmware shows "SD Card was removed.".
   Afterwards directory listing fails (the homebrew picker shows no apps), Voice TX REC reports
   "not formatted in FAT/FAT32", and SD Card Info won't open. Save alone was fine in an
   interactive run. Found 2026-09-25 by `ram_marker_sweep.py`, which runs save/load last because
   of it. Not investigated. Not reproduced 2026-11-22 from the front panel (`--icount off`, a
   blank card): Save Setting wrote `IC-7300/Setting/Set20261122_01.dat` (8224 bytes), Load
   Setting > ALL said "COMPLETED! Restart the IC-7300.", and after a restart the loaded setting
   (Display Type B) was back.
4. **A one-off hang after a CI-V band change** (`05` to 7.1 MHz) with `--icount off`: the
   waterfall kept scrolling, but CI-V and the UI stopped. Not reproduced in 16 further band-change
   rounds, with or without the sweep's RAM markers. Not investigated.
5. The DX_FMT decoders and recorder playback to the speaker (DR_AF ring A) are unexercised.
   Voice-memory transmit (DR_AF ring B) works since 2026-11-23: CI-V `28 00 01` keys the radio
   and plays `IC-7300\VoiceTx\voicetx1.wav` (8 kHz 16-bit mono) to the transmitter, heard on
   txaudio. It needed the two DR_AF words swapped in `dsp.c` (the bring-up's one priming write
   to SSIFTDR shifts the DMA's words by a slot; the comment there says why).
6. **Exact timing used to cost real time; since 2026-11-23 it doesn't.** Three clocks,
   easily confused (earlier notes, this one included, treated the first two as one):
   - the **MTU2 ch3 compare ISR** (`0x20005b98`, GIC 154) runs every 250 µs, 4000/s
     (`TGRA_3 += 8000` at 32 MHz);
   - the **UI tick**, the byte counters from `0x203fc60f` (key holds, `0x203fc610`), counts
     250/s, every 4 ms. The ISR divides by 16: it bumps a byte at `0x20390000` and calls
     `0x20062d74` on every second interrupt (2000/s); that function bumps its own byte at
     `0x203903b8` and goes on to its 1000/s, 500/s and 250/s stages only while bits 0, 1 and 2
     of it are clear, the last one being `0x200631ec`, which increments the UI counters
     (1.42 disassembly, 22 Nov 2026);
   - the **RTOS tick**, OSTM0 at 1 kHz (`g_rtos_tick_count`, `notes/kernel-rtos.md`).

   So M.SCOPE's hold threshold of 125 UI ticks is 0.5 s, against the manual's "Hold down
   M.SCOPE for 1 second" (Basic Manual, spectrum scope): **an open discrepancy**. The firmware
   really does queue 125 (`0x7d`; read live from the hold record, and the same constant sits at
   some 28 other `0x2002fd44` call sites in 1.42), not 250, so either the manual rounds up or Icom's "1 second" is loose; nobody has timed a
   real radio. A touch held for 250 ticks is the manual's "touch for 1 second" (see
   `notes/ui-menu.md`). When the ISR runs more than 250 µs late, its rearm lands behind TCNT and
   the next match waits for the 16-bit wrap, 2 ms on, so the tick runs slow. Measured
   2026-11-22 (`tick/guest s` from OSTM0's counter, guest/wall from the same counter; workstation at
   load 65-100, "second host" an idle 48-core host):

   | mode | tick per guest s | guest s per wall s | 0.5 s guest-timed hold | notes |
   |---|---|---|---|---|
   | `--icount off` | 10-54 workstation, 36 second host | 1.0 | 0/3 | real-time audio, no gaps |
   | `shift=1` (sleep on) | 43-92 workstation, 249 second host | 0.2-0.5 workstation, 0.2-0.26 second host | 0-1/3 workstation, 3/3 second host | audio gaps (13-23 over 100 ms in 6 s) |
   | `shift=1..4,sleep=off` | 249-251 everywhere | 0.1-0.2 workstation, 0.25-0.35 second host | 3/3 | exact, but slow motion |
   | `shift=auto` | - | - | - | no main screen in 300 s, either host |

   Without `-icount`, virtual time is the host's, and a vCPU that is late or not running (TCG
   speed, a loaded host's run queue) is time the firmware loses. With `-icount` and the default
   `sleep=on`, an idle vCPU's clock warps forward by however much *real* time passed
   (`icount_warp_rt` doesn't clamp to the next deadline), so on a loaded host the same lateness
   comes back. `sleep=off` jumps exactly to each deadline, which is why its ticks are exact. What
   stops it keeping up is cost: an exact timeline takes 3.0-4.9 host CPU seconds per guest second
   (main screen 3.0-3.7, mini scope 4.2-4.9), nearly independent of `shift`, so it is per-event
   overhead (timer and interrupt hand-offs, TB lookups), not instruction count. Real time needs
   that to come down about 4x; a quiet host only buys the difference between 0.1 and 0.3.
   The table and the cost figures above are from before the speed patches. Those (`qemu/setup.sh`,
   093c505..f1a18a5: a larger TLB and jump cache, cheaper GIC and CPSR paths, TBs chained across
   pages) brought that cost down by more than the needed 4x. Measured 2026-11-24 on the workstation at load
   6 (`tools/speed_bench.py`, `shift=1,sleep=off`, unpaced, idle main screen): IC-7300 0.35-0.39
   CPU-s per guest s, 2.6-2.8x real time; IC-705 0.50-0.56, 1.8-2.0x. The IC-9700 with its scope
   and audio running (`ic9700-std`) measured 1.15x on the build host. Under `sleep=off` the clock also
   races ahead while the firmware waits for PWRK at power-off, so a boot reads as hundreds of
   guest seconds; that is idle time skipped, not work.
   `qemu/patches/icount-align-nosleep.patch` is now applied by default, so
   `--icount shift=1,sleep=off,align=on` is exact *and* paced to real time, and it is what the
   live panel uses. `--icount off` remains for a host too loaded to keep up; for scripts that
   depend on the firmware's timing and want to finish fast, drop `align=on`.
7. **MY CALL (and other text fields) couldn't be typed into; fixed 2026-11-22 (ec3e4bb).** The
   keyboard's insert (`0x2001b1d0`) only shifts the text right into a trailing space, and MY CALL was
   all 0x00 in the first factory image. That image came from what `capture_factory_eeprom.py` called
   an All Reset but was really a Partial Reset (request 5): the tool had the request values swapped,
   and Partial Reset leaves reset item 0x71 (MY CALL) and 0x8f-0xf6 alone. The fix ran a second
   reset, request 3, believed to be Partial and really the All Reset, which writes them (MY CALL
   becomes ten spaces); the factory image, both `riic2_eeprom*.img` and `regress_boot.sh`'s EXPECTED
   were regenerated together. The labels were corrected on 2026-12-27 (`notes/diode-matrix.md`) and
   the tool now runs one All Reset, which gives the same file as the old two-reset order. The
   image committed then predated the diode-matrix model and held region-0 (Japan's) defaults; it was
   recaptured on the default EUR board on 2026-12-27 (approved by Brian), see the tool's docstring.
