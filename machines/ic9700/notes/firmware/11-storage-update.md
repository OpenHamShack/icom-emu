# 11 - SD card, file formats and firmware update (IC-9700 main CPU)

Study of 9700E150 (main 1.50, `AVSX3913 V5.43-E00`) and SQ6EMM's v14, both loaded at
0x20005000, ARM mode unless noted. Tags: **[C]** confirmed (code read, and for the .dat
format also re-implemented in Python against all three domains of 1.50-E, 1.50-J, 1.02-J and
9700_v14.dat), **[I]** inferred, **[U]** unknown. No Icom bytes here; the machine-readable list of
every function and global is private: `private/ic9700/re/11-storage-update.json`
(240 functions, 35 data items). Scratch, scripts and disassembly listings:
`scratch/fwstudy/11-storage-update/` (git-ignored).

This builds on bring-up gates 9, 11, 13-16, 20-22 and SQ6EMM's `IC9700_FLASH_LAYOUT.md`. Two
earlier statements are corrected here (section 12).

## 1. Overview

```
 UI (SD menu screens 0x200da000-0x200e0400, fw update UI 0x200ddc0c)
   |  sd_req_*()  -> sd_ctx.cmd (0x20410254+0x5c), release semaphore
   v
 SD service task  sd_task_main 0x20061eec  -- jump table 0x20061f20, cmds 0x01..0x36
   |   firmware updater (0x2005b000-0x2005f860) | ICF settings (0x2005a5b0-0x2005b57c)
   |   unit bootloader links: front CPU on SCIF4, sub CPU on SCIF3
   |   SPI flash: IC181 on SPIBSC0 (0x3FEFA000), IC331 on SPIBSC1 (0x3FEFB000)
   v
 GR-FILE request layer  fs_* wrappers 0x201d8634..0x201d8ef4 (26 opcodes, 0x01-0x1A)
   |  request ring 0x2052247c -> FS tasks "FS_TK"/"FS_CTL"
   v
 GR-FILE FAT core (0x201c0000-0x201d8000; FAT12/16/32, LFN)   devices "sd2a" (SD), "us0a" (USB)
   v
 grpdev_sd_* 0x201d400c.. -> Renesas "RZ/A1 SD Driver Ver4.01" (0x202da000-0x202e1000)
   v
 sddev_* target layer 0x20107000-0x20108400 -> SDHI0 0xE804E000, IRQ 302/303/304, DMAC1
```

- **File system: not FatFs.** It is Grape Systems' GR-FILE [I]: every diagnostic carries the prefix
  `GRP_FS:` or `FAT:` with `dev 0x%x` arguments, it runs as two RTX tasks named `FS_TK` and `FS_CTL`, and
  device names follow Grape's convention (`sd2a`, `us0a`). The image also holds the literal string
  "GR-FILE" at 0x203c6390, next to the FS task's handler table 0x203c6520 (27 slots: index 0 plus
  opcodes 0x01-0x1A), which is the strongest single piece of evidence (verifier). The API is asynchronous: each call queues a
  0x34-byte request and returns a request id, and the caller then waits on it [C].
- **SD driver:** the Renesas sample driver, identified by the string "RENESAS RZ/A1 SD Driver Ver4.01".
  The API is called with port 0 and SDHI0 base 0xE804E000 [C].
- **Drive letters:** `C:` is the SD card. `U:` is USB mass storage; its paths are in the tables, but the
  9700 has no USB host port, so it is probably inherited from shared code [I].

## 2. Call graphs of the main paths

**Firmware update** (UI state machine `fwupd_ui_step` 0x200ddc0c, state byte 0x2041073c) [C]:
```
0x39 sd_req (cmd 0x35) -> fwupd_scan_factory_dir 0x2005e7bc
0x3b sd_req_fw_check   (cmd 0x26) -> fwupd_check_header 0x2005e8c0
0x3c ok -> precautions / file list ... YES
0x3d sd_req_fw_check again; error -> popup 0x94 ("invalid data") + beep
0x3f sd_req_fw_verify  (cmd 0x27) -> fwupd_verify_md5 0x2005ef20      (popup 0x62 "checking")
0x41 sd_req_fw_write   (cmd 0x0b) -> fwupd_write_all 0x2005f860       (popup 0x9d, time ctx+0x26)
       fwupd_write_all:
         sf0_write_sr_cr_quad 0x2005f7b4
         fwupd_flash0_update_region 0x2005bad8 (bootstrap 0..0x10000, then rest -> inactive slot)
             -> sf0_enter_spi_mode / sf0_erase_range / sf0_program / sf0_enter_xip
         [stage 2] sub_cpu_update 0x2005dca4 (SCIF3)          UI popup 0x9e, time ctx+0x28
         [stage 3] ic331_take_bus, sf1_init_clear_sr, fwupd_ic331_write 0x2005c42c   popup 0xa0
         (if marker pending) fwupd_write_slot_marker 0x2005ba3c ; (+ ID result 2) fwupd_erase_slot 0x2005c6e0
         [stage 4] front_cpu_update 0x2005cc58 (SCIF4)        popup 0x9f, fixed 160 s
0x42 result poll; error -> fwupd_error_popup 0x20058028 (0xa2 / 0xa6 / 0xa7)
     ok -> 0x2041065f = 1, 0x20410660 = 1|2
0x43 popup 0xa1 (done), 20 ticks; 0x45/0x46 if the front unit was rewritten: cmd 0x2e (run frame)
power loop 0x20068aac: 0x2041065f set -> wdt_reset 0x20068478 / wdt_reset_sysc 0x20068420
```
**Load Setting:** `sd_req_load_setting` (cmd 9) -> `icf_load` 0x2005aae8 -> `icf_read_line`,
`icf_etcdata_decode`, `icf_apply_record`, map-rev upgrade fns. The changes are committed after the
restart by `settings_migrate_from_rev` 0x2005b524 / `icf_commit_image` 0x2005b34c (called from boot
0x20068250) [C for the calls, I for the ordering after restart].

