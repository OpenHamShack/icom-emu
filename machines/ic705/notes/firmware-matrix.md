# IC-705 firmware matrix: every release Icom publishes, booted and exercised

Brian, 22 Nov 2026: "download all the 705 firmware versions and test each to make sure there
are no issues". The emulator was brought up on 705E140 alone; this is the check that the
other 23 releases run on it too, and what had to change so they could.

The firmware itself is private: `private/ic705/firmware/` (also reachable as
`private/ic705/versions`) holds Icom's zips, their .dat files (`dat/`), each release's notes
as Icom's download page gives them (`notes/<release>.txt`, plus Icom's two "firmware update
information" PDFs), the decoded main images (`main/`), and `MANIFEST.json` with each file's
source URLs, size and SHA-256. Every file is a direct download from Icom; none is an
Internet Archive capture. Nothing from
Icom is in the repo; the table below has truncated hashes for identification only.

## What exists, and where it came from

Icom publishes two builds of each release:

- **E** ("IC-705 EUR / IC-705"; Europe, USA and everywhere outside Japan): Icom Inc.'s global
  site, `https://www.icomjapan.com/support/firmware_driver/<id>/`, which offers every
  release from 1.10 under "Download the old version". Icom America
  (`https://www.icomamerica.com/support/firmware_driver/<id>/`) serves the same files (its
  705E140.zip is byte-identical; our original copy came from there). There is no separate
  USA or Europe file.
- **J** (Japan): `https://www.icom.co.jp/support/drivers/<id>/`, listed at
  `https://www.icom.co.jp/support/personal/firmware_driver/?product=|IC-705|IC-705|&frm_type=ファームウェア&old=true`.
  J has two releases E never had, 1.08 and 1.09, from before the 705 went on sale abroad.

Download links are `https://<site>/api/download.php?post_id=<id>&fl=<base64 path>`; the path
decodes to `/uploads/support/firmware_driver/705Exxx.zip` (E) or
`/uploads/support/drivers/download/705Jxxx.zip` (J). The manifest records the full URL.

Not found: any E release before 1.10, and any other regional build. The Internet Archive's
index of all three sites' upload folders (CDX, `705*`) lists exactly the same file names and
nothing else; its 2022 captures of 705E110 and 705J108 have the same .dat SHA-256 as today's
downloads, so the files have not been silently replaced. Nothing needed a login.

## How the releases differ, as far as the emulator is concerned

The .dat header (bytes 4-0x2c) carries fixed-width version fields. Which field is which chip
was settled from the boot check (705E140 0x200799f0, J108 0x20074a80), whose literals are
these fields:

