/*
 * RZ/A1H ETHER: the E-DMAC, the E-MAC and the TSU's registers, with a QEMU NIC as the wire.
 *
 * Written from the RZ/A1H hardware manual (R01UH0403EJ0700, section 26: register table 26.2,
 * descriptors 26.4.1) and checked against what the IC-9700's E1.50 firmware does to it. The
 * part is the SuperH sh_eth family (Linux drivers/net/ethernet/renesas/sh_eth.c, the
 * "r7s72100" entry): one window from EDSR (0xE8203000) to the end of the TSU's CAM table
 * (0xE82049FC), ARSTR at +0x1800, interrupt ETHERI (GIC 359).
 *
 * What the 9700's firmware does with it (QEMU trace, 2026-11-22; the ihv project's
 * notes/ic9700.md has the same trace replayed): at 0.23 s it powers the PHY down over MDIO;
 * at 3.78 s ARSTR, an EDMR software reset, the MAC address, the PHY reset and set up (MDIO
 * register 18 = 0x00e0, BMCR 0x1200); then 16 transmit and 50 receive descriptors of 16
 * bytes at 0x2080c000 (EDMR 0x40: little-endian frames), RMCR.RNC on, EESIPR 0x3f7f009f,
 * ECMR RE|TE and EDRRR.RR. From then on a task polls the PHY's BMSR every 20 ms through PIR
 * (512 writes and 16 reads a poll) and, once the link bit is up, reads register 5 for the
 * duplex. Only then does traffic start.
 *
 * Why a model and not the unimplemented-device catch-all: with every PIR read 0 the PHY's
 * link never came up, so the radio's LAN (remote control, RS-BA1 / wfview on UDP
 * 50001-50003) could not be reached at all.
 *
 * Modelled:
 *   - Registers: every one in table 26.2 holds what is written within its documented bits
 *     and resets to its documented value. EESR and ECSR clear by writing 1; ECI follows
 *     ECSR & ECSIPR. ARSTR resets all but the CAM table and the TSU frame counters; EDMR's
 *     SWRT|SWRR resets the E-MAC and E-DMAC but TDLAR, RDLAR and RMFCR, and leaves the TSU.
 *     Both resets complete at once (the manual's 256 / 64 bus cycles are shorter than any
 *     access that could look).
 *   - PIR (26.3.5): MDC and the MDIO level the MAC drives (MDO while MMD = 1, released
 *     otherwise) leave on the "mdc" / "mdio" GPIO outputs, so the PHY is a separate board
 *     part decoding the wires (hw/parts/lan8710.c), as on the board. MDI reads the line: the
 *     MAC's level ANDed with what the PHY drives on "mdio-in" (both released = pulled up).
 *   - Transmit (EDTRR TR = 11 with ECMR.TE): the descriptors from TDFAR, single- and
 *     multi-buffer frames, write-back as the manual describes (a frame's middle descriptors
 *     are not written back), TDFXR/TDFFR, TDLE back to TDLAR, TC and (with TWBI) TWB. A frame
 *     shorter than 60 bytes is padded unless ECMR.DPAD.
 *   - Receive (EDRRR RR with ECMR.RE): each frame from the NIC into the descriptors from
 *     RDFAR, spread over several when RBL is short, RFP / RFE / RFS / RDL written back,
 *     RDFXR / RDFFR, FR, RMCR.RNC. RPADIR's padding is inserted. Frames shorter than 60 bytes
 *     are padded as the wire would have, so nothing looks like a runt. Address filter: own MAC
 *     (MAHR/MALR), broadcast, multicast (RMAF, which TRSCER may keep out of RFE), or all with
 *     ECMR.PRM; the CAM is not consulted (its registers are storage). An invalid descriptor
 *     sets RDE and clears RR, and the frame waits in QEMU's queue for the next EDRRR write
 *     instead of being lost, which is kinder than the part's FIFO overflow.
 *   - DE = 0 (big-endian longword frame data) swaps each 32-bit word of frame data, as the
 *     part does on this little-endian bus. Descriptors are always little-endian words.
 *   - ETHERI: a level, EESR & EESIPR non-zero (ECI included).
 *   - "link" GPIO output: 1 while the NIC has a peer and its link is up -- the cable, which
 *     only the PHY can see on the board, so the machine wires it to the PHY.
 *
 * Not modelled: PAUSE frames and flow control, the CAM filter, the intelligent checksum
 * (CSMR is storage; the 9700 writes 0), transmit timing (a frame leaves when TR is written),
 * error frames (CRC, residual bits) the wire cannot produce here.
 *
 * Instantiated only by a machine that has the part's pins wired: the SoC creates it when
 * its "has-ether" property is set (rza1_soc.c). The IC-7300 and IC-705 leave that off and keep
 * the unimplemented-device catch-all here.
 *
 * Debug: RZA1H_DEBUG=ether (resets, frames in and out, RDE).
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include "qemu/bswap.h"
#include "qemu/log.h"
#include "qemu/module.h"
#include "qapi/error.h"
#include "hw/core/irq.h"
#include "hw/core/qdev.h"
#include "hw/core/qdev-properties.h"
#include "hw/core/sysbus.h"
#include "net/net.h"
#include "net/eth.h"
#include "qom/object.h"

#include "rz_a1h.h"
#include "rza1_bus.h"
#include "rza1h_debug.h"

OBJECT_DECLARE_SIMPLE_TYPE(RZA1HEtherState, RZA1H_ETHER)

/* E-DMAC, offsets from EDSR (0xE8203000) */
#define EDSR    0x000
#define TDLAR   0x010
#define TDFAR   0x014
#define TDFXR   0x018
#define TDFFR   0x01c
#define RDLAR   0x030
#define RDFAR   0x034
#define RDFXR   0x038
#define RDFFR   0x03c
#define EDMR    0x400
#define EDTRR   0x408
#define EDRRR   0x410
#define EESR    0x428
#define EESIPR  0x430
#define TRSCER  0x438
#define RMFCR   0x440
#define TFTR    0x448
#define FDR     0x450
#define RMCR    0x458
#define RPADIR  0x460
#define FCFTR   0x468
#define CSMR    0x4e4
#define CSSBM   0x4e8
#define CSSMR   0x4ec
/* E-MAC */
#define ECMR    0x500
#define RFLR    0x508
#define ECSR    0x510
#define ECSIPR  0x518
#define PIR     0x520
#define APR     0x554
#define MPR     0x558
#define PFTCR   0x55c
#define PFRCR   0x560
#define TPAUSER 0x564
#define MAHR    0x5c0
#define MALR    0x5c8
#define CEFCR   0x740
#define FRECR   0x748
#define TSFRCR  0x750
#define TLFRCR  0x758
#define RFCR    0x760
#define MAFCR   0x778
/* TSU */
#define ARSTR     0x1800
#define TSU_CTRST 0x1804
#define TSU_FWSLC 0x1838
#define TSU_VTAG0 0x1858
#define TSU_ADSBSY 0x1860
#define TSU_TEN   0x1864
#define TSU_POST1 0x1870
#define TXNLCR0   0x1880
#define TXALCR0   0x1884
#define RXNLCR0   0x1888
#define RXALCR0   0x188c
#define TSU_ADRH0 0x1900
#define TSU_ADRL31 0x19fc

