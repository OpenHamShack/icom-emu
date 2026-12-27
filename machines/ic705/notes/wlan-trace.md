# IC-705 WLAN: what 705E140 says to its CC3120 (24 Nov 2026)

Source: the stock 705E140 image under QEMU, its WLAN menu worked by touch, and the
SimpleLink traffic on RSPI1 recorded by the CC3120 model's payload trace. No radio, no
real network: the model plays the network, and every credential is invented (station
SSID `TESTNET1`, passphrase `notareal-pass1`; AP SSID `TESTAP705`, passphrase
`notareal-pass2`).

Tags: **[confirmed: trace]** the bytes or the order were seen in a trace (or, with
"+screen", on the LCD as well); **[inferred]** the meaning comes from TI's public
SimpleLink host-driver headers or from reasoning, and was not exercised.

## Method

- `hw/cc3120.c` has a payload trace, off by default: `-global ic705-cc3120.trace=on`.
  One stderr line per message, `cc3120 vt=<guest s> H>N|N>H <opcode> <TI name> len=<n>:
  <hex>`. H>N lines are the command's arguments (the descriptor and any payload).
  N>H lines start with the 8-byte response header the length counts (`10000006 00000000`:
  TxPoolCnt 16, DevStatus 0, MinMaxPayload 1536, two zero socket words), then the
  arguments. A `read:` line follows each message, printed when the host starts its next
  exchange, with how many bytes it clocked after CNYS. That count includes fill the
  host's DMA clocks past the message, so it is only an upper bound on what the firmware
  reads. Its one firm use: a response the host reads past the end of still worked, so
  zero fill was accepted.
- The model answers what the firmware was seen to wait for (`hw/cc3120.c` header,
  commit "stand in for a Wi-Fi network"). Properties: `ssid` (the one network a scan
  finds), `psk` (the only passphrase that associates), `fail-reason`, `rssi`,
  `ap-ip-event`. QOM `join-station` (true) makes a phone join the AP.
- `tools/wlan_trace.py` boots, works the menu by touch (the on-screen keyboard
  included), takes screens, and writes `trace.txt`. Scenarios: `sta`, `sta-wrong`,
  `sta-static`, `ap`, `names`; options `--ssid ''`, `--rssi`, `--no-ap-ip-event`. On the build host:

  ```
  bash -c \
      '"$PY" machines/ic705/tools/wlan_trace.py --out "$RUNNER_OUT" sta'
  ```

- Every setting was made through the menu. CI-V was not used.
- Menu path: MENU > SET > page 3 (Time Set, Bluetooth Set, **WLAN Set**, SD Card).
  - WLAN SET page 1 holds WLAN (OFF/ON), Connection Type (Station / Access Point),
    Connection Settings (Station or Access Point, depending on the type) and Network Name.
    Page 2 holds Remote Settings.
  - Station settings: Access Point (a scan list), Manual Connect (SSID, Security Type
    WPA/WPA2, Password, <<Connect>>), DHCP, IP Address, Subnet Mask, Default Gateway and
    the DNS servers, each "(Valid after Restart)". The default IP is 192.168.0.10.
  - AP settings: SSID (default IC-705), Password, Inactivity WLAN OFF Timer (20 min),
    IP Address (192.168.59.1).
  - Remote Settings: Network Control (OFF by default), Control/Serial/Audio Port
    50001/50002/50003, Internet Access Line, Network User1/2, Network Radio Name (IC-705).
- Keyboard quirks: shift lasts one letter, and "ab⇔12" toggles digits and symbols (`-` is
  on the symbols layout). CLR deletes **one** character at the cursor, so clearing
  "IC-705" takes six presses.
- Rows in the lists are at y 55/115/180/240. ▲/▼/back are at (450, 70/160/240).

## Sequences

Times are guest seconds from the traces. N>H responses that are only the bare 8-byte
header are left out, as are repeated polls.

### Boot with WLAN OFF (the stock settings), manager command 21 then stop

The NWP is started, configured and stopped. sl_Start runs three times: the first two
INITCOMPLETEs are never read before nHIB drops again. **[confirmed: trace]**

```
  8.631045 N>H 0008 INITCOMPLETE         10000006 00000000 01000000 00000000 00000000
  9.996204 N>H 0008 INITCOMPLETE         (same)
 10.066122 N>H 0008 INITCOMPLETE         (same, read)
 10.116260 H>N 8cb5 WLAN_CFG_SET         4c200100 09000200 45550000          general, country "EU"
 10.116637 H>N 8433 NETCFG_GET           00000200 00000600                   MAC address, 6
 10.116827 H>N 8432 NETCFG_SET           00000100 01000600 0090c7ff ffff0000 MAC 00:90:C7:FF:FF:FF
 10.117222 H>N 9c27 NETAPP_GET           01004000 00000000                   app 0x40 (unknown)
 10.117423 H>N 9c0b NETAPP_SET           e0ef1000 00000600 49432d37 30352020 device URN "IC-705"
 10.117778 H>N 9c0a NETAPP_START         04000000                            mDNS
 10.117971 H>N 9c0b NETAPP_SET           04000100 05000100 00000000          HTTP opt 5 = 0
 10.118166 H>N 8c86 WLAN_POLICY_SET      30200000                            PM, normal
 10.118461 H>N 8c86 WLAN_POLICY_SET      10000000                            connection: none
 10.138121 N>H 0008 INITCOMPLETE         (restart, no STOP sent)
 10.188454 H>N 8c86 WLAN_POLICY_SET      20000004 14000000                   scan off, 20 s
 10.193112 H>N 8466 DEVICE_GET           501d0100 0c000000                   version
 10.193112 N>H 0466 DEVICE_GET           10000006 00000000 00000100 0c001400 00000000 02000000 02020007 03110004 00000000
 10.198140 H>N 9c27 NETAPP_GET           501d4000 00000000
 10.198462 H>N 8473 STOP                 c8000000                            200 ms
 10.198462 N>H 0073 STOP_ASYNC           10000006 00000000 00000000
```

### WLAN ON, Station, nothing stored yet

The same start and configuration, then the station set-up. The firmware sends no connect
here: it deletes every profile and turns auto-connect on, and that is all.
**[confirmed: trace]**

```
 58.546611 H>N 8432 NETCFG_SET           00000700 01000000          STA address mode DHCP
 58.546788 H>N 8c84 WLAN_PROFILE_GET     00000000                   index 0
 58.547167 H>N 8c85 WLAN_PROFILE_DEL     ff000000                   all
 58.547350 H>N 8c86 WLAN_POLICY_SET      101d0100                   connection: auto
 58.566593 N>H 0008 INITCOMPLETE         (restart)
```

### Manual Connect > <<Connect>> (TESTNET1 / notareal-pass1)

```
114.385281 H>N 8c86 WLAN_POLICY_SET      20000304 03000000           scan on (+hidden), 3 s
114.385466 H>N 8c8c WLAN_SCAN_RESULTS_GET 001e0000                   index 0, count 30
114.385466 N>H 0c8c WLAN_SCAN_RESULTS_GET 10000006 00000000 01000000 54455354 4e455431 00000000 00000000
                                          00000000 00000000 00000000 00000000 02005e10 000108c9 88140600
114.385684 H>N 8c86 WLAN_POLICY_SET      20a90004 14000000           scan off, 20 s
114.393444 H>N 8c86 WLAN_POLICY_SET      105d0000                    connection: none
114.393625 H>N 8432 NETCFG_SET           1c480700 01000000           STA DHCP
114.413399 N>H 0008 INITCOMPLETE         (restart, no STOP)
114.513470 H>N 8c80 WLAN_CONNECT         02080000 00000000 0e544553 544e4554 316e6f74 61726561 6c2d7061 73733100
114.813470 N>H 0880 WLAN_CONNECTED_ASYNC 10000006 00000000 08544553 544e4554 31000000 ... 0002005e 10000100
115.513470 N>H 1825 NETAPP_IPV4_ACQUIRED_ASYNC 10000006 00000000 1732a8c0 0132a8c0 0132a8c0
116.513416 H>N 8c84 WLAN_PROFILE_GET     00000000
116.513753 H>N 8c85 WLAN_PROFILE_DEL     ff000000
116.514134 H>N 8c83 WLAN_PROFILE_ADD     0200080f 00000000 00000e00 54455354 4e455431 6e6f7461 7265616c 2d706173 73310000
116.514356 H>N 8c86 WLAN_POLICY_SET      10830300                    connection: auto + fast
116.516276 H>N 9401 SOCKET ...           (the sockets below)
116.524409 H>N 8433 NETCFG_GET           00000700 00001000           STA address, 16
116.524409 N>H 0433 NETCFG_GET           10000006 00000000 00000700 01001000 1732a8c0 00ffffff 0132a8c0 0132a8c0
116.524793 H>N 8433 NETCFG_GET           00000c00 01000400           DNS client, 4
116.529409 H>N 8c86 / 8c8c / 8c86        scan on, results, scan off (as above)
116.534403 H>N 8caf WLAN_RX_STAT_GET     (no args), then every 5.1 s
116.534822 H>N 9c20 NETAPP_GETHOSTBYNAME 0d000200 74696d65 2e6e6973 742e676f 76000000   "time.nist.gov"
118.534822 N>H 1820 NETAPP_GETHOSTBYNAME_ASYNC 10000006 00000000 fae70000 00000000     -6150, no response
```

