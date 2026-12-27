# IC-705 calibration, REF Adjust and STM32 status

Evidence: 705E140, main loaded at `0x20005000`, aux2 at `SUB:0x08000000`.
Checkout base: current main `d5b87c4`. **[static]** means instructions/data read
in the supplied image; **[emulator]** means executed in QEMU or Unicorn;
**[inferred]** marks an interpretation. Schematic references are to the private
service manual (SM), PDF pages, not printed page numbers. No listings, firmware
slices, manual pages or rendered radio screens are included here.

The main corrections are **PWM1G**, a factory REF OSC value at **0x3FE18**, and
tracking calibration beginning at **0x3FE7A**. The two normal sub versions are
**1.20-E00 / 1.01-E00**. The second version's component identity remains
**not found**; its value and construction are established below.

## Calibration storage and consumers

**[static]** `0x200068F8(1)` reads logical EEPROM `0x3FD00`, length `0x194`
(404), into shadow `0x20382190`, then copies it to working base
`B = 0x203EBD97`. Thus a field at offset `o` has EEPROM address `0x3FD00+o`,
shadow address `0x20382190+o` and working address `B+o`. The EEPROM is not a
collection of separate reads for the meter names in the table. Lengths below
partition the entire block, without gaps. All u16 fields are little endian,
including fields at odd addresses. u8 arrays have no byte-order conversion.

**[emulator]** A breakpoint at `0x20006910` during boot observed
`r0=0x3FD00, r1=0x20382190, r2=0x194`, caller return `0x2007B410`, at
4760 ms guest time. Getter routines used by the adjustment menu were also
executed in Unicorn with each adjustment index to resolve their field pointers.
The RF adjustment procedures themselves were not run through the touch UI.

In this table, five-band order is HF, 50, 70, VHF, UHF; four-band order is
HF, 50, VHF, UHF. Adjustment indexes are the byte at `0x20381F46`, decoded
against the descriptor table at `0x202D6364` (12 bytes/entry).