#define EDMR_SWR   0x03         /* SWRT | SWRR */
#define EDMR_DL(v) (((v) >> 4) & 3)
#define EDMR_DE    0x40
#define ECMR_PRM   (1u << 0)
#define ECMR_TE    (1u << 5)
#define ECMR_RE    (1u << 6)
#define ECMR_DPAD  (1u << 21)
#define EESR_TWB   (3u << 30)
#define EESR_TC    (1u << 29 | 1u << 21)
#define EESR_ECI   (1u << 22)
#define EESR_TDE   (1u << 20)
#define EESR_FR    (1u << 18)
#define EESR_RDE   (1u << 17)
#define EESR_RMAF  (1u << 7)
#define EESR_RTLF  (1u << 3)
#define EESR_W1C   0xff3f009fu  /* all status bits but ECI (read-only) and the reserved */
#define RMCR_RNC   1u
#define PIR_MDC    (1u << 0)
#define PIR_MMD    (1u << 1)
#define PIR_MDO    (1u << 2)
#define PIR_MDI    (1u << 3)
#define TSU_CTRST_BIT (1u << 8)

/* Descriptor word 0, transmit and receive (26.4.1) */
#define D0_ACT     (1u << 31)   /* TACT / RACT */
#define D0_DLE     (1u << 30)   /* TDLE / RDLE */
#define D0_FP_SHIFT 28          /* TFP / RFP: 10 start, 01 end, 11 whole frame */
#define D0_FP_START 2u
#define D0_FP_END   1u
#define TD0_TFE    (1u << 27)
#define TD0_TWBI   (1u << 26)
#define TD0_TFS    0xfffu
#define RD0_RFE    (1u << 27)
#define RD0_RFS_SHIFT 16

