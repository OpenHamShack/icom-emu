# Backing up the IC-9700 EEPROM on stock E1.50

Question: can stock firmware (E1.50) back up the radio's 256 KiB EEPROM — including
calibration — without installing any new image? Investigated by static analysis of
E1.50 main (`private/ic9700/out/main.bin`, load 0x20005000, ARM) and on the
emulator (`machines/ic9700/tools/panel.py serve --civ-usb`).

**Short answer: no for *calibration* — but Save Setting covers far more than once thought.**
The one stock backup route (SET > SD Card > Save Setting) writes an `.icf` clone image of
logical EEPROM **0x00000-0x391ff — 233,984 bytes, ~89 % of the 256 KiB EEPROM** — which
includes *every* memory (channels, satellite, repeater list, call-sign and GPS memories) as
well as all five settings blocks. It still **excludes** the calibration record (0x3fd00),
the destination/region bytes (0x3fc80/81), the settings signature (0x3fcc0) and the MAC
(0x3fcd0), all of which live above 0x39200. So it is a near-complete *settings-and-memories*
backup, **not** a calibration/identity backup. No stock CI-V command dumps EEPROM; the only
calibration read/write (`1A E6`) exists only inside the hidden adjust mode (route 3), so it
is no backup route either. A full, calibration-included EEPROM image is only obtainable by a
route that reads the chips directly (e.g. the ICAP backup app, not covered here), which needs
code the stock firmware does not run.

This corrects an earlier reading of this note that put Save Setting at "~6.5 %, the five
settings blocks only". That was wrong: it conflated the settings-block descriptor table with
the save payload, and mistook the sub-CPU bootloader magic `ICOM3913S` for the file's
signature. Measured on the emulator (see Route 1 and `scratch/agents/docfix/`): a Save
Setting on stock English E1.50 wrote a 555,801-byte `Set*.icf` whose payload is exactly
0x00000-0x391ff and whose header is the text `39130001`, not `ICOM3913S`.

The EEPROM is four 64 KiB halves on RIIC0 (I2C 0x50..0x53); logical address 0x00000-0x3ffff
maps to physical per gate 22 (`phys = ((L>>6)&1)<<17 | (L>>7)<<6 | (L&0x3f)`). The emulator's
`seed0..3.bin` are laid out like the real IC191/IC192, so any dump route compares byte for
byte against them.

---

## Routes

### Route 1 — SET > SD Card > Save Setting  (the only stock backup)
- **Covers:** an `.icf` clone image of logical EEPROM **0x00000-0x391ff (0x39200 =
  233,984 bytes, ~89 % of the 256 KiB EEPROM)**, taken from the SDRAM clone buffer at
  0x0c2675c0 (`icf_save_prepare` 0x2005af9c -> `icf_save` 0x2005b01c, firmware/11 §2/§9). That
  span includes **all memories** — memory channels, satellite memories, repeater list,
  call-sign and GPS memories — and the five user-settings blocks (descriptor table at
  `0x202ebea4`, five entries, the settings part of the image):

  | logical EEPROM | size | part |
  | --- | --- | --- |
  | 0x33180 | 0x8ec | settings block 0 |
  | 0x33a80 | 0x4f1 | settings block 1 |
  | 0x33f80 | 0xe57 | settings block 2 |
  | 0x34e00 | 0xa53 | settings block 3 |
  | 0x37200 | 0x1c89 | settings block 4 |

  plus one operating-record slot at 0x38ec0 (up to ~0x3918e). The 0x4310-byte settings-block
  total is only the *settings* fraction of the file, not the whole file — the earlier "6.5 %"
  reading mistook that descriptor table for the save payload.
- **File format** (confirmed on the emulator, firmware/11 §9): text, CR LF lines. First line
  `39130001` (model 0x3913 + format 0x0001); then `#Comment=`, `#MapRev=7`, `#EtcData=…`;
  then one record per 32 bytes as `<BE32 offset><20><32 data bytes>` (74 hex chars); last
  record is at offset 0x391e0 and ends with the clone marker `IcomCloneFormat3`. The file ends
  with `#CD=<32 hex>` = **MD5( `33 99 11 33 39 13` || all record bytes (each full
  offset+tag+data record) )** — seed = the `.dat` magic `33 99 11 33` plus the model `39 13`.
  There is **no** `ICOM3913S` signature anywhere in it: `ICOM3913S`/`ICOM3913F` are the
  sub-/front-CPU **bootloader** magics (firmware/11 §6.1), used only when reprogramming those
  units; the earlier note confused them with the save-file signature.
