# IC-705 SCIF0/1/5 and the external bus

**[static]** Scope: stock **705E140**, main loaded at `0x20005000`, main MD5
`62fbe39f29bcf0b3cc341b861912047d`. Addresses below are guest addresses, not
file offsets; subtract `0x20005000` for main-image offsets. The startup flash
region `0x18000000..0x1800ffff` was also inspected. This is not a survey of all
25 releases.

**[static]** Wiring source: the private May 2021 amended service manual,
PDF p40 MAIN 1/8 (connector interface), p41 MAIN 2/8 (DSP/codecs), and p45
MAIN 6/8 (IC701 and its port nets). Port-function numbers and BSC register
addresses are from the [Renesas RZ/A1H hardware manual, Rev 7.00](https://www.renesas.com/en/document/mah/rza1h-group-rza1m-group-users-manual-hardware),
sections 1 and 8, particularly the register map on printed p8-6. All material
under `private/`, including traces, screenshots and decoded images, stays out
of git. The tables here contain facts, not firmware listings.

## Verdict

| Channel/window | Finding | Evidence |
|---|---|---|
| SCIF0 `0xe8007000` | No driver initialization, TX, RX, interrupt setup or DMA setup found; unused in the observed operation | **[static] [emulator]** |
| SCIF1 `0xe8007800` | External tuner serial protocol on `ESTA`/`EKEY`; an on-demand 1200-baud driver, including tuner firmware-transfer support | **[static] [inferred]** |
| SCIF5 `0xe8009800` | Optional **DV-check diagnostic output through the microSD socket**; synchronous SCK5/TxD5, no receive path | **[static] [emulator]** isolated driver execution |
| CS1 `0x04000000..0x07ffffff`, CS2 `0x08000000..0x0bffffff` | Unused external-bus windows; no fitted LCD/FPGA interface identified there | **[inferred]**, from pin wiring, mux state, static references and negative runtime traces |

**[emulator]** None of SCIF0/1/5 was initialized during the stock full boot or
the normal UI runs below. Thus “SCIF1 exists” and “SCIF5 exists” do **not** mean
they are boot-time links. Their code paths were exercised separately with
synthetic inputs in Unicorn. The full-system model has no external-tuner peer
or DV-check fixture, so those runs cannot establish real peer responses.

## Register conventions and shared code

**[static]** SCIF register offsets used here: SCSMR `+0x00`, SCBRR `+0x04`,
SCSCR `+0x08`, SCFTDR `+0x0c`, SCFSR `+0x10`, SCFRDR `+0x14`, SCFCR `+0x18`,
SCFDR `+0x1c`, SCSPTR `+0x20`, SCLSR `+0x24`, SCEMR `+0x28`.

**[static]** Baud helper `0x2011862c` selects SCIF when its first argument is
nonzero, channel in the second argument, rate index in the third. It writes
SCSMR at `0x2011864c` and SCBRR at `0x2011865c`. The channel-address table starts
at `0x2030bf78`, eight bytes per channel. Its SCIF0 entry is
`0xe8007000, 0xe8007004`; the mere presence of this entry is not a channel-0
initialization. The identified call sites select channels **1, 2 or 4**
(`0x2010c434`; `0x20028ea0`, `0x20122be8`, `0x20122d1c`; `0x20014640`).

**[static]** Halfword bit-field writes funnel through `0x20367e38`, with the
actual store at `0x20367e48`. Hence the QEMU trace often reports that helper PC
rather than the device-specific caller. Clock gating is STBCR4
`0xfcfe0424`: SCIF1 bit 6, SCIF5 bit 2.

## SCIF0: no selected link

**[static]** The only aligned absolute base/BRR entries identified for SCIF0
are the shared table entries `0x2030bf78/+4`. No dedicated init, interrupt
registration, DMA destination, FTDR writer or FRDR reader was found. The
startup region contains no SCIF0 register-address literal. The shared baud
helper has no identified channel-0 caller.

**[static]** The candidate SCIF0 pads are already assigned as follows on
MAIN 6/8. “Function” is the peripheral mux selection, not a SCIF channel.

| Candidate SCIF0 pins | Schematic nets, in pin order | Observed boot assignment |
|---|---|---|
| P2_13 SCK0, P2_14 TxD0, P2_15 RxD0 | `DSP_STB`, `DSP_SO`, `DSP_SI` | **[emulator]** function 2, the RSPI0 signals; SCIF0 would require function 6 |
| P4_8 SCK0, P4_9 TxD0, P4_10 RxD0 | `DRESDD`, `SCTXS`, `BTPWS` | **[emulator]** GPIO; SCIF0 would require function 7 |
| P6_8 SCK0, P6_9 TxD0, P6_10 RxD0 | `LCD_B3`, `LCD_B4`, `LCD_B5` | **[emulator]** function 6, LCD; SCIF0 would require function 5 |

**[emulator]** Relevant final boot masks, ordered
`PMC/PFC/PFCE/PFCAE/PIPC`: P2 = `ff40/ff40/0f40/0000/f740`,
P4 = `c0f0/00f0/c000/c000/c0f0`, P6 = `ff00/ff00/0000/ff00/ff00`.
The trace contained **zero SCIF0 register accesses**, so there is no observed
baud setting, transmitted data or received data to report.

## SCIF1: the external tuner

### Routines touching SCIF1

| Routine | Register behavior |
|---|---|
| `0x2010c350` init | **[static]** Ungates clock; SCSPTR OR `3`; SCSCR `0`; SCFCR `6`; clears error/FIFO state; SCSMR `0`, SCEMR `0`; calls baud helper with `(1,1,0)`, yielding **SCSMR `2`, SCBRR `0x67`**; SCFCR `0x30`; configures pads and GIC; SCSCR advances `0x10,0x50,0x58,0x78` |
| `0x2011862c` shared baud helper | **[static]** Writes the above mode/divisor via its channel table |
| `0x2010c29c` TX start | **[static]** Copies the buffer, sends its first byte to FTDR (`0x2010c2f4` or `0x2010c314`), clears SCFSR `0x60`, enables GIC TXI1 and SCSCR.TIE |
| `0x2010c0a0` TX handler | **[static]** Sends the next byte at `0x2010c11c`, clears SCFSR `0x60`; when exhausted, clears TIE and disables TXI1 |
| `0x2010c134` RX/error handler | **[static]** Drains SCFRDR while SCFDR says data exists; clears RDF, framing/parity and overrun flags; feeds the last drained byte to the frame parser |
| `0x2010c874` shutdown | **[static]** Disables the four GIC sources, returns pads to GPIO, writes SCSCR `0`, gates STBCR4 bit 6 |

**[static]** GIC IDs `0xe1/0xe2/0xe3` (BRI1/ERI1/RXI1) all bind
`0x2010c134`; `0xe4` (TXI1) binds `0x2010c0a0`. Init sets priority `0x10`,
CPU target `1`, and initially disables each. The frame sender enables the
receive/error sources; TX start enables TXI1. No SCIF1 DMA setup/destination
was identified. At the model's 64 MHz peripheral clock the asynchronous
SCSMR/SCBRR pair gives about **1202 baud**, nominal **1200, 8N1**.

### Pin mux and wire format

**[static]** P4_12 (ball H22) = **TxD1**, net **`ESTA`**; P4_13 (G21) =
**RxD1**, net **`EKEY`**. These are function **7**. P4_11 (H19), the candidate
SCK1 pad, is `BTRST` and is not selected by this asynchronous driver. MAIN
1/8 carries ESTA/EKEY through the connector interface; the Basic Manual
identifies the stereo **TUNER** jack as the external tuner control connection.

**[static]** Init's masked port writes (`M=0x3000`, other bits preserved):

| Address | Register | Operation | Caller PC |
|---|---|---|---|
| `0xfcfe7110` | PIBC4 | clear M | `0x2010c444` |
| `0xfcfe3510` | PFC4 | clear M | `0x2010c454` |
| `0xfcfe3610` | PFCE4 | set M | `0x2010c468` |
| `0xfcfe3a10` | PFCAE4 | set M | `0x2010c47c` |
| `0xfcfe7210` | PIPC4 | set M | `0x2010c490` |
| `0xfcfe3410` | PMC4 | set M | `0x2010c4a4` |

**[static]** Frame builder `0x2010c5c4` calls init on demand, then TX start.
Its selector and command constants are:

| Selector | Bytes handed to the transmitter | Relevant caller |
|---|---|---|
| 0 | `FE FE 00 00 FD` | **[static]** `0x2010cd14`, status/identity exchange |
| 1 | `FE FE 01 01 00 <one argument byte> FD` | **[static]** `0x2010cd88` |
| 2 | `FE FE 02 02 FD` | **[static]** `0x20021ffc`, `0x200a7428`, tune-related requests |
| 3 | `FE FE D1 D1 FD` | **[static]** frame-builder case |
| 4 | `FE FE E0 E0 <14 bytes> FD` | **[static]** `0x2010ce58`; the 14 bytes are the fixed identifier `EX-4255 Adjust` |
| 5 | `FE FE E1 E1 FD` | **[static]** `0x2010cee8`, firmware-transfer state machine |

**[static]** RX treats FE as a fresh frame start and FD as completion; the
intermediate count must remain below `0x20`. Completed bytes are copied to
`0x204021c1`, with ready/count at `0x204021c0/+0x20`. Consumer `0x2010c764`
requires the two command bytes to match. Command `00` updates identity/status
fields; `E0` updates transfer status. The same RX handler also has a raw-byte
branch selected by state byte `0x204021c0+0x45`; service dispatch at
`0x2006e9c4` initializes SCIF1 and enables that branch. The tuner driver thus
also services update/service traffic, not just the short normal frames.

**[emulator]** Isolated execution of the real init, builder, TX handler and
RX handler reproduced the mode/divisor and sent exactly command 0 above.
A **synthetic** `FE FE 00 00 FD` input set the ready flag and delivered the
two zero command bytes. This verifies the transport/parser, not a captured
tuner reply or the meaning of undocumented payload fields.

**[inferred]** SCIF1 is the AH-705-capable tuner serial transport, sharing
the external tuner control pins with their GPIO use. It is not an ACC/data
UART or the USB CI-V port. An absent tuner in the stock board model explains
why normal boot/menu activity need not initialize it.

## SCIF5: DV-check output, not a normal radio serial peripheral

| Routine | Register behavior |
|---|---|
| `0x201ff850` init | **[static]** Ungates STBCR4 bit 2; SCSPTR OR `3`; SCSCR `0`; SCFCR `6`; reads then clears SCFSR; SCSMR `0x80`; calls the rate setter; SCFCR `0x30`; configures only SCK5 and TxD5 |
| `0x201ff834` rate setter | **[static]** SCSMR **`0x82`**, SCBRR **`0xcf`**, synchronous mode |
| `0x201fdc44`, tail wrapper `0x201fdc68` | **[static]** One FTDR byte; SCFSR AND `~0x60`; SCSCR **`0x20`** (transmit only) |
| `0x20210bc8` additional TX handler-shaped routine | **[static]** FTDR from a software buffer, clears SCFSR `0x60`; at exhaustion disables GIC `0xf4` (TXI5) and TIE. No direct call or stored handler pointer to this routine was identified; init does not register it |
| `0x20122dc0` | **[static]** Clears SCFSR.TEND at **`0xe8009810`**. It is called at `0x20123534` in the SCIF2 shutdown path; this literal really addresses SCIF5, not SCIF2. It does not enable or receive on SCIF5 |
| `0x201ff99c` shutdown | **[static]** SCSCR `0`, gates STBCR4 bit 2; does not undo the pin mux |

**[static]** No SCIF5 FRDR reader, RX pad selection, receive enable, DMA
destination or interrupt-registration path was identified. Init leaves
SCSCR **zero** until the explicit byte sender enables TE. With a 64 MHz
peripheral clock, SCSMR `0x82` / SCBRR `0xcf` gives about **4.808 kbit/s**
synchronous clocking; this is not an asynchronous UART baud setting.

**[static]** Actual pins are P11_9 (T2) **SCK5 = `SD_CMD`**, P11_10 (T3)
**TxD5 = `SD_D3`**, function **3**. Candidate RxD5 is P11_11 (U3), net
`SD_D2`, and is excluded from the mask. These nets go to microSD socket J801.
They are not SHARC, codec or FPGA serial nets.

**[static]** Init's port writes (`M=0x0600`, other bits preserved):

| Address | Register | Operation | Caller PC |
|---|---|---|---|
| `0xfcfe712c` | PIBC11 | clear M | `0x201ff8a8` |
| `0xfcfe352c` | PFC11 | clear M | `0x201ff8b8` |
| `0xfcfe362c` | PFCE11 | set M | `0x201ff8cc` |
| `0xfcfe3a2c` | PFCAE11 | clear M | `0x201ff8e0` |
| `0xfcfe722c` | PIPC11 | set M | `0x201ff8f4` |
| `0xfcfe342c` | PMC11 | set M | `0x201ff910` |

**[static]** Enable routine `0x20021f94` compares a 16-byte identifier at
`0x203892db` with **`SX-4075 DV Check`** (constant at `0x202da9a6`), requires
flag `0x2038040e` to be clear, sets it and calls init. Board restart at
`0x2007b660` reinitializes only when that flag is nonzero; shutdown callers
at `0x20078804`, `0x200794bc`, `0x2007987c` are similarly conditional.

**[static]** Output producer `0x201fdcc4` tests/clears pending bit `0x40`
at `0x203812c0` and requires the same diagnostic-enable flag. It obtains
**six bytes** through `0x202017e8`, from `0x205d9dc0+0x14b`
(`0x205d9f0b..0x205d9f10`), reverses each byte's bits using `0x201fdc6c`,
and calls the one-byte sender. No on-wire framing is added by this path.
The semantic interpretation of those six internal state bytes is not established.

**[emulator]** The isolated driver check supplied the diagnostic identifier,
executed the enable routine and observed the expected pin mux and mode/divisor.
Synthetic source bytes `01 02 04 08 10 80` produced FTDR values
`80 40 20 10 08 01`; no SCFRDR read occurred. Shutdown disabled transmission
and gated the clock. Normal boot did not take this path.

## BSC: no configured CS1/CS2 devices

### Configuration writes

**[static]** No references to the BSC register block were identified in the
main image or the startup region, either as address literals or an identified
MOVW/MOVT address construction. The requested register inventory is therefore
**no identified firmware writes**, not a list of zero-valued initialization
writes. Hardware reset values must not be confused with guest writes.

| Register | Address | Identified written value |
|---|---|---|
| CS0BCR / CS0WCR | `0x3fffc004` / `0x3fffc028` | **[static] [emulator]** none |
| CS1BCR / CS1WCR | `0x3fffc008` / `0x3fffc02c` | **[static] [emulator]** none |
| CS2BCR / CS2WCR | `0x3fffc00c` / `0x3fffc030` | **[static] [emulator]** none |
| CS3BCR / CS3WCR | `0x3fffc010` / `0x3fffc034` | **[static] [emulator]** none |
| CS4BCR / CS4WCR | `0x3fffc014` / `0x3fffc038` | **[static] [emulator]** none |
| CS5BCR / CS5WCR | `0x3fffc018` / `0x3fffc03c` | **[static] [emulator]** none |
| SDCR | `0x3fffc04c` | **[static] [emulator]** none |

### Window references and accesses

**[static]** No confirmed load/store/DMA target in CS1 or CS2 was identified.
Raw integer matches are misleading: for example `0x04000400` at `0x20010e84`
is written to GPIO PSR4 at `0x20010b44`; `0x08000800` at `0x20121470` is a
GPIO set/reset mask in the SCIF3 handshake. `0x0800e3c0`, loaded at
`0x2012d508`, is an AND mask. Other candidate literals in the window ranges
are numeric limits, masks or arithmetic constants. Exact base-word matches
inside graphics/Thumb code are not evidence of a bus access. The normal
driver/startup analysis found no pointer consumer for these windows.

**[emulator]** The CPU memory plugin reported **zero** accesses in
`0x04000000..0x0bffffff` and **zero** in `0x3fffc000..0x3fffc0ff` during
the boot and UI observations. In parallel, `-d unimp,guest_errors` reported
no `external-cs0-cs5` or `boot-gpio-pokes` access. The SoC maps those ranges
as unimplemented MMIO, so this second observation also covers accesses
issued through QEMU DMA memory operations, beyond the CPU plugin's scope.

### Bus-capable pads and the schematic nets

**[static]** The following are **candidate** BSC pads. None is evidence that
the BSC function was selected. Nets are transcribed from MAIN 6/8.

| Candidate | Pad | Schematic net | Boot use |
|---|---|---|---|
| CS1 | P3_7 | `DSP_DEMP` | **[emulator]** GPIO, PMC3 bit 7 clear; BSC requires function 7 |
| CS2 | P5_8 | `BT_DEMP` | **[emulator]** GPIO, PMC5 bit 8 clear; BSC requires function 6 |
| CS0 / CS3 | P7_0 / P7_1 | `MD_BOOT2` / `BT_TXD` | **[emulator]** GPIO at the end of stock boot; BT selects TxD4 later |
| CS4 / CS5 | P9_5 / P9_6 | `SFL_D1` / `SFL_D2` | **[emulator]** function 2, SPIBSC flash |
| RD/WR | P7_5 | `DRESD` | **[emulator]** GPIO |
| WE0/DQML / WE1/DQMU | P7_6 / P7_7 | `HSK0` / `HSK1` | **[emulator]** GPIO |
| RD | P7_8 | `DCIN` | **[emulator]** GPIO |
| A0 | P9_2 | `SFL_CK` | **[emulator]** function 2, SPIBSC flash |
| A1..A7 | P7_9..P7_15 | `SCACK`, `DCX_FMT`, `SCTRG`, `MO_INT`, `UPWS`, `DSP_PD`, `PWRS` | **[emulator]** GPIO except P7_10 function 2; no address mux |
| A8..A15 | P8_0..P8_7 | `DIALAA`, `DIALAB`, `RTC_IRQ`, `WI_FL_SCK`, `WI_FL_SS`, `WI_FL_MOSI`, `WI_FL_MISO`, `PWRK` | **[emulator]** GPIO except P8_2 function 5; no address mux |
| A16..A23 | P8_8..P8_15 | `DIALBA`, `DIALBB`, `DIALCA`, `DIALCB`, `BAT_TX`, `BAT_RX`, `REFV`, `LCD_PWS` | **[emulator]** GPIO except P8_14 function 6; no address mux |
| A24 / A25 | P9_0 / P9_1 | `CHG_OK` / `PROCHOT` | **[emulator]** GPIO |
| D0..D7 | P6_0..P6_7 | `MDAT`, `MCK`, `RFSTB`, `DMSTB`, unnamed R807 pull-down, `PASTB`, `DPSTB`, `LCD_ON` | **[emulator]** GPIO |
| D8..D15 | P6_8..P6_15 | `LCD_B3..LCD_B7`, `LCD_G2..LCD_G4` | **[emulator]** function 6, LCD |
| D16..D23 | P2_0..P2_7 | `WI_PWS`, `WI_NHIB`, `RBT_CFG`, `RBT_ST`, `WI_NRESET`, `WI_IRQ`, `DCX_LAN`, `RBT_BT` | **[emulator]** GPIO or non-BSC peripheral functions |
| D24..D31 | P2_8..P2_15 | `BCLK`, `FRM`, `DCX_REC`, `DCR_PLAY`, `DSP_CK`, `DSP_STB`, `DSP_SO`, `DSP_SI` | **[emulator]** non-BSC serial functions |

**[emulator]** Additional final boot masks (`PMC/PFC/PFCE/PFCAE/PIPC`):
P3 `000f/000f/000f/000f/000f`; P5 `0014/0000/0000/0014/0014`;
P7 `0400/0400/0000/0000/0400`; P8 `4004/4000/0000/4004/4004`;
P9 `00fc/00fc/0000/0000/00fc`. Port-register addresses are
`PMC=0xfcfe3400+4*n`, `PFC=0xfcfe3500+4*n`,
`PFCE=0xfcfe3600+4*n`, `PFCAE=0xfcfe3a00+4*n`,
`PIPC=0xfcfe7200+4*n`. Together with P2/P6 above these exclude a selected
external address/data bus, not just absent CS1/CS2 assertions.

**[inferred]** CS1 and CS2 are unused on this board/firmware. The LCD's RGB
nets and the serial DSP/flash nets explain the pin usage without an external
LCD/FPGA bus. A finite trace and literal-use survey do not prove that every
possible service mode or corrupt computed pointer can never access a window.

## Runtime evidence and reproduction

**[emulator]** QEMU was built locally from the pinned cached v11.1.1 archive,
with the repository's patches and `python3`.
This container lacked development headers despite the environment brief;
Debian build dependencies were extracted under `/tmp/ic705-build-deps`.
No radio, Pi, SSH or RF hardware was used.

**[emulator]** Evidence retained under ignored `private/out/scif-bus/`:

| Run | Coverage / result |
|---|---|
| `boot/20261227-080254` | Full boot through **40187 guest ms**, 99 wall seconds, normal main screen; zero target SCIF/BSC/CS accesses |
| `menu/` | SET > Bluetooth Set > Bluetooth **ON**, screenshot at **59795 ms**; zero target accesses |
| `menu2/` | GPS POSITION (**24876 ms**), Connectors / MOD Input, USB MOD Level dialog, FUNCTION page 2 and TUNER tap (**85864 ms**, screenshot **87900 ms**); zero target accesses |
| `driver-check.json` | Isolated Unicorn checks of SCIF1 TX/RX and SCIF5 diagnostic enable/TX/shutdown, **PASS** |
| `plugin-test.txt` | Original synthetic ARM program exercises reads/writes in all three SCIFs, BSC and both CS windows, plus a port write; plugin and unimplemented-MMIO positive control, **PASS** |
| `regress.txt` | `regress_boot.sh`: **PASS**, main screen SHA-256 `93441cb9dc7940d545ce79f1ccaf7c9aa2cf094cbd53becb1840a6d86f44dd1d` |

**[emulator]** The manual UI sessions were terminated while later navigation
was pending; only the completed actions/screens above count as evidence.
GPS POSITION was viewed without obtaining a fix. No tuner response was
injected, and a TUNER tap does not demonstrate a successful tuning exchange.

**[static]** The IC-705's documented connectors are microUSB, MIC/SP,
SEND/ALC, TUNER and KEY; it does not have the larger radios' ACC/data serial
connector. Accordingly the “data jack/ACC” UI observation used Connectors >
MOD Input. It must not be interpreted as discovering an additional UART.

**[emulator]** Reproduce the checks with your own private image (the normal
flash builder also supplies `private/ic705/out/dsp.image.bin`):

```sh
cc -O2 -shared -fPIC $(pkg-config --cflags glib-2.0) \
  -I qemu/qemu-src/include/plugins machines/ic705/tools/scif_bus_plugin.c \
  -o private/out/scif-bus/trace.so
SCIF_BUS_PLUGIN=private/out/scif-bus/trace.so \
  python3 machines/ic705/tools/test_scif_bus_plugin.py
python3 machines/ic705/tools/check_scif_drivers.py \
  private/out/scif-bus/main.bin > private/out/scif-bus/driver-check.json
python3 machines/ic705/tools/probe_boot.py \
  --secs 900 --until-vms 40000 --out private/out/scif-bus/boot \
  --extra '-plugin private/out/scif-bus/trace.so'
bash machines/ic705/tools/regress_boot.sh
```

**[static]** `scif_bus_plugin.c` observes CPU reads/writes, including their
physical addresses, PCs, sizes and values; port logging is write-only.
`probe_boot.py` already enables unimplemented-MMIO logging for the independent
CS/BSC check. The plugin does not modify a register or attach a synthetic peer.