#define ETHER_MIN_FRAME 60      /* without CRC: what the wire's padding makes of a short one */
#define ETHER_MAX_FRAME 9216    /* frame buffer; RFLR's 1518-byte default is far inside */
/* At most this many descriptors per transmit request or received frame: a ring the
 * firmware left all valid, or RBLs of 0, would otherwise be walked for ever. */
#define ETHER_DESC_WALK 256

/* Register flags: what the resets leave alone and how a register is accessed. */
enum {
    F_KEEP_SWR  = 1 << 0,   /* EDMR's software reset leaves it (TDLAR, RDLAR, RMFCR, TSU) */
    F_KEEP_ARST = 1 << 1,   /* ARSTR leaves it (the CAM table, the TSU frame counters) */
    F_RO        = 1 << 2,   /* writes ignored */
    F_COUNTER   = 1 << 3,   /* a write clears it (ECMR.TRCCM = 0); a read too when TRCCM */
};

typedef struct EtherReg {
    uint16_t off;
    uint8_t flags;
    uint32_t mask;          /* writable bits */
    uint32_t reset;
} EtherReg;

#define TSU_KEEP (F_KEEP_SWR)
static const EtherReg ether_regs[] = {
    { EDSR,    0,          0x00000003, 0 },          /* write-only: reads 0 */
    { TDLAR,   F_KEEP_SWR, 0xffffffff, 0 },
    { TDFAR,   0,          0xffffffff, 0 },
    { TDFXR,   0,          0xffffffff, 0 },
    { TDFFR,   0,          0x00000001, 0 },
    { RDLAR,   F_KEEP_SWR, 0xffffffff, 0 },
    { RDFAR,   0,          0xffffffff, 0 },
    { RDFXR,   0,          0xffffffff, 0 },
    { RDFFR,   0,          0x00000001, 0 },
    { EDMR,    0,          0x00000073, 0 },
    { EDTRR,   0,          0x00000003, 0 },
    { EDRRR,   0,          0x00000001, 0 },
    { EESR,    0,          EESR_W1C,   0 },
    { EESIPR,  0,          0xff7f009f, 0 },
    { TRSCER,  0,          0x0003009f, 0 },
    { RMFCR,   F_KEEP_SWR, 0x0000ffff, 0 },
    { TFTR,    0,          0x000007ff, 0 },
    { FDR,     0,          0x0000071f, 0x0000071f },
    { RMCR,    0,          0x00000001, 0 },
    { RPADIR,  0,          0x001fffff, 0 },
    { FCFTR,   0,          0x001f00ff, 0x001700ff },
    { CSMR,    0,          0x4000003f, 0xc000001a }, /* CSEBL (bit 31) reads 1 */
    { CSSBM,   F_RO,       0,          0 },
    { CSSMR,   F_RO,       0,          0 },
    { ECMR,    0,          0x04bf2063, 0 },
    { RFLR,    0,          0x0003ffff, 0 },
    { ECSR,    0,          0x00000011, 0 },
    { ECSIPR,  0,          0x00000011, 0 },
    { PIR,     0,          0x00000007, 0 },
    { APR,     0,          0x0000ffff, 0 },
    { MPR,     0,          0x0000ffff, 0 },
    { PFTCR,   F_RO,       0,          0 },
    { PFRCR,   F_RO,       0,          0 },
    { TPAUSER, 0,          0x0000ffff, 0 },
    { MAHR,    0,          0xffffffff, 0 },
    { MALR,    0,          0x0000ffff, 0 },
    { CEFCR,   F_COUNTER,  0,          0 },
    { FRECR,   F_COUNTER,  0,          0 },
    { TSFRCR,  F_COUNTER,  0,          0 },
    { TLFRCR,  F_COUNTER,  0,          0 },
    { RFCR,    F_COUNTER,  0,          0 },
    { MAFCR,   F_COUNTER,  0,          0 },
    { ARSTR,   TSU_KEEP,   0x00000001, 0 },          /* reads 0 */
    { TSU_CTRST, TSU_KEEP, 0x00000100, 0 },
    /* TSU_FWSLC, VTAG0, TEN and POST1-4: storage (the CAM filter is not modelled) */
    { TSU_FWSLC, TSU_KEEP, 0xffffffff, 0 },
    { TSU_VTAG0, TSU_KEEP, 0xffffffff, 0 },
    { TSU_ADSBSY, TSU_KEEP | F_RO, 0, 0 },
    { TSU_TEN, TSU_KEEP,   0xffffffff, 0 },
    { TSU_POST1 + 0x0, TSU_KEEP, 0xffffffff, 0 },
    { TSU_POST1 + 0x4, TSU_KEEP, 0xffffffff, 0 },
    { TSU_POST1 + 0x8, TSU_KEEP, 0xffffffff, 0 },
    { TSU_POST1 + 0xc, TSU_KEEP, 0xffffffff, 0 },
    { TXNLCR0, TSU_KEEP | F_KEEP_ARST | F_RO, 0, 0 },
    { TXALCR0, TSU_KEEP | F_KEEP_ARST | F_RO, 0, 0 },
    { RXNLCR0, TSU_KEEP | F_KEEP_ARST | F_RO, 0, 0 },
    { RXALCR0, TSU_KEEP | F_KEEP_ARST | F_RO, 0, 0 },
};