| release | date | zip bytes | zip SHA-256 | hdr field 0 | sub CPU | DV DSP | IF DSP/FPGA rec 0/1/2 | WLAN FW/PHY/NWP |
|---|---|---|---|---|---|---|---|---|
| 705E110 | 2020/07/31 | 8,440,841 | 0a206b22304f | 3.01-E00 | 1.20-E00 | 1.30 | 3.00/3.00/3.00 | 2.0.0.0/2.2.0.6/3.11.1.0 |
| 705E111 | 2020/08/28 | 8,447,950 | 4b1a1b43f84b | 3.13-E00 | 1.20-E00 | 1.30 | 3.01/3.00/3.00 | 2.0.0.0/2.2.0.6/3.11.1.0 |
| 705E112 | 2020/09/18 | 8,441,220 | 5da153b79757 | 3.22-E00 | 1.20-E00 | 1.30 | 3.01/3.00/3.00 | 2.0.0.0/2.2.0.6/3.11.1.0 |
| 705E120 | 2021/01/22 | 8,561,222 | 7e28ab8571cd | 3.41-E00 | 1.20-E00 | 1.30 | 3.02/3.00/3.00 | 2.0.0.0/2.2.0.7/3.17.0.4 |
| 705E124 | 2021/03/05 | 8,561,627 | 4c821d2032bd | 3.81-E00 | 1.20-E00 | 1.30 | 3.02/3.00/3.00 | 2.0.0.0/2.2.0.7/3.17.0.4 |
| 705E126 | 2021/07/09 | 8,565,489 | a86575118bbb | 4.04-E00 | 1.20-E00 | 1.30 | 3.03/3.00/3.00 | 2.0.0.0/2.2.0.7/3.17.0.4 |
| 705E127 | 2022/05/20 | 8,565,629 | a507da81cfa7 | 4.11-E00 | 1.20-E00 | 1.30 | 3.03/3.00/3.00 | 2.0.0.0/2.2.0.7/3.17.0.4 |
| 705E130 | 2022/10/13 | 8,542,392 | dd8e2e71ec38 | 4.27-E00 | 1.20-E00 | 1.32 | 3.06/3.00/3.00 | 2.0.0.0/2.2.0.7/3.17.0.4 |
| 705E131 | 2022/10/25 | 8,543,210 | 3ea263e9a706 | 4.34-E00 | 1.20-E00 | 1.32 | 3.06/3.00/3.00 | 2.0.0.0/2.2.0.7/3.17.0.4 |
| 705E132 | 2022/12/22 | 8,552,707 | be32ba183bbf | 4.47-E00 | 1.20-E00 | 1.41 | 3.06/3.00/3.00 | 2.0.0.0/2.2.0.7/3.17.0.4 |
| 705E140 | 2025/08/21 | 8,569,218 | ee4336193485 | 4.52-E00 | 1.20-E00 | 1.41 | 3.06/3.00/3.00 | 2.0.0.0/2.2.0.7/3.17.0.4 |
| 705J108 | 2020/04/03 | 8,389,569 | bddd99ca200d | 2.30-J00 | (empty) | 1.30 | 1.11/1.01/0.10 | 2.0.0.0/2.2.0.6/3.11.1.0 |
| 705J109 | 2020/07/17 | 8,405,441 | 4f6373056be4 | 2.90-J00 | (empty) | 1.30 | 1.15/1.01/0.10 | 2.0.0.0/2.2.0.6/3.11.1.0 |
| 705J110 | 2020/09/29 | 8,405,565 | d15b370d265d | 3.01-J00 | (empty) | 1.30 | 3.00/3.00/3.00 | 2.0.0.0/2.2.0.6/3.11.1.0 |
| 705J111 | 2020/08/28 | 8,413,716 | b214401b1d85 | 3.13-J00 | (empty) | 1.30 | 3.01/3.00/3.00 | 2.0.0.0/2.2.0.6/3.11.1.0 |
| 705J112 | 2020/09/18 | 8,406,461 | 3f89036b197a | 3.22-J00 | (empty) | 1.30 | 3.01/3.00/3.00 | 2.0.0.0/2.2.0.6/3.11.1.0 |
| 705J120 | 2021/01/22 | 8,527,018 | 38c8da85e61f | 3.41-J00 | (empty) | 1.30 | 3.02/3.00/3.00 | 2.0.0.0/2.2.0.7/3.17.0.4 |
| 705J124 | 2021/03/05 | 8,527,215 | d3ac056e4807 | 3.81-J00 | (empty) | 1.30 | 3.02/3.00/3.00 | 2.0.0.0/2.2.0.7/3.17.0.4 |
| 705J126 | 2021/07/09 | 8,531,140 | 3e9862d2ccb3 | 4.04-J00 | (empty) | 1.30 | 3.03/3.00/3.00 | 2.0.0.0/2.2.0.7/3.17.0.4 |
| 705J127 | 2022/05/20 | 8,531,146 | e41b1dbf1237 | 4.11-J00 | (empty) | 1.30 | 3.03/3.00/3.00 | 2.0.0.0/2.2.0.7/3.17.0.4 |
| 705J130 | 2022/10/13 | 8,507,526 | 03b4786c371d | 4.27-J00 | (empty) | 1.32 | 3.06/3.00/3.00 | 2.0.0.0/2.2.0.7/3.17.0.4 |
| 705J131 | 2022/10/25 | 8,508,039 | cd86b038be05 | 4.34-J00 | (empty) | 1.32 | 3.06/3.00/3.00 | 2.0.0.0/2.2.0.7/3.17.0.4 |
| 705J132 | 2022/12/22 | 8,517,967 | fd275fdf84a1 | 4.47-J00 | (empty) | 1.41 | 3.06/3.00/3.00 | 2.0.0.0/2.2.0.7/3.17.0.4 |
| 705J140 | 2025/08/21 | 8,534,581 | 0bd11ab2dc9c | 4.52-J00 | (empty) | 1.41 | 3.06/3.00/3.00 | 2.0.0.0/2.2.0.7/3.17.0.4 |

