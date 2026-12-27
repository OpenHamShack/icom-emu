# 10 — Network stack and remote server

Scope: the IC-9700's wired LAN. The RZ/A1H ETHER (E-DMAC) driver, the LAN8710A
PHY, the TCP/IP stack, the application protocols (DHCP/ARP/ICMP/DNS/NTP, the
RS-BA1 remote server, the D-STAR DV gateway/terminal network, and HTTP), the
network EEPROM settings, and what v14/ICAP adds. All addresses are E1.50 main
VA, image base `0x20005000`, ARM mode unless noted. Tags: [C] confirmed (code
read and/or emulator), [I] inferred, [U] unknown.

This builds on the earlier work rather than repeating it:
- `notes/bring-up.md` gate 27 (LAN on the emulator: link, DHCP, server on 50001-3). [C, emulator]
- internal reverse-engineering notes (control-stream map, scramble, slots).
- `notes/lan-protocol.md` (wfview-derived facts — RS-BA1 packet shapes).
- internal reverse-engineering notes (ICAP `net_*` service table).

---

## 1. Overview and layering

```
  application:  RS-BA1 server | DV gateway (G3) | NTP | HTTP(repeater.json) | telnet | ICAP apps(v14)
  sockets:      net_socket()=0x201f04c8  net_sendto  bind/recvfrom  inet_addr  gethostbyname  inet_ntoa
  TCP/IP:       Treck  (tf* symbols, ICMP/socket/FTP error tables)  — DHCP, ARP, ICMP, DNS, UDP, TCP
  driver:       ether_* (0x201faecc..0x201fc124)  "eth0"  TOE-Lite recv (tfTOELiteDrvRecv)
  MII:          phy_mdio_read / phy_link_check  (clause-22, bit-banged over ETHER PIR)
  hardware:     RZ/A1H ETHER 0xE8203000-0xE82049FF  +  LAN8710A (IC1901) at MDIO addr 0
```