| Evidence | EEPROM | Length | Working RAM | Layout, consumer and writer |
|---|---:|---:|---:|---|
| [static] | 0x3FD00 | 24 | 0x203EBD97 | S-meter: four bands × three u16, S0/S9/S9+60. `0x200B45CC` interpolates the raw receive level to 0/8191/16383. Service S0/S9/S9+60 adjustments: 98–9A, 9F–A1, AE–B0, B8–BA; capture/validation `0x2000929C`. |
| [static] | 0x3FD18 | 70 | 0x203EBDAF | Po: five bands × seven u16 forward-detector points, 14-byte stride. `0x200B5828` maps FORL to meter power using these points and the frequency-specific full-power values below. Power capture `0x2000864C`; service Power MIN/1/5/10/25/50/100%, plus TUNE drive. |
| [static] | 0x3FD5E | 40 | 0x203EBDF5 | TX drive: five bands × eight u8 (MIN, 1%, 5%, 10%, 25%, 50%, 100%, TUNE). `0x20062734` and `0x20062Axx` interpolate/select the output drive, with APC limiting. `0x2000864C` records drive and Po together. |
| [static] | 0x3FD86 | 1 | 0x203EBE1D | Global TX drive multiplier: `0x20062808` multiplies the requested drive by this byte and divides by 255 when its mode gate is set. Service field setter `0x20007AE4`; exact association of that gate with the POWER DOWN label is **[inferred]**, not established here. |
| [static] | 0x3FD87 | 20 | 0x203EBE1E | ALC: five bands × two u16 (low/high). `0x200B5AA4` maps sub ALCL between the points; applies a 120% correction in its selected mode, clamped to 1023. Service ALC, IDs 4A/5C/6A/7D/8F, captures through `0x200089xx`. |
| [static] | 0x3FD9B | 10 | 0x203EBE32 | Five u16 middle ALC references. `0x20008964` saves the middle of a three-reading ALC capture; `0x20008AF8` uses it as the threshold while adjusting Drive. It is separate from the two displayed ALC endpoints. |
| [static] | 0x3FDA5 | 40 | 0x203EBE3C | SWR: five bands × four u16, two FORL/REFL pairs. Power-100 capture writes the first pair; SWR2 capture `0x20008C34` writes the other. `0x200B5BD0` derives per-band coefficients at `0x203DB09E`; `0x200B59BC` removes scaled leakage and normalizes reflected/forward readings before `0x200B5A44`'s SWR lookup. |
| [static] | 0x3FDCD | 63 | 0x203EBE64 | 21 × three u8 frequency/band drive-correction entries. Service Drive `0x200089DC` copies/updates this table using the middle ALC references. `0x200068C0/0x200068D4` select a triplet and apply its conversion through `0x2000657C`. TX Total Gain getters `0x200076EC` select entries within it. |
| [static] | 0x3FE0C | 12 | 0x203EBEA3 | RX total gain: four bands × three u8 slots. `0x200D4008` selects band and gain-state slot; output copy `+0x3D` is sent onward by the main RF control path. Service Total Gain PRE OFF/PRE1 setters use `0x20007758` and `0x20008DD8`. These resolve the first two slots in each group; a separate adjustment for the third slot was **not found**. |
| [static] | 0x3FE18 | 2 | 0x203EBEAF | Factory REF OSC, u16, accepted range 0–511. Setter `0x20007B60`; service REF OSC, IDs 92/93. Service output `0x200D40C4`; user-reset initializer `0x2009F8B8`. See REF section. |
| [static] | 0x3FE1A | 5 | 0x203EBEB1 | FINAL ID REF, five u8 current-reference values. Service 0B/0D/0F/11/13. The automatic IDV solver `0x20008318` uses these with the captured IDL/VDL references. |
| [static] | 0x3FE1F | 5 | 0x203EBEB6 | DRIVER ID REF, five u8; service 0C/0E/10/12/14, same IDV solver. |
| [static] | 0x3FE24 | 5 | 0x203EBEBB | FINAL IDV, five u8 PA-bias output values. `0x200D4064/0x200D410C` select a band, suppressing output outside the appropriate TX/service state. Service 25/28/2B/2E/31. |
| [static] | 0x3FE29 | 5 | 0x203EBEC0 | DRIVER IDV, five u8 driver-bias outputs. `0x200D4068/0x200D4120`; service 26/29/2C/2F/32. |
| [static] | 0x3FE2E | 5 | 0x203EBEC5 | Normal/external-power ID APC references, five u8. `0x200D4128` selects these current-limit control values; service 15–19. |
| [static] | 0x3FE33 | 2 | 0x203EBECA | VD APC START/75%, two u8. `0x20062368` converts the voltage calibration to ADC thresholds; `0x20008278` checks their ordering. Service 1F/20. |
| [static] | 0x3FE35 | 5 | 0x203EBECC | Five u8 AM power ratios, used in drive computation at `0x20062978`. Service POWER AM Ratio 49/5B/69/7C/8E, pointer selector `0x20007838`. |
| [static] | 0x3FE3A | 4 | 0x203EBED1 | Two u16, IDL then VDL reference capture. Service VDL IDL SET (23), `0x200082E4`; IDV solver `0x20008318/0x20008350` uses the captured current/voltage to derive bias. |
| [static] | 0x3FE3E | 20 | 0x203EBED5 | Frequency-specific full-power drive, u8: HF 10, 50 MHz 3, VHF 3, UHF 4 points. Service Power Balance/Power 100%; selector `0x2000754C`; capture `0x200087D0`; output drive consumes the selected/interpolated values. |
| [static] | 0x3FE52 | 40 | 0x203EBEE9 | Corresponding 20 u16 full-power FORL points. Same frequency order, two-byte stride; getter `0x20007E54`, capture `0x200087D0`. Used by `0x200B5828` for Po frequency compensation. |
| [static] | 0x3FE7A | 10 | 0x203EBF11 | VHF tuned BPF: five points × two u8 outputs. `0x200D4248` interpolates the first output across five points; `0x200D42C0` uses the second output at the upper three. Service A5–A9, field selector `0x20007418`, automatic capture `0x20008F68`. |
| [static] | 0x3FE84 | 6 | 0x203EBF1B | UHF tuned BPF: three points × two u8 outputs. `0x200D4304/0x200D4340` interpolate the two outputs; service B1–B3. |
| [static] | 0x3FE8A | 3 | 0x203EBF21 | Three u8 IF Trap values; service A2–A4, selector `0x2000750C`. `0x200D4204` reverses their order into the three-point IF-frequency interpolation. |
| [static] | 0x3FE8D | 2 | 0x203EBF24 | Battery VD APC START/50%, two u8; service 21/22; threshold builder `0x20062368`, order check `0x20008278`. |
| [static] | 0x3FE8F | 5 | 0x203EBF26 | Battery ID APC references, five u8, selected by `0x200D407C`; service 1A–1E. |

