/*
 * lan8710: the SMSC/Microchip LAN8710A 10/100 Ethernet PHY, managed over clause-22 MDIO frames
 * decoded from its MDC/MDIO wires.
 *
 * Why it is a board part and not inside the MAC: on the board the PHY is a separate chip on
 * the MAC's MDC/MDIO pins (IC1901 on the IC-9700, address 0, reset LAN_RSTL on P9_0), and the
 * RZ/A1H ETHER only bit-bangs those pins through PIR (hw/rza1/ether.c). Decoding frames from
 * the wires keeps the MAC model free of any one PHY, and the same part serves another radio
 * that carries it (the IC-7610's LAN is believed to be the same design).
 *
 * Registers (LAN8710A/LAN8720A data sheet, DS00002164; values for MODE[2:0] = 111, "all
 * capable, auto-negotiation enabled", the IC-9700's straps as its firmware programs them back
 * into register 18):
 *   0 BMCR    reset 0x3100; RESET and RESTART_AN self-clear, POWER_DOWN drops the link.
 *   1 BMSR    0x7809 (10/100 half/full, AN able, extended), + LINK and AN_COMPLETE with link.
 *   2/3 PHYID 0x0007 / 0xC0F1 (the "phy-id2" property; LAN8710A rev 1).
 *   4 ANAR    reset 0x01E1.  5 ANLPAR with link: 0x45E1 (partner 10/100 half/full, ACK).
 *   6 ANER    with link: LP_AN_ABLE.
 *   17 MCSR   ENERGYON (bit 1) follows the link.  18 SMR  reset 0x00E0 | PHYAD, storage.
 *   26 SECR   0.  27 CSIR  storage.  29 ISR  read-to-clear (ENERGYON, AN_COMPLETE, LINK_DOWN).
 *   30 IMR    storage (the IRQ pin is not wired on the 9700).
 *   31 PSCSR  AUTODONE (bit 12) and the speed indication (bits 4:2: 110 = 100BASE-TX full).
 * The link partner is always a 100 Mb/s full-duplex, auto-negotiating switch; the link itself
 * is the "link" input (the MAC's NIC: up while it has a backend).
 *
 * MDIO timing, as the RZ/A1 drivers bit-bang it (ETHER PIR, 26.5.2): the PHY samples MDIO on
 * MDC rising edges; for a read, after the 14 bits ST OP PHYAD REGAD it drives the turnaround
 * zero in response to the next rising edge and D15..D0 in response to the 16 after that, so a
 * driver that reads MDI just after raising MDC (the 9700's reads 16 bits after one turnaround
 * clock) sees each bit. Then it releases the line.
 *
 * Interface:
 *   - GPIO in "mdc", "mdio" (the MAC's drive, 1 = released), "link" (1 = cable),
 *     "nrst" (0 = held in reset: deaf, link down; registers reset on release);
 *   - GPIO out "mdio-out": what the PHY drives (1 = released);
 *   - property "phy-addr" (straps; default 0);
 *   - a sysbus device with no MMIO, so that sysbus_realize() puts it in the reset tree.
 * Debug: RZA1H_DEBUG=lan8710 logs every management frame.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include "qemu/log.h"
#include "qemu/module.h"
#include "hw/core/irq.h"
#include "hw/core/qdev.h"
#include "hw/core/qdev-properties.h"
#include "hw/core/sysbus.h"
#include "hw/net/mii.h"
#include "qom/object.h"

#include "rza1h_debug.h"

#define TYPE_LAN8710 "lan8710"
OBJECT_DECLARE_SIMPLE_TYPE(Lan8710State, LAN8710)

/* Vendor-specific registers */
#define PHY_MCSR   17
#define PHY_SMR    18
#define PHY_SECR   26
#define PHY_CSIR   27
#define PHY_ISR    29
#define PHY_IMR    30
#define PHY_PSCSR  31

#define MCSR_ENERGYON  (1 << 1)
#define ISR_ENERGYON   (1 << 7)
#define ISR_AN_COMP    (1 << 6)
#define ISR_LINK_DOWN  (1 << 4)
#define PSCSR_AUTODONE (1 << 12)
#define PSCSR_100FD    (6 << 2)
#define PSCSR_RSVD     (1 << 6)     /* reads 1 in the data sheet's defaults */

#define BMSR_ABILITIES 0x7809       /* 100TX FD/HD, 10T FD/HD, AN able, extended registers */
#define ANLPAR_PARTNER 0x45e1       /* ACK, 100TX FD/HD, 10T FD/HD, 802.3 */

enum { MDIO_IDLE, MDIO_HEADER, MDIO_WRITE, MDIO_READ };

