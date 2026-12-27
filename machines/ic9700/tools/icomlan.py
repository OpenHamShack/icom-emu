#!/usr/bin/env python3
"""Client for the IC-9700's network remote protocol (Icom's RS-BA1 UDP protocol).

Written to test the emulated radio's LAN server once the Ethernet model exists, against
the real E1.50 firmware - so this is a client only; there is deliberately no fake radio.

Three UDP streams, each with the same 16-byte header and the same handshake:
  control (50001)  discover, login, token, capabilities, stream request
  CI-V    (50002)  CI-V frames in both directions; the scope arrives here as 27 00 frames
  audio   (50003)  RX audio from the radio, TX audio to it
The CI-V and audio ports are whatever the radio's status reply names; --civ/--audio
override that. Session order and every layout are in machines/ic9700/notes/lan-protocol.md.

Layouts come from two open-source clients, read for the wire format only; this is an
independent implementation, no code copied:
  - wfview (GPLv3), include/packettypes.h and src/radio/icomudp{base,handler,civdata,audio}.cpp,
    https://gitlab.com/eliggett/wfview (read at master e2235b2, 2026-11, and tag v2.03)
  - kappanhang (MIT), controlstream.go, streamcommon.go, pkt0.go, pkt7.go, serialstream.go,
    audiostream.go, passcode.go, https://github.com/nonoo/kappanhang
Where the two differ (open magic 0x04 vs 0x05, when the stream request goes out) this
follows wfview, the one still maintained and the one that lists the 9700; the notes say
which way each one went. The recorded radio replies in the self-test are kappanhang's
captures from an IC-705 (same server code family).

The login scramble table is also in the 9700's own firmware: main.bin VA 0x203c7434
(E1.50), 95 bytes identical to the published one. --selftest checks that when main.bin is
present.

Never point this at a real radio on the LAN: the workstation IC-9700 is in use by others. The
targets are 127.0.0.1 or the emulator's address.

Usage:
  icomlan.py HOST [--ctl PORT --civ PORT --audio PORT] --user U --password P [--dump] CMD
    probe              log in, print capabilities and the stream ports, log out
    civ HEX            send one CI-V command and print the replies; HEX is either a whole
                       frame (FE FE A2 E0 .. FD) or just the command bytes ("03", "1C 00")
    freq               read the operating frequency (CI-V 03)
    rx-audio SECS OUT.wav   record SECS seconds of RX audio
    tx-audio IN.wav    send IN.wav as TX audio (--ptt keys the radio around it via CI-V 1C 00)
    scope SECS         turn the scope's data output on, collect 27 00 sweeps for SECS seconds
  icomlan.py --selftest  build and parse every packet type, check the scramble; no network
"""
from __future__ import annotations

import argparse
import os
import random
import select
import socket
import struct
import sys
import time
import wave
from pathlib import Path

CTL_PORT, CIV_PORT, AUDIO_PORT = 50001, 50002, 50003
RADIO_CIV, CTRL_CIV = 0xA2, 0xE0  # IC-9700 default CI-V address; controller

# ---------------------------------------------------------------------------------------
# Passcode scramble. Position-dependent substitution over printable ASCII: the client
# adds the character's index in the string, wraps within 0x20..0x7e, and looks the result
# up in this permutation. The radio inverts it (firmware 0x20200b38: find the byte in the
# table, subtract the position, mod 95, +0x20). Only the first 16 characters count.
SCRAMBLE = bytes.fromhex(
    "475d4c42662023464e57453d677660416239592d687e7c657d4929727378216e"
    "5a5e4a3e712c2a543c3a634f437527795b3570486b566f34326c30616d7b2f4b"
    "64382b2e50403f55333725772426746a28534d69225c443136583b7a515f52")
assert len(SCRAMBLE) == 95 and sorted(SCRAMBLE) == list(range(0x20, 0x7f))
FW_TABLE_VA, FW_BASE = 0x203c7434, 0x20005000


def scramble(text: str) -> bytes:
    """16-byte field as sent in login/conninfo: scrambled, NUL padded."""
    out = bytearray(16)
    for i, ch in enumerate(text.encode("ascii")[:16]):
        p = ch + i
        if p > 126:
            p = 32 + p % 127
        # Below 0x20 the published clients index a zero-filled part of their table; a
        # control character in a password is not something worth reproducing.
        out[i] = SCRAMBLE[p - 32] if 32 <= p <= 126 else 0
    return bytes(out)


def unscramble(field: bytes) -> str:
    """The radio's side, for the self-test: invert scramble()."""
    chars = []
    for i, b in enumerate(field):
        if b == 0:
            break
        if b not in SCRAMBLE:
            chars.append("?")  # not a scrambled field (e.g. the radio's conninfo)
            continue
        c = SCRAMBLE.index(b) + 32 - i
        while c < 32:
            c += 95
        chars.append(chr(c))
    return "".join(chars)


# ---------------------------------------------------------------------------------------
# Packets. Every packet starts with the same header, all little-endian:
#   0x00 u32 length   0x04 u16 type   0x06 u16 seq   0x08 u32 sender id   0x0c u32 receiver id
# Inside the auth packets (token/login/status/conninfo/capabilities) the payload size and
# inner sequence are big-endian, as are ports and sample rates; the token and token-request
# fields are opaque bytes echoed back, so they are kept as bytes here.
HDR = struct.Struct("<IHHII")

T_IDLE, T_RETRANSMIT, T_ARE_YOU_THERE, T_I_AM_HERE, T_DISCONNECT, T_READY, T_PING = 0, 1, 3, 4, 5, 6, 7
CONTROL_NAMES = {0: "idle", 1: "retransmit", 3: "are-you-there", 4: "i-am-here",
                 5: "disconnect", 6: "are-you-ready/i-am-ready", 7: "ping"}

# Auth request types (byte 0x15): 0x00 login, 0x01 token remove, 0x02 token ack,
# 0x03 conninfo/stream request, 0x05 token renew.
TOK_REMOVE, TOK_ACK, TOK_RENEW = 0x01, 0x02, 0x05

LEN_CONTROL, LEN_PING, LEN_OPENCLOSE, LEN_TOKEN = 0x10, 0x15, 0x16, 0x40
LEN_STATUS, LEN_LOGIN_RESP, LEN_LOGIN, LEN_CONNINFO = 0x50, 0x60, 0x80, 0x90
LEN_CAP_HDR, LEN_RADIO_CAP = 0x42, 0x66
CIV_HDR, AUDIO_HDR = 0x15, 0x18
AUDIO_CHUNK = 1364  # firmware clamps the payload to 0x554 (0x201fe2a8)


def _cstr(b: bytes) -> str:
    return b.split(b"\0", 1)[0].decode("latin-1")


def _field(s: str | bytes, n: int) -> bytes:
    b = s.encode("latin-1") if isinstance(s, str) else s
    return b[:n].ljust(n, b"\0")


def build_control(ptype: int, seq: int, sent: int, rcvd: int) -> bytes:
    return HDR.pack(LEN_CONTROL, ptype, seq, sent, rcvd)