**Save Setting:** cmd 7/8 -> `icf_save_prepare` 0x2005af9c -> `icf_save` 0x2005b01c ->
`icf_build_header`, `icf_make_record` (0x200244bc), MD5 [C].

**Card insert:** SDHI card-detect -> `sd_cd_callback` 0x20036bcc -> `sd_card_task` 0x20036c18
(1000 ms debounce) -> `sd_insert_handler` 0x201d41f4 -> `grpdev_sd_mount` -> `sd_mount(0,0xC7,0x00100000)`
-> `sd_make_folder_tree` 0x200592bc [C for the chain; I for the debounce role].

## 3. The .dat update file [C]

Layout (all little-endian). Verified with Python on 1.50-E, 1.50-J, 1.02-J and 9700_v14.dat: the
lengths add up exactly and all MD5s match.

| Offset | Size | Field |
|---|---|---|
| 0x00 | 4 | magic 33 99 11 33 |
| 0x04 | 8 | front-CPU version ("2.00-000" in every release) |
| 0x0C | 8 | sub-CPU (SCIF3 unit) version, e.g. "2.10-E00"; **all zero in J files** |
| 0x14 | 4 | DV-DSP version, e.g. "3.62" |
| 0x18 | 4 | FPGA version, e.g. "3.27" |
| 0x1C | 4 | main-domain length (0x800000, must be <= 0x800000) |
| 0x20 | 4+4 | aux1 encoded / decoded size (0x3986 / 0x8000; 0/0 in J) |
| 0x28 | 4+4 | aux2 encoded / decoded size (0x4d3 / 0x508; 0/0 in J) |
| 0x30 | 4+4 | big encoded / decoded size (e.g. 0x6e3f86 / 0x8d455c) |
| 0x38 | main | main domain: bootstrap 0..0xFFFF + slot image (scrambled, not LZSS as a whole) |
| +main | 16 | MD5 of the *encoded* main domain |
| ... | a1+a2 | aux1 (LZSS) followed by aux2 (LZSS), one scrambler run across both |
| ... | 16 | MD5 of encoded aux (all zero in J files, which never check it) |
| ... | big | big domain (IC331 image, LZSS) |
| ... | 16 | MD5 of encoded big |
| end-0x12 | 8 | main version, e.g. "5.43-E00" (descramble key source) |
| end-0x0A | 8 | "1.00-000" in every release (selects the time estimate, below) |
| end-0x02 | 2 | model 39 13 (0x1339) |

**Scrambler** (`fwupd_descramble` 0x2005ba94; state 0x20410370): `out = in ^ (fb + ctr)`, then
`fb = out`, `ctr++`, with ctr starting at 0x0D for each domain. The initial `fb` is the byte sum of an
8- or 4-character string from the file itself:
- main: the trailer version string (1.50-E: 0x9c, matching `initial_feedback` 156 in manifest.json);
- aux: the sub-CPU version field (0x93 for "2.10-E00");
- big: the **FPGA** version field (0xca for "3.27").

The DSP version's sum is computed and stored (key[4]) but not used. SQ6EMM's "KEY 0x2b" is the same
thing seen from the other end (0x38 - 0x0D).

**LZSS:** Okumura, a 4 KiB ring zero-filled with r = 0xFEE, flag byte LSB first with 1 = literal, and a
reference of 12-bit position plus a 4-bit length + 3 (`lzss_init` 0x2005c704 / `lzss_decode` 0x2005c73c;
streaming variant 0x2005bc54/0x2005bc80 for IC331).

**Image ID lock** (`fwupd_check_image_id` 0x2002622c): the 16 characters at decoded main-image offset
0x40 must equal either the running image's ID or the universal ID "7UY80CILDA8G3JO2".
- E images carry "JEBA88IP1BQAY3AV" and J images "Q70RBTXTFUZ0LTF2", in all 31 releases. So an E file
  is refused on a J radio and the other way round.
- Exact order (verifier, 0x2002622c): new ID == universal -> 1 (accept); else new ID == running ID ->
  1; else running ID == universal -> 2 (accept **any** new ID); else 0 (reject, -14). So a radio running
  a universal-ID image accepts E and J files alike [C].
- Result 2 makes the updater **erase the old slot** (`fwupd_erase_slot`, 0x7F0000 bytes) after the
  install, but only on the deferred-marker path: the erase sits inside the "marker still pending"
  branch at 0x2005fffc, so it is skipped when the bootstrap changed (marker written early) and when the
  new bootstrap's marker string is non-standard [C]. Purpose probably factory or service images [I].

**Unit version checks** (`fwupd_check_header`). The front CPU is compared with front registers 7..12
formatted "R7.R8R9-R10R11R12", and the others with version table 0x204799dc: SCIF3 unit +0, DV DSP
+0x2a, FPGA +0x10.
- A field is first checked against a charset bitmap: digits `.` `-`, plus `A E J P S` for the SCIF3 field.
- **Any difference, not only "newer", flags a unit for rewriting** (ctx+0x18 front, +0x17 sub,
  +0x19 DSP, +0x1a FPGA), so downgrades are allowed [C].
- On a J unit whose slot+5..7 is not "JSP", the SCIF3 field is skipped (`fwupd_region_has_subcpu`
  0x2005d7a4).

**Errors:**
- -14 (0xFFFFFFF2): bad magic or model, ID mismatch, MD5 mismatch, unit-link failure;
- -19: a short read or seek, or an invalid version-field charset;
- -24: front-unit update failure.

