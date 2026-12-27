# USB: the IC-9700 as ham software sees it

A real IC-9700's USB socket is a hub with a CP2102N (two serial ports: USB (A) is CI-V, USB (B)
is DATA/GPS) and a PCM2901 sound card (IC1531: the receivers out, modulation in). WSJT-X,
fldigi, hamlib and satellite programs are set up against that pair. `panel.py serve --usb`
(23 Nov 2026) makes the same pair on the host, using the IC-7300's tools
(`machines/ic7300/tools/usb_link.py --radio ic9700`, `civ_hub.py`; their README section "USB: the
radio as ham software sees it" is the background, and everything said there about the serial
port holds here too).

```
panel.py serve --usb --usb-stand-in DIR ...      # today: no IC9700 sound card yet (below)
panel.py serve --usb ...                         # once the card exists
```

- **Serial port:** `$XDG_RUNTIME_DIR/icom-emu/ic9700-cat` (`/run/user/1000/...` on the workstation), a
  pseudo-terminal joined to the radio's USB (A) CI-V (SCIF0, bring-up gate 26) through a hub.
  Hamlib's IC-9700 is model 3081: `rigctl -m 3081 -r /run/user/1000/icom-emu/ic9700-cat f`.
  Any baud rate. It carries what the real port does with CI-V USB Port at its default (Unlink
  from [REMOTE]) and USB Echo Back OFF: the radio's answers to the program and its transceive
  broadcasts.
- **Sharing CI-V:** the hub listens on `--usb-civ-tcp` (default 127.0.0.1:50097) and takes any
  number of clients (`rigctl -m 3081 -r 127.0.0.1:50097 f` works directly). For programs that
  speak rigctld: `rigctld -m 3081 -r /run/user/1000/icom-emu/ic9700-cat -t 4597` and point them
  at Hamlib NET rigctl, 127.0.0.1:4597.
- **Sound card:** card `IC9700` (snd-aloop), **`plughw:CARD=IC9700,DEV=1`** both ways, as for
  the IC-7300. Its capture side is **stereo: MAIN left, SUB right**, as the real radio's codec
  carries them; pick the channel in the program (WSJT-X: Settings > Audio > Input, Left for
  MAIN, Right for SUB). Its playback side is the modulation input, mono.
- **MOD Input:** played audio reaches the transmitter only while the radio transmits and SET >
  Connectors > MOD Input selects USB for the current mode: DATA OFF MOD (CI-V `1A 05 0115`)
  in a plain mode, DATA MOD (`1A 05 0116`) in USB-D, FM-D and the other data modes. Values: 0
  MIC, 1 ACC, 2 MIC,ACC, 3 USB, 4 MIC,USB, 5 LAN. The defaults are MIC,ACC and ACC, as on a
  real radio, so set DATA MOD to USB once, as you would on one. usb_link.py asks the radio at
  the start of each burst and logs what it decided.
- **Keying:** CAT (CI-V `1C 00`). DTR/RTS are not available, for the reason the IC-7300's
  README gives (a pty has no modem lines).