def build_ping(seq: int, sent: int, rcvd: int, reply: bool, t: int) -> bytes:
    return HDR.pack(LEN_PING, T_PING, seq, sent, rcvd) + struct.pack("<BI", int(reply), t & 0xFFFFFFFF)


def build_retransmit(sent: int, rcvd: int, seqs: list[int]) -> bytes:
    """One seq rides in the header of a 0x10 packet; several follow it as (seq, seq) pairs."""
    if len(seqs) == 1:
        return build_control(T_RETRANSMIT, seqs[0], sent, rcvd)
    body = b"".join(struct.pack("<HH", s, s) for s in seqs)
    return HDR.pack(LEN_CONTROL + len(body), T_RETRANSMIT, 0, sent, rcvd) + body


def _auth(length: int, reqtype: int, innerseq: int, tokreq: bytes, token: bytes,
          sent: int, rcvd: int) -> bytearray:
    p = bytearray(length)
    HDR.pack_into(p, 0, length, 0, 0, sent, rcvd)
    struct.pack_into(">I", p, 0x10, length - 0x10)
    p[0x14], p[0x15] = 0x01, reqtype           # 0x01 request, 0x02 reply
    struct.pack_into(">H", p, 0x16, innerseq & 0xFFFF)
    p[0x1A:0x1C], p[0x1C:0x20] = tokreq, token
    return p


def build_login(sent: int, rcvd: int, innerseq: int, tokreq: bytes, user: str,
                password: str, name: str) -> bytes:
    p = _auth(LEN_LOGIN, 0x00, innerseq, tokreq, b"\0" * 4, sent, rcvd)
    p[0x40:0x50], p[0x50:0x60] = scramble(user), scramble(password)
    p[0x60:0x70] = _field(name, 16)  # computer name, plain text; shown as the radio's user
    return bytes(p)


def build_token(sent: int, rcvd: int, innerseq: int, tokreq: bytes, token: bytes, magic: int) -> bytes:
    p = _auth(LEN_TOKEN, magic, innerseq, tokreq, token, sent, rcvd)
    struct.pack_into(">H", p, 0x24, 0x0798)  # wfview's "resetcap"; kappanhang leaves it 0
    return bytes(p)


def build_conninfo(sent: int, rcvd: int, innerseq: int, tokreq: bytes, token: bytes,
                   radio_id: bytes, radio_name: str, user: str, rx_codec: int, tx_codec: int,
                   rx_rate: int, tx_rate: int, civ_port: int, audio_port: int,
                   tx_buffer_ms: int, tx_enable: bool) -> bytes:
    """Stream request. radio_id is the 16 bytes at 0x20 of the radio's capability entry
    (a GUID, or 7 zeros + commoncap 0x8010 + 0 + MAC); the radio matches it."""
    p = _auth(LEN_CONNINFO, 0x03, innerseq, tokreq, token, sent, rcvd)
    p[0x20:0x30] = _field(radio_id, 16)
    p[0x40:0x60] = _field(radio_name, 32)
    p[0x60:0x70] = scramble(user)
    p[0x70], p[0x71] = 1, int(tx_enable)
    p[0x72], p[0x73] = rx_codec, tx_codec if tx_enable else 0
    struct.pack_into(">IIIII", p, 0x74, rx_rate, tx_rate if tx_enable else 0,
                     civ_port, audio_port, tx_buffer_ms)
    p[0x88] = 1  # "convert"; both clients set it
    return bytes(p)


def build_civ(sent: int, rcvd: int, civseq: int, data: bytes) -> bytes:
    return (HDR.pack(CIV_HDR + len(data), 0, 0, sent, rcvd)
            + struct.pack("<BH", 0xC1, len(data)) + struct.pack(">H", civseq & 0xFFFF) + data)


def build_openclose(sent: int, rcvd: int, civseq: int, close: bool, open_magic: int = 0x04) -> bytes:
    return (HDR.pack(LEN_OPENCLOSE, 0, 0, sent, rcvd) + struct.pack("<HB", 0x01C0, 0)
            + struct.pack(">H", civseq & 0xFFFF) + bytes([0x00 if close else open_magic]))


def build_audio(sent: int, rcvd: int, audioseq: int, pcm: bytes) -> bytes:
    ident = 0x9781 if len(pcm) == 0xA0 else 0x0080  # wfview: 0x9781 for 160-byte frames
    return (HDR.pack(AUDIO_HDR + len(pcm), 0, 0, sent, rcvd) + struct.pack("<H", ident)
            + struct.pack(">HHH", audioseq & 0xFFFF, 0, len(pcm)) + pcm)


def build_status(sent: int, rcvd: int, tokreq: bytes, token: bytes, error: int,
                 civ_port: int, audio_port: int, disc: int = 0) -> bytes:
    """The radio's reply to a stream request. Only for the self-test."""
    p = _auth(LEN_STATUS, 0x03, 0, tokreq, token, sent, rcvd)
    p[0x14] = 0x02
    struct.pack_into("<I", p, 0x30, error)
    p[0x40] = disc
    struct.pack_into(">H", p, 0x42, civ_port)
    struct.pack_into(">H", p, 0x46, audio_port)
    return bytes(p)


def _auth_fields(p: bytes) -> dict:
    return {"payload": struct.unpack_from(">I", p, 0x10)[0], "reqreply": p[0x14],
            "reqtype": p[0x15], "innerseq": struct.unpack_from(">H", p, 0x16)[0],
            "tokreq": bytes(p[0x1A:0x1C]), "token": bytes(p[0x1C:0x20])}


def parse_radio_cap(e: bytes) -> dict:
    commoncap = struct.unpack_from("<H", e, 7)[0]
    return {"id": bytes(e[0:16]), "commoncap": commoncap,
            "mac": e[10:16].hex(":") if commoncap == 0x8010 else None,
            "name": _cstr(e[0x10:0x30]), "audio": _cstr(e[0x30:0x50]),
            "conntype": struct.unpack_from(">H", e, 0x50)[0], "civ": e[0x52],
            "rxsample": struct.unpack_from(">H", e, 0x53)[0],
            "txsample": struct.unpack_from(">H", e, 0x55)[0],
            "enable": bytes(e[0x57:0x5A]).hex(), "baud": struct.unpack_from(">I", e, 0x5A)[0],
            "capf": struct.unpack_from(">H", e, 0x5E)[0], "capg": struct.unpack_from(">H", e, 0x61)[0]}


