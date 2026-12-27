/*
 * RZ/A1H RIIC (I2C bus interface), master mode, modelled as the part.
 *
 * Why a second RIIC model (21 Nov 2026)
 * -------------------------------------
 * riic.c grew around the IC-7300's EEPROM driver. It is a phase machine
 * (address, memory-high, memory-low, restart, read) that assumes every
 * slave is a 2-byte-addressed EEPROM driven in exactly that order, and it
 * NACKs every device for an EEPROM write cycle after any write. The IC-705
 * talks to a BQ25703A charger and a MAX14656 on the same kind of bus, with
 * a different driver: 1-byte register pointers, multi-byte writes and its
 * own interrupt order. Under riic.c the 705 driver's read went out of step
 * (the address byte was sent twice) and the firmware rewrote its charger
 * set-up for ever. The same fix as MTU2: model the controller and let the
 * board attach real slaves.
 *
 * External shape (agreed with the SoC refactor, so swapping riic.c for this
 * is one line in the SoC): a sysbus device per channel with one MMIO region,
 * a "channel" property, six IRQ outputs in riic.c's order (TEI, RI, TI, SPI,
 * STI, NAKI), and a child I2CBus named "i2c" that the machine attaches
 * slaves to. EEPROM write-cycle behaviour belongs in the slave, not here.
 *
 * Modelled (RZ/A1H hardware manual, RIIC chapter)
 * -----------------------------------------------
 * ICCR2.ST/RS/SP issue start, restart and stop after one bit time.
 * ST/RS set BBSY, MST, TRS and START; the next ICDRT byte is the slave
 * address, and the I2C core's ACK or NACK of it decides NACKF. A read
 * address (bit 0 = 1) switches to master receive with RDRF set, and the
 * driver's dummy ICDRR read clocks in the first data byte.
 *
 * Transmit is double-buffered as on the part. ICDRT moves to the shift
 * register at once when that is idle, so TDRE comes back immediately. TEND
 * rises when a byte has shifted out (9 SCL periods) and nothing is waiting
 * in ICDRT. A slave NACK sets NACKF and stops shifting.
 *
 * Receive: each ICDRR read starts the next byte unless a stop is pending.
 * ICMR3.ACKBT set at receive time NACKs that byte to the slave.
 *
 * ICSR2: START, STOP, NACKF, AL, TMOF, TEND and RDRF clear on a 0 write.
 * TDRE is read-only. ICDRT writes clear TDRE/TEND, and ICDRR reads clear
 * RDRF.
 *
 * IRQs are levels, flag AND enable, from ICIER: TIE/TDRE, TEIE/TEND,
 * RIE/RDRF, NAKIE/NACKF, SPIE/STOP, STIE/START. Whether the GIC treats a
 * line as edge or level is the firmware's choice in GICD_ICFGR, as it is
 * on the chip.
 *
 * Timing: one bit = (BRH.BRH + BRL.BRL + 2) * 2^CKS / PCLK. A byte is 9
 * bits, and a start or stop condition counts as one bit. One QEMUTimer per
 * channel, only while something is in flight.
 *
 * Not modelled: slave mode, arbitration loss, timeouts, SMBus/host notify,
 * the ICCR1 output-control bits beyond reading back idle-high lines, WAIT
 * and RDRFS variants of receive.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include "hw/core/irq.h"
#include "hw/core/qdev-properties.h"
#include "hw/core/sysbus.h"
#include "hw/i2c/i2c.h"
#include "qapi/error.h"
#include "qemu/module.h"
#include "qemu/timer.h"
#include "qom/object.h"

#include "rz_a1h.h"
#include "rza1h_debug.h"

#define TYPE_RZA1H_RIIC_V2 "rza1h-riic-v2"
OBJECT_DECLARE_SIMPLE_TYPE(RZA1HRiic2State, RZA1H_RIIC_V2)

#define R_CR1  0x00
#define R_CR2  0x04
#define R_MR1  0x08
#define R_MR2  0x0c
#define R_MR3  0x10
#define R_FER  0x14
#define R_SER  0x18
#define R_IER  0x1c
#define R_SR1  0x20
#define R_SR2  0x24
#define R_SAR0 0x28
#define R_BRL  0x34
#define R_BRH  0x38
#define R_DRT  0x3c
#define R_DRR  0x40
#define NREGS  (R_DRR / 4 + 1)

#define CR2_ST   0x02
#define CR2_RS   0x04
#define CR2_SP   0x08
#define CR2_TRS  0x20
#define CR2_MST  0x40
#define CR2_BBSY 0x80

#define MR3_ACKBT 0x08

#define IER_NAKIE 0x10
#define IER_SPIE  0x08
#define IER_STIE  0x04
#define IER_TIE   0x80
#define IER_TEIE  0x40
#define IER_RIE   0x20

#define SR2_TDRE  0x80
#define SR2_TEND  0x40
#define SR2_RDRF  0x20
#define SR2_NACKF 0x10
#define SR2_STOP  0x08
#define SR2_START 0x04
#define SR2_W0C   (SR2_TEND | SR2_RDRF | SR2_NACKF | SR2_STOP | SR2_START | 0x03)

#define RIIC_PCLK_HZ 32000000

enum { IRQ_TEI, IRQ_RI, IRQ_TI, IRQ_SPI, IRQ_STI, IRQ_NAKI, NUM_IRQ };

typedef enum {
    OP_NONE,
    OP_START,       /* ST or RS issued, condition pending */
    OP_STOP,        /* SP issued */
    OP_TX,          /* shift register sending `shift` */
    OP_RX,          /* receiving one byte */
} Op;

