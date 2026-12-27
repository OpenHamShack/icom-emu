/*
 * RZ/A1H RSPI (Renesas serial peripheral interface), master mode, one
 * device per channel (RSPI0-4 at 0xE800C800 + 0x800n), with peripherals on
 * a child SSI bus.
 *
 * Why a second RSPI model (21 Nov 2026)
 * -------------------------------------
 * rspi2.c covers RSPI2 only and has the IC-7300's scope FPGA built in. The
 * IC-705 drives RSPI0 (polling SPSR TEND, then streaming over DMAC ch5) and
 * RSPI3. Its peers are different chips. As with riic_v2: model the
 * controller, and let the board attach SSIPeripherals to the "ssi" bus.
 *
 * External shape: sysbus device, one MMIO region, a "channel" property,
 * IRQ outputs in the order SPEI, SPRI, SPTI, named GPIO outputs "ssl"
 * (4 lines, SSL0-3, active high = asserted) and "dma-tx"/"dma-rx" (request
 * levels for when dmac routes DMARS requests), and an SSIBus child "ssi".
 *
 * Transfers and timing
 * --------------------
 * Every SPDR write clocks one frame through the SSI bus immediately, and the
 * slave's reply goes into the receive queue. The time it takes appears only
 * in the flags: TEND drops and comes back, and received data becomes visible
 * (SPRF, SPRI), once the frames written so far would have shifted out at the
 * programmed bit rate. The reason is the DMAC model. For a peripheral
 * transfer it still writes or reads the whole block in one go rather than
 * per DREQ, so a faithful 8-frame FIFO would overflow under DMA. The
 * receive queue is therefore 4 KiB, and the buffer-count register reports
 * levels capped at 8.
 *
 * Frames written while SPE is 0 wait in the transmit buffer (8 frames, as on the part) and go
 * out when SPE is set. The IC-705 relies on this: 0x2011cf84 writes a serial-flash READ
 * command and address to RSPI4's SPDR and only then writes SPCR = 0xC8. Dropping them left
 * the flash with no command, and the FPGA was never configured.
 *
 * SPDCR.TXDMY (bit 7, as Linux's spi-rspi.c names it) makes the part clock dummy frames by
 * itself, so a receive-only DMA or ISR loop that never writes SPDR still gets data. Modelled
 * as "keep one received frame ready": whenever the receive queue is empty with SPE and
 * TXDMY set, one all-ones frame of the SPDCR.SPLW width is clocked. The IC-705 reads its
 * FPGA flash this way (0x2011d01c: DMAC ch1 SPDR -> fixed RAM, 0x7FFF8 bytes, TXDMY set at
 * 0x2011d0f0).
 *
 * Frame width is the SPDR access size (8, 16 or 32 bits), which is how the
 * Icom drivers seen so far set SPCMD.SPB.
 *
 * Chip select: the first frame after idle asserts the SSL line SPCMD0.SSLA
 * selects. The line is negated when the queued frames have finished, unless
 * SPCMD0.SSLKP keeps it asserted until the next SPE clear or command
 * change. Disabling (SPE 1->0) always negates.
 *
 * Bit rate: Pphi / (2 * (SPBR + 1) * 2^BRDV), with BRDV = SPCMD0 bits 3:2,
 * and P1phi = 66.67 MHz as for the RZ/A1H RSPI.
 *
 * Registers (RZ/A1H manual): SPCR 0x00, SSLP 0x01, SPPCR 0x02, SPSR 0x03,
 * SPDR 0x04, SPSCR 0x08, SPSSR 0x09, SPBR 0x0A, SPDCR 0x0B, SPCKD 0x0C,
 * SSLND 0x0D, SPND 0x0E, SPCMD0-3 0x10-0x16, SPBFCR 0x20, SPBFDR 0x22.
 *
 * IRQs are levels: SPRI = SPRIE & SPRF, SPTI = SPTIE & SPTEF,
 * SPEI = SPEIE & (OVRF | MODF). SPTEF is always 1 because the transmit
 * side never fills. The GIC's edge or level configuration is the
 * firmware's choice.
 *
 * Not modelled: slave mode, MODF, parity, loopback, sequences beyond
 * SPCMD0, real FIFO depth (see above).
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include "hw/core/irq.h"
#include "hw/core/qdev-properties.h"
#include "hw/core/sysbus.h"
#include "hw/ssi/ssi.h"
#include "qapi/error.h"
#include "qemu/module.h"
#include "qemu/timer.h"
#include "qom/object.h"

#include "rza1h_debug.h"

#define TYPE_RZA1H_RSPI_V2 "rza1h-rspi-v2"
OBJECT_DECLARE_SIMPLE_TYPE(RZA1HRspi2vState, RZA1H_RSPI_V2)

#define RSPI_SIZE   0x24
#define R_SPCR   0x00
#define R_SPSR   0x03
#define R_SPDR   0x04
#define R_SPBR   0x0a
#define R_SPCMD0 0x10
#define R_SPBFCR 0x20
#define R_SPBFDR 0x22

#define SPCR_SPRIE 0x80
#define SPCR_SPE   0x40
#define SPCR_SPTIE 0x20
#define SPCR_SPEIE 0x10

#define SPSR_SPRF  0x80
#define SPSR_TEND  0x40
#define SPSR_SPTEF 0x20
#define SPSR_MODF  0x04
#define SPSR_OVRF  0x01

#define R_SPDCR  0x0b
#define SPDCR_TXDMY 0x80
#define SPBFCR_TXRST 0x80
#define SPBFCR_RXRST 0x40

#define SPCMD_SSLKP 0x80

#define RSPI_PCLK_HZ 66666667
#define RXQ 4096
#define TXQ 8                   /* transmit buffer depth, frames */