def parse(p: bytes, stream: str = "control") -> dict:
    """Classify and decode one datagram. As in both reference clients the datagram length,
    not the length field, picks the layout: the radio sends pings with length 0."""
    n = len(p)
    if n < 0x10:
        return {"kind": "short", "len": n}
    length, ptype, seq, sent, rcvd = HDR.unpack_from(p)
    d = {"len": n, "type": ptype, "seq": seq, "sent": sent, "rcvd": rcvd}
    if ptype == T_RETRANSMIT and n > LEN_CONTROL:
        d.update(kind="retransmit", seqs=[s for s, in struct.iter_unpack("<H", p[0x10:n - n % 2])])
    elif n == LEN_CONTROL:
        d.update(kind="retransmit" if ptype == T_RETRANSMIT else "control",
                 name=CONTROL_NAMES.get(ptype, hex(ptype)))
        if ptype == T_RETRANSMIT:
            d["seqs"] = [seq]
    elif n == LEN_PING and ptype == T_PING:
        reply, t = struct.unpack_from("<BI", p, 0x10)
        d.update(kind="ping", reply=reply, time=t)
    elif stream == "civ" and n == LEN_OPENCLOSE:
        d.update(kind="openclose", data=struct.unpack_from("<H", p, 0x10)[0],
                 civseq=struct.unpack_from(">H", p, 0x13)[0], magic=p[0x15])
    elif stream == "civ" and n > CIV_HDR and p[0x10] == 0xC1:
        dl = struct.unpack_from("<H", p, 0x11)[0]
        d.update(kind="civ", datalen=dl, civseq=struct.unpack_from(">H", p, 0x13)[0],
                 data=bytes(p[CIV_HDR:]), ok=dl + CIV_HDR == n)
    elif stream == "audio" and n > AUDIO_HDR:
        ident = struct.unpack_from("<H", p, 0x10)[0]
        aseq, _, dl = struct.unpack_from(">HHH", p, 0x12)
        d.update(kind="audio", ident=ident, audioseq=aseq, datalen=dl, data=bytes(p[AUDIO_HDR:]))
    elif stream == "control" and n == LEN_TOKEN:
        d.update(kind="token", **_auth_fields(p), response=struct.unpack_from("<I", p, 0x30)[0])
    elif stream == "control" and n == LEN_STATUS:
        d.update(kind="status", **_auth_fields(p), error=struct.unpack_from("<I", p, 0x30)[0],
                 disc=p[0x40], civ_port=struct.unpack_from(">H", p, 0x42)[0],
                 audio_port=struct.unpack_from(">H", p, 0x46)[0])
    elif stream == "control" and n == LEN_LOGIN_RESP:
        d.update(kind="login_resp", **_auth_fields(p), error=struct.unpack_from("<I", p, 0x30)[0],
                 connection=_cstr(p[0x40:0x50]))
    elif stream == "control" and n == LEN_LOGIN:
        d.update(kind="login", **_auth_fields(p), user=unscramble(p[0x40:0x50]),
                 password=unscramble(p[0x50:0x60]), name=_cstr(p[0x60:0x70]))
    elif stream == "control" and n == LEN_CONNINFO:
        d.update(kind="conninfo", **_auth_fields(p), id=bytes(p[0x20:0x30]),
                 name=_cstr(p[0x40:0x60]))
        # The same 0x90 layout goes both ways with different contents from 0x60 on, and
        # the request/reply byte does not tell them apart (wfserver sends 0x01 where an
        # IC-705 sends 0x03), so decode both readings and let the direction pick.
        d.update(user=unscramble(p[0x60:0x70]), rx_enable=p[0x70], tx_enable=p[0x71],
                 rx_codec=p[0x72], tx_codec=p[0x73])
        (d["rx_rate"], d["tx_rate"], d["civ_port"], d["audio_port"],
         d["tx_buffer"]) = struct.unpack_from(">IIIII", p, 0x74)
        d.update(busy=struct.unpack_from("<I", p, 0x60)[0], computer=_cstr(p[0x64:0x74]),
                 ip=socket.inet_ntoa(p[0x84:0x88]))
    elif stream == "control" and n >= LEN_CAP_HDR and (n - LEN_CAP_HDR) % LEN_RADIO_CAP == 0:
        d.update(kind="capabilities", **_auth_fields(p),
                 numradios=struct.unpack_from(">H", p, 0x40)[0],
                 radios=[parse_radio_cap(p[o:o + LEN_RADIO_CAP])
                         for o in range(LEN_CAP_HDR, n, LEN_RADIO_CAP)])
    else:
        d["kind"] = "unknown"
    return d


# ---------------------------------------------------------------------------------------
# CI-V helpers

def civ_frames(data: bytes) -> list[bytes]:
    """Split a CI-V payload into FE FE .. FD frames (a packet can carry more than one)."""
    out, i = [], 0
    while True:
        s = data.find(b"\xfe\xfe", i)
        if s < 0:
            return out
        e = data.find(b"\xfd", s + 2)
        if e < 0:
            return out
        out.append(data[s:e + 1])
        i = e + 1


def bcd_le(b: bytes) -> int:
    """Icom frequency: BCD, least significant byte first."""
    v = 0
    for byte in reversed(b):
        v = v * 100 + (byte >> 4) * 10 + (byte & 0x0F)
    return v


def civ_frame(cmd: bytes, to: int = RADIO_CIV, frm: int = CTRL_CIV) -> bytes:
    return bytes([0xFE, 0xFE, to, frm]) + cmd + b"\xfd"


def parse_hex(s: str) -> bytes:
    return bytes.fromhex(s.replace(" ", "").replace(":", "").replace(",", ""))


def scope_frame(f: bytes) -> dict | None:
    """Decode a 27 00 waveform frame. Serial CI-V splits a sweep into numbered divisions
    (seq 1 = header, then 50 pixels each); over the LAN the 9700 sends the whole sweep in one
    frame (wfview splits it itself when len == 490: 11 divisions). Layout after FE FE E0 A2:
      27 00 <main/sub> <seq BCD> <max BCD> [seq 1: <mode> <f1 5B BCD> <f2 5B BCD> <oor>] <pixels>"""
    if len(f) < 10 or f[4:6] != b"\x27\x00":
        return None
    body = f[6:-1]
    d = {"rx": body[0], "seq": bcd_le(body[1:2]), "max": bcd_le(body[2:3]), "len": len(f)}
    rest = body[3:]
    if d["seq"] == 1 and len(rest) >= 12:
        d.update(mode=rest[0], f1=bcd_le(rest[1:6]), f2=bcd_le(rest[6:11]), oor=rest[11])
        rest = rest[12:]
    d["pixels"] = bytes(rest)
    return d


# ---------------------------------------------------------------------------------------
# Audio codecs (conninfo byte 0x72/0x73). 0x04 is what kappanhang always uses.
CODECS = {0x01: ("ulaw", 1, 1), 0x02: ("pcm8", 1, 1), 0x04: ("pcm16", 2, 1),
          0x08: ("pcm8", 1, 2), 0x10: ("pcm16", 2, 2), 0x20: ("ulaw", 1, 2)}


def ulaw_decode(data: bytes) -> bytes:
    out = bytearray()
    for u in data:
        u = ~u & 0xFF
        t = (((u & 0x0F) << 3) + 0x84) << ((u & 0x70) >> 4)
        out += struct.pack("<h", (0x84 - t) if u & 0x80 else (t - 0x84))
    return bytes(out)


def to_pcm16(codec: int, data: bytes) -> bytes:
    kind = CODECS[codec][0]
    if kind == "pcm16":
        return data
    if kind == "pcm8":
        return b"".join(struct.pack("<h", (b - 128) << 8) for b in data)
    return ulaw_decode(data)