The UI maps -24 to popup 0xa6, -25 to 0xa7 (source of -25 [U]) and anything else to 0xa2. An error in
check or verify gives popup 0x94, which the earlier emulator screenshots show as "invalid data" [I].

**Time estimates** shown on the progress screens (seconds) [C values, I meaning]:
- main: 210, or 410 if the trailer's second field is not "1.00-000";
- sub CPU: 110;
- DSP / FPGA: 10, plus 110 if the DSP is rewritten, plus 400 if the FPGA is;
- front CPU: 160.

Progress for the bar is ctx+0x68, 0..255.

## 4. Where each part is written

| Part | Destination | Method | Tag |
|---|---|---|---|
| bootstrap (main domain 0..0xFFFF) | IC181 0x000000 | compared per 64 KiB, rewritten only if different (single copy) | C |
| slot image (main domain 0x10000..) | IC181 0x800000 if running A (0x204107f1 = 1), else 0x010000 | compare-before-write per 64 KiB | C |
| slot marker | IC181 0xFF0000, 16 B | erase 64 KiB sector + program; the value is copied from the **new bootstrap's** offset 0x4F00 ("SX3913 V0.10-000") for B, 16 x FF for A | C |
| aux2 (1288 B Thumb stub) | SCIF3 sub CPU, RAM loader | streamed scrambled, see 6.2 | C |
| aux1 (32 KiB, STM32 vectors SP 0x20001000) | SCIF3 sub-CPU flash | 256-byte page frames | C |
| big 0x000000-0x03FFFF (DV-DSP boot + firmware) | IC331 | only if the DSP version differs; compare-before-write per 64 KiB | C |
| big 0x040000-end (speech data + FPGA bitstream) | IC331 | only if the FPGA version differs | C |
| front-CPU firmware | front unit over SCIF4 | **not in the .dat**: taken from the new slot at +0x3E0000 (flash 0x3F0000 / 0xBE0000) | C |

Ordering inside `fwupd_write_all` [C]:
1. Read the main MD5 and the new bootstrap's marker string.
2. WRR SR = 0, CR = 0x02 (quad enable). The code sends opcode 0x01 then one 16-bit data phase holding
   halfword 0x0200; that this is SR1 = 0x00, CR1 = 0x02 assumes SMWDR0 shifts out its lowest byte
   first, which the unswapped 32-bit page-program writes also require [I for the byte split].
3. If that marker string is not "SX3913 V0.10-000" (a hypothetical loader with a different scheme):
   erase the marker, write the **whole** main domain to 0..mainsize (bootstrap + slot A) and skip the
   marker step.
4. Otherwise write the bootstrap with compare, then the slot. If the bootstrap changed, write the marker
   at once.
5. Check the main MD5 (-14 on mismatch; there is **no read-back verify of the flash**, only of the file
   stream).
6. Sub CPU, then IC331 (its own MD5 check). Then, only if the marker is still pending (step 4 path with
   an unchanged bootstrap): write the marker, set 0x2041065f, and erase the old slot if the ID result
   was 2. Then the front CPU (if its version differs). On the step-3 path neither the marker nor the
   old-slot erase happens here; the restart flag 0x2041065f is then set only by the UI (0x200ddf54) [C,
   verifier].

Each stage first writes `fwupd_stage` (0x20410661) = 2/3/4 and spins until the UI acknowledges with 1.

**Restart:** the power loop (0x20068aac) sees 0x2041065f and resets through the WDT:
- WRCSR = 0x5A5F, WTCNT = 0x5AFE, WTCSR = 0xA55F then 0xA57F;
- variant 0x20068420 (used when 0x20410660 == 2) first writes 0xEF to 0xFCFE0404. That address is the
  CPG's SYSCR2 (on-chip RAM write enable) in the RZ/A1H map, so it probably write-protects one
  on-chip RAM page before the reset [I]; why is [U].

Auto power-on after the reset comes from the EEPROM "was on" flag (gate 21/22).

### 4.1 Running-slot detection [C]
`boot_slot_init` 0x200ec61c compares 0x18FF0000 with "SX3913 V0.10-000" and sets 0x204107f1:
1 = running A, so the target is B. It also records pointers for the running slot's component image
(0x18400000 / 0x18BF0000) and blob (0x187F0000 / 0x18FE0000). `boot_load_graphics_pack` 0x20068364 uses
the same test.

## 5. SPI flash drivers [C]

**IC181 (boot flash, SPIBSC0 0x3FEFA000):** manual SPI mode with SMCMR / SMENR / SMCR, polling CMNSR.TEND
through 0x20408960.

| Op | Command | Notes |
|---|---|---|
| WREN | 0x06 | before every erase / program / WRR |
| RDSR | 0x05 | WIP (bit 0) and WEL (bit 1) polls |
| WRR | 0x01 + 2 bytes | SR1 = 0x00, CR1 = 0x02 (QUAD), once per update (byte split [I], see section 4) |
| SE | 0xD8, 24-bit address | 64 KiB sectors |
| PP | 0x02, 24-bit address | 4-byte SMWDR0 writes to the 256-byte page end; leading all-FF words are skipped |
| read | XIP 0x18000000 | external-address mode restored after each operation: DRCMR = 0xEB (quad I/O read), cache flushed |

**IC331 (config flash, SPIBSC1 0x3FEFB000):** WREN 0x06, RDSR 0x05, WRR 0x01 with SR = CR = 0, SE 0xD8,
PP 0x02, READ 0x03 (32-bit reads, compared in 256-byte blocks).
- Between the command and data phases `sf1_toggle_p2_4` pulses P2_4 twice; why is [U].
- Before writing, `ic331_take_bus` holds the DV DSP (0x2020c850) and the FPGA (CPLD +2 bit 0 =
  nCONFIG low, +0xC bit 7 clear) off the bus. Nothing releases them; the WDT reset follows [I].

