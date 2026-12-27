# IC-9700 emulator vs silicon — fidelity gaps (backlog)

Points where icom-emu's 9700 model is **kinder than the real radio**, so a proof that passes on
the emulator could still fail on silicon. Measured on Brian's IC-9700 / read from E1.50 + the sub
CPU's code by a separate clean-room project (2 Dec 2026). None blocks a current proof — fix as a
proof needs it (as with the key-jack idle fix), not speculatively. Ownership tagged: **[rza1]** =
shared RZ/A1 code owned by the 7300 session (coordinate there); **[9700]** = my machine code.

## Shared RZ/A1 (7300 session's call — flagged to them)
1. **OSTM1 [rza1] (hw/rza1/ostm.c):** E1.50 stops OSTM1 (TT) *and* gates its module clock
   (STBCR5 bit 0) after each busy-wait; CNT must FREEZE until the next TS. ostm.c keeps counting
   after TT — too kind (a stalled busy-wait still advances).
2. **Ethernet E-DMAC [rza1] (hw/rza1/ether.c — I authored this):** a write of 0 to EDRRR must NOT
   clear RR; RR clears only on descriptor exhaustion or EDMR SWRT|SWRR (which self-clear). Check
   ether.c's EDRRR handling.
3. **DMAC [rza1]:** CHCFG.REN self-clears when a register set completes; a set ending with REN=0
   ends the channel. E1.50 re-arms every half; silicon CHCFG read 0x20122265 with REN clear.
4. **SPIBSC [rza1]:** in XIP with DRCR.SSLE set, CMNSR.SSLF stays 1 and TEND 0 (silicon CMNSR
   0x2) until DRCR.SSLN; RDCR returns CR1 (0x02 on a fielded radio); manual mode works only with
   Icom's CMNCR (0x81FFF320, IO3 held high).
5. **VDC5 [rza1] (hw/rza1/vdc5.c):** ~~a plane with AB1 display mode 0 paints its background
   colour over the layers below; LOWER planes are blended under, not dropped; planes are
   positioned from the panel active origin, not the first shown plane.~~ **FIXED** (branch
   feature/9700-vdc5-compose): BACK (mode 0) now fills GRn_BASE, LOWER draws like CURRENT, and a
   per-board panel-origin property (9700 = 35,12) replaces the first-shown-plane heuristic. Boards
   that set no origin (7300/705) keep the old path byte-for-byte. Register writes still latch
   immediately, not at the vsync after UPDATE — left as-is; no current proof needs the latch delay.
   NOTE: the GR0-3 UPDATE self-clear / OIR-never-self-clears is already correct (confirmed downstream).

## 9700-specific (mine)
6. **Scope (FPGA +0x800) [9700] (hw/ic9700_fpga.c):** bit 0 = HOLD (all-zero rows), bit 2 =
   restart, speed 0/1 = 29/8 rows/s; E1.50 writes 0x26 then 0x20; rows follow the sub-CPU LO.
7. **Front unit (SCIF4) [9700] (hw/ic9700_front.c):** values FB..FF escaped as FF (v-0xF0); a key
   sends a down frame then an all-zero up frame 150-350 ms later; AF knob = reg 0x1C (0x02..0xFC),
   RF/SQL = reg 0x1D.
8. **Sub CPU (SCIF3) [9700] (hw/ic9700_scif3unit.c):** it does NOT reply to every frame — only to
   byte 6 bits 4/5/6 (and unsolicited input changes); ACKs only when idle; offers a reply while
   main's P5_3 is high, **holding P0_5 high during the offer**; stray clocked bytes drop the next
   frame. (The key-jack idle fix is already in, 6835eaf. A separate clean-room project saw the key-down release tail as
   ~7 s; my later trace showed ~1.7 s for a realistic brief tap — the 7 s was a 2 s-squeeze test
   artifact — floored by the 500 ms SUB-CPU poll vs silicon's sub-500 ms de-key, see
   firmware/12-front-usb-io.md §8.)
9. **Audio route +0x738 [9700]:** bit 0 = MAIN speaker audio (confirmed by ear), bit 8 = SUB,
   bits 1/9 = the per-receiver retune mute (not TX).

For exact register values / silicon captures, ask OpenHamShack.

## From the cross-source gap report (4 Dec 2026)
10. **FPGA commit-echo [9700] (hw/ic9700_fpga.c):** the parameter commit handshake is incomplete —
    0x7e8 does not echo the last 0x73c sequence, so main stops updating and AF/AGC/NB/NR/notch
    parameter batches never commit to the FPGA shadow at 0x204799dc (this is why firmware/08's AF
    probe saw no CS1 register move — a model gap, not silicon). A separate clean-room project implemented the echo. Fix:
    make 0x7e8's low nibble echo the 0x73c sequence number. Medium value; no current proof needs
    AF, so not yet done. (Ref: firmware/README.md §9 #2, firmware/08 §5.3.)
11. **GIC interrupt count [rza1] — FIXED (28f19bf).** The emulator exposed num-irq=608; the
    real-radio GICD_TYPER readback is 576 (ITLinesNumber → 32x18). The 7300 session verified no
    model raises an ID ≥576, so num-irq is now the plain silicon count 576 (IDs above it RAZ/WI) —
    firmware sees the real count. (My earlier "can't drop IDs 576-586" caveat came from a stale
    rza1_soc.c comment, not from what's actually raised.)

12. **SCIF clock-sync byte timing [rza1] — FIXED (89160b0).** SCIF now runs on P1φ = 64 MHz (not
    P0φ = 32 MHz), and clock-synchronous mode (SMR.C/A) has its own rate B = Pφ/(8·2^(2n-1)·(N+1))
    at 8 bits/byte. test_scif_irq.py pins it: SCIF4 async BRR 0x33 = 260 µs/byte (38400), SCIF3
    sync BRR 7 = 4 µs/byte (2 Mbit/s). The clock was pinned from the firmware: SCIF4's documented
    38400 @ BRR 0x33 and SCIF3's 2 Mbit/s @ BRR 7 are each consistent only with 64 MHz. So async
    SCIFs (CI-V, front) are now 2× faster and SCIF3 ~20× faster than the old model.
    **Follow-on [9700]:** the 9700 main→sub link now paces at 2 Mbit/s (4 µs/byte), but the sub
    UNIT's own reply byte spacing (ic9700_scif3unit.c UNIT_BYTE_NS = 100 µs) is unchanged, so its
    replies now stream ~25× slower than the link. Not breaking — the reply is poll-gated (main's
    ~2 ms poller; UNIT_REPLY_DELAY_NS = 500 µs latency is well under that), and the 9700 boot
    regress passes on 89160b0. Left as-is; the real STM32 sub's per-byte reply readiness isn't
    measured (a real-silicon sub-CPU model could pin it), and no current proof needs faster sub streaming.
