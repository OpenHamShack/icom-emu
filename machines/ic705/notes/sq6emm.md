# SQ6EMM's patched IC-705 firmware, and his issue #6 (flat FM data path)

Work of 22 Nov 2026 on branch feature/705-sq6emm. Addresses are 705E140 main-image addresses
(load 0x20005000). SQ6EMM's patch edits the image in place and appends code after it, so every
stock address below holds the same code in his build unless it is listed as patched. No Icom
or SQ6EMM bytes are in this file. His repo clone and the decoded stock and v14 images are in
`private/ic705/sq6emm/`, the flash image in `private/ic705/patched/`, screenshots in
`private/ic705/runs/`.

## What he ships, and how it is packaged

- Source: https://github.com/sq6emm/icom-custom-firmware at `d890902` (20 Nov), **MIT**
  (copyright Dawid SQ6EMM). The 705 release is `patches/705E140_20261119v14.json`; there are
  older 705E patches (v1, v4, v8, v13) and a 705J v14. The SD-card app bundle for the 705 is
  `docs/apps/ICAP-apps-705E-20261119v14.zip` (binaries only: decoders plus closed `ICAP*.BIN`
  runtimes).
- **It is a patch, not a firmware file.** The JSON holds byte edits against the *decoded* stock
  main image (882 edits) and the bootstrap (55 edits), with MD5s for every stage. His
  `icom_patch.py` decodes the official `705E140.dat`, applies the edits, recompresses and
  re-encodes. Same base version (1.40, E). Our run: input `.dat` MD5 `2c9c1d7f…` (ours, from
  Icom), output `70af0dea…`, which the tool reports as byte-identical to his tested build.
- Main image grows from 0x364DDC to 0x37AC00 bytes: new Thumb code and data at
  0x20369DDC–0x2037FC00, plus in-place edits concentrated in the UI tables around
  0x202F0000–0x2030FFFF (menus) and scattered 3–4 byte branch hooks.
- The bootstrap edits install his A/B loader (as on the 9700, see
  internal reverse-engineering notes): the loader copy is longer, and it polls POWER
  before choosing a slot.

`tools/build_flash.py PATCHED.dat OUT.bin` builds a flash image from it unchanged (the whole
decoded body, his bootstrap included); it now names the result "705E140 + SQ6EMM 20261119v14".
The SD-card work built the same image independently (`private/ic705/patched/flash-v14.bin`,
byte-identical to ours) and ran the ICAP apps on it: see notes/sdcard.md, "ICAP apps". This
file adds what that does not cover: the loader's POWER handling, the hardware diff, and
issue #6.

## It boots

The opening screen reads "customized by Dawid SQ6EMM - 20261119v14" over the ICOM logo, the
version shown stays 1.40, and MENU > SET page 4 gains **Transverter** (Active, TRV1–8) and
**Apps** (which needs the SD model; notes/sdcard.md). POWER must be released after power-on
(`qom-set /machine pwrk-pressed false`), for the reason below.

**Behaviour against stock.** The unimplemented-device log of a full v14 boot is identical to
stock's (same registers, same counts), so the patch needs no hardware the model lacks. The
new code has no peripheral addresses of its own; it reaches hardware through stock routines.
The audio it uses comes from two stock rings: the SSIF0-left receive ring 0x204014A2 and the
SSIF3-left ring set at 0x204016E4, read through the stock multi-reader helpers 0x200FF9B8
(space) and 0x200FFA10 (pop for reader N). The SSIF3 pump (0x2010010C region, feeding
0x200FF9CC) is the same one that feeds the RTTY decoder, so that is how his decoders get
audio.

**The slow boot is our POWER key, not his code.** With POWER held, v14 takes about twice as
long as stock to reach the screen, and then boots the other slot. His loader reads PWRK (P8_7, PPR8 bit 7) and, while it is held, polls it for
3 s (300 × 3.84 M cycles through the PMCCNTR delay at 0x20004AEC), then blinks an LED and
waits up to 10 s more for release before it switches slot (the documented "hold POWER while
connecting DC" path). Our machine holds PWRK from power-on (`pwrk-pressed`, default true,
which the stock power-cycle reset needs), so every emulated boot takes the slot-switch path,
and each PMCCNTR read is slow under -icount. Both slots hold the same image, so it still
boots. Releasing PWRK early (`--at "3:qom-set /machine pwrk-pressed false"`) skips the poll;
see "Boot timing" below for the measured difference. A press of realistic length, which the
controls session is adding (`pwrk-hold-ms`), is the right fix and needs nothing 705-SQ6EMM
specific. The slot switch also tries to erase and rewrite the boot-slot marker sector
(0xBF0000 in our layout). The flash image is passed with -kernel and never written back, so
nothing persists between runs; whether the write takes effect within a run was not checked.