- The scan-list screen shows "TESTNET1 / Connecting... / WPA2" at once. It reads
  "Connected" from the shot after the profile was stored (about 1 s after the IP).
  The shot between the IP and the store still said "Connecting...". **[confirmed:
  trace+screen, 1 s resolution]**
- The main screen then shows the WLAN icon in the status bar.
  - Its strength follows RX_STAT_GET's average RSSI: full arcs at -55 dBm, and only the
    dot lit, arcs dark, at -88 dBm (`--rssi -88`). The scan entry said -55 in both runs.
    **[confirmed: trace+screen]**
- The firmware does not need its network in the scan results. With `--ssid ''` (an empty
  list) it sent the same WLAN_CONNECT, with SecType 2 from the menu's Security Type.
  The list then showed TESTNET1 with grey bars instead of blue. **[confirmed:
  trace+screen]**

### The sockets once IPv4 is acquired (Network Control ON)

```
H>N 9401 SOCKET 02021100   -> sd 0     H>N 9404 BIND 00000020 c3510000 00000000   sd 0, UDP 50001
H>N 9401 SOCKET 02021100   -> sd 1     H>N 9404 BIND 00000120 c3530000 00000000   sd 1, UDP 50003
H>N 9401 SOCKET 02021100   -> sd 2     H>N 9404 BIND 00000220 c3520000 00000000   sd 2, UDP 50002
H>N 9401 SOCKET 02020020   -> sd 3     H>N 9404 BIND 00000320 300e0000 00000000   sd 3, UDP 12302
H>N 9407 SELECT 03000000 0f000000 c3000000                                     sds 0-3, 200 ms
H>N 9401 SOCKET 02010600   -> sd 4     (TCP)
H>N 9401 SOCKET 02021100   -> sd 5
H>N 9404 BIND 00000420 ea600000 00000000                                       sd 4, TCP 60000
H>N 9408 SETSOCKOPT 05011408 00000000 400d0300                                  sd 5 SO_RCVTIMEO 0 s 200000 us
H>N 9405 LISTEN 04010000                                                       sd 4, backlog 1
H>N 9404 BIND 00000520 00890000 00000000                                       sd 5, UDP 137
then for ever: H>N 9407 SELECT 06000000 3f000000 c3000000 (sds 0-5, 200 ms),
               N>H 1407 (status 0), N>H 1007 SELECT_ASYNC 00000000 00000000 at the timeout
```

- Order of the RS-BA1 binds: control 50001, **audio 50003**, serial 50002.
  **[confirmed: trace]**
- With Network Control OFF (the `sta-static` run), the three RS-BA1 sockets are not
  created. TCP 60000, UDP 137 and UDP 12302 are created all the same, as sds 0-2, and
  SELECT covers sds 0-2. **[confirmed: trace]** What 12302 and 60000 serve is not known.
- Network Control, although its menu says "(Valid after Restart)", took effect on the next
  connection without a restart. **[confirmed: trace]**
- Nothing was ever readable, so no recvfrom or sendto appeared. The datagram path is in
  the spec's section 3.5, read from the disassembly, and was not exercised here.

### Switching off, and booting with the network stored

POWER held (sta run): the firmware closes sd 5, sd 4, then sd 0, 200 ms apart. sds 1-3
were not closed. About 4.5 s later it restarts the NWP (INITCOMPLETE, no STOP), sets
connection policy none, sends WLAN_DISCONNECT, then NETAPP_GET 0x40 and STOP (200 ms).
**[confirmed: trace]**

- WLAN_DISCONNECT when the restart has already dropped the link: answered with status 0
  and no event, the firmware waited for ever on "POWER OFF...". Answered with -2071
  (`e9f70000`, SL_ERROR_WLAN_WIFI_ALREADY_DISCONNECTED), it went on and switched off.
  **[confirmed: trace+screen]**
- The firmware's server task also needs its 200 ms SELECTs to come back (0x1007 at the
  timeout). Without that, the power-off never got as far as closing the sockets.
  **[confirmed: trace+screen]**

POWER again: the normal start (command 21) and version check, then the stored network
(manager command 24). There is **no WLAN_CONNECT**: the NWP is expected to connect by
itself from the profile and the auto policy. **[confirmed: trace]**

```
156.344396 H>N 8432 NETCFG_SET           00000700 01000000           STA DHCP
156.344573 H>N 8c84 WLAN_PROFILE_GET     00000000
156.345041 H>N 8c85 WLAN_PROFILE_DEL     ff000000
156.345252 H>N 8c83 WLAN_PROFILE_ADD     0200080f 00000000 00000e00 54455354 4e455431 6e6f7461 7265616c 2d706173 73310000
156.345570 H>N 8c86 WLAN_POLICY_SET      101d0100                    auto
156.365378 N>H 0008 INITCOMPLETE         (restart, no STOP)
156.715378 N>H 0880 WLAN_CONNECTED_ASYNC (model: 350 ms after INITCOMPLETE)
157.415378 N>H 1825 NETAPP_IPV4_ACQUIRED_ASYNC 1732a8c0 0132a8c0 0132a8c0
157.465466 H>N 8c86 WLAN_POLICY_SET      105d0300                    auto + fast
157.467369 ...    sockets as above, NETCFG_GET 7 and 12, GETHOSTBYNAME, RX_STAT_GET
```

### Wrong passphrase (notareal-wrong1)

```
102.245986 H>N 8c80 WLAN_CONNECT         02080000 00000000 0f544553 544e4554 316e6f74 61726561 6c2d7772 6f6e6731
102.545986 N>H 0881 WLAN_DISCONNECTED_ASYNC 10000006 00000000 08544553 544e4554 31000000 ... 0002005e 1000010f   reason 15
112.246273 H>N 8c86 WLAN_POLICY_SET      105d0300
```

- After the disconnected event the screen still says "Connecting..." for the whole
  10 s. Then the firmware sets the auto+fast policy and shows "Failed to connect to the
  Access Point." with CLOSE. It sends no retry and stores no profile.
  **[confirmed: trace+screen]**
- The failure looks timed: 10.0 s after WLAN_CONNECT with no IPv4 acquired, not when
  0x0881 arrived. Whether the reason code or the event matters at all was not varied.
  **[inferred]**

### Static address (DHCP OFF, 192.168.50.77, gateway and DNS 192.168.50.1)

- Manual Connect right after entering it still sends DHCP. The address is
  "(Valid after Restart)". **[confirmed: trace]**
- After the power cycle, the firmware sends STA static in place of DHCP, before the
  profile steps. Then, after the restart's INITCOMPLETE, it sets the DNS client's
  timing. **[confirmed: trace]**

  ```
  205.840009 H>N 8432 NETCFG_SET    00000700 04001000 4d32a8c0 00ffffff 0132a8c0 0132a8c0
  205.961067 H>N 9c0b NETAPP_SET    00002000 00000400 d0070300     DNS client: 2000 ms, 3 tries
  206.231051 N>H 1825 NETAPP_IPV4_ACQUIRED_ASYNC 4d32a8c0 0132a8c0 0132a8c0
  ```

### Access Point (TESTAP705 / notareal-pass2)

Connection Type > Access Point, then WLAN ON (manager command 41):