struct RZA1HRiic2State {
    SysBusDevice parent_obj;
    MemoryRegion iomem;
    qemu_irq irq[NUM_IRQ];
    I2CBus *bus;
    QEMUTimer *timer;
    uint32_t channel;

    uint8_t r[NREGS];
    Op op;
    bool addr_next;     /* the next ICDRT byte is a slave address */
    bool reading;       /* master receive mode */
    bool in_transfer;   /* the I2C core has a transfer open */
    bool drt_full;      /* a byte waits in ICDRT behind the shift register */
    bool stop_pending;  /* SP requested while a byte was in flight */
    uint8_t shift;
};

#define REG(s, off) ((s)->r[(off) / 4])

static int64_t bit_ns(RZA1HRiic2State *s)
{
    unsigned cks = (REG(s, R_MR1) >> 4) & 7;
    unsigned cycles = ((REG(s, R_BRH) & 0x1f) + (REG(s, R_BRL) & 0x1f) + 2) << cks;

    return muldiv64(cycles, NANOSECONDS_PER_SECOND, RIIC_PCLK_HZ);
}

static void update_irqs(RZA1HRiic2State *s)
{
    uint8_t sr2 = REG(s, R_SR2), ier = REG(s, R_IER);

    qemu_set_irq(s->irq[IRQ_TEI], (sr2 & SR2_TEND) && (ier & IER_TEIE));
    qemu_set_irq(s->irq[IRQ_RI], (sr2 & SR2_RDRF) && (ier & IER_RIE));
    qemu_set_irq(s->irq[IRQ_TI], (sr2 & SR2_TDRE) && (ier & IER_TIE));
    qemu_set_irq(s->irq[IRQ_SPI], (sr2 & SR2_STOP) && (ier & IER_SPIE));
    qemu_set_irq(s->irq[IRQ_STI], (sr2 & SR2_START) && (ier & IER_STIE));
    qemu_set_irq(s->irq[IRQ_NAKI], (sr2 & SR2_NACKF) && (ier & IER_NAKIE));
}

static void begin(RZA1HRiic2State *s, Op op, unsigned bits)
{
    s->op = op;
    timer_mod(s->timer, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) + bits * bit_ns(s));
}

/* Move ICDRT into the shift register and start sending it. */
static void start_tx(RZA1HRiic2State *s)
{
    s->shift = REG(s, R_DRT);
    s->drt_full = false;
    REG(s, R_SR2) |= SR2_TDRE;
    begin(s, OP_TX, 9);
}

static void do_stop(RZA1HRiic2State *s)
{
    if (s->in_transfer) {
        i2c_end_transfer(s->bus);
        s->in_transfer = false;
    }
    s->reading = false;
    s->stop_pending = false;
    s->drt_full = false;
    REG(s, R_CR2) &= ~(CR2_BBSY | CR2_MST | CR2_TRS | CR2_SP);
    REG(s, R_SR2) = (REG(s, R_SR2) & ~(SR2_TDRE | SR2_TEND)) | SR2_STOP;
    rza1h_debug("riic2", "riic%u: STOP", s->channel);
}