Dates are Icom's (J110's page says 2020/09/29, after J111 and J112; the file is older).

- **Sub CPU.** Every E image expects "1.20-E00", every J image "1.20-J00" (both as a literal
  beside the other version literals). The J .dat leaves the field empty: it does not update
  the sub CPU. E firmware also accepts any J sub CPU (S2+5 = 'J') unless it ends "JSP".
- **IF DSP/FPGA.** The header holds records 0, 2, 1, not 0, 1, 2. Only J108 and J109 show it,
  since everywhere else records 1 and 2 are both "3.00": J108's check compares record 1
  (S2+0x1d) with "1.01" and record 2 (S2+0x2a) with "0.10" (0x20074b10, 0x20074b2c), while its
  header reads 1.11, 0.10, 1.01.
- **WLAN.** Not in the header. 1.12 and earlier ship the older CC3120 service pack and compare
  against 2.0.0.0 / 2.2.0.6 / 3.11.1.0 (as Icom's 1.11 release notes list); 1.20 on, against
  705E140's. build_flash.py finds the 12-byte table in the main image (it occurs once in
  every release).
- **Field 0** rises with every release and is not compared at boot; field 1 is "1.00-000"
  in all of them. Their meaning is not known.
- **Main version.** Each image has its own "X.YY" five times and every other version string
  once; that is how build_flash.py names a release (it called 705E120 "unknown" until this
  work, because it discarded "1.20" as a chip version).
- **E against J.** The J image is a different build (different main-image MD5 for every
  version), not E with another region byte. With the blank EEPROM the emulator boots both in
  English, and from 1.10 on their main screens are pixel-identical to 705E140's.

## What the emulator needed

Before this, the models answered 705E140's versions only, so every other release stopped on
"DSP/FPGA firmware is wrong version" (the first check that differs, for 1.10-1.27; then
the DV DSP's, then the WLAN's). Seen on the build host: 1.10 booted with 705E140's answers shows that
dialog over the main screen.

- `ic705-subcpu.version`/`version2`, `ic705-dspfpga.version`, `ic705-dvdsp.version`,
  `ic705-cc3120.version`: device properties, set with `-global`; unset, each answers what
  it always did, so 705E140 runs are unchanged (regress hash identical).
- build_flash.py writes `chips`, `wlan_version` and `qemu_args` into info.json;
  `probe_boot.board_args(flash=...)` adds `qemu_args` from the info.json beside a flash image,
  so `probe_boot --firmware`, `fpctl_check --firmware` and `webpanel --firmware` boot any
  release with no hand-written options.

## The check: machines/ic705/tools/fw_matrix.py

    bash -c '"$PY" machines/ic705/tools/fw_matrix.py --jobs 25'

Per release, in guest time: boot with a blank 4 GiB card to 25 s; the boot screen must have no
error dialog (its red icon) and differ from the same run's 705E140 main screen by under 3%;
MAIN DIAL +50 changes the frequency; PTT on changes the screen and PTT off restores it; a long
M.SCOPE opens the scope; MENU opens and EXIT returns; a 3 s POWER press blanks the screen and
cuts the power, a 1.5 s press brings back the same main screen; and the card has an IC-705
folder afterwards (the radio creates it on mount). A negative control, 1.10 without its
version options, must fail the boot checks, or the run fails.

## Results

A build host, 22 Nov 2026: run 1122-100458-6210f8 (f908f22), and again on the final branch after
rebasing onto feature/705-soc with transmit, apps and the running RTC (run 1122-105316-eab3f0,
7bf73af, regress_boot.sh PASS in the same run), with the same results. All 25 boots ran at once
beside other sessions' runs (about 32 min wall each; about 7 min on a quiet machine). Screens
came back to `~/.cache/icom-emu/fwm-run4/<release>/`.