```
121.167686 H>N 8cb4 WLAN_SET_MODE        02000000                     AP
121.187535 N>H 0008 INITCOMPLETE         10000006 00000000 03000000 00000000 00000000   (restart, status 3 = AP)
121.287535 N>H 1825 NETAPP_IPV4_ACQUIRED_ASYNC 012d7b0a 012d7b0a 012d7b0a   (model: TI default 10.123.45.1)
121.288740 H>N 8cb5 WLAN_CFG_SET         00000100 09000200 45550000   country "EU"
121.288925 H>N 8433 / 8432               MAC get, MAC set 00:90:C7:FF:FF:FF
121.289401 H>N 9c27 NETAPP_GET           01004000 00000000
121.289642 H>N 9c0b NETAPP_SET           e0ef0200 00000c00 00100000 0a3ba8c0 133ba8c0   DHCP server: lease 4096 s, .10-.19
121.290013 H>N 9c0b NETAPP_SET           00001000 00000600 49432d37 30352020          device URN "IC-705"
121.290200 H>N 9c0a NETAPP_START         06000000                     DHCP server + mDNS
121.290617 H>N 9c0b NETAPP_SET           06000100 05000100 00000000   HTTP opt 5 = 0
121.290815 H>N 8cb5 WLAN_CFG_SET         30350000 00000900 54455354 41503730 35002020   AP SSID "TESTAP705"
121.291006 H>N 8cb5 WLAN_CFG_SET         00000000 06000100 02000000   AP security: 2 (WPA/WPA2)
121.291321 H>N 8cb5 WLAN_CFG_SET         00000000 07000e00 6e6f7461 7265616c 2d706173 73320020   AP password
121.291515 H>N 8cb5 WLAN_CFG_SET         00000000 04000100 00000000   hidden SSID: 0
121.291913 H>N 8cb5 WLAN_CFG_SET         00000000 03000100 01000000   channel 1
121.292114 H>N 8cb5 WLAN_CFG_SET         00000000 1a000200 3c000000   max station aging 60 s
121.292484 H>N 8cb5 WLAN_CFG_SET         00000000 13000100 01000000   max stations 1
121.292685 H>N 8cb5 WLAN_CFG_SET         00000100 0b000100 00000000   general: AP TX power 0
121.292888 H>N 8432 NETCFG_SET           00000800 04001000 013ba8c0 00ffffff 013ba8c0 013ba8c0   AP static 192.168.59.1/24
121.293157 H>N 8c86 WLAN_POLICY_SET      10000000                     connection: none
121.312539 N>H 0008 INITCOMPLETE         (restart, status 3)
121.412539 N>H 1825 NETAPP_IPV4_ACQUIRED_ASYNC 013ba8c0 013ba8c0 013ba8c0   192.168.59.1
121.413729 H>N 8c86 WLAN_POLICY_SET      20000004 14000000            scan off
121.414...  sockets exactly as in station mode, then SELECT every 200 ms
122.578596 H>N 8433 NETCFG_GET           00000300 00000100            AP stations connected, 1; every 5.1 s
138.291339 N>H 082e WLAN_STA_ADDED_ASYNC 02005e20 00010000            (join-station)
138.291339 N>H 182c NETAPP_IP_LEASED_ASYNC 0a3ba8c0 80510100 02005e20 00010000
142.976229 N>H 0433 NETCFG_GET           ... 00000300 00000100 01000000   count now 1
```

- **The AP start needs IPv4 acquired.** With `--no-ap-ip-event`, the firmware never
  configured the AP. INITCOMPLETE (status 3) was followed by a restart about 1.07 s
  later, then another 70 ms after that, and so on for the rest of the run (49
  INITCOMPLETEs in 25 s). In station mode nothing waits for an IP at start.
  **[confirmed: trace]**
- Any address will do for that first event: the firmware went on after TI's default
  10.123.45.1, and only then set 192.168.59.1. **[confirmed: trace]**
- A station joining (0x082E, then 0x182C) changed nothing visible, neither on the main
  screen (the AP icon, a WLAN symbol in a box) nor in the trace. The station-count poll
  read 1 afterwards. Presumably the count feeds the Inactivity WLAN OFF Timer.
  **[confirmed: trace+screen; the timer use is inferred]**
- The SSID's ConfigLen is the text's length. An earlier run where CLR had left
  "TESTAP705C-705" sent len 14 with exactly those bytes. **[confirmed: trace]**

### Names

- WLAN SET > **Network Name** (empty by default) goes to the NWP as NETAPP_SET device
  (0x10) option URN (0), e.g. `e0ef1000 00000800 4e45544e 414d4531` "NETNAME1". Empty,
  the firmware sends "IC-705". **[confirmed: trace]**
- Remote Settings > **Network Radio Name** (RADIONAME1) was not sent to the module.
  It belongs to the RS-BA1 protocol. **[confirmed: trace]**

## Facts table

All multi-byte fields are little-endian except socket ports. IPv4 addresses are u32
numbers, a.b.c.d = a<<24|b<<16|c<<8|d, so 192.168.50.23 is `17 32 a8 c0` on the wire.
That was confirmed by the firmware's own static address, and by the 0x1825 address it
showed as acquired.

Offsets count from the first argument byte, after the 8-byte response header on N>H.
"Status" in H>N descriptors is whatever was on the stack, and the module ignores it.

### Device and start-up

| Opcode | Dir | Name | Layout (offset size field) | Meaning, firmware use | Tag |
|---|---|---|---|---|---|
| 0x0008 | N>H | INITCOMPLETE | 0 u32 Status, 4 u32 ChipId, 8 u32 MoreData | Status 1 = station, 3 = AP. Sent after every nHIB rise. The station start loops until one is read. | confirmed: trace |
| 0x8473/0x0473/0x0073 | H>N/N>H/N>H | STOP | cmd: 0 u16 timeout ms (200), 2 pad; async: 0 u32 status 0 | Only at the end of the boot-time start and in the power-off. Every other restart is an nHIB pulse with no STOP. | confirmed: trace |
| 0x8466/0x0466 | both | DEVICE_GET | 0 u16 Status, 2 u16 SetId 1, 4 u16 Option 12, 6 u16 Len 20; reply +8 ChipId u32, FW[4], PHY[4], NWP[4], ROM u16, pad | Version check: FW 2.0.0.0, PHY 2.2.0.7, NWP 3.17.0.4 | confirmed: trace |

### WLAN