- **Does NOT cover:** everything above 0x39200 — the **calibration record** (0x3fd00; region 3
  below), the destination/region bytes (0x3fc80/0x3fc81), the settings signature (0x3fcc0),
  the MAC (0x3fcd0), the power flags (0x3fb40), the clone marker's live home (0x3a6f0) and the
  format marker (0x3ff80). All verified outside the saved payload.
- **Load Setting** writes the image back over the same 0x00000-0x391ff range (`icf_load`
  0x2005aae8, clipped to the map size), after checking model 0x3913 + format 1, the EtcData
  parity and the `#CD` MD5. There is **no E/J or serial check** (firmware/11 §9): a file from a
  different *model* is rejected, but not one from a different serial or region. It never
  rewrites calibration, destination, signature or MAC, because none of those are in the file —
  which is the point: settings and memories are portable, the radio's identity and alignment
  are not. The LOAD FILE menu offers **ALL**, a **Select** sub-menu (CI-V Address, REF Adjust,
  Network Settings, My Station, DV Gateway Settings, Other Settings & Memories), and
  **Repeater List Only** (load action 11, firmware/03), which restores just the repeater-list
  portion of the file. (REF Adjust here is the settings-block copy of the ref-osc trim, not the
  0x3fd00 calibration record, which no load option touches.)
- **Risk:** low to the radio's alignment (it never writes calibration or identity), but Load
  Setting **does** overwrite all memories and settings, so it is not a "settings only" apply.
- **Evidence:** measured on the emulator — booted stock English E1.50 with a blank FAT32 SD,
  ran MENU > SET > SD Card > Save Setting, pulled the `.icf` and decoded it: payload
  0x00000-0x391ff contiguous (7312 records), header `39130001`, `#CD` MD5 reproduced exactly
  with the seed above, calibration/destination/signature/MAC all outside the file. Scripts,
  screenshots and the decode are in `scratch/agents/docfix/` (not committed; the `.icf`
  carries Icom EEPROM bytes). [C] the coverage, format, `#CD` seed and the exclusions.

### Route 2 — CI-V (documented) — settings read-back, not a dump
- Documented CI-V has no bulk EEPROM read. It can read **individual** settings (1A 05 nnnn),
  memory channels (1A 00), live meters (15 xx: S/PO/SWR/ALC/COMP/Vd/Id), and **one stored
  calibration value**: SET > Function > REF Adjust (`1A 05 0072`/`0073`, 0000-0255 BCD) — the
  reference-oscillator trim. A host could in principle poll every documented item to snapshot
  the *settings*, but nothing reads the calibration tables or a raw EEPROM region.
- **Covers:** user settings + REF Adjust, scattered and slowly, via hundreds of commands.
  Not calibration tables, not a byte image.
- **Risk:** low (reads). **Evidence:** `IC-9700_ENG_CI-V_4.pdf` (meter subs p.~9, REF Adjust
  0072/0073); emulator: `1A 05 0072 -> 1a0500720127` (value 127). [C]

### Route 3 — CI-V undocumented service block (1A D0-E7) — two key-free scalar reads, the rest adjust-mode-gated or dangerous writes
Handlers read from E1.50's dispatch table (`htab 0x202e8f94`; entry = [flags, set-handler,
get-handler, read-validator]). The read path requires flags bit0 set; the validator at
`0x20018f14` returns 0 = "allowed, no key". Verified on the emulator over USB CI-V.