## Issue #6: what the request is

sq6emm/icom-custom-firmware#6 (ManoDaSilva, 20 Nov, open, no replies): an FM-D "flat" mode
for 9600 bd G3RUH, M17 and other 4FSK, MMDVM and POCSAG. RX: discriminator audio with no
de-emphasis, no audio high-pass, no 3 kHz low-pass, fixed level, no AGC, 10 Hz–6 kHz. TX:
straight into the modulator, bypassing pre-emphasis, TX filters, mic EQ, compressor and TBW.
Routes: USB audio first, then the SP/MIC jacks; a menu item like the 7100/9700's "data speed".

## Where that processing lives on the IC-705

| Block | Part | Role in the FM audio path |
|---|---|---|
| FPGA | IC521 10CL025 | ADC/DDC to baseband for the DSP (VA7OJ: 12 kHz wide at 36 kHz) |
| IF DSP | IC202 ADSP-21478 (SHARC) | FM demodulation, de-emphasis, AF filters, squelch, AGC; on TX pre-emphasis, filters, compressor, modulation |
| Codec | AK4951 or TLV320AIC3105 (board revision) | on the DSP's DAI pins: speaker/phones and mic |
| USB audio | IC1191 PCM2901E behind the TUSB2046 hub | a self-contained USB codec with **analog** in/out (VINL/R, VOUTL/R), so USB audio crosses the board as analog |
| Main CPU | RZ/A1H | menus, and the DSP's settings as 32-bit command words on RSPI3; receives DSP audio on SSIF0 (DCX_REC), SSIF3 (DCX_FMT) and SSIF5 (DCX_LAN) |

So every requested change to the *signal* is inside the SHARC program. The main CPU's audio
is a copy for its own users (recorder, audio scope, CW/RTTY decoders, SQ6EMM's ICAP decoders,
and DCX_LAN for WLAN audio); the USB, speaker and mic paths never pass through it. The SHARC
program is in the package's "dsp" component (FPGA configuration flash IC553): the record
tagged with version "3.06" at offset 0x40000 matches the identity the boot check requires of
the DSP (bring-up gate 16). That attribution is inferred from the version tags, not
disassembled.

## What the main CPU tells the DSP about FM (measured in the emulator)

Words captured with `RZA1H_DEBUG=dspfpga` while changing settings by touch on stock. His v14
patch has no edits in 0x20118000–0x2011C000 (the DSP link and the word composer) or in the
audio pumps at 0x200FF000–0x20101000, and sends the same words (checked for the mode rows). The command protocol is the IC-7300's (notes/dsp-protocol.md):

| Change | Words sent |
|---|---|
| mode to LSB / AM | `22010113` / `220a0a13` plus filter words |
| mode to FM (FIL1) | `21000027`, `220c0c13`, `2300ff00`, `020001a6`, `01845651`→`01845650` |
| FM FIL2 (10 kHz) / FIL3 (7 kHz) / FIL1 (15 kHz) | `2100001d` + `220b0b13` / `21000017` / `21000027` + `220c0c13` |
| **FM ↔ FM-D (DATA on/off)** | **nothing** |
| DATA MOD (MIC, USB, MIC+USB, WLAN), AF SQL on/off | nothing |
| USB AF/IF Output Select AF → IF | `01845e50` → `01847e50` (opcode 0x01 bit 13) |
| any touch with beep on | `44640000`, `44000000` (opcode 0x44, the beep) |

- Opcode 0x22 byte 2/1 is the demodulator: 0x00 USB, 0x01 LSB, 0x0A AM, **0x0B FM narrow
  (FIL2/FIL3), 0x0C FM wide (FIL1)**, the same codes as the IC-7300. The low six bits (0x13
  here) are three 2-bit fields from radio state +0x34..+0x36.
- Opcode 0x21 byte 0 is the FM filter preset: 0x27 / 0x1D / 0x17 for 15 / 10 / 7 kHz.
- The composer is 0x20119CC8 (slot table initialised at 0x2011AF08: 0x11, 0x13, 0x20, 0x22,
  0x24, 0x25, 0x27, 0x41… in order). It looks the mode code up in 16-byte records at
  [0x20119B2C] (bytes 8 and 9, via 0x20119BBC). A flag at state +0x26 bumps a table index
  only for mode classes 0–2; it may be the DATA flag (unconfirmed), and either way FM is not
  one of them. The measurement settles it: **in receive, the DSP cannot tell FM-D from
  FM.** DATA only matters on transmit (the MOD source).
