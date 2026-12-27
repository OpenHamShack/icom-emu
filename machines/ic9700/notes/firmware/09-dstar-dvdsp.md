# 09 - D-STAR, DV-DSP link, terminal/access-point gateway, GPS and D-PRS (main CPU, E1.50 and v14)

Static analysis of the main-CPU image (E1.50, base 0x20005000, ARM) with an annotated objdump
listing and small xref helpers (scratch/fwstudy/09-dstar-dvdsp/). No emulator runs were needed for
this pass. Tags: **[C]** read in code, **[I]** inferred, **[U]** unknown. Builds on bring-up.md
gates 7, 13, 14 and 25, dsp-fpga-images.md, and the earlier dvdsp agent's notes; where this pass
corrects them, it says so. Machine-readable list: `private/ic9700/re/09-dstar-dvdsp.json`
(1135 functions, 56 data items after verification).

## 1. Overview

D-STAR on the IC-9700 is split three ways:

- **The DV DSP** (TI C5517, RSPI0) does everything at the bit level: GMSK modem, AMBE vocoder,
  header FEC/CRC, slow-data scrambling. The main CPU never handles GMSK or AMBE. It talks to the DSP
  in small framed messages: settings, headers and 14-byte DV frames [C].
- **The DV application** on the main CPU, 0x20208000-0x2022c930: per-band RX/TX state machines, call
  signs (UR/R1/R2/MY), DR and repeater-list selection, RX history, DV data and GPS serial I/O, NMEA
  parsing, D-PRS encode and decode, and the terminal/access-point gateway [C for the structure,
  per-function roles mostly I].
- **Network-side D-STAR** at 0x2023xxxx-0x20248000: the internal DV gateway (G2 "DSVT" UDP packets,
  hole-punch server) and DV Repeater Monitor (`GET /repeater.json`). Only located here; the network
  agent owns the sockets (cross-ref) [C for location].

The whole DV application runs from one tick, `dv_task_tick` 0x2020b12c (called from 0x20101d14),
plus `dvgw_tick` 0x2021dc08 from the main loop at 0x200b8e78 [C].

**v14:** every byte from 0x2017ac78 to 0x202f0208 is identical in E1.50 and v14. That covers all of
the DV application, the DSP driver, GPS, D-PRS and the internal gateway. So is the CSV/RX-log code
at 0x2002c800-0x20041a00. SQ6EMM's patch sites near this subsystem are the main-loop calls at
0x200b8e70 (`bl 0x20031610` replaced by v14 code, the call just before `dvgw_tick`) and 0x200b8f5c,
0x20087d00 (menu code), 0x200d569c, and 0x200261b8 (`trv_tx_power_cap`, a tail branch in the per-band
power getter 0x2002617c; its helper 0x20026130 returns 0 when the band is in access-point mode, so
this is the v14 site whose code touches DV gateway state most closely). None of them alters D-STAR
behaviour [C: byte diff; those sites belong to 13-v14-icap]. The DV-DSP image is passed through untouched by SQ6EMM's tool (CUSTOM-FW.md).

## 2. Call graph of the main paths

```
main loop 0x200b8c74
 ├─ 0x200b8e78 dvgw_tick 0x2021dc08
 │    ├─ dvgw_mode_task 0x2021d3d8 / 0x2021d62c / 0x2021d7ec
 │    ├─ (gw mode != 0 or 0x200260d0) dvgw_rx_ring_drain 0x2021d208 → dvgw_rx_byte 0x2021d068
 │    │        └─ dvgw_rx_dispatch 0x2021cfd8 → dvgw_cmd_{0200,0202,0224,0307,1016,1022,2914,2920}
 │    └─ dvgw_tx_pump 0x2021d278 → dvgw_tx_* → dvgw_send 0x2021be50 → SCIF5 | internal GW 0x2023c760
 ├─ dvgw_link_timeout_check 0x2021ca14, dvgw_link_supervise 0x2021ca94, 0x2021e064, dvgw_holepunch_timer 0x2021cb50
 └─ ...
0x20101d14 → dv_task_tick 0x2020b12c
 ├─ 0x2020fd2c   settings → DSP shadow sync (mode, DSQL/CSQL, DV options)
 ├─ dvdsp_tx_round_robin 0x2020e280 → dvdsp_send_* 0x2020dd64..0x2020e224 → dvdsp_tx_kick 0x2020dcac → dvdsp_tx_start_dma 0x2020c550
 ├─ dvdsp_rx_event_consume 0x2020e45c   (raw slots → dvrx_state, events 0x204113cc)
 ├─ per band b=0,1: dv_rx_band_process 0x20209234, 0x20209810, 0x20209d80, dv_rx_band_end_check 0x20209730,
 │                  0x2020a678, dv_tx_band_process 0x2020a09c, 0x2020a6ac, 0x2020a6e0
 ├─ queue path: dv_rx_queue_process 0x2020ae88, 0x2020ae68, dv_rx_queue_end 0x2020ad0c, 0x2020aabc, 0x2020aa84, 0x2020a5c8, 0x2020a7fc
 ├─ 0x20211a3c   DV serial / GPS input pump → gps_nmea_rx_char 0x2021fae8 → gps_nmea_parse_sentence 0x2021f1b4
 ├─ 0x2021093c, 0x202270a0(0,1,2) D-PRS RX handling, 0x20226470
 ├─ 0x2020ed00, dvdsp_sleep_by_mode 0x2020c878
 └─ tail: 0x2020a79c
power-up 0x20100e30 → dvdsp_powerup_wait 0x202080b0 (2 s, then 03 00 01 and 400 ms)
RSPI0 SPRI0 ISR 0x2020bd40 → DMAC ch13 ISR 0x2020c20c → dvdsp_rx_frame_dispatch 0x2020bf10
SCIF5 TXI 0x20030860 → {5: dvgw_scif5_txi 0x2021dfac | 4: CI-V 0x2001eabc | else: dvdata_scif5_txi 0x202127bc}
SCIF1 TXI (GIC 228) → dvdata_scif1_txi 0x20212728
```

## 3. The DV-DSP link (RSPI0), main side

### 3.1 Transport [C]
- RSPI0 at 0xE800C800, master, 8-bit. Set up by `dvdsp_link_init` 0x2020c67c, which also registers
  SPRI0 (ISR 0x2020bd40) and DMAC ch13 end (0x2020c20c).
- Each exchange is full duplex: ch14 sends 0x20664320 to SPDR while ch13 receives into 0x206643a0.
  `dvdsp_tx_kick` 0x2020dcac copies the frame built at 0x20664254 into the DMA buffer.
- Idle polling: `dvdsp_spi_start_byte_read` 0x2020bd24 writes SPCR=0xE8 and a dummy 0xFF. The SPRI
  ISR reads one byte: 0xFF means idle. A length byte 1..0x2D hands the next L bytes to DMA.
  Polling continues while the DSP's request line (CPLD +0xa bit 1) is high.
- **Frame:** `L, op, payload…, FF`. L counts op..FF. The receive length table is
  `dvdsp_rx_expected_len` 0x2020c110. A bad length or a missing 0xFF sets the resync state
  (0x20664286+0x32) until the next 0xFF.

### 3.2 Main → DSP: what main sends [C]
13 of the DSP's 20 accepted keys are ever sent. The DSP also accepts `04 14/15/16`, `04 C1`,
`07 01`, `08 12` and `A5 17`, but E1.50 main never builds them (no sender exists).

| dirty bit | frame | shadow (0x20664000+) | sender | setters / meaning |
|---|---|---|---|---|
| 0.0 | `03 00 a` | +0x00 | 0x2020e224 | `dvdsp_request_status`(a), status request |
| 0.1 | `08 01` +6 | +0x01..06 | 0x2020e190 | operating bits: +1 b0 DV on (`dvdsp_set_dv_enable` 0x2020cdc4, from the mode change 0x200b94cc/0x2020f7e0), +1 b1-b4/b6/b7, +2 b4 terminal and +4 b7 access point (`dvdsp_set_gateway_mode` 0x2020ce4c), +2 b7, +3 b7, +4 b0-b6, +6 b0 |
| 0.2 | `29 03` +39 | +0x07..0x2d | 0x2020e130 | own TX header: flags 1-3 (+7..9), RPT2 +0x0a, RPT1 +0x12, UR +0x1a, MY+suffix +0x22 (12 B) (setters 0x2020d04c..0x2020d19c). Also written by the gateway's `29 20` in terminal mode |
| 0.3 | `03 05` +1 | +0x2e | 0x2020e0d4 | one byte (0x2020d1ec, no static caller) |
| 0.4 | `09 07` +7 | +0x2f..35 | 0x2020e060 | 7 bytes, only when gw mode != 1 (0x2020d214/0x2020d250) |
| 0.5 | `12 30` +16 | +0x36..45 | 0x2020e000 | six BE halfwords + 2 bytes + 1 halfword (0x2020d2b0..0x2020d420), init `60 00 00 00 2a f8 00 0a 00 50 00 50 00 00 00 01` |
| 0.6 | `0C 31` +10 | +0x46..4f | 0x2020df8c | five BE halfwords (0x2020d450..0x2020d510), init `02 78 00 01 00 03 00 05 00 02` |
| 0.7 | `04 40` +2 | +0x50..51 | 0x2020df30 | two bytes (0x2020d540 from 0x2020fc5c, 0x2020d568 from 0x2020ed30) |
| 1.0 | `10 70` +14 | 0x206642be | 0x2020ded0 | DV frame, queue A (`dvdsp_qa_send_frame` 0x2020d5a0) |
| 1.1 | `02 72` | - | 0x2020de84 | queue room query (`dvdsp_q_request_room` 0x2020d608) |
| 1.2 | `29 74` +39 | +0x52 | 0x2020de24 | header for queue A (0x2020d61c) |
| 1.3 | `29 76` +39 | +0x79 | 0x2020ddc4 | header for queue B (0x2020d644) |
| 1.4 | `10 77` +14 | 0x206642f6 | 0x2020dd64 | DV frame, queue B (0x2020d67c) |

- Round robin `dvdsp_tx_round_robin` 0x2020e280: `03 00` is tried first, outside the table; then a
  13-entry jump table on the step byte 0x204113a0 (entry 0 only resets the step, entries 1-12 are the
  other twelve senders in the order of the table above), one frame per call,
  only while neither a send nor a receive is in progress. Everything except `03 00` waits for
  "ready" (0x204113a1) [C].
- The setters compare before writing, so an unchanged value never dirties the shadow [C].
- **Queue path:** a frame is accepted only when no frame of that queue is awaiting its ack (event
  [1] b0/b4). Main sends no more frames until op 71/78 echoes byte 0 (the sequence) [C].

### 3.3 DSP → main: replies and what main does with them [C]
`dvdsp_rx_frame_dispatch` 0x2020bf10 runs in DMA-ISR context. It sets the flag bits at
0x204113bc/bd; `dvdsp_rx_event_consume` 0x2020e45c then turns them into per-band events at
0x204113cc (4 bytes per band) for the DV app.

| op | L | raw slot | consumed into | events / meaning |
|---|---|---|---|---|
| 00 | 0x16 | 0x2066418a (20 B) | version table 0x204799dc +0x2a/+0x2e (bytes 8-15), +0x32/+0x36 (0-7); +0x3a=1; ready=1 | status / power-up |
| 02 | 4 | halfword 0x204113a8 | 0x206640b4 | DV state byte. Edges: b3 (main RX) → evt[0] b0\|b3, b4 → evt[1] b6 + [2] b1, b1 (sub RX) → evt[4] b0\|b3. Bit 6 of the event byte arms "clear on RX" |
| 04 | 0x2C | 0x2066419e (42 B) | status b6 set: queue header 0x2066410a; else band (b7) header at 0x206640b6 + 42·band | header received. Queue path (b6) and !b4 → evt[band] byte1 b7 + byte2 b0. Band path: evt[band] b1\|b2 is set unless (gw mode 2 and b4); if gw mode 1 and !b4 → also `dvgw_on_rx_header` 0x2021be20 (forward to PC). *(Verifier: earlier text said b1\|b2 only "if gw mode 2 and !b4"; the code sets them in every mode except mode 2 with b4.)* |
| 06 | 4 | 0x204113aa | 0x20664134 + 2·band (band = byte1 b7) | evt b4 [U meaning] |
| 08 | 9 | ring 0x20664200 (12 × 7 B) | 0x20664138 (4 B), 0x2066413c (2 B), flags 0x2066413e (b7, b6 → 0x2041139e/9f) | evt 0x204113b4 b4. Probably slow-data blocks (6 B = two frames of 3 B) [I] |
| 09 | 5 | 0x204113b8 | 0x20664140 + 4·band (band = byte2 b7) | evt b5 [U] |
| 0C | 4 | 0x204113ac | byte1 b6/b7 select band → 0x20664148/49/4a = 1, clear the RX bit in 0x206640b4 | end of reception |
| 41 | 8 | 0x204113c4/c8 | 0x2066414b (6 B) | evt 0x204113b4 b6 [U] |
| 60 | 0x10 | 0x206641c8 (14 B) | 0x206642be (shared with the queue-A TX buffer) | evt[band] b7, band = shadow+4 b6. Taken by `dvdsp_get_rx_frame` 0x2020db74. Forwarded to the PC in terminal mode |
| 71 | 3 | 0x20411399 | copy 0x204113a3 | ack for queue A: evt[1] b1; clears "awaiting" if it equals byte 0 of 0x206642be |
| 73 | 3 | 0x2041139a | copy 0x204113a2 | free slots, evt[1] b2 (`dvdsp_take_room` 0x2020dc20) |
| 75 | 0x2C | 0x206641d6 | 0x206642cc | queue header, evt[1] b3 |
| 78 | 3 | 0x2041139b | copy 0x204113a4 | ack for queue B: evt[1] b5; clears "awaiting" (b4) if it equals byte 0 of 0x206642f6 |

**Correction to gate 25 / the dvdsp notes:** op 41 is stored in the state block (0x204113c4/c8)
and only then copied to 0x2066414b. Op 60 lands in the queue-A buffer 0x206642be, not in a
separate RX buffer [C].

### 3.4 Power-up, sleep, reset [C]
- `dvdsp_powerup_wait` 0x202080b0: polls `dvdsp_is_ready` for up to 2,000,000 µs (constant 0x1E8480)
  while running the round robin, the consumer and 0x20236350. If nothing has arrived, it calls
  `dvdsp_request_status(1)` (0x2020cc8c: shadow+0 = 1, step reset, dirty bit 0.0) and waits up to
  400,000 µs more. The units are µs: the wait helper 0x20005b40 scales by 32,000,000/1,000,000
  against the 32 MHz counter at 0xFCFEC404 [C, verifier].
- `dvdsp_sleep_by_mode` 0x2020c878: when neither band is DV (`dv_any_band_dv` 0x2020ed6c, mode
  nibble 8), the link goes quiet and CPLD +0 bit 3 is set.
- `dvdsp_reset_assert` 0x2020c850 sets CPLD +0 bit 5 and clears ready. It is called from 0x2005bf58
  and the FPGA configuration path 0x20100e20.

### 3.5 Header records [C]
A D-STAR header as held by main is 41 bytes: flag1, flag2, flag3, RPT2 (8), RPT1 (8), UR (8),
MY (8), MY suffix (4), CRC (2). The DSP's copy adds a 42nd status byte (b7 band, b6 queue path,
b4 and b3 tested by 0x2020da04/0x2020da30). Main's TX header (`29 03`, `29 74`, `29 76`) is the
first 39 bytes: the DSP adds the CRC. The per-band accessors 0x2020d898..0x2020d9e4 read the flags
and each call sign field from the RX copies.

### 3.6 DV frame (14 bytes) [I]
Byte 0 is a sequence number (echoed in op 71/78 and in the gateway acks). The remainder is
consistent with one D-STAR voice frame: 9 bytes AMBE plus 3 bytes slow data. That accounts for 13
bytes; byte 1 is probably flags. The DSP was not decoded to confirm this.

## 4. Terminal mode, access-point mode and the external gateway protocol

