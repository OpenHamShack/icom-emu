# IC-9700 network remote protocol (RS-BA1 UDP): the client side

Client-side tooling for testing the emulated radio's LAN server once the Ethernet model
is in: `tools/icomlan.py` (our own client, stdlib Python) and `tools/wfview_check.sh`
(the unmodified wfview 2.03 client, headless). Both are meant for 127.0.0.1 or the
emulator's address. **Never the real radio**: the workstation IC-9700 is shared and may be on
192.168.1.x; both tools refuse a non-loopback target unless told otherwise.

Sources for the wire format: wfview (GPLv3, `include/packettypes.h`,
`src/radio/icomudp*.cpp`; tag v2.03 has the same code as `udp*.cpp`, plus its server
`udpserver.cpp`) and kappanhang (MIT, `controlstream.go`, `streamcommon.go`, `pkt0.go`,
`pkt7.go`, `serialstream.go`, `audiostream.go`, `passcode.go`). Its recorded IC-705 replies
are the self-test fixtures. The firmware side (dispatcher, login handler, two client slots,
the 0x554 payload cap) is mapped in `scratch/agents/rsba1/notes.md` of the main worktree.

## Ports

| port | stream | carries |
| --- | --- | --- |
| 50001 | control | discovery, login, token, capabilities, connection info, stream request |
| 50002 | CI-V ("serial") | CI-V frames both ways; the scope as `27 00` frames |
| 50003 | audio | RX audio from the radio, TX audio to it |

The CI-V and audio ports the client actually uses are the ones in the radio's status
reply (0x50); 50002/50003 are the defaults. The client tells the radio its own local CI-V
and audio ports in the stream request, and must send from them.

## Packets

Every packet starts with a 16-byte header, little-endian:
`u32 len | u16 type | u16 seq | u32 sender id | u32 receiver id`. The ids are opaque: each
side picks its own (wfview: low two bytes of its IP, then its port) and echoes the other's.
Classify by **datagram length**, not by the length field: the radio sends pings with
`len = 0`.

| len | what | notes |
| --- | --- | --- |
| 0x10 | control | type 0 idle, 1 retransmit request (seq in header), 3 are-you-there, 4 I-am-here, 5 disconnect, 6 are-you-ready / I-am-ready |
| 0x10+2n | retransmit list | type 1, then u16 seqs (wfview sends each as a pair) |
| 0x15 | ping | type 7; 0x10 reply flag (0 request, 1 answer), 0x11 u32 time. Answer by echoing seq and time |
| 0x40 | token | 0x15 request type: 0x02 ack after login, 0x05 renew (every 60 s), 0x01 remove (logout). Reply: 0x14 = 2, 0x30 response (0 ok, ffffffff rejected) |
| 0x50 | status | radio, after the stream request: 0x30 error (ffffffff = failed), 0x40 disconnected flag, 0x42 BE CI-V port, 0x46 BE audio port |
| 0x60 | login reply | 0x30 error (bytes ff ff ff fe = bad user/password), 0x40 connection type ("FTTH", "WFVIEW", ...) |
| 0x80 | login | 0x40 user and 0x50 password, both scrambled; 0x60 computer name, plain |
| 0x90 | conninfo | client -> radio: the stream request (radio id, radio name, scrambled user, rx/tx enable, codecs, BE rates, BE local ports, BE tx buffer ms). Radio -> client: who is using it (0x60 busy, 0x64 computer, 0x84 IP) |
| 0x42+0x66n | capabilities | one 0x66 entry per radio: 16-byte id (GUID, or MAC form: commoncap 0x8010 at +7, MAC at +10), name, audio name, CI-V address, sample-rate masks, BE baud |
| 0x15+n | CI-V data | 0x10 = 0xc1, 0x11 u16 length, 0x13 BE u16 CI-V sequence, frames from 0x15 |
| 0x16 | CI-V open/close | 0x10 = c0 01, 0x13 BE seq, 0x15 = 0x04 open (kappanhang uses 0x05), 0x00 close |
| 0x18+n | audio | 0x10 ident (0x0080), 0x12 BE audio seq, 0x16 BE length, PCM from 0x18; at most 1364 bytes |