enum { IRQ_SPEI, IRQ_SPRI, IRQ_SPTI, NUM_IRQ };

struct RZA1HRspi2vState {
    SysBusDevice parent_obj;
    MemoryRegion iomem;
    qemu_irq irq[NUM_IRQ];
    qemu_irq ssl[4];
    qemu_irq dma_tx, dma_rx;
    SSIBus *ssi;
    QEMUTimer *timer;
    uint32_t channel;

    uint8_t regs[RSPI_SIZE];
    uint8_t rxq[RXQ];
    unsigned rx_head, rx_count, rx_visible;   /* visible <= count */
    unsigned rx_pending;        /* frames clocked but not yet "arrived" */
    int64_t busy_until;         /* when the frames written so far finish */
    int ssl_active;             /* asserted line, or -1 */
    uint32_t txq[TXQ];          /* frames written while SPE = 0 */
    uint8_t txq_bits[TXQ];
    unsigned tx_count;
};

static uint16_t spcmd0(RZA1HRspi2vState *s)
{
    return s->regs[R_SPCMD0] | (s->regs[R_SPCMD0 + 1] << 8);
}

static int64_t bit_ns(RZA1HRspi2vState *s)
{
    unsigned brdv = (spcmd0(s) >> 2) & 3;
    uint64_t div = 2ull * (s->regs[R_SPBR] + 1) << brdv;

    return muldiv64(div, NANOSECONDS_PER_SECOND, RSPI_PCLK_HZ);
}

static unsigned rx_trigger(RZA1HRspi2vState *s)
{
    static const uint8_t trg[8] = { 1, 2, 4, 8, 8, 8, 8, 8 };

    return trg[s->regs[R_SPBFCR] & 7];
}

static void set_ssl(RZA1HRspi2vState *s, int line)
{
    if (s->ssl_active == line) {
        return;
    }
    if (s->ssl_active >= 0) {
        qemu_irq_lower(s->ssl[s->ssl_active]);
    }
    s->ssl_active = line;
    if (line >= 0) {
        qemu_irq_raise(s->ssl[line]);
    }
}