struct Lan8710State {
    SysBusDevice parent_obj;      /* for the reset tree: it has no MMIO */
    qemu_irq mdio_out;
    uint8_t phy_addr;
    uint16_t phy_id2;

    /* pins */
    bool mdc, mdio, cable, in_reset;
    /* management frame decoder */
    int state;
    unsigned ones;          /* consecutive 1 bits: the preamble */
    unsigned nbits;
    uint32_t shift;
    uint16_t rdata;
    /* registers */
    uint16_t bmcr, anar, smr, csir, isr, imr;
    bool linked;            /* the link as reported (cable, not powered down, not in reset) */
};

static void lan8710_drive(Lan8710State *s, bool level)
{
    qemu_set_irq(s->mdio_out, level);
}

static void lan8710_update_link(Lan8710State *s)
{
    bool up = s->cable && !s->in_reset && !(s->bmcr & MII_BMCR_PDOWN);

    if (up != s->linked) {
        s->linked = up;
        s->isr |= up ? (ISR_ENERGYON | ISR_AN_COMP) : ISR_LINK_DOWN;
        rza1h_debug("lan8710", "link %s", up ? "up (100 Mb/s full duplex)" : "down");
    }
}

static void lan8710_reset_regs(Lan8710State *s)
{
    s->bmcr = MII_BMCR_SPEED100 | MII_BMCR_AUTOEN | MII_BMCR_FD;
    s->anar = MII_ANAR_TXFD | MII_ANAR_TX | MII_ANAR_10FD | MII_ANAR_10 | MII_ANAR_CSMACD;
    s->smr = 0x00e0 | s->phy_addr;
    s->csir = 0;
    s->isr = 0;
    s->imr = 0;
    s->state = MDIO_IDLE;
    s->ones = 0;
    lan8710_drive(s, 1);
    lan8710_update_link(s);
}

static uint16_t lan8710_read_reg(Lan8710State *s, unsigned reg)
{
    uint16_t v;

    switch (reg) {
    case MII_BMCR:
        return s->bmcr;
    case MII_BMSR:
        v = BMSR_ABILITIES;
        if (s->linked) {
            v |= MII_BMSR_LINK_ST;
            if (s->bmcr & MII_BMCR_AUTOEN) {
                v |= MII_BMSR_AN_COMP;
            }
        }
        return v;
    case MII_PHYID1:
        return 0x0007;
    case MII_PHYID2:
        return s->phy_id2;
    case MII_ANAR:
        return s->anar;
    case MII_ANLPAR:
        return s->linked ? ANLPAR_PARTNER : 0;
    case MII_ANER:
        return s->linked ? MII_ANER_NWAY : 0;
    case PHY_MCSR:
        return s->linked ? MCSR_ENERGYON : 0;
    case PHY_SMR:
        return s->smr;
    case PHY_SECR:
        return 0;
    case PHY_CSIR:
        return s->csir;
    case PHY_ISR:
        v = s->isr;
        s->isr = 0;
        return v;
    case PHY_IMR:
        return s->imr;
    case PHY_PSCSR:
        return PSCSR_RSVD | (s->linked ? PSCSR_AUTODONE | PSCSR_100FD : 0);
    default:
        qemu_log_mask(LOG_UNIMP, "lan8710: read of reserved register %u\n", reg);
        return 0;
    }
}

static void lan8710_write_reg(Lan8710State *s, unsigned reg, uint16_t v)
{
    switch (reg) {
    case MII_BMCR:
        if (v & MII_BMCR_RESET) {
            lan8710_reset_regs(s);     /* self-clearing; done before the next frame */
            return;
        }
        s->bmcr = v & ~(MII_BMCR_RESET | MII_BMCR_ANRESTART);
        lan8710_update_link(s);
        return;
    case MII_ANAR:
        s->anar = v;
        return;
    case PHY_SMR:
        s->smr = v;     /* MODE and PHYAD; the address answered stays the strapped one */
        return;
    case PHY_CSIR:
        s->csir = v;
        return;
    case PHY_IMR:
        s->imr = v;
        return;
    case MII_BMSR: case MII_PHYID1: case MII_PHYID2: case MII_ANLPAR: case MII_ANER:
    case PHY_MCSR: case PHY_SECR: case PHY_ISR: case PHY_PSCSR:
        return;         /* read-only, or only test bits the model has no use for */
    default:
        qemu_log_mask(LOG_UNIMP, "lan8710: write of reserved register %u = 0x%04x\n", reg, v);
        return;
    }
}