static void timer_cb(void *opaque)
{
    RZA1HRiic2State *s = opaque;
    Op op = s->op;

    s->op = OP_NONE;
    switch (op) {
    case OP_START:
        REG(s, R_CR2) = (REG(s, R_CR2) & ~(CR2_ST | CR2_RS)) | CR2_BBSY | CR2_MST | CR2_TRS;
        REG(s, R_SR2) |= SR2_START | SR2_TDRE;
        REG(s, R_SR2) &= ~(SR2_TEND | SR2_RDRF);
        s->addr_next = true;
        s->reading = false;
        break;
    case OP_STOP:
        do_stop(s);
        break;
    case OP_TX: {
        bool nack;

        if (s->addr_next) {
            s->addr_next = false;
            /* After RS the I2C core takes a new start on an open transfer
             * as a repeated start, so there is nothing to close first. */
            nack = i2c_start_transfer(s->bus, s->shift >> 1, s->shift & 1) != 0;
            s->in_transfer = !nack;
            rza1h_debug("riic2", "riic%u: address %02x (%s) %s", s->channel, s->shift >> 1,
                        (s->shift & 1) ? "read" : "write", nack ? "NACK" : "ACK");
            if (!nack && (s->shift & 1)) {
                /* Master receive: RDRF with a dummy ICDRR; the driver's
                 * dummy read clocks in the first byte. */
                s->reading = true;
                REG(s, R_CR2) &= ~CR2_TRS;
                REG(s, R_SR2) &= ~(SR2_TDRE | SR2_TEND);
                REG(s, R_DRR) = s->shift;
                REG(s, R_SR2) |= SR2_RDRF;
                break;
            }
        } else {
            nack = i2c_send(s->bus, s->shift) != 0;
            /* Each data byte the master sends: with the address lines this shows every I2C
             * write's word address and payload (the IC-9700 EEPROM-backup proof counts EEPROM
             * writes from it). Reads never pass here. */
            rza1h_debug("riic2", "riic%u: tx %02x%s", s->channel, s->shift, nack ? " NACK" : "");
        }
        if (nack) {
            REG(s, R_SR2) |= SR2_NACKF;
            s->drt_full = false;
            break;
        }
        if (s->drt_full) {
            start_tx(s);
        } else {
            REG(s, R_SR2) |= SR2_TEND;
            if (s->stop_pending) {
                begin(s, OP_STOP, 1);
            }
        }
        break;
    }
    case OP_RX: {
        uint8_t ackbt = REG(s, R_MR3) & MR3_ACKBT;

        REG(s, R_DRR) = s->in_transfer ? i2c_recv(s->bus) : 0xff;
        if (ackbt && s->in_transfer) {
            i2c_nack(s->bus);
        }
        REG(s, R_SR2) |= SR2_RDRF;
        rza1h_debug("riic2", "riic%u: rx %02x%s", s->channel, REG(s, R_DRR),
                    ackbt ? " (NACKed)" : "");
        break;
    }
    case OP_NONE:
        break;
    }
    update_irqs(s);
}

static uint64_t riic2_read(void *opaque, hwaddr offset, unsigned size)
{
    RZA1HRiic2State *s = opaque;
    unsigned idx = offset / 4;
    uint8_t v;

    if (offset % 4 || idx >= NREGS) {
        return 0;
    }
    v = s->r[idx];
    if (offset == R_DRR && s->reading) {
        REG(s, R_SR2) &= ~SR2_RDRF;
        if (REG(s, R_CR2) & CR2_SP) {
            /* SP was set before the last read: no more bytes, just stop. */
            begin(s, OP_STOP, 1);
        } else if (s->op == OP_NONE) {
            begin(s, OP_RX, 9);
        }
        update_irqs(s);
    }
    return v;
}