#define ETHER_NREG (RZA1H_ETHER_SIZE / 4)

struct RZA1HEtherState {
    SysBusDevice parent_obj;
    MemoryRegion iomem;
    qemu_irq irq;
    qemu_irq mdc_out, mdio_out, link_out;
    NICState *nic;
    NICConf conf;

    MemoryRegion *memory;       /* the bus the E-DMAC masters, see rza1_bus.h */
    AddressSpace memory_as;
    AddressSpace *as;

    uint32_t r[ETHER_NREG];
    int8_t idx[ETHER_NREG];     /* ether_regs[] index per word, -1 for a hole */
    bool mdio_in;               /* what the PHY drives on MDIO (1 = released) */
    bool link;                  /* last level on "link" */
    bool irq_level;
    uint32_t tx_len;            /* bytes of the frame being gathered; 0 between frames */
    bool tx_mid;                /* a frame's first descriptor is done, its last not yet */
    uint8_t frame[ETHER_MAX_FRAME];
};

#define REG(s, off) ((s)->r[(off) >> 2])

static void ether_update_irq(RZA1HEtherState *s)
{
    bool level;

    if (REG(s, ECSR) & REG(s, ECSIPR)) {
        REG(s, EESR) |= EESR_ECI;
    } else {
        REG(s, EESR) &= ~EESR_ECI;
    }
    level = (REG(s, EESR) & REG(s, EESIPR)) != 0;
    if (level != s->irq_level) {
        s->irq_level = level;
        qemu_set_irq(s->irq, level);
    }
}

/* The PIR pins out to the PHY: MDC, and MDIO as the MAC drives it (released = high). */
static void ether_pir_pins(RZA1HEtherState *s)
{
    uint32_t pir = REG(s, PIR);

    qemu_set_irq(s->mdio_out, (pir & PIR_MMD) ? !!(pir & PIR_MDO) : 1);
    qemu_set_irq(s->mdc_out, !!(pir & PIR_MDC));
}

/* keep: the flag that spares a register from this reset (F_KEEP_SWR or F_KEEP_ARST). The CAM
 * table is not in ether_regs[], so no register reset touches it (ARSTR leaves it, 26.3.1). */
static void ether_reset_regs(RZA1HEtherState *s, int keep)
{
    for (size_t i = 0; i < ARRAY_SIZE(ether_regs); i++) {
        if (!(ether_regs[i].flags & keep)) {
            REG(s, ether_regs[i].off) = ether_regs[i].reset;
        }
    }
    s->tx_len = 0;
    s->tx_mid = false;
    ether_pir_pins(s);
    ether_update_irq(s);
}

static unsigned ether_desc_len(RZA1HEtherState *s)
{
    return 16u << EDMR_DL(REG(s, EDMR));    /* DL 11 is prohibited; 128 is as good as any */
}

static uint32_t ether_ld(RZA1HEtherState *s, hwaddr a)
{
    return address_space_ldl_le(s->as, a, MEMTXATTRS_UNSPECIFIED, NULL);
}

static void ether_st(RZA1HEtherState *s, hwaddr a, uint32_t v)
{
    address_space_stl_le(s->as, a, v, MEMTXATTRS_UNSPECIFIED, NULL);
}

/* Frame data between buffer and memory. DE = 0 is big-endian longword access: on this
 * little-endian bus, frame byte 0 sits at the top of each word, so every word is swapped. */
