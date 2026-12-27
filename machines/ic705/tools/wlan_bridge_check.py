#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Boot 705E140, configure invented WLAN/user settings by touch, test host UDP CI-V.

    python3 machines/ic705/tools/wlan_bridge_check.py --ap --scope

Use the local QEMU build. Output includes private LCD captures and packet logs, so
use temporary/private storage. hostnet defaults off; this check opts in with loopback
binds and a port offset (1000 by default). --scope compares LAN with an independent
USB CI-V client in the same run. --ap and --scope can be used separately or together.
"""
from __future__ import annotations

import argparse
import json
import socket
import tempfile
import time
from pathlib import Path

from PIL import Image, ImageChops

import app_run
import probe_boot
import wlan_trace as menu
from wlan_client import Client


def scope_check(radio, client, seconds=3):
    """Observe real firmware waveform output on LAN and USB in the same interval."""
    for command in (b'\x27\x10\x01', b'\x27\x11\x01'):
        if client.civ(command) != b'\xfb':
            raise RuntimeError('scope enable was not acknowledged')
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as usb:
        usb.connect(str(radio.civ_sock))
        usb.setblocking(False)
        usb.sendall(b'\xfe\xfe\xa4\xe0\x27\x11\x01\xfd')
        buf, usb_frames = b'', []
        start = client.clock()
        first = len(client.civ_frames)
        wall_end = time.monotonic() + 90
        while client.clock() - start < seconds:
            if time.monotonic() > wall_end:
                raise TimeoutError('scope observation guest clock stalled')
            client.pump()
            try:
                buf += usb.recv(65536)
            except BlockingIOError:
                pass
            while b'\xfd' in buf:
                frame, buf = buf.split(b'\xfd', 1)
                if frame.startswith(b'\xfe\xfe'):
                    usb_frames.append((client.clock(), frame + b'\xfd'))
        stop = client.clock()
        # Disable waveform output on each transport, leaving the scope display up.
        usb.sendall(b'\xfe\xfe\xa4\xe0\x27\x11\x00\xfd')
        client.civ(b'\x27\x11\x00')
    result = {}
    for name, frames in (('lan', client.civ_frames[first:]), ('usb', usb_frames)):
        waves = [(t, f) for t, f in frames if start <= t <= stop and f[4:6] == b'\x27\x00']
        if not waves:
            raise RuntimeError(f'no 27 00 waveform data over {name}')
        # The first division includes mode, two five-byte frequencies and out-of-range.
        # Following divisions contain only waveform points. Division counts use BCD.
        sweeps, points, divisions = [], 0, []
        for t, f in waves:
            div = int(f'{f[7]:02x}')
            total = int(f'{f[8]:02x}')
            if div == 1:
                points, divisions = 0, []
            if not divisions and div != 1:
                continue  # observation can begin part way through a USB sweep
            divisions.append(div)
            points += len(f) - (22 if div == 1 else 10)
            if div == total:
                if divisions != list(range(1, total + 1)) or points != 475:
                    raise RuntimeError(f'incomplete {name} scope sweep: {divisions}, {points} points')
                sweeps.append(t)
        if len(sweeps) < 2:
            raise RuntimeError(f'too few complete scope sweeps over {name}')
        result[name] = dict(packets=len(waves), sweeps=len(sweeps), points=475,
                            frame_lengths=sorted({len(f) for _, f in waves}),
                            divisions=sorted({int(f'{f[8]:02x}') for _, f in waves}),
                            sweeps_per_second=(len(sweeps) - 1) / (sweeps[-1] - sweeps[0]))
    return result


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--flash', type=Path, default=probe_boot.PRIVATE / 'flash.bin')
    ap.add_argument('--out', type=Path)
    ap.add_argument('--offset', type=int, default=1000)
    ap.add_argument('--ap', action='store_true', help='use Access Point mode and a joining station')
    ap.add_argument('--scope', action='store_true', help='check LAN and USB scope waveform output')
    a = ap.parse_args()
    out = (a.out or Path(tempfile.mkdtemp(prefix='ic705-bridge-'))).resolve()
    repo = Path(__file__).resolve().parents[3]
    if out.is_relative_to(repo) and not out.is_relative_to(repo / 'private'):
        ap.error('LCD captures and firmware traces inside the checkout must stay under private/')
    out.mkdir(parents=True, exist_ok=True)
    extra = (f'-global ic705-cc3120.hostnet=on -global ic705-cc3120.hostaddr=127.0.0.1 '
             f'-global ic705-cc3120.port-offset={a.offset} -global ic705-cc3120.trace=on '
             f'-global ic705-cc3120.ssid={menu.STA_SSID} '
             f'-global ic705-cc3120.psk={menu.STA_KEY}')
    radio = app_run.Radio(a.flash, None, '2026-11-21T12:00:00',
                          probe_boot.ICOUNT_HEADLESS, extra, out / 'qemu.log', civ=a.scope)
    client = None
    try:
        steps = menu.wlan_set() + menu.network_control_on() + menu.remote_user()
        steps += (menu.access_point() if a.ap else
                  menu.wlan_on() + menu.station(menu.STA_KEY))
        steps += menu.power_cycle()
        if a.ap:
            steps += ['qom /machine/wlan join-station true', 'wait 1000']
        app_run.run(radio, steps, out)
        radio.shot(out / 'frequency-before.png')
        client = Client(offset=a.offset, clock=lambda: radio.vms() / 1000,
                        log=out / 'packets.jsonl')
        client.login()
        before = client.read_frequency()
        target = 14285000 if before != 14285000 else 14100000
        client.set_frequency(target)
        after = client.read_frequency()
        if after != target:
            raise RuntimeError(f'CI-V readback {after} != {target}')
        end = radio.vms() + 1500
        while radio.vms() < end:
            client.pump()
        radio.shot(out / 'frequency-after.png')
        # The main screen's large frequency digits, excluding clock/status animation.
        box = (85, 55, 410, 112)
        first = Image.open(out / 'frequency-before.png').crop(box).convert('RGB')
        second = Image.open(out / 'frequency-after.png').crop(box).convert('RGB')
        if ImageChops.difference(first, second).getbbox() is None:
            raise RuntimeError('CI-V changed the readback but the LCD frequency did not change')
        if not client.audio_packets:
            raise RuntimeError('negotiated RX audio but received no audio datagrams')
        result = dict(before_hz=before, after_hz=after, audio_packets=len(client.audio_packets),
                      audio_lengths=sorted({len(p) for p in client.audio_packets}),
                      lcd_frequency_changed=True, mode='ap' if a.ap else 'station',
                      login_ok=True, exchanges=client.exchanges,
                      capabilities=client.capabilities.hex(),
                      connection_before=client.connection_before.hex(),
                      connection_active=client.connection_active.hex(),
                      stream_request=client.stream_request.hex(),
                      stream_status=client.stream_status.hex())
        if a.scope:
            result['scope'] = scope_check(radio, client)
        (out / 'result.json').write_text(json.dumps(result, indent=2) + '\n')
        summary = {k: result[k] for k in ('mode', 'login_ok', 'before_hz', 'after_hz',
                                         'audio_packets', 'audio_lengths', 'lcd_frequency_changed')}
        if a.scope:
            summary['scope'] = result['scope']
        print('PASS: WLAN CI-V round trip and LCD changed:', json.dumps(summary), flush=True)
        print('private run:', out, flush=True)
    finally:
        if client:
            client.close()
        radio.close()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
