#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Small original Icom LAN client for the emulated IC-705 (loopback only).

Wire facts: CardSat docs/interfaces/ICOM_LAN_PROTOCOL.md (MIT project's public
protocol description), rigplane-core docs/internals/protocol.md (packet layout),
and observations recorded in ../notes/wlan-trace.md. No client source was used
in writing it; see wlan-trace.md for the later wfview comparison and the table's source.
This implements login, audio format negotiation and serialized CI-V, retaining received
CI-V frames and negotiation replies for the AP/scope checks and protocol observations.
"""
from __future__ import annotations

import argparse
import ipaddress
import json
import select
import socket
import struct
import time
from pathlib import Path

# Interoperability substitution constant, ASCII 32..126: CardSat ICOM_LAN_PROTOCOL.md section 6.
PASSCODE = bytes.fromhex(
    "47 5d 4c 42 66 20 23 46 4e 57 45 3d 67 76 60 41 62 39 59 2d "
    "68 7e 7c 65 7d 49 29 72 73 78 21 6e 5a 5e 4a 3e 71 2c 2a 54 "
    "3c 3a 63 4f 43 75 27 79 5b 35 70 48 6b 56 6f 34 32 6c 30 61 "
    "6d 7b 2f 4b 64 38 2b 2e 50 40 3f 55 33 37 25 77 24 26 74 "
    "6a 28 53 4d 69 22 5c 44 31 36 58 3b 7a 51 5f 52")


def passcode(text: str) -> bytes:
    if len(text) > 16 or any(not 32 <= ord(c) <= 126 for c in text):
        raise ValueError("credentials must be at most 16 printable ASCII characters")
    out = bytearray(16)
    for i, c in enumerate(text):
        n = ord(c) + i
        if n > 126:
            n = 32 + n % 127
        out[i] = PASSCODE[n - 32]
    return bytes(out)


def bcd_frequency(hz: int) -> bytes:
    if not 0 <= hz < 10**10:
        raise ValueError("frequency outside ten-digit CI-V encoding")
    return bytes(int(f"{hz:010d}"[i:i+2], 16) for i in range(8, -1, -2))


def frequency_bcd(data: bytes) -> int:
    if len(data) != 5 or any((b & 15) > 9 or (b >> 4) > 9 for b in data):
        raise ValueError("invalid CI-V frequency")
    return int(''.join(f'{b:02x}' for b in reversed(data)))


class Stream:
    def __init__(self, name, host, port, sid):
        self.name = name
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind((host, 0))
        self.sock.connect((host, port))
        self.sock.setblocking(False)
        self.local, self.remote = (sid & 0xffff0000) | self.sock.getsockname()[1], 0
        self.seq = self.inner = 0
        self.cache = {}
        self.last_idle = 0
        self.started = False

    def packet(self, length=16, kind=0, seq=0):
        return bytearray(struct.pack('<IHH', length, kind, seq) +
                         struct.pack('>II', self.local, self.remote) + bytes(length - 16))


class Client:
    def __init__(self, host='127.0.0.1', offset=1000, clock=None, log=None):
        if not ipaddress.IPv4Address(host).is_loopback:
            raise ValueError('the emulator check client only contacts IPv4 loopback')
        self.clock = clock or time.monotonic
        self.streams = [Stream(n, host, p + offset, 0x11220001 + i)
                        for i, (n, p) in enumerate(zip(('control', 'serial', 'audio'),
                                                     (50001, 50002, 50003)))]
        self.control, self.serial, self.audio = self.streams
        self.inbox = []
        self.log = open(log, 'w') if log else None
        self.audio_packets = []
        self.civ_frames = []
        self.exchanges = []
        self.auth = bytes(6)

    def record(self, stream, direction, data):
        if self.log:
            self.log.write(json.dumps(dict(t=self.clock(), stream=stream.name,
                                          direction=direction, length=len(data),
                                          hex=data.hex())) + '\n')
            self.log.flush()

    def send(self, stream, data, tracked=False):
        if tracked:
            stream.seq = (stream.seq + 1) & 65535
            struct.pack_into('<H', data, 6, stream.seq)
            stream.cache[stream.seq] = bytes(data)
            if len(stream.cache) > 128:
                del stream.cache[next(iter(stream.cache))]
        stream.sock.send(data)
        self.record(stream, 'tx', data)

    def pump(self):
        for s in self.streams:
            now = self.clock()
            if s.started and now - s.last_idle >= .1:
                self.send(s, s.packet(), tracked=True)
                s.last_idle = now
        readable, _, _ = select.select([s.sock for s in self.streams], [], [], .01)
        for s in self.streams:
            if s.sock not in readable:
                continue
            try:
                data = s.sock.recv(65535)
            except ConnectionRefusedError:
                continue
            self.record(s, 'rx', data)
            if len(data) < 16 or struct.unpack_from('<I', data)[0] not in (0, len(data)):
                continue
            kind, seq = struct.unpack_from('<HH', data, 4)
            if kind == 7 and len(data) == 21 and data[16] == 0:
                reply = s.packet(21, 7, seq)
                reply[16] = 1
                reply[17:] = data[17:]
                self.send(s, reply)
            elif kind == 1:
                requested = [seq] if len(data) == 16 else []
                for off in range(16, len(data) - 3, 4):
                    first, last = struct.unpack_from('<HH', data, off)
                    requested.extend(range(first, min(last, first + 127) + 1))
                for n in requested:
                    if n in s.cache:
                        self.send(s, s.cache[n])
            elif kind == 0 and len(data) > 16:
                if s is self.audio and data[16] in (0x80, 0x81):
                    self.audio_packets.append(data)
                if s is self.serial and data[16] == 0xc1 and len(data) >= 21:
                    size = struct.unpack_from('<H', data, 17)[0]
                    frame = data[21:]
                    if (len(frame) != size or not frame.startswith(b'\xfe\xfe') or
                            not frame.endswith(b'\xfd')):
                        raise RuntimeError('invalid LAN CI-V wrapper: ' + data.hex())
                    self.civ_frames.append((self.clock(), frame))
                self.inbox.append((s, data))
            elif kind in (4, 6):
                self.inbox.append((s, data))

    def wait_for(self, predicate, seconds=8):
        end, wall_end = self.clock() + seconds, time.monotonic() + max(30, seconds * 20)
        while self.clock() < end and time.monotonic() < wall_end:
            for i, (s, data) in enumerate(self.inbox):
                if predicate(s, data):
                    self.inbox.pop(i)
                    return data
            self.pump()
        raise TimeoutError('Icom LAN response timeout')

    def handshake(self, s):
        self.send(s, s.packet(kind=3))
        here = self.wait_for(lambda st, p: st is s and p[4] == 4)
        s.remote = struct.unpack_from('>I', here, 8)[0]
        self.send(s, s.packet(kind=6, seq=1))
        self.wait_for(lambda st, p: st is s and p[4] == 6)
        s.started = True
        s.last_idle = self.clock()

    def token(self, request):
        s = self.control
        p = s.packet(64)
        struct.pack_into('>I', p, 16, 48)
        p[20:22] = bytes((1, request))
        s.inner += 1
        struct.pack_into('>H', p, 22, s.inner)
        p[26:32] = self.auth
        self.send(s, p, True)

    def login(self, username='emu', password='testpass1', **stream_options):
        s = self.control
        self.handshake(s)
        p = s.packet(128)
        struct.pack_into('>I', p, 16, 112)
        p[20] = 1
        p[27] = 0x42
        p[64:80], p[80:96] = passcode(username), passcode(password)
        p[96:112] = b'emu-bridge'.ljust(16, b'\0')
        self.send(s, p, True)
        reply = self.wait_for(lambda st, p: st is s and len(p) == 96)
        if reply[48:52] != bytes(4):
            raise RuntimeError('firmware rejected invented login: ' + reply[48:52].hex())
        self.login_reply = reply
        self.auth = reply[26:32]
        self.token(2)
        self.token(5)
        self.capabilities = self.wait_for(lambda st, p: st is s and len(p) >= 168)
        self.connection_before = self.wait_for(lambda st, p: st is s and len(p) == 144)
        self.wait_for(lambda st, p: st is s and len(p) == 64 and p[21] == 5)
        status = self.request_stream(username=username, **stream_options)
        if status[48:52] != bytes(4) or not int.from_bytes(status[66:68], 'big'):
            raise RuntimeError('stream negotiation failed: ' + status.hex())
        self.connection_active = self.wait_for(lambda st, p: st is s and len(p) == 144)
        for stream in (self.serial, self.audio):
            self.handshake(stream)
        p = self.serial.packet(22)
        p[16:19] = b'\xc0\x01\x00'
        p[21] = 5
        self.send(self.serial, p, True)

    def request_stream(self, username='emu', rx=1, tx=0, rx_codec=4, tx_codec=4,
                       rx_rate=48000, tx_rate=48000):
        """Negotiate the firmware's audio format; serial accompanies this session."""
        s = self.control
        p = s.packet(144)
        struct.pack_into('>I', p, 16, 128)
        p[20:22] = b'\x01\x03'
        s.inner += 1
        struct.pack_into('>H', p, 22, s.inner)
        p[26:32] = self.auth
        p[32:48] = self.capabilities[66:82]
        p[64:80] = b'IC-705'.ljust(16, b'\0')
        p[96:112] = passcode(username)
        p[112:116] = bytes((rx, tx, rx_codec, tx_codec))
        struct.pack_into('>IIIII', p, 116, rx_rate, tx_rate,
                         self.serial.sock.getsockname()[1],
                         self.audio.sock.getsockname()[1], 300)
        self.send(s, p, True)
        status = self.wait_for(lambda st, p: st is s and len(p) == 80)
        self.stream_request, self.stream_status = bytes(p), status
        return status

    def stop_stream(self):
        self.token(4)
        return self.wait_for(lambda st, p: st is self.control and len(p) == 64 and p[21] == 4)

    def civ(self, payload):
        s = self.serial
        frame = b'\xfe\xfe\xa4\xe0' + payload + b'\xfd'
        p = s.packet(21 + len(frame))
        p[16] = 0xc1
        struct.pack_into('<H', p, 17, len(frame))
        s.inner += 1
        struct.pack_into('>H', p, 19, s.inner)
        p[21:] = frame
        start = self.clock()
        self.send(s, p, True)
        reply = self.wait_for(lambda st, p: st is s and len(p) > 26 and
                              p[16] == 0xc1 and p[21:25] == b'\xfe\xfe\xe0\xa4' and
                              (p[25:26] in (b'\xfb', b'\xfa') or
                               p[25:25 + min(2, len(payload))] == payload[:2]))
        self.exchanges.append(dict(command=payload.hex(), seconds=self.clock() - start))
        return reply[25:-1]

    def read_frequency(self):
        response = self.civ(b'\x03')
        if response[:1] != b'\x03':
            raise RuntimeError('unexpected frequency reply: ' + response.hex())
        return frequency_bcd(response[1:])

    def set_frequency(self, hz):
        if self.civ(b'\x05' + bcd_frequency(hz)) != b'\xfb':
            raise RuntimeError('firmware did not acknowledge frequency set')

    def close(self):
        if self.serial.started:
            p = self.serial.packet(22)
            p[16:19] = b'\xc0\x01\x00'
            self.send(self.serial, p, True)
        if self.control.started and any(self.auth):
            self.token(1)
        for s in self.streams:
            if s.started:
                try:
                    self.send(s, s.packet(kind=5))
                except OSError:
                    pass
            s.sock.close()
        if self.log:
            self.log.close()


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--offset', type=int, default=1000)
    ap.add_argument('--username', default='emu')
    ap.add_argument('--password', default='testpass1')
    ap.add_argument('--frequency', type=int, default=14285000)
    ap.add_argument('--log', type=Path)
    a = ap.parse_args()
    c = Client(offset=a.offset, log=a.log)
    try:
        c.login(a.username, a.password)
        print('frequency before:', c.read_frequency())
        c.set_frequency(a.frequency)
        got = c.read_frequency()
        if got != a.frequency:
            raise RuntimeError(f'frequency readback {got} != {a.frequency}')
        print('frequency after:', got)
    finally:
        c.close()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
