# Probing a real IC-7300: the procedure

This is what to do on the day there is a real IC-7300 on the bench: back it up, install the
homebrew loader, run the probe app, read what it found, and put the radio back to stock
firmware. Every step has been rehearsed on the emulator (`sdk/examples/probe/rehearse.py`,
results at the end). None of it has been done on a radio yet.

The probe itself, and why it cannot change the radio, is described in
[`sdk/examples/probe/README.md`](../sdk/examples/probe/README.md). In short, it only reads.
Its only writes are its own memory, its CI-V output and one log file on the SD card. The
risky part of the day is not the probe. It is the two firmware updates, install and
uninstall. They use the radio's own SD-card updater, as any Icom update does, but the first
one installs a firmware Icom didn't write.

## What could go wrong, and how bad it is

- **The updater refuses the file** ("Illegal Data."): nothing has been written. The radio
  carries on as before.
- **An update stops part way** (power cut, card pulled, a crash): the radio has two firmware
  slots. The updater writes the slot that is *not* running, and only flips the 16-byte slot
  marker at the end (`notes/firmware-update.md`). Until then the radio still boots the old
  firmware. If the cut comes after the flip, it boots the new one.
- **The new firmware doesn't start** (dark screen, or stuck at the splash): the marker
  points at a slot that won't run, and there is no automatic fallback. The radio needs
  JTAG ([`RECOVERY-IC7300.md`](RECOVERY-IC7300.md)): write the marker sector back from the
  step 2 dump, and the radio boots the slot it ran before, which the install did not touch.
  Rehearsed on the emulator (`sd_update.py --marker-test`); never done on a radio.
- **The base loader** (flash `0x0`-`0xFFFF`, one copy) is not touched by either update here.
  The loader container carries the stock 1.42 bootstrap unchanged, and the updater rewrites
  that block only when it differs.

So have the JTAG kit, and the dump from step 2, before step 3. Without them, a radio that
doesn't come back after step 3 stays broken until you have them.

## 1. Before the day

On the PC (workstation), from an icom-emu checkout:

```
python3 sdk/loader/build.py private/ic7300/7300_142.dat probe-day/7300_901.dat     # the loader container
python3 sdk/tools/build_app.py -o probe-day/PROBE.BIN sdk/examples/probe/*.c        # the probe
cp private/ic7300/7300_142.dat probe-day/                                            # stock 1.42, for step 6
```