**[static]** Working data is deliberately normalized after a load:
`0x20006924` forces Po point zero in all five bands to zero, copies drive
100% from offsets 64/6C/7C/84 to 143/149/14C/14F, and copies the corresponding
Po full-power values from 24/32/4E/5C to 15C/168/16E/174. These are aliases
maintained by code, not additional EEPROM reads. HF's ten frequency points
are 1.91, 3.56, 5.30, 7.1, 10.1, the ordinary HF reference point, 18.1, 21.2,
24.9 and 28.5 MHz; the ordinary reference is the Power-100 entry at index 5.

**[static]** Service save `0x20007D24` compares working and shadow copies,
copies the changed span and writes it at `0x3FD00+offset` via `0x2005E464`.
`0x20007D8C` recomputes SWR coefficients before saving. The production/CI-V
handler around `0x2001B4B0` also permits bounded raw reads/writes within the
404-byte block and calls that save routine. None of these RF calibration
fields has an identified ordinary SET-menu writer; REF and touch are exceptions
described separately. Factory defaults come from `0x202D78F4`.

Other reads within the requested address interval:

| Evidence | EEPROM, length | RAM / consumer | Writer / layout |
|---|---|---|---|
| [static] | 0x3FE94–0x3FF2F | No identified read or consumer | Do not treat the gap as another decoded calibration record. |
| [static] | 0x3FF30, 16 | `0x2008D0D0` reads on stack, validates raw touch ranges, then installs eight u16 at `0x20380474`. EEPROM halfword indexes become RAM indexes in order 4,0,6,2,7,5,3,1. Touch-coordinate conversion is in `0x2008DD18` and neighbours. | Touch Screen Calibration, `0x2008D964`; four raw coordinate pairs, u16 LE. |
| [static] | 0x3FF40, 16 | Touch-validity signature, stack read at `0x2008D084`; compare with `0x2008D27C`. Invalid marker/data selects built-in coordinates. | `0x2008DA20` writes the signature after the coordinates. |
| [static] | 0x3FF50, 30 | Factory identification record at `0x203E2174`, read by `0x2007B9E4`; invalid marker selects zero defaults at `0x202E2949`. `0x2010F1D8` widens all 30 bytes to u16 text at `0x20402BD4`. `0x202386CC` puts bytes 9–14 into a device-identification message, substituting ASCII zero for NUL. **[inferred]** These six characters are the serial-number field; remaining byte meanings are **not found**. | Production record path `0x2002CD78`, mode 2; byte payload. No ordinary menu writer found. |
| [static] | 0x3FF70, 16 | Validity marker for the preceding record; boot reads on stack and compares at `0x2007B9F8`. | Production handler `0x2002CD78`, mode 2, writes/invalidate/finalizes this marker. |
| [static] | 0x3FF80, 128 | Stack read at `0x20077CE0`; compared with `0x202E2899`. Two space-padded 64-byte EEPROM identity strings, ending Chip2/Chip1. | `0x20077C1C` initializes both; no user adjustment. |

**[static]** No distinct reads were identified in the two-byte gap at 3FF6E.
Logical EEPROM addresses are not flat addresses inside one GT24C1024:
`0x2005C32C` uses logical bit 6 for the chip and shifts the other address
bits down; `0x2005D660` constructs the I2C device address. See bring-up.md
for the bit-banged P1_0/P1_1 bus. All addresses here use the firmware's logical
address convention, not the post-selection chip offset.