static void riic2_write(void *opaque, hwaddr offset, uint64_t value, unsigned size)
{
    RZA1HRiic2State *s = opaque;
    unsigned idx = offset / 4;
    uint8_t v = value;

    if (offset % 4 || idx >= NREGS) {
        return;
    }
    switch (offset) {
    case R_CR1:
        /* SCLI/SDAI (bits 1:0) read back the idle-high bus lines. */
        REG(s, R_CR1) = (v & ~0x03) | 0x03;
        break;
    case R_CR2:
        REG(s, R_CR2) = (REG(s, R_CR2) & CR2_BBSY) | (v & ~CR2_BBSY);
        if (v & (CR2_ST | CR2_RS)) {
            begin(s, OP_START, 1);
        } else if (v & CR2_SP) {
            if (s->op == OP_TX) {
                s->stop_pending = true;
            } else if (!s->reading) {
                begin(s, OP_STOP, 1);
            }
            /* While reading, the stop goes out after the final ICDRR read. */
        }
        break;
    case R_SR2:
        REG(s, R_SR2) &= v | ~SR2_W0C;
        break;
    case R_DRT:
        REG(s, R_DRT) = v;
        REG(s, R_SR2) &= ~(SR2_TDRE | SR2_TEND);
        /* Let the TI line fall before start_tx() raises TDRE again: on the
         * part TDRE is low for the PCLK cycles it takes ICDRT to reach the
         * shift register, and an edge-configured TI only fires on that
         * rise. Clearing and re-setting it in one step loses the edge. */
        update_irqs(s);
        if (s->op == OP_TX) {
            s->drt_full = true;     /* shifts out when the current byte ends */
        } else if (s->op == OP_NONE) {
            start_tx(s);
        }
        break;
    case R_DRR:
    case R_SR1:
        break;
    default:
        s->r[idx] = v;
        break;
    }
    update_irqs(s);
}

static const MemoryRegionOps riic2_ops = {
    .read = riic2_read,
    .write = riic2_write,
    .valid.min_access_size = 1,
    .valid.max_access_size = 4,
    .endianness = DEVICE_LITTLE_ENDIAN,
};

static void riic2_reset(DeviceState *dev)
{
    RZA1HRiic2State *s = RZA1H_RIIC_V2(dev);

    timer_del(s->timer);
    memset(s->r, 0, sizeof(s->r));
    REG(s, R_CR1) = 0x1f;
    REG(s, R_MR1) = 0x08;
    REG(s, R_MR2) = 0x06;
    REG(s, R_FER) = 0x72;
    REG(s, R_SER) = 0x09;
    REG(s, R_BRL) = 0xff;
    REG(s, R_BRH) = 0xff;
    REG(s, R_DRT) = 0xff;
    REG(s, R_DRR) = 0xff;
    if (s->in_transfer) {
        i2c_end_transfer(s->bus);
    }
    s->op = OP_NONE;
    s->addr_next = s->reading = s->in_transfer = s->drt_full = s->stop_pending = false;
    update_irqs(s);
}

static void riic2_init(Object *obj)
{
    RZA1HRiic2State *s = RZA1H_RIIC_V2(obj);
    int i;

    memory_region_init_io(&s->iomem, obj, &riic2_ops, s, TYPE_RZA1H_RIIC_V2, RZA1H_RIIC_SIZE);
    sysbus_init_mmio(SYS_BUS_DEVICE(obj), &s->iomem);
    for (i = 0; i < NUM_IRQ; i++) {
        sysbus_init_irq(SYS_BUS_DEVICE(obj), &s->irq[i]);
    }
    s->bus = i2c_init_bus(DEVICE(obj), "i2c");
    s->timer = timer_new_ns(QEMU_CLOCK_VIRTUAL, timer_cb, s);
}

static const Property riic2_props[] = {
    DEFINE_PROP_UINT32("channel", RZA1HRiic2State, channel, 0),
};

static void riic2_class_init(ObjectClass *oc, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(oc);

    device_class_set_props(dc, riic2_props);
    device_class_set_legacy_reset(dc, riic2_reset);
}

static const TypeInfo riic2_info = {
    .name          = TYPE_RZA1H_RIIC_V2,
    .parent        = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(RZA1HRiic2State),
    .instance_init = riic2_init,
    .class_init    = riic2_class_init,
};

static void riic2_register_types(void)
{
    type_register_static(&riic2_info);
}

type_init(riic2_register_types)
