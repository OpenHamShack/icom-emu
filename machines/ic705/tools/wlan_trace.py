#!/usr/bin/env python3
"""Drive the IC-705's WLAN menu and record what the firmware says to its CC3120.

Why: a separate clean-room Wi-Fi project needs the SimpleLink messages 705E140 sends when the
WLAN menu sets Station or Access Point mode, and the replies it waits for. This boots the
radio with the CC3120 model's payload trace on (-global ic705-cc3120.trace=on), works the
menu by touch exactly as a person would (the on-screen keyboard included), and leaves
screens and the trace in --out. notes/wlan-trace.md is what came of it.

    bash -c '"$PY" machines/ic705/tools/wlan_trace.py --out "$RUNNER_OUT" sta'

or, inside a container with its own QEMU build and venv:

    python3 machines/ic705/tools/wlan_trace.py --out /tmp/wlan sta

Scenarios (invented credentials only; nothing leaves the emulator):
    sta        Network Control ON, WLAN ON, Manual Connect to TESTNET1 / notareal-pass1 (DHCP),
               then a power cycle so the "Valid after Restart" settings take effect
    sta-wrong  the same with a wrong passphrase: the module refuses the association
    sta-static DHCP OFF and a fixed address 192.168.50.77, then as sta
    ap         Access Point mode, SSID TESTAP705 / notareal-pass2, then a phone joins
    ap-sta     AP as above, then switch back to Station and connect
    sta-hex    Station with the invented key 0123456789abcdef repeated four times
    names      Network Name NETNAME1 and Network Radio Name RADIONAME1, then WLAN ON

The model plays the network: "ssid" TESTNET1 is the one a scan finds, and "psk"
notareal-pass1 the only passphrase it accepts (hw/cc3120.c). Coordinates are the 480x272
LCD, found from screendumps of 705E140; every wait is guest time (app_run.py).
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

import app_run
import probe_boot

STA_SSID, STA_KEY, WRONG_KEY = "TESTNET1", "notareal-pass1", "notareal-wrong1"
AP_SSID, AP_KEY = "TESTAP705", "notareal-pass2"
HEX_KEY = "0123456789abcdef" * 4
STATIC_IP, STATIC_GW = "192.168.50.77", "192.168.50.1"

# The text-entry keyboard (SSID, Password). Shift lasts one character; ab<->12 toggles the
# digits-and-symbols layout, which keeps the same rows.
ABC = {c: (25 + 40 * i, 91) for i, c in enumerate("qwertyuiop")}
ABC |= {c: (40 + 40 * i, 141) for i, c in enumerate("asdfghjkl")}
ABC |= {c: (88 + 40 * i, 194) for i, c in enumerate("zxcvbnm")}
ABC |= {"@": (115, 245), "/": (155, 245), " ": (248, 245), ",": (350, 245), ".": (388, 245)}
NUM = {c: (25 + 40 * i, 91) for i, c in enumerate("1234567890")}
NUM |= {c: (40 + 40 * i, 141) for i, c in enumerate("@%&#+-=[]")}
SHIFT, MODE, ENT, CLR = (35, 194), (50, 245), (442, 194), (442, 91)
# The address keypad (IP Address, Default Gateway, DNS): typing replaces the highlighted
# octet and "." moves to the next.
KEYPAD = {c: (68 + 135 * (i % 3), (91, 141, 194)[i // 3]) for i, c in enumerate("123456789")}
KEYPAD |= {".": (68, 245), "0": (203, 245)}
BACK, DOWN, UP = (450, 240), (450, 160), (450, 70)
ROW = [None, 55, 115, 180, 240]         # list rows 1-4


def tap(xy, wait=600) -> list[str]:
    return [f"tap {xy[0]} {xy[1]}", f"wait {wait}"]


def row(n, wait=1500) -> list[str]:
    return tap((200, ROW[n]), wait)


def type_text(text: str) -> list[str]:
    """Taps that enter text on the keyboard, then ENT."""
    steps, digits = [], False
    for c in text:
        want_digits = c in NUM and c not in ABC
        if want_digits != digits:
            steps += tap(MODE, 500)
            digits = want_digits
        if c.isupper():
            steps += tap(SHIFT, 400)
            c = c.lower()
        steps += tap((NUM if digits else ABC)[c], 400)
    if digits:
        steps += tap(MODE, 500)
    return steps + ["shot typed-" + re.sub(r"\W", "_", text)] + tap(ENT, 1500)


def type_ip(addr: str) -> list[str]:
    steps = []
    for c in addr:
        steps += tap(KEYPAD[c], 400)
    return steps + ["shot typed-" + addr.replace(".", "_")] + tap(ENT, 1500)


def wlan_set() -> list[str]:
    return (["until 30000", "key MENU", "wait 1500"] + tap((428, 206), 1500) +   # SET
            tap(DOWN, 1500) + tap(DOWN, 1500) + row(3, 2000))                     # page 3, WLAN Set


def power_cycle() -> list[str]:
    """The menu says "(Valid after Restart)": switch off with POWER and on again."""
    return ["qom /machine power-press 3000", "wait 8000", "shot off",
            "qom /machine power-press 1500", "wait 40000", "shot restarted"]


def network_control_on() -> list[str]:
    # WLAN SET page 2: Remote Settings; its row 1 is Network Control, OFF by default.
    return (tap(DOWN, 1500) + row(1) + ["shot remote"] + row(1) + row(2) +
            ["shot remote-on"] + tap(BACK, 1500) + tap(UP, 1500))


def remote_user() -> list[str]:
    """Invented Network User1 for the local bridge check; all entry is by touch."""
    return (tap(DOWN, 1500) + row(1) + tap(DOWN, 1500) + row(2) +
            ["shot user1-empty"] + row(1) + type_text("emu") +
            row(2) + type_text("testpass1") + ["shot user1-filled"] +
            tap(BACK, 1500) + tap(BACK, 1500) + tap(UP, 1500))


def ap_to_station() -> list[str]:
    # SET remembers page 3 after the AP setup, so do not scroll down again.
    return (["key MENU", "wait 1500"] + tap((428, 206), 1500) + row(3, 2000) +
            row(2) + row(1, 6000) + ["shot type-station", "wait 8000"] +
            station(STA_KEY) + ["wait 8000"])


def wlan_on() -> list[str]:
    return row(1) + row(2, 6000) + ["shot wlan-on"]          # WLAN > ON


def station(key: str, static: bool = False) -> list[str]:
    steps = row(3)                                            # Connection Settings (Station)
    if static:
        steps += row(3) + row(1) + ["shot dhcp-off"]                      # DHCP > OFF
        steps += row(4) + type_ip(STATIC_IP)                              # IP Address
        steps += tap(DOWN, 1500) + row(2) + type_ip(STATIC_GW)            # Default Gateway
        steps += row(3) + type_ip(STATIC_GW) + ["shot static-p2"]         # Primary DNS
        steps += tap(UP, 1500) + ["shot static-p1"]
    steps += row(2) + ["shot manual"]                         # Manual Connect
    steps += row(1) + type_text(STA_SSID)                     # SSID
    steps += row(3) + type_text(key)                          # Password
    steps += ["shot manual-filled"] + row(4, 500)             # <<Connect>>
    steps += ["shots 1000 8 connecting"]
    steps += tap(BACK) + tap(BACK) + ["wait 3000", "shot wlan-set-after"]
    steps += main_screen("main-connected")
    return steps


def main_screen(name: str) -> list[str]:
    """Back out of the menus to the main screen (status bar icons) and take it."""
    return tap(BACK, 1000) + tap(BACK, 1000) + tap(BACK, 1000) + ["wait 2000", f"shot {name}"]


def access_point() -> list[str]:
    steps = row(2) + row(2, 2000) + ["shot type-ap"]          # Connection Type > Access Point
    steps += row(3) + ["shot ap-settings"]                    # Connection Settings (AP)
    # SSID: CLR deletes one character at the cursor (the start), so once per letter of
    # the default "IC-705".
    steps += row(1) + sum((tap(CLR, 400) for _ in range(6)), []) + type_text(AP_SSID)
    steps += row(2) + type_text(AP_KEY)                       # Password
    steps += ["shot ap-filled"] + tap(BACK) + ["wait 1500"]
    steps += wlan_on() + ["shots 1000 6 ap-up"] + main_screen("main-ap")
    steps += ["qom /machine/wlan join-station true", "wait 7000", "shot main-ap-joined"]
    return steps


def names() -> list[str]:
    """Which name goes where: Network Name (WLAN SET row 4) and Network Radio Name (Remote
    Settings page 2 row 4), both set to something recognisable before WLAN ON."""
    steps = row(4) + ["shot network-name"]
    steps += sum((tap(CLR, 400) for _ in range(8)), []) + type_text("NETNAME1")
    steps += ["shot after-network-name"]
    steps += tap(DOWN, 1500) + row(1) + tap(DOWN, 1500) + row(4) + ["shot radio-name"]
    steps += sum((tap(CLR, 400) for _ in range(8)), []) + type_text("RADIONAME1")
    steps += ["shot after-radio-name"] + tap(BACK, 1500) + tap(UP, 1500)
    return steps


SCENARIOS = {
    "sta": lambda: (wlan_set() + network_control_on() + wlan_on() + station(STA_KEY) +
                    power_cycle() + ["shots 2000 5 after-restart"]),
    "sta-wrong": lambda: wlan_set() + wlan_on() + station(WRONG_KEY) + ["shots 2000 8 later"],
    "sta-static": lambda: (wlan_set() + wlan_on() + station(STA_KEY, static=True) +
                           power_cycle() + ["shots 2000 3 after-restart"]),
    "ap": lambda: wlan_set() + network_control_on() + access_point(),
    "ap-sta": lambda: wlan_set() + access_point() + ap_to_station(),
    "sta-hex": lambda: (wlan_set() + wlan_on() + station(HEX_KEY) + power_cycle()),
    "names": lambda: wlan_set() + names() + wlan_on() + ["wait 5000"],
}


def validate_trace(scenario: str, lines: list[str]) -> None:
    """Check the executed firmware's wire messages for the two additional scenarios."""
    commands = []
    for line in lines:
        m = re.search(r" H>N ([0-9a-f]{4}) \S+ len=\d+:([0-9a-f ]*)$", line)
        if m:
            commands.append((int(m[1], 16), bytes.fromhex(m[2])))
    if scenario == "ap-sta":
        modes = [data[0] for op, data in commands if op == 0x8cb4 and data]
        if 2 not in modes or 0 not in modes[modes.index(2) + 1:]:
            raise RuntimeError("AP-to-Station menu run did not send WLAN_SET_MODE 2 then 0")
        if not any(op == 0x8c80 and STA_SSID.encode() in data for op, data in commands):
            raise RuntimeError("Station did not issue CONNECT after changing role")
    if scenario == "sta-hex":
        connects = [data for op, data in commands if op == 0x8c80]
        profiles = [data for op, data in commands if op == 0x8c83]
        if not any(len(a) >= 81 and a[8] == 64 and a[17:81] == HEX_KEY.encode()
                   for a in connects):
            raise RuntimeError("CONNECT did not contain the full 64-character ASCII key")
        if sum(len(a) >= 84 and a[10] == 64 and a[20:84] == HEX_KEY.encode()
               for a in profiles) < 2:
            raise RuntimeError("64-character profile was not sent before and after restart")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("scenario", choices=sorted(SCENARIOS))
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--flash", type=Path, default=probe_boot.PRIVATE / "flash.bin")
    ap.add_argument("--print", action="store_true", help="print the steps and stop")
    ap.add_argument("--ssid", default=STA_SSID,
                    help="the network a scan finds (model property \"ssid\"); '' for none, to "
                         "see whether Manual Connect needs the network in the scan results")
    ap.add_argument("--rssi", type=int, default=-55,
                    help="dBm the module's RX statistics report while connected")
    ap.add_argument("--no-ap-ip-event", action="store_true",
                    help="the module does not report the AP's own address as acquired")
    a = ap.parse_args()
    steps = SCENARIOS[a.scenario]()
    if a.print:
        print("\n".join(steps))
        return 0
    a.out.mkdir(parents=True, exist_ok=True)
    psk = HEX_KEY if a.scenario == "sta-hex" else STA_KEY
    extra = (f"-global ic705-cc3120.trace=on -global ic705-cc3120.ssid={a.ssid} "
             f"-global ic705-cc3120.psk={psk} -global ic705-cc3120.rssi={a.rssi}")
    if a.no_ap_ip_event:
        extra += " -global ic705-cc3120.ap-ip-event=off"
    radio = app_run.Radio(a.flash, None, "2026-11-21T12:00:00", probe_boot.ICOUNT_HEADLESS,
                          extra, a.out / "qemu.log")
    try:
        app_run.run(radio, steps, a.out)
    finally:
        radio.close()
    # The trace alone, for reading and for the notes.
    lines = [l for l in (a.out / "qemu.log").read_text(errors="replace").splitlines()
             if l.startswith("cc3120 vt=")]
    (a.out / "trace.txt").write_text("\n".join(lines) + "\n")
    validate_trace(a.scenario, lines)
    print(f"{len(lines)} trace lines in {a.out / 'trace.txt'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
