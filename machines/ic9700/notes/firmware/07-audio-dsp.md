# IC-9700 main CPU: audio path and signal processing (E1.50, v14)

Static study of the stock E1.50 main image (load 0x20005000, ARM) and SQ6EMM's v14 build,
23 Nov 2026. It builds on `../audio-path.md` (SSIF/DMA bring-up), corrects it in places, and
goes beyond it into the recorder, the player, the audio scope, the RTTY FFT, the tone-squelch
decoders, beeps and the LAN audio path.

Tags: **[C]** confirmed by reading the code (the address is the evidence), **[I]** inferred,
**[U]** unknown. No emulator runs were made for this note. The machine-readable list (183
functions, 79 data items) is in the private `private/ic9700/re/07-audio-dsp.json`.
The scratch tools are in `scratch/fwstudy/07-audio-dsp/`: `mkdis.py` (full-image disassembly with
literal resolution), `xr.py`, `fsum.py`, `gen.py`, `ver.py` and `ver3.py` (the cross-version map).

## 1. Overview

The FPGA does the radio's audio DSP: demodulation, AF filters, NR, AGC, the TX chain, the
compressor, VOX, monitor and the beep tones. The main CPU (RZ/A1H) is a client on the FPGA's
I2S hub. It has five SSIF ports and seven DMA streams, and it does five jobs with them:

1. **LAN (RS-BA1) audio, both directions.** RX AF (or IF) goes out to the network, and network
   audio comes back in as TX modulation (DR_MOD). [C]
2. **The QSO recorder and the voice-TX memories.** It records the RX audio of both receivers
   and the TX audio at 16 kHz into SDRAM rings, which become 16 kHz 16-bit PCM WAV files on the
   SD card. It plays back to the speaker path (DR_PLY) or into the modulator (DR_MOD). [C]
3. **The audio scope.** A 1024-point FFT with a Hann window runs on the 16 kHz MAIN or SUB
   audio. A 48 kHz min/max oscilloscope has a trigger and six sweep speeds. [C]
4. **The RTTY decoder's FFT tuning display.** A 1024-point FFT with a Hamming window runs on
   the per-mode demodulator stream (SSIF5), decimated to 6 kHz and centred on 2210 Hz. [C]
5. **Tone squelch.** CTCSS and DTCS are decoded on the main CPU from SSIF5, one decoder per
   receiver. The decoder result gates the AF. [C]

Besides that, the CPU computes a TX-audio peak meter from SSIF4. It sequences beeps by writing
tone on/off and level values into a beep-channel struct (0x204169f8) and marking the FPGA
parameter shadow dirty; that the shadow job forwards them to the FPGA is [I] (verifier). It turns AF gain, MIC gain,
MOD-input selection and the connector levels into shadow values, which are sent to the
FPGA/units elsewhere. That sending belongs to the drivers and radio-core study. [C]

**There is no CW decoder, no RTTY bit decoder and no AF filtering on the main CPU.** No such
code consumes any audio stream. The RTTY decode text must come from the FPGA/DSP side
[I, strong: every consumer of every SSIF stream is listed in section 3]. The main CPU does no
NR, AGC, compression or VOX arithmetic on samples. Those are FPGA parameters. [I, strong]

All rate changes on the main CPU are **sample dropping or zero stuffing with no FIR**: LAN
8/12/16/24 kHz, recorder 16 kHz, RTTY FFT 6 kHz, and DR_MOD/DR_PLY from 16 kHz. Any
anti-alias or anti-image filtering happens in the FPGA (or nowhere). [C, from the decimators
0x200f4cd4/0x200f515c and the interpolator 0x200f57c8]

## 2. Streams, rates and buffers

The I2S format is unchanged from `../audio-path.md`. The CPU is slave. Each 4-word group in a
DMA block is one 48 kHz sample period, two 96 kHz L/R frames. A block is 144 words =
36 samples = 0.75 ms. The handlers take `word >> 16`. [C]

| SSIF / DMA | dir | net (svc manual) | what it carries [tag] | handler | queue |
|---|---|---|---|---|---|
| 0 / ch3 | RX | DX_AF | RX AF, word0 = MAIN, word1 = SUB, for LAN when LAN output = AF [C] | 0x200e6d60 | LAN RX ring 0x20573340 |
| 0 / ch4 | TX | DR_MOD | TX modulation: silence / voice TX (16 kHz, zero-stuffed x3) / LAN (48 kHz) [C] | 0x200e6f10 | mod 0x204adcf4, LAN-MOD 0x204adab2 |
| 1 / ch5 | RX | DX_REC | RX audio of both receivers before AF gain (L = MAIN, R = SUB) [C, roles I] | 0x200e7110 | rec 0x204ade76 |
| 3 / ch8 | RX | DX_IF? | same handling as SSIF0 RX, used when LAN AF/IF output = IF [I, strong] | 0x200e721c | LAN RX ring |
| 3 / ch9 | TX | DR_PLY | recorder/player playback, 16 kHz stereo, zero-stuffed x3 [C] | 0x200e73d4 | ply 0x204ad840 |
| 4 / ch11 | RX | DX_MIC? | TX audio, word 1 only, mono 48 kHz; feeds TX recording and a TX peak meter [I] | 0x200e74bc | mic 0x204ae780 (2 readers) |
| 5 / ch12 | RX | DX_FMT | per-receiver demodulator output (word0 MAIN, word1 SUB); feeds tone squelch and RTTY FFT [C use, I name] | 0x200e7584 | fmt 0x204ae2f8 (2 ch x 2 readers) |

Corrections to `../audio-path.md`:
- **0x200e6c0c is a soft-mute ramp, not a gain.** State {u8 open; s16 level}. Per sample the level
  goes +1 when open and -2 when closed, clamped to 0..480. The output is
  `x * curve[level] >> 8`, with curve 0x2030e871 linear 0..255. 480 passes the sample through
  untouched and 0 mutes it. That is a 10 ms fade-in and 5 ms fade-out at 48 kHz. The two states
  are 0x204107c2 (MAIN) and 0x204107c6 (SUB), and they are opened from `lan_af_open_get`
  (0x20055058 -> 0x2041020c[rx]). [C]
- The SSIF0 TX source byte 0x204107c1: mode **1** is the voice-TX memory player (16 kHz),
  not a generic tone source. The gain is a word table at **0x204107cc[5]**. Mode 1 uses entry
  [2]; mode 2 uses entry `lan_tx_rate_index()` (0..4 for 8/12/16/24/48 kHz, 0xff -> 4). So
  the gain compensates the zero-stuffing factor. The table's values are written at run time,
  and the writer was not found [U]. [C]