The radio speaks the same framing as the DSP link (`L, op, payload, FF`) to a PC or to the
built-in gateway. The PC side is RS-MS3W/RS-MS3A, or third-party "Icom" modem support (e.g.
Pi-Star's "Icom" modem; FEASIBILITY.md) [C for the framing, I for the PC programs].

- **Path** [C]: `dvgw_send` 0x2021be50(path, buf, len). path = 0x204114a6. Zero means SCIF5
  (USB (B)/DATA serial: copy to 0x20665ded, write the first byte to SCFTDR, enable TIE). Non-zero
  means the internal gateway's frame input 0x2023c760 (LAN, "Internal Gateway (LAN)").
- **USB (B)/DATA function** [C]: `serial_datab_function` 0x2003081c returns the setting at
  0x204811ab+0xa5. It is forced to 5 (gateway) when either band's gw mode is non-zero and
  0x2048145c != 0. The SCIF5 TXI dispatcher 0x20030860 then routes 5 → gateway, 4 → CI-V, others →
  DV data/GPS out.
- **Per-band mode** [I]: `dv_get_gw_mode` 0x2021b68c reads settings 0x2047f2f8+band: 0 normal,
  1 terminal, 2 access point. Mode 1 copies the PC's header into the radio's own TX header fields,
  so the network caller is shown and kept; mode 2 queues it as a header to transmit. Both send
  frames to DSP queue A.
- **Receive** [C]: `dvgw_rx_byte` 0x2021d068 needs three 0xFF in a row to sync, then accepts
  frames with L in 2..0x2E into 0x20665d04. Bytes come from a 200-byte ring at 0x20665a04,
  drained by 0x2021d208.

**PC → radio** (`dvgw_rx_dispatch` 0x2021cfd8, key (L<<8)|op) [C]:

| key | handler | effect |
|---|---|---|
| `02 00` | 0x2021c830 | request model → `09 01 "IC-9700" FF` |
| `02 02` | 0x2021c844 | request status → `03 03 b FF` |
| `02 24` | 0x2021cfd4 | ask the DSP for queue room (`02 72`); answered later as `03 25 n FF` |
| `03 07 x` | 0x2021c930 | link state x&3 into 0x204114b1 b1-2; 2 / 3 raise UI messages 40/41 and may disconnect |
| `10 16` +14 | 0x2021cc34 | DV frame for queue B (`10 77`), double-buffered at 0x20665d50+0x54/0x62 |
| `10 22` +14 | 0x2021ce38 | DV frame for queue A (`10 70`), double-buffered at +0x38/+0x46; acked `04 23 seq b FF` |
| `29 14` +39 | 0x2021cbe4 | header for queue B (`29 76`) |
| `29 20` +39 | 0x2021cd58 | header: terminal → own TX header fields (0x2020d04c..0x2020d19c); AP → `29 74`; acked `03 21 b FF` |

**Radio → PC** (pending bits in 0x204114ad.., sent by `dvgw_tx_pump` 0x2021d278) [C]:
`09 01 "IC-9700"` (model), `03 03 b`, `04 04 b 00`, `0B 06 f CALL8` (connection call sign),
`03 0A b`, `2C 10 hdr42` (RX header incl. CRC and status), `10 12 frame14` (RX DV frame),
`03 15 00`, `03 21 b` (header ack), `04 17 seq b`, `04 23 seq b` (frame ack), `03 25 n` (DSP queue
room). The templates are at 0x203c7984. `dvgw_make_gw_callsign` 0x2021dc54 copies the 8-byte setting
at 0x2048149d to two buffers and forces the 8th character of the second to 'G' [C]. That setting is
**not** the MY call sign: it sits in the Internal Gateway settings block (item 346, between Gateway
Select 0x2048145c / its 64-byte server string 0x2048145d and Gateway Type 0x204814a5), so it is the
"Terminal/AP Call sign" of the manual [I, by position]. Its only caller is internal-gateway code
(0x20234c94), and only when Gateway Select is Internal.

## 5. Serial ports for DV data and GPS [C unless marked]
- SCIF1 (0xE8007800) and SCIF5 (0xE8009800) TXI handlers send from 16-byte buffers at 0x20664592 and
  0x206645a2: 0x20212728 (GIC 228, registered at 0x20030f3c) and 0x202127bc (from 0x20030860). The
  callers point to DV Data TX / GPS Out on DATA and USB (B) [I].
- GPS input: NMEA characters reach `gps_nmea_rx_char` 0x2021fae8 from the DV serial pump 0x20211a3c
  (via 0x20211a94). Which UART's RXI feeds it was not traced [U].
- GPS receiver baud rate, GPS Out and the DV Data/GPS Out baud rate are menu items ("GPS Receiver
  Baud Rate", "DV Data/GPS Out Baud Rate" strings); their setting bytes were not mapped [U].

## 6. GPS

- **Sentence assembly** [C]: every character first goes to 0x202278fc. '$' starts a sentence
  (state 5, buffer 0x20666392) at any time. In state 5 at most 85 characters ('$' through CR) are
  stored (the 86th aborts the sentence); CR sets state 6 and LF, stored as one more byte, completes
  it, so the buffer holds at most 86 bytes; anything but LF in state 6 drops the sentence. Then, in
  order: checksum check `gps_nmea_checksum_ok` 0x2021f940; only if OK and not suppressed (0x204114cc
  == 0), `gps_out_forward_sentence` 0x2021f8b8 (GPS Out); then, **whatever the checksum result**,
  `gps_tx_capture_sentence` 0x20227a9c (sentences kept for D-PRS NMEA transmission) and
  `gps_nmea_parse_sentence` 0x2021f1b4.
- **Parser** [C]: matches 4 characters at offset 3, so it is talker-agnostic ($GP, $GN, $GL…), against
  "ZDA,", "GLL,", "GSA,", "VTG,", "GGA,", "RMC,", "GSV,". Handlers in that order: 0x2021f07c,
  0x2021f010, 0x2021eeb4, 0x2021ee08, 0x2021ed9c, 0x2021ec18, 0x2021e764. Field extraction uses the
  0x202223c4..0x20223ec0 family: field N by comma count (0x202223c4), numeric and lat/lon field
  converters with 360-degree and minute checks [I].
- Results go to 0x20665e48/0x20665e5c (fix), 0x20668088/0x206680b4 (positions, used by the
  GPS Position screen and D-PRS), 0x206680e0 (time) and 0x20666924 (status). The flags are 0x204114cf
  b4 (sentence seen) and 0x204114d1 (RMC seen) [C for the stores, I for the field meanings].
- **NMEA synthesis** [C]: `gps_synth_nmea` 0x202298cc(type4, slot) is called four times by 0x20229a70
  (slots 0-3, sentence types from four pointers). For a non-blank type it selects the TX sentence
  slot 0x20668114 + 172·slot (length word 0x20411528 + 2·slot) and, for "RMC,", "GGA," or "GLL,",
  builds `$GPRMC`, `$GPGGA` or `$GPGLL` there (0x20229730/0x20229840/0x20229890, each ADR-loading its
  "$GPxxx," literal). Other types (GSA, VTG, GSV) are not synthesised. The source of the position is
  [I] (probably the current/manual position), which would explain "GPS TX Mode: NMEA" with Manual
  Position. The checksum is appended by `nmea_append_checksum` 0x202294d0 [C]: XOR of the bytes
  after '$' (0x20108dcc), '*', two hex digits (0x201089e0), CR, LF. *(Verifier: earlier text named
  0x2022955c; that function formats a time/date field.)*
- Position formatting (0x20223fe0..0x202259d0) covers lat/lon in several formats, altitude, speed
  and course with unit tables 0x203c7a50/68/80/a8 [I]. Strings "NENWSESW" and 89°59.999' / 179°59.999'
  limits are at 0x203c9089 (used by 0x202393c4/0x2023a6b0, grid/position display) [C for the
  strings].
- GPS Logger, GPS Alarm, GPS Memory, Time Correct: menu strings exist (GPS Alarm 0x203e29d0,
  GPS Memory CSV path, "GPS Time Correct" 0x203e6bb8). Their code was not isolated [U].

## 7. D-PRS
- **TX** [C for the structure]: `dprs_tx_build_packet` 0x20229144 starts the packet with "$$CRC"
  (literal at 0x20229394), builds it at 0x2066853b and dispatches on type 1/2/3/else to 0x2022b3cc,
  0x2022b548, 0x2022b7a4 and 0x2022b9dc. These match D-PRS Position / Object / Item / Weather [I].
  The CRC is computed by `crc16_block` 0x2020bbd8 over the text from 0x20668692 (table-driven
  reflected CRC-16, table 0x203c84e8 = poly 0x8408, init 0xFFFF; the caller XORs 0xFFFF), written
  as four hex digits by `bytes_to_hex` 0x201089e0 at 0x2066868d right after "$$CRC" (0x20668688),
  and the packet is then copied to 0x2066853b [C]. *(Verifier: earlier text called 0x201089e0 the
  CRC helper; it only formats hex.)* "API970,DSTAR*" (0x203e5668) is the default value of the
  56-byte setting at 0x20480fe9 (descriptor 0x202fe9b0; probably the unproto address) [C string and
  reference, I meaning]. Symbol tables are at 0x203c7aec and 0x203c83bc [I].
- **RX** [I]: received slow data is classified as "$$Pic" or "$$CRC" (0x20226524, 0x20226b64,
  0x20226114; picture sharing is shared code with other models). An APRS-style parser follows:
  0x202267a0 dispatches to the information-field switch 0x20221134 ('!', '=', '/', '@', ';', ')',
  '_'), latitude 0x20220e4c, longitude 0x20220f80, course/speed 0x2022141c, altitude "/A="
  0x20221724, timestamp 0x20220c78, weather 0x20221b04 with field letters g P # F L b f r h l p s t
  (0x20221a24, [C] for the letters).
- RX D-PRS fields shown on screen ("D-PRS Symbol", "Object/Item Name", "Killed Item", "Wind
  Direction", "Barometric", "Rainfall", "Humidity", ...) are in the string dictionary at
  0x203df6a8..0x203df920 [C].

## 8. Call signs, DR, repeater list, RX history, CSV
- Constants [C]: "CQCQCQ  DIRECT" (0x203c77d4, the default UR/RPT); the reflector prefixes REF, XRF,
  DCS, XLX and "IREF000AL" at 0x203c8eec. These are used by 0x202168e0, 0x2021961c, 0x2021a0a4,
  0x2021a22c (call sign / link-command handling) and 0x2000ccc4/0x2000cf30 (CI-V side).
- The DV app TX header is built by `dv_build_tx_header` 0x20208ccc. It feeds the DSP setters
  0x2020d0c4..0x2020d19c and uses MY/UR/R1/R2 settings at 0x2041068f/97/9f and 0x2047a41c [I].
- RX history capture is in `dv_rx_history_record` 0x2020998c (RX header fields, CQCQCQ check) [I].
  The RX history log CSV goes to `C:\IC-9700\RxLog\*.csv` (0x200415a8) [C path, I writer].
- **CSV import/export** [C paths, I code]: `C:\IC-9700\Csv\RptList`, `YourMemory`, `GpsMemory`
  (also MemoryCh, ScanEdge). 0x2002ffec is a path **classifier**, not a builder: it memcmp's the
  given folder path against the five ADR-loaded folder strings and returns a type code from its flag
  arguments [C]. Export/import are selected by 0x2003018c and 0x2003030c (both call it) [I]. 0x2002f0a4
  is the import driver (a step state machine); the line reading with CR/LF handling and a 1024-byte
  limit is in its callees 0x2002e954, 0x2002eb80 and 0x2002ec38 [C for the 1024 compare in 0x2002e954].
  Repeater-list column names (GROUP NO, GROUP NAME, NAME, SUB NAME, REPEATER CALL SIGN, GATEWAY
  CALL SIGN, GATEWAY IP ADDRESS, FREQUENCY, MODE, REPEATER TONE, RPT1USE, LATITUDE, LONGITUDE,
  UTC OFFSET) are in the dictionary at 0x203df92c..0x203dfab8 [C strings]. Column order and the
  storage layout of the 2500-entry list were not read [U]; the 2500 bound appears in
  0x2002cb10..0x2002ef04 and 0x20236350..0x2023801c [C constants].
- `RptMoni` (DV Repeater Monitor log folder), `GET /repeater.json` (0x20245c60) [C].

## 9. Internal gateway (cross-ref, network)
- G2 packets: the constants block at 0x203c90f8 is used by 0x202407a0..0x202479e0 (literal pools
  0x202414bc..0x20247824) [C]. Layout [C bytes, I meaning]: +0 three 0x55, +3 "DSVT", +7 "CQCQCQ  ",
  +0x0f a 9-byte AMBE silence frame, +0x18 3-byte slow-data filler, +0x1b nine 0x55 followed by 3
  bytes (end-of-stream pattern), +0x27 frame sync 55 2D 16. It is a block of constants rather than
  one packet image.
- Hole punch: "hole-punchd.d-star.info" (0x2023de20, 0x20245fc0). Repeater Monitor HTTP: Host
  hole-punchd.d-star.info:30011, "User-Agent: I9700/100" [C].
- Gateway default server "trust.d-star.info" (menu default 0x203e79c4) [C].

## 10. Constants and limits
- DSP frame L ≤ 0x2D on receive (main); DSP accepts up to 0xA5. Op08 ring is 12 deep. DV frames
  are 14 bytes, headers 41/42 bytes, TX headers 39 bytes [C].
- Power-up waits are 2 s and 0.4 s [C].
- Gateway frames: L 2..0x2E, RX ring 200 bytes, TX chunk ≤ 40 bytes (0x2021d1a0); link timeout
  table at 0x203c799e indexed by setting 0x204811ab+0x549 (halfwords) [C].
- NMEA sentences are at most 86 characters [C].
- Hole-punch/keepalive timers 300 and 36000 ticks (0x2021cb50) [C values, I units].

## 11. Across versions
Not diffed per version in this pass (versions/ holds flash images only).
firmware-versions-diff.md and the release notes tie these changes to this subsystem: J1.03-1.05
"MY CALL not sent" fix; 1.10 "UDP hole punch" for the DV Gateway; 1.21/1.23 standby-beep timing
with other makers' DV gear and DV Gateway off/on; 1.30 GPS icon touch, Terminal/AP quick-menu exit,
GPS Position time; J1.40/E1.50 DV Repeater Monitor, RX route (RF/terminal/repeater monitor) in
logs, `1F 01` with UR only, gateway call sign 7th character; J1.42 repeater-monitor TO switch
(0x2023xxxx); 1.50 repeater-list import keeping order, near-repeater dial, DV fast-data beep, DR
set option [C for the notes, I for the ties]. DSP status bytes 0-7 change with DSP releases:
"1.00" in 1.02-J, "1.03", "1.06", "1.10" in 1.50-E (dvdsp notes).

## 12. Open questions
- What ops 06, 09, 41 and the op08 items carry (slow data? BER? signal level?). They need the DSP
  side or an emulator trace with real DV input.
- The meaning of every operating bit in `08 01` and of the `12 30` / `0C 31` / `04 40` / `03 05` /
  `09 07` parameters. The callers of the `12 30` setters are all indirect (no static callers).
- The exact layout of the 14-byte DV frame (bytes 1 and 13).
- Which SCIF RXI feeds NMEA and the gateway ring 0x20665a04; the menu setting bytes for GPS
  Select, baud rates and GPS Out.
- The repeater-list record layout and the CSV column order; GPS memory layout; RX history (20
  entries?) storage.
- The 814 functions tagged [U] in the JSON after verification (704 originally; the verifier downgraded mis-named auto-accessors to U and identified a few), mostly in 0x2020ec80-0x2021b100 (DV settings and call
  sign UI glue) and the GPS formatting code.
- The `03 07 x` link states and the meaning of UI messages 40/41.
- DD mode (128k data, Ethernet bridging): strings exist ("DD Repeater", "MY CALL SIGN (DD)",
  "NEAR REPEATER (DD)"), no DD data path was found in this pass, but a later clean-room pass located it: the main CPU runs DD over SCIF6; a QEMU full-boot acceptance gate at 0x2020a334 currently rejects DD packets. DD is
  probably handled by the FPGA and network code [U].
- Auto reply, EMR, BK and digital squelch/code: the setting strings exist; their DSP bits (probably
  among the `08 01` bits) were not tied [U].

## 13. Cross-references
- 08-hw-links-fpga-subcpu: CPLD +0 bits 3/5 and +0xa bit 1 (DSP sleep, reset, request).
- 10-network: internal gateway G2/DSVT 0x20240000-0x20248000, hole punch, repeater.json, 0x2023c760.
- 04-civ: CI-V D-STAR commands (`1F`, `20`, `22`, `23`, `1A D2` DV Check) and the CI-V use of the
  CQCQCQ/REF tables at 0x2000ccc4.
- 11-storage-update: CSV engine 0x2002c800-0x20030400, RxLog/QsoLog writers, DV DSP firmware update
  ("Updating DV DSP/FPGA firmware.").
- 13-v14-icap: v14 hook at 0x200b8e70 in the main-loop list next to `dvgw_tick`.
- 02-interrupts-drivers: SCIF1/SCIF5 TXI registration (0x20030da8) and the SCIF5 TXI dispatcher
  0x20030860.

## Appendix A: all functions identified
Names ending in `_fn_<addr>` or with tag U have no established role yet; the prefix gives the
address range's subsystem (dvctl, dvdsp, dvset, dvser, dvcall, dvgw, gps, dprsrx, nmeafld, gpsfmt,
gpsout, dprstx). Accessor names give the global and the offset.

| addr | name | role | tag |
|---|---|---|---|
| 0x2002f0a4 | csv_import_driver | CSV import step state machine; line reading with CR/LF and the 1024-byte limit is in callees 0x2002e954/0x2002eb80/0x2002ec38 [verifier] | I |
| 0x2002ffec | csv_classify_path | memcmp a folder path against the five CSV folder strings (RptList, YourMemory, GpsMemory, MemoryCh, ScanEdge) and return a type code from the flag args; not a path builder [verifier] | C |
| 0x2003018c | csv_export_select | CSV export by type | I |
| 0x2003030c | csv_import_select | CSV import by type | I |
| 0x2003081c | serial_datab_function | USB(B)/DATA function setting, forced to 5 when terminal/AP uses external gateway | C |
| 0x20030860 | scif5_txi_dispatch | SCIF5 TXI: 5->gateway, 4->CI-V, else DV data/GPS out | C |
| 0x200415a8 | rxlog_write_csv | RX history log write to C:\IC-9700\RxLog\*.csv | I |
| 0x20208030 | dvctl_fn_20208030 | 32 insns; 2 callees | U |
| 0x202080b0 | dvdsp_powerup_wait | wait 2 s for unprompted status; else 03 00 01 and wait 400 ms | C |
| 0x20208148 | dvctl_fn_20208148 | 17 insns; 0 callees | U |
| 0x2020818c | dvctl_fn_2020818c | 2 insns; 0 callees | U |
| 0x20208194 | dvctl_fn_20208194 | 7 insns; 1 callees | U |
| 0x202081b0 | dvctl_fn_202081b0 | 7 insns; 0 callees | U |
| 0x202081cc | dvctl_fn_202081cc | 2 insns; 0 callees | U |
| 0x202081d4 | dvctl_fn_202081d4 | 7 insns; 1 callees | U |
| 0x202081f0 | dvctl_fn_202081f0 | 14 insns; 2 callees | U |
| 0x20208228 | dvctl_fn_20208228 | 8 insns; 0 callees | U |
| 0x20208248 | dvctl_fn_20208248 | 31 insns; 2 callees | U |
| 0x202082c4 | dvctl_fn_202082c4 | 38 insns; 5 callees | U |
| 0x2020835c | dvctl_settings_fn_2020835c | uses settings,settings3; 38 insns; 1 callees | U |
| 0x202083f4 | dvctl_fn_202083f4 | 1 insns; 0 callees | U |
| 0x202083f8 | dvctl_fn_202083f8 | 5 insns; 0 callees | U |
| 0x2020840c | dvctl_dv_st_fn_2020840c | uses dv_st; 18 insns; 0 callees | U |
| 0x20208454 | dvctl_dv_st_fn_20208454 | uses dv_st; 103 insns; 3 callees | U |
| 0x202085f0 | dvctl_fn_202085f0 | 133 insns; 2 callees | U |
| 0x20208804 | dvctl_fn_20208804 | 17 insns; 4 callees | U |
| 0x20208848 | dvctl_fn_20208848 | 6 insns; 0 callees | U |
| 0x20208860 | dvctl_fn_20208860 | 7 insns; 1 callees | U |
| 0x2020887c | dvctl_fn_2020887c | 49 insns; 19 callees | U |
| 0x20208940 | dvctl_settings3_fn_20208940 | uses settings3,band_sel; 26 insns; 1 callees | U |
| 0x202089a8 | dvctl_fn_202089a8 | 9 insns; 0 callees | U |
| 0x202089cc | dvctl_fn_202089cc | 4 insns; 0 callees | U |
| 0x202089dc | dvctl_settings3_acc_202089dc | small accessor on 0x20482a55, 0x204105ff: ldrb [r0] [verifier: the earlier name/role offset +0xb50 was the literal-pool displacement, not a field offset] | U |
| 0x20208a04 | dvctl_settings3_acc_20208a04 | small accessor on 0x20482a55, 0x204105ff: ldrb [r1]; b 0x2022f198 [verifier: the earlier name/role offset +0xb28 was the literal-pool displacement, not a field offset] | U |
| 0x20208a2c | dvctl_settings3_acc_20208a2c | small accessor on 0x20482a55, 0x204105ff: ldrb [r0] [verifier: the earlier name/role offset +0xb00 was the literal-pool displacement, not a field offset] | U |
| 0x20208a54 | dvctl_settings3_acc_20208a54 | small accessor on 0x20482a55, 0x204105ff: ldrb [r1]; b 0x2022f198 [verifier: the earlier name/role offset +0xad8 was the literal-pool displacement, not a field offset] | U |
| 0x20208a7c | dvctl_settings3_acc_20208a7c | small accessor on 0x20482a55, 0x204105ff: ldrb [r0] [verifier: the earlier name/role offset +0xab0 was the literal-pool displacement, not a field offset] | U |
| 0x20208aa4 | dvctl_settings3_acc_20208aa4 | small accessor on 0x20482a55, 0x204105ff: ldrb [r1]; b 0x2022f198 [verifier: the earlier name/role offset +0xa88 was the literal-pool displacement, not a field offset] | U |
| 0x20208acc | dvctl_fn_20208acc | 12 insns; 2 callees | U |
| 0x20208afc | dvctl_fn_20208afc | 2 insns; 0 callees | U |
| 0x20208b04 | dvctl_fn_20208b04 | 2 insns; 0 callees | U |
| 0x20208b0c | dvctl_fn_20208b0c | 2 insns; 0 callees | U |
| 0x20208b14 | dvctl_settings3_fn_20208b14 | uses settings3,band_sel; 35 insns; 1 callees | U |
| 0x20208ba0 | dv_tx_header_flags_update | set TX header flag1/flag2 (repeater/duplex bits) from mode | I |
| 0x20208ccc | dv_build_tx_header | build own TX header from UR/R1/R2/MY settings (CQCQCQ/DIRECT defaults) and push to DSP | I |
| 0x20208fac | dv_tx_header_refresh | rebuild header when DR/mode changes | I |
| 0x20208fdc | dvctl_settings3_fn_20208fdc | uses settings3,band_sel; 49 insns; 5 callees | U |
| 0x202090a0 | dvctl_fn_202090a0 | 4 insns; 0 callees | U |
| 0x202090b0 | dvctl_fn_202090b0 | 65 insns; 2 callees | U |
| 0x202091b4 | dvctl_dv_st61_fn_202091b4 | uses dv_st61,dv_st52; 31 insns; 1 callees | U |
| 0x20209230 | dvctl_fn_20209230 | 1 insns; 0 callees | U |
| 0x20209234 | dv_rx_band_process | per-band RX state machine: header received, call sign capture, RX history, beep, end | I |
| 0x20209730 | dv_rx_band_end_check | per-band end-of-RX handling | I |
| 0x202097a4 | dvctl_dv_st44_fn_202097a4 | uses dv_st44; 25 insns; 3 callees | U |
| 0x20209808 | dvctl_fn_20209808 | 2 insns; 0 callees | U |
| 0x20209810 | dv_rx_band_evt_a | per-band event handler | U |
| 0x20209850 | dvctl_dv_st61_fn_20209850 | uses dv_st61; 27 insns; 1 callees | U |
| 0x202098bc | dvctl_fn_202098bc | 2 insns; 0 callees | U |
| 0x202098c4 | dvctl_settings2_fn_202098c4 | uses settings2,settings; 29 insns; 2 callees | U |
| 0x20209938 | dvctl_fn_20209938 | 21 insns; 0 callees | U |
| 0x2020998c | dv_rx_history_record | capture RX call signs (CQCQCQ/DIRECT check) into RX history | I |
| 0x20209d80 | dv_rx_band_evt_b | per-band event handler | U |
| 0x20209e58 | dvctl_settings_fn_20209e58 | uses settings; 71 insns; 2 callees | U |
| 0x20209f74 | dvctl_dv_st61_fn_20209f74 | uses dv_st61,settings,settings2; 74 insns; 4 callees | U |
| 0x2020a09c | dv_tx_band_process | per-band TX start/stop logic | I |
| 0x2020a1fc | dv_tx_start_header | TX start: header prepare, CQCQCQ check | I |
| 0x2020a4c0 | dv_auto_reply_check | auto-reply decision | U |
| 0x2020a5c8 | dvctl_dv_st44_fn_2020a5c8 | uses dv_st44,dv_st10,dv_st61,settings3,band_sel; 44 insns; 2 callees | U |
| 0x2020a678 | dv_band_take_op06_event | if evt[band] b4 (op06) set: clear it (0x2020ec30) and set bit2 of a DV flag byte [verifier] | I |
| 0x2020a6ac | dv_band_take_op09_event | if evt[band] b5 (op09) set: clear it (0x2020ec54) and set bit6 of a DV flag byte [verifier] | I |
| 0x2020a6e0 | dvctl_fn_2020a6e0 | 25 insns; 2 callees | U |
| 0x2020a744 | dvctl_fn_2020a744 | 22 insns; 0 callees | U |
| 0x2020a79c | dvctl_fn_2020a79c | 24 insns; 3 callees | U |
| 0x2020a7fc | dvctl_dv_st61_fn_2020a7fc | uses dv_st61,ui_flags; 24 insns; 1 callees | U |
| 0x2020a85c | dvctl_fn_2020a85c | 64 insns; 3 callees | U |
| 0x2020a95c | dvctl_dv_st_fn_2020a95c | uses dv_st; 74 insns; 19 callees | U |
| 0x2020aa84 | dvctl_dv_st61_acc_2020aa84 | small accessor on 0x20411361: ldrb [5]; bic 2; strb [5]; bl 0x2021bc58; b 0x2020a95c [verifier: the earlier name/role offset +0x8a8 was the literal-pool displacement, not a field offset] | U |
| 0x2020aabc | dvctl_dv_st44_fn_2020aabc | uses dv_st44,dv_st61; 22 insns; 3 callees | U |
| 0x2020ab14 | dvctl_dv_st_fn_2020ab14 | uses dv_st,dv_st61,dv_st44,dv_st58; 103 insns; 9 callees | U |
| 0x2020acb0 | dvctl_dv_st61_fn_2020acb0 | uses dv_st61; 23 insns; 1 callees | U |
| 0x2020ad0c | dv_rx_queue_end | queue-path end handling | I |
| 0x2020ae20 | dvctl_dv_st44_fn_2020ae20 | uses dv_st44; 18 insns; 3 callees | U |
| 0x2020ae68 | dvctl_fn_2020ae68 | 8 insns; 2 callees | U |
| 0x2020ae88 | dv_rx_queue_process | RX process for terminal/AP queue path header | I |
| 0x2020b12c | dv_task_tick | DV main tick: settings sync, DSP TX/RX, per-band RX/TX state machines, GPS, D-PRS, gateway | C |
| 0x2020b20c | dvctl_dv_st_fn_2020b20c | uses dv_st; 19 insns; 3 callees | U |
| 0x2020b258 | dv_mode_change_hook | called on band mode change | I |
| 0x2020b380 | dvctl_fn_2020b380 | 12 insns; 2 callees | U |
| 0x2020b3b0 | dvctl_get_dv_st61_4 | reads dv_st61+0x4 accessor | I |
| 0x2020b3e4 | dvctl_get_dv_st61 | reads dv_st61+0x0 accessor | I |
| 0x2020b3f4 | dvctl_get_dv_st61_b3f4 | reads dv_st61+0x0 accessor | I |
| 0x2020b404 | dvctl_ui_flags_fn_2020b404 | uses ui_flags,dv_st61; 20 insns; 0 callees | U |
| 0x2020b454 | dvctl_get_dv_st61_b454 | reads dv_st61+0x0 accessor | I |
| 0x2020b464 | dvctl_ui_flags_fn_2020b464 | uses ui_flags,dv_st61; 20 insns; 0 callees | U |
| 0x2020b4b4 | dvctl_get_dv_st61_4_b4b4 | reads dv_st61+0x4 accessor | I |
| 0x2020b4e8 | dvctl_get_dv_st61_b4e8 | reads dv_st61+0x0 accessor | I |
| 0x2020b4f8 | dvctl_set_dv_st61 | writes dv_st61+0x0 accessor | I |
| 0x2020b50c | dvctl_get_dv_st61_4_b50c | reads dv_st61+0x4 accessor | I |
| 0x2020b540 | dvctl_get_dv_st61_b540 | reads dv_st61+0x0 accessor | I |
| 0x2020b550 | dvctl_get_dv_st61_b550 | reads dv_st61+0x0 accessor | I |
| 0x2020b560 | dvctl_set_dv_st61_b560 | writes dv_st61+0x0 accessor | I |
| 0x2020b574 | dvctl_get_dv_st61_1 | reads dv_st61+0x1 accessor | I |
| 0x2020b588 | dvctl_set_dv_st61_1 | writes dv_st61+0x1 accessor | I |
| 0x2020b5a0 | dvctl_set_dv_st58 | writes dv_st58+0x0 accessor | I |
| 0x2020b5d8 | dvctl_dv_st58_fn_2020b5d8 | uses dv_st58,dv_st44; 15 insns; 1 callees | U |
| 0x2020b614 | dvctl_dv_st_acc_2020b614 | small accessor on 0x20411342: ldr [61]; str [0]; ldr [65]; str [4] [verifier: the earlier name/role offset +0x690 was the literal-pool displacement, not a field offset] | U |
| 0x2020b62c | dvctl_dv_st_acc_2020b62c | small accessor on 0x20411342: ldr [61]; str [0]; ldr [65]; str [4]; ldr [77]; str [8] [verifier: the earlier name/role offset +0x678 was the literal-pool displacement, not a field offset] | U |
| 0x2020b664 | dvctl_dv_st4a_acc_2020b664 | small accessor on 0x2041134a: ldrb [0]; ubfx 2, 1 [verifier: the earlier name/role offset +0x644 was the literal-pool displacement, not a field offset] | U |
| 0x2020b674 | dvctl_dv_st4a_acc_2020b674 | small accessor on 0x2041134a: ldrb [0]; ubfx 1, 1 [verifier: the earlier name/role offset +0x634 was the literal-pool displacement, not a field offset] | U |
| 0x2020b684 | dvctl_dv_st4a_acc_2020b684 | small accessor on 0x2041134a: ldrb [0]; bl 0x200a6a6c [verifier: the earlier name/role offset +0x620 was the literal-pool displacement, not a field offset] | U |
| 0x2020b6b4 | dvctl_settings_fn_2020b6b4 | uses settings,settings3; 22 insns; 1 callees | U |
| 0x2020b70c | dvctl_dv_st4a_acc_2020b70c | small accessor on 0x204799dc: ldrb [82]; b 0x2020b72c [verifier: the earlier name/role offset +0x5a0 was the literal-pool displacement, not a field offset] | U |
| 0x2020b740 | dvctl_fn_2020b740 | 14 insns; 0 callees | U |
| 0x2020b778 | dvctl_dv_st4a_acc_2020b778 | small accessor on 0x2041134a: ldrb [0] [verifier: the earlier name/role offset +0x52c was the literal-pool displacement, not a field offset] | U |
| 0x2020b794 | dvctl_dv_st4a_fn_2020b794 | uses dv_st4a; 23 insns; 0 callees | U |
| 0x2020b7f0 | dvctl_dv_st4a_fn_2020b7f0 | uses dv_st4a; 18 insns; 0 callees | U |
| 0x2020b838 | dvctl_dv_st4a_acc_2020b838 | small accessor on 0x2041134a: ldrb [0]; bic 8; bic 16; strb [0] [verifier: the earlier name/role offset +0x470 was the literal-pool displacement, not a field offset] | U |
| 0x2020b850 | dvctl_fn_2020b850 | 13 insns; 6 callees | U |
| 0x2020b884 | dvctl_dv_st4a_acc_2020b884 | small accessor on 0x2041134a: ldrb [0]; bfi 2, 1; strb [0] [verifier: the earlier name/role offset +0x424 was the literal-pool displacement, not a field offset] | U |
| 0x2020b898 | dvctl_dv_st4a_fn_2020b898 | uses dv_st4a; 26 insns; 0 callees | U |
| 0x2020b900 | dvctl_dv_st_fn_2020b900 | uses dv_st,settings2; 37 insns; 6 callees | U |
| 0x2020b994 | dvctl_settings2_fn_2020b994 | uses settings2,dv_st; 59 insns; 4 callees | U |
| 0x2020ba80 | dvctl_fn_2020ba80 | 3 insns; 0 callees | U |
| 0x2020ba8c | dvctl_fn_2020ba8c | 6 insns; 1 callees | U |
| 0x2020baa4 | dvctl_dv_st52_acc_2020baa4 | small accessor on 0x20411352: strb [0]; strb [1] [verifier: the earlier name/role offset +0x22c was the literal-pool displacement, not a field offset] | U |
| 0x2020bab8 | dvctl_dv_st52_acc_2020bab8 | small accessor on 0x20411352: ldrb [r0] [verifier: the earlier name/role offset +0x218 was the literal-pool displacement, not a field offset] | U |
| 0x2020bac4 | dvctl_settings2_fn_2020bac4 | uses settings2; 41 insns; 1 callees | U |
| 0x2020bb68 | dvctl_dv_st_acc_2020bb68 | small accessor on 0x20411342: ldrb [4] [verifier: the earlier name/role offset +0x13c was the literal-pool displacement, not a field offset] | U |
| 0x2020bb90 | dvctl_dv_st45_acc_2020bb90 | small accessor on 0x20411345: ldrb [0]; ubfx 1, 1 [verifier: the earlier name/role offset +0x14c was the literal-pool displacement, not a field offset] | U |
| 0x2020bba0 | dvctl_dv_st45_acc_2020bba0 | small accessor on 0x20411345: ldrb [0]; ubfx 2, 1 [verifier: the earlier name/role offset +0x13c was the literal-pool displacement, not a field offset] | U |
| 0x2020bbb0 | dvctl_dv_st_acc_2020bbb0 | small accessor on 0x20411342, 0x203c84e8: ldrh [18]; and 255; ldrh [0]; strh [18] [verifier: the earlier name/role offset +0xf4 was the literal-pool displacement, not a field offset] | U |
| 0x2020bbd8 | crc16_block | table-driven reflected CRC-16 (table 0x203c84e8, poly 0x8408, init 0xFFFF) over [start,end]; used for D-PRS $$CRC (caller XORs 0xFFFF) [verifier] | C |
| 0x2020bc18 | dvctl_dv_st_acc_2020bc18 | small accessor on 0x20411342: strh [18] [verifier: the earlier name/role offset +0x8c was the literal-pool displacement, not a field offset] | U |
| 0x2020bc28 | dvctl_dv_st_acc_2020bc28 | small accessor on 0x20411342: ldrh [18] [verifier: the earlier name/role offset +0x7c was the literal-pool displacement, not a field offset] | U |
| 0x2020bc44 | dvctl_get_dv_st58_2 | reads dv_st58+0x2 accessor | I |
| 0x2020bc70 | dvctl_fn_2020bc70 | 31 insns; 2 callees | U |
| 0x2020bcec | dvctl_fn_2020bcec | 14 insns; 1 callees | U |
| 0x2020bd24 | dvdsp_spi_start_byte_read | RSPI0: SPCR=0xE8, write dummy 0xFF to SPDR to clock one byte | C |
| 0x2020bd40 | dvdsp_spri0_isr | RSPI0 SPRI0 ISR (GIC 271): byte-mode receive; length byte 1..0x2D starts DMA ch13 frame receive into 0x206643a0 | C |
| 0x2020bf10 | dvdsp_rx_frame_dispatch | switch on received opcode, copy payload to raw slots and set RX flags 0x204113bc/bd (op 00,02,04,06,08,09,0C,41,60,71,73,75,78) | C |
| 0x2020c110 | dvdsp_rx_expected_len | length table switch: op->L (00:16 02:4 04:2C 06:4 08:9 09:5 0C:4 41:8 60:10 71:3 73:3 75:2C 78:3) | C |
| 0x2020c20c | dvdsp_dmaint13_isr | DMAC ch13 end ISR: validate frame (length table, 0xFF terminator), dispatch, continue polling while request line high | C |
| 0x2020c550 | dvdsp_tx_start_dma | start full-duplex exchange: DMA ch14 0x20664320->SPDR, ch13 SPDR->0x206643a0 | C |
| 0x2020c67c | dvdsp_link_init | RSPI0 pin mux, SPI regs, register SPRI0 ISR 0x2020bd40 and DMAINT13 0x2020c20c, DMA channel setup | C |
| 0x2020c850 | dvdsp_reset_assert | clear DSP-ready (0x204113a1) and set CPLD +0 bit5 (DSP reset) | I |
| 0x2020c878 | dvdsp_sleep_by_mode | when neither band is DV (0x2020ed6c) set 0x20411398 bits0-1 and CPLD+0 bit3, stop link; clear on return to DV | C |
| 0x2020c968 | dvdsp_shadow_init | initialise shadow 0x20664000 (12 30 / 0C 31 config defaults, header templates) and mark dirty | C |
| 0x2020cc28 | dvdsp_rx_header_clear | zero received-header raw slot 0x2066419e and per-band RX headers, clear op04 flag | C |
| 0x2020cc8c | dvdsp_request_status | shadow+0 = arg, dirty0 bit0 -> send 03 00 arg | C |
| 0x2020ccb4 | dvdsp_set_op01_b1_bit7 | operating bits +1 bit7 (08 01) | I |
| 0x2020cce0 | dvdsp_set_op01_b1_bit6 | operating bits +1 bit6 | I |
| 0x2020cd10 | dvdsp_set_op01_b1_bit4 | operating bits +1 bit4 (from 0x2020f7e8) | I |
| 0x2020cd40 | dvdsp_set_op01_b1_bit3 | operating bits +1 bit3 (from 0x2020f328) | I |
| 0x2020cd70 | dvdsp_set_op01_b1_bit2 | operating bits +1 bit2 (from 0x2020f380) | I |
| 0x2020cda0 | dvdsp_set_op01_b1_bit1 | operating bits +1 bit1 set | I |
| 0x2020cdc4 | dvdsp_set_dv_enable | +1 bit0 = DV on, +4 bit4 = arg2; clears +3 bit7 when the band is in terminal mode or DV is being turned off; dirty 08 01; then 0x2020cc28 and 0x2020bc34(band) [verifier] | C |
| 0x2020ce4c | dvdsp_set_gateway_mode | mode 0/1/2 (normal/terminal/AP): +2 bit4 = terminal, +4 bit7 = AP | C |
| 0x2020cec8 | dvdsp_set_op01_b4_bit6 | operating bits +4 bit6 (from 0x2021b800) | I |
| 0x2020cef8 | dvdsp_set_op01_b4_bit5 | operating bits +4 bit5 | I |
| 0x2020cf28 | dvdsp_set_op01_b2_bit7 | operating bits +2 bit7 (from 0x2006a340) | I |
| 0x2020cf54 | dvdsp_set_op01_b3_bit7 | operating bits +3 bit7 (7 callers in 0x202113xx-0x2021154c) | I |
| 0x2020cf80 | dvdsp_set_op01_b4_bit3_clear_hdr | +4 bit3 and clear RX header | I |
| 0x2020cfa4 | dvdsp_set_op01_b4_bit2_clear_hdr | +4 bit2 and clear RX header | I |
| 0x2020cfc8 | dvdsp_set_op01_b6_bit0_clear_hdr | +6 bit0 and clear RX header (from 0x2020b5d8) | I |
| 0x2020cfec | dvdsp_set_op01_b4_bit1 | operating bits +4 bit1 | I |
| 0x2020d01c | dvdsp_set_op01_b4_bit0 | operating bits +4 bit0 | I |
| 0x2020d04c | dvdsp_txhdr_set_flag1 | TX header flag1 (shadow+7), dirty 29 03 | C |
| 0x2020d074 | dvdsp_txhdr_set_flag2 | TX header flag2 (shadow+8) | C |
| 0x2020d09c | dvdsp_txhdr_set_flag3 | TX header flag3 (shadow+9) | C |
| 0x2020d0c4 | dvdsp_txhdr_set_rpt2 | TX header RPT2 (shadow+0x0a) if changed | C |
| 0x2020d10c | dvdsp_txhdr_set_rpt1 | TX header RPT1 (shadow+0x12) | C |
| 0x2020d154 | dvdsp_txhdr_set_ur | TX header UR (shadow+0x1a) | C |
| 0x2020d19c | dvdsp_txhdr_set_my | TX header MY+suffix (shadow+0x22, 12 bytes) | C |
| 0x2020d1ec | dvdsp_set_op05 | shadow+0x2e (03 05 payload) | C |
| 0x2020d214 | dvdsp_set_op07_a | part of 09 07 block (shadow+0x2f..), only if gw mode !=1 | I |
| 0x2020d250 | dvdsp_set_op07_b | part of 09 07 block | I |
| 0x2020d2a0 | dvdsp_get_dirty0_bit4 | dirty0 bit4 (09 07 pending) | C |
| 0x2020d2b0 | dvdsp_cfg30_set_w0 | 12 30 config halfword +0x36 (big-endian) | C |
| 0x2020d2e0 | dvdsp_cfg30_set_w1 | 12 30 halfword +0x38 | C |
| 0x2020d310 | dvdsp_cfg30_set_w2 | 12 30 halfword +0x3a | C |
| 0x2020d340 | dvdsp_cfg30_set_w3 | 12 30 halfword +0x3c | C |
| 0x2020d370 | dvdsp_cfg30_set_w4 | 12 30 halfword +0x3e | C |
| 0x2020d3a0 | dvdsp_cfg30_set_w5 | 12 30 halfword +0x40 | C |
| 0x2020d3d0 | dvdsp_cfg30_set_b6 | 12 30 byte +0x42 | C |
| 0x2020d3f8 | dvdsp_cfg30_set_b7 | 12 30 byte +0x43 | C |
| 0x2020d420 | dvdsp_cfg30_set_w8 | 12 30 halfword +0x44 | C |
| 0x2020d450 | dvdsp_cfg31_set_w0 | 0C 31 halfword +0x46 | C |
| 0x2020d480 | dvdsp_cfg31_set_w1 | 0C 31 halfword +0x48 | C |
| 0x2020d4b0 | dvdsp_cfg31_set_w2 | 0C 31 halfword +0x4a | C |
| 0x2020d4e0 | dvdsp_cfg31_set_w3 | 0C 31 halfword +0x4c | C |
| 0x2020d510 | dvdsp_cfg31_set_w4 | 0C 31 halfword +0x4e | C |
| 0x2020d540 | dvdsp_op40_set_b0 | 04 40 byte +0x50 (from 0x2020fc5c) | C |
| 0x2020d568 | dvdsp_op40_set_b1 | 04 40 byte +0x51 (from 0x2020ed30) | C |
| 0x2020d590 | dvdsp_qa_frame_pending | dirty1 bit0 (10 70 queued) | C |
| 0x2020d5a0 | dvdsp_qa_send_frame | queue a 14-byte DV frame for DSP queue A (10 70) unless one is awaiting ack | C |
| 0x2020d608 | dvdsp_q_request_room | dirty1 bit1 -> send 02 72 | C |
| 0x2020d61c | dvdsp_qa_send_header | copy 39-byte header to shadow+0x52, send 29 74 | C |
| 0x2020d644 | dvdsp_qb_send_header | copy header to shadow+0x79, send 29 76 | C |
| 0x2020d66c | dvdsp_qb_frame_pending | dirty1 bit4 (10 77 queued) | C |
| 0x2020d67c | dvdsp_qb_send_frame | queue a DV frame for DSP queue B (10 77) | C |
| 0x2020d6d0 | dvrx_get_base | returns 0x206640a0 | C |
| 0x2020d6d8 | dvrx_get_ptr_a8 | returns 0x206640a8 | C |
| 0x2020d6e0 | dvrx_get_ptr_b0 | returns 0x206640b0 | C |
| 0x2020d6e8 | dvdsp_get_dvrx_14 | reads dvrx+0x14 accessor | I |
| 0x2020d708 | dvdsp_get_dvrx_14_d708 | reads dvrx+0x14 accessor | I |
| 0x2020d728 | dvrx_state_main_rx | op02 state bit3 | C |
| 0x2020d738 | dvrx_state_sub_rx | op02 state bit1 | C |
| 0x2020d748 | dvrx_state_bit4 | op02 state bit4 (band 0 only) | C |
| 0x2020d774 | dvdsp_get_dvrx_15 | reads dvrx+0x15 accessor | I |
| 0x2020d794 | dvrx_band_rx_active | op02 state: band0 bit3, band1 bit1 | C |
| 0x2020d7b4 | dvdsp_dvrx_fn_2020d7b4 | uses dvrx,dsp_evt; 22 insns; 0 callees | U |
| 0x2020d80c | dvrx_state_bit0 | op02 state bit0 | C |
| 0x2020d81c | dvdsp_fn_2020d81c | 1 insns; 0 callees | U |
| 0x2020d820 | dvdsp_dvrx_fn_2020d820 | uses dvrx; 15 insns; 2 callees | U |
| 0x2020d85c | dvrx_clear_band_rx | clear op02 RX bit for band | C |
| 0x2020d884 | dvdsp_set_dvrx_14 | writes dvrx+0x14 accessor | I |
| 0x2020d898 | dvrx_hdr_flag1 | RX header flag1 of band | C |
| 0x2020d8b0 | dvrx_qhdr_flag1 | queue-path RX header flag1 | C |
| 0x2020d904 | dvrx_hdr_get_rpt2 | RX header RPT2 | C |
| 0x2020d928 | dvrx_qhdr_get_rpt2 | queue header RPT2 | C |
| 0x2020d940 | dvrx_hdr_get_rpt1 | RX header RPT1 | C |
| 0x2020d964 | dvrx_qhdr_get_rpt1 | queue header RPT1 | C |
| 0x2020d97c | dvrx_hdr_get_ur | RX header UR | C |
| 0x2020d9a0 | dvrx_qhdr_get_ur | queue header UR | C |
| 0x2020d9b8 | dvrx_hdr_get_my | RX header MY+suffix | C |
| 0x2020d9e4 | dvrx_qhdr_get_my | queue header MY+suffix | C |
| 0x2020da04 | dvrx_hdr_status_bit4 | RX header status byte bit4 | C |
| 0x2020da20 | dvrx_qhdr_status_bit4 | queue header status bit4 | C |
| 0x2020da30 | dvrx_hdr_status_bit3 | RX header status bit3 | C |
| 0x2020da4c | dvrx_qhdr_status_bit3 | queue header status bit3 | C |
| 0x2020da5c | dvrx_get_op06_val | op06 value per band | C |
| 0x2020da6c | dvrx_clear_op06_val | op06 value := 0xFF | C |
| 0x2020da90 | dvrx_get_op08_item | last op08 item (6 bytes) and its flag | C |
| 0x2020dad8 | dvdsp_get_dsp_state_7 | reads dsp_state+0x7 accessor | I |
| 0x2020dae4 | dvrx_get_op09_val | op09 value per band (big-endian) | C |
| 0x2020db10 | dvrx_end_flag_a | op0C end-of-RX flag (+0xa8) | C |
| 0x2020db28 | dvrx_end_flag_clear | clear end flag | C |
| 0x2020db3c | dvrx_end_flag_c | op0C flag (+0xaa) | C |
| 0x2020db48 | dvrx_end_flag_c_clear | clear +0xaa | C |
| 0x2020db58 | dvrx_get_op41 | op41 6 bytes | C |
| 0x2020db74 | dvdsp_get_rx_frame | take a received DV frame (op60) if event bit7 set | C |
| 0x2020dbb4 | dvdsp_evt_clear_frame | clear op60 event | C |
| 0x2020dbc8 | dvdsp_evt_clear_qa_wait | clear awaiting-ack A | C |
| 0x2020dbe0 | dvdsp_evt_take_qa_ack | op71 ack event, read-and-clear | C |
| 0x2020dc00 | dvdsp_get_qa_ack_seq | last op71 byte | C |
| 0x2020dc0c | dvdsp_evt_room | op73 event | C |
| 0x2020dc20 | dvdsp_take_room | clear op73 event, return free slots | C |
| 0x2020dc40 | dvdsp_evt_qheader | op75 event | C |
| 0x2020dc54 | dvdsp_take_qheader | clear op75 event, return 0x206642cc | C |
| 0x2020dc70 | dvdsp_evt_clear_qb_wait | clear awaiting-ack B | C |
| 0x2020dc84 | dvdsp_evt_take_qb_ack | op78 event read-and-clear | C |
| 0x2020dca0 | dvdsp_get_qb_ack_seq | last op78 byte | C |
| 0x2020dcac | dvdsp_tx_kick | copy built frame to DMA buffer and start exchange or byte poll | C |
| 0x2020dd64 | dvdsp_send_qb_frame | build 10 77 frame | C |
| 0x2020ddc4 | dvdsp_send_qb_header | build 29 76 | C |
| 0x2020de24 | dvdsp_send_qa_header | build 29 74 | C |
| 0x2020de84 | dvdsp_send_room_query | build 02 72 | C |
| 0x2020ded0 | dvdsp_send_qa_frame | build 10 70 | C |
| 0x2020df30 | dvdsp_send_op40 | build 04 40 | C |
| 0x2020df8c | dvdsp_send_cfg31 | build 0C 31 | C |
| 0x2020e000 | dvdsp_send_cfg30 | build 12 30 | C |
| 0x2020e060 | dvdsp_send_op07 | build 09 07 | C |
| 0x2020e0d4 | dvdsp_send_op05 | build 03 05 | C |
| 0x2020e130 | dvdsp_send_tx_header | build 29 03 | C |
| 0x2020e190 | dvdsp_send_opbits | build 08 01 | C |
| 0x2020e224 | dvdsp_send_status_req | build 03 00 | C |
| 0x2020e280 | dvdsp_tx_round_robin | 13-step dirty-bitmap scheduler, one frame per call | C |
| 0x2020e45c | dvdsp_rx_event_consume | copy raw RX slots to state, derive per-band events 0x204113cc and 0x204113b4 | C |
| 0x2020ea98 | dvdsp_is_ready | 0x204113a1 | C |
| 0x2020eaa4 | dvdsp_get_dsp_shadow_1 | reads dsp_shadow+0x1 accessor | I |
| 0x2020ead4 | dvdsp_dsp_evt_acc_2020ead4 | small accessor on 0x204113cc: ldrb [r0, lsl 2]; and 1 [verifier: the earlier name/role offset +0x210 was the literal-pool displacement, not a field offset] | U |
| 0x2020eae4 | dvdsp_dsp_evt_acc_2020eae4 | small accessor on 0x204113cc: ldrb [r0, lsl 2]; bic 1; strb [r0, lsl 2] [verifier: the earlier name/role offset +0x200 was the literal-pool displacement, not a field offset] | U |
| 0x2020eaf8 | dvdsp_dsp_evt_acc_2020eaf8 | small accessor on 0x204113cc: ldrb [r0, lsl 2]; orr 1; strb [r0, lsl 2] [verifier: the earlier name/role offset +0x1ec was the literal-pool displacement, not a field offset] | U |
| 0x2020eb0c | dvdsp_dsp_evt_acc_2020eb0c | small accessor on 0x204113cc: ldrb [1]; ubfx 6, 1 [verifier: the earlier name/role offset +0x1d8 was the literal-pool displacement, not a field offset] | U |
| 0x2020eb1c | dvdsp_dsp_evt_acc_2020eb1c | small accessor on 0x204113cc: ldrb [1]; bic 64; strb [1] [verifier: the earlier name/role offset +0x1c8 was the literal-pool displacement, not a field offset] | U |
| 0x2020eb48 | dvdsp_dsp_evt_acc_2020eb48 | small accessor on 0x204113cc: ldrb [r0, lsl 2]; ubfx 1, 1 [verifier: the earlier name/role offset +0x19c was the literal-pool displacement, not a field offset] | U |
| 0x2020eb58 | dvdsp_dsp_evt_acc_2020eb58 | small accessor on 0x204113cc: ldrb [r0, lsl 2]; bic 2; strb [r0, lsl 2] [verifier: the earlier name/role offset +0x18c was the literal-pool displacement, not a field offset] | U |
| 0x2020eb6c | dvdsp_dsp_evt_acc_2020eb6c | small accessor on 0x204113cc: ldrb [1] [verifier: the earlier name/role offset +0x178 was the literal-pool displacement, not a field offset] | U |
| 0x2020eb7c | dvdsp_dsp_evt_acc_2020eb7c | small accessor on 0x204113cc: ldrb [1]; bic 128; strb [1] [verifier: the earlier name/role offset +0x168 was the literal-pool displacement, not a field offset] | U |
| 0x2020eb90 | dvdsp_dsp_evt_acc_2020eb90 | small accessor on 0x204113cc: ldrb [r0, lsl 2]; ubfx 2, 1 [verifier: the earlier name/role offset +0x154 was the literal-pool displacement, not a field offset] | U |
| 0x2020eba0 | dvdsp_dsp_evt_acc_2020eba0 | small accessor on 0x204113cc: ldrb [r0, lsl 2]; bic 4; strb [r0, lsl 2] [verifier: the earlier name/role offset +0x144 was the literal-pool displacement, not a field offset] | U |
| 0x2020ebb4 | dvdsp_dsp_evt_acc_2020ebb4 | small accessor on 0x204113cc: ldrb [2]; and 1 [verifier: the earlier name/role offset +0x130 was the literal-pool displacement, not a field offset] | U |
| 0x2020ebc4 | dvdsp_dsp_evt_acc_2020ebc4 | small accessor on 0x204113cc: ldrb [2]; bic 1; strb [2] [verifier: the earlier name/role offset +0x120 was the literal-pool displacement, not a field offset] | U |
| 0x2020ebd8 | dvdsp_dsp_evt_acc_2020ebd8 | small accessor on 0x204113cc: ldrb [r0, lsl 2]; ubfx 3, 1 [verifier: the earlier name/role offset +0x10c was the literal-pool displacement, not a field offset] | U |
| 0x2020ebe8 | dvdsp_dsp_evt_acc_2020ebe8 | small accessor on 0x204113cc: ldrb [r0, lsl 2]; bic 8; strb [r0, lsl 2] [verifier: the earlier name/role offset +0xfc was the literal-pool displacement, not a field offset] | U |
| 0x2020ebfc | dvdsp_dsp_evt_acc_2020ebfc | small accessor on 0x204113cc: ldrb [2]; ubfx 1, 1 [verifier: the earlier name/role offset +0xe8 was the literal-pool displacement, not a field offset] | U |
| 0x2020ec0c | dvdsp_dsp_evt_acc_2020ec0c | small accessor on 0x204113cc: ldrb [2]; bic 2; strb [2] [verifier: the earlier name/role offset +0xd8 was the literal-pool displacement, not a field offset] | U |
| 0x2020ec20 | dvdsp_dsp_evt_acc_2020ec20 | small accessor on 0x204113cc: ldrb [r0, lsl 2]; ubfx 4, 1 [verifier: the earlier name/role offset +0xc4 was the literal-pool displacement, not a field offset] | U |
| 0x2020ec30 | dvdsp_dsp_evt_acc_2020ec30 | small accessor on 0x204113cc: ldrb [r0, lsl 2]; bic 16; strb [r0, lsl 2] [verifier: the earlier name/role offset +0xb4 was the literal-pool displacement, not a field offset] | U |
| 0x2020ec44 | dvdsp_dsp_evt_acc_2020ec44 | small accessor on 0x204113cc: ldrb [r0, lsl 2]; ubfx 5, 1 [verifier: the earlier name/role offset +0xa0 was the literal-pool displacement, not a field offset] | U |
| 0x2020ec54 | dvdsp_dsp_evt_acc_2020ec54 | small accessor on 0x204113cc: ldrb [r0, lsl 2]; bic 32; strb [r0, lsl 2] [verifier: the earlier name/role offset +0x90 was the literal-pool displacement, not a field offset] | U |
| 0x2020ec68 | dvdsp_get_dvrx_a8 | reads dvrx+0xa8 accessor | I |
| 0x2020ec8c | dvdsp_powerup_prepare | clear ready and version slot before power-up wait | I |
| 0x2020ecf0 | dvset_fn_2020ecf0 | 4 insns; 0 callees | U |
| 0x2020ed00 | dvset_fn_2020ed00 | 27 insns; 3 callees | U |
| 0x2020ed6c | dv_any_band_dv | either band mode nibble == 8 (DV) | C |
| 0x2020edbc | dvset_fn_2020edbc | 16 insns; 3 callees | U |
| 0x2020edfc | dvset_settings3_fn_2020edfc | uses settings3,settings,ui_flags; 131 insns; 10 callees | U |
| 0x2020f008 | dvset_settings3_fn_2020f008 | uses settings3; 39 insns; 1 callees | U |
| 0x2020f0a4 | dvset_dv_pos_fn_2020f0a4 | uses dv_pos,dv_set_buf; 44 insns; 1 callees | U |
| 0x2020f154 | dvset_dv_pos_fn_2020f154 | uses dv_pos; 65 insns; 0 callees | U |
| 0x2020f258 | dvset_fn_2020f258 | 29 insns; 3 callees | U |
| 0x2020f2cc | dvset_band_sel_fn_2020f2cc | uses band_sel,settings3; 50 insns; 4 callees | U |
| 0x2020f394 | dvset_dv_set_buf_acc_2020f394 | small accessor on 0x20664420: ldrb [1] [verifier: the earlier name/role offset +0x788 was the literal-pool displacement, not a field offset] | U |
| 0x2020f3a8 | dvset_band_sel_fn_2020f3a8 | uses band_sel,dv_set_buf,settings3; 60 insns; 2 callees | U |
| 0x2020f498 | dvset_settings_fn_2020f498 | uses settings; 27 insns; 1 callees | U |
| 0x2020f504 | dvset_fn_2020f504 | 8 insns; 0 callees | U |
| 0x2020f524 | dvset_fn_2020f524 | 45 insns; 9 callees | U |
| 0x2020f5d8 | dvset_fn_2020f5d8 | 8 insns; 0 callees | U |
| 0x2020f5f8 | dvset_fn_2020f5f8 | 8 insns; 0 callees | U |
| 0x2020f618 | dvset_settings_fn_2020f618 | uses settings; 16 insns; 0 callees | U |
| 0x2020f658 | dvset_settings2_fn_2020f658 | uses settings2,settings,dv_pos; 196 insns; 21 callees | U |
| 0x2020f968 | dvset_settings_fn_2020f968 | uses settings; 26 insns; 3 callees | U |
| 0x2020f9d0 | dvset_settings2_fn_2020f9d0 | uses settings2; 42 insns; 8 callees | U |
| 0x2020fa78 | dvset_dv_st10_fn_2020fa78 | uses dv_st10; 61 insns; 5 callees | U |
| 0x2020fb6c | dvset_fn_2020fb6c | 19 insns; 3 callees | U |
| 0x2020fbb8 | dvset_settings3_fn_2020fbb8 | uses settings3,band_sel; 29 insns; 1 callees | U |
| 0x2020fc2c | dvset_dv_pos_fn_2020fc2c | uses dv_pos; 17 insns; 1 callees | U |
| 0x2020fc70 | dvset_dv_set_buf_fn_2020fc70 | uses dv_set_buf; 47 insns; 5 callees | U |
| 0x2020fd2c | dvset_settings_fn_2020fd2c | uses settings; 39 insns; 15 callees | U |
| 0x2020fdc8 | dvset_get_dv_set_buf_2 | reads dv_set_buf+0x2 accessor | I |
| 0x2020fddc | dvset_fn_2020fddc | 3 insns; 0 callees | U |
| 0x2020fde8 | dvset_fn_2020fde8 | 17 insns; 1 callees | U |
| 0x2020fe2c | dvset_settings_fn_2020fe2c | uses settings; 107 insns; 2 callees | U |
| 0x2020ffd8 | dvset_fn_2020ffd8 | 358 insns; 0 callees | U |
| 0x20210570 | dvset_fn_20210570 | 4 insns; 0 callees | U |
| 0x20210580 | dvset_fn_20210580 | 11 insns; 2 callees | U |
| 0x202105ac | dvset_fn_202105ac | 12 insns; 0 callees | U |
| 0x202105dc | dvset_dv_disp_buf_fn_202105dc | uses dv_disp_buf; 26 insns; 2 callees | U |
| 0x20210644 | dvset_fn_20210644 | 4 insns; 0 callees | U |
| 0x20210654 | dvset_get_settings2_de8 | reads settings2+0xde8 accessor | I |
| 0x20210680 | dvset_get_settings2_dbc | reads settings2+0xdbc accessor | I |
| 0x202106ac | dvset_fn_202106ac | 15 insns; 0 callees | U |
| 0x202106e8 | dvset_fn_202106e8 | 38 insns; 0 callees | U |
| 0x20210780 | dvset_settings3_fn_20210780 | uses settings3,band_sel,settings,dv_disp,dv_st; 106 insns; 9 callees | U |
| 0x20210928 | dvset_dv_disp_acc_20210928 | small accessor on 0x2041144c: ldrb [2]; bic 4; strb [2] [verifier: the earlier name/role offset +0xb58 was the literal-pool displacement, not a field offset] | U |
| 0x2021093c | dvset_dv_disp_fn_2021093c | uses dv_disp,dv_st; 21 insns; 1 callees | U |
| 0x20210990 | dvset_dv_disp_fn_20210990 | uses dv_disp; 71 insns; 4 callees | U |
| 0x20210aac | dvset_settings_fn_20210aac | uses settings; 22 insns; 0 callees | U |
| 0x20210b04 | dvset_dv_pos_fn_20210b04 | uses dv_pos; 75 insns; 7 callees | U |
| 0x20210c30 | dvset_dv_pos_acc_20210c30 | small accessor on 0x2041143c, 0x2066446c: strb [5]; b 0x202d9b40 [verifier: the earlier name/role offset +0x860 was the literal-pool displacement, not a field offset] | U |
| 0x20210c4c | dvset_dv_disp_fn_20210c4c | uses dv_disp,dv_pos3; 30 insns; 1 callees | U |
| 0x20210cc4 | dvset_dv_pos2_acc_20210cc4 | small accessor on 0x2041143e: ldrb [0]; bic 2; strb [0]; ldrb [0]; bic 2; strb [0] [verifier: the earlier name/role offset +0x7d8 was the literal-pool displacement, not a field offset] | U |
| 0x20210cf8 | dvset_dv_pos3_acc_20210cf8 | small accessor on 0x2041143f: ldrb [0]; ubfx 1, 1 [verifier: the earlier name/role offset +0x7a0 was the literal-pool displacement, not a field offset] | U |
| 0x20210d08 | dvset_dv_pos3_acc_20210d08 | small accessor on 0x2041143f: ldrb [0]; and 1 [verifier: the earlier name/role offset +0x790 was the literal-pool displacement, not a field offset] | U |
| 0x20210d18 | dvset_dv_pos3_acc_20210d18 | small accessor on 0x2041143f: ldrb [0]; bfi 0, 1; strb [0] [verifier: the earlier name/role offset +0x780 was the literal-pool displacement, not a field offset] | U |
| 0x20210d2c | dvset_dv_pos2_acc_20210d2c | small accessor on 0x2041143e: ldrb [0]; bic 1; strb [0]; b 0x20210d18 [verifier: the earlier name/role offset +0x770 was the literal-pool displacement, not a field offset] | U |
| 0x20210d44 | dvset_dv_pos_acc_20210d44 | small accessor on 0x2041143c, 0x2041082a: strb [1]; strh [0] [verifier: the earlier name/role offset +0x74c was the literal-pool displacement, not a field offset] | U |
| 0x20210d5c | dvset_dv_pos2_fn_20210d5c | uses dv_pos2; 56 insns; 3 callees | U |
| 0x20210e3c | dvset_dv_pos_fn_20210e3c | uses dv_pos; 26 insns; 1 callees | U |
| 0x20210ea4 | dvset_dv_pos_fn_20210ea4 | uses dv_pos,settings; 84 insns; 4 callees | U |
| 0x20210ff4 | dvset_fn_20210ff4 | 8 insns; 0 callees | U |
| 0x20211014 | dvset_fn_20211014 | 8 insns; 0 callees | U |
| 0x20211034 | gps_position_source_label | 'No Position/Old Position/GPS Start' label | I |
| 0x20211088 | dvset_dv_disp_buf_acc_20211088 | small accessor on 0x206644bc: ldrh [4]; strh [6] [verifier: the earlier name/role offset +0x3c4 was the literal-pool displacement, not a field offset] | U |
| 0x20211098 | dvset_dv_pos2_fn_20211098 | uses dv_pos2,dv_pos; 73 insns; 2 callees | U |
| 0x202111bc | dvset_dv_pos_fn_202111bc | uses dv_pos; 20 insns; 1 callees | U |
| 0x2021120c | dvset_fn_2021120c | 16 insns; 1 callees | U |
| 0x2021124c | dvset_dv_pos_acc_2021124c | small accessor on 0x2041143c: strb [9]; strb [10] [verifier: the earlier name/role offset +0x244 was the literal-pool displacement, not a field offset] | U |
| 0x20211260 | dvset_dv_pos2_acc_20211260 | small accessor on 0x2041143e: ldrb [0]; and 1 [verifier: the earlier name/role offset +0x23c was the literal-pool displacement, not a field offset] | U |
| 0x20211270 | dvset_settings2_acc_20211270 | small accessor on 0x204811ab, 0x2041143c: ldrb [1391]; strb [8]; b 0x20211298 [verifier: the earlier name/role offset +0x1e0 was the literal-pool displacement, not a field offset] | U |
| 0x2021129c | dvset_dv_pos_acc_2021129c | small accessor on 0x2041143c: ldrb [10] [verifier: the earlier name/role offset +0x1f4 was the literal-pool displacement, not a field offset] | U |
| 0x202112bc | dvset_dv_pos_fn_202112bc | uses dv_pos,settings2; 352 insns; 29 callees | U |
| 0x2021183c | dvset_fn_2021183c | 4 insns; 0 callees | U |
| 0x2021184c | dvset_dv_msg_acc_2021184c | small accessor on 0x206687d5: b 0x202e23c8 [verifier: the earlier name/role offset +0x644 was the literal-pool displacement, not a field offset] | U |
| 0x20211858 | dvset_get_settings2_56f | reads settings2+0x56f accessor | I |
| 0x20211884 | dvset_dv_msg_fn_20211884 | uses dv_msg,ui_flags; 49 insns; 7 callees | U |
| 0x20211948 | dvset_dv_pos_fn_20211948 | uses dv_pos; 58 insns; 3 callees | U |
| 0x20211a30 | dvset_set_dv_pos_8 | writes dv_pos+0x8 accessor | I |
| 0x20211a3c | dvset_settings_fn_20211a3c | uses settings,dv_pos,settings2,dv_disp_buf,dv_pos2; 122 insns; 23 callees | U |
| 0x20211c24 | dvset_settings3_fn_20211c24 | uses settings3,band_sel,dv_pos,settings; 39 insns; 4 callees | U |
| 0x20211cc0 | dvset_settings3_fn_20211cc0 | uses settings3,band_sel; 39 insns; 5 callees | U |
| 0x20211d5c | dvset_get_dv_pos_b | reads dv_pos+0xb accessor | I |
| 0x20211d68 | dvset_set_dv_pos_b | writes dv_pos+0xb accessor | I |
| 0x20211d74 | dvset_get_settings2_543 | reads settings2+0x543 accessor | I |
| 0x20211d9c | dvset_dv_pos2_fn_20211d9c | uses dv_pos2,dv_pos; 50 insns; 2 callees | U |
| 0x20211e64 | dvset_set_dv_pos_7 | writes dv_pos+0x7 accessor | I |
| 0x20211e80 | dvset_set_dv_pos_9 | writes dv_pos+0x9 accessor | I |
| 0x20211eac | dvset_fn_20211eac | 8 insns; 0 callees | U |
| 0x20211ecc | dvset_dv_pos_fn_20211ecc | uses dv_pos,settings; 21 insns; 1 callees | U |
| 0x20211f20 | dvset_fn_20211f20 | 5 insns; 1 callees | U |
| 0x20211f34 | dvset_settings_fn_20211f34 | uses settings,band_sel,settings3; 116 insns; 12 callees | U |
| 0x20212104 | dvser_settings_fn_20212104 | uses settings; 42 insns; 3 callees | U |
| 0x202121ac | dvser_fn_202121ac | 16 insns; 0 callees | U |
| 0x202121ec | dvser_dv_disp_buf_fn_202121ec | uses dv_disp_buf,dvser_cfg,dvser_cfg2; 30 insns; 2 callees | U |
| 0x20212264 | dvser_fn_20212264 | 30 insns; 0 callees | U |
| 0x202122dc | dvser_dvser_cfg2_fn_202122dc | uses dvser_cfg2; 33 insns; 0 callees | U |
| 0x20212360 | dvser_settings2_fn_20212360 | uses settings2,dvser_cfg; 63 insns; 4 callees | U |
| 0x2021245c | dvser_dv_disp_buf_fn_2021245c | uses dv_disp_buf; 15 insns; 0 callees | U |
| 0x20212498 | dvser_dv_disp_buf_acc_20212498 | small accessor on 0x206644bc: ldrh [6]; strh [4] [verifier: the earlier name/role offset +0x97c was the literal-pool displacement, not a field offset] | U |
| 0x202124a8 | dvser_fn_202124a8 | 2 insns; 0 callees | U |
| 0x202124b0 | dvser_fn_202124b0 | 14 insns; 0 callees | U |
| 0x202124e8 | dvdata_serial_tx_start | start SCIF1/SCIF5 TX of a buffer | I |
| 0x202125c8 | dvser_dvser_cfg_fn_202125c8 | uses dvser_cfg,settings; 63 insns; 3 callees | U |
| 0x202126c4 | dvser_fn_202126c4 | 21 insns; 0 callees | U |
| 0x20212718 | dvser_dv_disp_buf_acc_20212718 | small accessor on 0x206644bc: b 0x202126c4 [verifier: the earlier name/role offset +0x6f4 was the literal-pool displacement, not a field offset] | U |
| 0x20212728 | dvdata_scif1_txi | SCIF1 TXI: send next byte from 0x20664592 | C |
| 0x202127bc | dvdata_scif5_txi | SCIF5 TXI: send next byte from 0x206645a2 | C |
| 0x20212848 | dvser_fn_20212848 | 22 insns; 2 callees | U |
| 0x202128a0 | dvser_fn_202128a0 | 15 insns; 2 callees | U |
| 0x202128dc | dvser_fn_202128dc | 20 insns; 0 callees | U |
| 0x2021292c | dvser_fn_2021292c | 5 insns; 0 callees | U |
| 0x20212940 | dvser_dvser_cfg_acc_20212940 | small accessor on 0x206645f4: ldrh [28]; ldrh [30] [verifier: the earlier name/role offset +0x4d8 was the literal-pool displacement, not a field offset] | U |
| 0x20212964 | dvser_dvser_cfg_acc_20212964 | small accessor on 0x206645f4: ldrh [40]; ldrh [42] [verifier: the earlier name/role offset +0x4b4 was the literal-pool displacement, not a field offset] | U |
| 0x20212988 | dvser_dvser_cfg_acc_20212988 | small accessor on 0x206645f4: ldrh [52]; ldrh [54] [verifier: the earlier name/role offset +0x490 was the literal-pool displacement, not a field offset] | U |
| 0x202129ac | dvser_dvser_cfg_acc_202129ac | small accessor on 0x206645f4: ldrh [64]; ldrh [66] [verifier: the earlier name/role offset +0x46c was the literal-pool displacement, not a field offset] | U |
| 0x202129d0 | dvser_fn_202129d0 | 15 insns; 0 callees | U |
| 0x20212a0c | dvser_dvser_cfg_acc_20212a0c | small accessor on 0x206645f4: strh [28]; strh [30]; strb [0] [verifier: the earlier name/role offset +0x40c was the literal-pool displacement, not a field offset] | U |
| 0x20212a28 | dvser_dvser_cfg_acc_20212a28 | small accessor on 0x206645f4: strh [40]; strh [42]; strb [4] [verifier: the earlier name/role offset +0x3f0 was the literal-pool displacement, not a field offset] | U |
| 0x20212a44 | dvser_dvser_cfg_acc_20212a44 | small accessor on 0x206645f4: strh [52]; strh [54]; strb [8] [verifier: the earlier name/role offset +0x3d4 was the literal-pool displacement, not a field offset] | U |
| 0x20212a7c | dvser_fn_20212a7c | 13 insns; 0 callees | U |
| 0x20212ab0 | dvser_dvser_cfg2_acc_20212ab0 | small accessor on 0x2066463c: strb [r0, lsl 2]; ldrh [4]; strh [2] [verifier: the earlier name/role offset +0x36c was the literal-pool displacement, not a field offset] | U |
| 0x20212adc | dvser_dvser_cfg2_acc_20212adc | small accessor on 0x2066463c: ldrb [r0, lsl 2] [verifier: the earlier name/role offset +0x340 was the literal-pool displacement, not a field offset] | U |
| 0x20212ae8 | dvser_fn_20212ae8 | 12 insns; 0 callees | U |
| 0x20212b18 | dvser_dvser_cfg_fn_20212b18 | uses dvser_cfg,dvser_cfg2; 48 insns; 0 callees | U |
| 0x20212bd8 | dvser_settings_fn_20212bd8 | uses settings,dvser_cfg; 166 insns; 18 callees | U |
| 0x20212e70 | dvser_settings2_fn_20212e70 | uses settings2; 15 insns; 1 callees | U |
| 0x20212eac | dvser_fn_20212eac | 1 insns; 0 callees | U |
| 0x20212eb0 | dvser_fn_20212eb0 | 7 insns; 0 callees | U |
| 0x20212ecc | dvser_dvser_fn_20212ecc | uses dvser; 18 insns; 0 callees | U |
| 0x20212f14 | dvser_dvser_fn_20212f14 | uses dvser,dvser2; 17 insns; 0 callees | U |
| 0x20212f58 | dvser_fn_20212f58 | 7 insns; 0 callees | U |
| 0x20212f74 | dvser_dvser2_fn_20212f74 | uses dvser2; 31 insns; 3 callees | U |
| 0x20212ff0 | dvser_settings_fn_20212ff0 | uses settings; 22 insns; 1 callees | U |
| 0x20213048 | dvser_settings_fn_20213048 | uses settings,settings2; 17 insns; 0 callees | U |
| 0x2021308c | dvser_settings2_fn_2021308c | uses settings2,dvser,nmea_rx; 113 insns; 5 callees | U |
| 0x20213250 | dvser_dvser_fn_20213250 | uses dvser,settings2; 53 insns; 14 callees | U |
| 0x20213324 | dvser_settings2_fn_20213324 | uses settings2; 45 insns; 0 callees | U |
| 0x202133d8 | dvser_settings2_fn_202133d8 | uses settings2; 16 insns; 1 callees | U |
| 0x20213418 | dvser_settings2_fn_20213418 | uses settings2; 28 insns; 1 callees | U |
| 0x20213488 | dvser_dvser2_fn_20213488 | uses dvser2; 27 insns; 0 callees | U |
| 0x202134f4 | dvser_fn_202134f4 | 39 insns; 5 callees | U |
| 0x20213590 | dvser_fn_20213590 | 21 insns; 1 callees | U |
| 0x202135e4 | dvser_settings2_fn_202135e4 | uses settings2,dvser,dvser2; 315 insns; 18 callees | U |
| 0x20213ad0 | dvser_dvser_fn_20213ad0 | uses dvser; 57 insns; 3 callees | U |
| 0x20213bb4 | dvser_dvser_fn_20213bb4 | uses dvser,dvser2; 74 insns; 9 callees | U |
| 0x20213cdc | dvser_settings_fn_20213cdc | uses settings; 25 insns; 9 callees | U |
| 0x20213d40 | dvser_fn_20213d40 | 20 insns; 0 callees | U |
| 0x20213d90 | dvser_fn_20213d90 | 2 insns; 0 callees | U |
| 0x20213d98 | dvser_dvser_acc_20213d98 | small accessor on 0x20411468, 0x2066567c: ldrb [21]; strb [r1]; and 255; strb [21]; strb [21] [verifier: the earlier name/role offset +0x98 was the literal-pool displacement, not a field offset] | U |
| 0x20213dc8 | dvser_dvser_fn_20213dc8 | uses dvser; 31 insns; 0 callees | U |
| 0x20213e44 | dvser_ser1_q_fn_20213e44 | uses ser1_q; 45 insns; 1 callees | U |
| 0x20213ef8 | dvser_ser1_q_fn_20213ef8 | uses ser1_q; 48 insns; 3 callees | U |
| 0x20213fb8 | dvser_ser5_q_fn_20213fb8 | uses ser5_q; 45 insns; 1 callees | U |
| 0x2021406c | dvser_ser5_q_fn_2021406c | uses ser5_q; 48 insns; 3 callees | U |
| 0x2021412c | dvser_ser1_q_fn_2021412c | uses ser1_q,ser5_q; 17 insns; 1 callees | U |
| 0x20214170 | dvser_ser1_q_fn_20214170 | uses ser1_q; 83 insns; 0 callees | U |
| 0x202142bc | dvser_ser1_q_fn_202142bc | uses ser1_q,nmea_rx; 68 insns; 2 callees | U |
| 0x202143cc | dvser_ser5_q_fn_202143cc | uses ser5_q; 79 insns; 2 callees | U |
| 0x20214508 | dvser_ser1_q_acc_20214508 | small accessor on 0x20665ad4: b 0x202144d4 [verifier: the earlier name/role offset +0x138 was the literal-pool displacement, not a field offset] | U |
| 0x20214510 | dvser_fn_20214510 | 25 insns; 3 callees | U |
| 0x20214574 | dvser_ser5_q_acc_20214574 | small accessor on 0x20665af4: b 0x202144d4 [verifier: the earlier name/role offset +0xd8 was the literal-pool displacement, not a field offset] | U |
| 0x2021457c | dvser_fn_2021457c | 25 insns; 3 callees | U |
| 0x202145e0 | dvser_ser5_q_fn_202145e0 | uses ser5_q,ser1_q; 47 insns; 0 callees | U |
| 0x2021469c | dvser_fn_2021469c | 6 insns; 0 callees | U |
| 0x202146b4 | dvser_dvcall_st_fn_202146b4 | uses dvcall_st; 22 insns; 1 callees | U |
| 0x2021470c | dvser_dvcall_buf2_acc_2021470c | small accessor on 0x20665c08, 0x20411498, 0x20665b70: blx 0x202d9b9e; str [0]; strh [4]; strb [6]; b 0x202e23c0 [verifier: the earlier name/role offset +0xdac was the literal-pool displacement, not a field offset] | U |
| 0x20214740 | dvser_fn_20214740 | 4 insns; 0 callees | U |
| 0x20214750 | dvser_dvcall_st_acc_20214750 | small accessor on 0x20665b54: ldrb [2]; and 1 [verifier: the earlier name/role offset +0xd64 was the literal-pool displacement, not a field offset] | U |
| 0x2021476c | dvcall_dvcall_fn_2021476c | uses dvcall; 30 insns; 1 callees | U |
| 0x202147e4 | dvcall_dvcall_buf2_fn_202147e4 | uses dvcall_buf2; 20 insns; 2 callees | U |
| 0x20214834 | dvcall_dvcall_buf2_fn_20214834 | uses dvcall_buf2,dvcall,settings; 55 insns; 2 callees | U |
| 0x20214910 | dvcall_settings_fn_20214910 | uses settings,dvcall,dvcall_buf; 78 insns; 2 callees | U |
| 0x20214a48 | dvcall_dvcall_buf_fn_20214a48 | uses dvcall_buf; 19 insns; 1 callees | U |
| 0x20214a94 | dvcall_dvcall_fn_20214a94 | uses dvcall; 45 insns; 2 callees | U |
| 0x20214b48 | dvcall_dvcall_acc_20214b48 | small accessor on 0x20411498: ldrb [0]; strb [0] [verifier: the earlier name/role offset +0x97c was the literal-pool displacement, not a field offset] | U |
| 0x20214b64 | dvcall_dvcall_buf2_fn_20214b64 | uses dvcall_buf2,dvcall; 39 insns; 5 callees | U |
| 0x20214c00 | dvcall_settings_fn_20214c00 | uses settings,dvcall_buf2; 26 insns; 2 callees | U |
| 0x20214c68 | dvcall_dvcall_buf_fn_20214c68 | uses dvcall_buf; 49 insns; 0 callees | U |
| 0x20214d2c | dvcall_fn_20214d2c | 8 insns; 0 callees | U |
| 0x20214d4c | dvcall_fn_20214d4c | 6 insns; 0 callees | U |
| 0x20214d64 | dvcall_fn_20214d64 | 15 insns; 0 callees | U |
| 0x20214da0 | dvcall_dvcall_fn_20214da0 | uses dvcall,settings,dvcall_buf2,ui_flags; 108 insns; 11 callees | U |
| 0x20214f50 | dvcall_dvcall_buf2_fn_20214f50 | uses dvcall_buf2,dvcall,dvcall_buf; 39 insns; 1 callees | U |
| 0x20214fec | dvcall_fn_20214fec | 1 insns; 0 callees | U |
| 0x20214ff0 | dvcall_settings_fn_20214ff0 | uses settings,settings3; 27 insns; 0 callees | U |
| 0x2021505c | dvcall_settings_fn_2021505c | uses settings; 23 insns; 2 callees | U |
| 0x202150b8 | dvcall_dvcall_buf2_fn_202150b8 | uses dvcall_buf2; 38 insns; 6 callees | U |
| 0x20215150 | dvcall_set_dvcall_fn_20215150 | uses set_dvcall; 57 insns; 13 callees | U |
| 0x20215234 | dvcall_settings3_fn_20215234 | uses settings3,band_sel; 37 insns; 2 callees | U |
| 0x202152c8 | dvcall_fn_202152c8 | 8 insns; 1 callees | U |
| 0x202152e8 | dvcall_fn_202152e8 | 7 insns; 0 callees | U |
| 0x20215304 | dvcall_set_dvcall_fn_20215304 | uses set_dvcall; 130 insns; 13 callees | U |
| 0x2021550c | dvcall_fn_2021550c | 8 insns; 1 callees | U |
| 0x2021552c | dvcall_settings3_fn_2021552c | uses settings3,band_sel,ui_flags; 179 insns; 22 callees | U |
| 0x202157f8 | dvcall_dvcall_st_acc_202157f8 | small accessor on 0x20411416, 0x20665b54: strb [r2]; strb [r2]; strb [1] [verifier: the earlier name/role offset +0xe80 was the literal-pool displacement, not a field offset] | U |
| 0x20215824 | dvcall_fn_20215824 | 4 insns; 0 callees | U |
| 0x20215834 | dvcall_fn_20215834 | 34 insns; 5 callees | U |
| 0x202158bc | dvcall_set_dvcall_fn_202158bc | uses set_dvcall; 82 insns; 13 callees | U |
| 0x20215a04 | dvcall_fn_20215a04 | 8 insns; 1 callees | U |
| 0x20215a24 | dvcall_fn_20215a24 | 10 insns; 1 callees | U |
| 0x20215a4c | dvcall_fn_20215a4c | 1 insns; 0 callees | U |
| 0x20215a50 | dvcall_fn_20215a50 | 22 insns; 5 callees | U |
| 0x20215aa8 | dvcall_fn_20215aa8 | 14 insns; 0 callees | U |
| 0x20215ae0 | dvcall_fn_20215ae0 | 24 insns; 7 callees | U |
| 0x20215b40 | dvcall_fn_20215b40 | 1 insns; 0 callees | U |
| 0x20215b44 | dvcall_fn_20215b44 | 40 insns; 8 callees | U |
| 0x20215be4 | dvcall_fn_20215be4 | 15 insns; 1 callees | U |
| 0x20215c20 | dvcall_fn_20215c20 | 13 insns; 1 callees | U |
| 0x20215c54 | dvcall_fn_20215c54 | 1 insns; 0 callees | U |
| 0x20215c58 | dvcall_fn_20215c58 | 28 insns; 8 callees | U |
| 0x20215cc8 | dvcall_settings_fn_20215cc8 | uses settings,settings3,band_sel; 32 insns; 2 callees | U |
| 0x20215d48 | dvcall_fn_20215d48 | 19 insns; 2 callees | U |
| 0x20215d94 | dvcall_fn_20215d94 | 22 insns; 3 callees | U |
| 0x20215dec | dvcall_fn_20215dec | 16 insns; 1 callees | U |
| 0x20215e2c | dvcall_fn_20215e2c | 13 insns; 1 callees | U |
| 0x20215e60 | dvcall_dvcall_st_fn_20215e60 | uses dvcall_st,ui_flags; 74 insns; 13 callees | U |
| 0x20215f88 | dvcall_dvcall_st_fn_20215f88 | uses dvcall_st; 29 insns; 6 callees | U |
| 0x20215ffc | dvcall_fn_20215ffc | 5 insns; 3 callees | U |
| 0x20216010 | dvcall_set_dvcall_st_b | writes dvcall_st+0xb accessor | I |
| 0x2021602c | dvcall_fn_2021602c | 14 insns; 0 callees | U |
| 0x20216064 | dvcall_fn_20216064 | 7 insns; 0 callees | U |
| 0x20216080 | dvcall_set_dvcall_fn_20216080 | uses set_dvcall; 19 insns; 2 callees | U |
| 0x202160cc | dvcall_set_dvcall_fn_202160cc | uses set_dvcall; 28 insns; 2 callees | U |
| 0x2021613c | dvcall_set_dvcall_fn_2021613c | uses set_dvcall,settings3; 238 insns; 20 callees | U |
| 0x202164f4 | dvcall_set_dvcall_fn_202164f4 | uses set_dvcall,settings3; 31 insns; 1 callees | U |
| 0x20216570 | dvcall_set_dvcall_fn_20216570 | uses set_dvcall; 76 insns; 18 callees | U |
| 0x202166a0 | dvcall_fn_202166a0 | 24 insns; 4 callees | U |
| 0x20216700 | dvcall_fn_20216700 | 1 insns; 0 callees | U |
| 0x20216704 | dvcall_fn_20216704 | 34 insns; 7 callees | U |
| 0x2021678c | dvcall_fn_2021678c | 26 insns; 7 callees | U |
| 0x202167f4 | dvcall_fn_202167f4 | 4 insns; 0 callees | U |
| 0x20216804 | dvcall_fn_20216804 | 4 insns; 0 callees | U |
| 0x20216814 | dvcall_fn_20216814 | 4 insns; 0 callees | U |
| 0x20216824 | dvcall_fn_20216824 | 21 insns; 2 callees | U |
| 0x20216878 | dvcall_fn_20216878 | 22 insns; 6 callees | U |
| 0x202168d0 | dvcall_fn_202168d0 | 4 insns; 0 callees | U |
| 0x202168e0 | dvcall_fn_202168e0 | 128 insns; 6 callees | U |
| 0x20216ae0 | dvcall_set_dvcall_fn_20216ae0 | uses set_dvcall,settings; 97 insns; 18 callees | U |
| 0x20216c64 | dvcall_dvcall_buf_acc_20216c64 | small accessor on 0x20665b70: strb [72] [verifier: the earlier name/role offset +0xad4 was the literal-pool displacement, not a field offset] | U |
| 0x20216c80 | dvcall_fn_20216c80 | 11 insns; 2 callees | U |
| 0x20216cac | dvcall_set_dvcall_fn_20216cac | uses set_dvcall; 24 insns; 2 callees | U |
| 0x20216d0c | dvcall_set_dvcall_fn_20216d0c | uses set_dvcall; 24 insns; 2 callees | U |
| 0x20216d6c | dvcall_set_dvcall_fn_20216d6c | uses set_dvcall; 25 insns; 2 callees | U |
| 0x20216dd0 | dvcall_set_dvcall_fn_20216dd0 | uses set_dvcall; 23 insns; 1 callees | U |
| 0x20216e2c | dvcall_set_dvcall_fn_20216e2c | uses set_dvcall; 35 insns; 5 callees | U |
| 0x20216eb8 | dvcall_set_dvcall_fn_20216eb8 | uses set_dvcall; 16 insns; 1 callees | U |
| 0x20216ef8 | dvcall_set_dvcall_fn_20216ef8 | uses set_dvcall; 31 insns; 3 callees | U |
| 0x20216f74 | dvcall_set_dvcall_fn_20216f74 | uses set_dvcall; 63 insns; 9 callees | U |
| 0x20217070 | dvcall_set_dvcall_fn_20217070 | uses set_dvcall,band_sel,settings3; 138 insns; 31 callees | U |
| 0x20217298 | dvcall_settings3_fn_20217298 | uses settings3,band_sel; 61 insns; 7 callees | U |
| 0x2021738c | dvcall_fn_2021738c | 9 insns; 1 callees | U |
| 0x202173b0 | dvcall_fn_202173b0 | 9 insns; 1 callees | U |
| 0x202173d4 | dvcall_fn_202173d4 | 11 insns; 1 callees | U |
| 0x20217400 | dvcall_dvcall_st_acc_20217400 | small accessor on 0x20665b54: strb [r0]; strb [1] [verifier: the earlier name/role offset +0x344 was the literal-pool displacement, not a field offset] | U |
| 0x20217420 | dvcall_dvcall_st_fn_20217420 | uses dvcall_st,settings; 66 insns; 7 callees | U |
| 0x20217528 | dvcall_fn_20217528 | 4 insns; 0 callees | U |
| 0x20217538 | dvcall_fn_20217538 | 8 insns; 0 callees | U |
| 0x20217558 | dvcall_dvcall_buf_fn_20217558 | uses dvcall_buf; 21 insns; 0 callees | U |
| 0x202175ac | dvcall_fn_202175ac | 1 insns; 0 callees | U |
| 0x202175b0 | dvcall_dvcall_buf_fn_202175b0 | uses dvcall_buf; 26 insns; 2 callees | U |
| 0x20217618 | dvcall_fn_20217618 | 1 insns; 0 callees | U |
| 0x2021761c | dvcall_dvcall_buf_fn_2021761c | uses dvcall_buf; 29 insns; 1 callees | U |
| 0x20217690 | dvcall_dvcall_buf_acc_20217690 | small accessor on 0x20665b70: bl 0x2021761c; strb [1] [verifier: the earlier name/role offset +0x98 was the literal-pool displacement, not a field offset] | U |
| 0x202176c0 | dvcall_set_dvcall_fn_202176c0 | uses set_dvcall; 42 insns; 7 callees | U |
| 0x20217768 | dvcall_fn_20217768 | 34 insns; 5 callees | U |
| 0x202177f0 | dvcall_fn_202177f0 | 21 insns; 2 callees | U |
| 0x20217844 | dvcall_fn_20217844 | 20 insns; 3 callees | U |
| 0x20217894 | dvcall_fn_20217894 | 33 insns; 5 callees | U |
| 0x20217918 | dvcall_fn_20217918 | 47 insns; 7 callees | U |
| 0x202179d4 | dvcall_fn_202179d4 | 44 insns; 6 callees | U |
| 0x20217a84 | dvcall_fn_20217a84 | 127 insns; 15 callees | U |
| 0x20217c80 | dvcall_settings_fn_20217c80 | uses settings; 22 insns; 2 callees | U |
| 0x20217cd8 | dvcall_get_settings_1 | reads settings+0x1 accessor | I |
| 0x20217cf4 | dvcall_dvcall_buf_fn_20217cf4 | uses dvcall_buf; 114 insns; 10 callees | U |
| 0x20217ebc | dvcall_fn_20217ebc | 99 insns; 12 callees | U |
| 0x20218048 | dvcall_dvcall_buf2_acc_20218048 | small accessor on 0x20665c08: ldr [16]; ldrb [r1, lsl 2]; ldrb [122] [verifier: the earlier name/role offset +0xb2c was the literal-pool displacement, not a field offset] | U |
| 0x20218080 | dvcall_fn_20218080 | 104 insns; 9 callees | U |
| 0x20218220 | dvcall_get_dvcall_buf_48 | reads dvcall_buf+0x48 accessor | I |
| 0x2021823c | dvcall_ui_flags_fn_2021823c | uses ui_flags,settings; 130 insns; 25 callees | U |
| 0x20218444 | dvcall_fn_20218444 | 1 insns; 0 callees | U |
| 0x20218448 | dvcall_fn_20218448 | 2 insns; 0 callees | U |
| 0x20218450 | dvcall_fn_20218450 | 1 insns; 0 callees | U |
| 0x20218454 | dvcall_fn_20218454 | 1 insns; 0 callees | U |
| 0x20218458 | dvcall_fn_20218458 | 1 insns; 0 callees | U |
| 0x2021845c | dvcall_fn_2021845c | 7 insns; 0 callees | U |
| 0x20218478 | dvcall_fn_20218478 | 7 insns; 0 callees | U |
| 0x20218494 | dvcall_fn_20218494 | 47 insns; 6 callees | U |
| 0x20218550 | dvcall_fn_20218550 | 1 insns; 0 callees | U |
| 0x20218554 | dvcall_fn_20218554 | 1 insns; 0 callees | U |
| 0x20218558 | dvcall_fn_20218558 | 1 insns; 0 callees | U |
| 0x2021855c | dvcall_fn_2021855c | 24 insns; 2 callees | U |
| 0x202185bc | dvcall_dvcall_fn_202185bc | uses dvcall,settings,dvcall_buf2; 37 insns; 0 callees | U |
| 0x20218650 | dvcall_fn_20218650 | 15 insns; 0 callees | U |
| 0x2021868c | dvcall_settings_fn_2021868c | uses settings,dvcall_buf; 38 insns; 3 callees | U |
| 0x20218724 | dvcall_fn_20218724 | 4 insns; 0 callees | U |
| 0x20218734 | dvcall_dvcall_buf_fn_20218734 | uses dvcall_buf; 60 insns; 2 callees | U |
| 0x20218824 | dvcall_fn_20218824 | 6 insns; 0 callees | U |
| 0x2021883c | dvcall_fn_2021883c | 4 insns; 0 callees | U |
| 0x2021884c | dvcall_fn_2021884c | 7 insns; 0 callees | U |
| 0x20218868 | dvcall_fn_20218868 | 1 insns; 0 callees | U |
| 0x2021886c | dvcall_fn_2021886c | 1 insns; 0 callees | U |
| 0x20218870 | dvcall_fn_20218870 | 1 insns; 0 callees | U |
| 0x20218874 | dvcall_fn_20218874 | 1 insns; 0 callees | U |
| 0x20218878 | dvcall_fn_20218878 | 1 insns; 0 callees | U |
| 0x2021887c | dvcall_fn_2021887c | 1 insns; 0 callees | U |
| 0x20218880 | dvcall_fn_20218880 | 1 insns; 0 callees | U |
| 0x20218884 | dvcall_settings_fn_20218884 | uses settings,settings3,band_sel; 20 insns; 0 callees | U |
| 0x202188d4 | dvcall_fn_202188d4 | 23 insns; 2 callees | U |
| 0x20218930 | dvcall_settings_fn_20218930 | uses settings,settings3,band_sel; 22 insns; 0 callees | U |
| 0x20218988 | dvcall_fn_20218988 | 1 insns; 0 callees | U |
| 0x2021898c | dvcall_fn_2021898c | 16 insns; 1 callees | U |
| 0x202189cc | dvcall_set_dvcall_fn_202189cc | uses set_dvcall; 144 insns; 23 callees | U |
| 0x20218c0c | dvcall_fn_20218c0c | 2 insns; 0 callees | U |
| 0x20218c14 | dvcall_fn_20218c14 | 1 insns; 0 callees | U |
| 0x20218c18 | dvcall_fn_20218c18 | 1 insns; 0 callees | U |
| 0x20218c1c | dvcall_fn_20218c1c | 1 insns; 0 callees | U |
| 0x20218c20 | dvcall_fn_20218c20 | 1 insns; 0 callees | U |
| 0x20218c24 | dvcall_fn_20218c24 | 1 insns; 0 callees | U |
| 0x20218c28 | dvcall_fn_20218c28 | 2 insns; 0 callees | U |
| 0x20218c30 | dvcall_fn_20218c30 | 10 insns; 0 callees | U |
| 0x20218c58 | dvcall_fn_20218c58 | 27 insns; 3 callees | U |
| 0x20218cc4 | dvcall_fn_20218cc4 | 20 insns; 2 callees | U |
| 0x20218d14 | dvcall_fn_20218d14 | 4 insns; 1 callees | U |
| 0x20218d24 | dvcall_fn_20218d24 | 15 insns; 1 callees | U |
| 0x20218d60 | dvcall_fn_20218d60 | 10 insns; 1 callees | U |
| 0x20218d88 | dvcall_fn_20218d88 | 19 insns; 3 callees | U |
| 0x20218dd4 | dvcall_fn_20218dd4 | 21 insns; 3 callees | U |
| 0x20218e28 | dvcall_fn_20218e28 | 19 insns; 3 callees | U |
| 0x20218e74 | dvcall_fn_20218e74 | 19 insns; 3 callees | U |
| 0x20218ec0 | dvcall_fn_20218ec0 | 15 insns; 2 callees | U |
| 0x20218efc | dvcall_fn_20218efc | 15 insns; 2 callees | U |
| 0x20218f38 | dvcall_fn_20218f38 | 11 insns; 2 callees | U |
| 0x20218f64 | dvcall_fn_20218f64 | 4 insns; 1 callees | U |
| 0x20218f74 | dvcall_fn_20218f74 | 32 insns; 2 callees | U |
| 0x20218ff4 | dvcall_fn_20218ff4 | 19 insns; 1 callees | U |
| 0x20219040 | dvcall_fn_20219040 | 6 insns; 0 callees | U |
| 0x20219058 | dvcall_fn_20219058 | 15 insns; 1 callees | U |
| 0x20219094 | dvcall_fn_20219094 | 15 insns; 1 callees | U |
| 0x202190d0 | dvcall_fn_202190d0 | 19 insns; 1 callees | U |
| 0x2021911c | dvcall_fn_2021911c | 6 insns; 0 callees | U |
| 0x20219134 | dvcall_fn_20219134 | 25 insns; 4 callees | U |
| 0x20219198 | dvcall_fn_20219198 | 19 insns; 3 callees | U |
| 0x202191e4 | dvcall_fn_202191e4 | 28 insns; 3 callees | U |
| 0x20219254 | dvcall_fn_20219254 | 12 insns; 1 callees | U |
| 0x20219284 | dvcall_fn_20219284 | 6 insns; 0 callees | U |
| 0x2021929c | dvcall_fn_2021929c | 1 insns; 0 callees | U |
| 0x202192a0 | dvcall_dvcall_st_fn_202192a0 | uses dvcall_st; 32 insns; 3 callees | U |
| 0x20219320 | dvcall_settings_fn_20219320 | uses settings,dvcall_st,ui_flags; 80 insns; 12 callees | U |
| 0x20219460 | dvcall_fn_20219460 | 8 insns; 1 callees | U |
| 0x20219480 | dvcall_dvcall_st_acc_20219480 | small accessor on 0x20665b54: ldrb [r0] [verifier: the earlier name/role offset +0x618 was the literal-pool displacement, not a field offset] | U |
| 0x202194a8 | dvcall_fn_202194a8 | 83 insns; 9 callees | U |
| 0x202195f4 | dvcall_fn_202195f4 | 10 insns; 1 callees | U |
| 0x2021961c | dvcall_fn_2021961c | 62 insns; 5 callees | U |
| 0x20219714 | dvcall_fn_20219714 | 117 insns; 14 callees | U |
| 0x202198e8 | dvcall_fn_202198e8 | 1 insns; 0 callees | U |
| 0x202198ec | dvcall_get_settings3 | reads settings3+0x0 accessor | I |
| 0x2021990c | dvcall_fn_2021990c | 23 insns; 1 callees | U |
| 0x20219968 | dvcall_fn_20219968 | 17 insns; 1 callees | U |
| 0x202199ac | dvcall_settings3_fn_202199ac | uses settings3,band_sel; 80 insns; 3 callees | U |
| 0x20219aec | dvcall_fn_20219aec | 29 insns; 3 callees | U |
| 0x20219b60 | dvcall_fn_20219b60 | 1 insns; 0 callees | U |
| 0x20219b64 | dvcall_fn_20219b64 | 1 insns; 0 callees | U |
| 0x20219b68 | dvcall_get_settings3_9b68 | reads settings3+0x0 accessor | I |
| 0x20219b88 | dvcall_fn_20219b88 | 1 insns; 0 callees | U |
| 0x20219b8c | dvcall_fn_20219b8c | 1 insns; 0 callees | U |
| 0x20219b90 | dvcall_dvcall_buf_fn_20219b90 | uses dvcall_buf; 46 insns; 1 callees | U |
| 0x20219c48 | dvcall_dvcall_buf_fn_20219c48 | uses dvcall_buf; 17 insns; 1 callees | U |
| 0x20219c8c | dvcall_fn_20219c8c | 25 insns; 4 callees | U |
| 0x20219cf0 | dvcall_fn_20219cf0 | 31 insns; 5 callees | U |
| 0x20219d6c | dvcall_fn_20219d6c | 8 insns; 1 callees | U |
| 0x20219d8c | dvcall_fn_20219d8c | 17 insns; 2 callees | U |
| 0x20219dd0 | dvcall_fn_20219dd0 | 9 insns; 1 callees | U |
| 0x20219df4 | dvcall_dvcall_buf2_fn_20219df4 | uses dvcall_buf2; 19 insns; 1 callees | U |
| 0x20219e40 | dvcall_fn_20219e40 | 61 insns; 19 callees | U |
| 0x20219f34 | dvcall_fn_20219f34 | 51 insns; 13 callees | U |
| 0x2021a000 | dvcall_ui_flags_fn_2021a000 | uses ui_flags; 19 insns; 3 callees | U |
| 0x2021a04c | dvcall_fn_2021a04c | 22 insns; 6 callees | U |
| 0x2021a0a4 | dvcall_dvcall_st_fn_2021a0a4 | uses dvcall_st; 41 insns; 4 callees | U |
| 0x2021a148 | dvcall_settings_fn_2021a148 | uses settings,dvcall_st,ui_flags; 57 insns; 7 callees | U |
| 0x2021a22c | dvcall_dvcall_st_fn_2021a22c | uses dvcall_st; 45 insns; 5 callees | U |
| 0x2021a2e0 | dvcall_settings_fn_2021a2e0 | uses settings,dvcall_st,ui_flags; 64 insns; 7 callees | U |
| 0x2021a3e0 | dvcall_fn_2021a3e0 | 116 insns; 18 callees | U |
| 0x2021a5b0 | dvcall_dvcall_st_fn_2021a5b0 | uses dvcall_st; 57 insns; 10 callees | U |
| 0x2021a694 | dvcall_dvcall_buf_fn_2021a694 | uses dvcall_buf; 50 insns; 16 callees | U |
| 0x2021a75c | dvcall_dvcall_buf_fn_2021a75c | uses dvcall_buf; 57 insns; 18 callees | U |
| 0x2021a840 | dvcall_dvcall_buf_fn_2021a840 | uses dvcall_buf,dvcall; 77 insns; 24 callees | U |
| 0x2021a974 | dvcall_fn_2021a974 | 15 insns; 2 callees | U |
| 0x2021a9b0 | dvcall_fn_2021a9b0 | 15 insns; 2 callees | U |
| 0x2021a9ec | dvcall_fn_2021a9ec | 9 insns; 1 callees | U |
| 0x2021aa10 | dvcall_fn_2021aa10 | 2 insns; 0 callees | U |
| 0x2021aa18 | dvcall_fn_2021aa18 | 2 insns; 0 callees | U |
| 0x2021aa20 | dvcall_fn_2021aa20 | 2 insns; 0 callees | U |
| 0x2021aa28 | dvcall_dvcall_buf2_fn_2021aa28 | uses dvcall_buf2; 17 insns; 1 callees | U |
| 0x2021aa6c | dvcall_dvcall_buf_fn_2021aa6c | uses dvcall_buf; 17 insns; 1 callees | U |
| 0x2021aab0 | dvcall_dvcall_fn_2021aab0 | uses dvcall; 21 insns; 2 callees | U |
| 0x2021ab04 | dvcall_set_dvcall_buf2_7b | writes dvcall_buf2+0x7b accessor | I |
| 0x2021ab38 | dvcall_dvcall_acc_2021ab38 | small accessor on 0x20411498: ldrb [0] [verifier: the earlier name/role offset +0x2d0 was the literal-pool displacement, not a field offset] | U |
| 0x2021ab60 | dvcall_set_dvcall_buf2_7b_ab60 | writes dvcall_buf2+0x7b accessor | I |
| 0x2021ab90 | dvcall_dvcall_buf2_fn_2021ab90 | uses dvcall_buf2,dvcall,settings; 35 insns; 0 callees | U |
| 0x2021ac1c | dvcall_settings_fn_2021ac1c | uses settings; 40 insns; 5 callees | U |
| 0x2021acbc | dvcall_fn_2021acbc | 6 insns; 1 callees | U |
| 0x2021acd4 | dvcall_fn_2021acd4 | 1 insns; 0 callees | U |
| 0x2021acd8 | dvcall_set_dvcall_fn_2021acd8 | uses set_dvcall; 39 insns; 9 callees | U |
| 0x2021ad74 | dvcall_fn_2021ad74 | 9 insns; 2 callees | U |
| 0x2021ad98 | dvcall_fn_2021ad98 | 12 insns; 1 callees | U |
| 0x2021adc8 | dvcall_get_settings_1_adc8 | reads settings+0x1 accessor | I |
| 0x2021adf4 | dvcall_fn_2021adf4 | 12 insns; 1 callees | U |
| 0x2021ae24 | dvcall_fn_2021ae24 | 11 insns; 2 callees | U |
| 0x2021ae50 | dvcall_settings_fn_2021ae50 | uses settings; 26 insns; 3 callees | U |
| 0x2021aeb8 | dvcall_settings_fn_2021aeb8 | uses settings; 18 insns; 2 callees | U |
| 0x2021af00 | dvcall_settings2_fn_2021af00 | uses settings2,settings,set_dvcall,ui_flags; 134 insns; 7 callees | U |
| 0x2021b118 | dvgw_fn_2021b118 | 29 insns; 4 callees | U |
| 0x2021b18c | dvgw_settings_fn_2021b18c | uses settings,settings3,band_sel; 75 insns; 5 callees | U |
| 0x2021b2b8 | dvgw_fn_2021b2b8 | 9 insns; 1 callees | U |
| 0x2021b2dc | dvgw_fn_2021b2dc | 34 insns; 2 callees | U |
| 0x2021b364 | dvgw_fn_2021b364 | 22 insns; 1 callees | U |
| 0x2021b3bc | dvgw_fn_2021b3bc | 14 insns; 0 callees | U |
| 0x2021b3f4 | dvgw_fn_2021b3f4 | 27 insns; 1 callees | U |
| 0x2021b460 | dvgw_get_set_dvcall | reads set_dvcall+0x0 accessor | I |
| 0x2021b494 | dvgw_set_dvcall_fn_2021b494 | uses set_dvcall; 30 insns; 5 callees | U |
| 0x2021b50c | dvgw_set_dvcall_fn_2021b50c | uses set_dvcall; 35 insns; 5 callees | U |
| 0x2021b598 | dvgw_fn_2021b598 | 8 insns; 1 callees | U |
| 0x2021b5b8 | dvgw_get_setting_05 | 0x20410605[i] | C |
| 0x2021b5c4 | dvgw_fn_2021b5c4 | 12 insns; 1 callees | U |
| 0x2021b5f4 | dvgw_setting_5fa_bit7 | 0x204105fa bit7 | C |
| 0x2021b604 | dvgw_fn_2021b604 | 3 insns; 0 callees | U |
| 0x2021b610 | dvgw_gateway_is_internal | 1 if 0x2048145c==0 | I |
| 0x2021b630 | dvgw_gw_fn_2021b630 | uses gw; 23 insns; 3 callees | U |
| 0x2021b68c | dv_get_gw_mode | 0x2047f2f8+band: 0 normal, 1 terminal, 2 access point | I |
| 0x2021b69c | dvgw_gw_fn_2021b69c | uses gw,settings,settings3; 95 insns; 21 callees | U |
| 0x2021b818 | dv_set_gw_mode | set mode byte, mark settings dirty (0x204799dc+0x3b) | C |
| 0x2021b834 | dvgw_gw_fn_2021b834 | uses gw,settings; 107 insns; 26 callees | U |
| 0x2021b9e0 | dvgw_fn_2021b9e0 | 7 insns; 0 callees | U |
| 0x2021b9fc | dvgw_gw_fn_2021b9fc | uses gw; 34 insns; 5 callees | U |
| 0x2021ba84 | dvgw_gw_acc_2021ba84 | small accessor on 0x204114a0: bl 0x2023c670; bl 0x2023ce48; bl 0x2023c638; strb [7] [verifier: the earlier name/role offset +0x974 was the literal-pool displacement, not a field offset] | U |
| 0x2021babc | dvgw_fn_2021babc | 9 insns; 1 callees | U |
| 0x2021bae0 | dvgw_gw_flags_acc_2021bae0 | small accessor on 0x204114ad: bl 0x2021b68c; ldrb [0]; ubfx 5, 1 [verifier: the earlier name/role offset +0x950 was the literal-pool displacement, not a field offset] | U |
| 0x2021bb08 | dvgw_fn_2021bb08 | 12 insns; 1 callees | U |
| 0x2021bb38 | dvgw_fn_2021bb38 | 1 insns; 0 callees | U |
| 0x2021bb3c | dvgw_gw_flags_fn_2021bb3c | uses gw_flags; 18 insns; 1 callees | U |
| 0x2021bb84 | dvgw_gw_fn_2021bb84 | uses gw,settings; 24 insns; 5 callees | U |
| 0x2021bbe4 | dvgw_gw_fn_2021bbe4 | uses gw,settings; 29 insns; 3 callees | U |
| 0x2021bc58 | dvgw_fn_2021bc58 | 20 insns; 3 callees | U |
| 0x2021bca8 | dvgw_gw_flags_fn_2021bca8 | uses gw_flags; 21 insns; 2 callees | U |
| 0x2021bcfc | dvgw_fn_2021bcfc | 16 insns; 2 callees | U |
| 0x2021bd3c | dvgw_fn_2021bd3c | 26 insns; 4 callees | U |
| 0x2021bda4 | dvgw_gw_fn_2021bda4 | uses gw; 22 insns; 3 callees | U |
| 0x2021bdfc | dvgw_gw_flags_acc_2021bdfc | small accessor on 0x204114ad: ldrb [0]; bic 4; strb [0] [verifier: the earlier name/role offset +0x648 was the literal-pool displacement, not a field offset] | U |
| 0x2021be10 | dvgw_get_flag_ad_b2 | 0x204114ad bit2 | C |
| 0x2021be20 | dvgw_on_rx_header | copy received header to 0x20665d50 for forwarding to gateway | C |
| 0x2021be50 | dvgw_send | path!=0 -> internal gateway 0x2023c760; else copy to 0x20665ded and start SCIF5 TX | C |
| 0x2021be58 | dvgw_gw_fn_2021be58 | uses gw; 37 insns; 3 callees | U |
| 0x2021beec | dvgw_tx_model_name | send 09 01 'IC-9700' FF | C |
| 0x2021bf10 | dvgw_tx_03_03 | send 03 03 b FF (reply to 02 02) | C |
| 0x2021bf54 | dvgw_tx_04_04 | send 04 04 bits 00 FF (status) | C |
| 0x2021bfac | dvgw_tx_0b_06 | send 0B 06 flag CALL8 FF | C |
| 0x2021c010 | dvgw_tx_03_0a | send 03 0A b FF | C |
| 0x2021c054 | dvgw_tx_header | send 2C 10 + 42-byte RX header + FF | C |
| 0x2021c0a4 | dvgw_tx_frame | send 10 12 + 14-byte DV frame + FF | C |
| 0x2021c0f4 | dvgw_tx_03_15 | send 03 15 00 FF | C |
| 0x2021c134 | dvgw_tx_header_ack | send 03 21 b FF (ack of 29 20) | C |
| 0x2021c1cc | dvgw_tx_04_17 | send 04 17 seq b FF | C |
| 0x2021c23c | dvgw_tx_frame_ack | send 04 23 seq b FF (ack of 10 22) | C |
| 0x2021c2a4 | dvgw_tx_room | send 03 25 n FF, n = DSP free queue slots | C |
| 0x2021c2e8 | dvgw_rx_from_radio_pump | forward RX header/frames from DSP to gateway | I |
| 0x2021c480 | dvgw_poll_qheader | forward queue header event | I |
| 0x2021c4c4 | dvgw_poll_rx_frame | forward op60 frame | I |
| 0x2021c524 | dvgw_poll_qa | queue A frame/ack handling | I |
| 0x2021c6d4 | dvgw_poll_qb | queue B frame/ack handling | I |
| 0x2021c7a8 | dvgw_set_gw_5 | writes gw+0x5 accessor | I |
| 0x2021c7d4 | dvgw_tx_busy | SCIF5 TDFE/TEND check or internal path busy | C |
| 0x2021c830 | dvgw_cmd_0200 | PC 02 00: request model name | C |
| 0x2021c844 | dvgw_cmd_0202 | PC 02 02: request 03 03 reply | C |
| 0x2021c858 | dvgw_disconnect | link down handling | I |
| 0x2021c894 | dvgw_set_connected | record connection state and call sign | I |
| 0x2021c930 | dvgw_cmd_0307 | PC 03 07 x: link state x&3; UI messages 40/41 | C |
| 0x2021ca04 | dvgw_fn_2021ca04 | 4 insns; 0 callees | U |
| 0x2021ca14 | dvgw_link_timeout_check | connection timeout using table 0x203c799e | I |
| 0x2021ca94 | dvgw_link_supervise | link supervision, retries | I |
| 0x2021cb50 | dvgw_holepunch_timer | timers 300/36000 calling 0x202463d4/0x2024645c (internal GW) | I |
| 0x2021cbe4 | dvgw_cmd_2914 | PC 29 14: header for queue B -> 29 76 | C |
| 0x2021cc34 | dvgw_cmd_1016 | PC 10 16: frame for queue B (double-buffered) | C |
| 0x2021cd58 | dvgw_cmd_2920 | PC 29 20: header; terminal mode -> own TX header fields, AP -> 29 74 | C |
| 0x2021ce38 | dvgw_cmd_1022 | PC 10 22: DV frame -> 10 70 queue A; ack 04 23 | C |
| 0x2021cfd4 | dvgw_cmd_0224 | PC 02 24: queue room query -> DSP 02 72 | C |
| 0x2021cfd8 | dvgw_rx_dispatch | dispatch on (L<<8)/op of received frame | C |
| 0x2021d068 | dvgw_rx_byte | frame assembler: FF FF FF sync, length 2..0x2E, terminator FF | C |
| 0x2021d1a0 | dvgw_tx_raw_chunk | send up to 40 bytes from a raw buffer | I |
| 0x2021d1fc | dvgw_get_pending | 0x204114a1 | C |
| 0x2021d208 | dvgw_rx_ring_drain | drain 200-byte RX ring 0x20665a04 into dvgw_rx_byte | C |
| 0x2021d278 | dvgw_tx_pump | send pending reply frames in priority order | C |
| 0x2021d3c4 | dvgw_fn_2021d3c4 | 5 insns; 0 callees | U |
| 0x2021d3d8 | dvgw_mode_task | terminal/AP mode state machine | I |
| 0x2021d594 | dvgw_fn_2021d594 | 38 insns; 0 callees | U |
| 0x2021d62c | dvgw_mode_task_b | mode task part | U |
| 0x2021d6e8 | dvgw_fn_2021d6e8 | 7 insns; 0 callees | U |
| 0x2021d704 | dvgw_gw_acc_2021d704 | small accessor on 0x204114a0: strb [10] [verifier: the earlier name/role offset +0xbd4 was the literal-pool displacement, not a field offset] | U |
| 0x2021d714 | dvgw_fn_2021d714 | 54 insns; 6 callees | U |
| 0x2021d7ec | dvgw_mode_task_c | mode task part (UI states 199..201) | U |
| 0x2021dc08 | dvgw_tick | gateway tick from main loop 0x200b8e78 | C |
| 0x2021dc48 | dvgw_get_band | 0x204114a5: band used by terminal/AP | C |
| 0x2021dc54 | dvgw_make_gw_callsign | copy the 8-byte setting 0x2048149d (Terminal/AP Call sign by menu position, not MY) into two buffers, the second with 8th char 'G'; called only from internal-gateway code 0x20234c94 [verifier] | C |
| 0x2021dc84 | dvgw_gw_fn_2021dc84 | uses gw; 55 insns; 2 callees | U |
| 0x2021dd60 | dvgw_gw_fn_2021dd60 | uses gw; 41 insns; 3 callees | U |
| 0x2021de04 | dvgw_gw_fn_2021de04 | uses gw,gw_flags; 48 insns; 2 callees | U |
| 0x2021dec4 | dvgw_fn_2021dec4 | 5 insns; 0 callees | U |
| 0x2021ded8 | dvgw_fn_2021ded8 | 16 insns; 2 callees | U |
| 0x2021df18 | dvgw_fn_2021df18 | 15 insns; 1 callees | U |
| 0x2021df54 | dvgw_gw_acc_2021df54 | small accessor on 0x204114a0: ldrb [2] [verifier: the earlier name/role offset +0x384 was the literal-pool displacement, not a field offset] | U |
| 0x2021df60 | dvgw_gw_fn_2021df60 | uses gw; 19 insns; 1 callees | U |
| 0x2021dfac | dvgw_scif5_txi | SCIF5 TXI handler in gateway mode | C |
| 0x2021e030 | gps_fn_2021e030 | 13 insns; 1 callees | U |
| 0x2021e064 | gps_settings_fn_2021e064 | uses settings,gw,ui_flags; 188 insns; 11 callees | U |
| 0x2021e354 | gps_set_gw_9 | writes gw+0x9 accessor | I |
| 0x2021e37c | gps_get_gw_flags_4 | reads gw_flags+0x4 accessor | I |
| 0x2021e38c | gps_get_gw_flags_4_e38c | reads gw_flags+0x4 accessor | I |
| 0x2021e39c | gps_get_gw_9 | reads gw+0x9 accessor | I |
| 0x2021e3a8 | gps_set_gw_1c | writes gw+0x1c accessor | I |
| 0x2021e3c0 | gps_fn_2021e3c0 | 24 insns; 1 callees | U |
| 0x2021e420 | gps_gps_pos_acc_2021e420 | small accessor on 0x203c7a20, 0x20668088: b 0x202e23d0 [verifier: the earlier name/role offset +0x534 was the literal-pool displacement, not a field offset] | U |
| 0x2021e440 | gps_fn_2021e440 | 2 insns; 0 callees | U |
| 0x2021e448 | gps_fn_2021e448 | 20 insns; 0 callees | U |
| 0x2021e498 | gps_fn_2021e498 | 5 insns; 0 callees | U |
| 0x2021e4ac | gps_gps_flags_acc_2021e4ac | small accessor on 0x204114cf: strb [0]; strb [1]; ldrb [0]; bic 1; bic 2; bic 4 [verifier: the earlier name/role offset +0x4b8 was the literal-pool displacement, not a field offset] | U |
| 0x2021e4dc | gps_fn_2021e4dc | 23 insns; 1 callees | U |
| 0x2021e538 | gps_fn_2021e538 | 14 insns; 0 callees | U |
| 0x2021e570 | gps_fix_valid_check | fix validity | I |
| 0x2021e5c4 | gps_fix_update | post-sentence fix bookkeeping | I |
| 0x2021e6b8 | gps_nmea_is_gp_talker | compare '$GP' | C |
| 0x2021e764 | gps_nmea_parse_gsv | GSV (satellites in view) | C |
| 0x2021e9c0 | gps_gps_flags_acc_2021e9c0 | small accessor on 0x20411405, 0x204114cf: strb [0]; ldrb [0]; orr 8; strb [0] [verifier: the earlier name/role offset +0xe3c was the literal-pool displacement, not a field offset] | U |
| 0x2021e9e0 | gps_gps_stat_fn_2021e9e0 | uses gps_stat; 47 insns; 1 callees | U |
| 0x2021ea9c | gps_nmea_parse_rmc_body | RMC fields (time/status/lat/lon/speed/course/date) | I |
| 0x2021ec18 | gps_nmea_parse_rmc | RMC wrapper | C |
| 0x2021ec90 | gps_nmea_parse_gga_body | GGA fields (lat/lon/alt/fix) | I |
| 0x2021ed9c | gps_nmea_parse_gga | GGA wrapper | C |
| 0x2021ee08 | gps_nmea_parse_vtg | VTG (course, speed) | C |
| 0x2021eeb4 | gps_nmea_parse_gsa | GSA (fix type, DOP) | C |
| 0x2021ef90 | gps_nmea_parse_gll_body | GLL fields | I |
| 0x2021f010 | gps_nmea_parse_gll | GLL wrapper | C |
| 0x2021f07c | gps_nmea_parse_zda | ZDA | C |
| 0x2021f1b4 | gps_nmea_parse_sentence | match talker-agnostic GLL/GGA/RMC/GSA/VTG/ZDA/GSV and update fix | C |
| 0x2021f864 | gps_settings2_acc_2021f864 | small accessor on 0x204811ab: ldrb [166] [verifier: the earlier name/role offset +0x35c was the literal-pool displacement, not a field offset] | U |
| 0x2021f870 | gps_fn_2021f870 | 18 insns; 1 callees | U |
| 0x2021f8b8 | gps_out_forward_sentence | copy valid sentence to GPS-out buffer | I |
| 0x2021f91c | gps_fn_2021f91c | 9 insns; 1 callees | U |
| 0x2021f940 | gps_nmea_checksum_ok | verify *hh checksum | I |
| 0x2021fae8 | gps_nmea_rx_char | sentence assembler '$'..CR LF: <=85 chars incl '$' and CR, then LF (86 B max); on LF: checksum, GPS-out forward only if checksum OK, then capture and parse regardless [verifier] | C |
| 0x2021fc44 | gps_gps_fix_fn_2021fc44 | uses gps_fix; 22 insns; 0 callees | U |
| 0x2021fc9c | gps_gps_flags_acc_2021fc9c | small accessor on 0x204114cf: ldrb [0]; ubfx 2, 1 [verifier: the earlier name/role offset +0xe44 was the literal-pool displacement, not a field offset] | U |
| 0x2021fcac | gps_gps_fix2_fn_2021fcac | uses gps_fix2,gps_pos2,gps_pos; 65 insns; 2 callees | U |
| 0x2021fdb0 | gps_get_gps_fix2_10 | reads gps_fix2+0x10 accessor | I |
| 0x2021fdbc | gps_get_gps_fix2_14 | reads gps_fix2+0x14 accessor | I |
| 0x2021fdc8 | gps_gps_fix2_fn_2021fdc8 | uses gps_fix2; 18 insns; 1 callees | U |
| 0x2021fe10 | gps_fn_2021fe10 | 8 insns; 0 callees | U |
| 0x2021fe30 | gps_ui_flags_fn_2021fe30 | uses ui_flags; 29 insns; 1 callees | U |
| 0x2021fea4 | gps_gps_flags_fn_2021fea4 | uses gps_flags; 37 insns; 1 callees | U |
| 0x2021ff38 | gps_gps_fix2_fn_2021ff38 | uses gps_fix2,gps_alarm,gps_pos,gps_pos2,nmea_rx,gps_stat; 87 insns; 2 callees | U |
| 0x20220094 | gps_gps_fix2_fn_20220094 | uses gps_fix2,gps_flags,nmea_rx; 26 insns; 1 callees | U |
| 0x202200fc | gps_gps_fix2_fn_202200fc | uses gps_fix2,gps_flags; 17 insns; 0 callees | U |
| 0x20220140 | gps_set_gps_fix2_1 | writes gps_fix2+0x1 accessor | I |
| 0x20220154 | gps_set_gps_fix2_2 | writes gps_fix2+0x2 accessor | I |
| 0x20220184 | gps_fn_20220184 | 2 insns; 0 callees | U |
| 0x2022018c | gps_fn_2022018c | 2 insns; 0 callees | U |
| 0x20220194 | gps_gps_stat_fn_20220194 | uses gps_stat; 16 insns; 1 callees | U |
| 0x202201d4 | gps_gps_stat_fn_202201d4 | uses gps_stat,settings2,ui_flags; 227 insns; 12 callees | U |
| 0x20220560 | gps_gps_stat_fn_20220560 | uses gps_stat,gps_time,gps_flags,gps_fix,gps_alarm,gps_fix2,nmea_rx; 106 insns; 5 callees | U |
| 0x20220708 | gps_nmea_rx_fn_20220708 | uses nmea_rx,gps_fix2; 115 insns; 1 callees | U |
| 0x202208d4 | gps_fn_202208d4 | 17 insns; 0 callees | U |
| 0x20220918 | gps_fn_20220918 | 13 insns; 1 callees | U |
| 0x2022094c | gps_gps_stat_fn_2022094c | uses gps_stat; 15 insns; 0 callees | U |
| 0x20220988 | gps_settings2_acc_20220988 | small accessor on 0x204114d4, 0x204811ab, 0x20666938, 0x204114cc: strb [0]; ldrb [166]; strb [746]; ldrb [167]; strb [745]; strb [0] [verifier: the earlier name/role offset +0x1a8 was the literal-pool displacement, not a field offset] | U |
| 0x202209bc | gps_set_settings2_2ea | writes settings2+0x2ea accessor | I |
| 0x202209f4 | gps_settings2_fn_202209f4 | uses settings2,nmea_rx; 17 insns; 1 callees | U |
| 0x20220a38 | gps_fn_20220a38 | 65 insns; 2 callees | U |
| 0x20220b3c | gps_fn_20220b3c | 4 insns; 1 callees | U |
| 0x20220b4c | dprs_parse_source_path | CALL-SSID>path | I |
| 0x20220c78 | dprs_parse_timestamp | time stamp | I |
| 0x20220cc8 | dprsrx_fn_20220cc8 | 97 insns; 3 callees | U |
| 0x20220e4c | dprs_parse_latitude | ddmm.mmN/S | I |
| 0x20220f80 | dprs_parse_longitude | dddmm.mmE/W | I |
| 0x202210cc | dprsrx_fn_202210cc | 26 insns; 1 callees | U |
| 0x20221134 | dprs_parse_info_field | switch on '!','=','/','@',';',')','_',... | I |
| 0x2022141c | dprs_parse_course_speed | course/speed (0..360) | I |
| 0x202215b4 | dprsrx_fn_202215b4 | 92 insns; 0 callees | U |
| 0x20221724 | dprs_parse_altitude | '/A=' altitude | I |
| 0x20221878 | dprsrx_fn_20221878 | 27 insns; 0 callees | U |
| 0x202218e4 | dprsrx_fn_202218e4 | 80 insns; 0 callees | U |
| 0x20221a24 | dprs_weather_field_id | weather field letters g,P,#,F,L,b,f,r,h,l,p,s,t | C |
| 0x20221b04 | dprs_parse_weather | weather report fields | I |
| 0x2022205c | dprsrx_fn_2022205c | 63 insns; 2 callees | U |
| 0x20222158 | dprsrx_fn_20222158 | 38 insns; 0 callees | U |
| 0x202221f0 | dprsrx_fn_202221f0 | 117 insns; 0 callees | U |
| 0x202223c4 | nmeafld_fn_202223c4 | 19 insns; 0 callees | U |
| 0x20222410 | nmeafld_fn_20222410 | 17 insns; 1 callees | U |
| 0x20222454 | nmeafld_fn_20222454 | 24 insns; 0 callees | U |
| 0x202224b4 | nmeafld_fn_202224b4 | 15 insns; 0 callees | U |
| 0x202224f0 | nmeafld_nmea_tmp_fn_202224f0 | uses nmea_tmp; 172 insns; 3 callees | U |
| 0x202227a0 | nmeafld_nmea_tmp_fn_202227a0 | uses nmea_tmp; 149 insns; 3 callees | U |
| 0x202229f4 | nmeafld_fn_202229f4 | 31 insns; 0 callees | U |
| 0x20222a70 | nmeafld_fn_20222a70 | 32 insns; 1 callees | U |
| 0x20222af0 | nmeafld_nmea_tmp_fn_20222af0 | uses nmea_tmp; 71 insns; 6 callees | U |
| 0x20222c0c | nmeafld_nmea_tmp_fn_20222c0c | uses nmea_tmp; 64 insns; 6 callees | U |
| 0x20222d0c | nmeafld_nmea_tmp_fn_20222d0c | uses nmea_tmp; 71 insns; 6 callees | U |
| 0x20222e28 | nmeafld_fn_20222e28 | 24 insns; 2 callees | U |
| 0x20222e88 | nmeafld_fn_20222e88 | 46 insns; 1 callees | U |
| 0x20222f40 | nmeafld_fn_20222f40 | 58 insns; 6 callees | U |
| 0x20223028 | nmeafld_fn_20223028 | 49 insns; 1 callees | U |
| 0x202230ec | nmeafld_fn_202230ec | 106 insns; 2 callees | U |
| 0x20223294 | nmeafld_fn_20223294 | 21 insns; 0 callees | U |
| 0x202232e8 | nmeafld_fn_202232e8 | 23 insns; 1 callees | U |
| 0x20223344 | nmeafld_fn_20223344 | 53 insns; 3 callees | U |
| 0x20223418 | nmeafld_fn_20223418 | 36 insns; 2 callees | U |
| 0x202234a8 | nmeafld_fn_202234a8 | 68 insns; 3 callees | U |
| 0x202235b8 | nmeafld_fn_202235b8 | 39 insns; 3 callees | U |
| 0x20223654 | nmeafld_fn_20223654 | 32 insns; 2 callees | U |
| 0x202236d4 | nmeafld_fn_202236d4 | 92 insns; 2 callees | U |
| 0x20223844 | nmeafld_fn_20223844 | 106 insns; 2 callees | U |
| 0x202239ec | nmeafld_fn_202239ec | 90 insns; 2 callees | U |
| 0x20223b54 | nmeafld_fn_20223b54 | 142 insns; 2 callees | U |
| 0x20223d8c | nmeafld_fn_20223d8c | 77 insns; 4 callees | U |
| 0x20223ec0 | nmeafld_fn_20223ec0 | 72 insns; 4 callees | U |
| 0x20223fe0 | gpsfmt_fn_20223fe0 | 34 insns; 5 callees | U |
| 0x20224068 | gpsfmt_fn_20224068 | 229 insns; 7 callees | U |
| 0x202243fc | gpsfmt_fn_202243fc | 97 insns; 5 callees | U |
| 0x20224580 | gpsfmt_fn_20224580 | 101 insns; 1 callees | U |
| 0x20224714 | gpsfmt_fn_20224714 | 77 insns; 2 callees | U |
| 0x20224848 | gpsfmt_fn_20224848 | 44 insns; 0 callees | U |
| 0x202248f8 | gpsfmt_fn_202248f8 | 66 insns; 3 callees | U |
| 0x20224a00 | gpsfmt_fn_20224a00 | 9 insns; 0 callees | U |
| 0x20224a24 | gpsfmt_fn_20224a24 | 90 insns; 2 callees | U |
| 0x20224b8c | gpsfmt_fn_20224b8c | 54 insns; 0 callees | U |
| 0x20224c64 | gpsfmt_fn_20224c64 | 75 insns; 3 callees | U |
| 0x20224d90 | gpsfmt_fn_20224d90 | 9 insns; 0 callees | U |
| 0x20224db4 | gpsfmt_fn_20224db4 | 20 insns; 1 callees | U |
| 0x20224e04 | gpsfmt_fn_20224e04 | 50 insns; 3 callees | U |
| 0x20224ecc | gpsfmt_fn_20224ecc | 61 insns; 5 callees | U |
| 0x20224fc0 | gpsfmt_fn_20224fc0 | 63 insns; 5 callees | U |
| 0x202250bc | gpsfmt_fn_202250bc | 124 insns; 4 callees | U |
| 0x202252ac | gpsfmt_fn_202252ac | 24 insns; 1 callees | U |
| 0x2022530c | gpsfmt_fn_2022530c | 85 insns; 3 callees | U |
| 0x20225460 | gpsfmt_fn_20225460 | 27 insns; 3 callees | U |
| 0x202254cc | gpsfmt_fn_202254cc | 30 insns; 3 callees | U |
| 0x20225544 | gpsfmt_fn_20225544 | 27 insns; 3 callees | U |
| 0x202255b0 | gpsfmt_fn_202255b0 | 33 insns; 3 callees | U |
| 0x20225634 | gpsfmt_fn_20225634 | 48 insns; 4 callees | U |
| 0x202256f4 | gpsfmt_fn_202256f4 | 46 insns; 4 callees | U |
| 0x202257ac | gpsfmt_fn_202257ac | 75 insns; 7 callees | U |
| 0x202258d8 | gpsfmt_fn_202258d8 | 62 insns; 6 callees | U |
| 0x202259d0 | gpsfmt_fn_202259d0 | 26 insns; 2 callees | U |
| 0x20225a38 | gpsfmt_fn_20225a38 | 28 insns; 2 callees | U |
| 0x20225aa8 | dprsrx2_dprs_rx_fn_20225aa8 | uses dprs_rx; 27 insns; 0 callees | U |
| 0x20225b14 | dprsrx2_dprs_item_fn_20225b14 | uses dprs_item; 16 insns; 1 callees | U |
| 0x20225b54 | dprsrx2_dprs_obj_fn_20225b54 | uses dprs_obj; 16 insns; 1 callees | U |
| 0x20225b94 | dprsrx2_dprs_rx_a_fn_20225b94 | uses dprs_rx_a,dprs_rx_b,dprs_obj,dprs_item; 60 insns; 2 callees | U |
| 0x20225c84 | dprsrx2_dprs_rxbuf_fn_20225c84 | uses dprs_rxbuf; 49 insns; 1 callees | U |
| 0x20225d48 | dprsrx2_dprs_rxbuf_acc_20225d48 | small accessor on 0x20666db0: strb [1]; bl 0x20225b94; bl 0x20225c84; bl 0x20225b94; bl 0x20225c84; b 0x20225b94 [verifier: the earlier name/role offset +0xc6c was the literal-pool displacement, not a field offset] | U |
| 0x20225d80 | dprsrx2_fn_20225d80 | 23 insns; 0 callees | U |
| 0x20225ddc | dprsrx2_dprs_rxbuf_fn_20225ddc | uses dprs_rxbuf; 15 insns; 1 callees | U |
| 0x20225e18 | dprsrx2_fn_20225e18 | 19 insns; 0 callees | U |
| 0x20225e64 | dprsrx2_dprs_rxbuf_acc_20225e64 | small accessor on 0x20666db0: ldr [22]; str [0]; ldr [26]; str [4]; ldrh [30]; strh [8] [verifier: the earlier name/role offset +0xb58 was the literal-pool displacement, not a field offset] | U |
| 0x20225e8c | dprsrx2_dprs_rxbuf_acc_20225e8c | small accessor on 0x20666db0: ldr [13]; str [0]; ldr [17]; str [4]; ldrb [21]; strb [8] [verifier: the earlier name/role offset +0xb30 was the literal-pool displacement, not a field offset] | U |
| 0x20225eb4 | dprsrx2_dprs_rxbuf_fn_20225eb4 | uses dprs_rxbuf; 93 insns; 6 callees | U |
| 0x20226028 | dprsrx2_fn_20226028 | 23 insns; 2 callees | U |
| 0x20226084 | dprsrx2_dprs_item_fn_20226084 | uses dprs_item; 18 insns; 2 callees | U |
| 0x202260cc | dprsrx2_dprs_obj_fn_202260cc | uses dprs_obj; 18 insns; 2 callees | U |
| 0x20226114 | dprs_rx_handle | received D-PRS handling | I |
| 0x20226360 | dprsrx2_ui_flags_fn_20226360 | uses ui_flags,dprs_rxbuf,dprs_rx; 63 insns; 6 callees | U |
| 0x2022645c | dprsrx2_dprs_rx_acc_2022645c | small accessor on 0x204114e6: ldrb [2]; bic 4; strb [2] [verifier: the earlier name/role offset +0x54c was the literal-pool displacement, not a field offset] | U |
| 0x20226470 | dprsrx2_dprs_rx_fn_20226470 | uses dprs_rx; 25 insns; 1 callees | U |
| 0x202264d4 | dprsrx2_dprs_rx_fn_202264d4 | uses dprs_rx; 20 insns; 1 callees | U |
| 0x20226524 | dprs_rx_detect_pic | '$$Pic' vs '$$CRC' slow-data detect | I |
| 0x202266a4 | dprsrx2_fn_202266a4 | 63 insns; 3 callees | U |
| 0x202267a0 | dprs_rx_parse | APRS-style parse (dispatch on data type) | I |
| 0x20226b64 | dprs_rx_detect_crc | '$$CRC' detect in slow data | I |
| 0x20226cb8 | dprsrx2_fn_20226cb8 | 4 insns; 0 callees | U |
| 0x20226cc8 | dprsrx2_dprs_rx_c_fn_20226cc8 | uses dprs_rx_c; 32 insns; 2 callees | U |
| 0x20226d48 | dprsrx2_dprs_rx_fn_20226d48 | uses dprs_rx,dprs_rx_c,dprs_rx_a; 214 insns; 14 callees | U |
| 0x202270a0 | dprsrx2_dprs_rx_b_fn_202270a0 | uses dprs_rx_b,dprs_rx,dprs_rx_c,dprs_rx_d; 151 insns; 10 callees | U |
| 0x202272fc | dprsrx2_fn_202272fc | 29 insns; 1 callees | U |
| 0x20227370 | dprsrx2_fn_20227370 | 4 insns; 0 callees | U |
| 0x20227380 | dprsrx2_fn_20227380 | 4 insns; 0 callees | U |
| 0x20227390 | dprsrx2_set_dprs_obj | writes dprs_obj+0x0 accessor | I |
| 0x202273b8 | dprsrx2_get_dprs_obj_1 | reads dprs_obj+0x1 accessor | I |
| 0x202273c8 | dprsrx2_set_dprs_obj_1 | writes dprs_obj+0x1 accessor | I |
| 0x202273dc | dprsrx2_get_dprs_obj | reads dprs_obj+0x0 accessor | I |
| 0x202273ec | dprsrx2_get_dprs_obj_73ec | reads dprs_obj+0x0 accessor | I |
| 0x202273fc | dprsrx2_get_dprs_obj_c | reads dprs_obj+0xc accessor | I |
| 0x2022740c | dprsrx2_set_dprs_item | writes dprs_item+0x0 accessor | I |
| 0x2022742c | dprsrx2_set_dprs_item_742c | writes dprs_item+0x0 accessor | I |
| 0x2022743c | dprsrx2_get_dprs_item_1 | reads dprs_item+0x1 accessor | I |
| 0x2022744c | dprsrx2_get_dprs_item | reads dprs_item+0x0 accessor | I |
| 0x2022745c | dprsrx2_get_dprs_item_745c | reads dprs_item+0x0 accessor | I |
| 0x2022746c | dprsrx2_get_dprs_item_c | reads dprs_item+0xc accessor | I |
| 0x2022747c | dprsrx2_fn_2022747c | 5 insns; 0 callees | U |
| 0x20227490 | dprsrx2_fn_20227490 | 9 insns; 0 callees | U |
| 0x202274b4 | dprsrx2_fn_202274b4 | 22 insns; 0 callees | U |
| 0x2022750c | dprsrx2_fn_2022750c | 19 insns; 0 callees | U |
| 0x20227558 | dprsrx2_dprs_rxbuf_fn_20227558 | uses dprs_rxbuf; 34 insns; 5 callees | U |
| 0x202275e0 | dprsrx2_set_dprs_rxbuf_4 | writes dprs_rxbuf+0x4 accessor | I |
| 0x20227618 | dprsrx2_fn_20227618 | 3 insns; 0 callees | U |
| 0x20227624 | dprsrx2_dprs_rxbuf_fn_20227624 | uses dprs_rxbuf; 18 insns; 1 callees | U |
| 0x2022766c | dprsrx2_get_dprs_rxbuf | reads dprs_rxbuf+0x0 accessor | I |
| 0x20227678 | dprsrx2_dprs_rxbuf_fn_20227678 | uses dprs_rxbuf; 15 insns; 0 callees | U |
| 0x202276b4 | dprsrx2_gpsout_fn_202276b4 | uses gpsout; 23 insns; 1 callees | U |
| 0x20227710 | gps_tx_sentence_select | GPS Sentence selection bits | I |
| 0x202278fc | gps_tx_sentence_slots_clear | clear 6 sentence slots at 0x20668114 | I |
| 0x20227a9c | gps_tx_capture_sentence | store selected sentence types for D-PRS NMEA TX | I |
| 0x20227d60 | gpsout_fn_20227d60 | 13 insns; 0 callees | U |
| 0x20227d94 | gpsout_gpsout_sel_acc_20227d94 | small accessor on 0x20411534, 0x2041150a: ldrb [0]; ldrb [0] [verifier: the earlier name/role offset +0x710 was the literal-pool displacement, not a field offset] | U |
| 0x20227dc0 | gpsout_gpsout_fn_20227dc0 | uses gpsout,dprs_pkt; 57 insns; 8 callees | U |
| 0x20227ea4 | gpsout_settings_fn_20227ea4 | uses settings,settings2; 43 insns; 0 callees | U |
| 0x20227f50 | gpsout_settings2_fn_20227f50 | uses settings2,settings,set_dprs,dprs_tx; 64 insns; 3 callees | U |
| 0x20228050 | gpsout_settings_fn_20228050 | uses settings; 27 insns; 4 callees | U |
| 0x202280bc | gpsout_gpsout_sel_acc_202280bc | small accessor on 0x20411534: strh [0]; strh [26]; strh [28]; strh [30]; strh [32]; strh [34] [verifier: the earlier name/role offset +0x3ec was the literal-pool displacement, not a field offset] | U |
| 0x202280ec | gpsout_gpsout_sel_fn_202280ec | uses gpsout_sel; 86 insns; 13 callees | U |
| 0x20228244 | gpsout_gpsout_sel_fn_20228244 | uses gpsout_sel; 78 insns; 7 callees | U |
| 0x2022837c | gpsout_gpsout_sel_fn_2022837c | uses gpsout_sel; 118 insns; 7 callees | U |
| 0x20228554 | gpsout_gpsout_fn_20228554 | uses gpsout; 19 insns; 2 callees | U |
| 0x202285a0 | gpsout_gpsout_sel_fn_202285a0 | uses gpsout_sel; 116 insns; 8 callees | U |
| 0x20228770 | gpsout_gpsout_sel_fn_20228770 | uses gpsout_sel; 104 insns; 8 callees | U |
| 0x20228910 | gpsout_gpsout_sel_fn_20228910 | uses gpsout_sel; 106 insns; 8 callees | U |
| 0x20228ab8 | gpsout_gpsout_sel_fn_20228ab8 | uses gpsout_sel; 103 insns; 8 callees | U |
| 0x20228c54 | gpsout_gpsout_sel_fn_20228c54 | uses gpsout_sel,gpsout,settings; 36 insns; 4 callees | U |
| 0x20228ce4 | gpsout_settings2_fn_20228ce4 | uses settings2,gpsout; 67 insns; 16 callees | U |
| 0x20228df0 | gpsout_fn_20228df0 | 86 insns; 0 callees | U |
| 0x20228f48 | gpsout_gpsout_fn_20228f48 | uses gpsout,settings2; 127 insns; 4 callees | U |
| 0x20229144 | dprs_tx_build_packet | build '$$CRC' D-PRS packet; dispatch to type encoders | C |
| 0x202293ac | gpsout_fn_202293ac | 18 insns; 3 callees | U |
| 0x202293f4 | gpsout_fn_202293f4 | 5 insns; 0 callees | U |
| 0x20229408 | gpsout_set_gpsout_1 | writes gpsout+0x1 accessor | I |
| 0x20229418 | gpsout_set_gpsout_6 | writes gpsout+0x6 accessor | I |
| 0x20229438 | gpsout_settings2_fn_20229438 | uses settings2,gpsout; 29 insns; 0 callees | U |
| 0x202294ac | gpsout_set_gpsout_b | writes gpsout_b+0x0 accessor | I |
| 0x202294bc | gpsout_fn_202294bc | 5 insns; 0 callees | U |
| 0x202294d0 | nmea_append_checksum | XOR (0x20108dcc) of bytes after '$', append '*', two hex digits (0x201089e0), CR, LF [verifier] | C |
| 0x2022952c | gpsout_fn_2022952c | 12 insns; 2 callees | U |
| 0x2022955c | gpsout_fmt_time_field | builds a 6-digit time/date field via index table 0x203c7ae5 into 0x2041154c and a time offset; called from field builders 0x202295b4/0x20229704 (earlier named nmea_append_checksum - wrong) [verifier] | I |
| 0x202295b4 | gpsout_fn_202295b4 | 11 insns; 2 callees | U |
| 0x202295e0 | gpsout_fn_202295e0 | 41 insns; 1 callees | U |
| 0x20229684 | gpsout_fn_20229684 | 32 insns; 1 callees | U |
| 0x20229704 | gpsout_fn_20229704 | 11 insns; 2 callees | U |
| 0x20229730 | gps_synth_rmc | build $GPRMC | C |
| 0x20229780 | gpsout_fn_20229780 | 48 insns; 4 callees | U |
| 0x20229840 | gps_synth_gga | build $GPGGA | C |
| 0x20229890 | gps_synth_gll | build $GPGLL | C |
| 0x202298cc | gps_synth_nmea | per TX sentence slot (0x20668114+172*slot): for type 'RMC,'/'GGA,'/'GLL,' build $GPRMC/$GPGGA/$GPGLL via 0x20229730/0x20229840/0x20229890; position source inferred [verifier] | C |
| 0x20229a70 | gpsout_gpsout_fn_20229a70 | uses gpsout; 22 insns; 1 callees | U |
| 0x20229ac8 | gpsout_fn_20229ac8 | 15 insns; 2 callees | U |
| 0x20229b04 | gpsout_fn_20229b04 | 15 insns; 1 callees | U |
| 0x20229b40 | gpsout_fn_20229b40 | 1 insns; 0 callees | U |
| 0x20229b44 | gpsout_gpsout_fn_20229b44 | uses gpsout; 34 insns; 1 callees | U |
| 0x20229bcc | gpsout_settings2_fn_20229bcc | uses settings2,set_dprs; 34 insns; 3 callees | U |
| 0x20229c54 | gpsout_dprs_tx_acc_20229c54 | small accessor on 0x206680f4: strb [0] [verifier: the earlier name/role offset +0x128 was the literal-pool displacement, not a field offset] | U |
| 0x20229c64 | gpsout_dprs_tx_acc_20229c64 | small accessor on 0x206680f4: strb [0] [verifier: the earlier name/role offset +0x118 was the literal-pool displacement, not a field offset] | U |
| 0x20229c74 | gpsout_fn_20229c74 | 2 insns; 0 callees | U |
| 0x20229c7c | gpsout_fn_20229c7c | 14 insns; 2 callees | U |
| 0x20229cb4 | gpsout_dprs_tx_acc_20229cb4 | small accessor on 0x206680f4: ldrb [0] [verifier: the earlier name/role offset +0xc4 was the literal-pool displacement, not a field offset] | U |
| 0x20229cd0 | gpsout_dprs_tx_acc_20229cd0 | small accessor on 0x206680f4: ldrb [0]; ldrh [12] [verifier: the earlier name/role offset +0xa8 was the literal-pool displacement, not a field offset] | U |
| 0x20229cec | gpsout_dprs_tx_acc_20229cec | small accessor on 0x206680f4: ldrb [0]; ldrh [4] [verifier: the earlier name/role offset +0x8c was the literal-pool displacement, not a field offset] | U |
| 0x20229d08 | gpsout_dprs_tx_acc_20229d08 | small accessor on 0x206680f4: ldrb [0]; ldrh [6] [verifier: the earlier name/role offset +0x70 was the literal-pool displacement, not a field offset] | U |
| 0x20229d24 | gpsout_dprs_tx_acc_20229d24 | small accessor on 0x206680f4: ldrb [0]; ldr [20] [verifier: the earlier name/role offset +0x54 was the literal-pool displacement, not a field offset] | U |
| 0x20229d40 | gpsout_dprs_tx_acc_20229d40 | small accessor on 0x206680f4: ldrb [0]; ldrb [18] [verifier: the earlier name/role offset +0x38 was the literal-pool displacement, not a field offset] | U |
| 0x20229d5c | gpsout_gpsout_acc_20229d5c | small accessor on 0x20411500: strb [3] [verifier: the earlier name/role offset +0x14 was the literal-pool displacement, not a field offset] | U |
| 0x20229d90 | dprstx_fn_20229d90 | 168 insns; 1 callees | U |
| 0x2022a030 | dprstx_fn_2022a030 | 20 insns; 1 callees | U |
| 0x2022a080 | dprstx_fn_2022a080 | 12 insns; 0 callees | U |
| 0x2022a0b0 | dprstx_gps_pos2_fn_2022a0b0 | uses gps_pos2,gps_pos; 59 insns; 2 callees | U |
| 0x2022a19c | dprstx_dprs_tx_fn_2022a19c | uses dprs_tx; 32 insns; 1 callees | U |
| 0x2022a21c | dprstx_gps_pos2_fn_2022a21c | uses gps_pos2,gps_pos; 31 insns; 1 callees | U |
| 0x2022a298 | dprstx_gps_pos2_fn_2022a298 | uses gps_pos2,gps_pos; 37 insns; 1 callees | U |
| 0x2022a32c | dprstx_fn_2022a32c | 39 insns; 0 callees | U |
| 0x2022a3c8 | dprstx_fn_2022a3c8 | 42 insns; 0 callees | U |
| 0x2022a470 | dprstx_fn_2022a470 | 9 insns; 1 callees | U |
| 0x2022a494 | dprstx_fn_2022a494 | 9 insns; 1 callees | U |
| 0x2022a4b8 | dprstx_fn_2022a4b8 | 8 insns; 1 callees | U |
| 0x2022a4d8 | dprstx_fn_2022a4d8 | 52 insns; 0 callees | U |
| 0x2022a5a8 | dprstx_fn_2022a5a8 | 45 insns; 0 callees | U |
| 0x2022a65c | dprstx_set_dprs_acc_2022a65c | small accessor on 0x20480522, 0x2047f522: ldrb [2816]; ldrb [2817]; strb [0] [verifier: the earlier name/role offset +0x55c was the literal-pool displacement, not a field offset] | U |
| 0x2022a684 | dprstx_set_dprs_acc_2022a684 | small accessor on 0x20480522, 0x2047f522: ldrb [2816]; ldrb [2818]; strb [0] [verifier: the earlier name/role offset +0x534 was the literal-pool displacement, not a field offset] | U |
| 0x2022a6ac | dprstx_set_dprs_fn_2022a6ac | uses set_dprs; 46 insns; 0 callees | U |
| 0x2022a764 | dprstx_fn_2022a764 | 43 insns; 3 callees | U |
| 0x2022a810 | dprstx_set_dprs_fn_2022a810 | uses set_dprs,gps_pos2,gps_pos; 30 insns; 3 callees | U |
| 0x2022a888 | dprstx_set_dprs_fn_2022a888 | uses set_dprs; 29 insns; 1 callees | U |
| 0x2022a8fc | dprstx_set_dprs_fn_2022a8fc | uses set_dprs; 15 insns; 0 callees | U |
| 0x2022a938 | dprstx_set_dprs_fn_2022a938 | uses set_dprs; 15 insns; 0 callees | U |
| 0x2022a974 | dprstx_fn_2022a974 | 2 insns; 0 callees | U |
| 0x2022a97c | dprstx_set_dprs_fn_2022a97c | uses set_dprs; 45 insns; 5 callees | U |
| 0x2022aa30 | dprstx_set_dprs_fn_2022aa30 | uses set_dprs; 60 insns; 0 callees | U |
| 0x2022ab20 | dprstx_fn_2022ab20 | 49 insns; 0 callees | U |
| 0x2022abe4 | dprstx_fn_2022abe4 | 8 insns; 0 callees | U |
| 0x2022ac04 | dprstx_fn_2022ac04 | 30 insns; 0 callees | U |
| 0x2022ac7c | dprstx_fn_2022ac7c | 18 insns; 0 callees | U |
| 0x2022acc4 | dprstx_fn_2022acc4 | 16 insns; 1 callees | U |
| 0x2022ad04 | dprstx_fn_2022ad04 | 18 insns; 1 callees | U |
| 0x2022ad4c | dprstx_fn_2022ad4c | 16 insns; 1 callees | U |
| 0x2022ad8c | dprstx_fn_2022ad8c | 18 insns; 1 callees | U |
| 0x2022add4 | dprstx_dprs_tx_fn_2022add4 | uses dprs_tx; 38 insns; 1 callees | U |
| 0x2022ae6c | dprstx_dprs_tx_fn_2022ae6c | uses dprs_tx; 38 insns; 1 callees | U |
| 0x2022af04 | dprstx_dprs_tx_fn_2022af04 | uses dprs_tx; 40 insns; 1 callees | U |
| 0x2022afa4 | dprstx_dprs_tx_fn_2022afa4 | uses dprs_tx; 47 insns; 1 callees | U |
| 0x2022b060 | dprstx_dprs_tx_fn_2022b060 | uses dprs_tx; 40 insns; 1 callees | U |
| 0x2022b100 | dprstx_dprs_tx_fn_2022b100 | uses dprs_tx; 40 insns; 1 callees | U |
| 0x2022b1a0 | dprstx_dprs_tx_fn_2022b1a0 | uses dprs_tx; 40 insns; 1 callees | U |
| 0x2022b240 | dprstx_dprs_tx_fn_2022b240 | uses dprs_tx; 26 insns; 1 callees | U |
| 0x2022b2a8 | dprstx_dprs_tx_fn_2022b2a8 | uses dprs_tx; 73 insns; 1 callees | U |
| 0x2022b3cc | dprs_tx_encode_position | D-PRS type 1 (position) | I |
| 0x2022b548 | dprs_tx_encode_object | D-PRS object | I |
| 0x2022b7a4 | dprs_tx_encode_item | D-PRS item | I |
| 0x2022b9dc | dprs_tx_encode_weather | D-PRS weather | I |
| 0x2022bb94 | dprstx_fn_2022bb94 | 19 insns; 0 callees | U |
| 0x2022bbe0 | dprstx_fn_2022bbe0 | 21 insns; 0 callees | U |
| 0x2022bc34 | dprstx_fn_2022bc34 | 7 insns; 0 callees | U |
| 0x2022bc50 | dprstx_fn_2022bc50 | 51 insns; 2 callees | U |
| 0x2022bd1c | dprstx_fn_2022bd1c | 56 insns; 2 callees | U |
| 0x2022bdfc | dprstx_fn_2022bdfc | 49 insns; 2 callees | U |
| 0x2022bec0 | dprstx_fn_2022bec0 | 30 insns; 3 callees | U |
| 0x2022bf38 | dprstx_fn_2022bf38 | 28 insns; 1 callees | U |
| 0x2022bfa8 | dprstx_fn_2022bfa8 | 13 insns; 1 callees | U |
| 0x2022bfdc | dprstx_fn_2022bfdc | 11 insns; 1 callees | U |
| 0x2022c008 | dprstx_fn_2022c008 | 46 insns; 0 callees | U |
| 0x2022c0c0 | dprstx_fn_2022c0c0 | 10 insns; 0 callees | U |
| 0x2022c0e8 | dprstx_fn_2022c0e8 | 22 insns; 1 callees | U |
| 0x2022c140 | dprstx_fn_2022c140 | 28 insns; 3 callees | U |
| 0x2022c1b0 | dprstx_fn_2022c1b0 | 59 insns; 2 callees | U |
| 0x2022c29c | dprstx_fn_2022c29c | 36 insns; 2 callees | U |
| 0x2022c32c | dprstx_fn_2022c32c | 16 insns; 1 callees | U |
| 0x2022c36c | dprstx_fn_2022c36c | 8 insns; 1 callees | U |
| 0x2022c38c | dprstx_fn_2022c38c | 8 insns; 1 callees | U |
| 0x2022c3ac | dprstx_fn_2022c3ac | 12 insns; 1 callees | U |
| 0x2022c3dc | dprstx_fn_2022c3dc | 8 insns; 1 callees | U |
| 0x2022c3fc | dprstx_fn_2022c3fc | 8 insns; 1 callees | U |
| 0x2022c41c | dprstx_fn_2022c41c | 8 insns; 1 callees | U |
| 0x2022c43c | dprstx_fn_2022c43c | 28 insns; 2 callees | U |
| 0x2022c4ac | dprstx_fn_2022c4ac | 69 insns; 2 callees | U |
| 0x2022c5c0 | dprstx_fn_2022c5c0 | 30 insns; 2 callees | U |
| 0x2022c638 | dprstx_fn_2022c638 | 47 insns; 2 callees | U |
| 0x2022c6f4 | dprstx_fn_2022c6f4 | 140 insns; 2 callees | U |
| 0x2022c924 | dprstx_fn_2022c924 | 80 insns; 1 callees | U |
| 0x20245c60 | rptmon_http_get_list | GET /repeater.json from hole-punchd.d-star.info:30011 | C |
| 0x201089e0 | bytes_to_hex | n bytes to 2n uppercase hex characters [verifier] | C |
| 0x20108dcc | xor_checksum | XOR of n bytes [verifier] | C |
| 0x2002e954 | csv_read_line | reads one CSV line: CR/LF handling, stops at 1024 bytes [verifier] | I |
| 0x20005b40 | timer_elapsed_us | 1 when the 32 MHz counter 0xFCFEC404 has passed us*32 ticks (since 0x20005b30 start) [verifier] | C |

## Appendix B: data

| addr | name | type | size | role | tag |
|---|---|---|---|---|---|
| 0x20664000 | dvdsp_shadow | struct | 160 | DSP settings shadow: +0 status arg; +1..6 operating bits (08 01); +7..9 TX hdr flags; +0x0a RPT2,+0x12 RPT1,+0x1a UR,+0x22 MY+sfx (29 03); +0x2e (03 05); +0x2f..35 (09 07); +0x36..45 (12 30, BE halfwords); +0x46..4f (0C 31); +0x50..51 (04 40); +0x52 hdr queue A (29 74); +0x79 hdr queue B (29 76) | C |
| 0x206640a0 | dvrx_state | struct | 176 | RX state: +0x00..0x13 copy of the op00 status (20 B); +0x14 op02 state byte (bit3 main RX, bit1 sub RX, bit4, bit0); +0x15 op02 byte1; +0x16 RX header band0 (42 B), +0x40 band1 (42 B); +0x6a queue-path header (42 B); +0x94 op06 per band (2x2 B); +0xa0 op09 per band (2x4 B); +0xa8/a9/aa op0C end flags [verifier] | C |
| 0x20664138 | dvrx_op08_last | bytes | 7 | last op08 item: 4+2 bytes and flag byte (bit7/bit6 split to 0x2041139e/9f) | C |
| 0x2066414b | dvrx_op41 | bytes | 6 | op41 payload (4+2 bytes) | C |
| 0x2066418a | dvdsp_raw_status | bytes | 20 | op00 status payload: 0-7 DSP 2nd version, 8-15 DSP version, 16-19 self-test flags | C |
| 0x2066419e | dvdsp_raw_header | bytes | 42 | op04 payload: 41-byte D-STAR header incl. CRC + status byte (bit7 band, bit6 queue path, bit4) | C |
| 0x206641c8 | dvdsp_raw_frame | bytes | 14 | op60 payload: received DV frame | C |
| 0x206641d6 | dvdsp_raw_qheader | bytes | 42 | op75 payload | C |
| 0x20664200 | dvdsp_op08_ring | ring | 84 | 12 x 7-byte op08 items; write idx 0x2041139c, read idx 0x2041139d | C |
| 0x20664254 | dvdsp_tx_build | bytes | 50 | outgoing frame being built (L,op,payload,FF) | C |
| 0x20664286 | dvdsp_link_state | struct | 64 | link RX frame copy (+3 op, +4 payload); +0x30 rx len; +0x32 error/resync; +0x33 req line; +0x35 send pending; +0x36 frame in progress | C |
| 0x206642be | dvdsp_frame_a | bytes | 14 | queue-A DV frame: TX (10 70) and RX op60 copy | C |
| 0x206642cc | dvdsp_qheader | bytes | 42 | queue header from op75 | C |
| 0x206642f6 | dvdsp_frame_b | bytes | 14 | queue-B DV frame (10 77) | C |
| 0x20664320 | dvdsp_dma_tx | bytes | 128 | DMA ch14 source | C |
| 0x206643a0 | dvdsp_dma_rx | bytes | 128 | DMA ch13 destination | C |
| 0x20411398 | dvdsp_state | struct | 36 | +0 sleep bits; +1 op71 raw seq, +2 op73 raw room, +3 op78 raw seq (ISR); +4/5 op08 ring idx; +6/7 op08 flags; +8 round-robin step; +9 ready (0x204113a1); +0xa op73 room copy; +0xb op71 seq copy; +0xc op78 seq copy; +0xe dirty bitmap (0x204113a6); +0x10 op02 raw; +0x12 op06 raw; +0x14 op0C raw; +0x20 op09 raw; +0x2c/+0x30 op41 raw [verifier] | C |
| 0x204113a6 | dvdsp_dirty | u8[2] | 2 | dirty bitmap byte0: b0 03 00,b1 08 01,b2 29 03,b3 03 05,b4 09 07,b5 12 30,b6 0C 31,b7 04 40; byte1: b0 10 70,b1 02 72,b2 29 74,b3 29 76,b4 10 77 | C |
| 0x204113b4 | dvdsp_evt_global | u8 | 1 | bit4 op08 item, bit6 op41 | C |
| 0x204113bc | dvdsp_rxflags | u8[2] | 2 | ISR->task flags: [0] b0 op00 b1 op02 b2 op04 b3 op06 b5 op09 b6 op41 b7 op0C; [1] b0/b1 op0C per band b2 op60 b3 op71 b4 op73 b5 op75 b6 op78 | C |
| 0x204113c0 | dvdsp_spi_state | struct | 4 | +0 received length, +1, +2 timeout 45, +3 poll count 10 | I |
| 0x204113cc | dvdsp_events | u8[2][4] | 8 | per-band event bytes consumed by DV app; [b*4+0]: b0/b3 state, b1/b2 header, b4 op06, b5 op09, b7 frame; [1]: b0 A awaiting ack, b1 A acked, b2 room, b3 qheader, b4 B awaiting, b5 B acked, b6/b7 | C |
| 0x204799dc | unit_version_table | struct | 64 | +0x2a/+0x2e DV DSP version, +0x32/+0x36 DSP 2nd version, +0x3a status received, +0x3b settings dirty | C |
| 0x2047f2f8 | set_gw_mode | u8[2] | 2 | per band 0 normal / 1 terminal / 2 access point (settings 0x2047f031+0x2c7) | I |
| 0x2048149d | set_terminal_ap_callsign | char[8] | 8 | 8-byte call sign in the Internal Gateway settings block (item 346); source of the gateway call sign (8th char forced to G). Earlier labelled MY call sign - by position it is Terminal/AP Call sign [verifier] | I |
| 0x2048145c | set_gateway_type | u8 | 1 | 0 internal (LAN) else external (DATA) | I |
| 0x20481250 | set_datab_function | u8 | 1 | USB(B)/DATA function (0x204811ab+0xa5) | I |
| 0x204114a0 | dvgw_state | struct | 32 | +0 FF count, +1 rx idx/pending, +3 tx len, +4, +5 band, +6 path (0 SCIF5 / !=0 internal GW), +7, +8, +0xa retries, +0x1c call sign 8 B, +0x24 copy | C |
| 0x204114ad | dvgw_flags | u8[5] | 5 | +0 b0 framed b1 synced b3/b4 status bits; +1 b0..1 frame A buf state, b3..4 B state, b5 model req, b6 02 02 req, b7 03 0a; +2 b0 hdr out, b1 frame out, b2 03 15, b3 04 17, b4 03 21, b5 04 23, b6 03 25, b7 A seq valid; +3 b0, b1 04 04, b2 0b 06; +4 b0 connected b1..2 link state | C |
| 0x20665a04 | dvgw_rx_ring | ring | 208 | head +0, tail +4, 200 data bytes from +8 | C |
| 0x20665d04 | dvgw_rx_frame | bytes | 76 | assembled PC frame (L,op,payload,FF) | C |
| 0x20665d50 | dvgw_buf | struct | 157 | +0 header 42 B; +0x2a frame 14 B; +0x38/+0x46 queue A double buffer; +0x54/+0x62 queue B; +0x70 TX frame build | C |
| 0x20665ded | dvgw_scif5_tx | bytes | 64 | SCIF5 TX buffer in gateway mode | C |
| 0x203c7984 | dvgw_frame_templates | const | 128 | reply frame templates: 03 03, 03 0a, 03 21, 03 25, 04 04, 04 23, link timeout table, 09 01 model, 0b 06, 2c 10, 10 12 | C |
| 0x20664592 | dvser_tx_bufs | bytes | 32 | SCIF1 (+0) and SCIF5 (+0x10) TX buffers for DV data / GPS out | C |
| 0x20411462 | dvser_tx_idx | u8[2] | 2 | TX index SCIF1/SCIF5; lengths at 0x2041145c/5d | C |
| 0x20666392 | gps_nmea_linebuf | char[86] | 86 | NMEA sentence assembly buffer | C |
| 0x204114cc | gps_nmea_rx_state | struct | 8 | +1 state (5 in sentence, 6 after CR), +2 length, +3 flags | C |
| 0x203c7a04 | nmea_sentence_ids | const | 28 | 'GLL,GGA,RMC,GSA,VTG,ZDA,GSV,' sentence type ids compared at sentence+3 (not talker ids) [verifier] | C |
| 0x20665e48 | gps_fix | struct | 80 | parsed fix fields (time, lat/lon text, alt, speed...) | I |
| 0x20668088 | gps_position | struct | 44 | position record (lat/lon/alt bytes +18..+34) | I |
| 0x206680b4 | gps_position_b | struct | 44 | second position record | I |
| 0x206680e0 | gps_time | struct | 20 | GPS time/date | I |
| 0x20668114 | gps_tx_sentences | char[6][172] | 1032 | captured sentences for D-PRS NMEA TX | I |
| 0x2066853b | dprs_tx_packet | bytes | 336 | D-PRS TX packet ('$$CRC') | I |
| 0x206680f4 | dprs_tx_params | struct | 32 | D-PRS TX type/symbol params | I |
| 0x203c7ad0 | dprs_magic | const | 16 | '$$Pic' / '$$CRC' prefixes | C |
| 0x203c8eec | dv_call_constants | const | 128 | 'CQCQCQ', 'DIRECT', reflector prefixes REF/XRF/DCS/XLX, 'IREF000AL' | C |
| 0x203c77d4 | dv_default_header_calls | const | 32 | 'CQCQCQ  DIRECT' | C |
| 0x203c90f8 | g2_dsvt_consts | const | 64 | constants block: +0 3x0x55, +3 'DSVT', +7 'CQCQCQ  ', +0x0f AMBE silence (9 B), +0x18 slow-data filler (3 B), +0x1b 9x0x55 + 3 B (end pattern, I), +0x27 sync 55 2D 16 [verifier] | C |
| 0x203c9180 | rptmon_http_request | const | 96 | GET /repeater.json, Host hole-punchd.d-star.info:30011, UA I9700/100 | C |
| 0x203e5668 | dprs_unproto_default | const | 14 | 'API970,DSTAR*' | C |
| 0x203c84e8 | crc16_8408_table | u16[256] | 512 | CRC-16 table, poly 0x8408 (reflected CCITT), used by crc16_block [verifier] | C |
| 0x20480fe9 | set_dprs_unproto | char[56] | 56 | setting whose default string is 'API970,DSTAR*' (descriptor 0x202fe9b0); probably the D-PRS unproto address [verifier] | I |
| 0x20668688 | dprs_tx_crc_hdr | char[10] | 10 | '$$CRC' + 4 hex CRC digits (+5) + ',' ahead of the D-PRS text at 0x20668692 [verifier] | C |
| 0x20411528 | gps_tx_sentence_len | u16[4] | 8 | lengths of the four TX sentence slots 0x20668114+172*n [verifier] | I |

## Verification

Skeptic pass by a second agent: own `arm-none-eabi-objdump` listing of E1.50 (base 0x20005000), its
own xref and literal resolvers, and a byte diff against v14. No emulator runs. Scratch:
`scratch/fwstudy/09-dstar-dvdsp-verify/`. Results for the claims put to it:

| # | claim | verdict | notes |
|---|---|---|---|
| 1 | 13 DSP keys only, dirty bitmap 0x204113a6, round robin | **confirmed** | The senders are reached only from 0x2020e280 (b/bl xrefs). The only literal for the build buffer 0x20664254 is in that cluster's pool, and RSPI0 (0xE800C800) is referenced only from 0x2020bd00..0x2020c70c. Detail corrected: `03 00` is tried before the 13-entry jump table; table entry 0 only resets the step. That the DSP accepts other keys was taken from the DSP-side notes, not rechecked. |
| 2 | dispatch 0x2020bf10 → flags 0x204113bc/bd, consumer 0x2020e45c, headers 0x206640b6+42·band, queue header 0x2066410a | **confirmed, two errors fixed** | Raw slots for op71/73/78 are 0x20411399/9a/9b; 0x204113a3/a2/a4 are the consumer's copies. The op04 event condition was wrong: evt b1\|b2 is set in every gw mode except mode 2 with status b4. The queue-path header events (byte1 b7, byte2 b0) were added, as was the op00 copy to 0x206640a0 (+0..0x13). |
| 3 | op60 → 0x206642be (= queue-A TX buffer), op41 via 0x204113c4/c8 → 0x2066414b | **confirmed** | 0x2020e910-e91c: memcpy(0x206641c8+0xf6, 0x206641c8, 14). Sender 0x2020ded0 copies from 0x20664254+0x6a = 0x206642be. |
| 4 | header layout 41+1, TX 39 bytes | **confirmed** | Accessors 0x2020d898..0x2020d9e4 read flags at +0/1/2, 8-byte fields at +3/+11/+19, 12 bytes at +27 and status at +41, for both the band copies and the queue copy (0x2066410a). The RPT2/RPT1/UR/MY field names come from the D-STAR standard order. `29 03`: L=0x29, 39 bytes from 0x20664007. |
| 5 | 2,000,000 µs then `03 00 01` and 400,000 µs | **confirmed** | Literals 0x1E8480/0x61A80. The unit was proved by the wait helper 0x20005b40 (×32e6/1e6 against the 32 MHz counter). |
| 6 | gateway framing, SCIF5 or 0x2023c760, FF FF FF sync | **confirmed** | 0x2021be50: path≠0 tail-calls 0x2023c760. Path 0 copies to 0x20665ded, writes SCFTDR 0xE800980C, clears SCFSR bits 5-7 and sets SCSCR.TIE. 0x2021d068: three 0xFF, then L-2 ≤ 44. |
| 7 | PC→radio keys | **confirmed** | All eight keys and handlers were read in 0x2021cfd8 (0x307 is encoded as `cmn` against -261). |
| 8 | radio→PC frames, templates 0x203c7984 | **confirmed** | The template block holds 03 03, 03 0A, 03 21, 03 25, 04 04, 04 23, the link-timeout halfwords (6000/12000/18000/36000), 09 01 "IC-9700", 0B 06, 2C 10 (45 bytes on the wire) and 10 12 (17 bytes). 03 15 and 04 17 are made by patching the op byte of a template. |
| 9 | gw mode 0x2047f2f8+band 0/1/2 | **confirmed as [I]** | 0x2021b68c = 0x2047f031+0x2c7+band. In 0x2021cd58, mode 1 copies the header into own-TX setters (unless 0x204114ad b3), and mode 2 sends `29 74`. Mode 0 can also reach `29 74` when 0x2021bb08 (gateway select ≠ 0 and 0x200260d0) holds. |
| 10 | USB(B)/DATA forced to 5; SCIF5 TXI routing | **confirmed** | The force needs either band's gw mode ≠ 0 and Gateway Select 0x2048145c ≠ 0 (External). |
| 11 | gateway call sign = MY + 'G' | **wrong source** | The 'G' at index 7 is confirmed, but 0x2048149d is the 8-byte setting in the Internal Gateway block (item 346), i.e. the Terminal/AP Call sign [I], not MY. The text, JSON and Appendix B were corrected. |
| 12 | NMEA parser | **confirmed, refined** | The 4-char compare at +3 and the handler order were confirmed. The limit is 85 characters including '$' and CR, plus the LF (86 bytes). The parse and the D-PRS capture run even when the checksum fails; only GPS-out forwarding is gated. The data item `nmea_talker_ids` was renamed `nmea_sentence_ids`. |
| 13 | $GPRMC/$GPGGA/$GPGLL synthesis | **confirmed, refined** | The ADRs resolve to the three literals. The builders fill TX sentence slots chosen by the four configured types; the position source stays [I]. The checksum appender is 0x202294d0, not 0x2022955c (which formats a time/date field). |
| 14 | `$$CRC`, four encoders, API970,DSTAR* | **confirmed (encoder types stay [I]); CRC helper wrong** | The CRC is `crc16_block` 0x2020bbd8 (table 0x203c84e8, poly 0x8408, init/xorout 0xFFFF); 0x201089e0 only formats hex. The string is the default of the setting at 0x20480fe9 (descriptor 0x202fe9b0). |
| 15 | weather letters | **confirmed** | g P # F L b f r h l p s t, compared in that order. |
| 16 | DSVT template, repeater.json | **confirmed, wording refined** | 0x203c90f8 is a constants block ("DSVT" at +3); see section 9. The pool 0x20245d6c holds 0x203c9180 for 0x20245c60; UA "I9700/100" and Accept-Language ja-JP were confirmed. |
| 17 | D-STAR code identical in v14; nearest patch 0x200b8e70 | **confirmed, overstated "nearest"** | The diff shows no differing byte between 0x2017ac6b and 0x202f0208, and none in 0x2002c800-0x20041a00. Other v14 sites also touch DV-adjacent code: 0x200261b8 (`trv_tx_power_cap` in the per-band power getter 0x2002617c, whose helper 0x20026130 consults the gw mode) and the main-loop call 0x200b8f5c. The overview was updated. |
| 18 | CSV path builder 0x2002ffec; parser 1024-byte line buffer | **wrong / overstated** | 0x2002ffec is a path classifier (memcmp of the five folder strings). 0x2002f0a4 is the import driver; the 1024 compare is in callee 0x2002e954 (also 0x2002eb80/0x2002ec38). It was renamed `csv_classify_path` / `csv_import_driver`, and `csv_read_line` was added. |

Random sample of JSON functions (24 drawn, all disassembled). Confirmed as named: 0x2020dd64,
0x2020d3f8 (`12 30` +0x43, dirty b5), 0x2020d794, 0x20229730, 0x2021cfd8, 0x2021c0a4, 0x2021b610,
0x2020d5a0, 0x2020db48, 0x2020d6d0, 0x2021c2e8 (gw-mode-driven forwarder; role plausible),
0x20221134 (compares '/', '@', '!', '=', ';', ')') and 0x2003030c/0x2003018c (both call the classifier).
Wrong: 0x2020cdc4's role said "+3 bit7 cleared unless terminal"; the code clears it **when** the band
is in terminal mode or DV is turned off (fixed).

**Systematic error found in the JSON's auto-generated accessor names.** 183 entries had names
and roles of the form `<sub>_(get|set)_<base>_<off>` / "reads|writes <base>+0x<off> accessor". For
113 of them, the offset was the PC-relative literal-pool displacement of the `ldr rX,[pc,#off]`, not a
field offset. Examples: `dvdsp_set_dsp_evt_90` at 0x2020ec54 is really "clear bit 5 of evt[band]",
`gps_set_gps_flags_e3c` at 0x2021e9c0 is "store 0x78 to 0x20411405 and set 0x204114cf b3", and
`dvctl_set_ui_flags_c74` / `dvctl_set_dv_st44` at 0x2020a6ac / 0x2020a678 are the op09 / op06 per-band
event takers. All 113 were renamed `<sub>_<base>_acc_<addr>` and tagged U, with a role giving the
resolved literal and the actual load/store/bit operations (the two event takers got real names). The other 70
(offset matches a real `[rX,#off]` or is 0) were left as they were; they are heuristic names, and a few
"set_" ones only read (e.g. 0x2021c7a8 reads gw+5 and tests the room event).

Table layouts checked: `dvdsp_dirty` 0x204113a6 (bit ↔ sender exact), `dvdsp_rxflags`
0x204113bc/bd (exact), `dvdsp_state` 0x20411398 (fixed: +1/+2/+3 raw op71/73/78, +0xe dirty),
`dvrx_state` 0x206640a0 (added +0..0x13 status copy), `dvgw_frame_templates` 0x203c7984 (exact),
`g2_dsvt_template` 0x203c90f8 (renamed `g2_dsvt_consts`, layout given), `nmea_talker_ids`
(renamed), and `set_my_callsign` (renamed `set_terminal_ap_callsign`).

Not checked by the verifier (left as written): section 3.1 SPI byte-poll details, the op08/op06/op09
meanings, the `08 01` bit setters other than 0x2020cdc4/0x2020ce4c, the GPS field converters and result
stores, D-PRS RX classification, section 8 call-sign constants, the across-versions notes (section 11),
and most [U] functions.

<!-- synthesis-notes:start -->
## Synthesis notes (15, cross-study)

Added by the synthesis pass. See README.md for the whole-firmware view.

**Incoming cross-references**
- 01-boot-rtos: 15 on-demand DV gateway threads 0x2023c2a4..0x202480b0 (prio 169/174), pools 0x2041162c/0x20411630, one-shot timers 0x2023cc58/0x2023cc9c/0x2023f4d4.
- 02-interrupts-drivers: RSPI0 at 1 MHz, DMA ch13 (RX, DMARS6 high, 0x122 per transfer) and ch14 (TX, DMARS7 low 0x121), CPLD +0 bit5 reset / +0xa request.
- 04-civ: dv_gw_mode 0x2047f2f8[band] set via 0x2021b818/0x2021b834; gw_band 0x204114a0+5; the Access Point gate in civ_accept_broadcast 0x2021dc48.
- 05-settings-eeprom-cal: the DV EEPROM region 0x2e57d-0x307d2 (via 0x20052264); Digital Carrier Sense stored at 0x3fb42.
- 06-radio-core: alt-profile flag 0x20482a53; VFO entry +14..+35 DV fields; frequency-change hooks 0x20216ef8/0x2021ad74.
- 10-network: socket use of the internal gateway (UDP to hole-punchd.d-star.info:30011, HTTP GET /repeater.json); the G2/DSVT and trust protocols belong here.
- 11-storage-update: 0x2020c850 holds the DV DSP in reset during IC331 writes; DSP image below 0x40000 in IC331.
- 13-v14-icap: ICAPCOLD patches the GPS TX Mode descriptor 0x202fe884 and redirects its setting pointer 0x2048171a to add APRS.

**Open questions noted elsewhere**
- DD mode: the IC-9700 manuals have a "DD MODE OPERATION" chapter (128 kbps on 1200 MHz), so the DD data path exists; 10-network's "likely absent" is wrong. Neither 09 nor 10 found it. The likely place is the FPGA plus the ETHER driver.
<!-- synthesis-notes:end -->