## REF Adjust and REFV

**[static]** User value: EEPROM **0x39330, two bytes LE**; RAM
**0x203EAAB9** (`0x203EAA49+0x70`). The SET descriptor at `0x202F0054`
points to this RAM field, with range 0–511 and generic default 256.
`0x200F5908` snapshots it at `0x20380814`; `0x200F5B24` writes that snapshot
to EEPROM. The menu update callback `0x200FDB90` sets the ordinary output
rebuild flag at `0x203E1B78`.

**[static]** Factory REF OSC is separate storage at **0x3FE18**, RAM
**0x203EBEAF**, default **255**. Reset initialization specially handles
setting index 69 at `0x2009F86C`: `0x2009F8B8` copies the factory value into
the user field, overriding the descriptor's generic default. Consequently
the effective first-power-up/reset default follows the per-radio factory trim.
The user value is an absolute compare, not a signed offset added on every update.

**[static]** `0x200D3F74` copies the user value to output status
**0x203E1E8E**. If service flag `0x20380707 == 1`, `0x200D40C4` copies
the factory value instead. `0x2011B458` compares this status against cache
**0x20380B3E**, updating the PWM buffer only when it changes. No addition
of factory and user trims occurs on this path.

**[static]** Initialization `0x2011B394` enables the motor PWM module through
STBCR3 (`0xFCFE0420`, bit 0 cleared), selects **P8_14 function 6, PWM1G**
(PFC8/PFCE8/PFCAE8 = 1/0/1 at bit 14; PIPC8 and PMC8 enabled), and writes:

| Register | Address | Write |
|---|---:|---:|
| PWPR_1, normal polarity | 0xFCFF50E4 | u8 0 |
| PWCR_1, stop/configure | 0xFCFF50E0 | u8 0 |
| PWCYR_1, period | 0xFCFF50E6 | u16 511 |
| PWBFR_1G, initial compare | 0xFCFF50EE | u16 user value |
| PWBTCR, enable transfer for 1G | 0xFCFF5006 | u8 0xF7 |
| PWCR_1, start | 0xFCFF50E0 | set bit 3 (CKS=0, P0 clock) |