- In the order record (0x200e6ce8 -> table 0x2030e868) byte 0 is always 0, and SSIF1/SSIF5
  always use it, so their slots are never swapped. Bytes 1 and 2 are the LAN L/R order (0 or 3).
  `0x201fe904` returns true when no LAN session is active (+0x40 != 1) or session byte +0xa7 is
  non-zero. True picks byte 2, which is always 0. False picks byte 1, which is 3 when the
  MAIN/SUB swap bit 0x2047f032.1 is set (with conditions). Value 3 swaps both the output position
  and the soft-mute state. [C]
- The SSIF3 RX stream is selected by **LAN AF/IF Output > Output Select** (0x204811ab+0x8a,
  the CI-V 1A 05 0110 position; see section 9). So it is the IF output, not a second AF tap.
  [I, strong]

## 3. Call graph of the main paths

```
tick ISR 0x20005c74 (MTU2 ch3, 4 kHz)                     [02-interrupts owns it]
 └─ if audio_run (0x204107c0):
    ssif0_rx_pump 0x200e6d60 ─ softmute_apply 0x200e6c0c ─ lan_rx_ring_write36 0x201fde0c
    ssif0_tx_pump 0x200e6f10 ─ mod_queue_get 0x200e6878 | lan_mod_queue_get 0x200e6780
    ssif1_rx_pump 0x200e7110 ─ rec_queue_put 0x200e692c
    ssif3_rx_pump 0x200e721c ─ (as ssif0_rx_pump, when LAN output = IF)
    ssif3_tx_pump 0x200e73d4 ─ ply_queue_get 0x200e66b4
    ssif4_rx_pump 0x200e74bc ─ mic_queue_put 0x200e6b60
    ssif5_rx_pump 0x200e7584 ─ fmt_queue_put 0x200e6a4c (ch0 MAIN, ch1 SUB)
    lan_mod_refill 0x200e7698 ─ lan_tx_ring_read36 0x201fde48 ─ lan_mod_queue_put 0x200e6744
 (any pump that finds its DMA channel disabled -> audio_restart_once 0x200e65f4)

audio_rec_play_step 0x200f57b0                      (main-loop/task context, caller not traced)
 ├─ rec_rx_step 0x200f5284           SSIF1 blocks
 │   ├─ [audio scope] ascope_select_channel 0x200099bc, ascope_osc_feed 0x2000a274 (48 kHz)
 │   │                pcm_decimate_stereo(…,mode 2) -> ascope_fft_feed 0x20009b14 (16 kHz)
 │   │                     └─ ascope_fft_push_sample 0x20009a60 ─ dsp_fft_post(1)
 │   ├─ pcm_decimate_stereo 0x200f515c (48->16 kHz)   ← v14 hooks this bl (0x200f5328)
 │   └─ per rx: pcm_pick_channel 0x200f4a98 → stage → rec_ring_commit 0x200f4aec (SDRAM)
 ├─ rec_tx_audio_step 0x200f4dd4     SSIF4 (mic queue reader 0) → rec_stage_tx_block 0x200f4c10
 ├─ play_step 0x200f55f4             SDRAM play ring → mod_queue (voice TX) | ply_queue (DR_PLY)
 └─ tx_audio_meter_step 0x2009af3c   SSIF4 (reader 1) → peak → 0..72 → meter

dsp_fft_task 0x200568b8 (own task, waits on 0x20410240)
 ├─ kind 1: ascope_fft_compute 0x20056430   (1024 pt, 256 bins, FFT ATT window)
 └─ kind 2: rtty_fft_compute 0x200560f4     (1024 pt, 512 bins, 72-132 dB)

rtty_fft_step 0x20055eb8 (from 0x200b8e6c)          v14 hooks 3 calls in here
 ├─ rtty_fft_feed 0x20055e54 ─ fmt_queue_get(reader 1) ─ rtty_fft_push_block 0x20055dbc (÷8)
 ├─ rtty_fft_poll 0x20055cf4 ─ rtty_fft_publish 0x20055c38
 └─ rtty_fft_draw 0x20055d34 ─ 0x20055aa8 (screen)

tone_decoder_step_all 0x200ed9cc (from 0x200b8ecc)
 └─ tone_decoder_step 0x200ed9b0 ─ tone_decoder_feed 0x200ed8c4 ─ fmt_queue_get(reader 0)
       └─ resample 48 kHz → 1111.1 Hz (CTCSS) / 2150.4 Hz (DTCS) ─ tone_decoder_sample_in 0x200eed54
 rx_af_gate_update 0x20054dcc ─ tone_decoder_kind / tone_decoder_matched ─ 0x2041020a/0x2041020c

lan_tx_audio_task 0x201fe194: recv ─ lan_tx_decode 0x201fe118 ─ lan_tx_upsample 0x201fe084 ─ ring 0x2058f544
lan_rx_audio_task 0x201fe6ec: ring 0x20573340 ─ lan_rx_encode 0x201fe5dc ─ send
```

## 4. Driver functions (SSIF/DMA)

| addr | name | role | tag |
|---|---|---|---|
| 0x200e59c4 | audio_dma_buffers_clear | zero the 7 double buffers (0x480 B each) | C |
| 0x200e5a20 | ssif_channel_reset | SSICR 0x002b0030, SSIFCR 0xc3, SSISR 0 | C |
| 0x200e5a3c | audio_pins_and_ssif_init | pin mux for SSIF0/1/3/4/5, then reset each | C |
| 0x200e5c94 | ssif_channel_enable | enable bits, irq enables, prime TDR on TX ports | C |
| 0x200e5d0c | audio_dma_channels_setup | DMARS/CHCFG/N0/N1 for ch3/4/5/8/9/11/12 | C |
| 0x200e6158 | audio_ssif_start_ws_sync | enable SSIFs, count SSIWS0 edges (PPR2 bit 9) inside an MTU2 ch0 window (TSR_0 0xfcff0305), then set DMA SETEN and audio_run | C |
| 0x200e6458 | audio_reinit_full | full re-init, clears the latch 0x2041080b (power sequence 0x2006b1e4) | C |
| 0x200e647c | audio_stop_all | DMA CLREN, SSIF reset, wait IIRQ, audio_run = 0 | C |
| 0x200e65f4 | audio_restart_once | latch-guarded stop + init; called from every pump on CHSTAT.EN = 0 | C |
| 0x200e6d60 / 6f10 / 7110 / 721c / 73d4 / 74bc / 7584 | ssifN pumps | see section 2 | C |
| 0x200e7698 | lan_mod_refill | one LAN TX block per free LAN-MOD slot | C |
| 0x200e6c94 / 6ca4 / 6cdc | mod_source_clear/set/get | 0x204107c1 | C |
| 0x200e6ce8 | audio_slot_order_get | LAN L/R order | C |
| 0x200e6bf0 / 6c04 / 6c0c | lan_rx_softmute_reset / set_target / apply | section 2 | C |