/* One MDC rising edge. */
static void lan8710_clock(Lan8710State *s)
{
    bool bit = s->mdio;

    switch (s->state) {
    case MDIO_IDLE:
        if (bit) {
            s->ones++;
        } else if (s->ones >= 32) {
            s->state = MDIO_HEADER;     /* the 0 of ST = 01 */
            s->shift = 0;
            s->nbits = 1;
        } else {
            s->ones = 0;
        }
        return;
    case MDIO_HEADER:
        s->shift = s->shift << 1 | bit;
        if (++s->nbits < 14) {
            return;
        }
        /* shift: ST[0] OP[1:0] PHYAD[4:0] REGAD[4:0] (ST[1], a 0, consumed above) */
        {
            unsigned st = (s->shift >> 12) & 1, op = (s->shift >> 10) & 3;
            unsigned addr = (s->shift >> 5) & 0x1f, reg = s->shift & 0x1f;

            s->ones = 0;
            s->nbits = 0;
            if (st != 1 || addr != s->phy_addr || (op != 1 && op != 2)) {
                s->state = MDIO_IDLE;   /* not ours: wait for the next preamble */
                return;
            }
            s->shift = reg;
            if (op == 2) {
                s->rdata = lan8710_read_reg(s, reg);
                rza1h_debug("lan8710", "read reg %u = 0x%04x", reg, s->rdata);
                s->state = MDIO_READ;
            } else {
                s->state = MDIO_WRITE;
            }
        }
        return;
    case MDIO_WRITE:
        /* TA (10, ignored), then 16 data bits */
        s->nbits++;
        if (s->nbits <= 2) {
            return;
        }
        s->rdata = s->rdata << 1 | bit;
        if (s->nbits == 18) {
            rza1h_debug("lan8710", "write reg %u = 0x%04x", s->shift, s->rdata);
            lan8710_write_reg(s, s->shift, s->rdata);
            s->state = MDIO_IDLE;
        }
        return;
    case MDIO_READ:
        /* edge 1: the turnaround's 0; edges 2..17: D15..D0; edge 18: release */
        s->nbits++;
        if (s->nbits == 1) {
            lan8710_drive(s, 0);
        } else if (s->nbits <= 17) {
            lan8710_drive(s, (s->rdata >> (17 - s->nbits)) & 1);
        } else {
            lan8710_drive(s, 1);
            s->state = MDIO_IDLE;
            if (s->mdio) {
                s->ones = 1;    /* this edge already began the next preamble */
            }
        }
        return;
    }
}

static void lan8710_mdc(void *opaque, int n, int level)
{
    Lan8710State *s = opaque;
    bool rising = level && !s->mdc;

    s->mdc = level != 0;
    if (rising && !s->in_reset) {
        lan8710_clock(s);
    }
}

static void lan8710_mdio(void *opaque, int n, int level)
{
    LAN8710(opaque)->mdio = level != 0;
}

static void lan8710_link(void *opaque, int n, int level)
{
    Lan8710State *s = opaque;

    s->cable = level != 0;
    lan8710_update_link(s);
}

static void lan8710_nrst(void *opaque, int n, int level)
{
    Lan8710State *s = opaque;
    bool held = !level;

    if (held == s->in_reset) {
        return;
    }
    s->in_reset = held;
    rza1h_debug("lan8710", "nRST %s", held ? "held low" : "released");
    lan8710_reset_regs(s);
}

static void lan8710_reset(DeviceState *dev)
{
    Lan8710State *s = LAN8710(dev);

    s->in_reset = false;
    s->mdio = true;
    lan8710_reset_regs(s);
}

static void lan8710_init(Object *obj)
{
    Lan8710State *s = LAN8710(obj);
    DeviceState *dev = DEVICE(obj);

    qdev_init_gpio_in_named(dev, lan8710_mdc, "mdc", 1);
    qdev_init_gpio_in_named(dev, lan8710_mdio, "mdio", 1);
    qdev_init_gpio_in_named(dev, lan8710_link, "link", 1);
    qdev_init_gpio_in_named(dev, lan8710_nrst, "nrst", 1);
    qdev_init_gpio_out_named(dev, &s->mdio_out, "mdio-out", 1);
}

static const Property lan8710_properties[] = {
    DEFINE_PROP_UINT8("phy-addr", Lan8710State, phy_addr, 0),
    DEFINE_PROP_UINT16("phy-id2", Lan8710State, phy_id2, 0xc0f1),
};

static void lan8710_class_init(ObjectClass *oc, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(oc);

    device_class_set_legacy_reset(dc, lan8710_reset);
    device_class_set_props(dc, lan8710_properties);
}

static const TypeInfo lan8710_info = {
    .name          = TYPE_LAN8710,
    .parent        = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(Lan8710State),
    .instance_init = lan8710_init,
    .class_init    = lan8710_class_init,
};

static void lan8710_register_types(void)
{
    type_register_static(&lan8710_info);
}

type_init(lan8710_register_types)