static void ether_frame_io(RZA1HEtherState *s, hwaddr a, uint8_t *buf, uint32_t len,
                           bool is_write)
{
    if (REG(s, EDMR) & EDMR_DE) {
        address_space_rw(s->as, a, MEMTXATTRS_UNSPECIFIED, buf, len, is_write);
        return;
    }
    for (uint32_t i = 0; i < len; i++) {
        hwaddr b = (a + i) ^ 3;
        address_space_rw(s->as, b, MEMTXATTRS_UNSPECIFIED, &buf[i], 1, is_write);
    }
}

/* -------- transmit -------- */

static void ether_tx(RZA1HEtherState *s)
{
    NetClientState *nc = qemu_get_queue(s->nic);
    bool sent = false, twb = false;

    if ((REG(s, EDTRR) & 3) != 3 || !(REG(s, ECMR) & ECMR_TE)) {
        return;     /* TR waits for TE (26.4.2: TR = 11 "with the TE bit in ECMR set") */
    }
    for (int n = 0; n < ETHER_DESC_WALK; n++) {
        hwaddr d = REG(s, TDFAR);
        uint32_t td0 = ether_ld(s, d);
        uint32_t tdl = ether_ld(s, d + 4) >> 16;
        uint32_t tba = ether_ld(s, d + 8);
        unsigned fp = (td0 >> D0_FP_SHIFT) & 3;

        if (!(td0 & D0_ACT)) {
            if (s->tx_mid) {
                /* A frame cut short: TDE, and the part sends what it had (26.3.41). */
                REG(s, EESR) |= EESR_TDE;
                s->tx_mid = false;
                s->tx_len = 0;
            }
            break;
        }
        if (fp & D0_FP_START) {
            s->tx_len = 0;
        }
        if (s->tx_len + tdl > ETHER_MAX_FRAME) {
            qemu_log_mask(LOG_GUEST_ERROR, "rza1h-ether: transmit frame over %d bytes\n",
                          ETHER_MAX_FRAME);
            tdl = ETHER_MAX_FRAME - s->tx_len;
        }
        ether_frame_io(s, tba, s->frame + s->tx_len, tdl, false);
        s->tx_len += tdl;
        s->tx_mid = true;
        if (fp & D0_FP_END) {
            uint32_t len = s->tx_len;

            if (len < ETHER_MIN_FRAME && !(REG(s, ECMR) & ECMR_DPAD)) {
                memset(s->frame + len, 0, ETHER_MIN_FRAME - len);
                len = ETHER_MIN_FRAME;
            }
            rza1h_debug("ether", "tx %u bytes, type %02x%02x", len, s->frame[12], s->frame[13]);
            qemu_send_packet(nc, s->frame, len);
            REG(s, TXNLCR0)++;
            REG(s, TXALCR0)++;
            sent = true;
            twb |= !!(td0 & TD0_TWBI);
            s->tx_mid = false;
            s->tx_len = 0;
        }
        /* Write-back: the start and end descriptors of a frame, never its middle ones. */
        if (fp) {
            ether_st(s, d, td0 & ~(D0_ACT | TD0_TWBI | TD0_TFE | TD0_TFS));
        }
        REG(s, TDFXR) = d;
        REG(s, TDFFR) = !!(td0 & D0_DLE);
        REG(s, TDFAR) = (td0 & D0_DLE) ? REG(s, TDLAR) : d + ether_desc_len(s);
    }
    REG(s, EDTRR) = 0;
    if (sent) {
        REG(s, EESR) |= EESR_TC;
    }
    if (twb) {
        REG(s, EESR) |= EESR_TWB;
    }
    ether_update_irq(s);
}

/* -------- receive -------- */

static bool ether_rx_on(RZA1HEtherState *s)
{
    return (REG(s, ECMR) & ECMR_RE) && (REG(s, EDRRR) & 1);
}

static bool ether_can_receive(NetClientState *nc)
{
    return ether_rx_on(qemu_get_nic_opaque(nc));
}

/* RDE: the descriptor at RDFAR is not the E-DMAC's. RR clears and reception stops until
 * the firmware writes EDRRR again. */
static void ether_rx_desc_empty(RZA1HEtherState *s)
{
    rza1h_debug("ether", "rx descriptor empty at %08x", REG(s, RDFAR));
    REG(s, EESR) |= EESR_RDE;
    REG(s, EDRRR) = 0;
    ether_update_irq(s);
}