Queues (all single-producer ring buffers with byte indices; `get` returns a zeroed block when
empty; "free" = (rd - wr - 1) mod N; "used" = N-1 - free) [C]:

| queue | base | slots x bytes | idx offsets | API (reset, flush, free, used, put, get) |
|---|---|---|---|---|
| DR_PLY | 0x204ad840 | 13 x 0x30 (12 stereo @16k) | wr 0x270, rd 0x271 | 6624, -, 6638, 6664, 6678, 66b4 |
| LAN-MOD | 0x204adab2 | 8 x 0x48 (36 mono @48k) | 0x240/0x241 | 6704, -, 6718, -, 6744(buf,copy), 6780(buf,consume) |
| MOD (voice TX) | 0x204adcf4 | 16 x 0x18 (12 mono @16k) | 0x180/0x181 | 67d8, 67ec, 67fc, 6828, 683c, 6878 |
| REC (SSIF1) | 0x204ade76 | 8 x 0x90 (36 stereo @48k) | 0x480/0x481 | 68c8, 68dc, 68ec, 6918, 692c, 6968 |
| FMT (SSIF5) | 0x204ae2f8 + ch*0x244 | 2 ch x 8 x 0x48, 2 readers | wr 0x240, rd[2] 0x241 | 69b8, 69dc, 69fc, 6a38, 6a4c, 6a90 |
| MIC (SSIF4) | 0x204ae780 | 8 x 0x48, 2 readers | 0x240, 0x241/0x242 | 6af0, 6b08, 6b1c, 6b4c, 6b60, 6b9c |

FMT readers: 0 = tone decoder, 1 = RTTY FFT. MIC readers: 0 = recorder, 1 = TX peak meter. [C]

## 5. Recorder, player and voice TX

### 5.1 RX recording (QSO recorder)
`rec_rx_step` (0x200f5284) drains the REC queue. For each 36-sample block [C]:
1. If the audio scope is open (0x2000a6e4 -> 0x20410034), it feeds the oscilloscope with the
   48 kHz block. The FFT feed is **duty-cycled**, not gated by a one-off startup count
   (corrected by the verifier): the block counter 0x20415dc0+2 counts 0..0x84 and wraps; blocks
   with counter < 0x2f (47 blocks, about 35 ms) are skipped, blocks 0x2f..0x84 (86 blocks,
   about 1032 samples at 16 kHz) are decimated and fed to the FFT. So about one 1024-point
   frame per 133 blocks (about 100 ms, roughly 10 spectra/s) [C, 0x200f52cc-0x200f5314].
2. `pcm_decimate_stereo(mode 2)`: every 3rd sample gives 12 stereo samples at 16 kHz. This is
   the call v14 re-points at 0x200f5328 (ICAP `audio_read`).
3. For each receiver (0 MAIN, 1 SUB), gated by recorder state (0x20410545, 0x20410541,
   0x2041054b via 0x200a2db8, 0x2009fe70, `0x2002ffd0`) and the squelch (`rx_af_open_get`,
   0x20055018). In recorder state 4 the receiver's channel is scaled by 0xb5/256 (-3 dB)
   [C]; that state is probably MAIN/SUB link mixing [I].
   12 samples of that receiver's channel go into the staging block `0x204afb86 + rx*0x1b0`.
4. At 0x1b0 bytes (216 samples = 13.5 ms) `rec_ring_commit` (0x200f4aec) copies the block into
   that receiver's SDRAM ring.

SDRAM layout [C]: receiver region `0x0c2e3600 + rx*0xcbbcc`. The ring is at region+0x90944,
with 0x77a (1914) slots of 0x1b4 bytes: a **4-byte** header + 216 s16 (corrected by the verifier:
0x1b4 = 4 + 0x1b0). `rec_ring_commit` writes header byte 1 (flag from 0x2041089f[rx]) and byte 2
(the source argument); bytes 0 and 3 are not written there [C]. That is
about 25.8 s at 16 kHz. The write index is the u16 at region+0x15c50e. The SD writer reads the
ring (0x200a04e0, 0x200a0f78, 0x200a1050, ...) and writes WAV files. Those functions are in the
recorder engine 0x2009fc00-0x200a6500 (127 functions, only partly named here). The ring is
long enough to also be the **PRE-REC** buffer [I].

### 5.2 TX recording
`rec_tx_audio_step` (0x200f4dd4) drains MIC reader 0 and decimates it x3 to 16 kHz
(`pcm_decimate_mono` mode 2). When the recorder is recording TX audio it stages the samples
through `rec_stage_tx_block` (0x200f4c10) into the same per-receiver staging and SDRAM rings.
That matches "QSO RECORDER > TX REC Audio" (Direct / Monitor). [C mechanism, I meaning]

### 5.3 Playback and voice TX
`play_step` (0x200f55f4) runs while 0x2041052d is set. It reads the SDRAM play ring
(control 0x0c371f00: rd +0x40, wr +0x42; 2000 entries of 0x124 bytes at 0x0c2e3600 =
4 header bytes + 6 x 12 stereo s16 @16 kHz = 4.5 ms). It waits until the destination queue
has 6 free slots [C]:
- **to the modulator** (voice-TX memory, or a QSO-recorder reply), when `0x200a6274()==1` or
  0x20410599==1: mono (L) into the MOD queue, so SSIF0 TX source 1 is zero-stuffed x3 and
  scaled by 0x204107cc[2];
- otherwise **to the speaker path**: stereo into the DR_PLY queue, then SSIF3 TX.

Header byte 0 goes to 0x20410898+3 and bytes 1-2 to +0xc (the position/marker shown by the
player [I]).

### 5.4 WAV files [C]
- Files: `C:\IC-9700\Voice\...` (QSO recorder), `C:\IC-9700\VoiceTx\voicetx1..8.wav` (voice
  TX memories), `C:\IC-9700\Reply\reply.wav` (DV auto-reply). `U:` variants exist (USB) [I].
- Format: RIFF/WAVE, `fmt ` PCM tag 1, **16000 Hz, 16-bit**, 1 or 2 channels
  (`wav_write_fmt` 0x200f6b6c takes the channel count from 0x204108f0[file]). Byte rate is
  32000 x ch and block align 2 x ch. `wav_parse_fmt` (0x200f672c) accepts nothing else, so a
  file at any other rate or width is refused on playback.
- A LIST/INFO chunk with `ICRD` (date, 11 bytes), `INAM` (title "IC-9700 Voice Recorder Data"
  plus frequency/mode fields) and `ICMT` (comment: call-sign fields) is built by 0x200f7534
  (recorder) / 0x200f78cc (voice TX, title "IC-9700 Voice TX Data", per-slot data at
  0x204b01b4 + slot*0xf5).