The auth packets (0x40-0x90) share a block at 0x10: BE u32 payload size (len-0x10), 0x14
request/reply, 0x15 request type, BE u16 inner sequence, 0x1a 2-byte token request,
0x1c 4-byte token. The client invents the token request, the radio issues the token, and
both are echoed opaquely from then on.

Tracked packets (anything the peer may ask to have resent) take the stream's send
sequence in the header seq; pings keep a separate counter; the handshake's
are-you-there/are-you-ready go out untracked with seq 0 and 1. Each side keeps what it sent
for retransmit requests and answers an unknown seq with an idle carrying that seq.

**Passcode scramble.** For each character `c` at position `i` (first 16 only):
`p = c + i; if p > 126: p = 32 + p % 127; out = TABLE[p - 32]`, NUL-padded to 16. The
95-byte table is a permutation of 0x20..0x7e and is in the firmware at main.bin VA
0x203c7434 (E1.50), identical to the published one; the radio inverts it at 0x20200b38.

**Audio codecs** (conninfo 0x72/0x73): 0x01 u-law mono, 0x02 PCM8 mono, 0x04 PCM16 LE mono
(kappanhang's only choice, icomlan's default), 0x08 PCM8 stereo, 0x10 PCM16 stereo, 0x20
u-law stereo; 0x40/0x41 Opus is wfview-to-wfview only. At 48 kHz PCM16 mono, 20 ms is 1920
bytes, sent as 1364 + 556.

**Scope.** Turned on with CI-V `27 10 01` (scope) and `27 11 01` (data output), it arrives
on the CI-V stream as `FE FE E0 A2 27 00 <rx> <seq> <max> ...`. Over a serial line it is
split into 11 divisions (seq 1 = mode + lower/upper edge, 5-byte BCD each + out-of-range;
then 50 pixels each, 475 in all, amplitude 0-160). Over the LAN the 9700 sends a whole sweep
as one frame, 490 bytes from `<rx>` to `FD`; wfview cuts it into the 11 divisions itself.

## Session order

1. Control port: are-you-there every 500 ms until I-am-here (take the radio's id from it);
   are-you-ready; wait for I-am-ready. Then pings every 500 ms (and answer the radio's) and
   idles every 100 ms when nothing else was sent.
2. Login (0x80) -> login reply (0x60) carrying the token.
3. Token ack (0x40, type 0x02).
4. Radio sends capabilities (0xA8 for one radio) and conninfo (0x90, busy = 0).
5. Stream request (0x90 with our local CI-V/audio ports, codecs, rates).
   wfview sends it on that conninfo; kappanhang on a successful token renew (0x05).
   icomlan does the former, and the latter if no conninfo comes within 2 s.
6. Status (0x50): the radio's CI-V and audio ports. It also sends conninfo again (busy).
7. CI-V port: the same are-you-there / ready handshake, then open (0x16, magic 0x04), then
   CI-V data both ways. Audio port: the same handshake; RX audio starts on its own.
8. Token renew (0x05) every 60 s.
9. Leaving: CI-V close (0x16 magic 0), token remove (0x01), disconnect (type 5) on each
   stream. The firmware has two client slots; a client that vanishes without this holds
   one until it times out.

## icomlan.py

```
icomlan.py --selftest                       # offline: every packet type, scramble, recorded replies
icomlan.py 127.0.0.1 --user U --password P probe
icomlan.py 127.0.0.1 --user U --password P freq
icomlan.py 127.0.0.1 --user U --password P civ "03"            # or a whole frame "FE FE A2 E0 03 FD"
icomlan.py 127.0.0.1 --user U --password P rx-audio 5 rx.wav
icomlan.py 127.0.0.1 --user U --password P tx-audio tone.wav [--ptt]
icomlan.py 127.0.0.1 --user U --password P scope 3
```

`--ctl/--civ/--audio PORT` change the ports, `--dump` hex-logs every packet both ways to
stderr (`--dump-full` without shortening audio), `--codec`/`--rate` the audio format,
`--civaddr` the radio's CI-V address (a2), `--open-magic 5` kappanhang's CI-V open byte.
A target other than 127.x needs `--allow-any-host` (the emulator on another address).
`tx-audio` resamples and mixes any 16-bit WAV to the stream format; it only keys the
radio with `--ptt` (CI-V `1C 00 01` before, `1C 00 00` after). Exit status 0 ok, 1 no
answer to the command, 2 protocol error or timeout.

The self-test checks the scramble against hand-worked pairs from kappanhang's table,
round-trips every printable character at every position, and compares the table with the
firmware's copy when `private/ic9700/out/main.bin` (or a path after
`--selftest`) exists; builds and parses control, ping, retransmit, login, token, conninfo,
status, CI-V data, open/close and audio packets, with byte checks against kappanhang's
layouts; decodes kappanhang's recorded IC-705 replies (I-am-here, I-am-ready, a len-0 ping,
token renew reply, login reply, failed status, conninfo, capabilities); and the scope's
header division and a 490-byte LAN sweep.