| Opcode | Dir | Name | Layout | Meaning, firmware use | Tag |
|---|---|---|---|---|---|
| 0x8CB4 | H>N | WLAN_SET_MODE | 0 u8 mode (2 = AP), 1 pad[3] | Before the AP restart. The NWP must report status 3 afterwards. | confirmed: trace |
| 0x8CB5 | H>N | WLAN_CFG_SET | 0 u16 Status, 2 u16 ConfigId, 4 u16 ConfigOpt, 6 u16 ConfigLen, 8 data (padded to 4) | (1,9,2) country "EU"; AP (0,0,n) SSID, (0,6,1) security 2, (0,7,n) passphrase, (0,4,1) hidden 0, (0,3,1) channel 1, (0,26,2) max aging 60, (0,19,1) max stations 1; (1,11,1) AP TX power 0 | confirmed: trace (option names TI) |
| 0x8C86 | H>N | WLAN_POLICY_SET | 0 u8 type, 1 pad, 2 u8 option, 3 u8 option length, 4 data | type 0x30 PM opt 0; 0x10 connection opt 0 none / 1 auto / 3 auto+fast; 0x20 scan opt 0 or 3 (enable+hidden), data u32 interval s (20, or 3 while scanning) | confirmed: trace (bit names TI) |
| 0x8C8C/0x0C8C | both | SCAN_RESULTS_GET | cmd: 0 u8 index 0, 1 u8 count 30, 2 pad; reply: 0 i16 entry count, 2 pad, 4 entries of 44: 0 Ssid[32], 32 Bssid[6], 38 u8 SsidLen, 39 i8 RSSI, 40 u16 SecurityInfo, 42 u8 channel, 43 pad | Read in the same ms as the scan is enabled, in Manual Connect and after each connect. RSSI sets the list's bars. Not required for a connect. | confirmed: trace+screen |
| 0x8C80/0x0C80 | both | WLAN_CONNECT | 0 u8 SecType (2), 1 u8 SsidLen, 2 Bssid[6] (0), 8 u8 KeyLen, 9 SSID, then key, padded | Manual Connect only, 100 ms after the restart's INITCOMPLETE. The reply needs only status 0. | confirmed: trace |
| 0x0880 | N>H | STA connected | 0 u8 SsidLen, 1 Ssid[32], 33 Bssid[6], 39 pad (40 bytes) | Expected before the IP; the UI does not say Connected on this alone | confirmed: trace+screen |
| 0x0881 | N>H | STA disconnected | as 0x0880, 39 u8 reason | Reason 15 (4-way handshake timeout) sent 0.3 s after a wrong key. The UI failed at the 10 s timeout, not at this event. | confirmed: trace+screen (reason value inferred) |
| 0x8C81/0x0C81 | both | WLAN_DISCONNECT | no args; reply 0 i16 status, 2 pad | Power-off. When not connected it must return non-zero (-2071) or carry an 0x0881, or the power-off hangs. | confirmed: trace+screen |
| 0x8C84 | H>N | PROFILE_GET | 0 u8 index 0, 1 pad[3] | Before every profile store. All-zero reply accepted. | confirmed: trace |
| 0x8C85 | H>N | PROFILE_DEL | 0 u8 index (0xFF = all), 1 pad[3] | Before every store, and at WLAN ON | confirmed: trace |
| 0x8C83 | H>N | PROFILE_ADD | 0 i16 SecType 2, 2 u8 SsidLen, 3 u8 priority 15, 4 Bssid[6] 0, 10 u8 KeyLen, 11 u8 WepKeyId 0, 12 SSID, key | 1.0 s after a successful connect's IP, and at every boot with a stored network. Reply status 0 (the index). | confirmed: trace |
| 0x8CAF/0x0CAF | both | RX_STAT_GET | no args; reply 76 bytes: 0 u32 valid packets, 4 u32 FCS errors, 8 u32 address mismatch, 12 i16 avg data RSSI, 14 i16 avg mgmt RSSI, 16 u16[20] rate histogram, 56 u16[6] RSSI histogram, 68 u32 start µs, 72 u32 now µs | Station connected: polled every 5.1 s from the post-IP steps on. No RX_STAT_START is sent. The average RSSI sets the status-bar WLAN icon (full at -55, empty at -88). | confirmed: trace+screen (layout TI) |
| 0x082E | N>H | STA added (AP) | 0 Mac[6], 6 pad[2] | No visible reaction | confirmed: trace+screen |

### NetCfg and NetApp

| Opcode | Dir | Name | Layout | Meaning, firmware use | Tag |
|---|---|---|---|---|---|
| 0x8432 | H>N | NETCFG_SET | 0 u16 Status, 2 u16 ConfigId, 4 u16 ConfigOpt, 6 u16 ConfigLen, 8 data | (1,1,6) MAC 00:90:C7:FF:FF:FF; (7,1,0) STA DHCP; (7,4,16) STA static: Ip, Mask, Gw, Dns u32; (8,4,16) AP static, same layout | confirmed: trace |
| 0x8433/0x0433 | both | NETCFG_GET | as SET with no data; reply: descriptor (Opt = mode, Len) + data | (2,-,6) MAC at start (zero reply accepted); (7,-,16) once after the IP; (12,-,4) DNS client, once (zero reply accepted); (3,-,1) AP station count, every 5.1 s | confirmed: trace |
| 0x9C0B | H>N | NETAPP_SET | 0 u16 Status, 2 u16 AppId, 4 u16 Opt, 6 u16 Len, 8 data | (0x10,0,n) device URN = Network Name or "IC-705"; (1,5,1) HTTP opt 5 = 0; (2,0,12) DHCP server: u32 lease 4096, u32 first .10, u32 last .19; (0x20,0,4) DNS client u16 2000 ms, u16 3 tries (static only) | confirmed: trace (option names TI) |
| 0x9C0A | H>N | NETAPP_START | 0 u32 app mask | 4 (mDNS) as station, 6 (DHCP server + mDNS) as AP | confirmed: trace |
| 0x9C27 | H>N | NETAPP_GET | 0 u16 Status, 2 u16 AppId 0x40, 4 u16 opt 0, 6 u16 len 0 | At start and before STOP; meaning unknown; zero reply accepted | confirmed: trace |
| 0x1825 | N>H | IPv4 acquired | 0 u32 Ip, 4 u32 Gateway, 8 u32 Dns | Station: starts the sockets and NTP and stores the profile. AP: required within about 1 s of INITCOMPLETE, or the firmware restarts the NWP for ever. | confirmed: trace |
| 0x182C | N>H | IP leased (AP) | 0 u32 Ip, 4 u32 lease s, 8 Mac[6], 14 pad | No visible reaction | confirmed: trace+screen |
| 0x9C20/0x1820 | both | GETHOSTBYNAME | cmd: 0 u16 name length 13, 2 u8 family 2, 3 pad, 4 name; async: 0 i16 status, 2 pad[2], 4 u32 ip | "time.nist.gov" once per connection (NTP). After -6150 at 2 s, no retry within the 20-38 s the connections lasted. | confirmed: trace |

### Sockets

| Opcode | Dir | Name | Layout | Meaning, firmware use | Tag |
|---|---|---|---|---|---|
| 0x9401/0x1401 | both | SOCKET | cmd: 0 u8 domain 2, 1 u8 type (1 stream, 2 dgram), 2 u8 protocol (17, 6 or 0), 3 pad; reply 0 i16 sd, 2 u8 sd, 3 pad | sd numbers are used as given | confirmed: trace |
| 0x9404/0x1404 | both | BIND | 0 u16 0, 2 u8 sd, 3 u8 family<<4 (0x20), 4 u16 port **big-endian**, 6 pad[2], 8 u32 address 0 | Ports as listed above | confirmed: trace |
| 0x9408 | H>N | SETSOCKOPT | 0 u8 sd, 1 u8 level 1, 2 u8 option 20 (SO_RCVTIMEO), 3 u8 len 8, 4 u32 s, 8 u32 µs | UDP 137: 200 ms | confirmed: trace |
| 0x9405 | H>N | LISTEN | 0 u8 sd, 1 u8 backlog 1, 2 pad | TCP 60000 | confirmed: trace |
| 0x9407/0x1407/0x1007 | both | SELECT | cmd: 0 u8 nfds, 1 u8 read count, 2 u8 write count, 3 pad, 4 u16 read mask, 6 u16 write mask, 8 u16 tv_usec/1024 (195 = 200 ms), 10 u16 tv_sec; reply 0 i16 status; async 0 i16 status, 2 u8 rd count, 3 u8 wr count, 4 u16 rd mask, 6 u16 wr mask | Repeated every 200 ms. The async must come at the timeout, or the server task stalls and the power-off hangs. | confirmed: trace+screen (field names TI) |
| 0x9402 | H>N | CLOSE | 0 u8 sd, 1 pad[3] | Power-off: sd 5, 4, 0 | confirmed: trace |

### Timing and order the firmware relies on

- INITCOMPLETE within the driver's wait after nHIB rises. 50 ms was fine; the station
  start loop tolerates two unread starts. **[confirmed: trace]**
- Command → response immediately (100 µs here). **[confirmed: trace]** How long the
  firmware waits before "No Cmd Ack detected" was not measured.
- Station: 0x0880, then 0x1825. The model sent them 0.3 s and 1.0 s after the connect,
  or 0.35 s and 1.05 s after the INITCOMPLETE that follows an auto-connect.
  - The connect fails in the UI if no IP arrives within **10 s** of WLAN_CONNECT.
    **[confirmed: trace+screen]**
  - The firmware acts on the IP about 1.0 s later (profile store) when it came from
    Manual Connect, and at once (sockets) when it came from the stored network.
    **[confirmed: trace]**
- AP: 0x1825 within about **1 s** of each INITCOMPLETE (status 3). **[confirmed: trace]**
- Selects: the async at the timeout the command carries (200 ms). **[confirmed: trace]**
- Polls while up: RX_STAT_GET (station) or NETCFG_GET 3 (AP), every 5.1 s.
  **[confirmed: trace]**