- Voice TX length is capped at 90 s (data size / 32000 clamped to 0x5a at 0x200f8794). [C for
  the clamp; verifier note: the code clamps a u8 seconds field computed from a file's data size
  (and assumes mono, 32000 B/s). The advanced manual (section 3) states "up to 1 and a half
  minutes" per memory. The place that stops a recording at 90 s was not located, so the
  recording limit itself is [I].]

## 6. Audio scope (FFT + oscilloscope) [C]

Settings at 0x2047f031+0x80..0x83 (defaults from 0x2000a33c: 0, 4, 0, 0) [C]:
+0x80 channel (MAIN/SUB, resolved by 0x200099bc into 0x2041002c+3 = 0 MAIN, 1 SUB, 2 none);
+0x81 sweep index 0..5; +0x82 [U]; +0x83 FFT ATT index 0..3.

**Oscilloscope** (`ascope_osc_feed` 0x2000a274, 48 kHz). Each column holds a min/max pair; a
column is 1, 3, 10, 30, 100 or 300 samples (table 0x202e8050). The ring is 384 columns
(0x20415dc4) and 192 columns are copied for display (+0x600). With 48 samples per ms, the six
speeds are 1/3/10/30/100/300 ms per division if 8 divisions span 384 columns [I]. Sweep index
5 uses `ascope_osc_feed_roll` (0x20009be8), a free-running roll; it too reads 0x202e805c[5]
(4000) as the period at which it marks a 192-column display window (verifier). The others use
`ascope_osc_feed_triggered` (0x20009e98): rising zero-crossing trigger (previous sample < 0,
current >= 0). The 0x202e805c value (2000 or 4000 samples) is used two ways (verifier, [C]):
as an auto-trigger after that many **consecutive exactly-zero samples** (state 0x2041002c+6,
so silence still sweeps), and as the hold-off count (+4) before the trigger re-arms.

**FFT**. 16 kHz samples of the selected receiver (`ascope_fft_feed` 0x20009b14) are multiplied
by a **Hann** window (0x202ee9a4, 1024 floats) into one of two float frames (0x20429c04 /
0x2042ac04). At 1024 samples (64 ms) the frame is handed to `dsp_fft_task`.
`ascope_fft_compute` (0x20056430) is an in-place real split-radix FFT. It computes
10*log10(re^2+im^2) for bins 0..255 (0-4 kHz at 15.6 Hz per bin) and maps the 60 dB window
`[73,133]`, `[83,143]`, `[93,153]` or `[103,163]` dB (FFT ATT 0/10/20/30, table 0x202ee974) to
0..255 bytes at 0x2042bc04. log10 is the libm call 0x202e3778 [I].

## 7. RTTY FFT tuning display [C]

`rtty_fft_step` (0x20055eb8) enables itself when the current screen is 0x0e (the RTTY DECODE
screen, `0x200315e8`) and the receiver's mode class (`0x200255d8`) is 2 (RTTY). It flushes FMT
reader 1 on a change. `rtty_fft_push_block` (0x20055dbc) keeps every **8th** SSIF5 sample
(6 kHz), converts it to float and fills 1024 samples (0x2042be0c, 171 ms), then posts the task.
`rtty_fft_compute` (0x200560f4) applies a half-table **Hamming** window (0x202ed97c, 512 floats
mirrored), runs the real FFT (cos table 0x202ee17c) and maps 72..132 dB to 0..255 over the bin
range `0x202ee994[sel]`. Only sel 0 is used (bins 265..488 = 1553..2859 Hz). The result
(0x2042ce0c) is published per receiver every 0x70 ticks (0x20429582 + rx*0x201, with a sequence
byte). The display centres on **2210 Hz** (`(1500 + 2210*512)/3000 - 52` at 0x20055d78), the
centre of the 2125/2295 Hz tone pair. The three unused bin ranges (centres about 1000, 1500
and 2000 Hz) suggest shared code with Icom's PSK/other-tone variants; `C:\IC-9700\Decode\Psk`
and "PSK Decode" strings exist too [I].

## 8. Tone squelch decoders (CTCSS / DTCS) on the main CPU [C]

This answers SQ6EMM's open question about who reads DX_FMT. The main CPU itself runs a
CTCSS/DTCS detector on SSIF5, the per-receiver demodulator stream, and feeds the result into
the AF gate:
- `tone_decoder_feed` (0x200ed8c4) resamples the 48 kHz stream with a 16.16 fractional step
  (0x204aef74 + rx*8, step = 48000*65536*10/rate_x10) and passes the **top byte** of each
  sample (signed 8-bit) to `tone_decoder_sample_in` (0x200eed54).
- CTCSS (`ctcss_decoder_start` 0x200ed710 -> `ctcss_detector_init` 0x200ee03c): the tone comes
  from table 0x2030eb5c (Hz x10, 67.0..254.1, the 50 standard tones, plus one 150.0 entry), and
  the detector rate is 1111.1 Hz. `tone_osc_coeffs` (0x200eddd4) makes the cos/sin pair from a
  quarter-wave Q15 sine (0x2030ebe8, 2048 steps per turn, interpolated), so this is a quadrature
  correlator or Goertzel-type detector [I on the exact form].
- DTCS (`dtcs_decoder_start` 0x200ed79c -> `dtcs_detector_init` 0x200ee1a8): the code comes
  from table 0x202ebcc8 (104 codes), the rate is 2150.4 Hz = 16 x 134.4 bit/s, and the 23
  cyclic rotations of the Golay codeword (0x20040880) are matched 12 bits at a time
  (`dtcs_match_word` 0x200ee354, `dtcs_bits_process` 0x200ee3b0).
- `tone_decoder_kind` (0 none, 1 CTCSS, 2 DTCS) and `tone_decoder_matched` are read by
  `rx_af_gate_update` (0x20054dcc) at 0x20054e90/0x20054ea0.
- State 0x204af004 + rx*0xcc: +0x55 kind/state (1, 2, 7, 8), +0x8a 23 rotations, +0xb8 shift
  register, +0xc8 detected. Per-receiver shadow fields 0x204799dc + 0x58d.. + rx*0x4e.

Consequence for the emulator: tone squelch (TSQL/DTCS) and tone scan only work if SSIF5 carries
the receiver's sub-audible tone. Without that, a TSQL-protected channel stays muted.

## 9. Levels, MOD input and the FPGA parameter shadow

The CPU turns settings into the parameter shadow **0x204799dc**, whose dirty flag is +0x3b. A
job queue elsewhere sends the shadow to the FPGA/units (gates 16-17, 06-radio-core). [C for
the writes, owner elsewhere]

Connector settings block (0x204811ab+0x80..0x90). Each offset follows the CI-V 1A 05
0100..0116 order. The code checks four of the pairs (output select -> IF level vs AF level).
[C for the code, I for the exact item names]