static ssize_t ether_receive(NetClientState *nc, const uint8_t *buf, size_t size)
{
    RZA1HEtherState *s = qemu_get_nic_opaque(nc);
    uint8_t mac[6];
    uint32_t status = 0, total, pos = 0, rfl, pads, padr;
    bool first = true;

    if (!ether_rx_on(s)) {
        return 0;
    }
    if (!(ether_ld(s, REG(s, RDFAR)) & D0_ACT)) {
        ether_rx_desc_empty(s);
        return 0;       /* stays in QEMU's queue; flushed by the next EDRRR write */
    }

    stl_be_p(mac, REG(s, MAHR));
    stw_be_p(mac + 4, REG(s, MALR));
    if (size < 6) {
        return size;
    }
    if (buf[0] & 1) {
        if (!is_broadcast_ether_addr(buf)) {
            status |= EESR_RMAF;    /* multicast; broadcast is not (see the file comment) */
        }
    } else if (!(REG(s, ECMR) & ECMR_PRM) && memcmp(buf, mac, 6)) {
        return size;                /* someone else's */
    }

    /* The frame as the E-DMAC stores it: padded to the wire's minimum, cut at RFLR (which
     * counts the 4 CRC bytes the E-DMAC never stores), RPADIR's zeros inserted. */
    rfl = REG(s, RFLR);
    rfl = (rfl <= 0x5ee ? 1518 : MIN(rfl, 0x20000)) - 4;
    total = MAX(size, ETHER_MIN_FRAME);
    if (total > rfl) {
        status |= EESR_RTLF;
        total = rfl;
    }
    pads = (REG(s, RPADIR) >> 16) & 0x1f;
    padr = REG(s, RPADIR) & 0xffff;
    if (pads && padr > total) {
        pads = 0;
    }
    if (total + pads > ETHER_MAX_FRAME) {
        total = ETHER_MAX_FRAME - pads;
        status |= EESR_RTLF;
    }
    memset(s->frame, 0, total + pads);
    if (pads) {
        memcpy(s->frame, buf, MIN(size, padr));
        if (size > padr) {
            memcpy(s->frame + padr + pads, buf + padr, MIN(size, total) - padr);
        }
    } else {
        memcpy(s->frame, buf, MIN(size, total));
    }
    total += pads;

    for (int n = 0; n < ETHER_DESC_WALK; n++) {
        hwaddr d = REG(s, RDFAR);
        uint32_t rd0 = ether_ld(s, d);
        uint32_t rbl = ether_ld(s, d + 4) >> 16;
        uint32_t rba = ether_ld(s, d + 8);
        uint32_t len, fp = 0;
        bool last;

        if (!(rd0 & D0_ACT)) {
            /* Out of descriptors mid-frame: the rest is lost, as from the part's FIFO. */
            ether_rx_desc_empty(s);
            return size;
        }
        len = MIN(rbl, total - pos);
        ether_frame_io(s, rba, s->frame + pos, len, true);
        pos += len;
        last = pos >= total;
        fp = (first ? D0_FP_START : 0) | (last ? D0_FP_END : 0);
        rd0 = (rd0 & D0_DLE) | fp << D0_FP_SHIFT;
        if (last) {
            uint32_t rfs = status & 0xff;

            rd0 |= rfs << RD0_RFS_SHIFT;
            if (rfs & ~REG(s, TRSCER) & 0xff) {
                rd0 |= RD0_RFE;
            }
            /* RDL: the frame's length (without CRC), valid in the last descriptor. */
            ether_st(s, d + 4, rbl << 16 | (total & 0xffff));
        } else {
            ether_st(s, d + 4, rbl << 16);
        }
        ether_st(s, d, rd0);        /* RACT cleared last: the descriptor is the CPU's */
        REG(s, RDFXR) = d;
        REG(s, RDFFR) = !!(rd0 & D0_DLE);
        REG(s, RDFAR) = (rd0 & D0_DLE) ? REG(s, RDLAR) : d + ether_desc_len(s);
        first = false;
        if (last) {
            break;
        }
    }
    rza1h_debug("ether", "rx %zu bytes, type %02x%02x%s", size,
                size >= 14 ? buf[12] : 0, size >= 14 ? buf[13] : 0,
                pos < total ? " (descriptor walk cut short)" : "");
    REG(s, EESR) |= EESR_FR | status;
    REG(s, RXNLCR0)++;
    REG(s, RXALCR0)++;
    if (!(REG(s, RMCR) & RMCR_RNC)) {
        REG(s, EDRRR) = 0;
    }
    ether_update_irq(s);
    return size;
}

static void ether_set_link(NetClientState *nc)
{
    RZA1HEtherState *s = qemu_get_nic_opaque(nc);
    bool link = nc->peer && !nc->link_down;

    if (link != s->link) {
        rza1h_debug("ether", "link %s", link ? "up" : "down");
        s->link = link;
        qemu_set_irq(s->link_out, link);
    }
}