**The TCP/IP stack is Treck.** [C] Identifying evidence, all present in the
image: `tfArpIncomingPacket`, `tfLock`, `tfTOELiteDrvRecv` (the Treck "TCP
Offload Engine Lite" driver recv path), `tfFtpQuit`, and Treck's standard error
tables — the ICMP strings ("ICMP source quench", "ICMP time xceeded in
transit"), the BSD socket error strings ("Socket operation on non-socket",
"Network is unreachable"), and the FTP replies ("Server replies are out of
SYNC. FTP user should call tfFtpQuit()"). Not lwIP (no lwIP strings or symbol
shape) and not an Icom-own stack. The interface is registered as `eth0` at
`0x201fbaf4`.

**No TLS anywhere.** [C] A scan of both E1.50 and v14 finds no SSL/TLS/X.509
/cipher/handshake symbols or strings. Everything on the wire is plaintext. This
matters for ICAP (below): `ICAP_NET_TLS` is defined in the SDK header but the
9700 has no TLS to back it — on the 9700, TLS is the WLAN-module's job on the
705/905, and the 9700 is wired-only.

---

## 2. ETHER / E-DMAC driver (0xE8203000)

Register map used (manual section 26; modelled in `hw/rza1/ether.c`): ARSTR
`0xE8204800`, EDMR/EDTRR `0xE8203408`, EDRRR `0xE8203410`, EESIPR, ECMR, MAHR/
MALR, TSU block around `0xE8203520`. Bring-up sequence and the emulator trace
are in bring-up.md gate 27; the function map:

| Addr | Name | Role | Tag |
| --- | --- | --- | --- |
| 0x201faecc | ether_reset | ARSTR + EDMR soft reset | C |
| 0x201fb0f0 | ether_edmac_cfg | EDMR / receive-method config | I |
| 0x201fb1e8 | ether_ctrl_init | ETHERC/EDMAC control-register init (ECMR, EESIPR/EESR, APR/MPR masks); sole user of ETHERC base 0xe8203000 | I |
| 0x201fb408 | ether_desc_setup | 16 TX + 50 RX descriptors @0x2080c000, 1600B bufs @0x20558e80 | C |
| 0x201fb5a4 | ether_init | top-level bring-up | C |
| 0x201fb640 | ether_gpio_cfg | ETHER pin function (PFC 0xFCFE0000/0430) | I |
| 0x201fb69c | ether_rx_poll | walk RX ring; drop if RFE & 0x025f0000 (RFS 0-4/6/9); RMAF ok | C |
| 0x201fb754 | ether_rx_refill | return RX descriptor to the ring | I |
| 0x201fb7d0 | ether_tx | queue TX descriptor, kick EDTRR | C |
| 0x201fb8b8 | ether_link_poll | poll PHY link (~20 ms) | C |
| 0x201fb9e0 | ether_drv_recv | tfTOELiteDrvRecv — Treck driver recv callback | C |
| 0x201fbaf4 | ether_if_register | register "eth0" with Treck | C |
| 0x201fbca4 | ether_tsu_op | TSU access (0xE8203520) | I |
| 0x201fc0f4 | phy_mdio_read | LAN8710 clause-22 MDIO read, bit-banged via PIR | C |
| 0x201fc124 | phy_link_check | read BMSR/reg5 → link-up + duplex | C |

Descriptors: 16-byte entries, little-endian frames (EDMR 0x40); the descriptor's
fourth word is the driver's own next-pointer, not hardware. CAM address filter,
PAUSE frames and the intelligent checksum (CSMR written 0) are not used by the
firmware.

**MAC / OUI — corrected by the skeptic pass.** The emulator saw
`00:90:c7:ff:ff:ff` (gate 27) and `00:90:c7` is Icom's OUI; the byte sequence
`00 90 c7 ff ff ff` is present as a default-MAC datum at ~0x202efe89. [C] But
the earlier attribution that `ether_ctrl_init` 0x201fb1e8 *writes MAHR/MALR from
the MAC* is **not confirmed**: 0x201fb1e8 is the only function that loads the
ETHERC base (literal pool @0x201fb928) yet, on a full read of its body, it writes
ETHERC/EDMAC *control* registers (ECMR read-modify-write, a 0xff7f009f OR into
the EDMAC status/interrupt-permit area, APR/MPR/field masks) — no MAHR(+0xC0)/
MALR(+0xC8) store of the station address was seen. The MAHR/MALR write path was
not located. [U] Also: the constant earlier quoted as "EESIPR 0x3f7f009f" is
wrong — the image literal is **0xff7f009f** (0x201fb958); `0x3f7f009f` does not
occur. [C]

---

## 3. Socket layer (BSD-style over Treck)

`net_socket` = **0x201f04c8**, signature `socket(af, type, proto)`. Confirmed by
walking all 12 call sites and reading the immediate args:

| af | type | proto | meaning | callers |
| --- | --- | --- | --- | --- |
| 2 | 2 | 0 | UDP (unspecified) | RS-BA1 `rsba1_udp_socket_make` 0x20201848 |
| 2 | 2 | 17 | UDP (IPPROTO_UDP) | DV gateway 0x2023e230 / 0x20242040 / 0x20247840 |
| 2 | 1 | 0/6 | TCP | 0x201fac70, 0x201fadb8, DV repeater client 0x20245704 |

Supporting wrappers: `inet_addr` 0x201ee1e8 (dotted-quad → u32, −1 on fail),
`inet_ntoa` 0x201ee6dc (`"%u.%u.%u.%u"`), `dns_gethostbyname` 0x201fc674,
`net_sendto` 0x20201b9c (handle, sockaddr, buf, len), `net_sock_setopt`
0x201edfbc, `net_sock_lasterr` 0x201f0de8. A sockaddr_in is the 16-byte BSD
shape: byte0 len, byte1 family(2), bytes2-3 port (htons, built by the
byte-swap `lsr#8 | lsl#8`), bytes4-7 address.

---

## 4. RS-BA1 remote server

The RS-BA1 LAN protocol (kappanhang/wfview-compatible). Three UDP streams on
settable ports (defaults **50001 control / 50002 serial / 50003 audio**).

### 4.1 Startup and sockets

`rsba1_server_start` **0x20201890** reads the three ports from the network
settings struct (`net_settings_rt` 0x20662684: +2 control, +4 audio, +6
serial), calls `rsba1_udp_socket_make` 0x20201848 three times — each builds a
sockaddr_in and `socket(2,2,0)` then stores the handle in a per-port socket slot
(`0x204112e0`/`e8`/`ec`/`f0`) — and spawns three tasks named **CtrlUSv /
AudioUSv / SerialUSv** (task stack 0x7d0). Starts only when **Network Control**
is ON. [C] (emulator: server answers on 50001-3 only with Network Control ON.)

### 4.2 Control stream

Dispatcher `rsba1_ctrl_dispatch` **0x2020355c**. 16-byte header, little-endian:

```
 off 0  u32 length        (ack builder writes literal 0x10)
 off 4  u16 type          -> 8-way jump table @0x202035f0 (cmp #8; addlo pc,pc,r0,lsl#2)
 off 6  u16 seq
 off 8  u32 sender SID     (assembled LE from bytes 8..b)
 off c  u32 receiver SID   (bytes c..f)
```

Type jump table (confirmed as real switch arms):

| type | handler | role |
| --- | --- | --- |
| 0 | 0x20203618 | disconnect / are-you-there |
| 1 | 0x20203660 | are-you-ready variant |
| 2 | 0x202036a8 | ready / idle |
| 3 | 0x202036e8 | **login/token** — identity check (memcmp of the 4-byte session id at slot+4 vs the packet, and slot+0xc vs sender), then mint a fresh local SID via `rsba1_sid_mint` and send 0x10 ack. NB: the SID is a *random* token, **not** scramble-derived (see 4.4) |
| 4 | (drop) | pure ack type |
| 5 | 0x202037e0 | clear ready flags [+0x28]/[+0x29] |
| 6 | 0x2020381c | conninfo: open serial+audio sub-streams |
| 7 | 0x20203920 | type-7 handler |

TX: `rsba1_ctrl_tx` 0x20203400 stamps the packet id (`rsba1_pktid_get`
0x20200b2c) and calls `net_sendto` via 0x20201b9c. Ack builder
`rsba1_ack_build` 0x20203764 emits {len=0x10, type=4, localSID, remoteSID}.

### 4.3 Connection demux and sessions

`rsba1_conn_demux` **0x201fef64** matches each datagram to one of **two session
slots**. Slot array base `rsba1_session_slots` **0x205b1fb8**, stride **0x2048**
(the index math is `add r0,r4,r4,lsl#3` then `add r0,r0,r4,lsl#10` then
`r7=base+(r0<<3)` = `base + r4*(9+1024)*8` = `base + r4*0x2048`; the earlier
"0x2050 = (10+1024)*8" was off by one word — corrected by the skeptic pass, and
corroborated by the serial/audio stream contexts sitting at base+2·0x2048
= 0x205b6048 and base+3·0x2048 = 0x205b8090). Loop `cmp r4,#2`. Keyed on
receiver-SID at slot+0x10
and sender-SID at slot+0xc with the ready flag at slot+0x29. A third client gets
no slot — this is RS-BA1's two-client limit. [C] (emulator: a second client sees
`busy=1`, then the stream grant is refused with `FF FF FF FD` and ports 0.)