- The response header was always TxPoolCnt 16 and DevStatus 0. The firmware never stalled
  on flow control, and never needed DevStatus bit 0 (connected). **[confirmed: trace]**

## Still unknown

- How a real CC3120 actually answers. Everything N>H here is the model's, built from
  TI's headers and corrected only where the firmware objected. The reason code a real NWP
  gives for a wrong WPA2 key is one example, and its scan timing (results available
  0.2 ms after enabling) another.
- Which of the two average RSSIs in RX_STAT_GET drives the status-bar icon (the model
  sets both the same), and the thresholds between its steps.
- NETAPP_GET app 0x40, and what UDP 12302 (protocol 0) and TCP 60000 serve.
- Why only sd 0 of the three RS-BA1 sockets is closed at power-off.
- What UDP 137 answers (NetBIOS name service is the guess). **[inferred]**
- The Access Point scan list's own connect path remains untraced. The 25 Nov
  additions below cover switching back to Station, datagrams and a 64-hex key.

## 25 Nov 2026: opt-in host sockets and the remaining menu cases

All runs here are local QEMU/705E140, with invented credentials. No radio, Pi,
RF, routed guest network, or real WLAN was used. Private screenshots and raw logs
remain outside git.

### Running the bridge

`ic705-cc3120.hostnet` defaults **off**. Opt in with:

```
-global ic705-cc3120.hostnet=on
-global ic705-cc3120.hostaddr=127.0.0.1
-global ic705-cc3120.port-offset=1000
```

`hostaddr` is a numeric IPv4 bind address (default loopback). Each nonzero local
port becomes guest port + offset; zero still requests an ephemeral port. Thus
50001/50002/50003 and TCP 60000 appear on 51001/51002/51003 and 61000 with these
options; UDP 137 appears on 1137. An out-of-range sum fails rather than wrapping.
The guest keeps its invented network addresses. A host source address is assigned
`.100`, then `.101`, etc., on the Station or AP subnet; peer ports stay unchanged.
Replies translate that address back to the learned host address. Only learned
peers are destinations; this does not route the invented guest network onto a LAN.
The mapping is shared across sockets because the control protocol advertises the
same client's serial and audio ports. Hibernate/reset closes the host sockets,
cancels pending operations, and forgets the peer mappings.

Socket I/O is nonblocking. A select snapshots readiness once, then uses QEMU fd
handlers; each callback unregisters itself and schedules completion on the virtual
clock. Select and receive deadlines use that same guest clock. There is no host
polling timer and an unread fd cannot repeatedly wake the main loop. Unsupported
socket options report an error. IPv6, raw/secure sockets and DNS forwarding are
outside this bridge; DNS retains its previous synthetic failure.

From a workstation worktree, on the build host (push the branch first; `$RUNNER_OUT` comes home):

```
bash -c '"$PY" machines/ic705/tools/wlan_bridge_check.py --out "$RUNNER_OUT"'
bash -c '"$PY" machines/ic705/tools/wlan_trace.py ap-sta --out "$RUNNER_OUT"'
bash -c '"$PY" machines/ic705/tools/wlan_trace.py sta-hex --out "$RUNNER_OUT"'
```

The socket unit test needs no emulator and runs anywhere with glib:

```
cc -Wall -Werror -O2 machines/ic705/tools/test_cc3120_hostnet.c $(pkg-config --cflags --libs glib-2.0) -o /tmp/705-hostnet-test
/tmp/705-hostnet-test
```

Inside a container with its own QEMU build, run the same scripts with
`python3` and an `--out` outside the tree.