static NetClientInfo ether_net_info = {
    .type = NET_CLIENT_DRIVER_NIC,
    .size = sizeof(NICState),
    .can_receive = ether_can_receive,
    .receive = ether_receive,
    .link_status_changed = ether_set_link,
};

/* -------- registers -------- */

static uint64_t ether_read(void *opaque, hwaddr off, unsigned size)
{
    RZA1HEtherState *s = opaque;
    int i = s->idx[off >> 2];
    uint32_t v;

    if (i < 0) {
        if (off >= TSU_ADRH0 && off <= TSU_ADRL31) {
            return REG(s, off);
        }
        qemu_log_mask(LOG_UNIMP, "rza1h-ether: read of unknown register +0x%03" HWADDR_PRIx
                      "\n", off);
        return 0;
    }
    switch (off) {
    case EDSR:
    case ARSTR:
        return 0;
    case PIR:
        v = REG(s, PIR);
        if (s->mdio_in && (!(v & PIR_MMD) || (v & PIR_MDO))) {
            v |= PIR_MDI;
        }
        return v;
    default:
        v = REG(s, off);
        if ((ether_regs[i].flags & F_COUNTER) && (REG(s, ECMR) & (1u << 26))) {
            REG(s, off) = 0;    /* TRCCM: cleared by reading */
        }
        return v;
    }
}

static void ether_write(void *opaque, hwaddr off, uint64_t val64, unsigned size)
{
    RZA1HEtherState *s = opaque;
    int i = s->idx[off >> 2];
    uint32_t val = val64, old;

    if (i < 0) {
        if (off >= TSU_ADRH0 && off <= TSU_ADRL31) {
            REG(s, off) = val;
            return;
        }
        qemu_log_mask(LOG_UNIMP, "rza1h-ether: write of unknown register +0x%03" HWADDR_PRIx
                      " = 0x%08x\n", off, val);
        return;
    }
    if (ether_regs[i].flags & F_RO) {
        qemu_log_mask(LOG_GUEST_ERROR, "rza1h-ether: write to read-only +0x%03" HWADDR_PRIx
                      "\n", off);
        return;
    }
    if (ether_regs[i].flags & F_COUNTER) {
        if (!(REG(s, ECMR) & (1u << 26))) {
            REG(s, off) = 0;    /* TRCCM = 0: cleared by any write */
        }
        return;
    }
    old = REG(s, off);
    switch (off) {
    case EDSR:
        return;     /* starts the units, which here are always running */
    case ARSTR:
        if (val & 1) {
            rza1h_debug("ether", "ARSTR: software reset of all blocks");
            ether_reset_regs(s, F_KEEP_ARST);
        }
        return;
    case EDMR:
        if (val & EDMR_SWR) {
            rza1h_debug("ether", "EDMR: E-MAC/E-DMAC software reset");
            ether_reset_regs(s, F_KEEP_SWR);
            return;     /* the reset is over when the firmware next looks: EDMR reads 0 */
        }
        REG(s, EDMR) = val & ether_regs[i].mask;
        return;
    case EESR:
        REG(s, EESR) &= ~(val & EESR_W1C);
        ether_update_irq(s);
        return;
    case ECSR:
        REG(s, ECSR) &= ~(val & 0x11);
        ether_update_irq(s);
        return;
    case EESIPR:
    case ECSIPR:
        REG(s, off) = val & ether_regs[i].mask;
        ether_update_irq(s);
        return;
    case PIR:
        REG(s, PIR) = val & 7;
        if (REG(s, PIR) != old) {
            ether_pir_pins(s);
        }
        return;
    case EDTRR:
        REG(s, EDTRR) = val & 3;
        if (REG(s, EDTRR) == 3) {
            ether_tx(s);
        } else {
            REG(s, EDTRR) = 0;  /* halt: nothing is mid-transfer here */
        }
        return;
    case EDRRR:
        /* RR is set by a write of 1 and is NOT cleared by a write of 0: hardware clears it only
         * on receive-descriptor exhaustion (ether_rx_desc_empty) or an EDMR SWRT|SWRR reset. So a
         * write of 0 is a no-op; writing 1 (re)starts reception from the current RDFAR. */
        if (val & 1) {
            REG(s, EDRRR) = 1;
            if (!(ether_ld(s, REG(s, RDFAR)) & D0_ACT)) {
                ether_rx_desc_empty(s);
            } else if (ether_rx_on(s)) {
                qemu_flush_queued_packets(qemu_get_queue(s->nic));
            }
        }
        return;
    case ECMR:
        REG(s, ECMR) = val & ether_regs[i].mask;
        if ((REG(s, ECMR) & ~old) & ECMR_TE) {
            ether_tx(s);
        }
        if (((REG(s, ECMR) & ~old) & ECMR_RE) && ether_rx_on(s)) {
            qemu_flush_queued_packets(qemu_get_queue(s->nic));
        }
        return;
    case TSU_CTRST:
        if (val & TSU_CTRST_BIT) {
            REG(s, TXNLCR0) = REG(s, TXALCR0) = REG(s, RXNLCR0) = REG(s, RXALCR0) = 0;
        }
        return;
    default:
        REG(s, off) = (old & ~ether_regs[i].mask) | (val & ether_regs[i].mask);
        return;
    }
}