def read_wav_pcm16(path: str, rate: int, channels: int) -> bytes:
    """Read a 16-bit WAV, mixed/duplicated to `channels` and resampled (linear) to `rate`."""
    with wave.open(path, "rb") as w:
        if w.getsampwidth() != 2:
            raise SystemExit(f"{path}: need 16-bit PCM, got {8 * w.getsampwidth()}-bit")
        src_ch, src_rate = w.getnchannels(), w.getframerate()
        raw = w.readframes(w.getnframes())
    s = struct.unpack(f"<{len(raw) // 2}h", raw[:len(raw) // 2 * 2])
    mono = [sum(s[i:i + src_ch]) // src_ch for i in range(0, len(s), src_ch)]
    if src_rate != rate and mono:
        n = int(len(mono) * rate / src_rate)
        step = src_rate / rate
        res = []
        for k in range(n):
            x = k * step
            i = int(x)
            j = min(i + 1, len(mono) - 1)
            res.append(int(mono[i] + (mono[j] - mono[i]) * (x - i)))
        mono = res
    if channels == 2:
        return b"".join(struct.pack("<hh", v, v) for v in mono)
    return struct.pack(f"<{len(mono)}h", *mono)


# ---------------------------------------------------------------------------------------
# Streams and the session

class Dumper:
    def __init__(self, enabled: bool, full: bool):
        self.enabled, self.full, self.t0 = enabled, full, time.monotonic()

    def __call__(self, name: str, direction: str, pkt: bytes):
        if not self.enabled:
            return
        d = parse(pkt, name)
        kind = d.get("kind", "?")
        if kind == "control":
            kind = d["name"]
        elif kind in ("token", "conninfo", "status", "login", "login_resp", "capabilities"):
            kind = f"{kind} reqtype={d['reqtype']:#04x}"
        shown = pkt if self.full or len(pkt) <= 96 else pkt[:96]
        more = "" if len(shown) == len(pkt) else f" (+{len(pkt) - len(shown)})"
        print(f"{time.monotonic() - self.t0:8.3f} {name:7s} {direction} {len(pkt):4d} "
              f"seq={d.get('seq', 0):5d} {kind}: {shown.hex(' ')}{more}", file=sys.stderr, flush=True)


class Stream:
    """One UDP stream: handshake, tracked sends, retransmits, pings and idles."""

    def __init__(self, name: str, host: str, port: int, dump: Dumper, local_port: int = 0,
                 idles: bool = True):
        self.name, self.addr, self.dump, self.idles = name, (host, port), dump, idles
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("", local_port))
        self.sock.connect(self.addr)
        lip, self.local_port = self.sock.getsockname()
        ip = socket.inet_aton(lip)
        # Our id: the low two bytes of our address and our port (wfview's choice; the
        # radio only echoes it back).
        self.my_id = (ip[2] << 24) | (ip[3] << 16) | self.local_port
        self.remote_id = 0
        self.send_seq = 1
        self.ping_seq = 0
        self.txbuf: dict[int, bytes] = {}
        self.here = self.ready = False
        self.next_ayt = self.next_ping = self.next_idle = 0.0
        self.last_rx_seq: int | None = None
        self.lost = 0
        self.t0 = time.monotonic()

    def raw(self, pkt: bytes):
        self.dump(self.name, ">", pkt)
        try:
            self.sock.send(pkt)
        except ConnectionRefusedError:
            pass  # ICMP from a closed port; the handshake timeout reports it

    def tracked(self, pkt: bytes):
        p = bytearray(pkt)
        struct.pack_into("<H", p, 6, self.send_seq)
        self.txbuf[self.send_seq] = bytes(p)
        self.txbuf.pop((self.send_seq - 500) & 0xFFFF, None)
        self.send_seq = (self.send_seq + 1) & 0xFFFF
        self.raw(bytes(p))
        self.next_idle = time.monotonic() + 0.1

    def control(self, ptype: int, seq: int = 0, tracked: bool = False):
        pkt = build_control(ptype, seq, self.my_id, self.remote_id)
        self.tracked(pkt) if tracked else self.raw(pkt)

    def tick(self, now: float):
        if not self.here and now >= self.next_ayt:
            self.control(T_ARE_YOU_THERE)
            self.next_ayt = now + 0.5
        if self.here and now >= self.next_ping:
            self.raw(build_ping(self.ping_seq, self.my_id, self.remote_id, False,
                                int((now - self.t0) * 1000)))
            self.ping_seq = (self.ping_seq + 1) & 0xFFFF
            self.next_ping = now + 0.5
        if self.ready and self.idles and now >= self.next_idle:
            self.control(T_IDLE, tracked=True)

    def receive(self) -> dict | None:
        try:
            pkt = self.sock.recv(65536)
        except (BlockingIOError, ConnectionRefusedError):
            return None
        self.dump(self.name, "<", pkt)
        d = parse(pkt, self.name)
        d["raw"] = pkt
        k = d.get("kind")
        if k == "control" and d["type"] == T_I_AM_HERE and not self.here:
            self.here, self.remote_id = True, d["sent"]
            self.control(T_READY, seq=1)
        elif k == "control" and d["type"] == T_READY:
            self.ready = True
        elif k == "ping" and d["reply"] == 0:
            self.raw(build_ping(d["seq"], self.my_id, self.remote_id, True, d["time"]))
        elif k == "retransmit":
            for s in d["seqs"]:
                old = self.txbuf.get(s)
                # Unknown seq: answer with an idle carrying it, as both clients do.
                self.raw(old if old else build_control(T_IDLE, s, self.my_id, self.remote_id))
        if k not in ("ping", "retransmit", "short") and d.get("seq"):
            if self.last_rx_seq is not None:
                gap = (d["seq"] - self.last_rx_seq - 1) & 0xFFFF
                if 0 < gap < 1000:
                    self.lost += gap
            if self.last_rx_seq is None or 0 < ((d["seq"] - self.last_rx_seq) & 0xFFFF) < 1000:
                self.last_rx_seq = d["seq"]
        return d

    def close(self):
        if self.here:
            self.control(T_DISCONNECT)
            self.control(T_DISCONNECT)
        self.sock.close()


class LanError(Exception):
    pass


class Session:
    def __init__(self, host: str, user: str, password: str, ctl_port: int = CTL_PORT,
                 civ_port: int | None = None, audio_port: int | None = None,
                 dump: Dumper | None = None, name: str = "icomlan", rx_codec: int = 0x04,
                 rate: int = 48000, tx_enable: bool = False, open_magic: int = 0x04,
                 verbose: bool = True):
        self.host, self.user, self.password = host, user, password
        self.civ_port_override, self.audio_port_override = civ_port, audio_port
        self.dump = dump or Dumper(False, False)
        self.name, self.rx_codec, self.rate = name, rx_codec, rate
        self.tx_enable, self.open_magic, self.verbose = tx_enable, open_magic, verbose
        self.ctl = Stream("control", host, ctl_port, self.dump)
        self.civ: Stream | None = None
        self.audio: Stream | None = None
        self.inner_seq = 0x30
        self.tokreq = struct.pack("<H", random.randrange(1, 0x10000))
        self.token = b"\0" * 4
        self.logged_in = self.stream_requested = self.stream_ok = False
        self.connection = ""
        self.radios: list[dict] = []
        self.radio_users: list[dict] = []
        self.ports: tuple[int, int] | None = None
        self.next_token = 0.0
        self.caps_at = 0.0
        self.renew_sent = False
        self.civ_seq = 0
        self.audio_seq = 0
        self.civ_rx: list[bytes] = []
        self.audio_rx: list[tuple[int, bytes]] = []
        self.on_civ = None

    def log(self, *a):
        if self.verbose:
            print(*a, flush=True)

    # --- pump ---------------------------------------------------------------------------
    def streams(self) -> list[Stream]:
        return [s for s in (self.ctl, self.civ, self.audio) if s]

    def pump(self, until: float):
        while True:
            now = time.monotonic()
            for s in self.streams():
                s.tick(now)
            self.tick(now)
            if now >= until:
                return
            r, _, _ = select.select([s.sock for s in self.streams()], [], [], min(0.02, until - now))
            for s in self.streams():
                if s.sock in r:
                    d = s.receive()
                    if d:
                        self.handle(s, d)

    def wait(self, cond, timeout: float, what: str):
        end = time.monotonic() + timeout
        while not cond():
            if time.monotonic() >= end:
                raise LanError(f"timeout after {timeout:g}s waiting for {what}")
            self.pump(min(end, time.monotonic() + 0.05))

    def tick(self, now: float):
        if self.logged_in and now >= self.next_token:
            self.send_token(TOK_RENEW)
            self.next_token = now + 60
        # wfview requests the stream when the radio's conninfo says it is free; kappanhang
        # when a token renew succeeds. If no conninfo comes within 2 s, try the latter.
        if self.radios and not self.stream_requested and not self.renew_sent and now - self.caps_at > 2:
            self.renew_sent = True
            self.send_token(TOK_RENEW)

    # --- control stream -----------------------------------------------------------------
    def next_inner(self) -> int:
        self.inner_seq += 1
        return self.inner_seq - 1

    def send_token(self, magic: int):
        self.ctl.tracked(build_token(self.ctl.my_id, self.ctl.remote_id, self.next_inner(),
                                     self.tokreq, self.token, magic))

    def request_stream(self):
        r = self.radios[0]
        self.stream_requested = True
        self.log(f"requesting streams from {r['name']}")
        self.civ_local = self._free_udp_port()
        self.audio_local = self._free_udp_port()
        self.ctl.tracked(build_conninfo(
            self.ctl.my_id, self.ctl.remote_id, self.next_inner(), self.tokreq, self.token,
            r["id"], r["name"], self.user, self.rx_codec, self.rx_codec if self.tx_enable else 0,
            self.rate, self.rate, self.civ_local, self.audio_local, 150, self.tx_enable))

    @staticmethod
    def _free_udp_port() -> int:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.bind(("", 0))
            return s.getsockname()[1]

    def handle(self, s: Stream, d: dict):
        k = d.get("kind")
        if s is self.ctl:
            self.handle_ctl(d)
        elif s is self.civ and k == "civ":
            self.civ_rx.append(d["data"])
            if self.on_civ:
                self.on_civ(d["data"])
        elif s is self.audio and k == "audio":
            self.audio_rx.append((d["audioseq"], d["data"]))

    def handle_ctl(self, d: dict):
        k = d.get("kind")
        if k == "control" and d["type"] == T_READY and not self.logged_in and not getattr(self, "login_sent", False):
            self.login_sent = True
            self.ctl.tracked(build_login(self.ctl.my_id, self.ctl.remote_id, self.next_inner(),
                                         self.tokreq, self.user, self.password, self.name))
        # Not checking the request/reply byte: an IC-705 sends 0x02, wfserver 0x01, and
        # wfview's client ignores it. The token request echo is what identifies our reply.
        elif k == "login_resp":
            self.connection = d["connection"]
            if d["error"] == 0xFEFFFFFF:
                raise LanError("login refused: invalid username/password")
            if d["tokreq"] == self.tokreq and not self.logged_in:
                self.token, self.logged_in = d["token"], True
                self.log(f"login ok (connection {self.connection or '?'})")
                self.send_token(TOK_ACK)
                self.next_token = time.monotonic() + 60
        elif k == "token" and d["reqreply"] == 0x02 and d["reqtype"] == TOK_RENEW:
            if d["response"] == 0:
                self.log("token renew ok")
                if self.radios and not self.stream_requested:
                    self.request_stream()
            elif d["response"] == 0xFFFFFFFF:
                raise LanError("radio rejected the token renew")
        elif k == "capabilities":
            self.radios = d["radios"]
            self.caps_at = time.monotonic()
            for r in self.radios:
                self.log(f"radio: {r['name']} audio={r['audio']!r} civ={r['civ']:#04x} "
                         f"mac={r['mac']} commoncap={r['commoncap']:#06x} baud={r['baud']} "
                         f"rxsample={r['rxsample']:#06x} txsample={r['txsample']:#06x}")
        elif k == "conninfo":
            self.radio_users.append(d)
            self.log(f"conninfo: {d['name']} busy={d['busy']} computer={d['computer']!r} ip={d['ip']}")
            if not self.stream_requested and self.radios:
                if d["busy"] and d["computer"] and d["computer"] != self.name[:16]:
                    raise LanError(f"radio in use by {d['computer']} ({d['ip']})")
                self.request_stream()
        elif k == "status":
            if d["error"] == 0xFFFFFFFF:
                raise LanError("stream request failed (radio says: try rebooting it)")
            if d["error"] == 0 and d["disc"] == 1:
                raise LanError("radio disconnected us")
            # A second client while another holds the radio (busy=1 in its conninfo) is
            # answered with error FF FF FF FD and ports 0 (emulated E1.50, seen by the Icom
            # Docs session on 23 Nov). Reporting that as "granted, port 0" hid the refusal,
            # so any non-zero error or a zero port is one.
            if d["error"] or not d["civ_port"] or not d["audio_port"]:
                raise LanError(f"stream request refused (error {d['error']:#010x}, ports "
                               f"{d['civ_port']}/{d['audio_port']}): radio in use by another client?")
            self.ports = (d["civ_port"], d["audio_port"])
            self.stream_ok = True
            self.log(f"streams granted: civ port {d['civ_port']}, audio port {d['audio_port']}")

    # --- public steps -------------------------------------------------------------------
    def login(self, timeout: float = 5.0):
        self.log(f"connecting to {self.host}:{self.ctl.addr[1]}")
        self.wait(lambda: self.ctl.here, timeout, "i-am-here on the control port")
        self.wait(lambda: self.logged_in, timeout, "login reply")

    def open_streams(self, civ: bool = True, audio: bool = True, timeout: float = 5.0):
        self.wait(lambda: self.stream_ok, timeout, "stream grant (status packet)")
        civ_port = self.civ_port_override or self.ports[0] or CIV_PORT
        audio_port = self.audio_port_override or self.ports[1] or AUDIO_PORT
        if civ:
            self.civ = Stream("civ", self.host, civ_port, self.dump, self.civ_local)
            self.wait(lambda: self.civ.ready, timeout, "i-am-ready on the CI-V port")
            self.civ.tracked(build_openclose(self.civ.my_id, self.civ.remote_id, self.civ_seq,
                                             False, self.open_magic))
            self.civ_seq += 1
        if audio:
            # kappanhang: the audio stream sends no idles of its own.
            self.audio = Stream("audio", self.host, audio_port, self.dump, self.audio_local,
                                idles=False)
            self.wait(lambda: self.audio.ready, timeout, "i-am-ready on the audio port")

    def send_civ(self, frame: bytes):
        self.civ.tracked(build_civ(self.civ.my_id, self.civ.remote_id, self.civ_seq, frame))
        self.civ_seq += 1

    def civ_command(self, frame: bytes, timeout: float = 2.0) -> list[bytes]:
        """Send a frame and gather frames addressed to us until the command's reply (or NG)."""
        start = len(self.civ_rx)
        self.send_civ(frame)
        cmd = frame[4:5]
        got: list[bytes] = []

        def answered():
            got[:] = [f for p in self.civ_rx[start:] for f in civ_frames(p)
                      if len(f) >= 5 and f[2] in (CTRL_CIV, 0x00)]
            return any(f[4:5] in (cmd, b"\xfb", b"\xfa") for f in got if f[2] == CTRL_CIV)
        try:
            self.wait(answered, timeout, "CI-V reply")
        except LanError:
            pass
        return got

    def send_audio(self, pcm: bytes):
        for i in range(0, len(pcm), AUDIO_CHUNK):
            part = pcm[i:i + AUDIO_CHUNK]
            self.audio.tracked(build_audio(self.audio.my_id, self.audio.remote_id,
                                           self.audio_seq, part))
            self.audio_seq += 1

    def close(self):
        try:
            if self.civ:
                self.civ.tracked(build_openclose(self.civ.my_id, self.civ.remote_id,
                                                 self.civ_seq, True))
            if self.logged_in:
                self.send_token(TOK_REMOVE)
            self.pump(time.monotonic() + 0.3)  # let the radio ask for retransmits
        except LanError:
            pass
        for s in (self.civ, self.audio, self.ctl):
            if s:
                s.close()
        lost = {s.name: s.lost for s in self.streams() if s.lost}
        if lost:
            self.log(f"sequence gaps seen (packets lost or out of order): {lost}")


# ---------------------------------------------------------------------------------------
# Commands

def cmd_probe(s: Session, a) -> int:
    s.login()
    s.wait(lambda: s.stream_ok, 5, "stream grant")
    s.log(f"probe ok: connection={s.connection!r} ports={s.ports}")
    return 0


def print_frames(frames: list[bytes]):
    for f in frames:
        print("  " + f.hex(" "))


def cmd_civ(s: Session, a) -> int:
    raw = parse_hex(a.hex)
    frame = raw if raw[:2] == b"\xfe\xfe" else civ_frame(raw, a.civaddr)
    s.login()
    s.open_streams(audio=False)
    print(f"> {frame.hex(' ')}")
    got = s.civ_command(frame)
    print_frames(got)
    return 0 if got else 1


def cmd_freq(s: Session, a) -> int:
    s.login()
    s.open_streams(audio=False)
    for f in s.civ_command(civ_frame(b"\x03", a.civaddr)):
        if f[4] == 0x03 and len(f) >= 11:
            hz = bcd_le(f[5:10])
            print(f"frequency: {hz} Hz ({hz / 1e6:.6f} MHz)")
            return 0
    print("no 03 reply", file=sys.stderr)
    return 1


def cmd_rx_audio(s: Session, a) -> int:
    name, width, ch = CODECS[a.codec]
    s.login()
    s.open_streams(civ=False)
    s.log(f"recording {a.secs:g} s of {name} {ch}ch {s.rate} Hz")
    s.pump(time.monotonic() + a.secs)
    # Order by audio sequence (it is sent big-endian and wraps at 16 bits) and drop repeats.
    seen, pcm = set(), bytearray()
    base = s.audio_rx[0][0] if s.audio_rx else 0
    for seq, data in sorted(s.audio_rx, key=lambda x: (x[0] - base) & 0xFFFF):
        if seq not in seen:
            seen.add(seq)
            pcm += to_pcm16(a.codec, data)
    with wave.open(a.out, "wb") as w:
        w.setnchannels(ch)
        w.setsampwidth(2)
        w.setframerate(s.rate)
        w.writeframes(bytes(pcm))
    secs = len(pcm) / (2 * ch * s.rate)
    print(f"wrote {a.out}: {len(s.audio_rx)} packets, {secs:.2f} s of audio")
    return 0 if pcm else 1


def cmd_tx_audio(s: Session, a) -> int:
    name, width, ch = CODECS[a.codec]
    if name != "pcm16":
        raise SystemExit("tx-audio sends 16-bit PCM only (--codec 4 or 16)")
    pcm = read_wav_pcm16(a.wav, s.rate, ch)
    s.login()
    s.open_streams(civ=a.ptt)
    if a.ptt:
        print_frames(s.civ_command(civ_frame(b"\x1c\x00\x01", a.civaddr)))
    frame = s.rate * 2 * ch // 50  # 20 ms, the cadence of both clients
    t = time.monotonic()
    for i in range(0, len(pcm), frame):
        s.send_audio(pcm[i:i + frame])
        t += 0.02
        s.pump(t)
    s.pump(time.monotonic() + 0.2)
    if a.ptt:
        print_frames(s.civ_command(civ_frame(b"\x1c\x00\x00", a.civaddr)))
    print(f"sent {len(pcm) / (2 * ch * s.rate):.2f} s of audio in {s.audio_seq} packets")
    return 0


def cmd_scope(s: Session, a) -> int:
    s.login()
    s.open_streams(audio=False)
    sweeps: list[dict] = []
    parts: list[dict] = []

    def on_civ(data: bytes):
        for f in civ_frames(data):
            d = scope_frame(f)
            if not d:
                continue
            if d["seq"] == 1:
                parts.clear()
            parts.append(d)
            if d["seq"] == d["max"]:
                head = parts[0]
                sweep = dict(head, pixels=b"".join(p["pixels"] for p in parts), frames=len(parts))
                sweeps.append(sweep)
    s.on_civ = on_civ
    for cmd in (b"\x27\x10\x01", b"\x27\x11\x01"):  # scope on, then its data output on
        print_frames([f for f in s.civ_command(civ_frame(cmd, a.civaddr)) if f[4:6] != b"\x27\x00"])
    s.pump(time.monotonic() + a.secs)
    s.civ_command(civ_frame(b"\x27\x11\x00", a.civaddr))
    for w in sweeps[:5] + ([] if len(sweeps) <= 5 else sweeps[-1:]):
        px = w["pixels"]
        span = (f"mode={w.get('mode')} f1={w.get('f1')} f2={w.get('f2')} oor={w.get('oor')}"
                if "f1" in w else "no header")
        stat = f"min={min(px)} max={max(px)} mean={sum(px) / len(px):.1f}" if px else "empty"
        print(f"sweep: {w['frames']} frame(s), first {w['len']} bytes, {len(px)} pixels, {span}, {stat}")
    print(f"{len(sweeps)} sweeps in {a.secs:g} s")
    return 0 if sweeps else 1


# ---------------------------------------------------------------------------------------
# Self-test: build and parse every packet type; check the scramble.

# Radio replies recorded by kappanhang (IC-705), byte for byte from its source comments.
REC_I_AM_HERE = bytes.fromhex("10000000040000008c7d457a1df6e90b")
REC_READY = bytes.fromhex("1000000006000100e8d04450a06139be")
REC_PING_REQ = bytes.fromhex("00000000 0700 1c0e e435dd72 bed9f263 00 572b1200".replace(" ", ""))
REC_TOKEN_REPLY = bytes.fromhex(
    "40000000000010003360d4e5f46786e1000000300205000200003534761 1b9d0".replace(" ", "")
    + "00" * 32)
REC_LOGIN_RESP = bytes.fromhex(
    "6000000000000100e6b27b7bbb413f2b00000050020000000000 5d3712823bde".replace(" ", "")
    + "00" * 32 + "4654544800000000" + "00" * 8 + "0100000000000000" + "00" * 8)
REC_STATUS_FAIL = bytes.fromhex(
    "5000000000000300861f2fcc0303892900000040020300520000f8ad068dda7b"
    "0000000000000010800000 90c70e8601".replace(" ", "")
    + "ffffffff" + "00" * 28)
REC_CONNINFO = bytes.fromhex(
    "9000000000001900c65f6f0c5f8b1e89000000800300000000003130314739 07".replace(" ", "")
    + "0000000000000010800000 90c70e8601".replace(" ", "") + "00" * 16
    + "49432d3730350000" + "00" * 24 + "0100000069636f6d" + "2d70630000000000" + "00" * 16
    + "00000000c0a80303" + "00" * 8)
REC_CAPS = bytes.fromhex(
    "a8000000000002000113111838ff557d00000098020200070000 7f9100004f0d".replace(" ", "")
    + "00" * 32 + "0001938a01241764bc4ba3a013584104582d49432d373035" + "00" * 26
    + "49434f4d5f5641554449 4f".replace(" ", "") + "00" * 21
    + "3f3fa401ff01ff01010100004b000150 00b80b000000".replace(" ", ""))


def selftest(fw: str | None = None) -> int:
    fails = []

    def check(cond, what):
        if not cond:
            fails.append(what)
            print(f"FAIL {what}")

    # Scramble: known pairs worked through the published table, a round trip of every
    # printable character at every position, and the firmware's own copy of the table.
    # admin: kappanhang passcode.go map[97]=0x38, [100+1]=0x40, [109+2]=0x6a, [105+3]=0x24, [110+4]=0x4d
    check(scramble("admin") == bytes.fromhex("38406a244d") + bytes(11), "scramble('admin')")
    check(scramble("~~") == bytes.fromhex("5247") + bytes(14), "scramble wraps 0x7e+i")
    check(scramble("a" * 20)[15] == SCRAMBLE[0x61 + 15 - 32] and len(scramble("a" * 20)) == 16,
          "scramble truncates to 16")
    for i in range(16):
        for c in range(0x20, 0x7F):
            s = "x" * i + chr(c)
            if unscramble(scramble(s)) != s:
                check(False, f"scramble round trip {s!r}")
                break
    fw_path = Path(fw) if fw else Path.home() / "icom-emu/private/ic9700/out/main.bin"
    if fw_path.exists():
        img = fw_path.read_bytes()
        o = FW_TABLE_VA - FW_BASE
        check(img[o:o + 95] == SCRAMBLE, f"table matches firmware at {FW_TABLE_VA:#x}")
        print(f"firmware table at {FW_TABLE_VA:#x} checked against {fw_path}")
    else:
        print(f"(no {fw_path}: firmware table check skipped)")

    me, them = 0x01020304, 0xA1B2C3D4
    tokreq, token = b"\x12\x34", b"\xde\xad\xbe\xef"

    # Control / ping / retransmit
    for t in (0, 1, 3, 4, 5, 6):
        d = parse(build_control(t, 9, me, them))
        check(d["kind"] in ("control", "retransmit") and d["type"] == t and d["seq"] == 9
              and d["sent"] == me and d["rcvd"] == them, f"control type {t}")
    d = parse(build_ping(5, me, them, True, 123456))
    check(d["kind"] == "ping" and d["reply"] == 1 and d["time"] == 123456, "ping")
    d = parse(build_retransmit(me, them, [7, 8, 9]))
    check(d["kind"] == "retransmit" and d["seqs"] == [7, 7, 8, 8, 9, 9], "retransmit range")
    check(parse(build_retransmit(me, them, [42]))["seqs"] == [42], "retransmit single")

    # Auth packets
    d = parse(build_login(me, them, 0x30, tokreq, "user", "s3cret pass", "wfview-test"))
    check(d["kind"] == "login" and d["user"] == "user" and d["password"] == "s3cret pass"
          and d["name"] == "wfview-test" and d["tokreq"] == tokreq and d["innerseq"] == 0x30
          and d["payload"] == 0x70 and d["reqreply"] == 1 and d["reqtype"] == 0, "login")
    d = parse(build_token(me, them, 0x31, tokreq, token, TOK_RENEW))
    check(d["kind"] == "token" and d["reqtype"] == 5 and d["token"] == token and d["payload"] == 0x30,
          "token")
    rid = bytes(7) + b"\x10\x80\x00" + bytes.fromhex("0090c70e8601")
    pkt = build_conninfo(me, them, 0x32, tokreq, token, rid, "IC-9700", "user", 4, 4,
                         48000, 48000, 50002, 50003, 150, True)
    d = parse(pkt)
    check(d["kind"] == "conninfo" and d["id"] == rid and d["name"] == "IC-9700" and d["user"] == "user"
          and (d["rx_rate"], d["civ_port"], d["audio_port"], d["tx_buffer"]) == (48000, 50002, 50003, 150)
          and d["tx_enable"] == 1 and d["payload"] == 0x80 and d["reqtype"] == 3, "conninfo request")
    # The same request as kappanhang lays it out (for an IC-705 at 48 kHz).
    check(pkt[0x70:0x74] == b"\x01\x01\x04\x04" and pkt[0x74:0x78] == b"\x00\x00\xbb\x80"
          and pkt[0x7c:0x80] == b"\x00\x00\xc3\x52" and pkt[0x88] == 1, "conninfo bytes as kappanhang")
    d = parse(build_status(them, me, tokreq, token, 0, 50002, 50003))
    check(d["kind"] == "status" and (d["civ_port"], d["audio_port"]) == (50002, 50003)
          and d["error"] == 0, "status")

    # CI-V stream
    frame = civ_frame(b"\x03")
    pkt = build_civ(me, them, 0x0102, frame)
    d = parse(pkt, "civ")
    check(d["kind"] == "civ" and d["data"] == frame and d["ok"] and d["civseq"] == 0x0102
          and pkt[0x10:0x15] == b"\xc1\x06\x00\x01\x02", "civ data")
    d = parse(build_openclose(me, them, 3, False), "civ")
    check(d["kind"] == "openclose" and d["magic"] == 4 and d["data"] == 0x01C0 and d["civseq"] == 3,
          "openclose")
    check(build_openclose(me, them, 3, False)[0x10:0x16] == b"\xc0\x01\x00\x00\x03\x04",
          "openclose bytes as kappanhang")
    reply = bytes.fromhex("fefee0a20300001044 01fd".replace(" ", ""))
    check(bcd_le(civ_frames(b"junk" + reply + reply)[1][5:10]) == 144_100_000, "freq BCD")

    # Audio stream
    pcm = bytes(range(256)) * 6
    pkt = build_audio(me, them, 0x0203, pcm[:AUDIO_CHUNK])
    d = parse(pkt, "audio")
    check(d["kind"] == "audio" and d["audioseq"] == 0x0203 and d["datalen"] == AUDIO_CHUNK
          and pkt[:2] == b"\x6c\x05" and pkt[0x10:0x18] == b"\x80\x00\x02\x03\x00\x00\x05\x54",
          "audio (0x56c packet, as kappanhang)")
    check(ulaw_decode(b"\xff\x7f\x00\x80") == struct.pack("<4h", 0, 0, -32124, 32124), "u-law")

    # Scope: a split serial-style first division (from wfview's comment) and a LAN sweep.
    d = scope_frame(bytes.fromhex("fefee0a2" "270000011101000000140000003514000000fd"))
    check(d and d["seq"] == 1 and d["max"] == 11 and d["f1"] == 14_000_000 and d["f2"] == 14_350_000,
          "scope header division")
    lan = bytes.fromhex("fefee0a2270000 0101 01 0000001400 0000351400 00".replace(" ", "")) \
        + bytes(475) + b"\xfd"
    d = scope_frame(lan)
    check(d and d["seq"] == d["max"] == 1 and len(d["pixels"]) == 475 and len(lan[6:-1]) == 490,
          "scope LAN sweep (490 bytes from 00 to FD, as wfview expects of a 9700)")

    # Recorded radio replies
    d = parse(REC_I_AM_HERE)
    check(d["kind"] == "control" and d["type"] == T_I_AM_HERE, "recorded i-am-here")
    check(parse(REC_READY)["type"] == T_READY, "recorded i-am-ready")
    d = parse(REC_PING_REQ)
    check(d["kind"] == "ping" and d["reply"] == 0 and d["seq"] == 0x0e1c, "recorded ping (len 0)")
    d = parse(REC_TOKEN_REPLY)
    check(d["kind"] == "token" and d["reqreply"] == 2 and d["reqtype"] == 5 and d["response"] == 0,
          "recorded token renew reply")
    d = parse(REC_LOGIN_RESP)
    check(d["kind"] == "login_resp" and d["connection"] == "FTTH" and d["error"] == 0
          and d["token"] == bytes.fromhex("12823bde"), "recorded login reply")
    d = parse(REC_STATUS_FAIL)
    check(d["kind"] == "status" and d["error"] == 0xFFFFFFFF, "recorded status (failure)")
    d = parse(REC_CONNINFO)
    check(d["kind"] == "conninfo" and d["name"] == "IC-705" and d["busy"] == 1
          and d["computer"] == "icom-pc" and d["ip"] == "192.168.3.3", "recorded conninfo")
    d = parse(REC_CAPS)
    r = d.get("radios", [{}])[0]
    check(d["kind"] == "capabilities" and len(REC_CAPS) == 0xA8 and d["numradios"] == 1
          and r.get("name") == "IC-705" and r.get("audio") == "ICOM_VAUDIO" and r.get("civ") == 0xA4
          and r.get("baud") == 19200 and r.get("id") == REC_CAPS[66:82], "recorded capabilities")

    print("selftest: " + ("ok" if not fails else f"{len(fails)} failure(s)"))
    return 1 if fails else 0


# ---------------------------------------------------------------------------------------

def main() -> int:
    if "--selftest" in sys.argv:
        fw = sys.argv[sys.argv.index("--selftest") + 1] if len(sys.argv) > sys.argv.index("--selftest") + 1 else None
        return selftest(fw)
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("host")
    ap.add_argument("--ctl", type=int, default=CTL_PORT, help="control port (50001)")
    ap.add_argument("--civ", type=int, help="CI-V port (default: as the radio says, else 50002)")
    ap.add_argument("--audio", type=int, help="audio port (default: as the radio says, else 50003)")
    ap.add_argument("--user", required=True)
    ap.add_argument("--password", required=True)
    ap.add_argument("--name", default="icomlan", help="computer name sent at login")
    ap.add_argument("--civaddr", type=lambda v: int(v, 16), default=RADIO_CIV, help="radio CI-V address, hex (a2)")
    ap.add_argument("--rate", type=int, default=48000, help="audio sample rate")
    ap.add_argument("--codec", type=lambda v: int(v, 0), default=0x04,
                    help="audio codec: 1 ulaw, 2 pcm8, 4 pcm16 (default), 0x10 pcm16 stereo")
    ap.add_argument("--open-magic", type=lambda v: int(v, 0), default=0x04,
                    help="CI-V open byte: 0x04 as wfview (default), 0x05 as kappanhang")
    ap.add_argument("--dump", action="store_true", help="hex-log every packet both ways to stderr")
    ap.add_argument("--dump-full", action="store_true", help="with --dump, do not shorten long packets")
    ap.add_argument("--allow-any-host", action="store_true",
                    help="permit a target other than loopback (the emulator on another address)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("probe")
    p = sub.add_parser("civ")
    p.add_argument("hex")
    sub.add_parser("freq")
    p = sub.add_parser("rx-audio")
    p.add_argument("secs", type=float)
    p.add_argument("out")
    p = sub.add_parser("tx-audio")
    p.add_argument("wav")
    p.add_argument("--ptt", action="store_true", help="key with CI-V 1C 00 01 around the audio")
    p = sub.add_parser("scope")
    p.add_argument("secs", type=float)
    a = ap.parse_args()

    # A guard, not a policy: the real workstation radio shares this LAN, and a mistyped address
    # would log in to it. Anything other than loopback has to be asked for.
    ip = socket.gethostbyname(a.host)
    if not ip.startswith("127.") and not a.allow_any_host:
        raise SystemExit(f"{a.host} ({ip}) is not loopback; pass --allow-any-host if it is the emulator")

    if a.codec not in CODECS:
        raise SystemExit(f"unknown codec {a.codec:#x}")
    s = Session(a.host, a.user, a.password, a.ctl, a.civ, a.audio,
                Dumper(a.dump or a.dump_full, a.dump_full), a.name, a.codec, a.rate,
                tx_enable=a.cmd == "tx-audio", open_magic=a.open_magic)
    cmds = {"probe": cmd_probe, "civ": cmd_civ, "freq": cmd_freq, "rx-audio": cmd_rx_audio,
            "tx-audio": cmd_tx_audio, "scope": cmd_scope}
    try:
        return cmds[a.cmd](s, a)
    except LanError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130
    finally:
        s.close()


if __name__ == "__main__":
    sys.exit(main())