Session fields (from rsba1 notes + confirmed here): +0x04 pkt-id scratch, +0x0a
seq, +0x0c remote SID, +0x10 local SID/token, +0x1c seq2, +0x28/+0x29 ready
flags, +0x2000.. sub-stream area.

### 4.4 Login SID mint vs. passcode scramble — **corrected by the skeptic pass**

The earlier draft conflated two separate mechanisms. They are distinct:

**(a) Local SID/token mint — random, not scrambled.** `rsba1_sid_mint`
**0x20200bc0** (was mis-named `rsba1_scramble_wrap`) is what the type-3 login
handler calls at 0x20203720 and stores into `session+0x10`. Its body is:
`rsba1_pktid_get` 0x20200b2c → `srand(pktid)` (0x202d9b18) → four iterations of
`rand()` (0x202d9b04, a 32-bit LCG `x=x*0x41c64e6d+0x3039`) shifted/ORed into a
32-bit value. So the minted SID is a pseudo-random token seeded by the current
packet id. It **does not touch** the 95-byte table. [C]

**(b) Passcode scramble — separate credential path.** `rsba1_scramble`
**0x20200b38** does the kappanhang passcode substitution: for each byte in
0x20..0x7e, linear-scan the 95-entry printable-ASCII table **0x203c7434**
(`rsba1_passcode_table`), subtract the found position, mod 95, +0x20. Its **only
two callers are 0x201ff7f4 and 0x201ff804**, both inside `rsba1_user_auth`
**0x201ff6c0** (reached from a server task body at 0x2020079c). That function
loops over two user records (`cmp r4,#2` — Network User1/User2), scrambles a
0x10-byte and a second 0x10-byte field plus a 0x20-byte field out of the
credential block at **0x206627c8**, and compares (helper 0x201ff63c). So the
scramble table obfuscates the stored **User ID / Password**, used in credential
comparison — *not* to generate the per-session SID. [C]