- **Satellite mode:** hamlib's `U SATMODE 1|0` and setting MAIN and SUB (`V Main F ...`,
  `V Sub F ...`) work. Reading a frequency in satellite mode fails in hamlib 4.6.2 ("Command
  rejected"): it asks with `25 00`, which the firmware refuses (FA) while satellite mode is on,
  as the real radio does; `03` after selecting the band answers. That is hamlib's to fix.

## How it is built

- **Audio** is the audio peer's (`hw/ic9700_audio.c`), because on the real board the codec
  is the FPGA's, not the CPU's: UAFA/UAFB come from a D/A on the FPGA side and UMOD goes to
  the modulation multiplexer (service manual nets). Two QEMU chardevs (`-chardev
  socket,id=X,... -global ic9700-audio.usb-af=X`, likewise `usb-mod`; `panel.py --usb-audio`
  makes both as RUN/usb-af.sock and RUN/usb-mod.sock) carry s16le at 48 kHz: usb-af the
  MAIN/SUB pair the radio gets on SSIF1 (stereo), usb-mod the modulation (mono). The
  modulation is added to the transmit audio (tx-file) only while the radio transmits, which
  the SCIF3 unit reports (main writes `05 01 01` to it at key-down, `05 00 00` at key-up).
- **USB L/R:** MAIN left and SUB right is how the real radio's USB audio is used by satellite
  and WSJT-X operators; the two manuals here do not state it, but they give USB no MAIN/SUB
  choice where ACC has one (a stereo codec carrying both explains that), and the service
  manual's UAFA/UAFB naming fits. [inferred, strong]
- **MOD Input** is checked on the host over CI-V, as for the IC-7300, because the radio
  switches its multiplexer with UMODS, a shift-register output (IC2801 Q5, on the
  MCK/MDAT/MSTB bus that the port-10 waveform of gate 6 drives) which the machine does not
  decode yet. Decoding it would put the rule inside the radio, where it belongs.
- **Not like the real codec:** USB AF Output Level, USB AF SQL and USB MOD Level are not
  applied (full level, squelch open, unity), and MAIN's audio is not muted while transmitting.
  The receive audio is whatever the peer is fed (main-tone/main-file, sub-tone/sub-file): the
  9700 machine has no receiver model yet.

## Speed: why the sound card needs a faster emulator

A sound card runs on the wall clock and the emulator on its own. The IC-9700 emulator runs at
0.22 of real time on an idle workstation (gate 20) and 0.14 with the workstation loaded (measured 23 Nov, load
average 42): a second of radio audio takes five to seven seconds to come out. Through a sound
card that is mostly underruns, and WSJT-X cannot decode it or transmit through it in time.
`-icount off` keeps the emulated clock at the host's. CI-V used to stop there, because the
firmware crashed on a loaded host. Since 23 Nov the machine holds the clock back while QEMU
is descheduled (bring-up.md gate 29), and on a host with a core to spare `usb_check.py` passes
in real time. It is still not crash-proof when the host starves the emulator. The check
itself uses the stand-in, which works at any speed:

**`--usb-stand-in DIR`** puts two named pipes where the card would be: `DIR/capture` (read it:
s16le stereo 48 kHz, L MAIN, R SUB) and `DIR/playback` (write it: s16le mono 48 kHz). Pipes have
no clock, so audio moves at the emulator's pace: a reader gets 15 s of the radio's audio in
15 s of *emulated* time, and a writer is held back until the radio has taken its samples.

## The card: one more snd-aloop card (not loaded yet)

The IC7300 card is the IC-7300 emulator's and must not be taken over; the 9700 needs its own.
snd-aloop makes several cards from one module, so `/etc/modprobe.d/icom-emu-aloop.conf`
becomes

```
options snd-aloop enable=1,1 id=IC7300,IC9700 pcm_substreams=1,1
```

(`index=3,4` as well if the card numbers should not move; programs use the names). The module
has to be reloaded for it, which takes the IC7300 card away from whatever has it open, so it
is done together with the IC-7300 session: stop its usb_link and programs, `sudo modprobe -r
snd-aloop && sudo modprobe snd-aloop`, check `/proc/asound/cards` lists both, start them again.

## WSJT-X with the IC-9700

`wsjtx --rig-name=emu9700` (its own settings file) on any X display, then:

- Settings > Radio: Rig **Icom IC-9700**, Serial Port `/run/user/1000/icom-emu/ic9700-cat`
  (or Rig "Hamlib NET rigctl", 127.0.0.1:4597, with rigctld as above), Baud any, PTT Method
  **CAT**, Mode **Data/Pkt** (so WSJT-X selects USB-D), Split Operation None or Rig.
- Settings > Audio: Input **`plughw:CARD=IC9700,DEV=1`**, channel **Left** for MAIN (Right for
  SUB); Output the same device, Mono.
- On the radio, once: DATA MOD = USB (MENU > SET > Connectors > MOD Input, or CI-V
  `1A 05 0116 03`).
- 2 m FT8 is 144.174 MHz.

Until the emulator keeps real time (above), WSJT-X will key the radio and tune it, but its
decodes and its transmitted audio will not survive the clock difference.

## Checked (23 Nov 2026, workstation, stand-in pipes)

`usb_check.py --panel RUN/ctl.sock --stand-in DIR` with `panel.py serve --usb --usb-stand-in
DIR`, all through the serial port and the pipes:

- CAT (hamlib 4.6.2, IC-9700 model 3081): MAIN to 144.174 MHz USB-D and SUB to 435.100 MHz
  FM, both read back (and on the LCD); split on and off; satellite mode on and off; PTT reads
  as receive. rigctld on the port served three rigctl clients at once, and set a frequency;
  rigctl on the hub's TCP port worked beside them.
- Receive: ft8sim "CQ G4ABC IO91" fed into MAIN (main-file) and "CQ DL1XYZ JO62" into SUB
  (sub-file), 15.5 s read from the capture pipe and decoded with jt9 -8: the left channel
  decodes MAIN's message only, the right SUB's only.
- Transmit: DATA MOD set to USB over the port, PTT on over CAT (the radio reports transmit),
  ft8sim "CQ K1ABC FN42" at -10 dBFS written to the playback pipe: the radio's TX audio
  (tx-file) decodes as `CQ K1ABC FN42`.
- Nothing reaches the transmitter with DATA MOD = USB while receiving (TX audio peak 0), nor
  with DATA MOD = ACC under PTT (peak 0; usb_link logged "not sent").
- PASS, about five minutes of wall time for the whole check.

`machines/ic7300/tools/usb_link_test.py` covers the link's rules without QEMU, now including the
IC-9700's MOD Input items, the stand-in pipes both ways and the emulator's sockets.
