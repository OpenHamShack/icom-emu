# IC-705 SHARC DAI, sample carriers and codec selection

**[static]** Analysis of the **3.06 IF DSP program**, using the existing decoded
705E140 `patched/stock-705E140/fpga-flash.bin`. It is byte-identical, over the
whole 2 MiB, to the existing 705E141 `dsp.image.bin` (SHA-256
`0bf7c9921e3c603dda92a7cac2f688a100f39084fd4fe115efcf82d454fdadf4`).
PM addresses below are **VISA short-word addresses**, not byte offsets or
fixed-width instruction numbers. DM addresses are normal-word addresses.

**[inferred] F6 verdict (2026-12-27): the pre-1.26 DSP program cannot initialise
the TI codec.** The decoded 1.24/DSP 3.02 startup supports AK4951A only, at
both positions. 1.26/DSP 3.03 adds FLAG11/FLAG12 sampling and independent
TLV320AIC3105 initialization for IC251 and IC301. The codec code is unchanged
in 3.06 after relocation. The dated comparison below gives per-version
addresses. This supplies a concrete compatibility cause for a TI-fitted
board's firmware floor; no hardware downgrade was attempted.

**[inferred]** A second distinction matters for D1: `0x12ee75` is the **TX FM
modulation** callback. It accumulates phase and makes two quadrature outputs.
The FM receive/discriminator path is reached through primary callback
`0x12ba10`. Following only `0x12ee75` cannot establish the receiver AF path.
The comparison word `22000013` selects the USB **upper-sideband** mode;
it does not select a USB sound-card transport.

## Evidence and reproducibility

**[static]** Base: `base/icomemu` at `d5b87c4`. The supplied bundle contains
neither `feature/7300-dsp-raw` nor the other referenced branches. No different base was substituted. Local MIT Open705
SHARC assembler/board material in the earlier `o9-loadfix` private output was
useful for an independent check of register encodings and routing constants;
no external driver or engine source was imported.

**[static]** The shared flash's SHARC slot starts at `0x40008`. Reversing the
bit order in each SPI byte exposes ADI loader blocks after the `0x600`-byte
kernel. There are 230 ordinary blocks before FINAL_INIT at normalized stream
offset `0x22dd0`: 95 INIT_L32, 113 ZERO_LDATA, 19 INIT_L16, two INIT_L48 and one
ZERO_L48. Odd INIT_L16/INIT_L48 counts have one padding word. Treating the
program as contiguous six-byte instructions gives wrong addresses.

**[static]** The committed probes read **already-decoded shared flash only**.
The DAI probe parses those loader blocks and symbolically reduces the straight-line
DAI setup to 46 masked writes, without assuming reset values for untouched
bits. It rejects instructions outside its supported subset. It is not a
general disassembler, a SHARC emulator, or a DAT container decoder.
The DAT containers are **not encrypted**; `build_flash.py` decodes them.
Private working disassembly and schematic extracts are outside version control.

```sh
python3 machines/ic705/tools/sharc_dai_probe.py \
  private/ic705/patched/stock-705E140/fpga-flash.bin \
  > private/out/sharc-dai-codec/routing.json
python3 -m unittest discover \
  -s machines/ic705/tools -p test_sharc_dai_probe.py
```

**[static]** Schematic source: the private service manual, PDF page 41
(MAIN 2/8, AK4951A), and page 49 (MAIN 2/8, TLV320AIC3105). Labels were extracted
with `pdftotext -bbox` and wire junctions checked against a rendered page.
For example DAI_P13's box is approximately `(515.34,401.64)` to
`(532.14,408.44)` points; its ball P7 and DAX_DET1 line align across the
schematic. The net text sits above the wire, so matching label box tops
alone would shift assignments by a row. The FPGA and DV DSP endpoints were checked on PDF pages 43/44
(MAIN 4/8 and 5/8); the ARM is IC701 on MAIN 6/8, PDF page 45.
USB analog connections continue on MAIN 8/8.