In short: the type-3 "login/token" step hands the client a random session token;
the scramble table belongs to the username/password check that runs elsewhere.

### 4.5 Serial and audio sub-streams

Packetisers `rsba1_stream_pkt_a` 0x201fe194 and `rsba1_stream_pkt_b` 0x201fe6ec.
**Payload cap 0x554 = 1364 bytes** (four `movw #0x554` clamps at 0x201fe29c/2a8/
830/83c), then `+8` header → on-wire ≤ 0x55c. A sample-mode branch halves the cap
to 682 when the mode byte is neither 0x80 nor 0x10 (16-bit / MAIN+SUB stereo gets
half the sample count per packet, not half the rate). The serial stream carries
CI-V (reads 145.000.000 over the LAN in the emulator); the audio stream carries
decimated MAIN AF. [C for the constants; I for the stream-to-content mapping.]

### 4.6 conninfo / capabilities replies

`rsba1_conninfo_build` 0x2020154c assembles the conninfo reply, including the
connection-type label (`"FTTH"` / `"ADSL/CATV"`). `rsba1_capinfo_build`
0x20201400 builds the identity/capabilities reply (`"IC-9700"`, `"ICOM_VAUDIO"`,
rig ID a2). **These packets have no static template** — every field is written
one at a time at connect time, exactly like the 0x10 control header. The
historical claims #3/#4 (a `0x073F` capability word, a `0x8B01` rate bitmap)
could not be pinned to any immediate; they are runtime-assembled. [I]

### 4.7 Tick

`rsba1_tick` 0x2020109c fires the per-stream tick functions (0x20203344,
0x20203318, 0x20201e9c, 0x20202a6c, ...) off the periodic scheduler. Not on the
packet path. [C]

---

## 5. DV gateway / terminal-mode network (D-STAR G3)

The internal D-STAR gateway ("DV Gateway", Terminal/Access-Point mode). UDP to
the ircDDB/G3 hole-punch infrastructure plus a small HTTP client.

- `gw_resolve_sockaddr` **0x2023dd38** — `inet_addr`, else DNS resolve, then fill
  a sockaddr_in for a gateway host. 9 callers. [C]
- `gw_start_network` 0x2023e230 (`StartNetwork`) and `gw_start_recv` 0x20242040
  (`StartRecvNetwork`) — open `socket(2,2,17)` UDP for the gateway path; `gw_send`
  0x20242224 (`SendToGW`). Secondary UDP open at 0x20247840. [I]
- Hole-punch host: **`hole-punchd.d-star.info`** on UDP **30011** (string at
  0x203c919d `Host: hole-punchd.d-star.info:30011`; port `movw #0x753b`=30011 in
  the HTTP client). Trust/registration server: **`trust.d-star.info`**. [C strings]
- `dvgw_http_get_repeater` **0x20245c60** — an HTTP/1.1 client that opens a TCP
  socket (`dvgw_tcp_open` 0x20245704, `socket(2,1,6)`), sends `GET /repeater.json
  HTTP/1.1` with `User-Agent: I9700/100`, `Accept-Language: ja-JP` and an
  `If-Modified-Since:`, then parses the reply. [C]