## 6. Unit bootloader protocols (sub CPU and front CPU) [C]

Both units are reprogrammed by the main CPU through a small bootloader. The protocols are the same
apart from the transport and the magic.

### 6.1 Common
- Driven by a 24-state machine (ctx+0x10C) stepped about once per system tick.
  - Timer block 0x204aef38: +0xF timeout of 50 ticks, +0x10 delay of 3 or 5 ticks.
  - A timeout in any state gives -14.
- Entry: send an "enter loader" frame, then wait for 0x55. While waiting, the 9-byte magic is resent
  every 3 ticks: "ICOM3913F" (front) or "ICOM3913S" (sub).
- Handshake, main to unit:
  - `00`, expect `00`;
  - `55`, expect `AA`;
  - a code byte **c**, expect `AA`; the scrambler is then keyed k0 = c ^ 0x55, k1 = 0x0D;
  - "0.00-000" (8 bytes), expect `AA`.
- Loader: send its length as 2 bytes BE and expect each byte echoed. Then send the loader bytes one by
  one, each scrambled by `ulink_scramble` (`out = in ^ (k0+k1); k0 = in; k1++`), at most 256 per tick.
  Expect `AA`.
- Image: decoded into a 32 KiB buffer (0x206a0740, padded with FF), then sent as frames
  `FE FE <cmd> <addr24 BE> <256 data> FD`:
  - bytes >= 0xFA are escaped as `FF, b&0x0F`, and the whole frame is scrambled;
  - each frame is acknowledged with `FB`.
- Pages 0x0000-0x1FFF go first as **cmd 08**. If all are acked FB, the code goes straight to
  0x2000-0x7FFF. On any other reply it falls back and sends 0x0000-0x1FFF again as **cmd 00**, skipping
  blank (all-FF) pages.
  - Then 0x2000-0x7FFF are sent with cmd 00, blank pages skipped.
  - cmd 08 = "write if different / verify" and cmd 00 = "program" [I].
- Finish: `FE FE 01 <sum16 BE over 0..0x7FFF> FD`, expect `FB`. Then, if requested, the run frame
  `FE FE 0F 00 FD` (scrambled).

### 6.2 Sub CPU (SCIF3 unit, STM32F030 [I]) - `sub_cpu_update` 0x2005dca4
- Transport: SCIF3, clock-synchronous, polled.
  - The gate-16 GPIO handshake is used for every block (`slink_send_block` 0x2005d918,
    `slink_recv_byte` 0x2005dab0): wait for P0_5 (CPLD_INT) high then low, P5_5 = request, P5_4 =
    reply waiting, P5_3 switched between TxD3 and GPIO.
  - The normal driver interrupts (GIC 233-236, DMA 56, MTU 159) are masked for the duration.
- Enter frame `FB 02 FE`.
- Code byte: read from the image, where a 16-bit pointer at offset 0x1FFC names a 9-character tag.
  - "P-SCAN ON" = 0x63, "CTCSS AGC" = 0x1E, "MSK TRAIN" = 0x28, anything else = 0x0A.
  - E1.50's aux1 has the tag "CTCSS AGC" at 0x0FD8, giving code 0x1E.
- Loader = aux2 (0x508 B), image = aux1 (0x8000 B).
- **J releases contain no sub-CPU firmware at all** (header field and sizes zero).

### 6.3 Front CPU (SCIF4) - `front_cpu_update` 0x2005cc58
- Transport: SCIF4 polled (`flink_scif4_*`), SCIF4 interrupts (GIC 237-240) masked.
- Enter frame `FE 00 02 FD` (plain), code byte fixed at 0x1E (k0 = 0x4B).
- Source: a 16-byte header at flash `slot+0x3E0000` {loader csz, loader osz, image csz, image osz} =
  {0x66F, 0x766, 0x2E41, 0x8000} in every release.
  - The loader stream starts at +0x10 and the image stream at +0x4000. The image is the 32 KiB front
    firmware, whose last bytes carry "2.00-000".
  - Its vector table is a list of 16-bit addresses (reset 0x00D8), so the front MCU is probably a
    Renesas RL78 [I].
- Called in two places:
  - from the SD updater only when the header's front version differs from the unit (stage 4; never
    the case in official files);
  - from power-up (`front_cpu_boot_update` 0x2005d658), when `front_version_check` 0x2005c900 finds a
    mismatch. This is the gate-10 "Updating FRONT CPU firmware" screen. That path sends
    `FE 01 01 FD`, `FE 03 <n> FD`, updates from the **running** slot's blob, then restarts.
- **Read-back:** neither unit has a read or dump command in the main CPU's code. Verification is only
  the per-frame FB ack and the final sum16 [C for what main sends; what the unit loaders accept beyond
  this is U].

## 7. SD service task and commands [C]

`sd_ctx` 0x20410254 (layout in the JSON).
- Requests: `ctx+0x5c` = cmd, then the semaphore at ctx+0x58 is released.
- Completion: `sd_poll_result` 0x20058d48 returns the cmd field: 0 = finished OK, -1 = finished with an
  error (code in ctx+0x60), anything else = busy.