The bridge check enters Network Control ON, Network User1 `emu` / `testpass1`, and
Station `TESTNET1` / `notareal-pass1`, all by touch, then power-cycles through the
POWER property. It uses no USB CI-V, RAM setting pokes, or preloaded settings.
`wlan_client.py` can also run separately against an already configured emulator;
it deliberately accepts only IPv4 loopback. Its original implementation uses
public wire descriptions, not another client's source:
[CardSat protocol description](https://github.com/prstoetzer/CardSat/blob/main/docs/interfaces/ICOM_LAN_PROTOCOL.md)
(the project declares MIT), and
[RigPlane packet layouts](https://github.com/rigplane/rigplane-core/blob/main/docs/internals/protocol.md).
The substitution table is a protocol interoperability constant. It is the 95-entry
table in CardSat's document (section 6, "passcode()"), which says its packet layouts were
extracted from nonoo/kappanhang (MIT); RigPlane's MIT document describes the same
cipher without listing the table.

Who read what, so the record is exact. Static analysis produced the client (25 Nov 2026) inside
the build host container, from those two documents and this trace. wfview's source was not
in its checkout: the only copy on our hosts is in a gitignored scratch directory of
another worktree on the workstation. Afterwards, a Claude review agent on the workstation compared the
finished client with that wfview source, only to check that nothing had been carried
over. It found nothing beyond the protocol's own constants. It did not change the
client. Nothing in the client was written with wfview open.

### 64-hex-digit WPA key

Scenario `sta-hex`, invented key `0123456789abcdef` repeated four times.
**[confirmed: trace+screen]**

- At 158.465941 s, `WLAN_CONNECT` (0x8C80), SPI argument length 84: security type 2,
  SSID length 8, six zero BSSID bytes, **KeyLen 64**, `TESTNET1`, then all 64 ASCII
  hex digits, followed by three padding bytes. The firmware did **not** turn it
  into 32 binary bytes before handing it to the module.
- At 160.466525 s, `PROFILE_ADD` (0x8C83), argument length 84: descriptor
  `0200080f 00000000 00004000`, SSID, the same 64 ASCII bytes, with no trailing
  padding needed. The profile has the same security type (2) as a passphrase.
- After POWER off/on, at 200.345175 s, it sent that same profile again. The
  synthetic association succeeded, the scan list said Connected, and the WLAN
  status icon returned after restart. This establishes the host driver's wire
  representation; it does not test a physical NWP's WPA implementation.

### Access Point back to Station

Scenario `ap-sta`, AP `TESTAP705` / `notareal-pass2`, then Connection Type > Station,
then Manual Connect to `TESTNET1` / `notareal-pass1`. The SET menu remembers its
page when reopened; returning from the main screen goes straight to SET page 3.
**[confirmed: trace+screen]**

- The AP was already up at 192.168.59.1 and had received a station-added/lease pair.
- At 146.260523 s the firmware sent STOP (`c8000000`, 200 ms). It started again in
  AP role, accepted INITCOMPLETE status 3 and an IP-acquired event for 192.168.59.1,
  then at 146.386331 s sent **WLAN_SET_MODE 0**, four arguments `00000000`.
- The next INITCOMPLETE, at 146.406316 s, reported **status 1 (Station)**. There was
  no IP-acquired event for this station start. It continued with country EU, MAC
  configuration, device URN `IC-705`, NETAPP_START 4 (mDNS), HTTP option 5 = 0,
  normal power policy, and connection policy none.
- At 146.533410 s it selected STA DHCP (`NETCFG_SET 7, option 1, length 0`), read
  profile 0, deleted all profiles, and selected auto-connect. With no station
  profile stored, changing role alone did not associate with a network.
- Manual Connect later sent the normal CONNECT at 206.444370 s. Connected and IP
  events followed at 206.744370 and 207.444370 s; PROFILE_ADD followed at
  208.445058 s. The main-screen icon changed from the boxed AP icon to the ordinary
  Station WLAN symbol. The station address was 192.168.50.23.

### Datagram and CI-V facts

Network User1 `emu` / `testpass1`, administrator NO, RX enabled and TX disabled in
the stream request. All facts below are **[confirmed: trace]** unless stated
otherwise. Multi-byte fields in the Icom UDP protocol have their own endianness;
they are payload bytes inside the SimpleLink descriptors.

| Traffic | Observed bytes / layout |
|---|---|
| RECVFROM command 0x940B | 4 arguments: requested length u16 LE (2000), sd u8, family/flags u8 (`0x20` for IPv4). No synchronous acknowledgement; the driver consumes 0x100B. |
| RECVFROM async 0x100B | After the 8-byte module response header: received length i16 LE at 0, sd at 2, **literal family 2 at 3**, port u16 BE at 4, two pad bytes, IPv4 u32 LE at 8, then datagram at 12. Returning `0x20` at offset 3 lets the payload through but leaves the firmware's reply address unset; family 2 produced correctly addressed replies. |
| SENDTO 0x940D | Length u16 LE at 0, sd at 2, `0x28` family/flags at 3, port BE at 4, pad at 6, IPv4 LE at 8, payload at 12. SPI length = 12 + UDP length (padded to four bytes on the bus). No per-send synchronous response was needed. The low flag value 8 is observed; its meaning was not independently tested. |
| SELECT | Input read-count byte was zero even when read mask was `0x003F`. An async status 1, read count 1 and the socket's bit in read mask caused RECVFROM. The mask, not the input count, identifies the watched sockets. |
| Icom UDP common header | 0 u32 total length LE; 4 u16 type LE; 6 u16 sequence LE; 8 sender session ID (4 opaque bytes); 12 receiver session ID. Replies swap the two IDs. |
| Discovery / ready | 16 bytes, type 3 → 4 (are-you-there / here), then type 6 → 6 (ready), ready sequence 1. Independent on control, serial and audio sockets. |
| Login | Request 128 bytes; reply 96. Reply byte 20 = 2, byte 21 = 0; request ID/token at 26–31; error/status at 48–51 was zero. `FTTH` at 64 and byte 80 = 1 were observed in the reply. |
| Token / capabilities | 64-byte requests, byte 21 = 2 then 5. Firmware sent 168-byte capabilities, 144-byte radio connection information, then a 64-byte reply with byte 21 = 5. The capabilities held CI-V address A4 at offset 148. |
| Stream request / status | Request 144 bytes, byte 21 = 3, token at 26–31, radio identity at 32–47, `IC-705` at 64, encoded user at 96. RX/TX enables at 112/113 were 1/0, codec bytes 114/115 were 4/4; requested rates at 116/120 were 48000 as BE u32; advertised client ports at 124/128 were BE u32. Firmware sent 80-byte success status with guest serial/audio ports **50002/50003** at 66/70 (BE u16), then 144-byte connection information with byte 96 = 1. Host port offset does not alter these payload fields. |
| Ping | 21 bytes, type 7, **length field zero**, sequence LE at 6; byte 16 = 0 for request; four counter bytes at 17. Requests arrived about every 100 ms of guest time on all three streams. Replying with byte 16 = 1 and the same counter worked. A parser requiring length field = datagram size drops these pings. |
| Idle / sequence | 16-byte type 0 packets. Client idles must advance the client's outgoing tracked sequence, shared with its data packets. Using the received packet sequence for outgoing idles caused retransmit requests and prevented CI-V. No such requests occurred in the corrected clean-session frequency exchange. |
| Serial open | 22 bytes, payload `c0 01 00 00 00 05` after the 16-byte header. No separate open reply was required before a CI-V query. |
| CI-V UDP wrapper | 21 + N bytes: byte 16 `c1`, bytes 17–18 N LE, bytes 19–20 inner sequence BE, then raw CI-V. Echo and response were separate datagrams. |

The frequency exchange (host controller E0, radio A4), from one clean session:

```
329.133  client  FE FE A4 E0 03 FD                        read frequency
329.140  radio   FE FE A4 E0 03 FD                        echo (27-byte UDP)
329.145  radio   FE FE E0 A4 03 00 00 10 14 00 FD         14,100,000 Hz (32-byte UDP)
329.163  client  FE FE A4 E0 05 00 50 28 14 00 FD         set 14,285,000 Hz
329.167  radio   FE FE A4 E0 05 00 50 28 14 00 FD         echo
329.179  radio   FE FE E0 A4 FB FD                        accepted
329.179  client  FE FE A4 E0 03 FD                        read again
329.194  radio   FE FE A4 E0 03 FD                        echo
329.206  radio   FE FE E0 A4 03 00 50 28 14 00 FD         14,285,000 Hz
```

The observed query-to-answer times were 12 and 27 ms of guest time; set-to-ACK was
16 ms. These are this emulated run's timings, not radio or physical NWP guarantees.
The LCD visibly changed from **14.100.00** to **14.285.00**, and the client session
made the boxed `WLAN` label appear. No USB CI-V connection was present.

### Audio received on 50003

That same clean-session capture received 157 audio datagrams during the exchange
and the following 1.5 guest seconds. Lengths were **1388** and **580** bytes, in
pairs about 20 ms apart. Their headers used the audio session IDs; type 0 and the
outer sequence were followed by byte 16 `0x81` (first fragment) or `0x80` (second),
byte 17 `0x06`, inner sequence BE at 18–19, zero bytes 20–21, payload length BE at
22–23 (**1364** or **556**), then that many bytes. The inner sequence advanced for
every datagram. The fragmentation interpretation is inferred from the repeated
pairing; the lengths, bytes and timing are observed. The two payload lengths total
1920 bytes per pair, consistent with the requested 48 kHz mono 16-bit / 20 ms.
All audio payload bytes were zero with the default modeled AF input: receipt and
packetization were verified, not audible signal fidelity or PCM endianness.


### Validation on 25 Nov 2026

- Fresh `wlan_bridge_check.py`: **exit 0**, 14,100,000 → 14,285,000 Hz by CI-V,
  LCD frequency crop changed, **153 audio datagrams**, lengths 580 and 1388.
- `regress_boot.sh`: **exit 0**, stock main-screen SHA-256 unchanged with hostnet
  off. The script itself is unchanged.
- `wlan_trace.py ap-sta` and `sta-hex`: **exit 0**; mode/key bytes and screenshots
  inspected. The menu scenarios now reject a run missing the expected wire event.
- The real-loopback C test passed UDP reply translation, select readiness and
  guest deadlines, receive timeout, TCP accept/receive/send, descriptor reuse,
  reset cleanup and port-offset overflow rejection. TCP 60000's application
  protocol remains unknown; these TCP operations were tested with the socket
  harness, not an identified firmware application exchange.
- These runs were in an isolated container (QEMU v11.1.1 built locally, its own venv).

Re-run on the build host at integration (25 Nov 2026, the build-host runner): `wlan_bridge_check.py`
exit 0, 14,100,000 → 14,285,000 Hz, LCD changed, 154 audio datagrams of 580 and
1388 bytes. `wlan_trace.py` sta, sta-wrong, sta-static, ap and names (bridge off, as
before) and the new ap-sta and sta-hex (their wire-event checks included) all exit 0.
regress_boot.sh for the 705 and the 7300 both pass with the expected screens. The
socket unit test passes on the workstation.

## 27 Dec 2026: LAN CI-V dispatch, AP client, scope and the I/Q boundary

**[emulator]** These were local container runs of stock **705E140**, main MD5
`62fbe39f29bcf0b3cc341b861912047d`, loaded at `0x20005000`. QEMU v11.1.1 was built
from the cached tarball with the repository patches, cached Python and 16 build
jobs. The advertised development headers were absent; Debian development packages
were extracted under `/tmp` for the build. No radio, Pi, RF, ssh, routed guest
network, external client source or real credentials were used. The SAT image was
absent from the advertised private mount; these checks do not need a card.

**[emulator]** Private evidence is under `private/out/lan-trace/`: `station/`,
`ap/`, `scope/` contain packet JSONL, QEMU/SimpleLink logs, LCD captures and
`result.json`; `exploration.json` records the additional format/socket/Transceive
probes. An instruction-observation plugin recorded the AP CI-V hand-offs without
changing instructions or answering commands. Only the later Transceive experiment
changed a setting byte directly, as described below. **[static]** Addresses below
are for this main image; task labels describe their entry points, not recovered
Icom symbol names.

### Receive, dispatch and return

**[static]** The shared dispatcher **entry is `0x2001b648`**. The previously noted
USB address `0x2001b688` is its command-number range check, inside that routine.
`0x2001b894` selects a completed transport mailbox and calls it. Normal foreground
processing reaches that selector at `0x200d5104` in `0x200d4f00`; it is not run by
the LAN receive task.

| Step | Routine(s), queue/buffer and execution context | Evidence |
|---|---|---|
| SimpleLink receive | `0x20253498` reads/classifies a response. `0x20253740` selects the `0x100b` RECVFROM descriptor size (12 bytes); `0x2025392c` onward copies its descriptor and payload into the pending receive's buffers, then `0x20253a5c` signals its waiter. Driver pointer is at `0x20381de0`, with pending-operation records at driver + `0x0c + 24*n` and selected index at +`0x170`. `0x2025702c` is `sl_RecvFrom`, issuing `0x940b` and returning the async result. | **[static]** |
| Receive context | The SimpleLink service/spawn task is `0x20251f2c` → `0x20258998` → `0x20253e5c`. The same receive engine can run synchronously in an API waiter (`0x20254210` calls it too). IRQ wrapper `0x20251bac` schedules service rather than parsing Icom UDP itself. | **[static]** |
| Icom UDP receive | Task entry `0x201f950c` (creation record `0x203005dc`, priority 198) selects the three sockets. For serial it calls `sl_RecvFrom` at `0x201f9748`, using datagram buffer **`0x205d86f0`**, then `0x201fa2d4` at `0x201f975c`. In these runs control/audio/serial descriptors were **0/1/2** respectively. | **[static] [emulator]** |
| UDP header/session parser | `0x201fa2d4` supplies serial connection context **`0x2052df48`** to common Icom UDP parser **`0x201fb148`**. This checks packet type, peer and session IDs and handles handshake/ping/retransmission. Type-0 data enters `0x201f6aa8` → `0x201f68cc`, the sequence/reordering queue. Serial RX queue pointer at context +`0x18` is **`0x2056af20`**, with 128 16-byte metadata slots and head/tail at queue +`0x800/+0x802`. Context +`0x14` is the separate TX retransmission cache, **`0x205bef2c`**. | **[static]**; pointers also **[emulator]** |
| C1 unpack and frame assembly | Serial RX task **`0x201fa334`** (record `0x2030063c`, priority 183) dequeues through `0x201f6af4` → `0x201f69b4`. At `0x201fa3f0` it reads the five-byte wrapper, LE length at +1, caps copied input at 256 bytes, and accepts data when wrapper bit 0 is set (`c1` in our traffic). It assembles FE/FD-delimited CI-V across input chunks at `0x201fa45c` onward. `c0` takes no command-dispatch path here. | **[static]** |
| Echo and mailbox hand-off | Completed raw frame is echoed at **`0x201fa588`–`0x201fa5e4`**, before destination-address filtering. `0x201fa5f8` strips FE preamble bytes; `0x201fa60c`–`0x201fa634` checks broadcast/radio addressing. `0x201fa650`–`0x201fa674` copies the remaining controller/command/FD bytes into LAN mailbox **`0x20388881`**: ready +0, input +1, length +`0x81`. | **[static]** |
| Common dispatch | `0x2001b910` selects that mailbox, writes source **2** to **`0x203800c9`**, and copies input to **`0x203892d8`**. It calls `0x2001b648` at `0x2001b9ac`; command tables are `0x202daa00` and `0x202dab48`. Shared answer scratch is **`0x20389358`**. | **[static]** |
| Answer back to LAN | At **`0x2001ba14`**, source 2 selects mailbox output **`0x20388903`** (+`0x82`) and pending/length **`0x20388983`** (+`0x102`). Serial TX task **`0x201fa6c8`** (record `0x2030064c`, priority 183) takes it at `0x201fa774`, prepends FE FE, and builds a C1 wrapper at `0x201fa7d8`, in **`0x205d9b8d`**. | **[static]** |
| Both sends | Echo wrapper is in **`0x205d9a88`**. Echo and answer call **`0x201f671c`** (outer UDP header/sequence), **`0x201fafec`** → **`0x201f97b0`** (saved destination), **`0x20256f50`** (`sl_SendTo`), with opcode **`0x940d`** set at **`0x20256fd0`**. Echo runs in serial RX; answer runs in serial TX. `0x201fa060` retains the sent packet for retransmission. | **[static]** |

**[emulator]** One AP frequency read made the complete observable chain: RECVFROM
`0x100b`, sd **2**, length 27, peer `192.168.59.100`; C1 unpack at `0x201fa424`;
echo send; mailbox hand-off at `0x201fa654`; dispatcher entry `0x2001b648` with
source byte **2** and input `E0 03 FD`; TX packaging at `0x201fa7d8` with answer
`E0 A4 03 00 00 10 14 00 FD`; then separate SENDTOs for echo and answer. Observed
stacks distinguish the receive engine (`SP=0x204a9730`), serial RX
(`0x204b13e8`), foreground dispatch (`0x2049b860`) and serial TX (`0x204b2968`).
The serial RX task's raw assembled frame was at `0x204b19d8` in this run.

**[static]** There are two layers of return routing. `0x203800c9` remembers the
transport while a command runs; the selector copies its answer back to the same
mailbox and resets the selector to `ff`. USB is source **1**, mailbox
`0x20388673` (ready +1, input +2, answer +`0x83`, answer length +`0x103`), fed by
`0x2002a050` → `0x20029ea0`. Bluetooth is source **4**, mailbox **`0x20388b62`**,
fed by `0x20014934` (answer +`0x82`, length +`0x102`). Both join LAN at
`0x2001b894`/`0x2001b648`. Independently, LAN context `0x2052df48` remembers the
peer IPv4 at +4, local and peer ports at +8/+`0x0a`, and session IDs at
+`0x0c/+0x10`. Thus a CI-V controller address such as E0 does not choose a
physical transport or a UDP destination.

**[static]** LAN echo is unconditional for an assembled frame, independent of
**CI-V USB Echo Back**. Unsolicited frequency/mode reporting is handled separately
in serial TX (`0x201fac84` onward): `0x200feca8` reads **CI-V Transceive** at
**`0x203eaad7`**, and the LAN session must be active (`0x20530094 == 1`) with its
serial peer established. Network Control ON, invented-user login, stream request
and serial handshake provided those conditions in the checks. The helper also
suppresses Transceive in the special operating state tested by `0x2020e308`.
**[emulator]** With an active AP session, changing only `0x203eaad7` to 0 and
turning the emulated MAIN DIAL produced no broadcast during 1.1 guest seconds;
with it 1, another dial change produced `FE FE 00 A4 00 ... FD` over LAN. The
original setting (1) was restored. This setting-isolation experiment used the
debugger; the login/frequency/AP/scope acceptance checks use no RAM setting pokes.

### AP and station sessions

**[emulator]** `--ap` uses `wlan_trace.access_point()` (invented `TESTAP705` /
`notareal-pass2`), the same invented Network User1 `emu` / `testpass1`, Network
Control ON, a POWER cycle, then another synthetic station join. No bridge change
was necessary: its existing AP mapping worked. The following are individual-run
guest-clock measurements, not physical-radio timing guarantees.

| Observation | Station | Access Point | Evidence |
|---|---|---|---|
| Guest radio / translated client | `192.168.50.23` / `.50.100` | `192.168.59.1` / `.59.100` | **[emulator]** |
| Login | success, 8 ms | success, 7 ms | **[emulator]** |
| Read / set / read latency | 21 / 13 / 38 ms | 19 / 22 / 28 ms | **[emulator]** |
| Frequency and LCD | 14,100,000 → 14,285,000 Hz; digits changed | same | **[emulator]** |
| Stream negotiation | success, 3 ms | success, 7 ms | **[emulator]** |
| RX audio during login/exchange + 1.5 s | 158 datagrams | 158 datagrams | **[emulator]** |
| Audio framing | 1388/580-byte UDP fragments; payload 1364+556 bytes; pairs about 20 ms apart | same | **[emulator]** |
| Guest control / serial / audio ports | 50001 / 50002 / 50003 | same; success status still advertises 50002 / 50003 | **[emulator]** |
| Capabilities / connection info | 168 / 144 bytes | same contents after allowing for session IDs, tokens and sequence counters | **[emulator]** |

**[emulator]** Both capability records advertise one `IC-705`, `ICOM_VAUDIO`,
CI-V A4, audio codec masks **07/07**, rate masks **018b/018b**. Connection-info
byte 96 changes from 0 before the stream request to 1 afterwards in both modes;
neither record substitutes the AP IPv4 into an additional stream field. These
ordinary audio captures contained zeros at the default model input, so packet
receipt/format was verified, not real demodulation. **[static]** Ports added to
loopback binds by `--offset` are host-only; peer ports inside the packets remain
the client's actual ephemeral ports. **[emulator]** The station and AP runs used
offsets 3000 and 2000 to coexist; that is a test choice, not an AP difference.

### Scope data, audio formats and I/Q

**[emulator]** `--scope` sent `27 10 01` and `27 11 01` over LAN; both returned
FB. It enabled USB waveform output independently and collected both transports
during the same three guest seconds. It verifies complete sweeps rather than
just ACKs. Results:

| Transport | CI-V waveform framing | Measured output | Evidence |
|---|---|---|---|
| LAN serial | 497-byte raw frame in one 518-byte UDP datagram: ordinary 16-byte Icom header, `c1`, length `f1 01` LE, inner sequence BE, `FE FE E0 A4 27 00`, receiver 00, division 01/01, mode, two five-byte frequency fields, out-of-range byte, **475 one-byte levels**, FD | 91 complete sweeps, **30.47 sweeps/s** | **[emulator]** |
| USB CI-V | **11 BCD-numbered divisions** per sweep: first 22-byte frame contains metadata, nine 60-byte frames carry 50 levels each, final 35-byte frame carries 25; total **475 levels** | 12 complete sweeps, **4.14 sweeps/s**; 136 frames including partial boundary sweeps | **[emulator]** |

**[static]** LAN's whole-sweep producer copies 475 levels into **`0x20388986`**
at `0x2001ca90`, flags new data at `0x20388985`, and serial TX consumes it at
`0x201fa838`. `0x2001ca2c`/`0x2001c8b0` build its single-division `27 00` frame.
USB instead uses `0x2002a1b8`, called at `0x2002a4b8`, with division pacing
`0x16` or `0xf2` in the USB sender. **[emulator]** LAN was neither lower-resolution
nor slower than USB in this configuration. **[inferred]** The measured USB rate
is consistent with eleven divisions paced about 22 ms apart. This is not a
benchmark of other USB baud/output settings or sweep speeds. **[static]** The
LAN waveform flag is independent of the global CI-V Transceive switch; scope
display/production and per-transport `27 11` output enable are separate controls.

**[static]** Control task `0x201f8344` dispatches only requests `0100` through
`0105` (login, release, capabilities, stream, stop stream, renewal). Stream
handler **`0x201f78c4`** expects payload length `0x80` (144-byte UDP packet),
maps the existing serial/audio session, and decodes the following fields. There
is no additional I/Q stream selector in that handler or its control dispatch.
Offsets in this table include the 16-byte outer header.

| Field | Accepted / rejected behavior in 705E140 | Evidence |
|---|---|---|
| 112 RX / 113 TX enable | 0 disables, nonzero enables the audio direction. RX=2 also returns success; it remains an enable value, not stream type 2. | **[static]**; RX 0/1/2 **[emulator]** |
| 114 RX codec | 1 = mono mu-law, 2 = mono PCM8, 4 = mono PCM16; **8 = stereo PCM8, 16 = stereo PCM16, 32 = stereo mu-law also accepted**, despite advertised mask 07. 0/3/64/128 rejected with status **-4** when RX enabled. | **[static] [emulator]** |
| 115 TX codec | Enabled TX accepts 1/2/4; stereo 8/16/32 and other values fail. TX=1, codec 8 and codec 3 returned **-4**. | **[static]**; those rejections **[emulator]** |
| 116 RX / 120 TX rate, BE u32 | **8000, 12000, 16000, 24000, 48000** accepted. 11025/22050/32000/44100 are recognized internally but rejected for an enabled direction; 96000 also fails, status **-4**. A disabled direction bypasses its format-error rejection. The comparisons use only the low 16 bits, not the whole advertised u32. | **[static]**; RX list and enabled TX 44100 rejection **[emulator]** |
| 124 / 128 | Client serial/audio UDP port fields; they do not choose sample type. | **[static] [emulator]** |
| 132 | Requested buffering/latency value, stored in session +`0x6c`; check sends 300. | **[static] [emulator]** |
| 136–143 | Not used to select another stream in this handler. | **[static]** |

**[static]** Audio TX-to-client task **`0x201f62bc`** takes 960 stereo sample
frames from ring **`0x204e91f8`**, converts/resamples through **`0x201f61ac`**,
then sends audio fragments `81`/`80` on the audio connection `0x2052bf00`. Codec
stereo sets audio header bit `20`; it keeps the two SSIF5 sample slots, while the
mono path takes one slot. These codec choices do not connect the scope producer
or create a different RF sample producer. Internal rate IDs are 7/8/1/9/6 for
8/12/16/24/48 kHz respectively.

**[static]** There is nevertheless an **IF selection upstream of LAN audio**:
the firmware's WLAN AF/IF Output menu record at **`0x202f0258`** has AF/IF choices
and setting byte **`0x203eaac5`**. `0x200d3cd4` copies it to
**`0x203e1e5f`**; menu callback `0x200fd60c` requests signal-path settings to be
rebuilt. This is not an extra stream-request codec or a separate socket.
**[inferred]** Its intended signal is **12 kHz IF**, corroborated by the supplied
IC-705 Advanced Manual, section 11-2 (WLAN AF/IF Output), rather than a separately
negotiated complex I/Q stream. **[emulator]** The emulator supplies modeled AF
on SSIF5 and does not execute the SHARC; no actual IF or complex I/Q signal was
validated by these zero-input audio captures.

**Verdict — [static]:** the audited **705E140 ARM LAN server has scope amplitudes
inside CI-V and an AF/IF audio transport; no dedicated raw complex I/Q
negotiation, endpoint or producer was found**. Stereo audio acceptance alone
does not establish I/Q. **[emulator]** LAN `27 00` scope output is demonstrated;
an I/Q output is not. The statement concerns this server and build, not an
unexamined DSP program or all 25 firmware releases.

### The other sockets

| Socket | Handler and minimal local probe | Evidence |
|---|---|---|
| UDP 12302, sd 3 | This is the SimpleLink host driver's **select wake-up socket**: `0x20257f18` creates/binds it using sockaddr `0x2033daf0`; `0x2025816c`–`0x2025824c` sends four-byte wake-ups to break a pending select. Receive-engine special handling is at `0x202537d0`–`0x202538a0`. Injected four zero bytes were read (RECVFROM length 4), followed by another receive; no reply. | **[static] [emulator]** |
| TCP 60000, sd 4 | Accept task **`0x201f3ff0`**, accept call `0x201f4120`, posts the accepted descriptor to the worker path (`0x201f3698`, receive wrapper `0x201f3cd8` → `0x20257800`). Local connect succeeded; one byte 00 was consumed on accepted sd 6; firmware requested the other seven header bytes, then saw EOF on client close. No reply. Application protocol not established by this probe. | **[static] [emulator]** |
| UDP 137, sd 5 | NetBIOS name-service task **`0x201f2f2c`** reads up to 50 bytes; parser **`0x201f2d98`** validates a name question of type **0020**, and `0x201f2e3c` decodes its name. Matching-name reply builder **`0x201f2e80`**, SENDTO at `0x201f3118`, constructs a 62-byte response with local IPv4. One-byte 00 and a 50-byte wildcard NBSTAT question (type **0021**) produced no reply; the latter is rejected by that type check. A matching 0020 reply was not exercised. | **[static] [emulator]** |

### Re-running and validation

**[emulator]** These completed with exit **0**, using the locally built QEMU:

```
PY=python3
$PY machines/ic705/tools/wlan_bridge_check.py --offset 3000 --out private/out/lan-trace/station
$PY machines/ic705/tools/wlan_bridge_check.py --ap --offset 2000 --out private/out/lan-trace/ap
$PY machines/ic705/tools/wlan_bridge_check.py --scope --out private/out/lan-trace/scope
PATH=.venv/bin:$PATH machines/ic705/tools/regress_boot.sh
```

**[emulator]** The AP run additionally loaded the private observation plugin and
ran the setting/format/socket probes after its acceptance check. Station mode
retains its original menu/session behavior. The boot regression's bridge-off
screen hash remained **`93441cb9dc7940d545ce79f1ccaf7c9aa2cf094cbd53becb1840a6d86f44dd1d`**.
**[static]** The client now retains complete wrapped CI-V frames, matches addressed
answers by command/subcommand, and exposes `request_stream`/`stop_stream` for
format probes. `--ap` and `--scope` are independent, combinable options; output
inside the checkout is restricted to ignored `private/` storage. No shared
hardware source changed.