**[static]** Subsequent writes are u16 stores to `0xFCFF50EE` at
`0x2011B480`, value unchanged from the selected trim. SM p.45 connects
P8_14 to REFV and IC781; REFV trims X411, 64.512 MHz. This is the **Motor
Control PWM Timer, channel 1G**, not MTU2 and not PWM2G. Register names,
period semantics and pin function are checked against Renesas's
[RZ/A1H hardware manual, §§1 and 52](https://www.renesas.com/en/document/mah/rza1h-group-rza1m-group-users-manual-hardware).

**[inferred]** With the firmware's 32 MHz P0 clock, the expected period is
511 clocks, about 62.622 kHz. Normal-polarity high duty is trim/511: 0 is
always low, 511 always high, default 255 approximately 49.90%. These are
register-derived electrical predictions. QEMU currently has no motor-PWM
waveform or IC781/TCXO analog model; its MMIO reads cannot verify that waveform.

**[emulator]** `tools/cal_ref_check.py` boots blank EEPROM, watches the actual
PWM write instruction, executes it, and checks status/cache. It sets RAM and
the update flag, **bypassing touch and EEPROM persistence**. Results:

| Phase | User | Factory | Service flag | PWBFR_1G write |
|---|---:|---:|---:|---:|
| Initialization | 255 | 255 | 0 | 255 at 0x2011B42C |
| User endpoints/midpoint | 0 / 256 / 511 / 255 | 255 | 0 | 0 / 256 / 511 / 255 |
| Factory selected | 301 | 77 | 1 | 77 |
| User selected again | 301 | 77 | 0 | 301 |
| Restored | 255 | 255 | 0 | 255 |

All changed writes occur at `0x2011B480`. The distinct 301/77 values establish
selection without summation. A separate boot RAM watch observed the EEPROM
read filling the user field, then `0x2009F8C0` replacing it with factory 255.

## STM32 versions

**[static]** Normal 54-byte reports are built at **SUB:0x08003210** into
SUB RAM `SUB:0x20000044`. Mirror bytes 3–8 are the six ASCII characters `120E00`;
bytes 9–14 are `101E00`. Main inserts punctuation to display
**1.20-E00** and **1.01-E00**. The first is the sub application release:
the full ASCII literal also lives at **SUB:0x08004E5C**, referenced by the
footer pointer at **SUB:0x0800FFF8**. The report builder writes its six
characters as immediate constants starting at **SUB:0x0800323A**.

**[static]** The second normal-report version is assembled from immediate
constants starting at **SUB:0x08003266**; there is **no contiguous
"1.01-E00" literal** in aux2. Neither that report field nor the first version
is read from GPIO revision straps. The lower loader/updater has a different
literal, **0.00-000 at SUB:0x08000EF8**, footer pointer **SUB:0x0800FFF4**;
the loader's version-order check at **SUB:0x08000562** reads that pointer.
Calling the normal second string this loader literal would therefore be wrong.

**[inferred]** The second field is a fixed compatibility/version identifier
carried by the application. Whether Icom calls it bootloader, interface,
hardware or another component revision is **not found** in these bytes.
In particular, its fixed construction does not independently establish a
hardware-revision meaning. Main `0x200799D8` uses the second formatted field
for the missing/invalid sentinel checks, then compares the first with the
required sub application version.

**[emulator]** Executing SUB:0x08003210 in Unicorn produced
`120E00101E00` in the two fields, independently of the GPIO input values.

**[static]** All release containers were parsed and supplied aux2 images
decompressed and compared by bytes. The 12 E releases E110/E111/E112/E120/
E124/E126/E127/E130/E131/E132/E140/E141 contain the same 65,536-byte aux2:
SHA-256 `a079302ff35eaa346cf71ae1a9d3e645d51cb615f91574e1fd8dd367247b9bfa`.
Both normal-report values above are consequently identical in each of them.
The 13 J containers J108/J109/J110/J111/J112/J120/J124/J126/J127/J130/J131/
J132/J140 have empty aux2 update records: they do not supply a sub update.
Their embedded auxiliary length headers at decoded-body offset 0x262000 are
also all zero. This does not establish the bytes installed in a Japanese radio.

## GPIO and ADC

**[static]** Main GPIO initialization is **SUB:0x080008F0**; the low-power
reconfiguration at **SUB:0x080022C8** repeats the broad pin states.
Initial MODER values are PA `0xA955FF1F`, PB `0x5555419F`, PC `0x01155F00`,
PD zero, PH 5. PA AFRH sets PA15 AF5; PB AFRL clears PB3's AF nibble to zero.
USART setup later changes PA8/9 to AF4 and PC11 to output. GPIO mode and
alternate-function numbers are distinct: GPIO/analog pins have no active AF.
AF names are checked against ST's
[STM32L051 datasheet, tables 16–18](https://www.st.com/resource/en/datasheet/stm32l051r6.pdf).

| Evidence | Net | Pin | Configuration / verdict |
|---|---|---|---|
| [static] | KI0 / KI1 / KI2 / KI3 | PA0 / PA1 / PC4 / PC5 | Analog, ADC_IN0 / 1 / 14 / 15. Confirmed. |
| [static] | FP_CLK / FP_TXD | PA8 / PA9 | USART1_CK / TX, AF4, enabled by SUB:0x080025CE. Confirmed. |
| [static] | FP_STB | PA10 | GPIO output; not USART1_RX. Confirmed pin, GPIO strobe. |
| [static] | RDS / TDS | PA11 / PA12 | GPIO outputs. Confirmed; not USART handshaking AFs. |
| [static] | BKLV | PA15 | TIM2_CH1, AF5. Confirmed. |
| [static] | TEMP_PWS | PB2 | GPIO output, controlled from incoming output flags, SUB:0x0800435E. Confirmed. |
| [static] | SCSCK / SCRXD / SCTXD | PB3 / PB4 / PB5 | SPI1 SCK/MISO/MOSI pin set, AF0. PB3 alternate mode; PB4 switches GPIO-output ↔ SPI MISO in SUB:0x08003A54/0x08003FBE; PB5 is also sampled as the incoming handshake GPIO (SUB:0x08003F5E), with input MODER. Do not describe all three as permanently alternate mode. |
| [static] | SCACK | PB7 | GPIO output; see SUB:0x08004086 and neighbours. Confirmed. |
| [static] | SCTXS | PB6 | GPIO input, SUB:0x08003620. Confirmed. |
| [static] | PCK / PDAT / PLSTB | PC9 / PC10 / PC11 | GPIO outputs, bit-banged serial writes, not an SPI AF. Confirmed. |
| [static] | RESPL | PC12 | GPIO output. Confirmed. |
| [static] | SCTRG | PC13 | GPIO input, SYSCFG EXTICR4 selects port C for EXTI13; falling-edge trigger. SUB:0x0800097C. Confirmed. |
| [static] | XFCK | PC15 | GPIO input, read at SUB:0x080042A0. Confirmed; not the enabled LSE oscillator output. |
| [static] | BT_TEST / BTHOP | PH0 / PH1 | GPIO outputs (MODER=5), updated at SUB:0x08004386. Confirmed; not an enabled external oscillator. |

**[static]** ADC setup at **SUB:0x08004472** uses DMA1 channel 1 and
ADC DR `SUB:0x40012440`. CHSELR at `SUB:0x40012428` is **0xC3F3**, ascending scan;
CFGR1 RES selects **10-bit** samples. Its ten DMA halfwords, starting at
SUB RAM `SUB:0x20000108`, are channels **0,1,4,5,6,7,8,9,14,15**.
SUB:0x08004602 copies a completed scan to SUB RAM `SUB:0x200000F4`.
SUB:0x0800467E also schedules shorter scans: mask `0x03F0` at slot 5 and
`0xC003` on other even slots; slot 10 refreshes all ten. Thus DMA position
in a short scan must not be mistaken for a fixed channel number.

**[static]** Key processing **SUB:0x08004714** packs the four ladders and
debounces/classifies their thresholds locally. The other six readings are
packed by **SUB:0x08003C66–0x08003D3E**; packing routine
**SUB:0x080045F4** uses `(sample >> 7, sample & 0x7F)`.
Normal-report serialization at **SUB:0x0800329C** preserves the following
pair order. Main unpacking is `0x201215B4`:

| Pair | Mirror bytes | ADC channel / pin | SM p.46 net | Main u16 RAM / role |
|---:|---|---|---|---|
| 0 | 31–32 | 0 / PA0 | KI0 | 0x203E1DC4, raw key ladder |
| 1 | 33–34 | 1 / PA1 | KI1 | 0x203E1DC6, raw key ladder |
| 2 | 35–36 | 14 / PC4 | KI2 | 0x203E1DC8, raw key ladder |
| 3 | 37–38 | 15 / PC5 | KI3 | 0x203E1DCA, raw key ladder |
| 4 | 39–40 | 6 / PA6 | ALCL | 0x203E1DCC, ALC meter/calibration |
| 5 | 41–42 | 8 / PB0 | VDL | 0x203E1DCE, supply-voltage/APC |
| 6 | 43–44 | 9 / PB1 | THML | 0x203E1DD0, board thermal policy |
| 7 | 45–46 | 7 / PA7 | BTSENC_ | 0x203E1DD6, pack/source cross-check |
| 8 | 47–48 | 4 / PA4 | VIN_ | 0x203E1DD2, external DC/battery discrimination |
| 9 | 49–50 | 5 / PA5 | TEMP | 0x203E1DD4, pack thermistor/charging |

Every entry in the ADC table is **[static]**, combining channel selection,
packing/unpacking offsets and SM p.46 pin/net labels. TEMP_PWS is a switched
GPIO supply/control output, not an eleventh ADC channel. The fifth reading
is ALCL; the first four are useful to key-ladder diagnostics even though
the main receives the already decoded key states too. THML and TEMP are
different measurements.

## FP bus, PLL bus and photo sensor

**[static]** SUB:0x0800247A detects changes in frequency, duplex and relevant
state. Below 25 MHz its FPGA frequency is the requested frequency. At/above
25 MHz it splits frequency `f` into FPGA fine frequency
`25,162,000 + (f mod 1,000,000)` and PLL frequency
`39,350,000 + f - (f mod 1,000,000)`; applicable duplex offsets are then
handled by the state-dependent path. SUB:0x0800244C converts the FPGA value
to four **big-endian bytes** and clears the upper two bits of the first byte.
This is a frequency integer, not a DDS phase-accumulator tuning-word calculation.

**[static]** USART1 setup **SUB:0x080025AA–0x0800262A** selects HSI16
(`RCC_CCIPR.USART1SEL=2`), OVER8=1, BRR=0x10: **2,000,000 baud**, eight
data bits, no parity, one stop bit, LSB first within a byte. Synchronous CK
is enabled, CPOL=0/CPHA=0, LBCL=1. The rate follows ST's
[RM0377 USART clock/BRR definitions, §§7.3 and 24.5](https://www.st.com/resource/en/reference_manual/rm0377-ultralowpower-stm32l0x1-advanced-armbased-32bit-mcus-stmicroelectronics.pdf).
SUB:0x0800285C's TXE interrupt sends four bytes; TC then raises PA10 FP_STB,
and the state machine later lowers it. This is change-driven, not a free-running
four-byte polling stream. SM p.43 terminates FP_* at **IC521,
10CL025ZU256I8G FPGA**, pins K15/K16/L16 respectively for STB/CLK/TXD.

**[static]** PC9/10/11 instead control **RF UNIT IC201, LMX2571 PLL**:
SM p.58 connects PCK to CLK pin 11, PDAT to DATA pin 12, PLSTB to LE pin 13.
SUB:0x08002AD8 lowers LE, calls the unrolled byte shifter
SUB:0x0800304C three times, and raises LE. Each transaction is **24 bits,
MSB first: address byte (write bit 7 clear), data high, data low**.
SUB:0x08002B28–0x08002BCA update registers 23/22/21/20/19/18/17/0;
SUB:0x08002F54 initializes the larger register set. SUB:0x080028D8 derives
PLL divider/fraction fields using integer arithmetic and its band table.
Changed register shadows suppress redundant writes.

**[emulator]** Isolated Unicorn execution of the actual byte shifter and
register writers, after computing a 184,350,000 Hz PLL request, emitted the
following 24-bit words in an explicit register-writer sweep:
`170304 168A68 150204 140022 13FC00 124968 110000 000000`.
The last word reflects the synthetic zero initial R0 state in this isolated
test, not an asserted cold-boot radio configuration. A 14,100,000 Hz FPGA
request built bytes `00 D7 26 20`.

**[static]** **PHOTOL is read by main**, P1_8/AN0 on SM p.45, not by this
STM32 scan. Main `0x2011E014` takes the ADC0 result shifted right six into
`0x203E1E86`. Auto-backlight path `0x20061C50` interpolates this against its
light table (`0x202E0552/0x202E055A`), smooths it via `0x20061AD4`, and
maps the selected brightness through the compare table; manual brightness
uses the alternate branch. `0x20061D20` installs the resulting compare at
`0x203E1DA2` and marks the sub output dirty when it changes.

**[static]** Main `0x201217E8` places that compare in control bytes 0–1,
**big endian**. SUB:0x080049C6 combines the two bytes; SUB:0x080049B6 writes
**TIM2_CCR1, SUB:0x40000034**, clamping values at/above 415 to **416**.
SUB:0x08000A58 sets PSC=0, ARR=415, PWM mode 1 and enables TIM2_CH1 on
PA15 AF5. The sub receives the **final compare**, not a light-sensor value.
**[emulator]** Unicorn received 01:00 → CCR1=256 and 02:00 → CCR1=416.

## Third-party claims: explicit verdicts

| Claim | Verdict | Evidence |
|---|---|---|
| S-meter at 0x3FD00 | Confirmed | [static] 24-byte field within the 404-byte read; [emulator] boot read observed. |
| Po at 0x3FD18 | Confirmed | [static] Five × seven u16 FORL points. |
| Drive at 0x3FD5E | Confirmed | [static] Five × eight u8 drive points; additional corrections also exist. |
| ALC at 0x3FD87 | Confirmed | [static] Five two-point curves plus separate middle references at 3FD9B. |
| SWR at 0x3FDA5 | Confirmed | [static] Five four-u16 records and derived coefficients. |
| RX gain at 0x3FE0C | Confirmed | [static] Four three-byte groups. |
| PA bias at 0x3FE24 | Confirmed | [static] FINAL values there, DRIVER at 3FE29. |
| Tracking filters at 0x3FE7E | Refuted as the record start | [static] Starts 3FE7A; 3FE7E is its third VHF point. |
| Touch at 0x3FF30 | Confirmed | [static] Sixteen-byte coordinate record, separate validity marker. |
| REFV on P8_14 | Confirmed | [static] Mux writes and SM p.45. |
| REFV uses PWM2G | Refuted | [static] PWM1G; registers FCFF50E0–EE. |
| REFV driven from per-radio EEPROM trim | Confirmed, with qualification | [static] Factory 3FE18 seeds user 39330 on reset; [emulator] normal output selects user, service output selects factory. |
| KI0–3 PA0/PA1/PC4/PC5, ADC0/1/14/15 | Confirmed | [static] Scan, packer, SM pin labels. |
| FP_* PA8/9/10, USART1 four BE bytes then strobe | Confirmed, with qualification | [static] PA10 is GPIO; transmitted frequency is normalized above 25 MHz; USART is synchronous 2 Mbaud. |
| RDS/TDS PA11/12 | Confirmed | [static] GPIO outputs, SM. |
| BKLV PA15, TIM2 CH1 | Confirmed | [static] AF5 and timer/CCR1 setup. |
| TEMP_PWS PB2 | Confirmed | [static] GPIO output. |
| SPI1 PB3–5 and SCACK PB7 | Confirmed pin set, qualified modes | [static] AF0 peripheral routes; handshake/data pins change modes as described above. |
| SCTXS PB6 | Confirmed | [static] GPIO input reads. |
| PCK/PDAT/PLSTB PC9/10/11 | Confirmed | [static] GPIO shift/latch sequence and SM. |
| RESPL PC12 | Confirmed | [static] GPIO output and SM. |
| SCTRG PC13, EXTI13 | Confirmed | [static] Port-C EXTI selection, falling edge. |
| XFCK PC15 | Confirmed | [static] GPIO input reads and SM. |
| BT_TEST/BTHOP PH0/PH1 | Confirmed | [static] GPIO mode/writes and SM. |
| All 25 releases carry an identical aux2 update | Qualified | [static] E images identical; J aux2 update records absent. |
| Second string identifies bootloader or hardware | Not found | [static] Fixed 101E00 report constants; lower-loader literal is 0.00-000. |
| STM32 reads PHOTOL | Refuted | [static] Main ADC0 supplies the light reading; sub receives CCR1. |

## Reproduction and limits

Local only; no radio, Pi, RF output or external driver source was used.
QEMU v11.1.1 was extracted from the provided cache and built locally with
the repository patches. Missing GLib/pixman development packages were
extracted into ignored `private/out/deps` for the build; no repository build
files were changed. Private decoded images, exploratory scripts and numeric
traces remain under ignored `private/out/` and `private/ic705/out/`.

```sh
python3 machines/ic705/tools/build_flash.py \
  --dat private/ic705/705E140.dat --out-dir private/ic705
python3 machines/ic705/tools/cal_ref_check.py
PATH=.venv/bin:$PATH machines/ic705/tools/regress_boot.sh
```

**[emulator]** Both checks passed. Boot regression retains the existing screen
hash `93441cb9dc7940d545ce79f1ccaf7c9aa2cf094cbd53becb1840a6d86f44dd1d`.
The current sub model is a protocol model; the STM32-specific executions above
are isolated Unicorn routine runs, not a full STM32 peripheral emulation.
Unresolved identification is stated explicitly: the second version's named
component, every factory-identification byte, RX gain's third adjustment slot, and
the global drive multiplier's exact service-label/gate interpretation.