`7300_142.dat` is Icom's own 1.42 update file (`private/ic7300/`, or Icom's website). The
loader container is that file with the loader added. Its name doesn't matter to the radio,
which lists every container in `IC-7300\`; `7300_901` just keeps it apart from Icom's.

You also need:

- An SD card (SDHC, up to 32 GB) that the radio has formatted: MENU > SET > SD Card > Format.
- A USB A-B cable, and the PC side able to see the radio's USB serial port (the CP210x
  driver; Linux has it built in, and the port appears as `/dev/ttyUSB0`).
- `sdk/examples/probe/read_probe.py` on the PC.
- For the JTAG dump and recovery: the probe, adapter and wiring in
  [`RECOVERY-IC7300.md`](RECOVERY-IC7300.md), "What to buy", tested beforehand.

## 2. Back the radio up

1. **Note the versions.** MENU > SET > Others > Information > Version. Photograph it. The
   loader is for **main CPU 1.42 only**. If the radio runs anything older, update it to 1.42
   with Icom's file first, the normal way, and check it works for a few days before going on.
2. **Save the settings to the card.** MENU > SET > SD Card > Save Setting > `<<New File>>`,
   keep the suggested name, touch ENT, then YES. Copy the card's `IC-7300\Setting\` folder
   to the PC. Do the same for memories if you use the radio's memories.
3. **Write down the CI-V settings** you are about to change (MENU > SET > Connectors > CI-V):
   CI-V Baud Rate, CI-V Address, CI-V USB Port, CI-V USB Baud Rate.
4. **Dump the flash over JTAG (recommended).** Follow
   [`RECOVERY-IC7300.md`](RECOVERY-IC7300.md), "1. Dump first, always": two dumps, compared,
   with their `.sha256` files, copied to a second disk. Back up the EEPROM too ("The EEPROM
   (IC351)"): it holds this radio's calibration. The dump's sector at `0x7F0000` also says
   which slot the radio runs now (`SX3765 V1.00-003` = slot B, anything else = slot A).
   This needs the radio open. If you skip it, there is no automatic fallback to lean on:
   a radio that doesn't come back after step 3 can only be recovered by guessing which slot
   to point the marker at (see Recovery).

## 3. Install the loader

1. Put the loader container on the card as `IC-7300\7300_901.dat`, **as the only `.dat` in
   that folder**. Put `PROBE.BIN` in `\homebrew\` (make the folder at the card's root).
2. Card in, radio on. MENU > SET > SD Card > Firmware Update. Read the warning, touch YES to
   agree. Answer NO to making a backup (you made one in step 2). Touch `7300_901`.
3. The radio checks the file's header. "Illegal Data." means it refused: stop here and keep
   the file for the emulator (`machines/ic7300/tools/sd_update.py`).
4. "Do you wish to start the firmware update?" Hold YES until the screen changes (about a
   second).
5. "Checking the file", then "Updating MAIN CPU firmware". There should be **no** "Updating
   DSP/FPGA firmware" phase, because the loader carries the stock DSP and FPGA versions.
   Then "Firmware updating has completed" and the radio restarts by itself. **Do not touch
   the power** until the frequency screen is back. (A recording of a real update shows the
   radio coming straight back. If the screen stays dark for more than a minute, press POWER
   once: the emulator sometimes stops there, waiting for it.)
6. Check: MENU > SET > SD Card now has a third page with **Homebrew Apps**. The version
   screen still says 1.42.

If the radio does not come back, go to [Recovery](#7-recovery).

## 4. Run the probe

1. Set the CI-V output so the PC can read it (MENU > SET > Connectors > CI-V):
   - CI-V USB Baud Rate: **115200** (not Auto: on Auto the radio follows the PC's speed,
     and the reader never sends anything).
   - Leave CI-V USB Port at its default, Unlink from [REMOTE], at first.
2. Close every CAT program on the PC (WSJT-X, flrig, logging software). The probe's frames
   are built to be ignored, but a program that reads everything would see them.
3. Connect the USB cable and start the reader:

   ```
   python3 read_probe.py --serial /dev/ttyUSB0 --baud 115200 --save probe-civ-$(date +%F).bin
   ```

4. MENU > SET > SD Card > (page 3) Homebrew Apps > PROBE. The status page appears: "READ
   ONLY", a window counter, and the headline numbers. The reader shows the start-up lines
   within a few seconds.
   - **Nothing arrives on USB?** Expected with CI-V USB Port at Unlink: the radio's USB CI-V
     is a separate UART (SCIF1, found 23 Nov 2026; `notes/kernel-rtos.md`, "SCIF1 is the USB
     port's CI-V"), and the probe writes to [REMOTE]'s (SCIF0). Leave the probe running, and
     set CI-V USB Port to Link to [REMOTE] (press RADIO 30S on the status page to get at the
     menu). Linked, the USB side runs at the [REMOTE] line's speed, so set CI-V Baud Rate
     (not the USB one) to 115200 too (inferred from the wiring, not tried on a radio). If
     still nothing, carry on: the SD log has every line.
5. Let it run **at least five minutes**, and meanwhile, using RADIO 30S each time:
   - switch the scope on (M.SCOPE) for a few windows, then off again: the `cpu` lines split
     idle time by scope state;
   - turn the squelch up until it closes, for a couple of windows: the `audio` line's
     `blocks_sql_closed` says whether audio still arrives;
   - tune to a busy band and to a quiet one: the `audio` level.
6. EXIT (the key or the button). The last lines include `exit` with counts; `sd_failures=0`
   and `civ_skipped=0` mean nothing was lost.
7. Press EXIT until the frequency screen is back, then switch off with POWER. (The radio
   comes back on the screen it last saved: in an early rehearsal it restarted on the app
   list, which threw out the menu touches for step 6. Menu lists also reopen on the page
   used last, so in step 6 read the screen rather than counting touches.) Card out; copy
   `\homebrew\probe.log` to the PC.

## 5. Read what it found

```
python3 read_probe.py --log probe.log | less
```

Each tag starts with its "why" line. The probe README's table ("What it measures") says what
each field means, and which numbers the emulator could only guess. On the first radio, look
at these first:

| Question | Line, field | What a healthy answer looks like |
|---|---|---|
| Is anything writing the RAM the loader treats as free? | `mem` `gap_changed_total`, `pattern_bad_total` | 0 and 0, after scope, recorder and screen capture use |
| How busy is the CPU? | `cpu` `idle_pct`, `idle_pct_scope_on`/`_off` | a number, the scope costing some of it; no "unknown" |
| Is RX audio really 48 kHz? | `audio` `sps_ostm`, `sps_tick` | about 48000 |
| Does the SDK's 32 MHz clock (`hb_clock32`) hold together on silicon? | `clk` `ostm_per_ms`, `ostm_cmp`, `clock_back_tick`, `clock_back_ui` | `ostm_cmp` + 1 (32001) within a few counts, and 0 backward steps |
| Is P0 really 32 MHz? | the `P` lines' timestamps (RTOS ticks) against the PC's clock over the run | one tick per 1.00003 ms |
| What clocks did Icom choose? | `clk` `frqcr`, `cpu_hz` | in the emulator FRQCR reads 0x1035 (IFC 00, CPU = PLL) |
| How much slower or faster than the emulator? | `clk` `bench_ostm` | the emulator's figure is in the probe README |
| Which DSP, FPGA and front-panel versions? | `id` | the version screen agrees |
| Did the settings change while it ran? | `id` `eeprom_crc`, start against exit | equal, unless you changed a setting meanwhile |

Keep `probe.log`, the `.bin` capture and the version photo together. None of it is Icom's
code; the log holds version text and addresses only.

## 6. Uninstall: back to stock 1.42

1. Radio off, card in the PC. In `IC-7300\`, delete `7300_901.dat` and put Icom's
   `7300_142.dat` there instead, again as the only `.dat`. Leave `\homebrew\` as it is: stock
   firmware ignores it.
2. Card in, radio on. MENU > SET > SD Card > Firmware Update, as in step 3, choosing
   `7300_142`. Hold YES; wait for the restart; don't touch the power.
3. Check: SD Card's Homebrew Apps row is gone (two pages again), the version screen says 1.42.
4. Put back the CI-V settings you wrote down in step 2.

What this leaves in the flash. A radio runs one of two slots, and which one depends on its
update history, so a used radio may be on either. The step 2 dump says which; the probe's
`id` line says which slot the *loader* runs from, so the radio's own is the other one.
The install wrote the loader into the *other* slot and pointed the marker at it. The
uninstall then offers stock 1.42 to the slot the radio started on. That slot still holds
the same 1.42, so the updater writes nothing there (it skips every 64 KiB block that already
matches) and only moves the marker back. So afterwards the radio runs exactly the firmware it
ran before step 3, from the same slot, and the marker is as it was. The loader stays in the
other slot, **dormant**, until the next firmware update overwrites it. Nothing runs it: the
boot loader runs only the slot the marker names.

## 7. Recovery

| What you see | What to do |
|---|---|
| "Illegal Data." when you touch the file | Nothing was written. Check it is the right file, re-copy it, try once more. |
| "Failed to update DSP/FPGA firmware..." | Shouldn't happen (the DSP and FPGA versions are stock). Restart with POWER, then run step 6 (stock 1.42). The marker isn't written until that phase is done, so the radio should still boot its old slot. |
| The update stopped part way (power cut, card out) | Power on. If it starts, run the same update again. |
| The radio starts but behaves oddly with the probe running | EXIT, or switch off: the app does not survive a restart. Then step 6. |
| The radio starts but the loader misbehaves without any app | Step 6. |
| Dark screen, or stuck at the splash, after an update | [`RECOVERY-IC7300.md`](RECOVERY-IC7300.md): dump the radio as it is first, then write back only the 4 KiB sector at `0x7F0000` (the marker) from the step 2 dump. The boot loader then runs the slot it ran before step 3, which neither update touched. Without a step 2 dump: erasing that sector selects slot A, which is right if `slot=A` was what the radio ran before (an erased marker is slot A). Both were rehearsed on the emulator (`sd_update.py --marker-test`), never on a radio. |
| Settings wrong afterwards | MENU > SET > SD Card > Load Setting, the file from step 2. |

## What the rehearsal showed (emulator, 23 Nov 2026)

`sdk/examples/probe/rehearse.py` runs steps 3, 4 and 6 on the emulator from a stock 1.42
chip (`build_flash.py`: slot A, marker erased) and the factory EEPROM, driving the same menus
by touch. The flash is a file saved after every erase or program, and every flash command is
logged. About 30 minutes:

```
bash -c '"$PY" sdk/examples/probe/rehearse.py'
```

- **Install** (step 3). The file passed the header check, and the update ran with no DSP/FPGA
  phase. It made 37 erases and 9260 page programs in slot B (`0x400000`-`0x650000`), then
  erased the marker sector and programmed the 16-byte slot-B tag. The bootstrap (sector 0)
  and slot A were not touched. The radio restarted by itself, ran the loader from slot B
  (slot B equal to the loader image, its patches in RAM, SD CARD with 9 rows), and still
  reported 1.42.
- **Probe** (step 4). The control app's launch, then the probe's: no flash command, and an
  EEPROM changed only by the two words any launch from the picker writes. No other I2C write,
  and never transmitting. The CI-V capture and `probe.log` held the same 65 lines, and `id`
  said `slot=B`. The radio was then switched off with POWER from the frequency screen.
- **Uninstall** (step 6). One erase, the marker sector, and **no page program at all**: slot
  A still held stock 1.42, so the updater skipped every block of it, and slot A's marker is
  the erased sector. The radio restarted into stock 1.42. Bootstrap, slot A and the marker
  sector were then byte-identical to the stock chip from the start; slot B still held the
  loader, dormant.

Passed on the workstation and, after the branch was rebased onto the loader with MENU tiles, on the build host (run 1123-170352-0a5315, 15 minutes), with the same flash summaries.

So, on the emulator at least, the uninstall is exactly the recovery's first move done the
radio's own way: put the marker back. What the emulator cannot show is the real radio's slot
history (step 2's dump records it), a real SD card's timing, and the real restart.