static void update(RZA1HRspi2vState *s)
{
    uint8_t spcr = s->regs[R_SPCR];
    uint8_t sr = s->regs[R_SPSR] & (SPSR_MODF | SPSR_OVRF);
    unsigned bfd;

    sr |= SPSR_SPTEF;
    if (!s->rx_pending) {
        sr |= SPSR_TEND;
    }
    if (s->rx_visible >= rx_trigger(s) || (s->rx_visible && !s->rx_pending)) {
        sr |= SPSR_SPRF;
    }
    s->regs[R_SPSR] = sr;
    bfd = MIN(s->rx_visible, 8u);
    s->regs[R_SPBFDR] = bfd;
    s->regs[R_SPBFDR + 1] = 0;

    qemu_set_irq(s->irq[IRQ_SPRI], (spcr & SPCR_SPRIE) && (sr & SPSR_SPRF));
    qemu_set_irq(s->irq[IRQ_SPTI], (spcr & SPCR_SPTIE) && (sr & SPSR_SPTEF));
    qemu_set_irq(s->irq[IRQ_SPEI], (spcr & SPCR_SPEIE) && (sr & (SPSR_MODF | SPSR_OVRF)));
    qemu_set_irq(s->dma_tx, (spcr & SPCR_SPE) && (sr & SPSR_SPTEF));
    qemu_set_irq(s->dma_rx, (spcr & SPCR_SPE) && (sr & SPSR_SPRF));
}

/* Frames written so far have now all shifted out. */
static void timer_cb(void *opaque)
{
    RZA1HRspi2vState *s = opaque;

    s->rx_visible = s->rx_count;
    s->rx_pending = 0;
    if (!(spcmd0(s) & SPCMD_SSLKP)) {
        set_ssl(s, -1);
    }
    update(s);
}

static void clock_frame(RZA1HRspi2vState *s, uint32_t mosi, unsigned bits)
{
    int64_t now = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);
    uint32_t miso;
    unsigned i;

    set_ssl(s, (spcmd0(s) >> 4) & 3);
    miso = ssi_transfer(s->ssi, mosi);
    for (i = 0; i < bits / 8; i++) {
        if (s->rx_count >= RXQ) {
            s->regs[R_SPSR] |= SPSR_OVRF;
            break;
        }
        s->rxq[(s->rx_head + s->rx_count++) % RXQ] = miso >> (8 * i);
    }
    s->rx_pending++;
    s->busy_until = MAX(s->busy_until, now) + bits * bit_ns(s);
    timer_mod(s->timer, s->busy_until);
}

/* SPDCR.TXDMY: keep one received frame ready (see the file comment). */
static void txdmy_fill(RZA1HRspi2vState *s)
{
    static const uint8_t splw_bits[4] = { 8, 8, 16, 32 };

    if ((s->regs[R_SPCR] & SPCR_SPE) && (s->regs[R_SPDCR] & SPDCR_TXDMY) && !s->rx_count) {
        clock_frame(s, 0xffffffffu, splw_bits[(s->regs[R_SPDCR] >> 5) & 3]);
    }
}

static uint64_t rspi_read(void *opaque, hwaddr offset, unsigned size)
{
    RZA1HRspi2vState *s = opaque;
    uint64_t val = 0;
    unsigned i;

    if (offset == R_SPDR) {
        for (i = 0; i < size; i++) {
            txdmy_fill(s);
            if (s->rx_visible) {
                val |= (uint64_t)s->rxq[s->rx_head] << (8 * i);
                s->rx_head = (s->rx_head + 1) % RXQ;
                s->rx_count--;
                s->rx_visible--;
            } else if (s->rx_count) {
                /* Read before the frame "arrived" (DMA moving a whole block
                 * at once): hand it over anyway, the data is already here. */
                val |= (uint64_t)s->rxq[s->rx_head] << (8 * i);
                s->rx_head = (s->rx_head + 1) % RXQ;
                s->rx_count--;
            }
        }
        txdmy_fill(s);
        update(s);
        return val;
    }
    if (offset + size > RSPI_SIZE) {
        return 0;
    }
    memcpy(&val, &s->regs[offset], size);
    return val;
}