- `http_response_parse` 0x20245848 — status line (`HTTP/1.1 200`/`304`) +
  `Content-Length`. `repeater_json_parse` 0x202459a4 — pulls the JSON fields
  `"callsign"`, `"zr_call"`, `"ip_address"`, `"port"`. [C / I]
- The on-wire D-STAR/DPRS framing, the gateway call-sign routing, UDP Hole Punch
  logic and the access-point/terminal state machine are the **DV subsystem's**,
  not this one — see cross_refs.

## 6. NTP (time sync)

Menu: **NTP Function** (on/off), **NTP Server Address** (default `ntp.nict.jp`,
string 0x203e7980), `<<NTP TIME SYNC>>`. Handler `ntp_trust_config` 0x2008778c
references both `ntp.nict.jp` and `trust.d-star.info` — verified by the skeptic
pass: the function is one large settings dispatcher keyed on a menu/command id
(r4; arms at 0xcd, 0x162, …) and from 0x20087984 onward it loads `ntp.nict.jp`
(0x203e7980), a second canned server `time.nist.gov` (0x203e4778), and
`trust.d-star.info` (0x203e79c4 at 0x20087ab8), so the NTP server default and the
trust-registration host are configured from the same handler. [I — the exact
"ties NTP to trust" coupling is a shared dispatcher, not a hard code dependency.]
The SNTP exchange itself rides the socket layer (UDP/123). This handler lives in
the clock/gateway subsystem; only its use of the socket API is "ours". [I]

## 7. Telnet

A telnet option engine is present: `telnet_opt_name` 0x20207528 maps option
codes to names (`TERMINAL-TYPE`, `TERMINAL-SPEED`, `NAWS`, `LINEMODE`,
`XDISPLOC`, `NEW-ENVIRON`...) and a command table (`WILL/WONT/DO/DONT/SB/...`).
`telnet_session` 0x20207044 drives a session. Its role (debug console vs.
terminal-mode link) is not established. [U]

## 8. DHCP / static, ARP, ICMP, DNS

These are Treck library services, not separately named firmware functions:
- **DHCP** DISCOVER/REQUEST (342-byte frames) sent at link-up regardless of
  Network Control; lease shown as "DHCP ON (10.0.2.15)" in the emulator. Setting
  `DHCP (Valid after Restart)`. Static alternative: IP Address / Subnet Mask /
  Default Gateway / Primary DNS / 2nd DNS settings. [C emulator]
- **ARP** via `tfArpIncomingPacket` 0x201da5e0. [C]
- **ICMP** decode present (Treck error table). Host→radio ICMP echo is not
  testable through slirp's user-mode network. [C code / untestable on emu]
- **DNS** resolver via `dns_gethostbyname` 0x201fc674 / in-addr.arpa support
  (string `.in-addr.arpa`). [C]

## 9. Network settings (menu + EEPROM)

MENU > SET > Network / DV Gateway. Settings touched here (menu strings in the
image; all port/IP ones are "Valid after Restart"):

| Setting | Notes |
| --- | --- |
| DHCP | ON/OFF |
| IP Address / Subnet Mask / Default Gateway | static config |
| Primary DNS Server / 2nd DNS Server | |
| Network Control | gates the RS-BA1 server (off by default) |
| Control / Serial / Audio Port (UDP) | 50001 / 50002 / 50003 defaults, into 0x20662684 |
| Network User1/User2 (ID, Password, Administrator) | RS-BA1 login accounts |
| Network Name / Network Radio Name | identity shown to clients |
| Power OFF Setting (for Remote Control) / Standby | remote power behaviour |
| MAC Address | shown read-only (00:90:c7 OUI) |
| LAN AF/IF Output, LAN MOD Level, LAN AF SQL | audio routing over LAN |
| DV Gateway: Gateway Type/Select, GW IP Address, UDP Hole Punch, NTP Function/Server, Terminal/AP Call sign, Allowed Call Sign List, Connecting IP Address List | D-STAR gateway |