| cmd | handler | role |
|---|---|---|
| 01 | 0x20059dbc | create folder tree |
| 07 / 08 | 0x2005af9c + 0x2005b01c | Save Setting (.icf) |
| 09 | 0x2005aae8 | Load Setting |
| 0B | 0x2005f860 | firmware write |
| 0C | 0x200600d0 | open TXT/HTM decode log for viewing (HTML tags stripped) |
| 0D | 0x200602d4 | load screen capture: PNG <= 0x1B800 B, or BMP 0x36..0x5FA36 B (480x272x24 + header) |
| 11 | 0x2006059c | delete file [I] |
| 15 / 16 / 17 | 0x2006085c / 0x20057c08 / 0x20060af8 | format-or-mount [U], capacity update, unmount [I] |
| 18, 19, 1A, 1B, 1C | listing helpers | [I] |
| 1D / 1E / 1F | opendir / readdir / closedir | [I] |
| 20 | 0x20058b48 | delete folder (clear RO attribute, remove) [I] |
| 21 | 0x20058960 | prepare VoiceTx\voicetxN.wav [I] |
| 22 / 23 | 0x20059fd8 | device-level operation on sd2a/us0a [U] |
| 24, 25, 34, 36 | | [U] |
| 26 / 27 | 0x2005e8c0 / 0x2005ef20 | firmware check / MD5 verify |
| 28 | 0x20058ed0 | resolve + stat |
| 29-2D | 0x2005a4b4.. | generic open / write / read / close / lseek for other modules |
| 2E | 0x2005d72c | send run frame to the front unit |
| 2F, 33 | | [U] |
| 35 | 0x2005e7bc | scan `IC-9700\IC-9700_factory\*.DAT` (1.30 and later) |

**FS error mapping** (`sd_map_fs_error` 0x20056a30) [C]. GR-FILE codes around -17930 become small
codes:

| GR-FILE | app |
|---|---|
| -17930 | -6 |
| -17937 | -7 |
| -18051 | -20 |
| -18050 | -21 |
| -17943 | -15 |
| -17931 | -4 |
| -17923 | -2 |
| -17929 | -11 / -12 |
| -17927 | -8 ("exists", used by save to ask about overwriting) |
| -17926 | -1 |
| 0 | 0 |
| anything else | -19 |

**GR-FILE request opcodes** (wrapper address -> name; tags per row in the JSON):
- 01 mkdir [I], 02 rmdir [I], 05 setattr [I];
- 06 opendir [C], 07 closedir [C], 08 getdents [I], 09 readdir [C];
- 0C unlink [I], 0E stat [I];
- 0F open(path, mode, &fd) [C], 10 close [C], 11 read(fd, buf, n, &got) [C], 12 write [C],
  13 lseek(fd, off, whence 0/1/2, &pos) [C];
- 17 fs-info list [I];
- 03, 04, 0A, 0B, 0D, 14, 15, 16, 18, 19, 1A [U].

Open modes seen: 0 = read; 0x8601 = create / truncate / write (returns "exists"); 0x8401 = overwrite;
0x8000 = read (binary) [I].

## 8. Card, folders and files

**Driver bring-up** (boot 0x2006ab88) [C]:
- `sd_init(0, 0xE804E000, 0x20465ca8, 0)`
- `sd_set_buffer(0, 0x20465fc8, 0x200)`
- `sd_cd_int(0, 1, sd_cd_callback)`
- `sd_set_cdtime(0, 8)` (0x202decb8): **not** `sd_set_seccnt` as first written. The function takes a value
  below 15 and writes it to bits 3:0 of SDHI register +0x28 (SD_OPTION, the card-detect time counter
  CTOP); its neighbour 0x202ded18 writes bits 7:4 (TOP, response timeout) and matches the Renesas
  driver's `sd_set_responsetime` [C for the register write; I for the Renesas API name].
- mount with mode 0xC7 and voltage bit 20 (3.3 V). 0xC7 = 0x80|0x40|0x04|0x02|0x01; reading it as HW
  interrupt + DMA + high-speed is [I], and the meaning of bits 2 and 7 against the Renesas header was
  not checked [U].
- The partition comes from the MBR (`grpdev_sd_open` 0x201d403c).
- SD IRQs 302/303/304 at priority 0x18; STBCR12 (0xFCFE0444) gates the module.

**Folders** (`sd_make_folder_tree` 0x200592bc, path table 0x202ef9b4) [C]:
```
IC-9700\  Setting  Capture  VoiceTx  Voice\yyyymmdd  Decode\Rtty  Reply  QsoLog  RxLog
          Csv\RptList  Csv\YourMemory  Csv\GpsMemory  RptMoni
          Picture\Private\Rx  Picture\Private\Tx      (DV picture; presence on 9700 [I])
          IC-9700_factory (read only, 1.30+)   Apps (v14 only)   *.dat (update files, any 8.3 name)
```
Other paths in the image: `Csv\MemoryCh`, `Csv\ScanEdge` (CSV type table 0x2002ffec) and
`Picture\Private\{Tx,Rx}\{Tx,Rx}HistNNN.dat` [I].

**File types and formats:**

| File | Format | Code | Tag |
|---|---|---|---|
| `Setting\*.icf` | text, see 9 | icf_save / icf_load | C |
| `Capture\20yymmdd_hhmmss.png` / `.bmp` | PNG via libpng 1.6.12 + zlib 1.2.8; BMP 24-bit 480x272 | name 0x200e3d44; viewer 0x200602d4; encoder location U | C name/limits, I BMP depth |
| `Voice\yyyymmdd\yyyymmdd_hhmmss.wav`, `VoiceTx\voicetx1..8.wav`, `Reply\reply.wav` | RIFF/WAVE, fmt, data, LIST/INFO (INAM, ICMT, identification "IC-9700 Voice Recorder Data" / "IC-9700 Voice TX Data") | 0x200f6194, 0x200f64bc, 0x200f6678 | I (audio agent) |
| `Decode\Rtty\*.txt` / `.htm` | text log with an "IC-9700 RTTY Decode 20YY/MM/DD" header; HTML with font/body tags | viewer 0x200600d0 | I |
| `QsoLog\*.csv`, `RxLog\*.csv` | CSV (column names in table 0x203df5c0-0x203dffa0) | 0x200b0a04, 0x200415a8 | I (D-STAR agent) |
| `Csv\RptList`, `YourMemory`, `GpsMemory` | CSV import/export; header names such as Group No, Name, Sub Name, Repeater Call Sign, Gateway Call Sign, Gateway IP Address, Frequency, UTC Offset | 0x2002ffec | I |
| update `*.dat` | section 3 | | C |