| off | item | | off | item |
|---|---|---|---|---|
| 0x80 | ACC output AF/IF | | 0x89 | USB IF level |
| 0x81 | ACC AF level | | 0x8a | LAN output AF/IF (selects SSIF0 vs SSIF3 RX) |
| 0x82 | ACC AF SQL | | 0x8b | LAN AF SQL (LAN audio follows squelch) |
| 0x83 | ACC AF beep/speech | | 0x8c | ACC MOD level |
| 0x84 | ACC IF level | | 0x8d | USB MOD level |
| 0x85 | USB output AF/IF | | 0x8e | LAN MOD level (-> shadow +0x57e) |
| 0x86 | USB AF level | | 0x8f | DATA OFF MOD |
| 0x87 | USB AF SQL | | 0x90 | DATA MOD |
| 0x88 | USB AF beep/speech | | | |

- `acc_out_level_apply` 0x20054170, `acc_mod_level_apply` 0x200541d4, `usb_out_level_apply`
  0x200541fc and `usb_mod_level_apply` 0x20054268 map these through 3-point piecewise-linear
  tables (0x202ed8a4/b0/bc, `util_interp_u8` 0x20108794) into 0x20410201..4. MIC gain
  (setting +0x509) goes to 0x20410200 (`mic_gain_set` 0x200546c0). [C]
- `tx_mod_input_update` (0x200542fc) builds the MOD-input mask from DATA OFF MOD or DATA MOD
  (table 0x202ed8c2: MIC=1, ACC=2, MIC+ACC=3, USB=4, MIC+USB=5, LAN=8). While transmitting it
  sets the CPU's SSIF0 TX source: 1 when the voice-TX player is active (`0x200a6268`), 2 when
  the mask has LAN. It writes mask/MIC-gain/LAN-level into shadow +0x538..+0x57e. [C]
  Verifier refinements [C]: source 1 needs the MIC bit in the mask, DATA off, and
  `0x200a6268` (0x2041058d+3); **or** `0x2020b684` alone (0x2041134a bit 1 and 0x20410599 = 1,
  the reply-playback flag that `play_step` also tests). The table is only used when the mode's
  descriptor (0x202e9cf8[mode*3+2] bit 0) allows MOD selection; otherwise the mask is the
  default byte 0x202ed89c (= 0, nothing). The shadow writes were not re-checked.
- AF gain: 0x2041061c[rx] (0..255, CI-V 14 01) -> shadow +0x596 + rx*0x4e
  (`af_level_to_shadow` 0x20054150). [C]
- CI-V 14 0B (MIC), 14 0E (COMP, value*11>>8 = 0..10), 14 15 (monitor), 14 16 (VOX gain) and
  14 17 (anti-VOX) end in the generic item setter 0x2009d12c with item ids 0x0a, 0x0c, 0x0e,
  0x32 and 0x33 (thunks 0x200fb2b4, 0x200fb410, 0x200fb404, 0x200fb438, 0x200fb444). From
  there the value reaches the shadow. **No sample-level code exists for compression, VOX,
  anti-VOX or monitor**; they are FPGA functions. [C for the setters, I for "FPGA only"]

### Beeps [C, except where marked]
- `beep_request(id, ch)` (0x2000bb58, 95 callers) starts beep id 1..14 from table 0x202e82a4,
  whose entries are {u32 class 0/1/2, u16 *sequence}. Ids >= 15 mean (id-14) played even when
  beeps are off. Otherwise the enable comes from setting +0x2e.
- Sequence word: low byte bit 0 = tone on, bits 1-7 = tone index (5 = end); high byte =
  duration in beep ticks (0x204aeeb4+1+ch, tick period [U]).
- Tone index 0/1 levels are base level (0x2041003f[idx]) x Beep Sound MAIN/SUB
  (+0x45/+0x46, 50-200 %) / 100.
- The CPU only toggles tone_on (beep channel +2) and the level (+9) in the beep struct and sets
  the shadow dirty flag (`beep_tone_on/off`). [C] No beep samples go through any SSIF: every
  SSIF TX source is accounted for (silence, MOD queue fed only by `play_step`, LAN-MOD queue,
  DR_PLY queue fed only by `play_step`) [C, verifier]. **That the tone is generated in the
  FPGA** is then the natural conclusion but [I] (the shadow job that forwards the struct was not
  read).
- Two beep channels (MAIN/SUB) at 0x204169f8, 12 bytes each.

### TX audio meter [I]
`tx_audio_peak_collect` (0x2009ae84) takes the peak |x| of SSIF4 blocks.
`tx_audio_meter_step` (0x2009af3c) converts it every 5 ticks through table 0x2030a614 to
0..72 (0x2041044e) and draws it with 0x20099dc8. It runs only while transmitting (0x204105fa
bit 7 / 0x20471f04+1).

## 10. LAN (RS-BA1) audio path [C unless marked]

- **RX to network.** SSIF0 RX (or SSIF3 RX for IF), soft-muted, goes into ring 0x20573340
  (28800 stereo frames = 0.6 s; indices at +0x1c200/+0x1c202). `lan_rx_audio_task`
  (0x201fe6ec) runs every 960 frames (20 ms). It decimates by **sample dropping** to the
  session rate code (+0xa4): **7 = 8 kHz (160 samples), 8 = 12 kHz (240), 1 = 16 kHz (320),
  9 = 24 kHz (480), 6 = 48 kHz (960)**. It encodes as **u-law** (flag 0x80, 0x20203bd4),
  **8-bit offset-binary** (flag 0x10, `pcm8_from_s16` = (x>>8)+0x80) or **PCM16**. Mono or
  stereo comes from the session format flags (+0xa5..+0xa7) [I for which flag is which].
