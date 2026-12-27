# IC-9700 main firmware: CI-V (study 04-civ)

Image: E1.50 main (`out/main.bin`, base 0x20005000, ARM), with SQ6EMM v14 (`out_v14/main.bin`) and the
31 official builds for comparison. Addresses are E1.50 unless marked. Tags: **[C]** confirmed by reading
code (or by the emulator where stated), **[I]** inferred, **[U]** unknown. The machine-readable list of every
function and variable named here is `private/ic9700/re/04-civ.json` (497 functions, 380 data
items, including every `1A 05` item's variable).

Builds on: bring-up gate 26 (ports, mailboxes, busy lines) and 27 (LAN), fwdiff-b's `civ_handlers.json`
(table across versions), the CI-V agent's emulator claims in `results.md`, and SQ6EMM's
`UNDOCUMENTED_CIV.md` (two of its IC-9700 claims are corrected below).

## 1. Overview

CI-V is handled by one command interpreter in the main loop, fed by four transports. Each transport has its own
**mailbox** (one received frame in, one reply out, plus per-port transceive state). The radio's command code
never talks to a UART directly.

| Source id | Port | Hardware | Receive path | Mailbox |
|---|---|---|---|---|
| 0 | [REMOTE] jack (single-wire bus) | SCIF2 0xE8008000 | `civ_remote_rx_byte` 0x2001ec80 | 0x204170b0 |
| 1 | LAN (serial UDP stream, port 50002) | ETHER | task `lan_civ_rx_task` 0x20202738 | 0x20417788 (larger: scope queues) |
| 2 | [DATA] jack, when DATA Function = CI-V | SCIF5 0xE8009800 | `civ_data_rx_byte` 0x2001dcf8 | 0x20417540 |
| 3 | USB (A) virtual COM | SCIF0 0xE8007000 | `civ_usb_rx_byte` 0x20020544 | 0x204172f8 |

[C] for the mapping. Gate 26 said SCIF5 feeds no mailbox; that holds only while DATA Function is not CI-V. The
SCIF5 driver writes mailbox 2, and the transceive notifier serves port 2 only when `civ_data_function()`
returns 4 (CI-V) [C]. (Verifier) `civ_data_function` returns settings+0xa5, except that it returns 5
when either band has a nonzero DV gateway mode and 0x2021b610() is 0; so [DATA] CI-V transceive also stops
in gateway mode [C].

Main-loop order (`0x200b8c74`, the main task) [C]:

```
... 0x2000f344 civ_ovf_latch_poll
    0x2000ed80 civ_dv_status_change_poll      (marks 20 02 output pending)
    0x2000f2d4 civ_poll_misc
    0x2000fcc4 civ_poll_mailboxes  -> civ_dispatch 0x2000fa58 -> handler
    0x20010b00 civ_transceive_engine          (builds pending broadcast frames)
    0x2001fbb4 civ_remote_poll  -> civ_remote_tx_select 0x2001f4d4
    0x20021a90 civ_usb_poll     -> civ_usb_poll_port(0) 0x20021894 -> 0x20020f20
    0x2001e7dc civ_data_poll    -> 0x2001e0e0
    0x2000fe60 civ_remote_tc_flags_update
```

The LAN side runs as two RTX tasks (`lan_civ_rx_task`, `lan_civ_tx_task` 0x20202ab4) that write and read
mailbox 1 with interrupts masked [C].

## 2. Call graph of the main paths

```
UART byte (SCIF2 RXI, GIC 0xe5-0xe7)
  civ_remote_rx_isr 0x2001efa4 -> civ_remote_rxi_read 0x2001eee0 -> civ_remote_rx_dispatch 0x2001ee94
     ├─ while sending: civ_remote_echo_check 0x2001eba0   (compare echo, collision retry)
     └─ else:          civ_remote_rx_byte   0x2001ec80   (FE sync, address filter, FD -> mailbox 0 ready)

main loop
  civ_poll_mailboxes 0x2000fcc4
     memcpy(mailbox+1 -> 0x20417d92, 0x80); civ_ctx.len = mailbox[0x81]; civ_ctx.src = id
     civ_dispatch 0x2000fa58
        ├─ gates: power_state, radio_flags byte0 bit4, cmd >= 0xF0 (silent), cmd >= 0x29 (FA)
        ├─ civ_cmd_table[cmd] -> base, sublen, sublist ; match sub
        ├─ dv_gw_mode(gw_band) == 1 (Access Point)  -> FA
        ├─ flags gate (adjust mode / normal / standby)
        ├─ civ_is_1a_e6 -> civ_svc_mem_window 0x2000f888
        ├─ read form (slot.read && datalen == flags.rdlen) -> civ_exec_read 0x2000f844
        │      slot.pre() ; civ_build_read_reply 0x2000f7fc -> slot.read(out) ; FD ; reply ready
        └─ set form (slot.set && min <= datalen <= max) -> civ_exec_set 0x2000f740
               civ_set_busy_check ; 0x2006e528 ; r = slot.set(datalen)
               r==0: civ_reply_ok (refresh + FB) [+ 0x2003c59c if flag b6]
               r==1: civ_reply_ng_refresh ; else civ_reply_ng
     copy 0x20417e12 -> mailbox+0x82, length -> mailbox+0x102, mailbox[0] = 0

  civ_remote_poll 0x2001fbb4
     reply pending -> copy to 0x20418217 with FE FE
     wait P3_0 (CBSY) idle + back-off (civ_remote_backoff 0x2001fb14)
     civ_remote_tx_select 0x2001f4d4 -> civ_remote_put_byte 0x2001ff1c (one byte, next on its echo)

value change elsewhere (VFO, mode, DV RX, TX)
  civ_notify_freq_changed 0x2000eb00 / civ_notify_mode_changed 0x2000ebd4 / civ_dv_status_change_poll ...
     -> per-port pending flags -> civ_transceive_engine 0x20010b00 -> civ_build_tc_* -> slot buffers
     -> each port's tx selector sends them when idle
```

## 3. Framing and acceptance

**Receive (all four transports; [C] for REMOTE, USB and LAN code).**
- `FE` (any number) resets the assembler to "after preamble". The emulator note that 0-119 FEs all wake the
  radio follows: the code only needs one.
- The next byte is the destination. It is accepted if it equals the CI-V Address (settings+0x9c, default 0xA2) or
  if it is `00` and `civ_accept_broadcast()` is true. That function returns the CI-V Transceive setting (+0x9d),
  and 0 while the DV gateway band (`gw_band`, 0x204114a0+5; see section 13) is in Access Point mode. Anything
  else drops the frame silently.
- Bytes are stored from the sender address on: `[from][cmd][sub][data...]`, at most 0x80. Past that the state
  becomes 0x82 (overflow) until FD.
- `FD` with fewer than 4 counted bytes is dropped. Otherwise the frame is copied to the mailbox:
  `mailbox[0x81]` = count (stored + 2) and `mailbox[0]` = 1.
- `FC` (jam) seen on [REMOTE] while this radio is transmitting aborts the transmission and sets "retransmit".
  If the frame that was cut off was a transceive message (cmd 00, 01, 20 00-04, 22 01, 24 00), its pending
  flag is set again so it will be resent [C, 0x2001ed2c-0x2001ee08]. *Verifier:* the FC branch itself
  (0x2001ecf8) only clears 0x2041007c, sets 0x2041007d and resets the assembler; the re-arm runs later, in the
  **FD** branch, when the next complete frame (>= 4 bytes) is received and 0x2041007d and 0x20410077 are both
  set. The class is read from the cmd/sub bytes of the [REMOTE] TX buffer 0x20418217 [C]. A [DATA] receiver
  that sees FC just resets its assembler (0x2001dda0) [C].

**Dispatch** (`civ_dispatch`, [C]):
1. If power state (0x2041039a) is not 4, 0x200e8f80/0x200e9fc4 refresh the selected band's state.
2. `cmd >= 0xF0`: ignored with no reply. If radio_flags byte0 (0x2047f031) bit4 is set: FA to everything [U: meaning].
3. `cmd >= 0x29`, or no table entry (`base == 0`: 0x12, 0x1D): FA.
4. Sub-command match. `datalen` = frame length - 4 = bytes after cmd. For a command with a sub list, each
   entry is compared over `sublen` bytes and a match subtracts `sublen`. If nothing matches and the list
   starts with `FE`, the bare-command slot (`07`, `0E`, `0F`, `17`) is used and the byte stays as data.
5. FA if the DV gateway band's mode is 1 (Access Point), whatever the command (00/01 still get no reply, see
   below). *Verifier:* the band tested is 0x204114a0+5, which the gateway-mode setter 0x2021b834 and
   0x2021de30 write with the band that holds a nonzero gateway mode; it is not the TX band [C].
6. Flags gate: in adjust mode (0x2041061b == 1) only flag-bit1 slots are allowed. In normal state (0) only
   flag-bit0 slots. (Verifier: any other value of 0x2041061b skips both bit tests; the only writers seen store
   0, 1 or 4 [C 0x2006a154/0x2006a180].) In power states 1 and 4 (standby) only flag-bit4 slots: `18 00` and `18 01`. The emulator
   result "standby answers FA except 18 01" is this gate [C, and emulator gate 26].
7. `1A E6` goes to the service window (section 8). This happens after the table match and the flags gate (the
   E6 slot exists, flags 0x2, null handlers) and before the read/set choice, so it needs adjust mode [C].
8. Read form if the slot has a read handler and `datalen == flags[7:8]`. Otherwise set form if the slot has a
   set handler and `flags[9:13] <= datalen <= flags[14:20]`. Otherwise FA.

**Handler-table flags word** (`civ_handler_table`, 16 bytes per slot: flags, set, read, precheck) [C]:

| Bits | Meaning |
|---|---|
| 0 | allowed in normal state |
| 1 | allowed in adjust (service) mode |
| 4 | allowed in standby (power state 1 or 4) |
| 5 | busy-block: refused while the current screen is CI-V-locked (`civ_set_busy_check`) |
| 6 | after a successful set, call 0x2003c59c (settings save); also refused on screens whose attribute has bit2. Set only on `18 00`, `1A D0`, `1A E0`, `1A E1` [C bits; I: "save"] |
| 7-8 | exact data length for the read form (0-3) |
| 9-13 | minimum data length of the set form |
| 14-20 | maximum data length of the set form |

**Replies** [C]:
- Read: `FE FE <sender> <own address> <cmd> [<sub byte>] <data> FD`. For two-byte subs (`20`, `24`) only the
  first sub byte is copied by the generic code; the read handler appends the rest. The "to" address is the
  frame's sender, "from" is settings+0x9c.
- Set: `FB` on success, `FA` on failure. **No reply at all for commands 00 and 01** (`civ_reply_ng` /
  `civ_reply_ok` both return early when `cmd <= 1`).
- A set handler returns 0 (FB plus panel refresh `civ_after_set_refresh`), 1 (FA but refresh anyway) or 2 (FA).

**Mailbox priority**: REMOTE (0), USB (3), LAN (1), DATA (2), one frame per main-loop pass [C].

## 4. Port drivers

### [REMOTE] (SCIF2), single-wire bus with echo, collision and back-off [C unless noted]
- Init `civ_remote_scif2_init` 0x2001f1e0 (SCR 0x78 / BRR from CI-V Baud Rate +0x9b: 4800/9600/19200/Auto).
  The re-init on a settings change is `civ_remote_reinit` 0x2001f3ac (callback `cb_civ_baud_changed` 0x200e462c).
- Transmit one byte at a time (`civ_remote_put_byte`: writes FTDR and keeps the byte at 0x20410075). The next
  byte goes only when its echo comes back (`civ_remote_echo_check`).
- An echo that differs is a collision: up to 5 retries (counter 0x2041006f), then the frame is dropped. The
  radio's own `FC` jam goes out through the same path (0x2001ec4c).
- Before starting a frame, `civ_remote_poll` requires P3_0 (CBSY, read through PPR3 0xFCFE320C bit0) idle and a
  back-off counter (0x204aeeb4+0x18 against civ_remote_drv+2) to have elapsed. *Verifier:* the reload in
  `civ_remote_backoff` is 5 only when 0x2041007e is set; otherwise it is 9 + (3 x low byte of 0xFCFF0210 >> 6),
  i.e. a pseudo-random 9-20 taken from an MTU2 counter (TCNT_3 [I]). `civ_remote_poll` also sets 5 when a
  transceive class is pending (0x2001fd68) [C]. IRQ2 /
  0xFCFEF804 are the busy-edge sense. Gate 26 found the same pins from the emulator side.
- Send priority (`civ_remote_tx_select`): pending FC jam, retransmission, reply, then the transceive slots: 22 01
  fast data, 20 03 position, 20 04 object, 20 00 calls, 20 01 message, 20 02 status, 24 TX status, 01 mode,
  00 frequency. While `dv_gw_mode(gw_band) == 1` (Access Point) the DV outputs are cleared rather than sent.

### USB (A) (SCIF0) [C for the parts read]
- Init `civ_usb_scif0_init` 0x2001ff60 with the link flag (CI-V USB Port +0x9f). Baud: `civ_usb_apply_baud`
  0x20020b84 uses +0xa0 (0-5 = 4800-115200, 6 = Auto). The detected or selected index lives at mailbox3+0x247
  (0x2041753f; 5 = 115200).
- Receive `civ_usb_rx_byte(idx, byte, err)`: the same acceptance rules. With CI-V USB Echo Back (+0xa1) ON,
  every received byte also goes into an 80-byte echo ring (+0x10d) that the transmitter sends back, so echo is
  done in software. There is no busy wire; P4_8 (UDBSY) gates transmission (gate 26).
- `27 11` (scope output) is accepted on USB only when the baud index is 5 (115200). This is the guide's note *8.

### [DATA] (SCIF5) [C for init and mailbox, I for the rest]
- Active only when DATA Function (+0xa5) = CI-V (value 4). Baud +0xa2 (4800/9600/19200, default 9600) and echo
  +0xa3 (`civ_data_scif5_init` 0x2001db68, callback `cb_civ_data_baud_changed` 0x200e466c).

### LAN (serial stream, UDP 50002) [C]
- `lan_civ_rx_task` reads the serial-port session (socket object 0x205b8090). It takes packets whose payload
  byte at +0x10 has bit0 set (the 0xC1 data marker, length at +0x11/+0x12, at most 0x557, clamped to 0x100) and
  assembles FE..FD.
- **Each frame is echoed back to the client** as a new 0xC1 packet (sequence counter 0x20411314) before it is
  filtered. Then come the address check, the copy to mailbox 1 (at most 0x80 bytes) and the ready flag. This is
  why LAN clients see their own commands.
- `lan_civ_tx_task` sends the reply, the two LAN scope queues (mailbox1+0x252 + n*0x1db, enabled by `27 11` from
  the LAN) and the LAN copies of the transceive slots (mailbox1+0x11a-0x125).
- `1A D7` ("MAC Write" password) is refused when the source is LAN.

## 5. Address, baud and transceive settings (SET > Connectors > CI-V)

Settings block `settings` = 0x204811ab (the SET-menu image). The menu descriptor gives default and range [C]:

| Offset | Address | Item | Default / range | 1A 05 item |
|---|---|---|---|---|
| +0x9b | 0x20481246 | CI-V Baud Rate ([REMOTE]) | Auto (3); 4800/9600/19200/Auto | **none** (not settable over CI-V) |
| +0x9c | 0x20481247 | CI-V Address | 0xA2; 0x02-0xDF | **none** |
| +0x9d | 0x20481248 | CI-V Transceive | ON | 0127 |
| +0x9e | 0x20481249 | USB/LAN -> [REMOTE] Transceive Address | 0x00; 0x00-0xDF | 0128 |
| +0x9f | 0x2048124a | CI-V USB Port | Unlink from [REMOTE] (1) | 0129 (**read-only over CI-V**: set refused for descriptor 0x81) |
| +0xa0 | 0x2048124b | CI-V USB Baud Rate | Auto (6); 4800-115200/Auto | **none** |
| +0xa1 | 0x2048124c | CI-V USB Echo Back | OFF | 0130 |
| +0xa2 | 0x2048124d | CI-V DATA Baud Rate | 9600 (1) | **none** |
| +0xa3 | 0x2048124e | CI-V DATA Echo Back | OFF | 0131 |
| +0xa4 | 0x2048124f | USB (B) Function | OFF | 0132 |
| +0xa5 | 0x20481250 | DATA Function | 3 | 0133 |

`19 00` (transceiver ID) returns the constant byte 0xA2 at 0x202fb40c, not the CI-V Address setting [C].
(Verifier) 0x202fb40c is the *default* field (+8) of menu descriptor 0x7e (CI-V Address), which is also what
the settings-default code at 0x2006b8e8 copies into +0x9c. So `19 00` returns the factory-default address.

## 6. Transceive broadcasts: what triggers them

**Per-port output classes** (mailbox fields) [C]:

| Enable | Pending | Frame | Turned on by | Builder | Trigger |
|---|---|---|---|---|---|
| (always, if CI-V Transceive) | +0x10b | `00 <freq 5 BCD>` | - | `civ_build_tc_freq` 0x20010068 | `civ_notify_freq_changed` 0x2000eb00 (callers in VFO/mode code 0x20074d64, 0x200ce268, 0x200e8f64 ...) |
| (always) | +0x10a | `01 <mode> <filter>` | - | `civ_build_tc_mode` 0x20010160 | `civ_notify_mode_changed` 0x2000ebd4 |
| +0x109 | +0x10c | `24 00 01 <tx 00/01>` | `24 00 00 01` | `civ_build_tc_tx_status` 0x2001028c | TX state (0x204105fa bit7) changes, `civ_set_all_tx_status_pending` [I] |
| +0x103 | +0x10d | `20 00 01 <calls>` | `20 00 00 01` | 0x20010a6c | DV RX header, 0x2000ef3c [I] |
| +0x104 | +0x10e | `20 01 01 <message>` | `20 01 00 01` | 0x200108d4 | DV RX message [I] |
| +0x105 | +0x10f | `20 02 01 <status>` | `20 02 00 01` | 0x2000ff78 | `civ_dv_status_change_poll` 0x2000ed80: DV status byte (0x2021b18c) differs from the last one sent |
| +0x106 | +0x110/+0x112 | `20 03 01 <position>` | `20 03 00 01` | 0x200106b4 | D-PRS RX, 0x2000eca8/0x2000ed14 [I] |
| +0x107 | +0x111/+0x113 | `20 04 01 <object>` | `20 04 00 01` | 0x20010620 | D-PRS object/item RX [I] |
| +0x108 | +0x114-0x11a | `22 01 01 <data>` | `22 01 00 01` | 0x200103ac | DV fast data RX, queue 0x20417f86, 0x2000f1f4-0x2000f248 [I] |

The `xx 00` "output ON" commands store the enable in **the port they came in on**, plus the sender's address in
`civ_ctx+0x11+src` (0x20410065[src]). The output frames go to that address. They are per port and are not
saved [C, `20 00 00` set 0x20017dc8].

**Frequency and mode (00/01) rules** (`civ_notify_freq_changed`) [C]:
- Only changes on the **selected** band are broadcast.
- Nothing is sent while 0x20410059 bit7 (suppress) or 0x2047f031 bit4 is set.
- If the change came from a CI-V command on USB, LAN or DATA (civ_ctx.src 1-3), the [REMOTE] copy is addressed
  to "USB/LAN -> REMOTE Transceive Address" (+0x9e): bit 0x10 (freq) or 0x08 (mode) in 0x20410058. Otherwise
  (panel, or a [REMOTE] command) it goes to 00: bit 0x80 or 0x20. The USB, LAN and DATA copies always go to 00.
- USB gets transceive only when CI-V USB Port = Unlink (+0x9f != 0). LAN always does. DATA does when DATA
  Function = CI-V.
- The frequency is always sent as 5 BCD bytes (force flag 1), LSB first, from 0x2041063c[selected band].
- The port that sent the command does **not** get the broadcast of its own change (verifier): after the set
  handler returns, `civ_reply_ok` (result 0) and `civ_reply_ng_refresh` (result 1) clear the source port's
  00/01 pending flags (+0x10a/+0x10b; for REMOTE also the 0x20410058 bits, for LAN also +0x118/+0x119) before
  the `cmd <= 1` no-reply test, so this happens for 00/01 too [C 0x2000f4e8-0x2000f578, 0x2000f604-0x2000f690].
  That the notifier runs synchronously inside the set handler is [I]. A plain FA (result 2) does not clear them.