static void rspi_write(void *opaque, hwaddr offset, uint64_t value, unsigned size)
{
    RZA1HRspi2vState *s = opaque;
    uint8_t old_spcr = s->regs[R_SPCR];

    if (offset == R_SPDR) {
        if (s->regs[R_SPCR] & SPCR_SPE) {
            clock_frame(s, value, size * 8);
        } else if (s->tx_count < TXQ) {
            s->txq[s->tx_count] = value;
            s->txq_bits[s->tx_count++] = size * 8;
        }
        update(s);
        return;
    }
    if (offset + size > RSPI_SIZE) {
        return;
    }
    if (offset <= R_SPSR && offset + size > R_SPSR) {
        /* OVRF/MODF clear by writing 0; the rest of SPSR is read-only. */
        uint8_t keep = s->regs[R_SPSR];

        memcpy(&s->regs[offset], &value, size);
        s->regs[R_SPSR] = keep & (s->regs[R_SPSR] | ~(SPSR_OVRF | SPSR_MODF));
    } else {
        memcpy(&s->regs[offset], &value, size);
    }
    if (offset <= R_SPBFCR && offset + size > R_SPBFCR) {
        if (s->regs[R_SPBFCR] & SPBFCR_RXRST) {
            s->rx_head = s->rx_count = s->rx_visible = 0;
        }
        if (s->regs[R_SPBFCR] & SPBFCR_TXRST) {
            s->tx_count = 0;
        }
        s->regs[R_SPBFCR] &= ~(SPBFCR_TXRST | SPBFCR_RXRST);
    }
    if ((old_spcr & SPCR_SPE) && !(s->regs[R_SPCR] & SPCR_SPE)) {
        set_ssl(s, -1);
    }
    if (!(old_spcr & SPCR_SPE) && (s->regs[R_SPCR] & SPCR_SPE)) {
        for (unsigned i = 0; i < s->tx_count; i++) {
            clock_frame(s, s->txq[i], s->txq_bits[i]);
        }
        s->tx_count = 0;
    }
    txdmy_fill(s);
    update(s);
}

static const MemoryRegionOps rspi_ops = {
    .read = rspi_read,
    .write = rspi_write,
    .valid.min_access_size = 1,
    .valid.max_access_size = 4,
    .endianness = DEVICE_LITTLE_ENDIAN,
};

static void rspi_reset(DeviceState *dev)
{
    RZA1HRspi2vState *s = RZA1H_RSPI_V2(dev);

    timer_del(s->timer);
    memset(s->regs, 0, sizeof(s->regs));
    s->regs[R_SPSR] = SPSR_TEND | SPSR_SPTEF;
    s->regs[R_SPBR] = 0xff;
    s->regs[R_SPCMD0] = 0x0d;
    s->regs[R_SPCMD0 + 1] = 0x07;
    s->rx_head = s->rx_count = s->rx_visible = s->rx_pending = 0;
    s->tx_count = 0;
    s->busy_until = 0;
    set_ssl(s, -1);
    update(s);
}

static void rspi_init(Object *obj)
{
    RZA1HRspi2vState *s = RZA1H_RSPI_V2(obj);
    int i;

    memory_region_init_io(&s->iomem, obj, &rspi_ops, s, TYPE_RZA1H_RSPI_V2, RSPI_SIZE);
    sysbus_init_mmio(SYS_BUS_DEVICE(obj), &s->iomem);
    for (i = 0; i < NUM_IRQ; i++) {
        sysbus_init_irq(SYS_BUS_DEVICE(obj), &s->irq[i]);
    }
    qdev_init_gpio_out_named(DEVICE(obj), s->ssl, "ssl", 4);
    qdev_init_gpio_out_named(DEVICE(obj), &s->dma_tx, "dma-tx", 1);
    qdev_init_gpio_out_named(DEVICE(obj), &s->dma_rx, "dma-rx", 1);
    s->ssi = ssi_create_bus(DEVICE(obj), "ssi");
    s->timer = timer_new_ns(QEMU_CLOCK_VIRTUAL, timer_cb, s);
    s->ssl_active = -1;
}

static const Property rspi_props[] = {
    DEFINE_PROP_UINT32("channel", RZA1HRspi2vState, channel, 0),
};

static void rspi_class_init(ObjectClass *oc, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(oc);

    device_class_set_props(dc, rspi_props);
    device_class_set_legacy_reset(dc, rspi_reset);
}

static const TypeInfo rspi_info = {
    .name          = TYPE_RZA1H_RSPI_V2,
    .parent        = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(RZA1HRspi2vState),
    .instance_init = rspi_init,
    .class_init    = rspi_class_init,
};

static void rspi_register_types(void)
{
    type_register_static(&rspi_info);
}

type_init(rspi_register_types)