The directory lister filters on the extensions WAV, ICF, DAT, BMP, PNG, TXT, HTM, JPG, CSV
(`sd_list_files_by_type` 0x20056fa4).

## 9. Settings file (.icf) [C]

A text file with CR LF line ends:
```
39130001                 model 0x3913 + format 0x0001 (checked on load)
#Comment=
#MapRev=<n>              7 = current layout; lower = older layout (Save Form)
#EtcData=<8 hex>         option bits from 0x204103ef + 3-bit parity
<74 hex chars>           record: BE32 offset, 0x20, 32 data bytes     (one line per 32 bytes)
...
#CD=<32 hex>             MD5( 33 99 11 33 39 13 || all record bytes )
```
- **Data:** an image of the radio's *logical EEPROM*, 0x00000..0x39200 (233,984 bytes), held in SDRAM
  at 0x0c2675c0. The five settings blocks of gate 22 sit at their EEPROM addresses inside it
  (0x33180, 0x33A80, 0x33F80, 0x34E00, 0x37200, plus 0x38EC0 for 0x2CE bytes). Logical 0x3315B holds the
  map-rev byte.
- **Load** checks the first line, parses the # lines, decodes each record and accepts it if len <= 0x20
  and len == bytes-5, clipping to the map size. It then compares the MD5 and runs the upgrade function
  for each older revision up to 7.
- **Cross-radio checks:**
  - model 0x3913 + format 1;
  - EtcData parity; its 5-bit field (bits 18-22) must be < 16 and is stored at 0x20410094 [I meaning:
    destination/option code];
  - there is no E/J or serial check.
- Then "COMPLETED! Restart" (manual).
- **Map-revision table** 0x202efa38, 7 entries of 0x1C bytes:
  - fields: {signature, rev, image size, upgrade fn, export fn, read-EEPROM fn, boot-migrate fn};
  - signatures "SX3913 V2.92 / V3.62 / V3.91 / V4.62 / V4.72 / V4.92 / V5.41";
  - sizes 0x37400 (revs 1-3), 0x37800 (rev 4), 0x39200 (revs 5-7).
- The same table migrates the EEPROM after a firmware upgrade: `settings_detect_old_layout` reads the
  EEPROM signature at 0x3FCC0.
- Save Form: the setting at 0x204811ab+0x44E picks MapRev = 7 - value, i.e. saving for older firmware.
- History: the multi-revision table first appears in 1.31; before that only 1-2 signatures are present
  [I, from signature counts per release].
- An unreferenced legacy packer (0x20057de8, sum16 + XOR 0x55) remains in the image [I].

## 10. Differences in v14 and across versions

- **v14:** none of the code or tables in this subsystem changed. Byte-diffs of the SD module, GR-FILE,
  SD driver, SD UI, slot init, ICF, CSV and unit-update ranges are all zero.
  - Its .dat has the same header, keys, unit versions and image ID as E1.50.
  - The only differences on the update path are the bootstrap (which `fwupd_flash0_update_region`
    rewrites because it differs, so the marker is written immediately) and the main image.
  - v14 adds `C:\IC-9700\Apps\ICAPRT.BIN` loading (Thumb code near 0x202f6c00: header, size, CRC and
    table checks, "other firmware") through function pointers; covered by 13-v14-icap.
  - 0x200d9090, which the update UI calls to change screen, is hooked in v14 (4-byte patch). It is not
    specific to storage: 40 call sites across the UI use it, and 13-v14-icap names the hook
    `menu_item_id_hook_a` (0x2040e08c). The other v14 patch words near this subsystem, 0x20025bd4 and
    0x200261b8, are TX/transverter hooks, not storage [C, verifier byte-diff].
- **Across all 31 official releases** (scripts `vers.py`, `datcheck.py`):
  - same bootstrap marker string and same "1.00-000" trailer field;
  - same front-unit header (front firmware 2.00-000 never changed);
  - E/J image IDs constant;
  - J files never carry sub-CPU firmware;
  - the factory-folder scan arrived in 1.30;
  - ICF map revisions grew from 1.31 (6) to 1.40 (7) to 1.50 (8 signatures including the running
    one).

## 11. Constants and limits

- **.dat:** main <= 0x800000. The header decode reads 0x10088 B and the marker check 0x4F10 B. Files
  are read in 0x8000-byte (MD5 pass) and 0x10000-byte (write pass) chunks.
- **SD transfers:** the driver buffer is 0x200 B. The sector count per transfer is not set at boot (the
  call earlier read as `sd_set_seccnt(0, 8)` sets the card-detect time); limit [U].
- **ICF:** total 0x39200 B, 32-byte records, header line limit 0x51 chars.
- **Capture limits:** PNG <= 112,640 B, BMP <= 391,734 B.
- **Unit links:** 32 KiB images, 256-byte pages, 8 KiB first region, 50-tick timeout, magics
  ICOM3913F / ICOM3913S, codes 0x63 / 0x1E / 0x28 / 0x0A.
- **Slot layout:** marker at 0xFF0000, slot size 0x7F0000, B at 0x800000, front blob at slot+0x3E0000.
- **IC331 split** at 0x40000 (DSP below, FPGA above).

## 12. Corrections to earlier notes

- **Gate 11:** 0x2005c97c is the *encoder* for bytes sent to the unit bootloaders (plaintext-feedback
  autokey, keyed per image), not a payload decoder. The front unit is updated from the main flash
  blob, not from the .dat.