## 7. Command table (E1.50, 192 slots)

`civ_cmd_table` 0x202e8e4c (41 x 8 bytes: first handler index, sub length, sub-list pointer) and
`civ_handler_table` 0x202e8f94 [C]. Commands 12 and 1D have no entry, so they get FA (v14 adds 1D). Flag
letters: N normal, A adjust mode, S standby, B busy-block, P save-after. "Read len" is the data length that
selects the read form, and "Set len" is the accepted data length. Prechecks: `ok` 0x20018f14, `not-Terminal`
0x20018f1c (FA if the selected band is in DV Terminal mode), `not-sat` 0x20018f48, `not-blank` 0x20018f58 (FA
if the per-band blank-memory flag is set [I]), `a53` 0x20018f88 (per-band flag 0x20482a53 [U]).

The set and read handler names in the JSON are `civ_set_<name>` and `civ_read_<name>`. Every handler was run
through an access tracker (globals read and written, callees, frame offsets). Section 9 covers the ones read
by hand in detail. A tag of [C] on a row means the slot and handler addresses are confirmed. Meanings come from
the CI-V guide (A7508-3EX-4) except where the notes say otherwise.

| Cmd | Sub | Flags | Read len | Set len | Set handler | Read handler | Precheck | Name / meaning |
|---|---|---|---|---|---|---|---|---|
| 00 |  | N (0x14201) | - | 1-5 | 0x200124f8 | - | - | `freq_transceive`: Receive a frequency (transceive form, no reply); same path as 05 but upper BCD digits default to 0 |
| 01 |  | N (0x8201) | - | 1-2 | 0x20012938 | - | - | `mode_transceive`: Receive a mode (transceive form, no reply); same path as 06 |
| 02 |  | N (0x1) | 0 | - | - | 0x2001a10c | not-Terminal | `band_edge`: Read band edges of the current band: lower-BCD5, 2D, upper-BCD5 |
| 03 |  | N (0x1) | 0 | - | - | 0x2001a204 | not-Terminal | `freq`: Read operating frequency of the selected band (5 BCD, LSB first); FF if blank memory |
| 04 |  | N (0x1) | 0 | - | - | 0x2001a244 | ok | `mode`: Read mode + filter of the selected band; FF if blank memory |
| 05 |  | N (0x14201) | - | 1-5 | 0x20012514 | - | - | `freq`: Set operating frequency (1-5 BCD bytes; short forms keep upper digits unless blank-mem flag) |
| 06 |  | N (0x8201) | - | 1-2 | 0x20012950 | - | - | `mode`: Set mode (+optional filter; no filter byte => FIL2 default via 0x2006f9b4) |
| 07 | (bare) | N (0x1) | - | 0-0 | 0x20012af4 | - | - | `vfo_mode`: Select VFO mode (restores last A/B of the band) |
| 07 | 00 | N (0x1) | - | 0-0 | 0x20012b34 | - | - | `vfo_a`: Select VFO A (satellite: selects VFO mode) |
| 07 | 01 | N (0x1) | - | 0-0 | 0x20012b48 | - | - | `vfo_b`: Select VFO B (FA in satellite mode) |
| 07 | A0 | N (0x1) | - | 0-0 | 0x20012b5c | - | - | `vfo_equalize`: Equalize VFO A=B |
| 07 | B0 | N (0x1) | - | 0-0 | 0x20012c14 | - | - | `main_sub_exchange`: Exchange MAIN and SUB bands |
| 07 | D0 | N (0x1) | - | 0-0 | 0x20012d50 | - | - | `select_main`: Select MAIN band |
| 07 | D1 | N (0x1) | - | 0-0 | 0x20012d58 | - | - | `select_sub`: Select SUB band |
| 07 | D2 | N (0x4201) | 0 | 1-1 | 0x20012d60 | 0x2001a294 | ok | `band_select`: Send/read MAIN/SUB selection (0x2047f032 bit3) |
| 08 |  | N (0x8001) | - | 0-2 | 0x20012d80 | - | - | `memory_mode`: Select memory mode / memory channel 0001-0107 |
| 09 |  | N (0x1) | - | 0-0 | 0x20013148 | - | - | `memory_write`: Memory write (VFO -> current M-CH) |
| 0A |  | N (0x1) | - | 0-0 | 0x20013208 | - | - | `memory_to_vfo`: Memory copy to VFO |
| 0B |  | N (0x1) | - | 0-0 | 0x200132a0 | - | - | `memory_clear`: Memory clear |
| 0C |  | N (0x1) | 0 | - | - | 0x2001a2a8 | not-sat | `offset`: Read duplex offset (3 BCD); refused in satellite mode |
| 0D |  | N (0xc201) | - | 1-3 | 0x20013340 | - | - | `offset`: Set duplex offset (1-3 BCD) |
| 0E | (bare) | N (0x4201) | - | 1-1 | 0x20013614 | - | - | `scan_dfspan`: Bare 0E: data byte A1-A7 = dF scan span |
| 0E | 00 | N (0x1) | - | 0-0 | 0x2001348c | - | - | `scan_cancel`: Cancel scan |
| 0E | 01 | NB (0x21) | - | 0-0 | 0x200135ac | - | - | `scan_prog_mem`: Start programmed/memory scan |
| 0E | 02 | NB (0x21) | - | 0-0 | 0x200135dc | - | - | `scan_prog`: Start programmed scan |
| 0E | 03 | NB (0x21) | - | 0-0 | 0x200135e4 | - | - | `scan_df`: Start dF scan |
| 0E | 12 | NB (0x21) | - | 0-0 | 0x200135ec | - | - | `scan_fine_prog`: Start fine programmed scan |
| 0E | 13 | NB (0x21) | - | 0-0 | 0x200135f4 | - | - | `scan_fine_df`: Start fine dF scan |
| 0E | 22 | NB (0x21) | - | 0-0 | 0x200135fc | - | - | `scan_memory`: Start memory scan |
| 0E | 23 | NB (0x21) | - | 0-0 | 0x20013604 | - | - | `scan_select_mem`: Start select-memory scan |
| 0E | 24 | NB (0x21) | - | 0-0 | 0x2001360c | - | - | `scan_mode_select`: Start mode-select scan |
| 0E | B0 | N (0x1) | - | 0-0 | 0x200136f4 | - | - | `scan_sel_clear`: Clear SELECT channel setting |
| 0E | B1 | N (0x4001) | - | 0-1 | 0x200136fc | - | - | `scan_sel_set`: Set channel as SELECT (00=remembered/1, 01-03); value kept in 0x2041005b |
| 0E | B2 | N (0x4201) | - | 1-1 | 0x20013740 | - | - | `scan_sel_mem_scan`: Select-memory-scan channel group 00-03 |
| 0E | D0 | N (0x1) | - | 0-0 | 0x200137f4 | - | - | `scan_resume_off`: Scan resume OFF |
| 0E | D3 | N (0x1) | - | 0-0 | 0x200137fc | - | - | `scan_resume_on`: Scan resume ON |
| 0F | (bare) | N (0x1) | 0 | - | - | 0x2001a2f8 | not-blank | `split_dup`: Read split/duplex state (00/01/11/12/13); 00 in satellite |
| 0F | 00 | N (0x1) | - | 0-0 | 0x20013804 | - | - | `split_off`: Split OFF |
| 0F | 01 | N (0x1) | - | 0-0 | 0x20013804 | - | - | `split_on`: Split ON |
| 0F | 10 | N (0x1) | - | 0-0 | 0x20013a58 | - | - | `simplex`: Simplex |
| 0F | 11 | N (0x1) | - | 0-0 | 0x20013a60 | - | - | `dup_minus`: DUP- |
| 0F | 12 | N (0x1) | - | 0-0 | 0x20013a68 | - | - | `dup_plus`: DUP+ |
| 0F | 13 | N (0x1) | - | 0-0 | 0x20013a70 | - | - | `dd_rps`: DD repeater simplex (RPS) |
| 10 |  | N (0x4201) | 0 | 1-1 | 0x20013a78 | 0x2001a3fc | a53 | `tuning_step`: Send/read tuning step 00-11 |
| 11 |  | N (0x4201) | 0 | 1-1 | 0x20013bdc | 0x2001a468 | 0x20018fa4 | `attenuator`: Send/read attenuator 00/10 |
| 13 | 00 | N (0x1) | - | 0-0 | 0x20013b1c | - | - | `speech_all`: Voice synthesizer: all (S, freq, mode) |
| 13 | 01 | N (0x1) | - | 0-0 | 0x20013b1c | - | - | `speech_freq`: Voice synthesizer: frequency + S |
| 13 | 02 | N (0x1) | - | 0-0 | 0x20013b94 | - | - | `speech_mode`: Voice synthesizer: mode |
| 14 | 01 | N (0x8201) | 0 | 1-2 | 0x20013cec | 0x2001a494 | ok | `af_level`: AF level 0000-0255 (0x2041061c[band]) |
| 14 | 02 | N (0x8201) | 0 | 1-2 | 0x20013d2c | 0x2001a4ac | ok | `rf_gain`: RF gain (0x2041061e[band]) |
| 14 | 03 | N (0x8201) | 0 | 1-2 | 0x20013d5c | 0x2001a4c4 | ok | `sql_level`: Squelch level (0x20410620[band]) |
| 14 | 06 | N (0x8201) | 0 | 1-2 | 0x20013e08 | 0x2001a4dc | ok | `nr_level`: NR level (MAIN/SUB setter by band bit) |
| 14 | 07 | N (0x8201) | 0 | 1-2 | 0x20014084 | 0x2001a694 | 0x2001908c | `pbt_inner`: TWIN PBT inner (PBT1) |
| 14 | 08 | N (0x8201) | 0 | 1-2 | 0x2001408c | 0x2001a69c | 0x20019094 | `pbt_outer`: TWIN PBT outer (PBT2) |
| 14 | 09 | N (0x8201) | 0 | 1-2 | 0x20013e2c | 0x2001a510 | ok | `cw_pitch`: CW pitch 300-900 Hz in 5 Hz steps |
| 14 | 0A | N (0x8201) | 0 | 1-2 | 0x20013e38 | 0x2001a54c | not-Terminal | `rf_power`: RF power (per TX band); refused in Terminal mode |
| 14 | 0B | N (0x8201) | 0 | 1-2 | 0x20013e44 | 0x2001a584 | ok | `mic_gain`: MIC gain |
| 14 | 0C | N (0x8201) | 0 | 1-2 | 0x20013e50 | 0x2001a590 | ok | `key_speed`: Keying speed 6-48 WPM |
| 14 | 0D | N (0x8201) | 0 | 1-2 | 0x20013e5c | 0x2001a59c | not-Terminal | `notch_pos`: Manual notch position; refused in Terminal mode |
| 14 | 0E | N (0x8201) | 0 | 1-2 | 0x20013e80 | 0x2001a5d0 | ok | `comp_level`: COMP level 0-10 |
| 14 | 0F | N (0x8201) | 0 | 1-2 | 0x20013e8c | 0x2001a5fc | ok | `bkin_delay`: Break-in delay 2.0-13.0 d |
| 14 | 12 | N (0x8201) | 0 | 1-2 | 0x20013e98 | 0x2001a6a4 | not-Terminal | `nb_level`: NB level; refused in Terminal mode |
| 14 | 15 | N (0x8201) | 0 | 1-2 | 0x20013ebc | 0x2001a6c8 | ok | `moni_level`: Monitor level |
| 14 | 16 | N (0x8201) | 0 | 1-2 | 0x20013ec8 | 0x2001a6d4 | ok | `vox_gain`: VOX gain |
| 14 | 17 | N (0x8201) | 0 | 1-2 | 0x20013ed4 | 0x2001a6e0 | ok | `antivox_gain`: Anti-VOX gain |
| 14 | 19 | N (0x8201) | 0 | 1-2 | 0x20013f4c | 0x2001a6ec | ok | `lcd_backlight`: LCD backlight (writes menu descriptor 0xab) |
| 15 | 01 | N (0x1) | 0 | - | - | 0x2001a6f8 | ok | `sql_status`: Read noise/S-meter squelch open (0x20410605[band]) |
| 15 | 02 | N (0x1) | 0 | - | - | 0x2001a750 | ok | `s_meter`: Read S-meter level |
| 15 | 05 | N (0x1) | 0 | - | - | 0x2001a758 | ok | `tone_sql_status`: Read tone/various squelch status (0x20410607[band]) |
| 15 | 07 | N (0x1) | 0 | - | - | 0x2001a774 | ok | `ovf_status`: Read OVF indicator (0x20410622[band]) |
| 15 | 11 | N (0x1) | 0 | - | - | 0x2001a7b8 | ok | `po_meter`: Read PO meter |
| 15 | 12 | N (0x1) | 0 | - | - | 0x2001a7c0 | ok | `swr_meter`: Read SWR meter |
| 15 | 13 | N (0x1) | 0 | - | - | 0x2001a7c8 | ok | `alc_meter`: Read ALC meter |
| 15 | 14 | N (0x1) | 0 | - | - | 0x2001a7d0 | ok | `comp_meter`: Read COMP meter |
| 15 | 15 | N (0x1) | 0 | - | - | 0x2001a7d8 | ok | `vd_meter`: Read Vd meter |
| 15 | 16 | N (0x1) | 0 | - | - | 0x2001a7e0 | ok | `id_meter`: Read Id meter |
| 16 | 02 | N (0x4201) | 0 | 1-1 | 0x20014094 | 0x2001a7e8 | 0x2001909c | `preamp`: Preamp / external preamp 00-03 |
| 16 | 12 | N (0x4201) | 0 | 1-1 | 0x20014210 | 0x2001a830 | 0x200190dc | `agc`: AGC 01-03 (FAST/MID/SLOW) |
| 16 | 22 | N (0x4201) | 0 | 1-1 | 0x200142d0 | 0x2001a850 | not-Terminal | `nb`: Noise blanker ON/OFF |
| 16 | 40 | N (0x4201) | 0 | 1-1 | 0x200142dc | 0x2001a874 | ok | `nr`: Noise reduction ON/OFF |
| 16 | 41 | N (0x4201) | 0 | 1-1 | 0x20014450 | 0x2001a898 | not-Terminal | `auto_notch`: Auto notch ON/OFF |
| 16 | 42 | N (0x4201) | 0 | 1-1 | 0x20014590 | 0x2001a8d0 | not-blank | `rpt_tone`: Repeater tone ON/OFF |
| 16 | 43 | N (0x4201) | 0 | 1-1 | 0x200145a0 | 0x2001a8f0 | not-blank | `tsql`: Tone squelch ON/OFF |
| 16 | 44 | N (0x4201) | 0 | 1-1 | 0x20014314 | 0x2001a918 | ok | `comp`: Speech compressor ON/OFF |
| 16 | 45 | N (0x4201) | 0 | 1-1 | 0x2001431c | 0x2001a928 | ok | `monitor`: Monitor ON/OFF |
| 16 | 46 | N (0x4201) | 0 | 1-1 | 0x20014324 | 0x2001a940 | ok | `vox`: VOX ON/OFF |
| 16 | 47 | N (0x4201) | 0 | 1-1 | 0x20014608 | 0x2001a958 | ok | `bkin`: Break-in 00-02 |
| 16 | 48 | N (0x4201) | 0 | 1-1 | 0x20014458 | 0x2001a968 | not-Terminal | `manual_notch`: Manual notch ON/OFF |
| 16 | 4A | N (0x4201) | 0 | 1-1 | 0x20014630 | 0x2001a9c8 | not-Terminal | `afc`: AFC ON/OFF |
| 16 | 4B | N (0x4201) | 0 | 1-1 | 0x200145b0 | 0x2001a9a0 | not-blank | `dtcs`: DTCS ON/OFF |
| 16 | 4F | N (0x4201) | 0 | 1-1 | 0x2001432c | 0x2001a9f4 | ok | `twin_peak`: Twin peak filter (only with mark 2125/shift 170) |
| 16 | 50 | N (0x4201) | 0 | 1-1 | 0x2001435c | 0x2001aa1c | ok | `dial_lock`: Dial lock |
| 16 | 56 | N (0x4201) | 0 | 1-1 | 0x20014678 | 0x2001aa40 | 0x200190e4 | `if_filter_shape`: DSP IF filter SHARP/SOFT |
| 16 | 57 | N (0x4201) | 0 | 1-1 | 0x20014704 | 0x2001aa98 | 0x20019144 | `notch_width`: Manual notch width |
| 16 | 58 | N (0x4201) | 0 | 1-1 | 0x20014780 | 0x2001aadc | ok | `ssb_tbw`: SSB TX bandwidth WIDE/MID/NAR |
| 16 | 59 | N (0x4201) | 0 | 1-1 | 0x200147a8 | 0x2001aaf4 | ok | `dualwatch`: Sub band (Dualwatch) ON/OFF |
| 16 | 5A | NB (0x4221) | 0 | 1-1 | 0x20014800 | 0x2001ab08 | ok | `satellite`: Satellite mode ON/OFF (0x2047f032 bit1); refused while TX |
| 16 | 5B | N (0x4201) | 0 | 1-1 | 0x20014880 | 0x2001ab1c | not-blank | `dsql`: DSQL/CSQL 00-02 (DV only) |
| 16 | 5C | N (0x4201) | 0 | 1-1 | 0x20014940 | 0x2001ab30 | ok | `gps_tx_mode`: GPS TX mode 00-02 |
| 16 | 5D | N (0x4201) | 0 | 1-1 | 0x2001494c | 0x2001ab40 | not-blank | `tone_sql_func`: Tone squelch function 00-03,06-09 |
| 16 | 65 | N (0x4201) | 0 | 1-1 | 0x200149b4 | 0x2001ab84 | not-Terminal | `ip_plus`: IP Plus ON/OFF |
| 17 |  | N (0x78201) | - | 1-30 | 0x200149fc | - | - | `cw_message`: Send CW message (1-30 chars) |
| 18 | 00 | NSP (0x51) | - | 0-0 | 0x20014b10 | - | - | `power_off`: Power OFF (only when power state 0x2041039a==2) |
| 18 | 01 | NS (0x11) | - | 0-0 | 0x20014b88 | - | - | `power_on`: Power ON (from standby states 1/4) |
| 19 | 00 | N (0x1) | 0 | - | - | 0x2001aba8 | ok | `transceiver_id`: Read transceiver ID (fixed byte 0xA2 at 0x202fb40c, not the CI-V address setting) |
| 1A | 00 | N (0x10c981) | 3 | 4-67 | 0x20014c14 | 0x2001abb8 | 0x200191c8 | `memory_contents`: Send/read memory contents (band, channel) |
| 1A | 01 | N (0xc6301) | 2 | 17-49 | 0x20014dc0 | 0x2001ac84 | 0x20019208 | `band_stack`: Send/read band stacking register |
| 1A | 02 | N (0x11c481) | 1 | 2-71 | 0x20014e50 | 0x2001acc8 | 0x20019220 | `keyer_memory`: Send/read memory keyer contents |
| 1A | 03 | N (0x4201) | 0 | 1-1 | 0x20014f80 | 0x2001acfc | 0x2001922c | `if_filter_width`: Send/read selected IF filter width |
| 1A | 04 | N (0x4201) | 0 | 1-1 | 0x200150d8 | 0x2001ad64 | 0x200192b8 | `agc_time_constant`: Send/read AGC time constant |
| 1A | 05 | N (0x108701) | 2 | 3-66 | 0x20016a4c | 0x2001b57c | 0x20019308 | `menu_item`: Send/read SET-menu item 0001-0351 (table 0x202e8872) |
| 1A | 06 | N (0x8201) | 0 | 1-2 | 0x20016ad0 | 0x2001b5ec | 0x20019330 | `data_mode`: DATA mode with filter |
| 1A | 07 | N (0x1a8701) | 2 | 3-106 | 0x20016e24 | 0x2001b64c | 0x20019354 | `sat_memory`: Satellite memory contents 0001-0099 |
| 1A | 08 | N (0x4201) | 0 | 1-1 | 0x20016f70 | 0x2001b6dc | ok | `ntp_access`: NTP server access start/stop |
| 1A | 09 | N (0x1) | 0 | - | - | 0x2001b6f4 | ok | `ntp_result`: Read NTP access result |
| 1A | 0A | NB (0x21) | 0 | - | - | 0x2001b70c | ok | `ovf_indicator`: Read OVF indicator (latched 0x20410063[band]) |
| 1A | 0B | N (0x4201) | 0 | 1-1 | 0x20016fe4 | 0x2001b774 | ok | `picture_tx`: Picture TX (Share Pictures) 00-02 |
| 1A | 0C | N (0x4201) | 0 | 1-1 | 0x20017044 | 0x2001b7b8 | 0x20019378 | `rpt_moni`: RPT MONI (repeater monitor) ON/OFF |
| 1A | D0 | NP (0x41) | - | 0-0 | 0x20017078 | - | - | `svc_all_reset`: UNDOC: all reset, no password -> service request 3 |
| 1A | D2 | N (0x42001) | - | 16-16 | 0x2001708c | - | - | `svc_dv_check`: UNDOC: "SX-3913 DV Check" -> DV self-test |
| 1A | D5 | NA (0x3) | 0 | - | - | 0x2001b7cc | ok | `svc_destination`: UNDOC: read destination/region code as 6 nibble bytes |
| 1A | D6 | NA (0x3) | 0 | - | - | 0x2001b81c | ok | `svc_adc_read`: UNDOC: read ADC value (0x20099e58) scaled 0-1023 -> 0-255 |
| 1A | D7 | N (0x46201) | - | 17-17 | 0x200170d0 | - | - | `svc_mac_write`: UNDOC: "SX-3913 MAC Write" -> sets 0x20410681, which unlocks the network-side service task 0x201f9a04 (MAC write is [I], from the password text); refused from LAN |
| 1A | E0 | NP (0x39c41) | - | 14-14 | 0x20017118 | - | - | `svc_enter_adjust`: UNDOC: "SX-3913 Adjust" -> service request 1 (adjust mode) |
| 1A | E1 | AP (0x42) | - | 0-0 | 0x2001714c | - | - | `svc_reset2`: UNDOC (adjust mode): service request 2 if 0x204119c7==0 |
| 1A | E2 | A (0x8202) | - | 1-2 | 0x20017170 | - | - | `svc_select_item`: UNDOC (adjust mode): select adjust item 0-255 |
| 1A | E3 | A (0x2) | - | 0-0 | 0x200171bc | - | - | `svc_step`: UNDOC (adjust mode): adjust action 0x20006dec |
| 1A | E4 | A (0x2) | 0 | - | - | 0x2001b844 | 0x20019380 | `svc_read_state`: UNDOC (adjust mode): read adjust state byte 0x204119ce |
| 1A | E5 | A (0x10402) | - | 2-4 | 0x200171dc | - | - | `svc_write_value`: UNDOC (adjust mode): write adjust value (index, u16 BCD) |
| 1A | E6 | A (0x2) | - | - | - | - | - | `svc_mem_window`: UNDOC (adjust mode): raw r/w window 0xCE bytes at 0x20482d23 (special-cased in dispatcher) |
| 1A | E7 | A (0x2) | 0 | - | - | 0x2001b854 | ok | `svc_band_adc`: UNDOC (adjust mode): ADC reading for adjust band (items 0x5e-0x60) |
| 1B | 00 | N (0xc401) | 0 | 2-3 | 0x20017388 | 0x2001b8bc | 0x20019198 | `rpt_tone_freq`: Repeater tone frequency |
| 1B | 01 | N (0xc401) | 0 | 2-3 | 0x20017390 | 0x2001b8c8 | 0x20019198 | `tsql_tone_freq`: TSQL tone frequency |
| 1B | 02 | N (0xc401) | 0 | 2-3 | 0x20017398 | 0x2001b8d4 | 0x20019198 | `dtcs_code`: DTCS code + polarity |
| 1B | 07 | N (0x4201) | 0 | 1-1 | 0x200174a0 | 0x2001b8f4 | not-blank | `csql_code`: DV CSQL code 00-99 |
| 1C | 00 | N (0x4201) | 0 | 1-1 | 0x20017560 | 0x2001b914 | ok | `ptt`: TX/RX (PTT) 00/01; read = 0x204105fa bit7 |
| 1C | 02 | N (0x4201) | 0 | 1-1 | 0x200175bc | 0x2001b928 | ok | `tx_freq_monitor`: Transmit frequency monitor (XFC) |
| 1C | 03 | N (0x1) | 0 | - | - | 0x2001b93c | not-Terminal | `tx_freq`: Read transmit frequency (5 BCD) |
| 1E | 00 | N (0x1) | 0 | - | - | 0x2001b990 | 0x200193b0 | `tx_band_count`: Read number of TX band edges |
| 1E | 01 | N (0x81) | 1 | - | - | 0x2001b9ac | 0x200193b8 | `tx_band_edge`: Read TX band edge n |
| 1E | 02 | N (0x1) | 0 | - | - | 0x2001ba00 | 0x200193f0 | `user_tx_band_count`: Read number of user TX bands |
| 1E | 03 | N (0x30481) | 1 | 2-12 | 0x20017618 | 0x2001ba1c | 0x200193f8 | `user_tx_band_edge`: Send/read user TX band edge |
| 1F | 00 | N (0x31801) | 0 | 12-12 | 0x2001786c | 0x2001ba8c | ok | `dv_my_call`: DV MY call sign |
| 1F | 01 | N (0x61001) | 0 | 8-24 | 0x2001794c | 0x2001baec | 0x20019428 | `dv_tx_calls`: DV TX call signs UR/R1/R2 |
| 1F | 02 | N (0x50201) | 0 | 1-20 | 0x20017ce8 | 0x2001bb48 | ok | `dv_tx_message`: DV TX message |
| 20 | 0000 | N (0x4201) | 0 | 1-1 | 0x20017dc8 | 0x2001bb80 | ok | `dv_rx_call_out`: DV RX call-sign auto output ON/OFF (per port) |
| 20 | 0001 | N (0x1) | - | - | - | - | - | `dv_rx_call_tc`: (radio->PC only) DV RX call signs transceive |
| 20 | 0002 | N (0x1) | 0 | - | - | 0x2001bbf4 | ok | `dv_rx_call`: Read DV RX call signs |
| 20 | 0100 | N (0x4201) | 0 | 1-1 | 0x20017e94 | 0x2001bc04 | ok | `dv_rx_msg_out`: DV RX message auto output ON/OFF |
| 20 | 0101 | N (0x1) | - | - | - | - | - | `dv_rx_msg_tc`: (radio->PC only) DV RX message transceive |
| 20 | 0102 | N (0x1) | 0 | - | - | 0x2001bc78 | ok | `dv_rx_msg`: Read DV RX message |
| 20 | 0200 | N (0x4201) | 0 | 1-1 | 0x20017f60 | 0x2001bc88 | ok | `dv_rx_status_out`: DV RX status auto output ON/OFF |
| 20 | 0201 | N (0x1) | - | - | - | - | - | `dv_rx_status_tc`: (radio->PC only) DV RX status transceive |
| 20 | 0202 | N (0x1) | 0 | - | - | 0x2001bcfc | ok | `dv_rx_status`: Read DV RX status |
| 20 | 0300 | N (0x4201) | 0 | 1-1 | 0x20018078 | 0x2001bd0c | ok | `gps_pos_out`: GPS/D-PRS position auto output ON/OFF |
| 20 | 0301 | N (0x1) | - | - | - | - | - | `gps_pos_tc`: (radio->PC only) position transceive |
| 20 | 0302 | N (0x1) | 0 | - | - | 0x2001cd00 | ok | `gps_pos`: Read D-PRS position |
| 20 | 0400 | N (0x4201) | 0 | 1-1 | 0x20018184 | 0x2001bd80 | ok | `dprs_obj_out`: D-PRS object/item/weather auto output ON/OFF |
| 20 | 0401 | N (0x1) | - | - | - | - | - | `dprs_obj_tc`: (radio->PC only) object transceive |
| 20 | 0402 | N (0x1) | 0 | - | - | 0x2001bdf4 | ok | `dprs_obj`: Read D-PRS object/item status |
| 21 | 00 | N (0xc201) | 0 | 1-3 | 0x20018290 | 0x2001cdbc | 0x20019458 | `rit_freq`: RIT frequency (+/-9.999 kHz) |
| 21 | 01 | N (0x4201) | 0 | 1-1 | 0x20018420 | 0x2001cde4 | 0x20019458 | `rit`: RIT ON/OFF |
| 22 | 00 | N (0xf0201) | - | 1-60 | 0x200194b8 | - | - | `dv_data_send`: Send DV fast data (1-60 bytes) |
| 22 | 01 | N (0x8481) | 1 | 2-2 | 0x20019608 | 0x2001ce08 | 0x2001949c | `dv_data_out`: DV data auto output ON/OFF |
| 22 | 02 | N (0x4201) | 0 | 1-1 | 0x200196ec | 0x2001ce7c | ok | `dv_data_tx`: SET mirror: DV Data TX (0x204816e5) |
| 22 | 03 | N (0x4201) | 0 | 1-1 | 0x2001971c | 0x2001ce90 | ok | `fast_data`: SET mirror: Fast Data (0x204816ee) |
| 22 | 04 | N (0x4201) | 0 | 1-1 | 0x2001974c | 0x2001cea4 | ok | `gps_data_speed`: SET mirror: GPS Data Speed (0x204816ef) |
| 22 | 05 | N (0x4201) | 0 | 1-1 | 0x2001977c | 0x2001ceb8 | ok | `fast_data_tx_delay`: SET mirror: TX Delay (PTT) 0-10 (0x204816f0) |
| 23 | 00 | N (0x1) | 0 | - | - | 0x2001cedc | ok | `position`: Read own position (GPS) |
| 23 | 01 | N (0x4201) | 0 | 1-1 | 0x200197b8 | 0x2001d440 | ok | `gps_select`: GPS select 00/02/03 |
| 23 | 02 | N (0x3de01) | 0 | 15-15 | 0x200197fc | 0x2001d468 | ok | `manual_position`: Manual position |
| 24 | 0000 | N (0x4201) | 0 | 1-1 | 0x20019b28 | 0x2001d580 | ok | `tx_status_out`: TX status auto output ON/OFF |
| 24 | 0001 | N (0x1) | 0 | - | - | 0x2001d5f4 | ok | `tx_status_tc`: (radio->PC only) TX status transceive |
| 25 |  | N (0x18481) | 1 | 2-6 | 0x200184f4 | 0x2001d604 | 0x20019c28 | `vfo_freq_sel_unsel`: Selected/unselected VFO frequency (MAIN only); FA in satellite |
| 26 |  | N (0x10481) | 1 | 2-4 | 0x200185a0 | 0x2001d680 | 0x20019c94 | `vfo_mode_sel_unsel`: Selected/unselected VFO mode/data/filter (MAIN only); FA in satellite |
| 27 | 00 | N (0x1) | - | - | - | - | - | `scope_data`: Scope waveform (radio->PC only) |
| 27 | 10 | NB (0x4221) | 0 | 1-1 | 0x2001865c | 0x2001d6e4 | not-Terminal | `scope_on`: Scope ON/OFF |
| 27 | 11 | N (0x4201) | 0 | 1-1 | 0x200186a4 | 0x2001d70c | not-Terminal | `scope_output`: Scope data output ON/OFF (LAN or USB@115200 only) |
| 27 | 12 | N (0x4201) | 0 | 1-1 | 0x20018730 | 0x2001d750 | not-Terminal | `scope_main_sub`: Scope MAIN/SUB |
| 27 | 13 | N (0x4201) | 0 | 1-1 | 0x200187a8 | 0x2001d760 | not-Terminal | `scope_dual_stub`: UNDOC: accepts only 00, reads 00 (single/dual placeholder) |
| 27 | 14 | N (0x8481) | 1 | 2-2 | 0x200187e4 | 0x2001d76c | 0x20019cec | `scope_mode`: Scope center/fixed/scroll mode |
| 27 | 15 | N (0x18481) | 1 | 2-6 | 0x2001883c | 0x2001d7c4 | 0x20019cec | `scope_span`: Scope span |
| 27 | 16 | N (0x8481) | 1 | 2-2 | 0x2001892c | 0x2001d7ec | 0x20019cec | `scope_edge`: Scope fixed edge number |
| 27 | 17 | N (0x8481) | 1 | 2-2 | 0x20018a38 | 0x2001d86c | 0x20019cec | `scope_hold`: Scope hold |
| 27 | 19 | N (0x10881) | 1 | 4-4 | 0x20018a94 | 0x2001d89c | 0x20019cec | `scope_ref`: Scope reference level |
| 27 | 1A | N (0x8481) | 1 | 2-2 | 0x20018b5c | 0x2001d92c | 0x20019cec | `scope_speed`: Scope sweep speed |
| 27 | 1B | N (0x4201) | 0 | 1-1 | 0x20018bac | 0x2001d94c | not-Terminal | `scope_during_tx`: Scope during TX (CENTER) |
| 27 | 1C | N (0x4201) | 0 | 1-1 | 0x20018bf4 | 0x2001d95c | not-Terminal | `scope_center_type`: CENTER type display |
| 27 | 1D | N (0x8481) | 1 | 2-2 | 0x20018c50 | 0x2001d96c | 0x20019cec | `scope_vbw`: Scope VBW |
| 27 | 1E | N (0x31901) | 2 | 12-12 | 0x20018ca4 | 0x2001d988 | 0x20019d28 | `scope_fixed_edges`: Scope fixed edge frequencies |
| 27 | 20 | N (0x4201) | 0 | 1-1 | 0x20018e20 | 0x2001da08 | not-Terminal | `scope_marker_pos`: Marker position (fix/scroll) |
| 28 | 00 | N (0x4201) | - | 1-1 | 0x20018e7c | - | - | `voice_tx_memory`: Voice TX memory 00 stop / 01-08 T1-T8 |