| sub | what it is | reads EEPROM/cal? | guard | emulator |
| --- | --- | --- | --- | --- |
| 1A D5 | read region/destination code (6 nibbles) | no — one shadow byte at `0x204103ec+3` | none | `1ad5000000000000` (region 0) |
| 1A D6 | read internal calibration *measurement* (max of 3 live ADC channels, 0-255) | no — a live sensor value, not stored cal | none | `1ad60000` (0, no analog) |
| 1A E4 | minor service value (byte at RAM `0x204119c4+0xa`) | no | **needs service state** (flags 0x2, bit0 clear) | **NG** without service mode |
| 1A E7 | a cal-like scalar (byte at `0x204119c4+2`, else `0x20410644` scaled) | no | **needs service state** | **NG** without service mode |
| 1A D0 | **FACTORY RESET** — sets service-state 3 (`0x2006c2f0(3)`), zeroes working data | writes EEPROM | **no password** | not sent (**dangerous**) |
| 1A E1 | second reset/clear (service-state 2) | writes EEPROM | one data byte must be 0 | not sent (**dangerous**) |
| 1A E0 | enter alignment/adjust mode (service-state 1) | — | password (in private notes) | **NG** without pw (as expected) |
| 1A D2 | DV self-test | — | password (in private notes) | not sent |
| 1A D7 | **MAC-address write** enable (new in 1.50) | writes | password (in private notes) | not sent |
| 1A E2 | select service sub-mode (6/7/8) | — | service state | not sent (**dangerous**) |
| 1A E3 | select target band/index for next adjust | writes service state | — | not sent (**dangerous**) |
| 1A E5 | write a service/calibration value (addressed) | **writes calibration** | service state | not sent (**dangerous**) |
| 1A E6 | **raw read/write window over the calibration RAM copy** (not a no-op). The table slot's set/read handlers are null, but the dispatcher special-cases 1A E6 (`civ_is_1a_e6` 0x2000fa14 -> `civ_svc_mem_window` 0x2000f888) before the read/set choice. addr=2 bytes, len 1-16, addr+len<=0xCE, over 0x20482d23 — the RAM work copy of the 206-byte calibration record (L 0x3fd00). Read returns the bytes; write copies them in and calls `cal_save(1)` 0x20007558, which flushes the whole record to EEPROM L 0x3fd00. | **reads AND writes calibration** | **needs adjust mode** (flags 0x2, bit1; 0x2041061b==1) | not sent (adjust-mode only) |

- **Conclusion:** the service block is **not** a backup route. The only key-free reads (D5,
  D6) return a region byte and a live ADC value — no EEPROM region, no calibration table, no
  byte image. `1A E6` *does* read and write the 206-byte calibration record, but only in
  adjust mode, so it is not freely usable and is no backup route (and a single-shot 16-byte
  window, not a dump). The rest are writes/actions. **Several are unprotected and destructive
  on a real radio: `1A D0` factory-resets with no password, `1A E1` nearly so; `1A E5`/`E6`
  write calibration and `E2`/`E3` service state (adjust mode).** Never send these to a radio
  you want to keep aligned.