The runtime network-settings struct is `net_settings_rt` 0x20662684 (ports at
+2/+4/+6). The EEPROM field offsets themselves are the settings subsystem's;
this doc records only that the server reads its ports and Network-Control flag
from there. [C for the struct; I for EEPROM layout — see cross_refs.]

## 10. Listener ports summary

| Port | Proto | Purpose | Tag |
| --- | --- | --- | --- |
| 50001 | UDP | RS-BA1 control (default; settable) | C |
| 50002 | UDP | RS-BA1 serial/CI-V (default; settable) | C |
| 50003 | UDP | RS-BA1 audio (default; settable) | C |
| 67/68 | UDP | DHCP client | C |
| 53 | UDP | DNS client | C |
| 123 | UDP | SNTP client (NTP Function) | I |
| 30011 | TCP/UDP | D-STAR hole-punchd.d-star.info (gateway) | C |
| — | TCP | HTTP client to repeater.json (ephemeral) | C |

Only 50001-3 are inbound listeners; the rest are outbound clients.

## 11. v14 (SQ6EMM) and ICAP network

- **The native network region is byte-identical in v14.** [C] Verified by the
  skeptic pass with an independent byte diff: **0 changed bytes** in
  `0x201d0000-0x20250000` (the Treck stack, the ETHER driver, the socket layer
  and the whole RS-BA1 server). Note the broader "v14 is just appended code at
  0x2040a000+" framing is imprecise — v14 *does* rewrite ~14.7k bytes below
  0x2040a000 (first diff 0x2000fa58, last 0x2030dfa2, in the main code/RTOS
  region as well as appended code and bootstrap) — but **none** of those changes
  fall inside the network region, so the socket path is genuinely untouched.
- **ICAP `net_open` reuses the firmware's own socket layer.** [C] The ICAP
  runtime blob `ICAPRT.BIN` (loaded from SD) references `net_socket` 0x201f04c8
  directly (per SQ6EMM-REVIEW + icap.h — ICAPRT.BIN is not among this study's
  inputs, so the direct reference is taken from the review, not independently
  re-disassembled here; `net_socket` 0x201f04c8 is byte-identical in v14), so
  `icap_net_open(host, port, flags, timeout)` ultimately calls the
  same Treck `socket()`/connect/send/recv as the rest of the firmware. The SDK
  allows ≤2 connections per app and general TCP/UDP to any host. `ICAP_NET_TLS`
  /`ICAP_NET_NOSNI` are no-ops on the 9700 (no TLS in the wired stack);
  `ICAP_NET_UDP` maps to `socket(2,2,17)`. The only endpoint seen in the shipped
  apps is `report.pskreporter.info:4739` (IPFIX/UDP) in `ICAPRT.BIN`; the
  unshipped FETCH app downloads over plain HTTP. (Facts from SQ6EMM-REVIEW.md +
  icap.h.)

## 12. Cross-version notes (from fwdiff-b)

- The LAN driver and RS-BA1 server have existed since 1.0; the "LAN TX fetch"
  and RX-DMA-ISR anchors track monotonically across all 31 versions (fwdiff-b
  `anchors.txt`).
- **1.06→1.10 (E):** release notes add "UDP hole punch" (the DV gateway
  hole-punch path). [C relnote]
- **J1.43→1.44:** fixed "RS-BA1 network delay at standby/power-on"; in code the
  power-sequence function (E1.50 0x2006a0c8) gained a flag check before a
  LAN-side call. [C diff, per fwdiff-b draft]

---

## Open questions

1. The conninfo (type 6) → capabilities reply is built field-by-field; the exact
   byte layout (and whether the `0x073F`/`0x8B01`/`0x8010` values wfview expects
   are emitted at all) needs a live/emulated client single-stepping
   `rsba1_conninfo_build` 0x2020154c / `rsba1_capinfo_build` 0x20201400. The
   emulator can now do this (gate 27) — not yet captured.
2. Which task body (CtrlUSv/AudioUSv/SerialUSv) binds to which socket, and the
   exact recvfrom entry inside each, is inferred from the startup; the three task
   entry pointers in `rsba1_server_start` were not individually resolved to the
   big bodies (0x20200740 / 0x20201ee4 / 0x20202ab4 are the candidates).