## 8. The undocumented `1A D0`-`1A E7` service block, and other off-guide behaviour

Every entry below comes from reading the code [C], except where tagged. Passwords are the ASCII data bytes
after the sub-command, compared with `memcmp` over the exact length shown (the table's set length is fixed to
that size).

| Cmd | Flags | Data | What the code does |
|---|---|---|---|
| `1A D0` | N,P | none | **All reset, no password.** `svc_request(3)` (0x2006c2f0: 0x20410669 = 3, then 0x200f0918(1) and 0x200384d8). The settings save runs afterwards (flag P). |
| `1A D2` | N | 16 bytes `SX-3913 DV Check` | If 0x2041039f == 0: sets it to 1 and calls 0x2022ddd8 (DV self-test). Otherwise FA. |
| `1A D5` | N,A | read | Destination/region code: 0x20084d04 fills 3 bytes (from 0x204103ef, first byte bit-reversed), returned as **6 bytes of one nibble each** (00-0F) [C format; I that it is the region code]. |
| `1A D6` | N,A | read | ADC reading 0x20099e58() (0-1023) scaled to 0-255, returned as 2 BCD bytes. |
| `1A D7` | N | 17 bytes `SX-3913 MAC Write` | **Sets 0x20410681 = 1** (cleared again by 0x2006aa5c). Refused when the source is LAN. The flag is read by the network-side service task 0x201f9a04, which answers 0x41 (refuse) to every request until it is set, and then serves request codes 00/03/13/14/20 [C]. That this is the MAC-address write is [I] from the password string; the request handlers were not read. SQ6EMM's table lists the 9700's D7 as "(model string) secondary adjust". On the 9700 it is the MAC write, as on the IC-7610. |
| `1A E0` | N,P | 14 bytes `SX-3913 Adjust` | `svc_request(1)`: enter adjust mode. |
| `1A E1` | A,P | none | Adjust mode only: if 0x204119c7 == 0, `svc_request(2)`. Otherwise FA. |
| `1A E2` | A | 1-2 bytes level | Adjust mode only: decode 0000-0255 and call 0x20006d34(v), which selects an adjust item [I]. |
| `1A E3` | A | none | Adjust mode only: 0x20006dec(); FA if it returns nonzero [U: purpose]. |
| `1A E4` | A | read | Adjust mode only: byte 0x204119ce (adjust state; struct 0x204119c4+0xa). |
| `1A E5` | A | 2-4 bytes | Adjust mode only: data[0] BCD = index, the rest BCD = u16 value; 0x200072a8(index, value) writes an adjust value. |
| `1A E6` | A | 3+ bytes | Adjust mode only, intercepted after the table match and flags gate but before the read/set choice (the slot's handlers are null). `civ_svc_mem_window`: address = 2 bytes (hi, lo), where the low byte may be sent FF-escaped as `FF, n` (= 0xF0+n; decoded by 0x20063590, *not* BCD as first written; since address + length <= 0xCE the escape is never actually needed), length 1-16, address + length <= 0xCE, over **0x20482d23**. A read returns the bytes with values >= 0xFA escaped as `FF, b&0x0F`. A write unescapes (0x20063590), copies and calls 0x20007558(1) (store) [C]. |
| `1A E7` | A | read | Adjust mode only: ADC 0x20099e2c(band) scaled to 0-255. The band is taken from the current adjust item: 0x5e/0x5f/0x60 give 144/430/1200; any other item uses the MAIN band. |

Adjust mode is 0x2041061b == 1 [C: `svc_request(1)` (and 0xa) makes the service dispatcher at 0x2006a120 store 1
 there; the flags gate is C]. In that state **only** the flag-bit1 commands (D5, D6,
E1-E7) are accepted, and every normal command answers FA.

**`27 13`** (not in the guide) [C]: the set form accepts only `00` (and not in Terminal mode) and does nothing.
The read form always returns `00`. It is a placeholder. On the IC-7610, 27 13 is the single/dual scope setting
[I], and the 9700 has a single scope.

**`28 00`** is Voice TX memory (00 stop, 01-08 T1-T8), as the guide says. SQ6EMM's "band/preset recall" reading
is wrong [C: range 0-8, calls the voice-TX functions 0x200a6274/0x200a6414].

**`1C 03`** is in the guide (read TX frequency). `1C 01` (tuner) is absent because the 9700 has no tuner [C].

**`19 00`** returns a constant (section 5).

## 9. Handlers read in detail

- **`00`/`05` -> `civ_set_freq_common` 0x200121a8(band, len, zero_upper, is05)** [C]. The current frequency
  (0x2041063c[band], or the VFO in 0x2047a3f8 when 0x20410601[band] != 0x204105ff[band]) becomes 5 BCD bytes.
  The received 1-5 bytes then **overwrite the low-order bytes**. With `00`, zero_upper = 1, so a short frame
  means "upper digits 0". With `05`, zero_upper is the per-band flag 0x20482a55[band*0x49] bit0, so a short
  `05` usually keeps the current upper digits [C code; I: practical effect]. Then `civ_bcd5_to_hz` (0 means
  invalid, FA). 0x200ec19c(band, f) refuses a frequency in the other receiver's band: FA with no swap, which is
  what the emulator found (#10). 0x200ec0e4 checks the range. Terminal mode gives FA. If in memory or call
  mode, 0x20216ef8 drops out to VFO. The frequency is applied, the mode is kept, the panel redraws, and a band
  change triggers 0x200d97d4.
- **`01`/`06` -> `civ_set_mode_common` 0x20012540** [C]. The mode byte (BCD 00-22) maps through the 0x202e8838
  table, and invalid gives FA. The filter must be 1-3. When it is absent the filter comes from 0x2006f9b4, which
  produced the observed "no filter byte selects FIL2" (#13). While 0x20482a53[band] != 0, only internal
  modes 7, 8 and 9 are accepted [C code; U: what the flag and those modes are].
- **`07` family -> `civ_select_vfo_common` 0x20012968(band, ab)** [C]. In satellite mode (0x2047f032 bit1) only
  A (or the bare command) is allowed, so `07 01` gives FA (#14). `07 D2` reads bit3 of 0x2047f032. There is no
  way to read A/B; the emulator confirmed this as #14.
- **`14 xx` levels**: `civ_set_level` 0x20013d8c(len, setter, refuse_terminal) decodes 0000-0255 with
  `civ_decode_level` and calls a per-parameter setter in the level module (0x200fb2b4-0x200fb490, one per
  parameter and per MAIN/SUB). Then 0x204105fd |= 0x40. `14 07`/`14 08` (PBT) go through `civ_set_pbt`
  0x20013f54, which converts into the per-band filter structure 0x2047a454 (stride 0x2c). `14 19` (LCD
  backlight) writes menu descriptor 0xab through `civ_set_level_menu` [C].
- **`18 00`** [C]: acts only when power state == 2 (on); in any other state it does nothing but still returns 0,
  so the sender gets **FB**, not FA (verifier). Sets power-off request civ_ctx+1 and records the
  cause in 0x2041065b by source: REMOTE 3, DATA 4, USB 6, LAN 5. **`18 01`**: in state 1 sets the power-on
  request civ_ctx+0. In state 4 clears 0x204103a1 and records the cause the same way. Answers FB
  immediately; the first normal reply came 5.7 s (emulated) later, emulator claim #11.
- **`25`/`26`** [C]: `civ_vfo_sel_unsel_check` 0x200184a8 and the prechecks refuse them in satellite mode (#9).
  The sub byte (00 selected, 01 unselected) selects the VFO through 0x20410601 (MAIN only) [I], then the request
  goes through `civ_set_freq_common` / `civ_set_mode_common` [C].
- **`27 11`** [C]: from LAN it stores the requester address (civ_ctx+8) and the flag (mailbox1+0x24f). From USB
  it requires baud index 5 and stores the address and flag at mailbox3+0x244/+0x243. [REMOTE] and DATA get FA.
- **`1A 05`** [C]: `civ_menu_item_index` turns the 2 BCD item bytes into an index, valid for 1 to 0x15F (351). (Verifier) A type-0 item is also refused when 0x20087f38(desc) returns nonzero
  (a region/visibility test), and item 0046's descriptor 0x38 is swapped for 0x39 (another Auto Repeater
  variant) when 0x204103f1 bit1 is set [C].
  Table 0x202e8872 holds {kind, type, param}. Type 0 is a menu-descriptor index into 0x202f967c (60-byte
  entries: variable pointer, format, default, min, max, change callback, English and Japanese labels, option
  list), handled by `civ_menu_set_by_kind` (24 encodings) and `civ_menu_read_by_kind`. Type 1 is a generic
  setting id written through 0x2009d098 (items 0321-0337: NB level/depth/width per band, VOX delay, VOX voice
  delay, TX power limits). Special refusals: descriptor 0x81 (CI-V USB Port) cannot be set; descriptors
  0x14c/0x14d cannot be set while settings+0x566 or +0x567 is 1; descriptor 0x122 cannot be set while
  +0x4f4 is 1.

## 10. `1A 05` item -> variable map (all 351 items)

Kind is the CI-V data encoding used by `civ_menu_set_by_kind`. The kind numbers are [C]; the labels I gave the
less obvious kinds (4-23) are [I], guessed from the item names. Variable addresses, defaults, ranges and
callbacks come straight from the descriptors [C]. "(computed)" items (date, time, APRS symbols) have no single
backing byte. `on-change` 0x200e4138 is a no-op.

| Item | Name (firmware label) | Kind | Variable | Default | Range | on-change |
|---|---|---|---|---|---|---|
| 0001 | SSB RX HPF/LPF | 19 HPF/LPF | 0x204811c1 (+0x16) | 0 | 0-20 | 0x200e4200 |
| 0002 | SSB RX Bass | 0 1 BCD | 0x204811b3 (+0x8) | 5 | 0-10 | 0x200e4284 |
| 0003 | SSB RX Treble | 0 1 BCD | 0x204811ba (+0xf) | 5 | 0-10 | 0x200e4284 |
| 0004 | AM RX HPF/LPF | 19 HPF/LPF | 0x204811c2 (+0x17) | 0 | 0-20 | 0x200e4208 |
| 0005 | AM RX Bass | 0 1 BCD | 0x204811b4 (+0x9) | 5 | 0-10 | 0x200e428c |
| 0006 | AM RX Treble | 0 1 BCD | 0x204811bb (+0x10) | 5 | 0-10 | 0x200e428c |
| 0007 | FM RX HPF/LPF | 19 HPF/LPF | 0x204811c3 (+0x18) | 0 | 0-20 | 0x200e4210 |
| 0008 | FM RX Bass | 0 1 BCD | 0x204811b5 (+0xa) | 5 | 0-10 | 0x200e4294 |
| 0009 | FM RX Treble | 0 1 BCD | 0x204811bc (+0x11) | 5 | 0-10 | 0x200e4294 |
| 0010 | DV RX HPF/LPF | 19 HPF/LPF | 0x204811c4 (+0x19) | 0 | 0-20 | 0x200e4218 |
| 0011 | DV RX Bass | 0 1 BCD | 0x204811b6 (+0xb) | 5 | 0-10 | 0x200e429c |
| 0012 | DV RX Treble | 0 1 BCD | 0x204811bd (+0x12) | 5 | 0-10 | 0x200e429c |
| 0013 | CW RX HPF/LPF | 19 HPF/LPF | 0x204811c5 (+0x1a) | 0 | 0-20 | 0x200e4220 |
| 0014 | RTTY RX HPF/LPF | 19 HPF/LPF | 0x204811c6 (+0x1b) | 0 | 0-20 | 0x200e4228 |
| 0015 | SSB TX Bass | 0 1 BCD | 0x204811ab (+0x0) | 5 | 0-10 | 0x200e4274 |
| 0016 | SSB TX Treble | 0 1 BCD | 0x204811af (+0x4) | 5 | 0-10 | 0x200e4274 |
| 0017 | SSB TBW (WIDE) | 9 TBW lo/hi | 0x204811cf (+0x24) | 0 | 0-3 | 0x200e4274 |
| 0018 | SSB TBW (MID) | 9 TBW lo/hi | 0x204811d1 (+0x26) | 2 | 0-3 | 0x200e4274 |
| 0019 | SSB TBW (NAR) | 9 TBW lo/hi | 0x204811d3 (+0x28) | 3 | 0-3 | 0x200e4274 |
| 0020 | SSB-D TBW | 9 TBW lo/hi | 0x204811d5 (+0x2a) | 2 | 0-3 | 0x200e4274 |
| 0021 | AM TX Bass | 0 1 BCD | 0x204811ac (+0x1) | 5 | 0-10 | 0x200e4274 |
| 0022 | AM TX Treble | 0 1 BCD | 0x204811b0 (+0x5) | 5 | 0-10 | 0x200e4274 |
| 0023 | FM TX Bass | 0 1 BCD | 0x204811ad (+0x2) | 5 | 0-10 | 0x200e4274 |
| 0024 | FM TX Treble | 0 1 BCD | 0x204811b1 (+0x6) | 5 | 0-10 | 0x200e4274 |
| 0025 | DV TX Bass | 0 1 BCD | 0x204811ae (+0x3) | 5 | 0-10 | 0x200e4274 |
| 0026 | DV TX Treble | 0 1 BCD | 0x204811b2 (+0x7) | 5 | 0-10 | 0x200e4274 |
| 0027 | Beep Level | 2 2 BCD 0000-0255 | 0x204811d7 (+0x2c) | 128 | 0-255 | 0x200e4430 |
| 0028 | Beep Level Limit | 0 1 BCD | 0x204811d8 (+0x2d) | 1 | 0-1 | 0x200e4430 |
| 0029 | Beep (Confirmation) | 0 1 BCD | 0x204811d9 (+0x2e) | 1 | 0-1 | 0x200e4138 |
| 0030 | Band Edge Beep | 0 1 BCD | 0x204811ef (+0x44) | 1 | 0-3 | 0x200e4454 |
| 0031 | Beep Sound (MAIN) | 2 2 BCD 0000-0255 | 0x204811f0 (+0x45) | 100 | 50-200 | 0x200e4138 |
| 0032 | Beep Sound (SUB) | 2 2 BCD 0000-0255 | 0x204811f1 (+0x46) | 100 | 50-200 | 0x200e4138 |
| 0033 | Speaker/Phones | 0 1 BCD | 0x20481227 (+0x7c) | 0 | 0-1 | 0x200e4274 |
| 0034 | USB | 0 1 BCD | 0x20481228 (+0x7d) | 0 | 0-1 | 0x200e4274 |
| 0035 | LAN | 0 1 BCD | 0x20481229 (+0x7e) | 0 | 0-1 | 0x200e4274 |
| 0036 | RF/SQL Control | 0 1 BCD | 0x204811f2 (+0x47) | 2 | 0-2 | 0x200e4dd4 |
| 0037 | FM/DV Center Error | 0 1 BCD | 0x204811f3 (+0x48) | 1 | 0-1 | 0x200e4e1c |
| 0038 | TX Delay (144M) | 0 1 BCD | 0x204811f4 (+0x49) | 0 | 0-5 | 0x200e4138 |
| 0039 | TX Delay (430M) | 0 1 BCD | 0x204811f5 (+0x4a) | 0 | 0-5 | 0x200e4138 |
| 0040 | TX Delay (1200M) | 0 1 BCD | 0x204811f6 (+0x4b) | 0 | 0-5 | 0x200e4138 |
| 0041 | Time-Out Timer | 0 1 BCD | 0x204811f7 (+0x4c) | 0 | 0-5 | 0x200e4e40 |
| 0042 | PTT Lock | 0 1 BCD | 0x204811f8 (+0x4d) | 0 | 0-1 | 0x200e4e58 |
| 0043 | Quick SPLIT | 0 1 BCD | 0x204811f9 (+0x4e) | 1 | 0-1 | 0x200e4138 |
| 0044 | (unnamed) | 7 split offset | 0x204811fa (+0x4f) | 0 | 55537-9999 | 0x200e4138 |
| 0045 | SPLIT LOCK | 0 1 BCD | 0x204811fc (+0x51) | 0 | 0-1 | 0x200e4138 |
| 0046 | Auto Repeater | 21 auto repeater | 0x204811fd (+0x52) | 1 | 0-2 | 0x200e4138 |
| 0047 | RTTY Mark Frequency | 0 1 BCD | 0x204811fe (+0x53) | 2 | 0-2 | 0x200e4544 |
| 0048 | RTTY Shift Width | 0 1 BCD | 0x204811ff (+0x54) | 0 | 0-2 | 0x200e4548 |
| 0049 | RTTY Keying Polarity | 0 1 BCD | 0x20481200 (+0x55) | 0 | 0-1 | 0x200e4274 |
| 0050 | SPEECH Language | 0 1 BCD | 0x20481201 (+0x56) | 0 | 0-1 | 0x200e4274 |
| 0051 | Alphabet | 0 1 BCD | 0x20481202 (+0x57) | 0 | 0-1 | 0x200e4138 |
| 0052 | SPEECH Speed | 0 1 BCD | 0x20481203 (+0x58) | 1 | 0-1 | 0x200e4274 |
| 0053 | RX Call Sign SPEECH | 0 1 BCD | 0x20481204 (+0x59) | 1 | 0-2 | 0x200e4138 |
| 0054 | RX>CS SPEECH | 0 1 BCD | 0x20481205 (+0x5a) | 1 | 0-1 | 0x200e4138 |
| 0055 | S-Level SPEECH | 0 1 BCD | 0x20481206 (+0x5b) | 1 | 0-1 | 0x200e4138 |
| 0056 | MODE SPEECH | 0 1 BCD | 0x20481207 (+0x5c) | 0 | 0-1 | 0x200e4138 |
| 0057 | SPEECH Level | 2 2 BCD 0000-0255 | 0x20481208 (+0x5d) | 128 | 0-255 | 0x200e4274 |
| 0058 | [SPEECH/LOCK] Switch | 0 1 BCD | 0x20481209 (+0x5e) | 0 | 0-1 | 0x200e4138 |
| 0059 | Lock Function | 0 1 BCD | 0x2048120a (+0x5f) | 0 | 0-1 | 0x200e4558 |
| 0060 | Memo Pad Quantity | 0 1 BCD | 0x2048120b (+0x60) | 0 | 0-1 | 0x200e4574 |
| 0061 | MAIN DIAL Auto TS | 0 1 BCD | 0x2048120c (+0x61) | 2 | 0-2 | 0x200e4138 |
| 0062 | MIC Up/Down Speed | 0 1 BCD | 0x2048120d (+0x62) | 1 | 0-1 | 0x200e4138 |
| 0063 | AFC Limit | 0 1 BCD | 0x2048120e (+0x63) | 1 | 0-1 | 0x200e4578 |
| 0064 | [NOTCH] Switch (SSB) | 0 1 BCD | 0x2048120f (+0x64) | 2 | 0-2 | 0x200e4138 |
| 0065 | [NOTCH] Switch (AM) | 0 1 BCD | 0x20481210 (+0x65) | 2 | 0-2 | 0x200e4138 |
| 0066 | SSB/CW Synchronous Tuning | 0 1 BCD | 0x20481211 (+0x66) | 0 | 0-1 | 0x200e4138 |
| 0067 | CW Normal Side | 0 1 BCD | 0x20481212 (+0x67) | 1 | 0-1 | 0x200e4590 |
| 0068 | Keyboard Type | 0 1 BCD | 0x20481218 (+0x6d) | 1 | 0-1 | 0x200e4138 |
| 0069 | Full Keyboard Layout | 0 1 BCD | 0x20481219 (+0x6e) | 0 | 0-2 | 0x200e4138 |
| 0070 | Screen Capture [POWER] Switch | 0 1 BCD | 0x20481216 (+0x6b) | 0 | 0-1 | 0x200e4138 |
| 0071 | Screen Capture File Type | 0 1 BCD | 0x20481217 (+0x6c) | 0 | 0-1 | 0x200e4138 |
| 0072 | REF Adjust | 2 2 BCD 0000-0255 | 0x2048121a (+0x6f) | 128 | 0-255 | 0x200e4984 |
| 0073 | REF Adjust | 2 2 BCD 0000-0255 | 0x2048121b (+0x70) | 128 | 0-255 | 0x200e4984 |
| 0074 | Standby Beep | 0 1 BCD | 0x204816ec (+0x541) | 3 | 0-3 | 0x200e4138 |
| 0075 | Auto Reply | 0 1 BCD | 0x204816e4 (+0x539) | 0 | 0-2 | 0x200e4e74 |
| 0076 | DV Data TX | 0 1 BCD | 0x204816e5 (+0x53a) | 1 | 0-1 | 0x200e4138 |
| 0077 | Fast Data | 0 1 BCD | 0x204816ee (+0x543) | 0 | 0-1 | 0x200e4138 |
| 0078 | GPS Data Speed | 0 1 BCD | 0x204816ef (+0x544) | 0 | 0-1 | 0x200e4138 |
| 0079 | TX Delay (PTT) | 0 1 BCD | 0x204816f0 (+0x545) | 2 | 0-10 | 0x200e4138 |
| 0080 | Digital Monitor | 0 1 BCD | 0x204816e6 (+0x53b) | 0 | 0-2 | 0x200e4138 |
| 0081 | Digital Repeater Set | 0 1 BCD | 0x204816ed (+0x542) | 1 | 0-2 | 0x200e4138 |
| 0082 | DV Auto Detect | 0 1 BCD | 0x204816e7 (+0x53c) | 0 | 0-1 | 0x200e4138 |
| 0083 | RX Record (RPT) | 0 1 BCD | 0x204816e8 (+0x53d) | 0 | 0-1 | 0x200e4e7c |
| 0084 | BK | 0 1 BCD | 0x204816e9 (+0x53e) | 0 | 0-1 | 0x200e4e88 |
| 0085 | EMR | 0 1 BCD | 0x204816ea (+0x53f) | 0 | 0-1 | 0x200e4e94 |
| 0086 | EMR AF Level | 2 2 BCD 0000-0255 | 0x204816eb (+0x540) | 128 | 0-255 | 0x200e4138 |
| 0087 | DD TX Inhibit (Power ON) | 0 1 BCD | 0x204816f2 (+0x547) | 1 | 0-1 | 0x200e4138 |
| 0088 | DD Packet Output | 0 1 BCD | 0x204816f3 (+0x548) | 0 | 0-1 | 0x200e4138 |
| 0089 | QSO Log | 0 1 BCD | 0x20481711 (+0x566) | 0 | 0-1 | 0x200e4138 |
| 0090 | RX History Log | 0 1 BCD | 0x20481712 (+0x567) | 0 | 0-1 | 0x200e4138 |
| 0091 | Separator/Decimal | 0 1 BCD | 0x20481713 (+0x568) | 0 | 0-2 | 0x200e4138 |
| 0092 | Date | 0 1 BCD | 0x20481714 (+0x569) | 0 | 0-2 | 0x200e4138 |
| 0093 | External P.AMP (144M) | 0 1 BCD | 0x20481213 (+0x68) | 0 | 0-1 | 0x200e45a0 |
| 0094 | External P.AMP (430M) | 0 1 BCD | 0x20481214 (+0x69) | 0 | 0-1 | 0x200e45a0 |
| 0095 | External P.AMP (1200M) | 0 1 BCD | 0x20481215 (+0x6a) | 0 | 0-1 | 0x200e45a0 |
| 0096 | External Speaker Separate | 0 1 BCD | 0x20481224 (+0x79) | 0 | 0-1 | 0x200e4984 |
| 0097 | Phones Level | 0 1 BCD | 0x20481225 (+0x7a) | 15 | 0-30 | 0x200e4274 |
| 0098 | Phones L/R Mix | 0 1 BCD | 0x20481226 (+0x7b) | 2 | 0-2 | 0x200e4984 |
| 0099 | ACC AF/SQL Output Select | 0 1 BCD | 0x2048122a (+0x7f) | 0 | 0-1 | 0x200e4984 |
| 0100 | ACC Output Select | 0 1 BCD | 0x2048122b (+0x80) | 0 | 0-1 | 0x200e4924 |
| 0101 | ACC AF Output Level | 2 2 BCD 0000-0255 | 0x2048122c (+0x81) | 128 | 0-255 | 0x200e4924 |
| 0102 | ACC AF SQL | 0 1 BCD | 0x2048122d (+0x82) | 0 | 0-1 | 0x200e4274 |
| 0103 | ACC AF Beep/Speech... Output | 0 1 BCD | 0x2048122e (+0x83) | 0 | 0-1 | 0x200e4274 |
| 0104 | ACC IF Output Level | 2 2 BCD 0000-0255 | 0x2048122f (+0x84) | 128 | 0-255 | 0x200e4924 |
| 0105 | USB Output Select | 0 1 BCD | 0x20481230 (+0x85) | 0 | 0-1 | 0x200e493c |
| 0106 | USB AF Output Level | 2 2 BCD 0000-0255 | 0x20481231 (+0x86) | 128 | 0-255 | 0x200e493c |
| 0107 | USB AF SQL | 0 1 BCD | 0x20481232 (+0x87) | 0 | 0-1 | 0x200e4274 |
| 0108 | USB AF Beep/Speech... Output | 0 1 BCD | 0x20481233 (+0x88) | 0 | 0-1 | 0x200e4274 |
| 0109 | USB IF Output Level | 2 2 BCD 0000-0255 | 0x20481234 (+0x89) | 128 | 0-255 | 0x200e493c |
| 0110 | LAN Output Select | 0 1 BCD | 0x20481235 (+0x8a) | 0 | 0-1 | 0x200e4274 |
| 0111 | LAN AF SQL | 0 1 BCD | 0x20481236 (+0x8b) | 1 | 0-1 | 0x200e4274 |
| 0112 | ACC MOD Level | 2 2 BCD 0000-0255 | 0x20481237 (+0x8c) | 128 | 0-255 | 0x200e4954 |
| 0113 | USB MOD Level | 2 2 BCD 0000-0255 | 0x20481238 (+0x8d) | 128 | 0-255 | 0x200e496c |
| 0114 | LAN MOD Level | 2 2 BCD 0000-0255 | 0x20481239 (+0x8e) | 128 | 0-255 | 0x200e4984 |
| 0115 | DATA OFF MOD | 0 1 BCD | 0x2048123a (+0x8f) | 2 | 0-5 | 0x200e4984 |
| 0116 | DATA MOD | 0 1 BCD | 0x2048123b (+0x90) | 1 | 0-5 | 0x200e4984 |
| 0117 | ACC SEND Output (144M) | 0 1 BCD | 0x2048123c (+0x91) | 1 | 0-1 | 0x200e4274 |
| 0118 | ACC SEND Output (430M) | 0 1 BCD | 0x2048123d (+0x92) | 1 | 0-1 | 0x200e4274 |
| 0119 | ACC SEND Output (1200M) | 0 1 BCD | 0x2048123e (+0x93) | 1 | 0-1 | 0x200e4274 |
| 0120 | USB SEND | 0 1 BCD | 0x2048123f (+0x94) | 0 | 0-4 | 0x200e47bc |
| 0121 | USB Keying (CW) | 0 1 BCD | 0x20481240 (+0x95) | 0 | 0-4 | 0x200e47e0 |
| 0122 | USB Keying (RTTY) | 0 1 BCD | 0x20481241 (+0x96) | 0 | 0-4 | 0x200e47f8 |
| 0123 | Inhibit Timer at USB Connection | 0 1 BCD | 0x20481242 (+0x97) | 1 | 0-1 | 0x200e4138 |
| 0124 | External Keypad (VOICE) | 0 1 BCD | 0x20481243 (+0x98) | 0 | 0-1 | 0x200e48c4 |
| 0125 | External Keypad (KEYER) | 0 1 BCD | 0x20481244 (+0x99) | 0 | 0-1 | 0x200e48f8 |
| 0126 | External Keypad (RTTY) | 0 1 BCD | 0x20481245 (+0x9a) | 0 | 0-1 | 0x200e4138 |
| 0127 | CI-V Transceive | 0 1 BCD | 0x20481248 (+0x9d) | 1 | 0-1 | 0x200e4640 |
| 0128 | USB/LAN...->REMOTE Transceive Address | 2 2 BCD 0000-0255 | 0x20481249 (+0x9e) | 0 | 0-223 | 0x200e4138 |
| 0129 | CI-V USB Port | 0 1 BCD | 0x2048124a (+0x9f) | 1 | 0-1 | 0x200e4644 |
| 0130 | CI-V USB Echo Back | 0 1 BCD | 0x2048124c (+0xa1) | 0 | 0-1 | 0x200e4668 |
| 0131 | CI-V DATA Echo Back | 0 1 BCD | 0x2048124e (+0xa3) | 0 | 0-1 | 0x200e4684 |
| 0132 | USB (B) Function | 0 1 BCD | 0x2048124f (+0xa4) | 0 | 0-2 | 0x200e4810 |
| 0133 | DATA Function | 0 1 BCD | 0x20481250 (+0xa5) | 3 | 0-4 | 0x200e4814 |
| 0134 | GPS Out | 0 1 BCD | 0x20481251 (+0xa6) | 0 | 0-1 | 0x200e4850 |
| 0135 | DV Data/GPS Out Baud Rate | 0 1 BCD | 0x20481252 (+0xa7) | 1 | 0-1 | 0x200e4854 |
| 0136 | RTTY Decode Baud Rate | 0 1 BCD | 0x20481253 (+0xa8) | 1 | 0-3 | 0x200e488c |
| 0137 | DHCP (Valid after Restart) | 0 1 BCD | 0x20481254 (+0xa9) | 1 | 0-1 | 0x200e4138 |
| 0138 | (unnamed) | 11 IP addr | 0x20481255 (+0xaa) | 192 | 0-255 | 0x200e4d48 |
| 0139 | (unnamed) | 13 IP addr | 0x20481255 (+0xaa) | 192 | 0-255 | 0x200e4d48 |
| 0140 | Subnet Mask (Valid after Restart) | 1 1 BCD (1-30) | 0x20481259 (+0xae) | 24 | 1-30 | 0x200e4d58 |
| 0141 | (unnamed) | 12 IP addr | 0x2048125a (+0xaf) | 0 | 0-255 | 0x200e4dbc |
| 0142 | (unnamed) | 14 IP addr | 0x2048125e (+0xb3) | 0 | 0-255 | 0x200e4138 |
| 0143 | (unnamed) | 14 IP addr | 0x20481262 (+0xb7) | 0 | 0-255 | 0x200e4138 |
| 0144 | (unnamed) | 17 network name | 0x20481266 (+0xbb) | 0x203e4814 (ptr) | 0-0 | 0x200e4138 |
| 0145 | Network Control (Valid after Restart) | 0 1 BCD | 0x20481275 (+0xca) | 0 | 0-1 | 0x200e4138 |
| 0146 | Power OFF Setting (for Remote Control) | 0 1 BCD | 0x20481276 (+0xcb) | 0 | 0-1 | 0x200e4138 |
| 0147 | Control Port (UDP) (Valid after Restart) | 18 UDP port | 0x20481277 (+0xcc) | 50001 | 1-65535 | 0x200e4138 |
| 0148 | Serial Port (UDP) (Valid after Restart) | 18 UDP port | 0x20481279 (+0xce) | 50002 | 1-65535 | 0x200e4138 |
| 0149 | Audio Port (UDP) (Valid after Restart) | 18 UDP port | 0x2048127b (+0xd0) | 50003 | 1-65535 | 0x200e4138 |
| 0150 | Internet Access Line (Valid after Restart) | 0 1 BCD | 0x2048127d (+0xd2) | 0 | 0-1 | 0x200e4138 |
| 0151 | (unnamed) | 15 text | 0x2048144c (+0x2a1) | 0x203e4824 (ptr) | 0-0 | 0x200e4dcc |
| 0152 | LCD Backlight | 2 2 BCD 0000-0255 | 0x20481598 (+0x3ed) | 128 | 0-255 | 0x200e4464 |
| 0153 | Display Type | 0 1 BCD | 0x20481599 (+0x3ee) | 0 | 0-1 | 0x200e4138 |
| 0154 | Display Font | 0 1 BCD | 0x2048159a (+0x3ef) | 0 | 0-1 | 0x200e4138 |
| 0155 | Meter Peak Hold | 0 1 BCD | 0x2048159b (+0x3f0) | 1 | 0-1 | 0x200e4138 |
| 0156 | Memory Name | 0 1 BCD | 0x2048159c (+0x3f1) | 1 | 0-1 | 0x200e4138 |
| 0157 | MN-Q Popup (MN OFF->ON) | 0 1 BCD | 0x2048159d (+0x3f2) | 1 | 0-1 | 0x200e4138 |
| 0158 | BW Popup (PBT) | 0 1 BCD | 0x2048159e (+0x3f3) | 1 | 0-1 | 0x200e4138 |
| 0159 | BW Popup (FIL) | 0 1 BCD | 0x2048159f (+0x3f4) | 1 | 0-1 | 0x200e4138 |
| 0160 | RX Call Sign Display | 0 1 BCD | 0x204815a0 (+0x3f5) | 1 | 0-3 | 0x200e4138 |
| 0161 | RX Position Indicator | 0 1 BCD | 0x204815a1 (+0x3f6) | 1 | 0-1 | 0x200e4138 |
| 0162 | RX Position Display | 0 1 BCD | 0x204815a2 (+0x3f7) | 1 | 0-2 | 0x200e4138 |
| 0163 | RX Position Display Timer | 0 1 BCD | 0x204815a3 (+0x3f8) | 1 | 0-4 | 0x200e4138 |
| 0164 | Reply Position Display | 0 1 BCD | 0x204815a4 (+0x3f9) | 1 | 0-1 | 0x200e4138 |
| 0165 | TX Call Sign Display | 0 1 BCD | 0x204815a5 (+0x3fa) | 1 | 0-2 | 0x200e4138 |
| 0166 | Scroll Speed | 0 1 BCD | 0x204815a6 (+0x3fb) | 1 | 0-1 | 0x200e4138 |
| 0167 | Screen Saver | 0 1 BCD | 0x204815a7 (+0x3fc) | 3 | 0-3 | 0x200e4998 |
| 0168 | Opening Message | 0 1 BCD | 0x204815a8 (+0x3fd) | 1 | 0-1 | 0x200e4138 |
| 0169 | Power ON Check | 0 1 BCD | 0x204815a9 (+0x3fe) | 1 | 0-1 | 0x200e4138 |
| 0170 | Latitude/Longitude | 0 1 BCD | 0x204815aa (+0x3ff) | 0 | 0-2 | 0x200e4138 |
| 0171 | Altitude/Distance | 0 1 BCD | 0x204815ab (+0x400) | 0 | 0-1 | 0x200e4138 |
| 0172 | Speed | 0 1 BCD | 0x204815ac (+0x401) | 0 | 0-2 | 0x200e4138 |
| 0173 | Temperature | 0 1 BCD | 0x204815ad (+0x402) | 0 | 0-1 | 0x200e4138 |
| 0174 | Barometric | 0 1 BCD | 0x204815ae (+0x403) | 0 | 0-3 | 0x200e4138 |
| 0175 | Rainfall | 0 1 BCD | 0x204815af (+0x404) | 0 | 0-1 | 0x200e4138 |
| 0176 | Wind Speed | 0 1 BCD | 0x204815b0 (+0x405) | 1 | 0-3 | 0x200e4138 |
| 0177 | Display Language | 0 1 BCD | 0x204815b1 (+0x406) | 0 | 0-1 | 0x200e4138 |
| 0178 | System Language | 0 1 BCD | 0x204815b2 (+0x407) | 0 | 0-1 | 0x200e4138 |
| 0179 | Date | 6 date | (computed) | 0 | 0-0 | 0x200e4138 |
| 0180 | Time | 4 time | (computed) | 0 | 0-0 | 0x200e4138 |
| 0181 | NTP Function | 0 1 BCD | 0x204815b3 (+0x408) | 1 | 0-1 | 0x200e44a0 |
| 0182 | (unnamed) | 16 NTP server text | 0x204815b4 (+0x409) | 0x203e4778 (ptr) | 0-0 | 0x200e44c8 |
| 0183 | GPS Time Correct | 0 1 BCD | 0x204815f4 (+0x449) | 1 | 0-1 | 0x200e4138 |
| 0184 | UTC Offset | 5 UTC offset | 0x204815f5 (+0x44a) | 0 | 65368-168 | 0x200e44d0 |
| 0185 | Separator/Decimal | 0 1 BCD | 0x20481715 (+0x56a) | 0 | 0-2 | 0x200e4138 |
| 0186 | Date | 0 1 BCD | 0x20481716 (+0x56b) | 0 | 0-2 | 0x200e4138 |
| 0187 | Scope during Tx (CENTER Type) | 0 1 BCD | 0x204815fa (+0x44f) | 1 | 0-1 | 0x200e4138 |
| 0188 | Max Hold | 0 1 BCD | 0x204815fb (+0x450) | 1 | 0-2 | 0x200e4e6c |
| 0189 | CENTER Type Display | 0 1 BCD | 0x20481600 (+0x455) | 0 | 0-2 | 0x200e42a4 |
| 0190 | Marker Position (FIX Type/SCROLL Type) | 0 1 BCD | 0x20481601 (+0x456) | 1 | 0-1 | 0x200e42e8 |
| 0191 | VBW | 0 1 BCD | 0x2048160b (+0x460) | 0 | 0-1 | 0x200e4138 |
| 0192 | Averaging | 0 1 BCD | 0x2048160c (+0x461) | 0 | 0-3 | 0x200e4138 |
| 0193 | Waveform Type | 0 1 BCD | 0x204815fc (+0x451) | 0 | 0-1 | 0x200e4138 |
| 0194 | Waveform Color (Current) | 10 colour RGB | 0x20481602 (+0x457) | 172 | 0-255 | 0x200e4138 |
| 0195 | Waveform Color (Line) | 10 colour RGB | 0x20481605 (+0x45a) | 56 | 0-255 | 0x200e4138 |
| 0196 | Waveform Color (Max Hold) | 10 colour RGB | 0x20481608 (+0x45d) | 45 | 0-255 | 0x200e4138 |
| 0197 | Waterfall Display | 0 1 BCD | 0x204815fd (+0x452) | 1 | 0-1 | 0x200e4138 |
| 0198 | Waterfall Speed | 0 1 BCD | 0x204815ff (+0x454) | 1 | 0-2 | 0x200e431c |
| 0199 | Waterfall Size (Expand Screen) | 0 1 BCD | 0x2048160d (+0x462) | 1 | 0-2 | 0x200e4138 |
| 0200 | Waterfall Peak Color Level | 0 1 BCD | 0x204815fe (+0x453) | 7 | 0-7 | 0x200e4138 |
| 0201 | Waterfall Marker Auto-hide | 0 1 BCD | 0x2048160e (+0x463) | 1 | 0-1 | 0x200e4138 |
| 0202 |  (144M) No.1 | 8 scope edge pair | 0x2048160f (+0x464) | 0 | 144000000-147995000 | 0x200e4344 |
| 0203 |  (144M) No.2 | 8 scope edge pair | 0x20481617 (+0x46c) | 0 | 144000000-147995000 | 0x200e4344 |
| 0204 |  (144M) No.3 | 8 scope edge pair | 0x2048161f (+0x474) | 0 | 144000000-147995000 | 0x200e4344 |
| 0205 |  (430M) No.1 | 8 scope edge pair | 0x2048162f (+0x484) | 0 | 430000000-449995000 | 0x200e4344 |
| 0206 |  (430M) No.2 | 8 scope edge pair | 0x20481637 (+0x48c) | 0 | 430000000-449995000 | 0x200e4344 |
| 0207 |  (430M) No.3 | 8 scope edge pair | 0x2048163f (+0x494) | 0 | 430000000-449995000 | 0x200e4344 |
| 0208 |  (1200M) No.1 | 8 scope edge pair | 0x2048164f (+0x4a4) | 0 | 1240000000-1299995000 | 0x200e4344 |
| 0209 |  (1200M) No.2 | 8 scope edge pair | 0x20481657 (+0x4ac) | 0 | 1240000000-1299995000 | 0x200e4344 |
| 0210 |  (1200M) No.3 | 8 scope edge pair | 0x2048165f (+0x4b4) | 0 | 1240000000-1299995000 | 0x200e4344 |
| 0211 | FFT Scope Waveform Type | 0 1 BCD | 0x2048166f (+0x4c4) | 1 | 0-1 | 0x200e4138 |
| 0212 | FFT Scope Waveform Color | 10 colour RGB | 0x20481670 (+0x4c5) | 51 | 0-255 | 0x200e4138 |
| 0213 | FFT Scope Waterfall Display | 0 1 BCD | 0x20481673 (+0x4c8) | 1 | 0-1 | 0x200e4138 |
| 0214 | Oscilloscope Waveform Color | 10 colour RGB | 0x20481674 (+0x4c9) | 0 | 0-255 | 0x200e4138 |
| 0215 | (unnamed) | 2 2 BCD 0000-0255 | 0x20481679 (+0x4ce) | 128 | 0-255 | 0x200e4274 |
| 0216 | Auto Monitor | 0 1 BCD | 0x20481677 (+0x4cc) | 1 | 0-1 | 0x200e4274 |
| 0217 | Repeat Time | 0 1 BCD | 0x20481678 (+0x4cd) | 5 | 1-15 | 0x200e4138 |
| 0218 | Number Style | 0 1 BCD | 0x20481684 (+0x4d9) | 0 | 0-4 | 0x200e4138 |
| 0219 | Count Up Trigger | 0 1 BCD | 0x20481685 (+0x4da) | 2 | 1-8 | 0x200e4138 |
| 0220 | Present Number | 3 2 BCD u16 | 0x20481686 (+0x4db) | 1 | 1-9999 | 0x200e48bc |
| 0221 | Side Tone Level | 2 2 BCD 0000-0255 | 0x204815f7 (+0x44c) | 128 | 0-255 | 0x200e4418 |
| 0222 | Side Tone Level Limit | 0 1 BCD | 0x204815f8 (+0x44d) | 1 | 0-1 | 0x200e4418 |
| 0223 | Keyer Repeat Time | 0 1 BCD | 0x20481688 (+0x4dd) | 2 | 1-60 | 0x200e4138 |
| 0224 | Dot/Dash Ratio | 0 1 BCD | 0x20481689 (+0x4de) | 30 | 28-45 | 0x200e48c0 |
| 0225 | Rise Time | 0 1 BCD | 0x2048168a (+0x4df) | 1 | 0-3 | 0x200e4274 |
| 0226 | Paddle Polarity | 0 1 BCD | 0x2048168b (+0x4e0) | 0 | 0-1 | 0x200e4138 |
| 0227 | Key Type | 0 1 BCD | 0x2048168c (+0x4e1) | 2 | 0-2 | 0x200e4138 |
| 0228 | MIC Up/Down Keyer | 0 1 BCD | 0x2048168d (+0x4e2) | 0 | 0-1 | 0x200e4138 |
| 0229 | RTTY FFT Scope Averaging | 0 1 BCD | 0x2048168e (+0x4e3) | 0 | 0-3 | 0x200e4138 |
| 0230 | RTTY FFT Scope Waveform Color | 10 colour RGB | 0x2048168f (+0x4e4) | 51 | 0-255 | 0x200e4138 |
| 0231 | RTTY Decode USOS | 0 1 BCD | 0x20481692 (+0x4e7) | 1 | 0-1 | 0x200e4274 |
| 0232 | RTTY Decode New Line Code | 0 1 BCD | 0x20481693 (+0x4e8) | 0 | 0-1 | 0x200e4138 |
| 0233 | RTTY TX USOS | 0 1 BCD | 0x20481694 (+0x4e9) | 1 | 0-1 | 0x200e4138 |
| 0234 | RTTY Displayed Characters during Tx (Satellite) | 0 1 BCD | 0x20481695 (+0x4ea) | 1 | 0-1 | 0x200e4138 |
| 0235 | RTTY Font Color (Receive) | 10 colour RGB | 0x20481699 (+0x4ee) | 128 | 0-255 | 0x200e4138 |
| 0236 | RTTY Font Color (Transmit) | 10 colour RGB | 0x2048169c (+0x4f1) | 255 | 0-255 | 0x200e4138 |
| 0237 | Decode Log | 0 1 BCD | 0x2048169f (+0x4f4) | 0 | 0-1 | 0x200e4138 |
| 0238 | File Type | 0 1 BCD | 0x204816a0 (+0x4f5) | 0 | 0-1 | 0x200e4138 |
| 0239 | Time Stamp | 0 1 BCD | 0x20481696 (+0x4eb) | 1 | 0-1 | 0x200e4138 |
| 0240 | Time Stamp (Time) | 0 1 BCD | 0x20481697 (+0x4ec) | 0 | 0-1 | 0x200e4138 |
| 0241 | Time Stamp (Frequency) | 0 1 BCD | 0x20481698 (+0x4ed) | 1 | 0-1 | 0x200e4138 |
| 0242 | TX REC Audio | 0 1 BCD | 0x2048167b (+0x4d0) | 0 | 0-1 | 0x200e4138 |
| 0243 | RX REC Condition | 0 1 BCD | 0x2048167c (+0x4d1) | 1 | 0-1 | 0x200e4138 |
| 0244 | File Split | 0 1 BCD | 0x2048167d (+0x4d2) | 1 | 0-1 | 0x200e4138 |
| 0245 | REC Operation | 0 1 BCD | 0x2048167e (+0x4d3) | 1 | 0-1 | 0x200e4410 |
| 0246 | PTT Auto REC | 0 1 BCD | 0x2048167f (+0x4d4) | 0 | 0-1 | 0x200e4138 |
| 0247 | PRE-REC for PTT Auto REC | 0 1 BCD | 0x20481680 (+0x4d5) | 2 | 0-3 | 0x200e4138 |
| 0248 | Skip Time | 0 1 BCD | 0x20481683 (+0x4d8) | 2 | 0-3 | 0x200e4138 |
| 0249 | SCAN Speed | 0 1 BCD | 0x204816a1 (+0x4f6) | 1 | 0-1 | 0x200e4138 |
| 0250 | SCAN Resume | 0 1 BCD | 0x204816a2 (+0x4f7) | 1 | 0-1 | 0x200e4138 |
| 0251 | Pause Timer | 0 1 BCD | 0x204816a3 (+0x4f8) | 4 | 0-10 | 0x200e4138 |
| 0252 | Resume Timer | 0 1 BCD | 0x204816a4 (+0x4f9) | 2 | 0-6 | 0x200e4138 |
| 0253 | Temporary Skip Timer | 0 1 BCD | 0x204816a5 (+0x4fa) | 0 | 0-4 | 0x200e4e70 |
| 0254 | MAIN DIAL Operation (SCAN) | 0 1 BCD | 0x204816a6 (+0x4fb) | 1 | 0-1 | 0x200e4138 |
| 0255 | GPS Select | 0 1 BCD | 0x20481717 (+0x56c) | 1 | 0-2 | 0x200e514c |
| 0256 | GPS Receiver Baud Rate | 0 1 BCD | 0x20481718 (+0x56d) | 1 | 0-1 | 0x200e4138 |
| 0257 | (unnamed) | 23 position | 0x20480fbf (+-0x1ec) | 0 | 0-0 | 0x200e4138 |
| 0258 | GPS TX Mode | 0 1 BCD | 0x2048171a (+0x56f) | 0 | 0-2 | 0x200e5114 |
| 0259 | (unnamed) | 15 text | 0x20480fe9 (+-0x1c2) | 0x203e5668 (ptr) | 0-0 | 0x200e4138 |
| 0260 | TX FORMAT | 0 1 BCD | 0x20480fe8 (+-0x1c3) | 0 | 0-3 | 0x200e5150 |
| 0261 | (unnamed) | 0 1 BCD | 0x20481022 (+-0x189) | 0 | 0-3 | 0x200e5150 |
| 0262 | Symbol No.1 | 22 APRS symbol | (computed) | 0 | 0-0 | 0x200e5150 |
| 0263 | Symbol No.2 | 22 APRS symbol | (computed) | 0 | 0-0 | 0x200e5150 |
| 0264 | Symbol No.3 | 22 APRS symbol | (computed) | 0 | 0-0 | 0x200e5150 |
| 0265 | Symbol No.4 | 22 APRS symbol | (computed) | 0 | 0-0 | 0x200e5150 |
| 0266 | SSID | 0 1 BCD | 0x20481021 (+-0x18a) | 0 | 0-42 | 0x200e5150 |
| 0267 | Comment | 0 1 BCD | 0x2048102b (+-0x180) | 0 | 0-3 | 0x200e5150 |
| 0268 | (unnamed) | 15 text | 0x2048102c (+-0x17f) | 0x203e47bc (ptr) | 0-0 | 0x200e4138 |
| 0269 | (unnamed) | 15 text | 0x20481057 (+-0x154) | 0x203e47bc (ptr) | 0-0 | 0x200e4138 |
| 0270 | (unnamed) | 15 text | 0x20481082 (+-0x129) | 0x203e47bc (ptr) | 0-0 | 0x200e4138 |
| 0271 | (unnamed) | 15 text | 0x204810ad (+-0xfe) | 0x203e47bc (ptr) | 0-0 | 0x200e4138 |
| 0272 | Time Stamp | 0 1 BCD | 0x204810dd (+-0xce) | 0 | 0-2 | 0x200e5150 |
| 0273 | Altitude | 0 1 BCD | 0x204810de (+-0xcd) | 0 | 0-1 | 0x200e5150 |
| 0274 | Data Extension | 0 1 BCD | 0x204810d8 (+-0xd3) | 0 | 0-2 | 0x200e5150 |
| 0275 | Power | 0 1 BCD | 0x204810d9 (+-0xd2) | 0 | 0-9 | 0x200e5150 |
| 0276 | Height | 0 1 BCD | 0x204810da (+-0xd1) | 0 | 0-9 | 0x200e5150 |
| 0277 | Gain | 0 1 BCD | 0x204810db (+-0xd0) | 0 | 0-9 | 0x200e5150 |
| 0278 | Directivity | 0 1 BCD | 0x204810dc (+-0xcf) | 0 | 0-8 | 0x200e5150 |
| 0279 | (unnamed) | 15 text | 0x204810df (+-0xcc) | 0x203e4838 (ptr) | 0-0 | 0x200e4138 |
| 0280 | Data Type | 0 1 BCD | 0x204810e8 (+-0xc3) | 0 | 0-1 | 0x200e5150 |
| 0281 | Symbol | 22 APRS symbol | (computed) | 0 | 0-0 | 0x200e5150 |
| 0282 | (unnamed) | 15 text | 0x204810eb (+-0xc0) | 0x203e47bc (ptr) | 0-0 | 0x200e4138 |
| 0283 | (unnamed) | 23 position | 0x20481116 (+-0x95) | 0 | 0-0 | 0x200e4138 |
| 0284 | Data Extension | 0 1 BCD | 0x20481126 (+-0x85) | 0 | 0-2 | 0x200e5150 |
| 0285 | course | 3 2 BCD u16 | 0x20481122 (+-0x89) | 0 | 0-360 | 0x200e5150 |
| 0286 | speed | 3 2 BCD u16 | 0x20481124 (+-0x87) | 0 | 0-9990 | 0x200e5150 |
| 0287 | Power | 0 1 BCD | 0x20481127 (+-0x84) | 0 | 0-9 | 0x200e5150 |
| 0288 | Height | 0 1 BCD | 0x20481128 (+-0x83) | 0 | 0-9 | 0x200e5150 |
| 0289 | Gain | 0 1 BCD | 0x20481129 (+-0x82) | 0 | 0-9 | 0x200e5150 |
| 0290 | Directivity | 0 1 BCD | 0x2048112a (+-0x81) | 0 | 0-8 | 0x200e5150 |
| 0291 | SSID | 0 1 BCD | 0x2048112b (+-0x80) | 0 | 0-42 | 0x200e5150 |
| 0292 | Time Stamp | 0 1 BCD | 0x2048112c (+-0x7f) | 1 | 1-2 | 0x200e5150 |
| 0293 | (unnamed) | 15 text | 0x2048112d (+-0x7e) | 0x203e4838 (ptr) | 0-0 | 0x200e4138 |
| 0294 | Data Type | 0 1 BCD | 0x20481136 (+-0x75) | 0 | 0-1 | 0x200e5150 |
| 0295 | Symbol | 22 APRS symbol | (computed) | 0 | 0-0 | 0x200e5150 |
| 0296 | (unnamed) | 15 text | 0x20481139 (+-0x72) | 0x203e47bc (ptr) | 0-0 | 0x200e4138 |
| 0297 | (unnamed) | 23 position | 0x20481164 (+-0x47) | 0 | 0-0 | 0x200e4138 |
| 0298 | Data Extension | 0 1 BCD | 0x20481174 (+-0x37) | 0 | 0-2 | 0x200e5150 |
| 0299 | course | 3 2 BCD u16 | 0x20481170 (+-0x3b) | 0 | 0-360 | 0x200e5150 |
| 0300 | speed | 3 2 BCD u16 | 0x20481172 (+-0x39) | 0 | 0-9990 | 0x200e5150 |
| 0301 | Power | 0 1 BCD | 0x20481175 (+-0x36) | 0 | 0-9 | 0x200e5150 |
| 0302 | Height | 0 1 BCD | 0x20481176 (+-0x35) | 0 | 0-9 | 0x200e5150 |
| 0303 | Gain | 0 1 BCD | 0x20481177 (+-0x34) | 0 | 0-9 | 0x200e5150 |
| 0304 | Directivity | 0 1 BCD | 0x20481178 (+-0x33) | 0 | 0-8 | 0x200e5150 |
| 0305 | SSID | 0 1 BCD | 0x20481179 (+-0x32) | 0 | 0-42 | 0x200e5150 |
| 0306 | Symbol | 22 APRS symbol | (computed) | 0 | 0-0 | 0x200e5150 |
| 0307 | SSID | 0 1 BCD | 0x2048117b (+-0x30) | 0 | 0-42 | 0x200e5150 |
| 0308 | (unnamed) | 15 text | 0x2048117e (+-0x2d) | 0x203e47bc (ptr) | 0-0 | 0x200e4138 |
| 0309 | Time Stamp | 0 1 BCD | 0x204811a9 (+-0x2) | 1 | 0-2 | 0x200e5150 |
| 0310 | GPS Sentence | 0 1 BCD | 0x2048171b (+0x570) | 0 | 0-1 | 0x200e5154 |
| 0311 | GPS Sentence | 0 1 BCD | 0x2048171c (+0x571) | 1 | 0-1 | 0x200e5154 |
| 0312 | GPS Sentence | 0 1 BCD | 0x2048171d (+0x572) | 0 | 0-1 | 0x200e5154 |
| 0313 | GPS Sentence | 0 1 BCD | 0x2048171e (+0x573) | 0 | 0-1 | 0x200e5154 |
| 0314 | GPS Sentence | 0 1 BCD | 0x2048171f (+0x574) | 0 | 0-1 | 0x200e5154 |
| 0315 | GPS Sentence | 0 1 BCD | 0x20481720 (+0x575) | 0 | 0-1 | 0x200e5154 |
| 0316 | (unnamed) | 15 text | 0x20480fd4 (+-0x1d7) | 0x203e47e8 (ptr) | 0-0 | 0x200e4138 |
| 0317 | Alarm Area (Group) | 20 alarm group | 0x20480fd2 (+-0x1d9) | 250 | 80-86 | 0x200e516c |
| 0318 | Alarm Area (RX/Memory) | 0 1 BCD | 0x20481719 (+0x56e) | 2 | 0-2 | 0x200e5184 |
| 0319 | GPS Auto TX | 0 1 BCD | 0x20481721 (+0x576) | 0 | 0-8 | 0x200e5148 |
| 0320 | DTMF Speed | 0 1 BCD | 0x20481722 (+0x577) | 0 | 0-3 | 0x200e4138 |
| 0321 | (generic setting id 0x15) | 2 BCD 0000-0255 | via 0x2009d098 | | | |
| 0322 | (generic setting id 0x18) | 1 BCD | via 0x2009d098 | | | |
| 0323 | (generic setting id 0x1b) | 2 BCD 0000-0255 | via 0x2009d098 | | | |
| 0324 | (generic setting id 0x16) | 2 BCD 0000-0255 | via 0x2009d098 | | | |
| 0325 | (generic setting id 0x19) | 1 BCD | via 0x2009d098 | | | |
| 0326 | (generic setting id 0x1c) | 2 BCD 0000-0255 | via 0x2009d098 | | | |
| 0327 | (generic setting id 0x17) | 2 BCD 0000-0255 | via 0x2009d098 | | | |
| 0328 | (generic setting id 0x1a) | 1 BCD | via 0x2009d098 | | | |
| 0329 | (generic setting id 0x1d) | 2 BCD 0000-0255 | via 0x2009d098 | | | |
| 0330 | (generic setting id 0x34) | 1 BCD | via 0x2009d098 | | | |
| 0331 | (generic setting id 0x35) | 1 BCD | via 0x2009d098 | | | |
| 0332 | (generic setting id 0x4) | 1 BCD | via 0x2009d098 | | | |
| 0333 | (generic setting id 0x7) | 2 BCD 0000-0255 | via 0x2009d098 | | | |
| 0334 | (generic setting id 0x5) | 1 BCD | via 0x2009d098 | | | |
| 0335 | (generic setting id 0x8) | 2 BCD 0000-0255 | via 0x2009d098 | | | |
| 0336 | (generic setting id 0x6) | 1 BCD | via 0x2009d098 | | | |
| 0337 | (generic setting id 0x9) | 2 BCD 0000-0255 | via 0x2009d098 | | | |
| 0338 | (unnamed) | 0 1 BCD | 0x20481723 (+0x578) | 1 | 0-1 | 0x200e4138 |
| 0339 | (unnamed) | 0 1 BCD | 0x20481724 (+0x579) | 1 | 0-2 | 0x200e4138 |
| 0340 | Home CH Beep | 0 1 BCD | 0x204811da (+0x2f) | 1 | 0-1 | 0x200e4138 |
| 0341 | PTT Port Function | 0 1 BCD | 0x20481730 (+0x585) | 1 | 0-1 | 0x200e4138 |
| 0342 | RX Picture Indicator | 0 1 BCD | 0x2048172f (+0x584) | 1 | 0-1 | 0x200e4138 |
| 0343 | [VOX/BK-IN] Key | 0 1 BCD | 0x2048121d (+0x72) | 0 | 0-8 | 0x200e4138 |
| 0344 | [AUTOTUNE/AFC] Key | 0 1 BCD | 0x2048121e (+0x73) | 0 | 0-14 | 0x200e4138 |
| 0345 | [TONE/RX>CS] Key | 0 1 BCD | 0x2048121f (+0x74) | 1 | 0-5 | 0x200e4138 |
| 0346 | [UP] Key | 0 1 BCD | 0x20481220 (+0x75) | 3 | 0-27 | 0x200e4138 |
| 0347 | [DN] Key | 0 1 BCD | 0x20481221 (+0x76) | 4 | 0-27 | 0x200e4138 |
| 0348 |  (144M) No.4 | 8 scope edge pair | 0x20481627 (+0x47c) | 0 | 144000000-147995000 | 0x200e4344 |
| 0349 |  (430M) No.4 | 8 scope edge pair | 0x20481647 (+0x49c) | 0 | 430000000-449995000 | 0x200e4344 |
| 0350 |  (1200M) No.4 | 8 scope edge pair | 0x20481667 (+0x4bc) | 0 | 1240000000-1299995000 | 0x200e4344 |
| 0351 | Repeater Monitor Timer (Japan) | 0 1 BCD | 0x204816f4 (+0x549) | 0 | 0-3 | 0x200e4ec8 |

## 11. SQ6EMM v14: what changes in CI-V

Byte diff of `out_v14/main.bin` against E1.50: in the CI-V code, 7 sites change, all of them hooks into new
code past the end of the stock image (0x2040xxxx) [C]:

| Site | E1.50 | v14 | Effect |
|---|---|---|---|
| 0x2000fa58 | `civ_dispatch` prologue | `b 0x2040f150` (`v14_civ_dispatch_hook`) | Runs before every command (below), then executes the original prologue and continues at 0x2000fa5c |
| 0x200100b0, 0x200100d8, 0x20010100, 0x20010128 | `bl civ_put_freq_bcd` (00 transceive, 4 ports) | `bl 0x2040efbc` | Transceive frequency sent as **RF** when a transverter is active on the selected band, **6 BCD bytes** (IC-905 style) |
| 0x2001a240 | tail of `03` read | `b 0x2040efbc` | `03` reads the RF frequency, 6 bytes when translated |
| 0x2001d67c | tail of `25` read | `b 0x2040efd0` | `25` reads RF (MAIN, band 0 forced) |

`v14_civ_dispatch_hook` [C]:
- cmd `00` or `05` with 5 or 6 data bytes: `v14_civ_bcd_rf_to_if` parses the RF frequency, BCD LSB first, and
  rewrites it in place as the IF of the selected band's transverter. For a 6-byte frame it shortens the frame
  length by 1 and writes FD at data+5. The stock handler then sees a normal 5-byte IF frequency, and its table
  limit (max 5) is never hit.
- cmd `25` with sub 00/01 and 6 or 7 bytes: the same translation, with band 0 (MAIN).
- cmd **`1D` (new, private)**: handled entirely in v14 code. Then the frame length is zeroed and the hook
  **returns straight to `civ_poll_mailboxes`**, so stock dispatch never runs (verifier, 0x2040f214-0x2040f228).
  As a result `1D` bypasses every stock gate: standby, 0x2047f031 bit4, Access Point, adjust mode and the
  busy check [C]. The sub-command details below were not re-verified.
  - `1D 00` reads, or `1D 00 nn` sets, the global TRV index 0-8 (0 = off; 1-8 only when entry n is configured).
  - `1D 03` reads, or `1D 03 bb nn` sets, the per-receiver (MAIN/SUB) TRV index (v14_trv_state +0xc/+0xd).
  - `1D 01 nn` reads TRV entry n as nn plus two 5-byte BCD values. `1D 01 nn <5 BCD a> <5 BCD b>` writes it:
    a <= 990,000,000, b*1000 must fall in a 9700 band (0x20025818), and both zero clears the entry.
  - `1D 02` returns `02` and a status byte (dirty flag 0x2040a440 shows as 0x10).
  - After a set: 0x2040df30 (save) runs, 0x204105fd gets bit6, and FB is returned.
  - The units of a and b (probably RF start and LO in kHz) are [I].
- Menu descriptors 0x30-0x32 (TX Delay 144M/430M/1200M) have max 5 -> **13**, with a new option list
  (OFF, 10-30 ms, 40, 50, 75, 100, 150, 200, 250, 300 ms) [C]. So in v14, `1A 05 0038`-`0040` accept 00-13.
- Other v14 diffs touch the CI-V path indirectly: 0x20025bd4 and 0x200261b8 (band/frequency range functions
  used by frequency validation) are hooked [C site; cross-ref: band-plan study].
- The command and handler tables, the `1A 05` table and all handler bodies are byte-identical. Every TRV term
  is added by the hooks above.

## 12. Across the 31 official versions

From fwdiff-b's `civ_handlers.json` (all versions) and my scan of the `1A 05` index function [C]:

| Version | Table slots | New | `1A 05` items accepted |
|---|---|---|---|
| 1.02-1.06 | 188 | - | 0001-0339 (`cmp 0x154; bhs`) |
| 1.10-1.13 | 188 | - | 0001-0340 (`cmp 0x154; bhi`): 0340 Home CH Beep |
| 1.20-1.24 | 189 | `1A 0B` Picture TX | 0001-0342 (`0x156; bhi`): 0341 PTT Port Function, 0342 RX Picture Indicator |
| 1.30-1.32 | 190 | `27 20` marker position | 0001-0350 (`0x15e; bhi`): 0343-0347 key customise, 0348-0350 4th fixed edges (144/430/1200) |
| 1.40-1.44 | 191 | `1A 0C` RPT MONI | 0001-0351 (`0x160; bhs`): 0351 Repeater Monitor Timer (Japan) |
| 1.50 | 192 | `1A D7` MAC Write | 0001-0351 |

*Verifier correction:* the original table read every compare as "limit - 1" and gave 339/341/349/351. The
branch after the compare changes from `bhs` to `bhi` in 1.10 and back to `bhs` in 1.40, and the table lengths
agree with the corrected limits: 339, 340, 342, 350 and 351 entries (counted up to the password strings that
follow each table, in fwdiff-b's decoded images). Labels of the new items were read from each version's own
menu descriptors (1.13, 1.24, 1.32, 1.40) [C]. Slot counts 188/189/190/191/192 re-checked on all 31 images [C].

Nothing was ever removed, and E and J have the same set. The item ranges above are read from code (compare,
branch, table length and descriptor labels). Handler bodies that changed
are listed in fwdiff-b's draft (for example, `00`/`05` changed at 1.32, which matches the satellite-tracking
fix).

## 13. Globals and structures (summary; full list in the JSON)

| Address | Name | Layout / meaning | Tag |
|---|---|---|---|
| 0x20410054 | `civ_ctx` | +0 power-on req, +1 power-off req, +2 frame len, +3 reply ready, +4 REMOTE transceive bits (0x80 freq->00, 0x10 freq->addr, 0x20 mode->00, 0x08 mode->addr), +5 bit7 suppress transceive, +6 source (0 REMOTE, 1 LAN, 2 DATA, 3 USB, FF idle), +7 init, +8 LAN scope requester, +0xb last DV status sent, +0xc last TX status sent, +0x11..0x14 requester address per source, +0x15.. fast-data lengths | C |
| 0x204170b0 / 0x204172f8 / 0x20417540 / 0x20417788 | mailboxes 0/3/2/1 | +0 ready, +1..0x80 frame, +0x81 len, +0x82 reply, +0x102 reply len, +0x103-0x109 output enables, +0x10a-0x11c pending flags, +0x11d.. per-class frame buffers (freq +0x11d, mode +0x126, TX +0x12c, calls +0x133, msg +0x15f, status +0x185, position +0x18c, object +0x1c7, fast data +0x201), USB +0x243-0x247 scope and baud, LAN +0x24f scope, +0x252 2x0x1db scope queues | C |
| 0x20417d92 | `civ_rx_frame` | [0] sender, [1] cmd, [2] sub, [3..] data | C |
| 0x20417e12 | `civ_reply_buf` | reply under construction | C |
| 0x2041006e | `civ_remote_drv` | REMOTE driver state (index, retries, echo byte, tx flags at +0xb) | C |
| 0x20418198 / 0x20418217 | REMOTE rx / tx buffers | | C |
| 0x20418298 | `civ_usb_drv` | USB driver state, 0x360 per port | C |
| 0x20418000 | `civ_data_drv` | DATA driver state | I |
| 0x204811ab | `settings` | SET-menu block; CI-V fields +0x9b-+0xa5 | C |
| 0x2047f032 | `radio_flags` | bit1 satellite, bit3 selected band | C |
| 0x2047f031 bit4 (byte 0) | ? | blocks all CI-V commands and transceive | U |
| 0x2047f2f8[2] | `dv_gw_mode` | 0 normal, 1 Access Point, 2 Terminal (from the mode-popup handlers at 0x202f2aa8) | C |
| 0x204114a0+5 | `gw_band` (was `tx_band`) | band whose DV gateway mode gates dispatch and broadcast acceptance; written by the gateway-mode setter 0x2021b834 (band argument) and 0x2021de30 (band with nonzero mode). Not the TX band | C (writers), I (exact semantics) |
| 0x2041039a | `power_state` | 1 / 4 standby, 2 on | C (values), I (1 vs 4) |
| 0x2041061b | `svc_adjust_mode` | 1 in adjust mode (set by service request 1/0xa, 4 by requests 6-9, 0 by 2/3/5) | C |
| 0x20410669 | `svc_request_code` | written by `svc_request` | C |
| 0x20482a55 + band*0x49 | per-band block | bit0 = blank memory channel [I]; +0x93+3*band bit2 VFO B selected [I] | I |
| 0x20482a53[band] | per-band flag | gates modes and frequency set (memory/call mode?) | U |
| 0x2041063c[2] | `band_freq_hz` | MAIN/SUB frequency | C |
| 0x2041061c/0x2041061e/0x20410620 [2] | AF / RF / SQL levels | | C |
| 0x204105fa bit7 | transmitting | | C |
| 0x2030e7a0[screen] | screen attribute table | bit1 CI-V lock, bit2 save-lock, bit3 busy-lock (`civ_set_busy_check`) | C (use), I (names) |

## 14. Constants and limits

- Command range 00-0x28, with 0x12 and 0x1D unassigned in stock. Commands >= 0xF0 are silently ignored.
- At most 0x80 stored bytes per frame (sender through last data byte). LAN payload at most 0x100 per packet.
- `1A 05`: items 0001-0351 (0x15F entries). Data length 3-66 for the set form, 2 for the read.
- `1A 00` set length 4-67, `1A 07` set length 3-106 (satellite memory), `17` CW message 1-30 characters,
  `22 00` DV data 1-60 bytes, `1F 01` 8-24 bytes, `1F 02` 1-20 bytes, `23 02` 15 bytes, `1E 03` 2-12 bytes.
- REMOTE collision retries: 5. Back-off reload value: 5, or pseudo-random 9-20 (see section 4). OVF latch: 50 ticks.
- USB scope output requires baud index 5 (115200). The USB echo ring holds 80 bytes.
- 1A E6 window: 0xCE bytes, 1-16 bytes per access.
- Service passwords: `SX-3913 DV Check` (16), `SX-3913 MAC Write` (17), `SX-3913 Adjust` (14).
- Power-on causes recorded by `18 00`/`18 01` (0x2041065b): REMOTE 3, DATA 4, LAN 5, USB 6.

## 15. Functions

Core and driver functions (every command handler is in the section 7 table, and all of them are in the JSON):

| Address | Name | Role | Tag |
|---|---|---|---|
| 0x2000e634 | `civ_init` | Clears civ_ctx, scratch 0x20417e94/0x20417f1c, per-port output enables and pending flags | [C] |
| 0x2000e760 | `civ_lan_mailbox_reset` | Resets LAN mailbox incl. scope queues (2 x 0x1db at +0x252) | [C] |
| 0x2000e854 | `civ_data_mailbox_reset_tx` | Clears DATA-port pending/transceive flags | [C] |
| 0x2000e8c0 | `civ_usb_mailbox_reset_tx` | Clears USB-port pending/transceive flags | [C] |
| 0x2000e938 | `civ_remote_mailbox_reset_tx` | Clears REMOTE pending flags and 0x20410058 bits | [C] |
| 0x2000e9b0 | `civ_reset_all_mailboxes` | Clears ready flags of mailboxes and their tx state | [C] |
| 0x2000ea0c | `civ_register_setting_hooks` | Registers setting ids 0x3401b-0x34023 with 0x20051ce4 (CI-V settings change notifications) | [I] |
| 0x2000ea98 | `civ_take_pending_0x204105fb_bit1` | Consumes 0x204105fb bit1 and calls 0x200fb700 | [U] |
| 0x2000eac4 | `civ_take_pending_and_notify` | Wrapper calling 0x2000bb58(2,0) when pending | [U] |
| 0x2000eaec | `civ_set_transceive_suppress` | 0x20410059 bit7 = on: suppresses frequency/mode transceive | [C] |
| 0x2000eb00 | `civ_notify_freq_changed` | Marks 00 transceive pending on all ports (selected band only; REMOTE dest 00 vs USB/LAN->REMOTE addr by source) | [C] |
| 0x2000ebac | `civ_notify_freq_changed_if_visible` | Checks 0x200e8f98(band) then civ_notify_freq_changed | [C] |
| 0x2000ebd4 | `civ_notify_mode_changed` | Same as freq notifier for 01 (mode) transceive | [C] |
| 0x2000ec80 | `civ_notify_mode_changed_if_visible` | Checks 0x200e8f98(band) then civ_notify_mode_changed | [C] |
| 0x2000eca8 | `civ_mark_dprs_pending_a` | Marks D-PRS/GPS output pending on all ports (called from 0x2020a09c) | [I] |
| 0x2000ed14 | `civ_mark_dprs_pending_b` | Marks D-PRS/GPS output pending (called from 0x20210780) | [I] |
| 0x2000ed80 | `civ_dv_status_change_poll` | Compares DV RX status (0x2021b18c) with last sent (civ_ctx+0xb); marks 20 02 output pending on ports that enabled it | [C] |
| 0x2000ef3c | `civ_mark_dv_rx_pending` | Marks DV RX call/message outputs pending (called from DV RX code 0x20226360/0x20227558) | [I] |
| 0x2000f0b0 | `civ_store_dv_rx_text` | Copies DV RX call/message text into 0x20417e94/0x20417f1c for 20 00/20 01 | [I] |
| 0x2000f1f4 | `civ_mark_fastdata_pending_p0` | 22 01 output pending on REMOTE | [I] |
| 0x2000f210 | `civ_mark_fastdata_pending_p3` | 22 01 output pending on USB | [I] |
| 0x2000f22c | `civ_mark_fastdata_pending_p1` | 22 01 output pending on LAN | [I] |
| 0x2000f248 | `civ_mark_fastdata_pending_p2` | 22 01 output pending on DATA | [I] |
| 0x2000f264 | `civ_fastdata_flag_p0` | fast-data related flag on REMOTE mailbox | [U] |
| 0x2000f280 | `civ_fastdata_flag_p3` | fast-data related flag on USB mailbox | [U] |
| 0x2000f29c | `civ_fastdata_flag_p2p1` | fast-data related flag on DATA/LAN mailboxes | [U] |
| 0x2000f2d4 | `civ_poll_misc` | Main-loop CI-V housekeeping over all mailboxes (0x204105fa state) | [U] |
| 0x2000f300 | `civ_set_all_tx_status_pending` | Sets +0x10c in each port mailbox whose 24-output is enabled | [I] |
| 0x2000f344 | `civ_ovf_latch_poll` | Per band: latches OVF (0x20083ec4) into 0x20410063[band] for 50 ticks (used by 1A 0A) | [C] |
| 0x2000f3c0 | `civ_mark_reply_ready` | civ_ctx+3 = 1 | [C] |
| 0x2000f3d0 | `civ_put_header_to` | Header writer with explicit destination | [C] |
| 0x2000f3e8 | `civ_put_header` | Writes to (0xFF => frame sender), own CI-V address (settings+0x9c), cmd | [C] |
| 0x2000f3fc | `civ_put_fd` | Writes FD terminator | [C] |
| 0x2000f408 | `civ_reply_short` | Writes header + one code byte + FD into reply buffer | [C] |
| 0x2000f498 | `civ_reply_fa_raw` | Builds FA frame | [C] |
| 0x2000f4a0 | `civ_reply_ng` | Queues FA reply unless cmd <= 01 (transceive forms get no reply) | [C] |
| 0x2000f4c4 | `civ_reply_ng_refresh` | Set-handler result 1: refresh (0x2006e4bc) then FA | [C] |
| 0x2000f580 | `civ_after_set_refresh` | After a successful set (not in standby): redraw/apply chain 0x2006e4bc,0x20062b88,... | [C] |
| 0x2000f5f4 | `civ_reply_fb_raw` | Builds FB frame | [C] |
| 0x2000f5fc | `civ_reply_ok` | Post-set refresh then FB unless cmd <= 01; clears source port retry flags | [C] |
| 0x2000f6b4 | `civ_flag_busyblock` | Returns bit5 of handler flags | [C] |
| 0x2000f6c4 | `civ_set_busy_check` | Set-command gate from screen attribute table 0x2030e7a0[screen 0x2041073c] and modal flag 0x20410652; rejects flag-bit5 commands on locked screens (and screens 0x2c/0x17) and flag-bit6 (save-settings) commands on screens with attribute bit2 | [C] |
| 0x2000f740 | `civ_exec_set` | Runs set handler (slot +4): busy gate, pre-hook 0x2006e528, result 0=FB+refresh(+save if flag bit6), 1=FA with refresh, else FA | [C] |
| 0x2000f7fc | `civ_build_read_reply` | Reply header (to=sender, from=own addr, cmd[,sub]) at 0x20417e12 then read handler + FD | [C] |
| 0x2000f844 | `civ_exec_read` | Runs precheck (slot +0xc); nonzero=FA; else builds reply header + sub, calls read handler (slot +8), terminates with FD | [C] |
| 0x2000f888 | `civ_svc_mem_window` | 1A E6 service window: addr (hi, lo; lo may be FF-escaped as FF,n = 0xF0+n) + len 1-16, addr+len<=0xCE over 0x20482d23; read escapes bytes>=FA as FF,(b&0F); write unescapes and calls 0x20007558(1) | [C] |
| 0x2000fa14 | `civ_is_1a_e6` | True when frame cmd/sub == 1A E6 and data length 3..0x24 | [C] |
| 0x2000fa58 | `civ_dispatch` | Command dispatcher: state gates, table walk 0x202e8e4c/0x202e8f94, sub-command match, flag checks, routes to read/set/1A E6 window; v14 hooks its first instruction | [C] |
| 0x2000fcc4 | `civ_poll_mailboxes` | Main-loop step: takes the first ready mailbox (order REMOTE0, USB3, LAN1, DATA2), copies frame to 0x20417d92, sets source, calls dispatcher, copies reply back to mailbox+0x82/+0x102 | [C] |
| 0x2000fe60 | `civ_remote_tc_flags_update` | Folds REMOTE pending freq/mode into 0x20410058 bits (0x80/0x10 freq, 0x20/0x08 mode) by destination | [C] |
| 0x2000ff00 | `civ_put_dv_rx_status` | Writes DV RX status byte (0x2021b18c), records it, clears source port 20 02 pending | [C] |
| 0x2000ff78 | `civ_build_tc_dv_rx_status` | Builds 20 02 01 <status> for all 4 ports | [C] |
| 0x2001000c | `civ_put_freq_bcd` | Hz -> 5 BCD bytes LSB first (5th byte only if nonzero or forced); v14 redirects call sites to 0x2040efbc | [C] |
| 0x20010068 | `civ_build_tc_freq` | Builds 00 <freq> for all 4 ports (REMOTE dest 00 or settings+0x9e) | [C] |
| 0x20010134 | `civ_put_mode` | Mode code via table 0x202e8e40 + filter (1-3) | [C] |
| 0x20010160 | `civ_build_tc_mode` | Builds 01 <mode><filter> for all 4 ports | [C] |
| 0x20010218 | `civ_put_tx_status` | Writes TX state (0x204105fa bit7), records it, clears source 24 pending | [C] |
| 0x2001028c | `civ_build_tc_tx_status` | Builds 24 00 01 <tx> for all 4 ports | [C] |
| 0x20010320 | `civ_put_fastdata` | Copies DV fast data from queue 0x20417f86 (escape >=FA) | [C] |
| 0x200103ac | `civ_build_tc_fastdata` | Builds 22 01 01 <data> into port slot | [C] |
| 0x200104a4 | `civ_dprs_field_copy` | Helper used by D-PRS object builder (51 callers) | [I] |
| 0x200104d8 | `civ_put_dprs_object` | D-PRS object/item payload (20 04) | [I] |
| 0x20010620 | `civ_build_tc_dprs_object` | Builds 20 04 01 for all ports | [C] |
| 0x200106b4 | `civ_build_tc_position` | Builds 20 03 01 position for all ports | [C] |
| 0x200107fc | `civ_put_dv_rx_message` | DV RX message payload (20 01) | [I] |
| 0x200108d4 | `civ_build_tc_dv_rx_message` | Builds 20 01 01 for all ports | [C] |
| 0x20010964 | `civ_put_dv_rx_calls` | DV RX call-sign payload (20 00) | [I] |
| 0x20010a6c | `civ_build_tc_dv_rx_calls` | Builds 20 00 01 for all ports | [C] |
| 0x20010b00 | `civ_transceive_engine` | Main-loop step: for each output class enabled on any port with a pending flag, builds the messages and hands LAN its copies | [C] |
| 0x20011458 | `civ_lan_scope_build` | Builds LAN scope (27 00) frames into LAN queues | [I] |
| 0x200115e8 | `civ_lan_scope_header` | Header for LAN scope frames, then 0x20011458 | [I] |
| 0x200116d0 | `civ_scale_to_255` | Linear scale of a value into 0-255 | [I] |
| 0x200116f8 | `civ_bcd5_to_hz` | 5-byte BCD -> Hz, 0 if invalid | [C] |
| 0x20011758 | `civ_copy_level_bytes` | Copies 1-2 data bytes for level decode | [C] |
| 0x20011780 | `civ_copy_bytes` | Copy helper for BCD fields | [I] |
| 0x200117c4 | `civ_parse_mem_band_ch` | Validates memory band (01-03) + channel 0001-0107 | [I] |
| 0x20011804 | `civ_parse_sat_ch` | Validates satellite memory 0001-0099 | [I] |
| 0x20011844 | `civ_decode_level` | 2 BCD bytes 0000-0255 -> value; err when invalid | [C] |
| 0x2001188c | `civ_bcd_byte` | One BCD byte -> int, 0xFF if invalid | [C] |
| 0x200118bc | `civ_decode_bcd_u16_signed` | Decode for scope REF level | [I] |
| 0x200118fc | `civ_decode_bcd_u16` | BCD -> u16 | [C] |
| 0x20011960 | `civ_decode_tone` | Tone frequency decode (1B 00/01) | [I] |
| 0x200119e4 | `civ_decode_dtcs` | DTCS code + polarity decode | [I] |
| 0x20011a94 | `civ_parse_bandstack` | Band stack band 01-03/register 01-03 validation | [I] |
| 0x20011b14 | `civ_decode_mode` | Mode/filter decode for memory content | [I] |
| 0x20011bcc | `civ_decode_data_mode` | Data mode field decode | [I] |
| 0x20011cb0 | `civ_decode_duplex_tone` | Duplex/tone byte decode | [I] |
| 0x20011cf8 | `civ_decode_offset` | Duplex offset BCD decode | [I] |
| 0x20011d98 | `civ_decode_callsign` | 8-char call field decode (UR/R1/R2) | [I] |
| 0x20011e24 | `civ_decode_memory_record` | Parses memory/band-stack record fields 5-51 | [I] |
| 0x2001211c | `civ_apply_misc` | Applies state after memory/bandstack write | [U] |
| 0x200121a8 | `civ_set_freq_common` | Overlays received BCD on current freq, validates (0x200ec19c same-band conflict, 0x200ec0e4 range), refuses in Terminal mode, applies and redraws | [C] |
| 0x20012540 | `civ_set_mode_common` | Mode code 0-0x16 via table 0x202e8838, filter 1-3; no filter => default (0x2006f9b4) | [C] |
| 0x20012968 | `civ_select_vfo_common` | VFO A/B select with satellite/TX checks | [C] |
| 0x20012c94 | `civ_select_band_common` | Selects MAIN/SUB | [C] |
| 0x200130e8 | `civ_memory_op_check` | Common check for 09/0A/0B | [I] |
| 0x200134cc | `civ_scan_start_common` | Starts scan of given type | [I] |
| 0x2001367c | `civ_scan_select_common` | SELECT-channel helper for 0E B0/B1 | [I] |
| 0x200137b4 | `civ_scan_resume_common` | Scan resume set | [I] |
| 0x200138b8 | `civ_duplex_common` | Simplex/DUP-/DUP+/RPS | [I] |
| 0x20013c84 | `civ_set_level_plain` | Decode 0000-0255 then setter(v); sets 0x204105fa bit3 | [C] |
| 0x20013d8c | `civ_set_level` | Decode 0000-0255 then setter(v); 0x204105fd |= 0x40 | [C] |
| 0x20013ee0 | `civ_set_level_menu` | Decode level, scale to descriptor min/max, store via menu descriptor, 0x20089c7c(desc) | [C] |
| 0x20013f54 | `civ_set_pbt` | TWIN PBT inner/outer conversion and apply (0x2006248c) | [C] |
| 0x2001427c | `civ_set_func_common` | Common setter for 16 12/22/40/4f | [I] |
| 0x200142e8 | `civ_set_onoff_common` | Common ON/OFF setter used by 16 44-46/59/50 | [I] |
| 0x20014394 | `civ_set_menu_onoff_common` | Common setter for 16 5c | [I] |
| 0x200143d4 | `civ_set_notch_common` | Common setter for 16 41/48 | [I] |
| 0x20014460 | `civ_set_tone_common` | Common setter for 16 42/43/4b/5d | [I] |
| 0x20015174 | `civ_menu_item_index` | 1A 05 item BCD -> table index; 0xFFFF if invalid or > 0x15F | [C] |
| 0x20015208 | `civ_menu_set_by_id` | 1A 05 set for type-1 items: decode then generic setter 0x2009d098(id,v) | [C] |
| 0x200152d0 | `civ_menu_set_by_kind` | 1A 05 set: 24-way switch on encoding kind; special refusals (desc 0x81 CI-V USB Port read-only; 0x14c/0x14d while logging; 0x122) | [C] |
| 0x200184a8 | `civ_vfo_sel_unsel_check` | 25/26 guard: satellite/ band checks | [C] |
| 0x20018f14 | `civ_pre_ok` | Precheck always OK | [C] |
| 0x20018f1c | `civ_pre_not_terminal_mode` | FA when selected band is in DV Terminal mode (0x2047f2f8[band]==2) | [C] |
| 0x20018f48 | `civ_pre_not_satellite` | Returns satellite bit (0x2047f032 bit1) => FA in satellite | [C] |
| 0x20018f58 | `civ_pre_not_blank_mem` | FA when per-band flag 0x20482a55[band*0x49] bit0 set (blank memory channel) | [I] |
| 0x20018f88 | `civ_pre_not_band_flag_a53` | Returns 0x20482a53[band] (memory/call-mode flag) | [I] |
| 0x20018fe4 | `civ_pre_pbt` | Precheck for PBT reads | [I] |
| 0x20019388 | `civ_tx_band_count` | Number of TX band edges (1E) | [I] |
| 0x2001a0d8 | `civ_put_bcd_byte` | Value -> 1 BCD byte | [I] |
| 0x2001a0f4 | `civ_put_level` | Value -> 2 BCD bytes 0000-0255 | [C] |
| 0x2001a628 | `civ_read_pbt` | PBT position read | [C] |
| 0x2001a730 | `civ_read_meter` | Meter read via 0x20054980 | [C] |
| 0x2001adb4 | `civ_menu_read_by_id` | 1A 05 read for type-1 items | [C] |
| 0x2001ae2c | `civ_menu_read_by_kind` | 1A 05 read for type-0 items | [C] |
| 0x2001bb80 | `civ_read_output_enable` | Per-port output-enable reads for 20 xx 00 (one per class) | [C] |
| 0x2001db68 | `civ_data_scif5_init` | [DATA] jack CI-V: SCIF5 0xE8009800 init, IRQ 0xf1-0xf3 | [C] |
| 0x2001dc64 | `civ_data_reinit` | Re-init DATA port from settings +0xa2 (baud) / +0xa3 (echo) | [C] |
| 0x2001dc78 | `civ_data_irq_enable` | Enables SCIF5 IRQs | [I] |
| 0x2001dcc4 | `civ_data_stop` | Stops SCIF5 receiver | [I] |
| 0x2001dcf8 | `civ_data_rx_byte` | DATA port frame assembler into mailbox 2 (FE sync, same address filter via `civ_accept_broadcast`/+0x9c, FD with >= 4 bytes -> mailbox 0x20417540; 80-byte echo ring at civ_data_drv+0x10a; FC only resets) | [C] (verifier read it) |
| 0x2001e0e0 | `civ_data_tx_select` | DATA port transmit scheduler (reply, transceive slots) | [I] |
| 0x2001e7dc | `civ_data_poll` | Main-loop step for DATA port | [I] |
| 0x2001eba0 | `civ_remote_echo_check` | [REMOTE] echo compare while sending; mismatch => collision retry (max 5) | [C] |
| 0x2001ec80 | `civ_remote_rx_byte` | [REMOTE] frame assembler (FE sync, address filter, FC jam handling, FD => mailbox 0) | [C] |
| 0x2001ee94 | `civ_remote_rx_dispatch` | Routes received byte to echo check or rx assembler | [C] |
| 0x2001eee0 | `civ_remote_rxi_read` | SCIF2 receive interrupt body (FRDR read) | [I] |
| 0x2001efa4 | `civ_remote_rx_isr` | SCIF2 RX ISR (GIC 0xe5-0xe7 shared) | [I] |
| 0x2001efd0 | `civ_remote_tx_start` | Enables SCIF2 transmitter / port mux for a frame | [I] |
| 0x2001f1e0 | `civ_remote_scif2_init` | SCIF2 0xE8008000 init, pins, interrupts | [C] |
| 0x2001f3ac | `civ_remote_reinit` | Re-init [REMOTE] from settings +0x9b (CI-V Baud Rate) | [C] |
| 0x2001f404 | `civ_remote_reinit_b` | Re-init variant | [I] |
| 0x2001f454 | `civ_remote_stop` | Disables SCIF2 and IRQs 0xe5-0xe8,0x22,0x9d; clears mailbox 0 | [C] |
| 0x2001f4a0 | `civ_remote_busy` | Reply or retry pending on [REMOTE] | [C] |
| 0x2001f4d4 | `civ_remote_tx_select` | Picks next frame for [REMOTE] by priority (jam, retry, fast data, position, object, DV calls/msg/status, TX status, mode, freq) and sends first byte | [C] |
| 0x2001fb14 | `civ_remote_backoff` | Restarts the back-off: clears the timer 0x204aeecc, re-arms the busy-edge sense (0xFCFEF804), and reloads civ_remote_drv+2 with 5 (if 0x2041007e) or a pseudo-random 9-20 from MTU2 0xFCFF0210 | [C] |
| 0x2001fbb4 | `civ_remote_poll` | Main-loop step: copies reply to TX buffer, waits CBSY (P3_0) idle + back-off, then civ_remote_tx_select | [C] |
| 0x2001fe64 | `civ_remote_active` | Any REMOTE activity pending | [C] |
| 0x2001fe98 | `civ_remote_autobaud_step` | Auto-baud housekeeping when CI-V Baud Rate = Auto | [I] |
| 0x2001ff1c | `civ_remote_put_byte` | Writes SCFTDR (0xE800800C), keeps the byte at 0x20410075 for the echo compare, clears SCFSR TEND/TDFE (bits 6,5 at +0x10) to start the send | [C] |
| 0x2001ff60 | `civ_usb_scif0_init` | USB(A) CI-V: SCIF0 0xE8007000 init; link flag = settings+0x9f | [C] |
| 0x20020124 | `civ_usb_reinit` | Re-init SCIF0 with CI-V USB Port link setting | [C] |
| 0x20020544 | `civ_usb_rx_byte` | USB frame assembler into mailbox 3 + echo-back ring (+0x10d, 80 bytes) | [C] |
| 0x200208d4 | `civ_usb_echo_reset` | Clears USB echo-back state | [C] |
| 0x200209bc | `civ_usb_set_baud` | Fixed-baud set-up for SCIF0 | [I] |
| 0x20020b84 | `civ_usb_apply_baud` | Applies CI-V USB Baud Rate (+0xa0, 6=Auto) and echo (+0xa1) | [C] |
| 0x20020cf4 | `civ_usb_scope_build` | Builds USB scope 27 00 frames | [I] |
| 0x20020f20 | `civ_usb_tx_select` | USB transmit scheduler | [I] |
| 0x20021894 | `civ_usb_poll_port` | Main-loop step for USB port idx (UDBSY P4_8 gate) | [I] |
| 0x20021a90 | `civ_usb_poll` | civ_usb_poll_port(0) | [C] |
| 0x20021e88 | `civ_usb_rx_isr` | SCIF0 RX ISR | [I] |
| 0x20021fb8 | `civ_usb_autobaud` | USB auto-baud handling | [I] |
| 0x2003081c | `civ_data_function` | Effective DATA Function (settings+0xa5; 4 = CI-V) | [C] |
| 0x2006c2f0 | `svc_request` | Service request 0x20410669=n then restart path. Consumer 0x2006a120: 1/0xa adjust mode, 2 reset variant, 3 All Reset (the SET menu's All Reset reaches it through 0x2008e35c), 5 Partial Reset (menu, 0x2008e300), 6-9 adjust sub-modes; 0xb from 0x200b93b4 [C for 3 and 5 by menu xref] | [C] |
| 0x200e462c | `cb_civ_baud_changed` | CI-V Baud Rate change: reset REMOTE, re-init SCIF2, notify LAN 0x20201400 | [C] |
| 0x200e4640 | `cb_civ_address_changed` | CI-V Address / Transceive change: 0x20201400 | [C] |
| 0x200e4644 | `cb_civ_usb_port_changed` | CI-V USB Port / USB Baud change: reset USB mailbox, re-init SCIF0 | [C] |
| 0x200e4668 | `cb_civ_usb_echo_changed` | CI-V USB Echo Back change: no-op (read live) | [C] |
| 0x200e466c | `cb_civ_data_baud_changed` | CI-V DATA Baud change: reset DATA mailbox, re-init SCIF5 | [C] |
| 0x200e4684 | `cb_civ_data_echo_changed` | CI-V DATA Echo Back change: no-op | [C] |
| 0x200e5914 | `civ_accept_broadcast` | Frames to 00 accepted when CI-V Transceive ON, never in Access Point mode | [C] |
| 0x20202738 | `lan_civ_rx_task` | LAN serial-stream receiver: unwraps 0xC1 packets, assembles FE..FD, echoes each frame back to the client, address filter, fills mailbox 1 | [C] |
| 0x20202ab4 | `lan_civ_tx_task` | Sends LAN mailbox reply (+0x102), scope queues and transceive slots as 0xC1 packets on the serial UDP port | [C] |
| 0x2021b68c | `dv_gw_mode` | 0x2047f2f8[band]: 0 Normal, 1 Access Point, 2 Terminal mode | [C] |
| 0x2021dc48 | `gw_band` (was `tx_band`) | Returns 0x204114a0+5: the band that holds the DV gateway (Terminal/Access Point) mode; not the TX band (verifier) | [C] |

v14 only:

| Address | Name | Role | Tag |
|---|---|---|---|
| 0x2040f150 | `v14_civ_dispatch_hook` | Pre-dispatch: private cmd 1D; RF->IF translation of 00/05 (5/6-byte) and 25 00/01 frequency data; then original prologue | [C] |
| 0x2040f22c | `v14_civ_cmd_1d` | 1D 00/03: global or per-band (MAIN/SUB) transverter select 0-8; other subs -> 0x2040d58c | [C] |
| 0x2040d58c | `v14_civ_cmd_1d_cfg` | 1D 00 TRV select, 1D 01 nn TRV table entry read/write (two 5-byte BCD), 1D 02 status | [C] |
| 0x2040efbc | `v14_civ_put_freq_rf` | IF->RF for selected band; 6-byte BCD when translated, else original 0x2001000c | [C] |
| 0x2040efd0 | `v14_civ_put_freq_rf_main` | Same for MAIN (used by 25 read) | [C] |
| 0x2040f05c | `v14_civ_bcd_rf_to_if` | Parses 5/6-byte BCD RF frequency and rewrites it as IF for the band TRV | [C] |
| 0x2040f2f4 | `v14_trv_index_valid` | TRV 0-8 valid when entry configured | [C] |

## 16. Open questions

1. What is 0x2047f031 byte0 bit4? It makes every CI-V command answer FA and stops 00/01 transceive. It might be
   a clone, update or capture mode. [U]
2. Power state 1 vs 4 (0x2041039a). Both count as standby for CI-V. `18 01` in state 4 clears 0x204103a1
   instead of raising the power-on request. Is state 4 "standby with network kept alive" (the Power OFF Setting
   for Remote Control = Standby/Shutdown)? [I]
3. What exactly 0x20482a53[band] is (memory/call mode?), and what internal modes 7/8/9 are. Those are the only
   modes `06` accepts while the flag is set. [U]
4. ~~Does the port that changed a frequency also receive the 00 broadcast of its own change?~~ Answered by the
   verifier: no, the reply path clears the source port's pending flags (section 6). An emulator check with two
   sockets would still confirm the timing. [C code; I timing]
5. The units of the v14 `1D 01` TRV entry fields (a <= 990,000,000; b*1000 must be a 9700 frequency) are
   probably RF start and IF in kHz. Not checked against SQ6EMM's sources. [I]
6. The `1A 05` kinds 4-23 (time, date, IP, text, symbol, position encodings) were labelled from item names. The
   per-kind byte layouts in `civ_menu_set_by_kind` (24-way switch at 0x20015320) were not read one by one. [I]
7. The DATA-port driver (0x2001dcf8, 0x2001e0e0) was named by structure, not read instruction by instruction.
   The same goes for the USB transmit scheduler 0x20020f20. Both mirror the [REMOTE] logic. [I]
8. What `1A E3` (0x20006dec) and `1A E2` (0x20006d34) actually do inside adjust mode, and what the 0xCE-byte
   window at 0x20482d23 holds. It is probably the adjust or calibration table, given the store call
   0x20007558. That belongs with the calibration study.
9. Auto-baud on [REMOTE] and USB: `civ_remote_autobaud_step` 0x2001fe98 and `civ_usb_autobaud` 0x20021fb8 were
   not traced to the MTU2 edge timing that gate 26 suspects.
10. What the transceive pending flag at +0x10c is also used for (`civ_set_all_tx_status_pending`, 0x2000f300 has
    no direct caller, so it is probably reached through a pointer table).

## Verification (skeptic pass)

A second agent re-disassembled the cited code independently (capstone, E1.50 and v14 images, plus fwdiff-b's 31
decoded images for the version claims). Static analysis only; no emulator runs. Scripts are in
`scratch/fwstudy/04-civ-verify/` (gitignored).

**Key claims**

| # | Claim | Verdict |
|---|---|---|
| 1 | Four sources, mailbox ids, poll order 0,3,1,2; SCIF5 driver writes 0x20417540; DATA transceive gated on `civ_data_function()==4` | Confirmed. Added: `civ_data_function` returns 5 while a band is in gateway mode, and the DATA assembler was read in full (tag raised to C). |
| 2 | Handler flags word bits 0/1/4/5/6/7-8/9-13/14-20 | Confirmed (0x2000fbc8-0x2000fc90, 0x2000f6c4, 0x2000f740). Added: a 0x2041061b value other than 0/1 skips both bit tests. |
| 3 | 00/01 never get FB/FA; >= 0xF0 silent; 12 and 1D unassigned | Confirmed. |
| 4 | Access Point makes every command FA; dv_gw_mode values | Values 0/1/2 confirmed from the popup table and setter 0x2021b834. **Corrected:** the band tested is not the TX band. 0x204114a0+5 is the band that holds the gateway mode. Renamed `tx_band` to `gw_band`. |
| 5 | Short 00 zeroes the upper digits; short 05 overlays the low bytes unless the per-band bit0 is set | Confirmed. 0x20108830 is a reverse copy into an MSB-first buffer. |
| 6 | Broadcast (00) acceptance | Confirmed at all four sites (REMOTE, USB, LAN, and DATA at 0x2001de74). |
| 7 | `19 00` returns a fixed 0xA2 | Confirmed. Added: the byte is the CI-V Address descriptor's default field. |
| 8 | No `1A 05` item for descriptors 0x7d/0x7e/0x82/0x84; 0129 not settable | Confirmed. The 0x81 refusal is in the kind-0 branch. |
| 9 | 351 items via descriptors; 0321-0337 generic | Confirmed: type 1 is exactly 0321-0337. **Overstated** as "all via descriptors" (17 are not). Added the 0x20087f38 visibility refusal and the 0x38->0x39 swap. |
| 10 | Item limit 339/341/349/351 | **Wrong.** The correct counts are 339 (1.02-1.06), 340 (1.10-1.13), 342 (1.20-1.24), 350 (1.30-1.32) and 351 (1.40+). The branch alternates between bhs and bhi; the table lengths and labels agree. Section 12 rewritten. |
| 11 | REMOTE echo, 5 retries, FC jam re-arm, CBSY and back-off | Mostly confirmed. **Corrected:** the re-arm runs in the FD branch on the next complete frame, not on the FC itself. The back-off reload is 5 *or* a pseudo-random 9-20. `civ_remote_put_byte` clears SCFSR TEND/TDFE; it does not "enable the TX IRQ". |
| 12 | LAN echoes each frame before processing | Confirmed (0x20202974-0x202029d0, before the address filter). |
| 13 | Transceive from the selected band only; REMOTE destination 00 vs +0x9e; USB only when Unlinked | Confirmed (option list: 1 = "Unlink from [REMOTE]"). Added: the source port's own 00/01 pending flags are cleared by the reply path (open question 4 answered). |
| 14 | `1A D7` "MAC Write" refused from LAN; `28 00` Voice TX | Password, LAN refusal and flag write confirmed. **Downgraded:** "MAC write" is [I]. The flag unlocks the network service task 0x201f9a04, whose handlers were not read. `28 00`: range 0-8 confirmed and the guide agrees. |
| 15 | E1-E7 adjust-only; E6 window | Confirmed (flags 0x2, window 0xCE at 0x20482d23, escape on read). **Corrected:** the FF form of the address is the FF-escape (0xF0+n), not BCD. The intercept comes *after* the table match and flags gate, not before handler lookup. |
| 16 | D0 = svc_request(3) all reset; E0 = svc_request(1); D5 nibbles | Confirmed. 3 = All Reset was proved by the SET-menu xref (0x202f247c -> 0x2008e35c), and 5 = Partial Reset. Request 1 stores 1 in 0x2041061b (adjust-mode tag raised to C). D5 format confirmed; "region" stays [I]. |
| 17 | `27 13` no-op; `27 11` LAN only, or USB at baud index 5 | Confirmed. `27 13` is absent from the CI-V guide. |
| 18 | v14 hooks | All 7 sites confirmed. No other diffs in 0x2000e600-0x20022100 or the LAN CI-V task. **Corrected:** for `1D` the hook returns directly, skipping stock dispatch and all its gates. The `1D` sub-command details were not re-verified. |
| 19 | v14 TX Delay 0-13 | Confirmed (max 5->13, option list 0x20306b14 up to 300 ms). |

**Other changes found while checking**: `18 00` outside power state 2 answers **FB** (a no-op), not FA.

**Table layouts checked (5)**: `civ_cmd_table` (41 x 8), `civ_handler_table` (16-byte slots), the `1A 05` table
(4-byte {kind, type, u16 param}), the menu descriptor (60 bytes; the var/format/default/min/max/callback/label/
option-list offsets were spot-read for 0x30-0x32 and 0x7d-0x85), and the mailbox / civ_ctx offsets used by the
poll, reply and notify code. Every row of the section 7 table (191 rows plus the bare `17`) was compared by
script against the handler table: flags, lengths, set/read/precheck addresses all match.

**Functions sampled from the JSON (20)**: civ_pre_ok, civ_usb_set_baud (left I), civ_put_freq_bcd,
civ_set_svc_mac_write (role fixed), civ_read_mic_gain, civ_fastdata_flag_p0, civ_notify_freq_changed_if_visible,
civ_reply_fa_raw, civ_read_nb, civ_read_scope_hold, civ_remote_active, civ_read_tx_freq,
civ_take_pending_0x204105fb_bit1, civ_menu_read_by_id, civ_read_tone_sql_status, civ_set_preamp, civ_set_vfo_a,
civ_remote_reinit, civ_remote_stop, civ_ovf_latch_poll, civ_remote_busy, civ_set_power_off (role fixed). The
names and roles match the code apart from the ones fixed above. Four functions were added to the JSON
(`dv_gw_mode_set`, `civ_unescape_ff`, `menu_item_hidden`, `net_svc_task`) and one data item (`gw_band`).

**Not checked**: the `1A 05` kinds 4-23, the USB TX scheduler, the auto-baud code, the v14 `1D` sub-commands,
and most handler bodies beyond the sampled ones (their slot addresses are confirmed by the table check).

<!-- synthesis-notes:start -->
## Synthesis notes (15, cross-study)

Added by the synthesis pass. See README.md for the whole-firmware view.

**Incoming cross-references**
- 02-interrupts-drivers: SCIF0/SCIF2 handlers 0x200208a4/0x20020500/0x2001efa4/0x2001eb88, busy-line timers on MTU2 ch3, serial_function_mode 0x2003081c, SCIF5 mode handlers 0x2021df54/0x2001df3c/0x2021dfac.
- 03-ui-screens-strings: the full 1A 05 item map (0x202e8872) and the set/read/precheck handlers 0x20016a4c/0x2001b57c/0x20019308.
- 05-settings-eeprom-cal: 1A 05 format cases 0x200152d0/0x2001ae2c; 1A 00/07/08 memory encodings over the EEPROM records.
- 06-radio-core: civ_set_freq_common 0x200121a8, civ_set_mode_common 0x20012540, 07 handler 0x20012968, 16 5A 0x20014800.
- 07-audio-dsp: the 14 xx handlers end in the level setters 0x200fb2b4..0x200fb444.
- 08-hw-links-fpga-subcpu: 15 11..16 map to meter_get indices 0..5; the 27 xx scope commands map to scope registers +0x0..+0xc (measured).
- 09-dstar-dvdsp: D-STAR commands 1F, 20, 22, 23 and 1A D2; CQCQCQ/REF tables used at 0x2000ccc4/0x2000cf30.
- 10-network: the RS-BA1 serial stream tunnels CI-V frames unchanged.
- 12-front-usb-io: CI-V wake from standby 0x2001da3c, 0x2001fbb4, 0x20021a90.
- 14-misc-protection-power: service leaf handlers 0x20017078 (1A D0 All Reset, restart reason 3), 0x2001708c (1A D2 DV check), 0x20017118/0x2001714c.

**Open questions answered elsewhere**
- The 0xCE-byte window at 0x20482d23 (1A E6) is the RAM copy of the 206-byte calibration record at EEPROM 0x3fd00 (05-settings-eeprom-cal §11, [C]). 1A E2/E3/E5 select, run and write the adjust items in table 0x202e7504 (05 §14).
- Power state 1 vs 4 at 0x2041039a: 14-misc-protection-power §3 has the power state machine; +1/+2 of that block are the All Reset and Partial Reset requests.
- Units of v14 1D 01: 13-v14-icap §4 has the TRV9 record layout (128 B at EEPROM 0x3e000).
<!-- synthesis-notes:end -->