- The receive ring is a straight copy. `tools/audio_path_probe.py` plays tones at 0.25 FS on
  the stand-in DCX_REC, waits in emulated time, and reads 0x204014A2 with the VM stopped. A
  per-block sine fit at the injected frequency gives amplitude 8192 (0.25 × 32768) with zero
  residual at 300 Hz, 1 kHz, 3 kHz and 6 kHz, the same in SSB, FM and FM-D; silence reads 0.
  The ring is the top 16 bits of the 24-bit DCX_REC words, untouched. The CPU sends nothing on
  any SSIF while receiving (`tx-peak` 0 throughout). v14 gives identical results, and sends
  the same words for SSB, FM and FM-D (none for FM-D). A tap occasionally misses, so check
  each run's "DSP words" line and `mode-*.png`.

Not measured: transmit. P4_13 is EKEY, the external antenna tuner's Key line, not the [KEY] jack (the mic PTT turned out to be P5_5; see bring-up.md "Transmit"), and 0x2010BA2C (P1_6 counted to 10, P4_13 to 150)
is the tuner keying state machine, with 0x2010B3DC its power-on check. Lowering P1_6 and
P4_13 together did not key the emulated radio, so the TX words for FM vs FM-D are still unknown.

## What would fix it

1. **The real fix is a SHARC patch.** In FM-D (or behind a new flag), take the discriminator
   output before de-emphasis and the AF high-pass/low-pass, at a fixed gain, and send it to the
   codec output that feeds the PCM2901E (and DCX_LAN for WLAN). On TX, feed the USB/MIC input
   to the modulator past pre-emphasis, the TX filters and the compressor. Nobody has SHARC
   tooling in this project yet; the first step would be disassembling the "3.06" record
   (ADSP-2147x, 48-bit instructions) and finding the de-emphasis (a one-pole low-pass near a
   750 µs time constant) and the AF filter biquads. The emulator cannot test it, because it
   does not run the SHARC.
2. **The ARM side is small once the DSP has a switch:** a menu item (SQ6EMM already adds menus,
   e.g. Transverter) and one bit in an existing word, as USB "IF" output is bit 13 of opcode
   0x01, or a new opcode. The emulator can verify that part: the word appears in the
   dspfpga log.
3. **A cheap probe for someone with a radio:** the IC-9700's SHARC has a real 9600 bps path.
   If the 705's DSP program shares that code, the 9700's "data speed 9600" word may already
   work on a 705. The 9700 emulator can show which word the 9700 sends when that setting
   changes; trying it on a 705 is for SQ6EMM or the issue's author, not for us.
4. **What exists today:** USB Output Select = IF (bit 13 of 0x01) already bypasses all AF
   processing and gives the 12 kHz IF to USB, which is what decodfm uses. RX only, limited by
   the 12 kHz IF bandwidth, and by the PCM2901E's analog coupling, which rules out DC response
   on the USB route anyway.

## Boot timing

Measured in emulated time (the `vt=` stamp of `RZA1H_DEBUG=dspfpga` lines), so host load does
not matter. Three boots side by side, 280 host seconds each, under the old `-icount shift=1`
(feature/705-soc has since moved headless runs to shift=3):

| Image, POWER | First DSP word (`02000030`) | Last boot-time word (`01845e50`) | Emulated time reached |
|---|---|---|---|
| stock, held throughout | 2.54 s | 16.5 s | 43.6 s |
| v14, held throughout | 7.57 s | not reached | 9.6 s |
| v14, released at host 3 s | 2.72 s | 13.6 s | 45.9 s |

With POWER held, his loader's polling makes emulated time crawl (each PMCCNTR read is costly
under -icount), so the same host time buys a fifth of the progress. Released early, v14 boots
as fast as stock (its splash screens still run to about 35 s). `audio_path_probe.py` releases
POWER after 1 s of guest time; for other runs use
`probe_boot.py --at "3:qom-set /machine pwrk-pressed false"`.

## Cross-check on the IC-9700 (22 Nov 2026, the 9700 Emulator session)

The 9700 behaves the same way. Switching FM to FM-D sends nothing to the signal path, in
either direction: no FPGA register writes, nothing on the SCIF3 unit, the port-10 serial
bus or the sub CPU. Keying TX gives identical traffic in FM and FM-D. The method does see
real changes: USB to FM rewrites FPGA register 0x04000738 and the port-10 word. The 9700
has no 9600 bps packet setting; its "9600" strings are the CI-V, GPS, RTTY and DV baud
rates. So FM-D changes only main-CPU state, probably which input feeds the modulator
(DATA MOD = MIC/ACC), and no stock command makes the DSP/FPGA path flatter on either radio.
A flat FM data path needs the DSP's own firmware changed. (9700 evidence:
internal reverse-engineering notes)