- **Passwords** for the DV-check, MAC-write and adjust commands are at
  `0x202e8dee`/`0x202e8dfe`/`0x202e8e0f`; the literal strings are kept out of this repo in
  `private/ic9700/re/service-passwords.txt` (they unlock destructive service
  commands). Correspondence with SQ6EMM's family notes
  (internal reverse-engineering notes) holds, with the refinement
  that on 9700 E1.50 **E4/E7 are gated behind service state** (they NG'd read-only), so only
  D5/D6 are freely readable. [C] by disassembly + emulator.

### Route 4 — Service adjust mode (key combo at power-on)
Hold [MENU]+[FUNCTION] while powering on, with the [REMOTE] shunt plug fitted, to enter the
on-screen **adjust mode** (service manual §4, `svc.txt`). This *edits* calibration (TX power
per band, idling current, total gain, REF OSC, RX gain, SWR, ID-APC) item by item and stores
each with [SET]. It is an alignment tool, **not a backup** — it has no read-out/export of the
calibration region, and touching it mis-aligns the radio. Listed only to rule it out.
- **Risk:** high (it writes calibration). **Evidence:** `svc.txt` §4 "ENTERING THE ADJUST
  MODE". [C] exists; [C] not a backup.

---

## Where calibration lives (EEPROM map)

The authoritative map is firmware/05-settings-eeprom-cal §4 (confirmed against the seed). The
relevant point for backup is **which side of 0x39200 each item is on**: everything below
0x39200 is in the Save Setting file, everything above it is not.

| logical range | contents | in Save Setting? | conf |
| --- | --- | --- | --- |
| 0x00000-0x33180 | **all memories**: memory channels (3 bands), satellite memories, preset memories, repeater list (2500) + aux, repeater-group names, MY/UR call-sign memories + names, DV region, GPS memories + group names | **yes** | [C] (firmware/05 §4) |
| 0x33180-0x38e89 | the five user-settings blocks | **yes** | [C] |
| 0x38ec0-0x3a6bf | wear-levelled operating record, 8 slots × 0x300 | one slot (to ~0x3918e) | [C] |
| 0x3a6f0 | clone-format marker `IcomCloneFormat3` (live home) | no (but a copy is appended at file offset 0x391f0) | [C] |
| 0x3fb40-0x3fb50 | power/boot flags (bit7 "was on") | no | [C] |
| 0x3fc80 / 0x3fc81 | wear-level slot index / **destination-region record** (0x3fc80=0x01 in the English seed). `1A D5` reads the region shadow sourced from 0x3fc81. | no | [C] |
| 0x3fcc0 | **settings signature** "SX3913 V5.41-E00" | no | [C] |
| 0x3fcd0 / 0x3fce0 | **MAC address** / MAC-valid marker | no | [C] |
| 0x3fd00 | **calibration (adjustment) record, 206 bytes (0xce)** — TX power per band, idling current, total gain, REF OSC, RX gain, SWR, ID-APC. Written only by adjust mode (`cal_save` 0x20007558 -> `eeprom_write` to L 0x3fd00). Its RAM work copy is 0x20482d23 (the `1A E6` window, route 3). | no | [C] |
| 0x3ff80 | EEPROM format marker `SX3913 V0.9P-000Chip2` | no | [C] |

(The earlier version of this table put calibration in a vague "~0x23000-0x33180" band; that
was wrong — calibration is the single 206-byte record at 0x3fd00. The 0x00000-0x33180 span is
memories, and it *is* inside the Save Setting file.)

Calibration is therefore **outside** every stock backup route: Save Setting stops at 0x39200
(below 0x3fd00), and no CI-V command reads the cal record (`1A E6` can, but only in adjust
mode — route 3). The destination record (0x3fc81), signature (0x3fcc0) and MAC (0x3fcd0) are
likewise above 0x39200 and so outside Save Setting.

---

## Recommendation

- **To copy settings and memories between radios or keep a settings backup:** SET > SD Card >
  Save Setting is the stock, safe route. It covers ~89 % of the EEPROM (0x00000-0x391ff — all
  memories and the five settings blocks) but nothing radio-specific (calibration, destination,
  signature, MAC) — by design. Load Setting applies it back over the same range, model-checked
  (0x3913) but with no serial or region lock; "Repeater List Only" restores just the repeater
  list.
- **To back up the full EEPROM including calibration:** there is **no stock route**. It
  requires reading the four EEPROM halves directly, which stock E1.50 never does over any
  external interface — hence the separate ICAP backup app (out of scope here). Any such tool
  should be checked byte-for-byte against the emulated `seed0..3.bin`.
- **Do not** use the `1A D0`/`1A E1`/`1A E5`/`1A E2`/`1A E3` service writes or the adjust mode
  as part of a "backup" workflow: they reset settings or rewrite calibration with no undo.
  Only `1A D5`/`1A D6` (and the documented reads) are safe, and they carry no backup value.

## Reproduce
- Service-handler disassembly, xref and the EEPROM-constant scan: `scratch/agents/eebackup-stock/`
  (`svc_handlers.txt`, `xref.py`, `callers.py`).
- Emulator CI-V check (read-only + one must-fail alignment entry, then seed cross-check):
  `scratch/agents/eebackup-stock/civ_service_probe.py` → `probe_run.log`. Boots its own
  instance via `panel.py serve --civ-usb`, so it never touches a real radio.
