# Firmware comparison history

## 22 Nov 2026: unresolved 1.11 dimming (superseded 25 Nov)

The initial comparison and boot sweep left these conclusions open. The OpenVG
image-mode fix and evidence now live in `firmware-versions-diff.md` §7.

- **1.11's dim-screen bug** (`firmware-versions.md`'s boot sweep: main screen stays dimmed after
  leaving FUNCTION, upper frequency digits stay grey after a dial turn until another screen opens) —
  checked against 1.12's "Minor graphic update" release note as asked. No code-level evidence either
  way was found in this session: no named brightness/backlight ramp function
  (`notes/ui-menu-history.md:153`/`notes/README-history.md:8238-8239` describe a brightness-ramp
  function, `0x2002a2a4`, 0→0x64 in steps of 0x14, but neither note ties it to FUNCTION specifically
  or to a 1.11→1.12 diff) was compared across the two releases' bodies. The correlation is suggestive
  — "minor graphic update" is a plausible one-line gloss for exactly this kind of redraw/backlight
  state bug — but calling it confirmed would overstate what was checked. **The emulator should model
  1.11 as its own case** (keep the dim/grey behaviour rather than treating 1.11 as functionally
  identical to 1.12+), since the boot sweep already shows this is real, observable behaviour specific
  to that one release, regardless of root cause.

The corresponding `notes/firmware-versions.md` result was:

**Results** (`fw_smoke_all.sh` on the build host: both boot paths, nine checks each, see
`machines/ic7300/tools/fw_smoke.py`): 1.12-1.42 pass everything. 1.11 boots, answers CI-V,
tunes, and opens MENU, the scopes, FUNCTION and VERSION, but its main screen stays dimmed
after leaving FUNCTION, and its upper frequency digits stay grey after a dial turn until
another screen has been opened. Open question: 1.11's own behaviour (Icom's 1.12 notes say
"Minor graphic update") or something 1.11 draws that the OpenVG model gets wrong.