## wfview (Debian package 2.03-2, installed on the workstation)

wfview is a Qt GUI with no headless switch, but needs no display: `QT_QPA_PLATFORM=offscreen`
works (as does `xvfb-run` with `QPA=xcb`). Command line: `-s settings.ini` (absolute path;
a relative one is put under `~/.local/share`), `-l logfile`, `-d` debug. With
`[Program] hasRunSetup=true` it skips the first-run dialog and connects at start. Minimum
settings:

```
[Program]
version=2.03
hasRunSetup=true
[Radio]
RigCIVuInt=162
[LAN]
EnableLAN=true
IPAddress=127.0.0.1
ControlLANPort=50001
Username=...
Password=...
```

Log lines that mark progress: `Received matching token response to our request` (login),
`Got serial and audio request success` (streams granted), `Have new rig ID: 0xa2` (a CI-V
reply to its `19 00` query); `Invalid Username/Password` on a bad login. It does not log the
frequency by default.

```
tools/wfview_check.sh 127.0.0.1 50001 USER PASSWORD [SECS]   # 0 ok, 1 failed (keeps the log), 2 refused
```

**Audio devices.** Left alone, wfview (and wfserver) open ALSA "default", which on the workstation
resolves to the snd-aloop card named `IC7300`, another session's emulator audio.
wfview_check.sh gives it a private ALSA config with only a null device and an unreachable
PulseAudio, so it finds no audio device and carries on with CI-V. Do the same for any other
wfview run here.

## Checked so far

Against the emulated IC-9700 (E1.50, bring-up.md gate 27): wfview 2.03-2 through
wfview_check.sh passed on 23 Nov (login, streams, `19 00` answered with A2), and so did
icomlan `probe` and `freq`. A second client while one holds the radio gets busy=1 in
conninfo, then a status with error FF FF FF FD and ports 0, which icomlan now reports as a
refusal. Before that emulator existed, both tools were run on 127.0.0.1
against wfview's own server (`wfserver`, port 51001, over a pty answering a few CI-V
commands; audio isolated as above): icomlan `probe`, `freq` (144.100000 MHz from the pty),
`civ 04`, `scope` (5 split sweeps, 475 pixels, 14.000-14.350 MHz) and `tx-audio` (packets
accepted); bad password and no-server both reported; wfview_check.sh passes, fails on a bad
password in under 2 s, and refuses non-loopback hosts. RX audio was not exercised:
wfserver's Qt audio cannot see a private null device, so it sent none.

## Uncertain until the firmware answers

- Request/reply byte 0x14: the IC-705 capture has 0x02 in replies (0x03 in conninfo),
  wfserver sends 0x01. icomlan ignores it for login replies and conninfo (as wfview does)
  and requires 0x02 only on token replies.
- CI-V open magic: 0x04 (wfview, current) or 0x05 (kappanhang). `--open-magic` switches.
- When to send the stream request (see step 5); and whether the 9700 sends the 0x90
  conninfo unprompted. icomlan covers both.
- Capability entry: MAC form (commoncap 0x8010) or GUID form; the 705 capture is GUID,
  wfserver uses MAC. Either id is copied back verbatim, so it should not matter.
- `numradios` at 0x40 of the capabilities is read big-endian (the capture has `00 01`);
  wfview reads it little-endian but only uses the packet length.
- The capability's sample-rate fields are bitmasks whose bits are not documented here;
  icomlan prints them and asks for 48 kHz regardless.
- wfview's token packet sets 0x24 = `07 98` ("resetcap"); kappanhang leaves it zero.
  icomlan follows wfview.
- icomlan never requests retransmits; it counts sequence gaps and reports them at exit.