3. `telnet_session` 0x20207044 — is it a debug console, the terminal-mode link,
   or dead code? No port binding was located. [U]
4. NTP: the SNTP packet build and the UDP/123 socket were not isolated inside
   `ntp_trust_config` 0x2008778c (it delegates to 0x2022a4d8); port 123 is
   assumed, not read.
5. DD-mode Ethernet bridging: the task brief mentions it, but no DD-mode bridge
   code was found — the 9700 has no DD mode (that is an ID-1/ID-E class feature).
   Confirm this is genuinely absent rather than missed. [U]
6. Static vs DHCP code path selection, and the exact EEPROM offsets for the
   network block, belong to the settings subsystem and were not mapped here.
7. The TSU block functions (0x201fbca4 etc., 0xE8203520) are only partially
   understood — address-filter/statistics, not modelled in the emulator.

---

## Verification (skeptic pass)

Independent re-disassembly (own capstone venv, literal-pool/BL/ADR xref finders)
of every cited address, plus the v14 byte diff. Checked the 19 key claims and a
sample of function/table claims. Verdicts:

**Confirmed as written:** Treck stack (tfArpIncomingPacket 0x201da5e0, tfLock
0x201e0bdc-area, tfTOELiteDrvRecv @0x201fbc30 reached via ether_drv_recv
0x201fb9e0, tfFtpQuit string, Treck ICMP/socket/FTP error tables); no TLS (the
lone "ssl"/"aes" hits are `tnlsSlant`/`AEsmall`; no https/x509/cipher/handshake
in either image); `net_socket` 0x201f04c8 with socket(af=2,…) and all 12 call
sites reading exactly (2,2,0)@0x20201884, (2,2,17)@0x2023e304/0x20242094,
(2,1,6)@0x20245714 etc.; RS-BA1 three UDP ports from 0x20662684 +2/+4/+6 and
tasks CtrlUSv/AudioUSv/SerialUSv (strings @0x20201b74/7c/88, stack 0x7d0);
control 16-byte header + `cmp #8; addlo pc,pc,r0,lsl#2` 8-way table @0x202035f8;
payload cap 0x554 with +8 header and `/2` when the mode byte is neither 0x80 nor
0x10 (four movw @0x201fe29c/2a8/830/83c); two session slots keyed on sender/recv
SID with ready@+0x29; capinfo/conninfo assembled field-by-field (strings
ICOM_VAUDIO@0x2020166c, ADSL/CATV, FTTH; no 0x073F/0x8B01/0x8010 immediate in the
server region); DV gateway GET /repeater.json over socket(2,1,6) to
hole-punchd.d-star.info:30011 (port movw #0x753b via gw_resolve_sockaddr), parser
0x20245848 / json 0x202459a4, User-Agent I9700/100; trust.d-star.info;
ntp.nict.jp default; eth0 registered and RFE drop mask 0x025f0000 (tst @0x201fb6cc);
descriptors @0x2080c000 (16 TX / 50 RX, loops cmp #0xf/#0x31) and 0x42c-byte bufs
@0x20558e80; telnet option engine present, role still [U]; net_socket 0x201f04c8
byte-identical in v14.

**Corrected (doc + JSON edited in place):**
1. **Login SID is random, not scrambled** (claim #6 was wrong in mechanism). The
   type-3 handler mints `session+0x10` via 0x20200bc0 = `srand(pktid)`+4×`rand()`
   (LCG), **not** the 95-byte table. The scramble (0x20200b38, table 0x203c7434)
   is only called from 0x201ff7f4/804 inside `rsba1_user_auth` 0x201ff6c0, which
   scrambles the User1/User2 ID/Password block @0x206627c8 for credential
   comparison. 0x20200bc0 renamed `rsba1_scramble_wrap`→`rsba1_sid_mint`;
   0x201ff6c0 added. The type-3 "memcmp passcode" was actually a session-identity
   memcmp.
2. **Session-slot stride is 0x2048, not 0x2050** (claim #7). The index math is
   `base + r4*(9+1024)*8` = `base + r4*0x2048`, corroborated by the serial/audio
   contexts at base+2·0x2048 and base+3·0x2048.
3. **MAC/MAHR attribution overstated** (claim #14). OUI 00:90:c7(:ff:ff:ff) is
   real (datum ~0x202efe89 + emulator), but 0x201fb1e8 writes ETHERC/EDMAC
   *control* registers only — no MAHR/MALR station-address store was found in it,
   and the MAHR/MALR write path is unlocated [U]. The quoted "EESIPR 0x3f7f009f"
   is wrong; the image literal is **0xff7f009f** (@0x201fb958). 0x201fb1e8
   renamed `ether_mac_init`→`ether_ctrl_init`, tag C→I.
4. **v14 "appended code only" imprecise** (claim #15). The network region is
   genuinely 0-byte-changed, but v14 also rewrites ~14.7k bytes elsewhere below
   0x2040a000 (first diff 0x2000fa58). Narrow network claim stands; framing
   tightened.
5. **ICAP 0x201f04c8 reuse** (claim #16) kept [C] but annotated: ICAPRT.BIN is
   not in this study's inputs, so the direct reference rests on SQ6EMM-REVIEW
   (endpoint report.pskreporter.info:4739 confirmed there), not re-disassembled.

**Could not independently verify (left as-is, emulator-grounded):** the
Network-Control gate on the server (rsba1_server_start tests bit 0x40 of
[0x204112bc]; that this flag *is* the "Network Control" menu item is emulator
behaviour, gate 27, not proven statically), and the second-client
`FF FF FF FD`/ports-0 refusal (a busy flag @0x20410673 and an 0xff-returning path
at 0x201ff128→0x2006e65c exist, consistent with the emulator trace). NTP UDP/123
and the SNTP build still not isolated (open question 4 stands).

<!-- synthesis-notes:start -->
## Synthesis notes (15, cross-study)

Added by the synthesis pass. See README.md for the whole-firmware view.

**Incoming cross-references**
- 01-boot-rtos: Treck/Ethernet threads at RTX prio 224-251, pools and queues 0x2041110c.., network tick 0x201fcd60, RS-BA1 tick 0x20200c84 every 10th app tick, ETHER IRQ 359, descriptors at non-cacheable 0x2080c000.
- 02-interrupts-drivers: P9_0 is the LAN PHY reset.
- 04-civ: serial-stream socket context 0x205b8090, 0xC1 packet sequence 0x20411314, settings-change notify 0x20201400; the LAN task echoes every received CI-V frame.
- 05-settings-eeprom-cal: MAC staging 0x201f945c -> 0x20053a90 (EEPROM 0x3fcd0, marker 0x3fce0); network settings snapshot 0x200e5578; write-back after restart 0x200dd104.
- 07-audio-dsp: LAN session struct 0x205ba1ac (+0x6c latency, +0x9e..+0xa7 audio format), packetiser 0x201fe194/0x201fe6ec, payload cap 0x554.
- 09-dstar-dvdsp: internal gateway G2/DSVT code 0x202407a0..0x202479e0, frame input 0x2023c760.
- 12-front-usb-io: NTP Function/server settings 0x204815b3/0x204815b4.
- 14-misc-protection-power: lan_standby_loop 0x200b9048; a telnet command shell at 0x20207290 with no caller found.

**Open questions answered elsewhere**
- MAC write path: 05 traces the MAC from 0x201f945c into the EEPROM (0x3fcd0), and 04 shows 1A D7 "MAC Write" enabling it (refused from LAN). The ETHERC MAHR/MALR store is still unlocated.
- Telnet: 14 reaches the same conclusion, a complete shell with no thread or port found. It is probably dead or a factory build option [I].

**Corrections**
- DD mode: the IC-9700 does have DD mode (manual chapter 12, 128 kbps on 1200 MHz, with Ethernet access). The open question read "where is the DD bridge", not "is it absent"; a later clean-room pass located it on SCIF6, FPGA-driven DD GMSK decisions (DD_DIN P11_2 / DD_CLK P11_0), with ETHER bridging.
- 0x2008778c is menu_default_apply (05), not ntp_trust_config. The merged symbol tables keep ntp_trust_config only as an alias.
<!-- synthesis-notes:end -->