- **Network to TX.** `lan_tx_audio_task` (0x201fe194) receives packets (payload clamped to
  0x554 bytes; samples = bytes/2 for PCM16, bytes for u-law and 8-bit), decodes them (`ulaw_decode_block`
  0x20203c10, `pcm8_decode_block` 0x20203cbc) and **zero-stuffs** to 48 kHz (x6/x4/x3/x2,
  `pcm_interpolate_zero_stuff` 0x200f57c8). It writes 960-frame blocks into ring 0x2058f544.
  When a packet is missing it inserts zero frames: 960 per 20 ms, or for 48 kHz PCM16
  alternately 682 and 278. 1920 bytes do not fit one 0x554-byte payload, so 48 kHz 16-bit
  audio travels as packet pairs of 682 + 278 samples.
  Verifier: the RX sender (0x201fe830-0x201fe8e0) splits each 20 ms block into chunks of at
  most 0x554 bytes (first packet flag 0x81, then 0x80), so for **mono** 48 kHz PCM16 the pair
  682 + 278 is [C] in both directions. For **stereo** 48 kHz PCM16 (3840 bytes) the same loop
  gives three packets (682 + 682 + 556 frames' bytes), and the TX gap-filler's 682/278 rule
  would then not match; whether stereo 48 kHz PCM16 is offered at all is [U].
- Verifier [C]: `lan_tx_audio_task` decodes a received packet only while the SSIF0 TX source
  is 2 (LAN, 0x200e6cdc at 0x201fe330); otherwise it writes the same number of zero frames
  (0x201fe058 -> memset), so network audio is discarded unless LAN is the selected MOD input
  and the radio is transmitting.
- **Jitter buffer.** `lan_tx_ring_read36` (0x201fde48) starts at
  `(latency_ms/20)*960 + 5760` frames (latency = session +0x6c) and keeps a running count at
  0x20411238+6. It returns the left channel only.
- The SSIF0 TX gain table index follows the same rate code (`lan_tx_rate_index` 0x201fe938).
- There is no resampling filter in either direction, so 8 kHz LAN RX audio is aliased unless
  the FPGA's AF is already band-limited (it is: the SSB/FM AF filters stop at about 3-4 kHz) [I].

## 11. Constants and limits

| what | value | where |
|---|---|---|
| I2S block | 36 samples @48 kHz (0.75 ms) | DMA count 0x240 |
| tick | 250 us (4 kHz), pumps polled | 0x20005c74 |
| WS sync | 2000 MTU2 counts, about 10 edges of P2_9 | 0x200e6158 |
| soft mute | 0..480 steps, +1/-2 per sample | 0x200e6c0c |
| recorder rate | 16 kHz, 16-bit, 1/2 ch | 0x200f6b6c |
| record block | 216 samples (13.5 ms); 1914 slots per receiver (25.8 s) | 0x200f4aec |
| play entry | 72 stereo samples (4.5 ms); 2000 entries (9 s) | 0x200f55f4 |
| voice TX max | 90 s | 0x200f8794 |
| audio-scope FFT | 1024 pt Hann @16 kHz, 256 bins, 60 dB windows from 73 dB | 0x20056430 |
| RTTY FFT | 1024 pt Hamming @6 kHz, 72-132 dB, centre 2210 Hz | 0x200560f4 |
| oscilloscope | 384 columns, 1/3/10/30/100/300 samples per column | 0x202e8050 |
| CTCSS detector | 1111.1 Hz, 8-bit input | 0x200ee03c |
| DTCS detector | 2150.4 Hz (16 x 134.4) | 0x200ee1a8 |
| LAN ring | 28800 frames each way | 0x201fdc8c |
| LAN packet | 20 ms; at most 0x554 payload bytes | 0x201fe29c |
| LAN rates | 8/12/16/24/48 kHz codes 7/8/1/9/6 | 0x201fe784 |

## 12. v14 (SQ6EMM) differences in this subsystem [C]

The audio driver, queues, recorder, player, scope, tone decoder, beeps and LAN audio
functions are byte-identical to E1.50, with these exceptions. Every site is a `bl` re-pointed
to a trampoline at 0x202f74b8..0x202f75a0. Each trampoline loads a hook pointer from the table
at 0x202f73d0.., calls the ICAP runtime hook if it is non-zero, and falls back to the original
callee.

| site | stock call | trampoline | hook slot | effect |
|---|---|---|---|---|
| 0x200f5328 (rec_rx_step) | pcm_decimate_stereo | 0x202f74b8 | 0x202f73d0 | ICAP gets every raw 48 kHz SSIF1 block (r1), then the stock decimation runs (`audio_read`) |
| 0x200b8e70 (main-loop call right after rtty_fft_step at 0x200b8e6c) | 0x20031610 | 0x202f750c | 0x202f73d8 | runs a hook after the stock call (screen/decoder tick) |
| 0x20055f48 (rtty_fft_step) | mode-class 0x200255d8 | 0x202f7540 | 0x202f73dc | hook can claim "RTTY", which enables the SSIF5 FFT feed in other modes |
| 0x20055e78 (rtty_fft_feed) | fmt_queue_used | 0x202f7560 | 0x202f73e0 | hook can take over SSIF5 reader 1 |
| 0x20055e94 (rtty_fft_feed) | fmt_queue_get | 0x202f7580 | 0x202f73e4 | hook gets the SSIF5 (DX_FMT) blocks |

Verifier [C, from the v14 trampolines]: 0x202f74b8 calls the hook (with r0 = the 48 kHz block)
and then the stock decimator; 0x202f750c calls the stock function and then the hook; but
0x202f7540, 0x202f7560 and 0x202f7580 **replace** the stock callee whenever their slot is
non-zero (they do not call 0x200255d8/0x200e6a38/0x200e6a90 themselves), so the ICAP hook must
do the queue read itself. Byte diff of the audio code ranges (0x20009000-0x2000c000,
0x20054000-0x20057000, 0x200e5900-0x200e7800, 0x200ed700-0x200ef000, 0x200f4a00-0x200f9000,
0x201fdc00-0x201fea60, 0x20203b00-0x20203d00) finds exactly these image sites. The ICAP files
also patch audio code **at run time** (per 13-v14-icap, not re-checked here): 0x200e76d0 and
0x200543a4 (MOD-source lookup in `tx_mod_input_update`) by ICAPTX; 0x2005641c, 0x20056710
(FFT compute), 0x20055d78, 0x20055d94 (RTTY draw centre) and 0x20055ec8 (RTTY step) by ICAPRT.

So v14 taps **SSIF5 (the demodulator stream) as well as SSIF1**. CUSTOM-FW.md section 2.4
called that the best lead for a flat FM tap. Which ICAP file uses these three hooks is for
13-v14-icap.
ICAPTX's `tx_audio_write` is installed at run time (0x200e76d0 in `lan_mod_refill`), not in the
image.

## 13. Across the 31 official versions

From fwdiff-b's function matcher (`scratch/agents/fwdiff-b/match_*_1.50-E.pkl`), checked here with
size, opcode signature and word diffs (`ver3.py`, `wdiff.py`). Most functions in this
subsystem are the same in every release apart from relocated literals. The real changes [C]:
- **Audio-scope FFT doubled from 512 to 1024 points in J1.42** (and so E1.50, since E jumped
  from 1.31). The J1.41 `ascope_fft_compute` (0x2005521c) uses N=512 (`0x1ff`, `0x100`, `0x200`,
  `0x7e`) where 1.42+ uses 1024. The J1.02 version is 1432 bytes against 1300 later.
- LAN RX/TX audio tasks grew by 12 bytes in E1.23 (J1.24): 0x201fe194/0x201fe6ec. In 1.21-E
  they are 716/524 bytes, in 1.23-E 728/536.
- `play_step` gained one instruction in 1.30 (412 -> 416 bytes); the queue-free test moved to
  the new `0x200a6274` predicate.
- `rec_tx_audio_step` grew from 248 to 288 bytes between J1.03 and 1.05.
- The tone-decoder start/stop functions use a per-receiver shadow stride of 0x34 up to J1.32
  and 0x4e from J1.40 (shadow layout change).
- `0x200e6158`/`0x200e647c` (SSIF start/stop) differ in 1.06-1.11 only (trivial).

## 14. Emulator notes

- SSIF5 should carry something per receiver (word0 MAIN, word1 SUB). Silence is fine unless
  TSQL/DTCS or the RTTY FFT is wanted. For tone squelch it must contain the tone.
- SSIF4: TX audio. Silence is fine; the TX meter and TX recording read it.
- SSIF0 RX (and SSIF3 RX when LAN output = IF) only matter for LAN audio.
- The audio scope needs SSIF1 only. FFT at 16 kHz, oscilloscope at 48 kHz.

## 15. Cross-references (other subsystems)

- 02-interrupts-drivers: tick ISR 0x20005c74 (GIC 154), MTU2 helpers 0x20005ed4/0x20005f24,
  bit helpers 0x20408928/0x20408940, DMAC base model.
- 06-radio-core: parameter shadow 0x204799dc (+0x3b dirty, per-receiver blocks), the AF-gate
  state machine 0x20054dcc, mode-class 0x200255d8, settings block 0x204811ab, setting setter
  0x2009d12c and table 0x2030aaa0.
- 10-network: LAN session 0x205ba1ac (+0x6c latency, +0x9e..+0xa7 audio format), packet
  framing, the 0x554 payload limit (rsba1 notes).
- 11-storage-update: the recorder engine and SD writer 0x2009fc00-0x200a6500, WAV I/O
  0x200f6000-0x200f9000, SDRAM layout 0x0c2e3600-0x0c52531c.
- 03-ui-screens: audio-scope and RTTY drawing (0x20055aa8, 0x20099dc8), screen id
  0x200315e8 (0x0e = RTTY DECODE).
- 13-v14-icap: the hook slots 0x202f73d0/d8/dc/e0/e4 above.

## 16. Open questions

1. Values and writer of the SSIF0 TX gain table 0x204107cc[5] (RW data init or run-time).
2. What SSIF3 RX really carries: IF (12 kHz IF, by the LAN AF/IF selector) or a second AF tap.
   This needs a capture or the FPGA side.
3. Is SSIF4 the mic (DX_MIC) or the processed TX audio (after COMP/filters)? TX REC
   "Direct/Monitor" may switch what the FPGA puts there.
4. The beep tick period (0x204aeeb4 counters), and how tone index maps to frequency in the
   FPGA.
5. The RTTY bit decoder: confirm it is in the FPGA/DV-DSP by finding where the decoded
   characters enter the main CPU (likely an FPGA/unit register read).
6. The exact CTCSS detector maths in 0x200eed54/0x200ee8f8 (Goertzel vs I/Q integrate-and-dump),
   its thresholds, and the meaning of decoder states 7/8 (tone scan vs squelch).
7. The task context of `dsp_fft_task` 0x200568b8 (no direct `bl`; task creation not located).
   Verifier: `audio_rec_play_step` 0x200f57b0 is called from the main loop at 0x200b8db4 and
   from three other loops at 0x20069180, 0x2006ba78 and 0x2006c1c4 (each followed by
   0x200f13c0); `rtty_fft_step` from 0x200b8e6c and `tone_decoder_step_all` from 0x200b8ecc,
   all in the same 0x200b8xxx main-loop body.
8. The rest of the recorder engine (0x2009fc00-0x200a6500): the file naming scheme, the
   split-file size, and the PRE-REC length versus ring size.
9. Session format flags +0xa5/+0xa6/+0xa7 vs the conninfo codec byte (u-law/8-bit/stereo
   mapping).
10. What the v14 hook at 0x200b8e70 (slot 0x202f73d8) does in the ICAP runtime.

## 17. Verification (skeptic pass, 23 Nov 2026)

An independent pass re-disassembled every cited address in E1.50 and v14 (capstone plus an
own literal-pool xref finder that searches both directions; scripts in
`scratch/fwstudy/07-audio-dsp-verify/`: `d.py`, `xr.py`, `bl.py`, `blonly.py`). No emulator
runs. Result per key claim:

| # | claim | verdict |
|---|---|---|
| 1 | CTCSS/DTCS on the CPU from SSIF5, 1111.1 / 2150.4 Hz, top 8 bits, gates AF | **confirmed**. CTCSS init returns 0x2b67 and the start routine stores the fixed step 0x2b334f (= 43.2 x 65536, 48000/43.2 = 1111.1 Hz); DTCS init returns 0x5400 and builds 23 12-bit rotations (`bfc` 12..31, 23-bit rotate); `sbfx` bits 8..15 with -128 clamped to -127; 0x20054e90/ea0 set gate bit 1 when kind != 0 and not matched |
| 2 | SSIF5 = 2 ch x 2 readers, reader 0 tone, reader 1 RTTY | **confirmed** (stride 0x244, rd[reader] at +0x241; reader 0 at 0x200ed8f8/0x200ed918, reader 1 at 0x20055e78/0x20055e94; `fmt_queue_get` has exactly these two callers). The **name DX_FMT** is by service-manual order only, so that part is [I] (the section 2 table already says so) |
| 3 | RTTY FFT: /8, 1024 pt Hamming, 72..132 dB, centre 2210 Hz, screen 0x0e + mode class 2 | **confirmed** (window w[0] = 0.08; doubles 72.0/255.0/60.0; bin table sel 0 = 265..488; extra TX/swap conditions also disable it) |
| 4 | Audio-scope FFT 1024 Hann, 16 kHz, 256 bins, FFT ATT windows | **confirmed**, with one correction: the 16 kHz feed is duty-cycled (section 5.1), not "after a startup count" |
| 5 | Oscilloscope 384 columns, {1,3,10,30,100,300}, idx 5 roll, others triggered with timeout | **confirmed**, refined: the "timeout" is a run of exactly-zero samples plus a re-arm hold-off, and roll also uses the 4000 value (section 6) |
| 6 | Soft-mute 0..480, +1/-2, curve 0x2030e871, LAN only, opened by 0x2041020c[rx] | **confirmed** (8 callers, all in the SSIF0/SSIF3 RX pumps; curve linear 0..255) |
| 7 | SSIF0 TX source 1 = 16 kHz x3 zero-stuffed, gain [2]; LAN index 0..4 | **confirmed** (jump table 7/8/1/9/6 -> 0/1/2/3/4, others and 0xff -> 4). Gain table writer still not found: 0x204107cc lies past the image end (0x2040a334), only one literal reader |
| 8 | Recorder 16 kHz plain /3; rings 1914 x 216; play ring 2000 x 72 stereo | **confirmed**, slot header is 4 bytes not 2 (corrected) |
| 9 | WAV PCM 16000/16-bit/1-2 ch, LIST/INFO ICRD/INAM/ICMT, 90 s | **confirmed** for format and chunks (ICRD via `adr` at 0x200f7580, size 11); the 90 s is a clamp on a computed length field [C] and the recording limit itself [I] (manual agrees: 1.5 min) |
| 10 | LAN rate codes, sample drop / zero stuff, u-law / 8-bit / PCM16, 28800-frame rings, 20 ms | **confirmed** (u-law bias 0x84 encoder 0x20203b3c; ring size 0x7080; decimator 0x200f4cd4 drops samples). `pcm8_from_s16` adds 1 for negative input (rounding), as the JSON says |
| 11 | SSIF3 RX replaces SSIF0 RX when +0x8a == 1; = IF | code **confirmed** (0x200e6de0 `!=0` bails, 0x200e72a8 `==1`); the ACC/USB pairs at 0x20054170/0x200541fc follow select -> IF level / AF level; the IF meaning stays [I] as tagged |
| 12 | MOD-input mask table, source 1 / 2 while transmitting | **confirmed** with refinements (DV/reply predicate 0x2020b684, default mask 0 for modes without MOD selection; section 9) |
| 13 | Beeps: 14 ids, 2 channels, u16 steps, Beep Sound scaling, tone in FPGA, no SSIF samples | ids 1..14 (table 0x202e82a4, class 0/1/2), 95 `bl` callers, sequence format and +0x45+ch scaling **confirmed**; "tone comes from the FPGA via the shadow" **downgraded to [I]**: the values go into the beep struct 0x204169f8 and only the dirty flag is set in the shadow |
| 14 | No decoder/filter/NR/comp/VOX; all consumers accounted | consumers **confirmed**: every queue and both LAN rings are touched only through their API (literal xrefs) and every API `get` has the callers listed; the DMA buffers are touched only by the driver. The negative conclusion stays [I] as tagged |
| 15 | v14: 5 image sites, three in the RTTY feed | **confirmed** by byte diff of the audio ranges; refined: the three RTTY trampolines replace the callee rather than chain to it, 0x200b8e70 is the next main-loop call rather than the caller of `rtty_fft_step`, and more audio sites are patched at run time by ICAP (section 12) |
| 16 | Scope FFT 512 -> 1024 in J1.42; LAN tasks +12 B in E1.23 | **confirmed**: FFT ATT table xref leads to the FFT in each image; J1.41 (0x2005521c) and E1.31 (0x20054d44) use 0x1ff/0x200, J1.42 (0x20055244) uses 0x3ff/0x400; LAN TX/RX tasks 716/524 B in 1.20-E and 1.21-E, 728/536 in 1.23-E, 1.24-E and 1.50-E |
| 17 | 48 kHz PCM16 as 682 + 278 packet pairs | **confirmed for mono** (RX send loop splits at 0x554; TX gap-filler alternates). **Overstated for stereo**, which would need three packets [U whether offered] |

Random sample of the JSON (18 functions, seed 7, all re-read): `wav_check_riff`, `mic_queue_free`,
`ascope_active_get`, `ulaw_encode_block`, `ply_queue_put`, `mod_queue_reset`, `beep_tone_off`,
`rec_queue_reset`, `ascope_fft_push_sample`, `lan_ring_used`, `lan_mod_queue_reset`,
`ctcss_detector_init`, `ssif4_rx_pump` (word 1 of each group confirmed), `ply_queue_reset`,
`mod_queue_put`, `rtty_fft_poll`, `rtty_fft_compute`, `lan_mod_queue_get`: all names and roles
correct. `ulaw_encode_block` was raised from [I] to [C] (its encoder is a standard G.711 u-law).

Tables re-read (layout and values): FFT ATT 0x202ee974, RTTY bin ranges 0x202ee994,
oscilloscope tables 0x202e8050/0x202e805c, MOD mask 0x202ed8c2, beep table 0x202e82a4 and the
beep channel struct 0x204169f8, slot order 0x2030e868, CTCSS tones 0x2030eb5c (50 + 150.0),
DTCS codes 0x202ebcc8 (104, octal 023..754), FMT and MIC queue layouts. All correct.

Changes made: section 1 (beep path wording), 5.1 (FFT duty cycle, 4-byte slot header), 5.4
(90 s tag split), 6 (trigger semantics, roll period), 9 (MOD-source conditions, beep tags), 10
(stereo packets, LAN TX discard when LAN is not the MOD source), 12 (trampoline semantics,
run-time patch sites), 16 item 7 (callers found). The JSON was updated to match.
Not re-checked: the per-receiver recorder gating (0x20410545 etc.), the shadow offsets
+0x538..+0x57e and +0x58d.., the CI-V 14 xx thunks, the TX meter, and the cross-version items
other than the two in claim 16.

<!-- synthesis-notes:start -->
## Synthesis notes (15, cross-study)

Added by the synthesis pass. See README.md for the whole-firmware view.

**Incoming cross-references**
- 01-boot-rtos: block routines 0x200e6d60..0x200e7698 polled from the 4 kHz MTU2 ch3 tick; audio threads 0x200f8af4/0x200f9fe4/0x200fa1a0/0x200faba4.
- 02-interrupts-drivers: SSIF data lines (SSIF1 DX_REC, SSIF3 DX_IF, SSIF4 DX_MIC, SSIF5 DX_FMT); all SSIFs use SSIF0's clocks (SSIPMD_CIM 0x4501).
- 10-network: LAN audio sources around 0x201fde0c feed the RS-BA1 audio stream.
- 11-storage-update: WAV writer 0x200f6194/0x200f64bc/0x200f6678.
- 12-front-usb-io: beep_request 0x2000bb58 and the speaker/phones/USB levels.
- 13-v14-icap: ICAP takes RX audio from hook 8 (96-tap FIR, decimate by 6) and replaces the LAN-audio fetch 0x201fde48 for TX.

**Open questions answered elsewhere**
- v14 hook at 0x200b8e70 (slot 0x202f73d8): hook 10, the decode-text pump to the RTTY decode screen (13 §6).
- Where RTTY text enters the main CPU: 13 shows the decode text buffer 0x2041965c written through 0x2003329c [I].
- Context of dsp_fft_task 0x200568b8: a static RTX thread, priority 44, live id 6 (01 §8.6).

**Conflicts noted**
- This doc puts AF filtering, NR, AGC and the like in the FPGA, with parameters in the shadow at 0x204799dc. 08 found that filter, AGC, NR and PBT changes moved no FPGA register, even with the commit handshake forced in the emulator. Both cannot be fully right. Possible explanations are a shadow region that is sent on another path, the emulator's FPGA model missing a register range, or DSP elsewhere. This is a top-ranked open question in the README.
<!-- synthesis-notes:end -->