static const MemoryRegionOps ether_ops = {
    .read = ether_read,
    .write = ether_write,
    .endianness = DEVICE_LITTLE_ENDIAN,
    .impl = { .min_access_size = 4, .max_access_size = 4 },
    .valid = { .min_access_size = 1, .max_access_size = 4 },
};

/* MDIO as the PHY drives it (hw/parts/lan8710.c "mdio-out"); 1 = released. */
static void ether_mdio_in(void *opaque, int n, int level)
{
    RZA1HEtherState *s = opaque;

    s->mdio_in = level != 0;
}

static void ether_reset(DeviceState *dev)
{
    RZA1HEtherState *s = RZA1H_ETHER(dev);

    memset(s->r, 0, sizeof(s->r));
    ether_reset_regs(s, 0);
    s->mdio_in = true;
    if (s->nic) {
        ether_set_link(qemu_get_queue(s->nic));
    }
}

static void ether_realize(DeviceState *dev, Error **errp)
{
    RZA1HEtherState *s = RZA1H_ETHER(dev);

    s->as = rza1h_bus_as(s->memory, &s->memory_as, "rza1h-ether");
    memset(s->idx, -1, sizeof(s->idx));
    for (size_t i = 0; i < ARRAY_SIZE(ether_regs); i++) {
        s->idx[ether_regs[i].off >> 2] = i;
    }
    qemu_macaddr_default_if_unset(&s->conf.macaddr);
    s->nic = qemu_new_nic(&ether_net_info, &s->conf, object_get_typename(OBJECT(dev)),
                          dev->id, &dev->mem_reentrancy_guard, s);
    qemu_format_nic_info_str(qemu_get_queue(s->nic), s->conf.macaddr.a);
}

static void ether_init(Object *obj)
{
    RZA1HEtherState *s = RZA1H_ETHER(obj);
    DeviceState *dev = DEVICE(obj);

    memory_region_init_io(&s->iomem, obj, &ether_ops, s, "rza1h-ether", RZA1H_ETHER_SIZE);
    sysbus_init_mmio(SYS_BUS_DEVICE(obj), &s->iomem);
    sysbus_init_irq(SYS_BUS_DEVICE(obj), &s->irq);
    qdev_init_gpio_out_named(dev, &s->mdc_out, "mdc", 1);
    qdev_init_gpio_out_named(dev, &s->mdio_out, "mdio", 1);
    qdev_init_gpio_out_named(dev, &s->link_out, "link", 1);
    qdev_init_gpio_in_named(dev, ether_mdio_in, "mdio-in", 1);
}

static const Property ether_properties[] = {
    DEFINE_NIC_PROPERTIES(RZA1HEtherState, conf),
    DEFINE_PROP_LINK("memory", RZA1HEtherState, memory, TYPE_MEMORY_REGION, MemoryRegion *),
};

static void ether_class_init(ObjectClass *oc, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(oc);

    dc->realize = ether_realize;
    device_class_set_legacy_reset(dc, ether_reset);
    device_class_set_props(dc, ether_properties);
    set_bit(DEVICE_CATEGORY_NETWORK, dc->categories);
    dc->user_creatable = false;     /* part of the SoC; rza1_soc.c "has-ether" */
}

static const TypeInfo ether_info = {
    .name          = TYPE_RZA1H_ETHER,
    .parent        = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(RZA1HEtherState),
    .instance_init = ether_init,
    .class_init    = ether_class_init,
};

static void ether_register_types(void)
{
    type_register_static(&ether_info);
}

type_init(ether_register_types)