- **Handover section 2:** the key is now [C], and there are three keys (trailer, sub-CPU field, FPGA
  field). The aux1/aux2 parts are the SCIF3 sub CPU's image and RAM loader, not the front CPU's.
- **Gate 21:** "compares the header's unit versions with what is installed" is now [C]. The compare is
  for inequality, so downgrades also rewrite the units.

## Open questions

- Semantics of GR-FILE opcodes 03, 04, 0A, 0B, 0D, 14, 15, 16, 18, 19, 1A, and the exact open-mode
  bits.
- What the unit bootloaders do with cmd 08 versus cmd 00, and whether they support reading back; the
  loaders themselves (aux2, and the front loader at slot+0x3E0010) would answer it.
- Which RL78 part the front CPU is, and whether its first 8 KiB is a protected boot cluster.
- Purpose of the P2_4 pulses on SPIBSC1, and of the 0xEF write to SYSCR2 (0xFCFE0404) before one
  WDT-reset variant.
- Source of error -25 (popup 0xa7), and the exact text of popups 0x9d-0xa7 (UI agent).
- Where the PNG/BMP capture is encoded and written (libpng write calls from the GUI task).
- Meaning of the EtcData 5-bit field (0x20410094) and option bits 0x204103ef.
- cmd 0x15 / 0x22 / 0x23 (format versus device-level write) and the "Picture" folders on a 9700.
- Emulator check not done in this pass: the universal-ID path (erase old slot), the DSP/FPGA IC331
  rewrite, and the sub-CPU / front-unit bootloader dialogue (would need loader stand-ins).

## Verification