**[static]** Public references: ADI's
[SHARC Programming Reference rev. 2.4](https://www.analog.com/media/en/dsp-documentation/processor-manuals/ADSP-2136x_2137x_214xx_pgr_rev2.4.pdf),
chapters 9–10 and FLAGS table A-5;
[Loader and Utilities Manual rev. 1.3](https://www.analog.com/media/en/dsp-documentation/software-manuals/cces_1-1-0_ldr_util_man_rev_1-3.pdf),
table 54;
[ADSP-214xx Hardware Reference](https://www.analog.com/media/en/dsp-documentation/processor-manuals/ADSP-214xx_hwr_rev1.1.pdf),
SRU groups A/B/C/D/F and SPORT I2S controls. The manufacturer hardware-PDF
download failed here; its earlier manufacturer manual was read through the
[manual mirror](https://www.easymanua.ls/analog-devices/sharc-adsp-214-series/manual?p=944),
especially pages 944–970 and 984–987. Codec identifications use the
[AK4951A datasheet, 016001936-E-00](https://media.zouser.com/zouser/datasheetfiles/ak4951aen.pdf),
register definitions, and
[TI TLV320AIC3105, SLAS513C](https://www.ti.com/lit/ds/symlink/tlv320aic3105.pdf),
section 10.6. These are register facts, not copied implementation code.

## D1: pin and SPORT routing

**[static]** All eight SPORTs use external clock/word select: clock selector
`3` = DAI_P04, ball L14, **BCLK**; FS selector `0x0d` = DAI_P14, ball N14,
**FRM**. The configured format is I2S, 32-bit serial words, no 16/32 packing,
with L_FIRST set. These are shared board clock nets. Their physical frequency
and timing were not measured in this task.

| Evidence | SPORT | Direction / active | DAI / IC202 ball | Schematic net and other endpoint |
|---|---|---|---|---|
| [static] | 0A | RX / yes | P11 / J12 | DAR_MIC2; IC301 SDTO/DOUT, USB/Bluetooth analog codec |
| [static] | 0B | RX / disabled | no programmed input assignment | No B DMA chain armed |
| [static] | 1A | TX / yes | P12 / M14 | DAX_DET2; IC301 SDTI/DIN |
| [static] | 1B | TX / disabled | no output driver assigned | No B DMA chain armed |
| [static] | 2A | TX / yes | P03 / L1 | **DFX_TXIF**; FPGA IC521, transmit IF/baseband path |
| [static] | 2B | TX / yes | P13 / P7 | DAX_DET1; IC251 SDTI/DIN, speaker/headphone codec |
| [static] | 3A | RX / yes | P07 / M8 | DFR_SCIF; FPGA IC521, scope path |
| [static] | 3B | RX / yes | P19 / P6 | DAR_MIC1; IC251 SDTO/DOUT, microphone |
| [static] | 4A | RX / yes | P01 / N6 | DFR_RXIF; FPGA IC521, main receive IF |
| [static] | 4B | RX / yes | P06 / M11 | DFR_WFM; FPGA IC521, WFM path |
| [static] | 5A | RX / yes | P08 / M13 | DDR_DVO; DV DSP IC602 output |
| [static] | 5B | RX / yes | P09 / N11 | DCR_PLAY; RZ/A1H IC701 audio playback |
| [static] | 6A | TX / yes | P05 / M12 | DCX_LAN; RZ/A1H IC701 |
| [static] | 6B | TX / yes | P10 / L11 | DCX_FMT; RZ/A1H IC701 |
| [static] | 7A | TX / yes | P20 / L12 | DDX_DVI; DV DSP IC602 input |
| [static] | 7B | TX / yes | P02 / N8 | DCX_REC; RZ/A1H IC701 audio recording |

**[static]** The codec pin names in that table are AK SDTI/SDTO = pins 11/12,
or TI DIN/DOUT = pins 4/5. IC251 and IC301 are two codec **positions**, each
with an alternative part on the two schematic revisions. They are not one
AK codec plus one TI codec chosen as the sole audio device.

**[static]** PCM2901 is connected through analog USB_MOD/USB_AF nets to IC301.
It has no direct SPORT DAI assignment in this setup. DFX_TXIF goes to the
FPGA; it is not a serial audio wire directly into the RF TX DAC. The separate
SHARC SPI control interface used for RF converters must not be confused
with the codecs' TWI control bus.

### SPORT control, divisors and DMA enable

**[static]** Setup starts at `0x12d670`, which calls DAI setup `0x12d949`.
`0x12d677` onward clears all eight SPCTL registers, all eight
multichannel-control registers, and the relevant
DMA counts/chain pointers. `0x12d6fb–0x12d716` installs the base controls;
`0x12d773–0x12d7ba` adds channel/DMA/chaining enables.

| Evidence | SPORT | SPCTL DM | Base control | After enable | Channels |
|---|---:|---:|---:|---:|---|
| [static] | 0 | `0x0c00` | `004189f0` | `004d89f1` | A |
| [static] | 1 | `0x0c01` | `024189f0` | `024d89f1` | A |
| [static] | 2 | `0x0400` | `024189f0` | `037d89f1` | A+B |
| [static] | 3 | `0x0401` | `004189f0` | `017d89f1` | A+B |
| [static] | 4 | `0x0800` | `004189f0` | `017d89f1` | A+B |
| [static] | 5 | `0x0801` | `004189f0` | `017d89f1` | A+B |
| [static] | 6 | `0x4800` | `024189f0` | `037d89f1` | A+B |
| [static] | 7 | `0x4801` | `024189f0` | `037d89f1` | A+B |

**[static]** The receive/transmit distinction is SPTRAN, bit 25. SLEN bits
8:4 are 31, MSTR bit 10 is zero, OPMODE bit 11 is one and LAFS bit 17 is
zero. Enabled channels have their SPEN, SDEN and SCHEN bits set. Reserved
bits in the literal controls above are retained without assigning semantics.

| Evidence | Register writes | PM addresses | Values |
|---|---|---|---|
| [static] | SPMCTL0/2/4/6 at `0x0c04/0404/0804/4804` | `0x12d68f/695/69b/6a1` | All zero |
| [static] | SPMCTL1/3/5/7 at `0x0c17/0417/0817/4817` | `0x12d692/698/69e/6a4` | All zero; multichannel mode unused |
| [static] | DIV0–7 (`0c02/0c03`, `0402/0403`, `0802/0803`, `4802/4803`) | No explicit application write identified | No invented divisor value; external-clock mode makes these divisors irrelevant |
| [static] | SPCTLN0–7 (control 2) | No explicit application write identified | Reset/FSED state was not independently exercised |

**[static]** SPMCTL is per SPORT on the ADSP-214xx. In particular `0c17`
is SPMCTL1, not a divisor. The paired base-address arrangement must not
be mistaken for one multichannel register per pair.

**[static]** No application write to a DAI pin pull-up control was identified.
The recovered DAI routine changes PBEN routing, not pull-up control. The
DAI clock pins P04/P14 are explicitly made inputs; external pull-ups and
reset-state pull-ups are distinct from that setting. The loader probe stops
at FINAL_INIT, so this is not a claim about every boot-ROM/kernel write or
about the electrical state of an unused pin.

### Every write in the DAI routing routine

**[static]** Register groups: CLK0/5 `2430/2435`, DAT0–2 `2440–2442`, FS0/4
`2450/2454`, PIN0–4 `2460–2464`, PBEN0–3 `2478–247b`. A row below means
`new = (old & ~mask) | forced_bits`; all numbers are hex. This preserves
unwritten fields rather than declaring a reset value for them. CLK/FS
selector values are as above; DAT input selectors `0..19` mean pins `1..20`.
PIN source selectors used here are `16=SPORT1A`, `18=SPORT2A`,
`19=SPORT2B`, `2c=SPORT6A`, `2d=SPORT6B`, `2e=SPORT7A`, `2f=SPORT7B`.
PBEN selectors zero/one force input/output respectively.

| Evidence | PM write | DM register | Mask | Forced bits | Decoded field |
|---|---:|---:|---:|---:|---|
| [static] | `0x12d967` | `0x2478` | `00fc0000` | `00000000` | P04 enable = 0x0 |
| [static] | `0x12d96e` | `0x247a` | `00fc0000` | `00000000` | P14 enable = 0x0 |
| [static] | `0x12d977` | `0x247a` | `0000003f` | `00000000` | P11 enable = 0x0 |
| [static] | `0x12d981` | `0x2440` | `0000003f` | `0000000a` | SPORT0A input = 0xa |
| [static] | `0x12d98d` | `0x2430` | `0000001f` | `00000003` | SPORT0 CLK = 0x3 |
| [static] | `0x12d997` | `0x2450` | `0000001f` | `0000000d` | SPORT0 FS = 0xd |
| [static] | `0x12d9a3` | `0x247a` | `00000fc0` | `00000040` | P12 enable = 0x1 |
| [static] | `0x12d9b1` | `0x2462` | `0fe00000` | `02c00000` | P12 output = 0x16 |
| [static] | `0x12d9bd` | `0x2430` | `000003e0` | `00000060` | SPORT1 CLK = 0x3 |
| [static] | `0x12d9c7` | `0x2450` | `000003e0` | `000001a0` | SPORT1 FS = 0xd |
| [static] | `0x12d9d4` | `0x2478` | `0003f000` | `00001000` | P03 enable = 0x1 |
| [static] | `0x12d9e2` | `0x2460` | `001fc000` | `00060000` | P03 output = 0x18 |
| [static] | `0x12d9ec` | `0x247a` | `0003f000` | `00001000` | P13 enable = 0x1 |
| [static] | `0x12d9f8` | `0x2463` | `0000007f` | `00000019` | P13 output = 0x19 |
| [static] | `0x12da04` | `0x2430` | `00007c00` | `00000c00` | SPORT2 CLK = 0x3 |
| [static] | `0x12da0e` | `0x2450` | `00007c00` | `00003400` | SPORT2 FS = 0xd |
| [static] | `0x12da15` | `0x2479` | `00000fc0` | `00000000` | P07 enable = 0x0 |
| [static] | `0x12da1f` | `0x2441` | `00000fc0` | `00000180` | SPORT3A input = 0x6 |
| [static] | `0x12da26` | `0x247b` | `00fc0000` | `00000000` | P19 enable = 0x0 |
| [static] | `0x12da31` | `0x2441` | `0003f000` | `00012000` | SPORT3B input = 0x12 |
| [static] | `0x12da3f` | `0x2430` | `000f8000` | `00018000` | SPORT3 CLK = 0x3 |
| [static] | `0x12da4a` | `0x2450` | `000f8000` | `00068000` | SPORT3 FS = 0xd |
| [static] | `0x12da51` | `0x2478` | `0000003f` | `00000000` | P01 enable = 0x0 |
| [static] | `0x12da58` | `0x2441` | `00fc0000` | `00000000` | SPORT4A input = 0x0 |
| [static] | `0x12da5f` | `0x2479` | `0000003f` | `00000000` | P06 enable = 0x0 |
| [static] | `0x12da6d` | `0x2441` | `3f000000` | `05000000` | SPORT4B input = 0x5 |
| [static] | `0x12da7b` | `0x2430` | `01f00000` | `00300000` | SPORT4 CLK = 0x3 |
| [static] | `0x12da86` | `0x2450` | `01f00000` | `00d00000` | SPORT4 FS = 0xd |
| [static] | `0x12da8d` | `0x2479` | `0003f000` | `00000000` | P08 enable = 0x0 |
| [static] | `0x12da97` | `0x2442` | `0000003f` | `00000007` | SPORT5A input = 0x7 |
| [static] | `0x12da9e` | `0x2479` | `00fc0000` | `00000000` | P09 enable = 0x0 |
| [static] | `0x12daa8` | `0x2442` | `00000fc0` | `00000200` | SPORT5B input = 0x8 |
| [static] | `0x12dab6` | `0x2430` | `3e000000` | `06000000` | SPORT5 CLK = 0x3 |
| [static] | `0x12dac1` | `0x2450` | `3e000000` | `1a000000` | SPORT5 FS = 0xd |
| [static] | `0x12dacb` | `0x2478` | `3f000000` | `01000000` | P05 enable = 0x1 |
| [static] | `0x12dad5` | `0x2461` | `0000007f` | `0000002c` | P05 output = 0x2c |
| [static] | `0x12dadf` | `0x2479` | `3f000000` | `01000000` | P10 enable = 0x1 |
| [static] | `0x12daeb` | `0x2462` | `00003f80` | `00001680` | P10 output = 0x2d |
| [static] | `0x12daf3` | `0x2435` | `0000001f` | `00000003` | SPORT6 CLK = 0x3 |
| [static] | `0x12dafb` | `0x2454` | `0000001f` | `0000000d` | SPORT6 FS = 0xd |
| [static] | `0x12db05` | `0x247b` | `3f000000` | `01000000` | P20 enable = 0x1 |
| [static] | `0x12db10` | `0x2464` | `0fe00000` | `05c00000` | P20 output = 0x2e |
| [static] | `0x12db1a` | `0x2478` | `00000fc0` | `00000040` | P02 enable = 0x1 |
| [static] | `0x12db24` | `0x2460` | `00003f80` | `00001780` | P02 output = 0x2f |
| [static] | `0x12db2c` | `0x2435` | `000003e0` | `00000060` | SPORT7 CLK = 0x3 |
| [static] | `0x12db34` | `0x2454` | `000003e0` | `000001a0` | SPORT7 FS = 0xd |

## DMA and the FM/USB sample paths

**[static]** The following TCBs are initialized data, not speculative buffer
names. Each has four words `[next, count, modify, index]`: `next` points back
to its own index word, count is 8 and modify is 1. The index constants are
shown separately from the normal-word buffer addresses. The CP stores at
`0x12d71c–0x12d76a` arm all 14 chains. The table also gives the raw receive
shadow or transmit staging slot used by the interrupt routine.

| Evidence | SPORT | TCB / index-word address | CP DM = value | Index / buffer | CPU shadow/staging |
|---|---|---|---|---|---|
| [static] | 0A RX | `b86f2 / b86f5` | `0c43 = 386f5` | `387aa / b87aa` | `b872a` |
| [static] | 1A TX | `b86f6 / b86f9` | `0c4b = 386f9` | `387ea / b87ea` | `b876a` |
| [static] | 2A TX | `b86fa / b86fd` | `0443 = 386fd` | `387fa / b87fa` | `b877a` |
| [static] | 2B TX | `b86fe / b8701` | `0447 = 38701` | `38802 / b8802` | `b8782` |
| [static] | 3A RX | `b8702 / b8705` | `044b = 38705` | `387ba / b87ba` | `b873a` |
| [static] | 3B RX | `b8706 / b8709` | `044f = 38709` | `387c2 / b87c2` | `b8742` |
| [static] | 4A RX | `b870a / b870d` | `0843 = 3870d` | `387ca / b87ca` | `b874a` |
| [static] | 4B RX | `b870e / b8711` | `0847 = 38711` | `387d2 / b87d2` | `b8752` |
| [static] | 5A RX | `b8712 / b8715` | `084b = 38715` | `387da / b87da` | `b875a` |
| [static] | 5B RX | `b8716 / b8719` | `084f = 38719` | `387e2 / b87e2` | `b8762` |
| [static] | 6A TX | `b871a / b871d` | `4843 = 3871d` | `3880a / b880a` | `b878a` |
| [static] | 6B TX | `b871e / b8721` | `4847 = 38721` | `38812 / b8812` | `b8792` |
| [static] | 7A TX | `b8722 / b8725` | `484b = 38725` | `3881a / b881a` | `b879a` |
| [static] | 7B TX | `b8726 / b8729` | `484f = 38729` | `38822 / b8822` | `b87a2` |

**[static]** `0x12d773` installs ISR `0x1256f9`. At `0x12575f–0x125773` it
copies 64 normal words from `b87aa` to `b872a` using SIMD; at
`0x125776–0x12578c` it copies 64 words from `b876a` to `b87ea`.
The disabled B channels account for unused eight-word slots in these
64-word windows; they do not imply additional active chains. Each active
chain transfers four two-word I2S frames. At `0x125733–0x12575c` all 14 DMA
counts can be reloaded with 8 during the resynchronization branch.

**[static]** The RX conversion at `0x1257a0–0x12580f` produces four-sample
arrays: main IF I/Q `b2940/b2944`, IC251 microphone `b2959`, IC301 analog
inputs `b2961/b295d`, ARM playback `b2955/b2965`, and DV outputs
`b294c/b2969`. The WFM-related unpacking also uses `b2948/b2950`; its
signal encoding is not established here. Scope data is handled separately.

### FM receive and discriminator carriers

**[static]** `0x1258ea` calls coordinator `0x1256c5`. Its receive call at
`0x1256c8` passes `b291c` to `0x12ae93`. The receive branch at
`0x12b055–0x12b05b` passes IF Q/I `b2944/b2940` into `0x12ad7f`, followed
by receive processing and stack work arrays. The primary callback is cached
from `b490c` into `b490b` at `0x12aa45/0x12aa48`, then loaded at
`0x12b180` and called at `0x12b18a`. Its output argument is `b4896`.
The FM wide/narrow selections store `12ba10` into `b490c` at
`0x126891/0x1268e2`; USB stores `12bedc`, for example at `0x1265af`.

**[static]** Within `0x12ba10`, the stack array passed to helper `0x12b85d`
at `0x12bc40` is also scaled/clipped and copied to `b298d` and `b299d`
at `0x12bc47–0x12bc63`. Helper `0x12b85d` filters that array into `b4c52`
through `0x12880b` at `0x12b8dd–0x12b8e2`. Later processing of the FM
callback writes the AF result to its `b4896` output argument, before the
receive coordinator's filtering/muting and the output mixer.

**[inferred]** This pre-AF-filter FM array is the **FM discriminator carrier**.
Its explicit duplicated outputs `b298d/b299d` feed SPORT7A/DDX_DVI, the
DV DSP input. It is not the TX I/Q array produced by `0x12ee75`.
The monitor helper `0x12acaf`, called at `0x12b193` with destination
`b2989`, selects `b4c52` or a filtered path involving `b4d32`.
Thus SPORT6B/DCX_FMT has a selectable detector/monitor sample lane;
an unconditional claim that it is always raw discriminator audio would
exceed the evidence.

### FM TX callback and USB upper-sideband comparison

**[static]** In `0x12eb51`, the gated mode stage passes these arguments:
`R4=b8cca`, `R8=b8cce`, `R12=b8cd2`, plus the phase/control value from
`b8d12` on the stack. It loads the callback from `b8cfe` at `0x12ebcd`
and calls it at `0x12ebdd`. Earlier stages move through
`b8c9e → b8ca2 → b8cbe → b8cc2 → b8cc6 → b8cca` at call sites
`0x12eb71/8c/99/a6/b3/c0`. The input source mixer is `0x128f0b`, called
at `0x1256d2`, with output `b2928`; it visits microphone, IC301 and ARM
playback source arrays, with control-dependent gates.

| Evidence | Callback | Reads | Writes and local state |
|---|---|---|---|
| [static] | FM `12ee75` | Four samples at `b8cca` through I0; setup at `12eea1–12eea9` | Four samples each at `b8cce` and `b8cd2`; stores `12ef11/12ef19`; phase state `b8db5` read at `12eedb`, saved at `12ef1a` |
| [static] | USB `12f270` | Four samples at `b8cca` through I5; coefficients/state `b8dc0`, filter banks `b8dee`, `b8e16` | A four-sample stack array at I6−16 through I1 (`12f346`), a transformed stack array at I6−8 through I3 (`12f373`); helper `12ea10` receives I6−8 and the actual output pointers `b8cce/b8cd2` at `12f374–12f37c` |

**[static]** FM has setup/filter state at `b8d97/b8d98/b8db2`, a
phase-accumulation loop at `0x12eeed–0x12ef19`, and calls
`0x130f29/0x130f38` at `0x12ef00/0x12ef0a`. Its constants include
`40490fdb` (pi) and `3ec18937`. USB instead initializes/filter-processes
`b8dee/b8e16` and uses `0x12f097` and `0x12ea10`; no routing change is
needed to reach its output ports.

**[inferred]** The phase accumulation, wrap and quadrature function pair
identify FM TX modulation; the USB path is the SSB quadrature/filter path.
The exact trigonometric-library names were not established by runtime tests.

**[static]** After either callback, `0x12ebe6–0x12ebfc` invokes `0x12e4ac`
with inputs `b8cce/b8cd2` and output pointers `b2991/b2995`. That helper's
stores at `0x12e56a/0x12e56d` put the two lanes into those output arrays,
subject to transmit/control gates. These are packed by `0x12598f–0x12599d`
into the SPORT2A staging slot, then copied to its DMA buffer.

**[static]** The final float-to-wire packing is at `0x125973–0x1259ea`.
The table gives each four-sample source array and its interleaved DMA
destination. The first/second slots follow the configured L_FIRST order;
calling them left/right does not establish stereo semantics for IF or data.

| Evidence | SPORT TX / destination | First / second source | Staging → DMA |
|---|---|---|---|
| [static] | 1A / IC301 USB-Bluetooth analog codec | `b2975 / b2971` | `b876a → b87ea` |
| [static] | 2A / FPGA DFX_TXIF | `b2991 / b2995` | `b877a → b87fa` |
| [static] | 2B / IC251 AF codec | `b296d / zero` | `b8782 → b8802` |
| [static] | 6A / ARM DCX_LAN | `b2981 / b297d` | `b878a → b880a` |
| [static] | 6B / ARM DCX_FMT | `b2989 / b2985` | `b8792 → b8812`; second lane is copied without float conversion |
| [static] | 7A / DV DSP DDX_DVI | `b298d / b299d` | `b879a → b881a` |
| [static] | 7B / ARM DCX_REC | `b2979 / b2999` | `b87a2 → b8822` |

**[static]** The receive/output mixer chain is distinct from the TX mode
callback: `0x1256ec → 0x1294db → 0x12922c`. The latter invokes
`0x1290c4` with destinations `b296d`, `b2971`, `b2975`, `b2979`,
`b297d` and `b2981` at `0x1292d9/12931b/12934d/129387/1293a2/1293ce`.
Gains, mute and source selection remain control-dependent.

**[inferred]** Carrier tags: SPORT2A = **TX baseband I/Q** toward the FPGA;
SPORT2B = **AF** for speaker/headphones; SPORT1A = **AF/analog audio bridge**
toward USB/Bluetooth; SPORT7A = **FM discriminator** in the described FM
receive branch. SPORT7B is the ARM's recording stream. SPORT6A and SPORT6B
are ARM LAN/format streams whose numerical payloads depend on mixer/monitor
selection; their net names alone do not prove that either is always raw I/Q.
No single FM output is unconditionally broadcast to all seven TX channels.

## F6: identification pins and codec control

**[static]** `0x127603–0x127617` changes SYSCTL `DM(30024)`: clears bit 20,
then sets bits 21/22 before sampling. After a bounded delay, the code reads
FLAGS at `0x12762a` and tests bit **22** at `0x12762e`; it saves the Boolean
to `DM(b2d2c)` at `0x127636`. It reads FLAGS again at `0x127639`, tests bit
**24** at `0x12763d`, and saves to `DM(b2d2d)` at `0x127641`.
FLAGS has interleaved level/direction bits: these are FLAG11/FLAG12 levels,
not bits 11/12 of FLAGS. Only afterwards do `0x127665/0x127668` set their
output-direction bits 23/25 and `0x12768f/0x127692` drive them low.

| Evidence | Position / sampled flag | IC202 physical reset net | Saved selection | High selects | Low selects |
|---|---|---|---|---|---|
| [static] | IC251 / FLAG11 | ADDR5, B14, PDN_CODEC1 | `b2d2c` | AK branch `1276f1`; TWI address `12` at `1276f3` | TI branch `12779e`; address `18` at `1277a0` |
| [static] | IC301 / FLAG12 | ADDR4, D2, PDN_CODEC2 | `b2d2d` | AK branch `1278a1`; address `12` at `1278a3` | TI branch `12794e`; address `18` at `127950` |

**[static]** The deciding branches are `0x1276ee` and `0x12789e`, both
branching to TI when the saved Boolean is zero. These are two independent
decisions, not one global board-revision bit. FLAG11 is released high at
`0x1276db`, FLAG12 at `0x127890`, before their respective initialization.
The schematic identifies these lines as codec reset/power-down nets, so
sampling them before driving them is essential to the observed mechanism.

**[inferred]** They are reset-net identification straps/electrical signatures,
not dedicated codec ID registers. The reset-net level selects an expected
part; the code does not first discover an I2C product ID. The precise resistor
population or silicon behavior that supplies each sampled level has not been
established electrically by this task.

**[static]** Codec writes use the hardware **TWI/I2C master**, not SPI.
The common writer is `0x1275cd`: register byte R4 and data byte R8 go into
TXTWI8 `4480`; interrupt mask `50` at `4424`, then `TWIMCTL=81` at `4414`, a
software delay, then `TWIMCTL=10`. The address register is TWIMADDR `441c`.
Setup at `0x1279fe` writes TWIDIV `4400=6464`, TWIMITR `4404=94` and
TWIFIFOCTL `4428=10`. There is no main-CPU I2C transaction in this path.

| Evidence | Control signal | DAI/DPI and IC202 ball | Codec endpoint |
|---|---|---|---|
| [static] | SCL | DPI_P13, M1 | IC251 clock; AK pin 9, TI pin 8 |
| [static] | SCL2 | DPI_P10, L2 | IC301 clock; AK pin 9, TI pin 8 |
| [static] | SDAT | DPI_P14, N1 | IC251 SDA; AK pin 10, TI pin 9 |
| [static] | SDAT2 | DPI_P11, M5 | IC301 SDA; AK pin 10, TI pin 9 |

**[static]** DPI_P13/M1 (SCL) and DAI_P04/L14 (BCLK) are adjacent rows
with different functions. The two codec buses have separate clock and data
pins. SRU2 switches both TWI input routes and open-drain enables between
SCL/SDAT and SCL2/SDAT2.

**[static]** SRU2 bus-selection routines are `0x12dbbd` (IC251) and
`0x12db51` (IC301). They change `1c01`, `1c11/12`, `1c21/22` to route TWI
clock/data inputs and open-drain enables to the chosen pair of pins. For example the IC301
selection establishes `1c01=16c000c7`, `1c21=25000040`, `1c22=24` on the
stock setup's prior state. IC251 selection establishes
`1c01=1cf000c7`, `1c21=40`, `1c22=925000`. They permit two codecs with the
same I2C address to be controlled separately. DSPCK/DSPCS/DSPX/DSPR are
instead the ARM command/reply SPIB interface on DPI_P05–P08.

### Register/value sequences in 3.06

**[static]** Each entry below is a decoded **register=value fact**, in write
order. Values and addresses are hexadecimal. These are not instruction
bytes or slices of a listing. Calls use writer `1275cd`.

| Evidence | Position / part | First–last write call PM | Ordered register=value pairs |
|---|---|---|---|
| [static] | IC251 AK4951A | `1276fa–127794` | `00=00, 00=c3, 01=01, 02=07, 03=00, 04=04, 05=5b, 06=0b, 07=00, 0d=91, 0e=91, 12=80, 13=18, 14=18, 1b=00` |
| [static] | IC251 TLV320AIC3105 | `1277a7–127883` | `00=00, 01=80, 07=0a, 09=20, 0e=80, 0f=2a, 10=2a, 13=00, 16=04, 25=20, 26=10, 2a=4c, 2b=00, 2f=80, 33=06, 36=80, 3a=06, 3d=80, 41=06, 47=80, 48=06` |
| [static] | IC301 AK4951A | `1278aa–127944` | `00=00, 00=c7, 01=01, 02=80, 01=03, 03=00, 04=24, 05=5b, 06=0b, 07=00, 0d=91, 0e=91, 12=80, 13=18, 14=18` |
| [static] | IC301 TLV320AIC3105 | `127957–1279f1` | `07=0a, 09=20, 0e=80, 0f=00, 10=00, 13=04, 16=04, 25=e0, 26=10, 2b=00, 2c=00, 36=80, 3a=2f, 47=80, 48=0f` |

**[static]** The AK map identifies `00/01` as power management, `02–04` as
signal selection, `05/06/07` as mode controls, `0d/0e` as ADC input volume,
`12` as beep control, `13/14` as DAC digital volume, and `1b` as filter
selection. In particular `00=c3` versus `c7` changes DAC power, and
`04=04` versus `24` changes the DAC/line path selection. `05=5b` selects
the AK audio interface, while `01` leaves serial slave mode selected.

**[static]** The TI list matches a different, paged register map: `00` page
select, `01` software reset, `07/09` datapath/serial interface, `0f/10` ADC
gain, `13/16` ADC inputs, `25/26` DAC/output power, `2a` pop control,
`2b/2c` DAC volumes, and `2f/33/36/3a/3d/41/47/48` output mixers/levels.
TI `09=20` specifies **24-bit I2S data inside the SPORT's 32-bit slots**.
The part identification is supported by both address and map, not merely
by a suggestive constant. IC301's TI branch relies on hardware reset for
the initial page/reset state; it does not contain IC251's `00/01` writes.

**[static]** These are startup lists, not the complete lifetime control
history. Later selection-dependent writes exist, for example the IC251
output-mode routine beginning `0x127aa8`; the reset/mute/output enable
state after startup must not be inferred solely from the first list.

### Release boundary: decoded inputs

| Evidence | Release input | Unencrypted DAT DSP version field at offset `20` hex | Decoded program available here |
|---|---|---|---|
| [static] | 705E124, last available before 1.26; no E125 in collection | `3.02` | Yes, decoded in the dated comparison below |
| [static] | 705E126 | `3.03` | Yes, decoded in the dated comparison below |
| [static] | 705E140 | `3.06` | Yes, existing decoded shared flash |
| [static] | 705E141 | `3.06` | Yes; identical to 1.40 shared flash |

**[static]** The original 3.06-only investigation did not decode 1.24/1.26.
The 2026-12-27 comparison below closes that gap using the local DAT decoder;
the earlier description of these containers as encrypted was incorrect.

## Validation and limits

**[static]** The original nine host tests passed. They exercise synthetic loader padding, truncation,
SPI bit order, signed VISA immediates, masked bit preservation, BSET and
repeated writes, and rejection of unsupported operations/dependencies.
The probe's 46 writes were also recovered from both existing decoded
1.40/1.41 images and compared. No firmware bytes or listings are test
fixtures. No Rust/QEMU implementation was changed or built.

**[static]** No SHARC instructions were executed by an emulator in this
task. The sample-path results are static pointer/store/call evidence;
carrier meanings explicitly marked [inferred] were not confirmed with
sample injection, audio capture, PTT, or hardware. The unresolved items
are electrical strap provenance, boot-kernel
pull-up state, and control-specific payloads of the ARM monitor/LAN lanes.

## 2026-12-27: F6 settled against DSP 3.02 and 3.03

**[inferred] F6: the pre-1.26 DSP program cannot initialise the TI codec.**
Here “pre-1.26” means the supplied last pre-floor release, **705E124 / DSP
3.02**. Its startup has only AK paths for both positions. **705E126 / DSP
3.03 introduces the TI paths and the identification samples**, rather than
repairing a pre-existing TI startup. This explains incompatibility with a
TI-populated position. It does not establish which physical boards contain
TI parts, or the electrical origin of the sampled levels.

**[static]** `build_flash.py --dat ... --out-dir ...` successfully decoded
the local `firmware/dat/705E124.dat` and `705E126.dat`. Their header DSP
fields are `3.02` and `3.03`. The existing decoded 705E140 image supplies
`3.06`. The SHARC slot and SPI bit reversal are unchanged. All three have
230 ordinary loader blocks, including 19 INIT_L16 blocks; FINAL_INIT is at
normalized stream offsets `229bc`, `22d88`, `22dd0`, respectively. No new
loader tag or instruction set was needed for these DAI routines: the old
probe's fixed **3.06 PM range** landed inside other instructions in the
older programs. It now locates the routing operands and reads only the
one, two or three short words required by each supported instruction,
preserving loader gaps and padding.

| Evidence | Shared flash SHA-256 | Release / DSP |
|---|---|---|
| [static] | `3c11cd8a57a23538fec1f562149e3cb32aa46edece34d2badb8c5b4f8b0206cb` | 705E124 / 3.02 |
| [static] | `9c05a596d2bb15320067633317ddc2ee6cca16e63f6ae7b38ebd1cae37a1d208` | 705E126 / 3.03 |
| [static] | `0bf7c9921e3c603dda92a7cac2f688a100f39084fd4fe115efcf82d454fdadf4` | 705E140 / 3.06 |

### Identification, reset and per-position choices

**[static]** All PM addresses in this section are hexadecimal VISA
short-word addresses. All three clear SYSCTL bit 20 and set bits 21/22.
**3.02 does not sample FLAG11/FLAG12 or save codec selections in this
startup**: it immediately configures the FLAGS directions and levels.
3.03 inserts a bounded 100-count delay and two samples **before** making
these reset nets outputs. The saved words and decision polarity match 3.06.

| Evidence | Operation | 3.02 | 3.03 | 3.06 |
|---|---|---|---|---|
| [static] | SYSCTL stores: clear bit 20; set 21/22 | `1275f7; 127601` | `1275fa; 127604` | `12760d; 127617` |
| [static] | Read FLAGS; test FLAG11 level (bit 22) | Absent | `127617; 12761b` | `12762a; 12762e` |
| [static] | Save FLAG11 Boolean to `DM(b2d2c)` | Absent | `127623` | `127636` |
| [static] | Read FLAGS; test FLAG12 level (bit 24) | Absent | `127626; 12762a` | `127639; 12763d` |
| [static] | Save FLAG12 Boolean to `DM(b2d2d)` | Absent | `12762e` | `127641` |
| [static] | Set FLAG11/12 direction bits 23/25 | `127625; 127628` | `127652; 127655` | `127665; 127668` |
| [static] | Drive both reset levels low | `12764f; 127652` | `12767c; 12767f` | `12768f; 127692` |
| [static] | Release FLAG11 high for IC251 startup | `12769b` | `1276c8` | `1276db` |
| [static] | IC251: load selection; EQ branch to TI | Absent | `1276d7; 1276db → 12778b` | `1276ea; 1276ee → 12779e` |
| [static] | IC251: AK entry; TI entry | `1276a8; absent` | `1276de; 12778b` | `1276f1; 12779e` |
| [static] | Release FLAG12 high for IC301 startup | `127830` | `12787d` | `127890` |
| [static] | IC301: load selection; EQ branch to TI | Absent | `127887; 12788b → 12793b` | `12789a; 12789e → 12794e` |
| [static] | IC301: AK entry; TI entry | `12783a; absent` | `12788e; 12793b` | `1278a1; 12794e` |

**[static]** The 3.02 startup sets `TWIMADDR=12` once, at `1278f1`, before
calling IC301 `127830` then IC251 `12769b`. A program-wide scan of direct
TWIMADDR stores finds only this store in 3.02. Neither startup has a codec
selection load, a conditional branch, or an address-18 initialization list.
In 3.03, address stores are `1276e0=12 / 12778d=18` for IC251 and
`127890=12 / 12793d=18` for IC301. In 3.06 they are
`1276f3=12 / 1277a0=18` and `1278a3=12 / 127950=18`.
Thus each newly sampled **high** selects AK and **low** selects TI.

### Startup lists, TWI and SRU2

**[static]** The four ordered register=value lists in the earlier **3.06
register/value table** are also the exact 3.03 lists. Both 3.02 AK lists
match those lists entry for entry. The corresponding write-call ranges are:

| Evidence | Position / list | 3.02 | 3.03 | 3.06 |
|---|---|---|---|---|
| [static] | IC251 AK, 15 writes | `1276ac–127746` | `1276e7–127781` | `1276fa–127794` |
| [static] | IC251 TI, 21 writes | Absent | `127794–127870` | `1277a7–127883` |
| [static] | IC301 AK, 15 writes | `12783e–1278d8` | `127897–127931` | `1278aa–127944` |
| [static] | IC301 TI, 15 writes | Absent | `127944–1279de` | `127957–1279f1` |

**[static]** The TI page-select/software-reset writes `00=00, 01=80` occur
only in the IC251 list in both 3.03 and 3.06. IC301's TI list starts at
`07=0a`, using the preceding hardware reset for its initial page/reset
state. The reset-level operations and initialization order are retained
from 3.02; the addition is sampling before output enable and selecting the
appropriate address/list afterwards. The zero/one modify-register constants
used by the call arguments are assigned at `130b28–130b2f` (3.02),
`130d0f–130d16` (3.03), `130d32–130d39` (3.06).

| Evidence | Routine / register write | 3.02 | 3.03 | 3.06 |
|---|---|---|---|---|
| [static] | Common TWI writer entry | `1275ba` | `1275ba` | `1275cd` |
| [static] | `TWIMITR DM(4404)=94` | `1278e7` | `1279ed` | `127a00` |
| [static] | `TWIDIV DM(4400)=6464` | `1278ec` | `1279f2` | `127a05` |
| [static] | `TWIFIFOCTL DM(4428)=10` | `1278f6` | `1279f7` | `127a0a` |
| [static] | SRU2 IC251 SCL/SDAT selector | `12d9b3` | `12db9a` | `12dbbd` |
| [static] | SRU2 IC301 SCL2/SDAT2 selector | `12d947` | `12db2e` | `12db51` |
| [static] | DAI routing: first operand to last store | `12d756–12d92a` | `12d93d–12db11` | `12d960–12db34` |

**[static]** The TWI writer is identical in all three after relocation:
register/data bytes go to TXTWI8 `4480`, interrupt mask `4424=50`,
`TWIMCTL 4414=81`, a software loop bounded by `5dc0`, then `4414=10`.
The two SRU2 routines each have the same ten masked writes, in the same
order, in all three programs. Their masks/values for `1c01`, `1c11/12`,
`1c21/22` match; there is no bus-routing or timing repair at 1.26. The
46 DAI masked writes also match exactly in all three.

**[static]** 3.03 and 3.06 have identical decoded operations and operands
over writer `1275ba–1275ef`, flag setup/shutdown `1275f0–1276c7`, and
startup plus later codec controls `1276c8–127c39` (3.03 addresses).
The corresponding 3.06 regions are **+13 hex**; calls to the relocated
SRU/GPIO routines are **+23 hex**. Internal branch destinations and
compiler-saved return addresses were normalized when comparing. Both
SRU2 selectors were separately compared as masked writes. **No codec
difference was found between 3.03 and 3.06** within this scope; the DSP
programs as a whole are not claimed identical.

### Reproduction and validation

**[static]** Outputs, decoded images and working listings are under ignored
`private/out/emu-emu705sharcf6/`. The following uses only local static tools;
repeat with `705E126` and use the existing decoded 705E140 image for 3.06:

```sh
PY=python3
OUT=private/out/emu-emu705sharcf6/705E124
$PY machines/ic705/tools/build_flash.py \
  --dat private/ic705/firmware/dat/705E124.dat --out-dir "$OUT"
$PY machines/ic705/tools/sharc_dai_probe.py "$OUT/fpga-flash.bin" > "$OUT/dai.json"
$PY machines/ic705/tools/sharc_codec_probe.py "$OUT/fpga-flash.bin" > "$OUT/codec.json"
$PY -m unittest discover -s machines/ic705/tools -p 'test_sharc*probe.py'
```

**[static]** All **22 synthetic tests passed**. They cover relocated/gapped loader blocks,
DAI auto-location and epilogue detection, exact instruction extents,
conditional register moves, signed relative branches, compute/FLAGS
forms, checked return delay slots, legacy and independently routed dual
codec startups, and rejection of missing/ambiguous anchors, unknown
instructions and stale writer arguments. No Icom fixtures are committed.
No Rust or QEMU code was changed; no radio, Pi or RF was used. Earlier
releases were unnecessary to distinguish the supplied 3.02/3.03 boundary.