| release | version | region | result | boot vs 705E140 | notes |
|---|---|---|---|---|---|
| 705E110 | 1.10 | E | PASS | 0.0% | |
| 705E111 | 1.11 | E | PASS | 0.0% | |
| 705E112 | 1.12 | E | PASS | 0.0% | |
| 705E120 | 1.20 | E | PASS | 0.0% | |
| 705E124 | 1.24 | E | PASS | 0.0% | |
| 705E126 | 1.26 | E | PASS | 0.0% | |
| 705E127 | 1.27 | E | PASS | 0.0% | |
| 705E130 | 1.30 | E | PASS | 0.0% | |
| 705E131 | 1.31 | E | PASS | 0.0% | |
| 705E132 | 1.32 | E | PASS | 0.0% | |
| 705E140 | 1.40 | E | PASS | (reference) | regress_boot.sh hash also unchanged |
| 705J108 | 1.08 | J | PASS | 0.0% | needed the record 0/2/1 order |
| 705J109 | 1.09 | J | PASS | 0.0% | same |
| 705J110 | 1.10 | J | PASS | 0.0% | |
| 705J111 | 1.11 | J | PASS | 0.0% | |
| 705J112 | 1.12 | J | PASS | 0.0% | |
| 705J120 | 1.20 | J | PASS | 0.0% | |
| 705J124 | 1.24 | J | PASS | 0.0% | |
| 705J126 | 1.26 | J | PASS | 0.0% | |
| 705J127 | 1.27 | J | PASS | 0.0% | |
| 705J130 | 1.30 | J | PASS | 0.0% | |
| 705J131 | 1.31 | J | PASS | 0.0% | |
| 705J132 | 1.32 | J | PASS | 0.0% | |
| 705J140 | 1.40 | J | PASS | 0.0% | |
| control: 705E110, no version options | | | failed, as it must | 13.4% | "DSP/FPGA firmware is wrong version" dialog; dial, scope and menu dead behind it |

Every release passed every check: no error dialog, main screen, dial (0.73% of the frequency
area changes), PTT (1.0-1.2% of the screen while keyed: solid TX icon, Po bar), scope (29% of
the lower screen), MENU/EXIT, power off (screen level 0) and on (main screen back, 0.1-0.2%
from before), and the card mounted.

Before the record-order fix, J108 stopped on "DSP/FPGA のファームウェアバージョンが異なります"
(the same dialog in Japanese): the model's fault, not the firmware's.

Observed in every release, 705E140 included: after the first PTT a red dot appears left of the
SD icon and stays until power-off. Confirmed on 705E140: this is the QSO recorder, started by
PTT Auto REC (ON with the blank EEPROM). Turning that setting OFF prevents it; REC Stop
also clears it without switching off. WAV files are written successfully, so this is not an
SD error or a model fault. See [sdcard.md](sdcard.md#red-dot-beside-the-sd-icon) for the
firmware addresses and emulator evidence.

## Open issues

- Only the start-up path, the controls above and power cycling are covered. Features that
  changed between releases (FT8 presets and the scope scroll mode in 1.20, the DV repeater
  monitor in 1.32, SDXC support in 1.40) are not exercised; 1.40's SDXC claim would need a
  card over 32 GiB.
- Neither the J nor the E build was booted with factory EEPROM data, so region-specific
  behaviour (Japanese UI by default on a J radio, band plans, TX limits) is untested: the blank
  EEPROM makes both start in English.
- hdr fields 0 and 1 are unexplained. The sub CPU's second string ("1.01-E00", S2+8) is still
  a guess for every release; only "0.00-000" and "0.01-000" are known to be refused.
- The WLAN versions are found by a byte pattern, not from the .dat's "wlan" part (a TI
  service pack whose version is not in plain text). A release with a different FW or PHY
  major would need the pattern widened; build_flash.py then leaves the model's default.