Skeptic pass (second agent), by independent disassembly (own capstone helper) of every cited
address plus an independent Python decoder of the .dat (written from the code, not from the first
agent's scripts) run on 9700E150.dat, 9700_v14.dat, 9700J150.dat and 9700J102.dat. Emulator not used.
Scratch: `scratch/fwstudy/11-storage-update-verify/`.

**Key claims (19):**

| # | Claim | Verdict |
|---|---|---|
| 1 | GR-FILE, not FatFs; async request wrappers | Confirmed. Wrappers fill a 0x34-byte request and call 0x201d8580, which assigns an id (+0x100 counter) and pushes the bytes into ring 0x2052247c via 0x201d560c. A literal "GR-FILE" string at 0x203c6390 was found and added. "27 opcodes" corrected to 26 (0x01-0x1A); the handler table has 27 slots. Tag stays [I] for the vendor name. |
| 2 | Renesas SD Driver 4.01, sd_init/sd_set_seccnt 8/sd_mount 0xC7 | **Partly wrong.** String, sd_init(0,0xE804E000,..), sd_set_buffer, sd_cd_int and sd_mount(0,0xC7,0x100000) confirmed. 0x202decb8 writes SD_OPTION bits 3:0 (card-detect time), so it is `sd_set_cdtime(0,8)`, not `sd_set_seccnt`; "8 sectors per transfer" removed. The 0xC7 bit decoding is incomplete and stays [I]/[U]. |
| 3 | Three keys = byte sums (trailer / sub-CPU field / FPGA field), ctr 0x0D, fb=out | Confirmed in code (0x2005eb88, 0x2005ec28, 0x2005ecc8, 0x2005ed74; copies at 0x2005fb4c, 0x2005fda8, 0x2005ff94) and in Python: the big domain decodes to exactly 0x8d455c bytes only with the FPGA key; the DSP and aux keys fail. |
| 4 | MD5s cover the encoded bytes | Confirmed: all three MD5s match the raw bytes for both E files and both J files (J aux MD5 is zero); 0x2005ef20 calls no descrambler. |
| 5 | Image-ID lock E/J; universal accepted; old slot erased | Lock and IDs confirmed (decoded image +0x40 in all 31 flash.bin files). **Overstated** on the erase: result 2 also accepts any ID, and the erase only happens on the deferred-marker path. Section 3 and 4 corrected. |
| 6 | Inequality, not newer-than | Confirmed (memcmp != 0 -> flag 1 for ctx+0x17/0x18/0x19/0x1a). |
| 7 | Per-64K compare, erase D8, program 02, no read-back | Confirmed (0x2005bad8 memcmp against XIP 0x18000000 \| addr before erasing; no compare after programming; short last chunk padded with FF). |
| 8 | Marker from new bootstrap 0x4F00; non-standard -> whole domain to 0 | Confirmed, with an added detail: on that path no marker is written later and no old-slot erase happens. |
| 9 | WRR SR1=0 CR1=0x02 once per update | Command sequence and single caller (0x2005fc50) confirmed; the SR/CR byte split depends on SMWDR0 byte order and is now [I]. |
| 10 | IC331 split at 0x40000 by DSP/FPGA flag, compare-before-write, bus taken first | Confirmed (0x2005c620-0x2005c660; 0x2005bf54 calls 0x2020c850, clears CS2+2 bit 0 and +0xC bit 7). |
| 11 | aux = SCIF3 sub-CPU firmware + loader; J has none | Confirmed (SCIF3 0xE8008800 in slink_*; aux1 32 KiB with SP 0x20001000, aux2 0x508 B; J sizes and MD5 zero). |
| 12 | Front firmware from slot+0x3E0000, identical everywhere | Confirmed: 0x20060074 (new slot) and 0x2005d6f0 (running slot); the 16-byte header and the whole blob hash the same in all 31 flash.bin files. |
| 13 | Unit bootloader protocol | Confirmed in 0x2005cc58: 55/AA steps, code 0x1E with k0=0x4B k1=0x0D, "0.00-000", cmd 08 pass over 0..0x1FFF with fall-back to cmd 00 on a non-FB reply, blank-page skip only in cmd 00 passes, sum16 over 0..0x7FFF, frame builders as described (escape >= 0xFA). |
| 14 | Sub-CPU code byte from 9-char tag | Confirmed (0x2005dc1c strings at 0x202efafc/06/10; pointer at image+0x1FFC; E1.50 aux1 tag "CTCSS AGC" at 0xFD8). |
| 15 | .icf format | Confirmed: header bytes "39130001" (0x2005a710), 37-byte record {BE32 offset, 0x20, 32 data} (0x200244bc), MD5 seed 33 99 11 33 39 13 (0x202ef9ac, length 6), map-rev byte at 0x3315B. |
| 16 | 7-entry map-rev table | Confirmed by walking 0x202efa38: 7 entries x 0x1C, revs 1-7, signatures V2.92..V5.41, sizes as stated; rev 7's export fn is NULL. |
| 17 | WDT reset after update | Confirmed (0x20068bb0 -> 0x20068478 or 0x20068420 when 0x20410660 == 2; values as stated). The UI (0x200ddf54) also sets 0x2041065f. |
| 18 | v14 changes nothing in storage | Confirmed by byte-diff of SD module, GR-FILE, SD driver, SD UI, slot init, ICF, map-rev fns, WAV writer, WDT, boot SD init. 0x200d9090 hooked; reworded as a shared screen-switch function. ICAPRT.BIN strings at 0x202f7047.. confirmed. |
| 19 | Capture limits and names | Confirmed (0x20060380 <= 0x1B800, 0x200603a0/ac 0x36..0x5FA36; 0x20035b58 builds "\\20" + yymmdd + "_" + hhmmss, extensions at 0x2030e819). |

**Tables checked:** the .dat header (Python, four files); the map-rev table 0x202efa38; the FS handler
table 0x203c6520 (27 slots) and wrapper opcode stride; the SD command jump table 0x20061f20 (bound 0x37;
cmds 0x09, 0x0B, 0x0D, 0x26, 0x27, 0x35 resolve to the stated handlers); the version charset bitmaps
0x202efb1a / 0x202efb3a (decoded: `-.0-9` and `-.0-9AEJPS`); the ICF record layout.

**Random sample of JSON functions (22):** sd_dir_exists, grpdev_sd_read, grpdev_sd_open, sddev_int_wait,
sddev_int_callback, fs_ring_put, sd_cmd17_unmount, sd_cmd20_delete_folder, sd_cmd21_voicetx_prepare,
front_cpu_boot_update, front_cpu_update, sd_update_capacity, sd_cd_callback, sf1_pins_init,
sd_ext_match, sd_name_has_ext, sd_req_fw_check (and the neighbouring verify/write requests),
sd_init, sd_cd_int, sd_mount, sd_fs_wait_map, fwupd_region_has_subcpu. All consistent with their
roles except: `sd_set_seccnt` (renamed `sd_set_cdtime`), and `sd_name_has_ext` 0x20056f54, which is a
plain boolean wrapper of `sd_ext_match`; the 0x2042e020 reference belongs to the next function
0x20056f74 (added as `sd_listing_clear`). Not checked: sd_cmd22_23_dev, sd_listing_sort and
sd_voice_folder_count (left as tagged).

**Not re-checked (left as written):** time estimates, error mapping table of `sd_map_fs_error`, the ICF
load acceptance rules and EtcData parity, folder table contents, CSV/WAV/RTTY file formats (other
agents' areas), version history of the map-rev table and factory folder.

<!-- synthesis-notes:start -->
## Synthesis notes (15, cross-study)

Added by the synthesis pass. See README.md for the whole-firmware view.

**Incoming cross-references**
- 01-boot-rtos: system_reset_wdt 0x20068478 ends a firmware update; the v14 loader ignores POWER after a watchdog reset; the main app records its running slot in boot_info 0x204107f0.
- 02-interrupts-drivers: SDHI0 ISRs 0x202dc078/0x202e078c, DMA ch7, SPIBSC0/1 program/erase 0x2005b5e8-0x2005c2fc, P9_1.
- 03-ui-screens-strings: update screens, dialogs 0x9d-0xa7, update caution pages near 0x20334be2; gfx_pack_load 0x20068364 uses the slot marker 0x18ff0000 and slot bases 0x18010000/0x18800000.
- 05-settings-eeprom-cal: SD settings save/load 0x200247e4, 0x200dd4c8, 0x20022ad8; clone image chunking 0x20023020/0x200233d8/0x200246a8.
- 07-audio-dsp: recorder engine and SD writer 0x2009fc00-0x200a6500, SDRAM rings 0x0c2e3600-0x0c52531c.
- 09-dstar-dvdsp: CSV engine 0x2002c800-0x20030400, RxLog 0x200415a8, QsoLog 0x200b0aa8.
- 12-front-usb-io: front firmware at flash 0x3f0000/0xbe0000 (slot +0x3e0000) and the update path 0x2005dca4.
- 13-v14-icap: the ICAPRT.BIN loader (Thumb, 0x202f6c10) uses the file wrappers 0x201d8b2c.. (13 calls them FatFs; see below).

**Open questions answered elsewhere**
- P2_4 pulses on SPIBSC1: 08 shows P2_4 pulsed low then high before the FPGA configuration read from IC331, so it is the FPGA (re)configuration line [C pin, I name].
- The 0xEF write to 0xFCFE0404: SYSCR2, which write-protects on-chip RAM page 4 before that watchdog reset (02, 14) [C register, U reason].

**Conflicts resolved**
- File system: 13-v14-icap calls the wrappers "FatFs"; this doc identifies GR-FILE (GRP_FS/FAT diagnostics, a literal "GR-FILE" string). GR-FILE is used in the README.
<!-- synthesis-notes:end -->
