/*
 * RZ/A1H USB 2.0 host/function module (USB0 at 0xE8010000, USB1 at
 * 0xE8207000), in function controller mode, with an optional stand-in for
 * the USB host on the other end of the cable.
 *
 * Two modes, chosen by whether either chardev property is set:
 *
 * 1. No chardev (the default; what the IC-7300 and IC-9700 get): registers
 *    only, no USB traffic, exactly as before 22 Nov 2026. The IC-705's USB
 *    driver polls INTSTS0.VBSTS (bit 7, "VBUS present") in a loop (705E140
 *    0x202461a0, millions of reads in a few seconds of boot), so what matters
 *    is a consistent "no cable" (or, when the board says so, "cable present")
 *    answer and a VBINT edge when that changes. INTSTS0 VBSTS follows the
 *    "vbus" property; changing it sets VBINT (bit 15), write-0-to-clear like
 *    the other INTSTS0 status bits. USBIn is high while INTSTS0 & INTENB0 &
 *    VBINT. Everything else is plain storage.
 *
 * 2. With a chardev: the function controller is modelled far enough for the
 *    firmware's own USB device stack to enumerate and move bulk data, and a
 *    small built-in host (host_*) plays the PC. It waits for the
 *    firmware to pull D+ up (SYSCFG0.DPRPU), resets the bus, enumerates
 *    (GET_DESCRIPTOR device, SET_ADDRESS, GET_DESCRIPTOR configuration,
 *    SET_CONFIGURATION), opens each selected CDC-ACM function the way a PC's serial
 *    driver does (SET_LINE_CODING, SET_CONTROL_LINE_STATE), then once per
 *    1 ms frame moves bytes between that function's bulk endpoints and the
 *    chardev. So a socket on the chardev is the radio's USB "COM port", and
 *    the bytes go through the firmware's real USB stack, not around it.
 *    "chardev" / "cdc-function" select the first bridge (function 0 by default);
 *    "chardev-b" / "cdc-function-b" independently select a second (default 1).
 *    Each has bounded RX/TX queues. Chardev writes never block: a full TX
 *    queue leaves that function's IN packet pending, without holding up the
 *    other function. Unbridged IN endpoints are still drained and discarded.
 *
 *    Why a built-in host rather than a USB host protocol on the chardev: the
 *    point is to give tools that speak a serial protocol (hamlib, flrig,
 *    WSJT-X, a script) a serial port. They would otherwise need a USB host
 *    stack of their own on the far side of the socket. What the host sends
 *    is decided by what the firmware's descriptors say, so nothing in here
 *    is specific to one radio.
 *
 *    What is modelled, from the RZ/A1H hardware manual (R01UH0403, chapter
 *    29): device states and DVST (bus reset -> default, SET_ADDRESS handled
 *    in hardware -> address, SET_CONFIGURATION -> configured); control
 *    transfers through the DCP with VALID, CTSQ and CTRT, the ISEL
 *    direction, BEMP per packet sent and BRDY per packet received, CCPL for
 *    the status stage, and STALL; PIPE1-15 configuration through the
 *    PIPESEL window; the three FIFO ports (CFIFO, D0FIFO, D1FIFO) with
 *    CURPIPE, MBW (8/16/32 bit), BIGEND, RCNT, REW, BVAL, BCLR, FRDY and
 *    DTLN; PIPEnCTR PID, BSTS, INBUFM, ACLRM, ATREPM, SQCLR/SQSET/SQMON;
 *    continuous mode (CNTMD: a receive buffer fills until it is full or the
 *    transfer ends; a transmit buffer goes when its plane is full or on
 *    BVAL); SHTNAK; the transaction counters (PIPEnTRE/TRN: the 705's
 *    driver arms each bulk OUT read for one transaction and reads TRN back
 *    to see the transfer has ended); BRDY (BFRE 0 and 1), BEMP and their
 *    enables; SOFR and FRMNUM per frame.
 *
 *    Simplified: every pipe has one buffer plane even with DBLB set (the
 *    firmware sees a double-buffered pipe that never has its second plane
 *    free, which only costs throughput); no DMA requests (DREQE) are raised,
 *    so a driver that moves FIFO data by DMAC would stall here (the 705's
 *    reads D0FIFO with the CPU); NRDY, suspend/resume and isochronous
 *    transfers are not modelled; BRDYM=1 is not modelled. The bus is full
 *    speed unless the firmware sets SYSCFG0.HSE, then high speed (RHST 011),
 *    with no chirp. Host controller mode (DCFM=1) is not modelled at all.
 *    The host sends one packet per pipe per 1 ms frame: 64 KB/s each way at
 *    full speed, far more than CI-V needs.
 *
 *    Debugging: RZA1H_DEBUG=usb logs the host's transfers (setup packets,
 *    descriptors, bulk data); RZA1H_DEBUG=usbreg also logs every register
 *    write and each register read whose value changed (not INTSTS0, which
 *    the firmware polls millions of times).
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include "chardev/char-fe.h"
#include "hw/core/irq.h"
#include "hw/core/qdev-properties.h"
#include "hw/core/qdev-properties-system.h"
#include "hw/core/sysbus.h"
#include "qapi/error.h"
#include "qemu/bswap.h"
#include "qemu/fifo8.h"
#include "qemu/module.h"
#include "qemu/timer.h"
#include "qom/object.h"

#include "usb.h"
#include "rza1h_debug.h"

OBJECT_DECLARE_SIMPLE_TYPE(RZA1HUsbState, RZA1H_USB)

#define USB_SYSCFG0   0x00
#define USB_SYSSTS0   0x04
#define USB_DVSTCTR0  0x08
#define USB_CFIFO     0x14
#define USB_D0FIFO    0x18
#define USB_D1FIFO    0x1c
#define USB_CFIFOSEL  0x20
#define USB_CFIFOCTR  0x22
#define USB_D0FIFOSEL 0x28
#define USB_D0FIFOCTR 0x2a
#define USB_D1FIFOSEL 0x2c
#define USB_D1FIFOCTR 0x2e
#define USB_INTENB0   0x30
#define USB_BRDYENB   0x36
#define USB_NRDYENB   0x38
#define USB_BEMPENB   0x3a
#define USB_INTSTS0   0x40
#define USB_INTSTS1   0x42
#define USB_BRDYSTS   0x46
#define USB_NRDYSTS   0x48
#define USB_BEMPSTS   0x4a
#define USB_FRMNUM    0x4c
#define USB_USBADDR   0x50
#define USB_USBREQ    0x54
#define USB_USBVAL    0x56
#define USB_USBINDX   0x58
#define USB_USBLENG   0x5a
#define USB_DCPCFG    0x5c
#define USB_DCPMAXP   0x5e
#define USB_DCPCTR    0x60
#define USB_PIPESEL   0x64
#define USB_PIPECFG   0x68
#define USB_PIPEBUF   0x6a
#define USB_PIPEMAXP  0x6c
#define USB_PIPEPERI  0x6e
#define USB_PIPE1CTR  0x70
#define USB_PIPEFCTR  0x8c

#define SYSCFG0_USBE   0x0001
#define SYSCFG0_DPRPU  0x0010
#define SYSCFG0_DCFM   0x0040
#define SYSCFG0_HSE    0x0080

#define INTENB0_BRDYE  0x0100
#define INTENB0_NRDYE  0x0200
#define INTENB0_BEMPE  0x0400

#define INTSTS0_VBINT  0x8000
#define INTSTS0_SOFR   0x2000
#define INTSTS0_DVST   0x1000
#define INTSTS0_CTRT   0x0800
#define INTSTS0_BEMP   0x0400
#define INTSTS0_NRDY   0x0200
#define INTSTS0_BRDY   0x0100
#define INTSTS0_VBSTS  0x0080
#define INTSTS0_VALID  0x0008
/* Status bits software clears by writing 0 (VBINT, RESM, SOFR, DVST, CTRT,
 * BEMP, NRDY, BRDY). VBSTS and the DVSQ/VALID/CTSQ fields are read-only. */
#define INTSTS0_W0C    0xff00
/* With the host: the bits that are status rather than derived (BRDY, NRDY and
 * BEMP are the OR of the per-pipe registers, so writing them does nothing). */
#define INTSTS0_W0C_HOST (0xf800 | INTSTS0_VALID)

#define FIFOSEL_RCNT    0x8000
#define FIFOSEL_REW     0x4000
#define FIFOSEL_MBW(v)  (((v) >> 10) & 3)
#define FIFOSEL_BIGEND  0x0100
#define FIFOSEL_ISEL    0x0020
#define FIFOSEL_CURPIPE 0x000f

#define FIFOCTR_BVAL   0x8000
#define FIFOCTR_BCLR   0x4000
#define FIFOCTR_FRDY   0x2000

#define DCPCTR_BSTS    0x8000
#define DCPCTR_SQCLR   0x0100
#define DCPCTR_SQSET   0x0080
#define DCPCTR_SQMON   0x0040
#define DCPCTR_CCPL    0x0004
#define PID_MASK       0x0003
#define PID_NAK        0
#define PID_BUF        1

#define PIPECTR_BSTS    0x8000
#define PIPECTR_INBUFM  0x4000
#define PIPECTR_ATREPM  0x0400
#define PIPECTR_ACLRM   0x0200
#define PIPECTR_SQCLR   0x0100
#define PIPECTR_SQSET   0x0080
#define PIPECTR_SQMON   0x0040

#define PIPECFG_TYPE(v) (((v) >> 14) & 3)
#define PIPECFG_BFRE   0x0400
#define PIPECFG_CNTMD  0x0100
#define PIPECFG_SHTNAK 0x0080
#define PIPECFG_DIR    0x0010
#define PIPECFG_EPNUM  0x000f

#define CTSQ_IDLE      0
#define CTSQ_RD_DATA   1
#define CTSQ_RD_STATUS 2
#define CTSQ_WR_DATA   3
#define CTSQ_WR_STATUS 4
#define CTSQ_ND_STATUS 5

#define DVSQ_POWERED    0
#define DVSQ_DEFAULT    1
#define DVSQ_ADDRESS    2
#define DVSQ_CONFIGURED 3

#define USB_NPIPES     16
#define USB_NCDC       2
#define USB_CHAR_QUEUE 4096
#define USB_BUF_MAX    2048
#define USB_FRAME_NS   1000000          /* full-speed frame, 1 ms */
#define USB_ATTACH_NS  (100 * 1000000)  /* D+ pull-up seen to bus reset */
#define USB_XFER_FRAMES 3000            /* a control transfer the firmware never finishes */

/* One FIFO buffer plane. A transmit buffer is either being written by the CPU
 * (sie == false, len bytes so far) or handed to the SIE for the host to take
 * (sie == true). A receive buffer is either empty and waiting for the host
 * (full == false) or holds a packet for the CPU to read (full == true, rpos
 * bytes read so far; done once all of it is read while BFRE keeps it until
 * BCLR). */
typedef struct UsbBuf {
    uint8_t data[USB_BUF_MAX];
    uint16_t len;
    uint16_t rpos;
    bool sie;
    bool full;
    bool done;
} UsbBuf;

typedef struct UsbPipe {
    uint16_t cfg, buf, maxp, peri;
    uint16_t ctr;          /* the writable PIPEnCTR bits: ATREPM, PID */
    bool seq;              /* SQMON: next data PID is DATA1 */
    bool trenb;            /* PIPEnTRE.TRENB: the transaction counter runs */
    uint16_t trn_set;      /* PIPEnTRN as written: packets in one transfer */
    uint16_t trn_cur;      /* packets counted so far (what PIPEnTRN reads with TRENB) */
    UsbBuf b;
} UsbPipe;

typedef enum {
    HOST_OFF,       /* no cable, or the function has not pulled D+ up */
    HOST_ATTACHED,  /* D+ pulled up; bus reset after USB_ATTACH_NS */
    HOST_ENUM,      /* running control transfers */
    HOST_RUNNING,   /* configured: bulk data both ways */
    HOST_FAILED,    /* enumeration gave up; logged */
} UsbHostState;

typedef enum { XF_SETUP, XF_DATA, XF_STATUS } UsbXferStage;

typedef struct UsbXfer {
    uint8_t setup[8];
    uint8_t out[64];       /* data stage of a control write */
    uint16_t out_len;
    uint16_t out_pos;
    uint8_t in[1024];      /* data stage of a control read */
    uint16_t in_len;
    UsbXferStage stage;
    bool stalled;
    bool status_seen;      /* the status-stage token has been sent once */
    int frames;
} UsbXfer;

typedef struct UsbCdc {
    CharFrontend chr;
    uint32_t function;
    uint8_t comm_if, data_in_ep, data_out_ep;
    Fifo8 rx;                     /* chardev bytes waiting for bulk OUT */
    Fifo8 tx;                     /* bulk IN bytes waiting for the chardev */
    guint write_watch;
    bool queues_created;
} UsbCdc;

struct RZA1HUsbState {
    SysBusDevice parent_obj;
    MemoryRegion iomem;
    qemu_irq irq;
    bool vbus;
    uint8_t regs[RZA1H_USB_SIZE];

    /* Everything below is used only with a chardev. */
    UsbCdc cdc[USB_NCDC];
    bool host;
    UsbPipe pipe[USB_NPIPES];     /* [0] is the DCP's register state */
    UsbBuf dcp_rx;                /* the DCP's receive buffer (ISEL = 0) */
    UsbBuf *dcp_tx;               /* = &pipe[0].b, the DCP's transmit buffer */
    uint16_t intsts0;             /* VBINT..CTRT, VALID, DVSQ, CTSQ */
    uint16_t brdysts, nrdysts, bempsts;
    uint16_t fifosel[3];
    uint16_t frmnum;
    uint8_t addr;
    QEMUTimer *timer;
    UsbHostState hstate;
    int hstep;
    UsbXfer xf;
    uint8_t devdesc[18];
    uint8_t cfgdesc[1024];
    uint16_t cfglen;
    uint8_t cfgval;
    hwaddr trace_a;               /* RZA1H_DEBUG=usbreg: the last read logged */
    uint16_t trace_r;
};

static const hwaddr fifo_port[3] = { USB_CFIFO, USB_D0FIFO, USB_D1FIFO };

/* ---- registers-only mode (no chardev): as before ---- */

static void usb_update_plain(RZA1HUsbState *s)
{
    uint16_t sts = lduw_le_p(&s->regs[USB_INTSTS0]);
    uint16_t enb = lduw_le_p(&s->regs[USB_INTENB0]);

    sts = (sts & ~INTSTS0_VBSTS) | (s->vbus ? INTSTS0_VBSTS : 0);
    stw_le_p(&s->regs[USB_INTSTS0], sts);
    qemu_set_irq(s->irq, (sts & enb & INTSTS0_VBINT) != 0);
}

static uint64_t usb_read_plain(RZA1HUsbState *s, hwaddr offset, unsigned size)
{
    uint64_t val = 0;

    memcpy(&val, &s->regs[offset], size);
    return val;
}

static void usb_write_plain(RZA1HUsbState *s, hwaddr offset, uint64_t value, unsigned size)
{
    uint16_t old = lduw_le_p(&s->regs[USB_INTSTS0]);

    memcpy(&s->regs[offset], &value, size);
    if (offset < USB_INTSTS0 + 2 && offset + size > USB_INTSTS0) {
        uint16_t now = lduw_le_p(&s->regs[USB_INTSTS0]);

        now = (old & ~INTSTS0_W0C) | (old & now & INTSTS0_W0C);
        stw_le_p(&s->regs[USB_INTSTS0], now);
    }
    usb_update_plain(s);
}

/* ---- function controller model (with the host) ---- */

static inline uint16_t reg16(RZA1HUsbState *s, hwaddr off)
{
    return lduw_le_p(&s->regs[off]);
}

static inline void set_reg16(RZA1HUsbState *s, hwaddr off, uint16_t v)
{
    stw_le_p(&s->regs[off], v);
}

static unsigned dvsq(RZA1HUsbState *s)
{
    return (s->intsts0 >> 4) & 7;
}

static void set_dvsq(RZA1HUsbState *s, unsigned state)
{
    s->intsts0 = (s->intsts0 & ~0x0070) | (state << 4) | INTSTS0_DVST;
    rza1h_debug("usb", "device state %u", state);
}

static void set_ctsq(RZA1HUsbState *s, unsigned stage)
{
    s->intsts0 = (s->intsts0 & ~0x0007) | stage | INTSTS0_CTRT;
}

static uint16_t usb_intsts0(RZA1HUsbState *s)
{
    uint16_t v = s->intsts0 & ~(INTSTS0_BRDY | INTSTS0_NRDY | INTSTS0_BEMP | INTSTS0_VBSTS);

    if (s->brdysts & reg16(s, USB_BRDYENB)) {
        v |= INTSTS0_BRDY;
    }
    if (s->nrdysts & reg16(s, USB_NRDYENB)) {
        v |= INTSTS0_NRDY;
    }
    if (s->bempsts & reg16(s, USB_BEMPENB)) {
        v |= INTSTS0_BEMP;
    }
    return v | (s->vbus ? INTSTS0_VBSTS : 0);
}

static void usb_update(RZA1HUsbState *s)
{
    uint16_t sts, enb;

    if (!s->host) {
        usb_update_plain(s);
        return;
    }
    sts = usb_intsts0(s);
    enb = reg16(s, USB_INTENB0);
    qemu_set_irq(s->irq, (sts & enb & 0xff00) != 0);
}

static uint16_t pipe_maxp(RZA1HUsbState *s, int n)
{
    uint16_t m = n ? s->pipe[n].maxp & 0x7ff : reg16(s, USB_DCPMAXP) & 0x7f;

    return m ? m : 64;
}

static bool pipe_is_tx(RZA1HUsbState *s, int n)
{
    return n && (s->pipe[n].cfg & PIPECFG_DIR);
}

static unsigned pipe_pid(RZA1HUsbState *s, int n)
{
    return (n ? s->pipe[n].ctr : reg16(s, USB_DCPCTR)) & PID_MASK;
}

static void buf_clear(UsbBuf *b)
{
    b->len = b->rpos = 0;
    b->sie = b->full = b->done = false;
}

/* The buffer a FIFO port reaches: the DCP's depends on ISEL. */
static UsbBuf *port_buf(RZA1HUsbState *s, int port, int *pipe, bool *tx)
{
    uint16_t sel = s->fifosel[port];
    int n = sel & FIFOSEL_CURPIPE;

    *pipe = n;
    if (n == 0) {
        if (port != 0) {
            return NULL;        /* D0/D1FIFO CURPIPE 0 = no pipe */
        }
        *tx = sel & FIFOSEL_ISEL;
        return *tx ? s->dcp_tx : &s->dcp_rx;
    }
    *tx = pipe_is_tx(s, n);
    return &s->pipe[n].b;
}

static uint16_t usb_fifoctr(RZA1HUsbState *s, int port)
{
    int n;
    bool tx;
    UsbBuf *b = port_buf(s, port, &n, &tx);
    uint16_t v = 0;

    if (!b) {
        return 0;
    }
    if (tx) {
        if (!b->sie) {
            v |= FIFOCTR_FRDY;
        }
    } else if (b->full) {
        v |= FIFOCTR_FRDY;
        if (s->fifosel[port] & FIFOSEL_RCNT) {
            v |= b->len - b->rpos;
        } else if (!b->done || (n && (s->pipe[n].cfg & PIPECFG_BFRE))) {
            v |= b->len;
        }
    }
    return v;
}

/* Hand a transmit buffer to the SIE: the host takes it at its next IN token. */
static void tx_commit(RZA1HUsbState *s, int n, UsbBuf *b)
{
    b->sie = true;
}

/* A receive buffer has been read to the end. */
static void rx_drained(RZA1HUsbState *s, int n, UsbBuf *b)
{
    b->done = true;
    if (n && (s->pipe[n].cfg & PIPECFG_BFRE)) {
        /* BFRE=1: BRDY now, and the buffer stays the CPU's until BCLR. */
        s->brdysts |= 1u << n;
        return;
    }
    buf_clear(b);
}

static uint32_t fifo_read(RZA1HUsbState *s, int port, unsigned size)
{
    int n;
    bool tx;
    UsbBuf *b = port_buf(s, port, &n, &tx);
    uint16_t sel = s->fifosel[port];
    unsigned width = 1u << FIFOSEL_MBW(sel);
    uint32_t v = 0;

    if (!b || tx || !b->full || b->done) {
        return 0;
    }
    width = MIN(width, size);
    for (unsigned i = 0; i < width; i++) {
        uint8_t byte = b->rpos < b->len ? b->data[b->rpos] : 0;

        if (b->rpos < b->len) {
            b->rpos++;
        }
        if (sel & FIFOSEL_BIGEND) {
            v |= (uint32_t)byte << (8 * (size - 1 - i));
        } else {
            v |= (uint32_t)byte << (8 * i);
        }
    }
    if (b->rpos >= b->len) {
        rx_drained(s, n, b);
        usb_update(s);
    }
    return v;
}

static void fifo_write(RZA1HUsbState *s, int port, uint32_t v, unsigned size)
{
    int n;
    bool tx;
    UsbBuf *b = port_buf(s, port, &n, &tx);
    uint16_t sel = s->fifosel[port];
    unsigned width = MIN(1u << FIFOSEL_MBW(sel), size);
    uint16_t maxp;

    if (!b || !tx || b->sie) {
        return;
    }
    /* A packet goes without BVAL once it is MXPS long, or in continuous mode once the
     * buffer plane is full (Table 29.11). */
    if (n ? s->pipe[n].cfg & PIPECFG_CNTMD : reg16(s, USB_DCPCFG) & PIPECFG_CNTMD) {
        maxp = n ? MIN((((s->pipe[n].buf >> 10) & 0x1f) + 1) * 64, USB_BUF_MAX) : 256;
    } else {
        maxp = pipe_maxp(s, n);
    }
    for (unsigned i = 0; i < width && b->len < USB_BUF_MAX; i++) {
        unsigned shift = (sel & FIFOSEL_BIGEND) ? 8 * (size - 1 - i) : 8 * i;

        b->data[b->len++] = v >> shift;
    }
    if (b->len >= maxp) {
        tx_commit(s, n, b);
    }
}

static void fifoctr_write(RZA1HUsbState *s, int port, uint16_t v)
{
    int n;
    bool tx;
    UsbBuf *b = port_buf(s, port, &n, &tx);

    if (!b) {
        return;
    }
    if (v & FIFOCTR_BCLR) {
        buf_clear(b);
    } else if ((v & FIFOCTR_BVAL) && tx && !b->sie) {
        tx_commit(s, n, b);
    }
    usb_update(s);
}

static uint16_t usb_dcpctr(RZA1HUsbState *s)
{
    uint16_t v = reg16(s, USB_DCPCTR) & (DCPCTR_CCPL | PID_MASK);
    bool tx = s->fifosel[0] & FIFOSEL_ISEL;

    if (tx ? !s->dcp_tx->sie : s->dcp_rx.full) {
        v |= DCPCTR_BSTS;
    }
    return v | (s->pipe[0].seq ? DCPCTR_SQMON : 0);
}

static uint16_t usb_pipectr(RZA1HUsbState *s, int n)
{
    UsbPipe *p = &s->pipe[n];
    uint16_t v = p->ctr & (PIPECTR_ATREPM | PIPECTR_ACLRM | PID_MASK);

    if (pipe_is_tx(s, n)) {
        if (!p->b.sie) {
            v |= PIPECTR_BSTS;
        } else {
            v |= PIPECTR_INBUFM;
        }
    } else if (p->b.full) {
        v |= PIPECTR_BSTS | PIPECTR_INBUFM;
    }
    return v | (p->seq ? PIPECTR_SQMON : 0);
}

static void pipectr_write(RZA1HUsbState *s, int n, uint16_t v)
{
    UsbPipe *p = &s->pipe[n];

    if ((v & PIPECTR_ACLRM) && !(p->ctr & PIPECTR_ACLRM)) {
        buf_clear(&p->b);
    }
    if (v & PIPECTR_SQCLR) {
        p->seq = false;
    } else if (v & PIPECTR_SQSET) {
        p->seq = true;
    }
    p->ctr = v & (PIPECTR_ATREPM | PIPECTR_ACLRM | PID_MASK);
}

static void usb_bus_reset(RZA1HUsbState *s)
{
    set_reg16(s, USB_DCPCTR, reg16(s, USB_DCPCTR) & ~(DCPCTR_CCPL | PID_MASK));
    for (int n = 1; n < USB_NPIPES; n++) {
        s->pipe[n].ctr &= ~PID_MASK;
    }
    s->addr = 0;
    s->intsts0 &= ~0x0007;
    set_dvsq(s, DVSQ_DEFAULT);
    rza1h_debug("usb", "bus reset (%s speed)",
                reg16(s, USB_SYSCFG0) & SYSCFG0_HSE ? "high" : "full");
}

/* ---- the host stand-in ---- */

static bool host_connected(RZA1HUsbState *s)
{
    uint16_t cfg = reg16(s, USB_SYSCFG0);

    return s->vbus && (cfg & SYSCFG0_USBE) && (cfg & SYSCFG0_DPRPU) && !(cfg & SYSCFG0_DCFM);
}

static void host_detach(RZA1HUsbState *s)
{
    if (s->hstate != HOST_OFF) {
        rza1h_debug("usb", "host: detached");
    }
    s->hstate = HOST_OFF;
    timer_del(s->timer);
    if (dvsq(s) != DVSQ_POWERED) {
        set_dvsq(s, DVSQ_POWERED);
    }
}

static void host_check_attach(RZA1HUsbState *s)
{
    if (!host_connected(s)) {
        if (s->hstate != HOST_OFF) {
            host_detach(s);
        }
    } else if (s->hstate == HOST_OFF) {
        rza1h_debug("usb", "host: D+ pulled up, bus reset in %d ms", USB_ATTACH_NS / 1000000);
        s->hstate = HOST_ATTACHED;
        timer_mod(s->timer, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) + USB_ATTACH_NS);
    }
}

static void host_hex(const char *what, const uint8_t *d, unsigned n)
{
    if (rza1h_debug_enabled("usb")) {
        g_autoptr(GString) str = g_string_new(NULL);

        for (unsigned i = 0; i < n && i < 160; i++) {
            g_string_append_printf(str, "%02x", d[i]);
        }
        rza1h_debug("usb", "host: %s (%u bytes) %s%s", what, n, str->str, n > 160 ? "..." : "");
    }
}

static void host_setup(RZA1HUsbState *s, uint8_t type, uint8_t req, uint16_t val,
                       uint16_t idx, uint16_t len, const uint8_t *out)
{
    UsbXfer *x = &s->xf;

    memset(x, 0, sizeof(*x));
    x->setup[0] = type;
    x->setup[1] = req;
    stw_le_p(&x->setup[2], val);
    stw_le_p(&x->setup[4], idx);
    stw_le_p(&x->setup[6], len);
    if (out && !(type & 0x80)) {
        x->out_len = MIN(len, sizeof(x->out));
        memcpy(x->out, out, x->out_len);
    }
    x->stage = XF_SETUP;
}

/* The setup packet arrives: section 29.4.6 (2)(a). SET_ADDRESS is answered by the
 * hardware alone. */
static bool host_send_setup(RZA1HUsbState *s)
{
    UsbXfer *x = &s->xf;
    uint8_t type = x->setup[0], req = x->setup[1];
    uint16_t val = lduw_le_p(&x->setup[2]), len = lduw_le_p(&x->setup[6]);

    host_hex("SETUP", x->setup, 8);
    if (type == 0x00 && req == 0x05) {
        s->addr = val & 0x7f;
        set_dvsq(s, s->addr ? DVSQ_ADDRESS : DVSQ_DEFAULT);
        return true;        /* done */
    }
    set_reg16(s, USB_USBREQ, req << 8 | type);
    set_reg16(s, USB_USBVAL, val);
    set_reg16(s, USB_USBINDX, lduw_le_p(&x->setup[4]));
    set_reg16(s, USB_USBLENG, len);
    set_reg16(s, USB_DCPCTR, reg16(s, USB_DCPCTR) & ~(DCPCTR_CCPL | PID_MASK));
    buf_clear(s->dcp_tx);
    buf_clear(&s->dcp_rx);
    s->pipe[0].seq = true;
    s->intsts0 |= INTSTS0_VALID;
    if (len == 0) {
        set_ctsq(s, CTSQ_ND_STATUS);
        x->stage = XF_STATUS;
    } else {
        set_ctsq(s, (type & 0x80) ? CTSQ_RD_DATA : CTSQ_WR_DATA);
        x->stage = XF_DATA;
    }
    return false;
}

/* One frame of a control transfer. Returns true when it has finished. */
static bool host_control_frame(RZA1HUsbState *s)
{
    UsbXfer *x = &s->xf;
    bool rd = x->setup[0] & 0x80;
    uint16_t wlen = lduw_le_p(&x->setup[6]);
    unsigned pid;

    if (x->stage == XF_SETUP) {
        return host_send_setup(s);
    }
    if (++x->frames > USB_XFER_FRAMES) {
        rza1h_debug("usb", "host: control transfer timed out (stage %d)", x->stage);
        x->stalled = true;
        return true;
    }
    if (s->intsts0 & INTSTS0_VALID) {
        return false;       /* the firmware has not taken the request yet: NAK */
    }
    pid = pipe_pid(s, 0);
    if (pid >= 2) {
        rza1h_debug("usb", "host: STALL");
        x->stalled = true;
        return true;
    }
    if (x->stage == XF_DATA) {
        if (pid != PID_BUF) {
            return false;
        }
        if (rd) {
            UsbBuf *b = s->dcp_tx;
            uint16_t n;

            if (!b->sie) {
                return false;
            }
            n = MIN(b->len, sizeof(x->in) - x->in_len);
            memcpy(x->in + x->in_len, b->data, n);
            x->in_len += n;
            buf_clear(b);
            s->pipe[0].seq = !s->pipe[0].seq;
            s->bempsts |= 1;
            if (n < pipe_maxp(s, 0) || x->in_len >= wlen) {
                x->stage = XF_STATUS;
            }
        } else {
            UsbBuf *b = &s->dcp_rx;
            uint16_t n = MIN(pipe_maxp(s, 0), x->out_len - x->out_pos);

            if (b->full) {
                return false;
            }
            memcpy(b->data, x->out + x->out_pos, n);
            b->len = n;
            b->rpos = 0;
            b->full = true;
            b->done = false;
            x->out_pos += n;
            s->pipe[0].seq = !s->pipe[0].seq;
            s->brdysts |= 1;
            if (x->out_pos >= x->out_len) {
                x->stage = XF_STATUS;
            }
        }
        return false;
    }
    /* Status stage: the host's token moves CTSQ on once; the firmware ends it with CCPL. */
    if (!x->status_seen) {
        x->status_seen = true;
        if (rd) {
            set_ctsq(s, CTSQ_RD_STATUS);
        } else if (wlen) {
            set_ctsq(s, CTSQ_WR_STATUS);
        }
        return false;
    }
    if (pid == PID_BUF && (reg16(s, USB_DCPCTR) & DCPCTR_CCPL)) {
        set_ctsq(s, CTSQ_IDLE);
        return true;
    }
    return false;
}

/* Find a bridge's communications interface and the following data interface's
 * bulk endpoints. Only connected bridges require a matching function. */
static bool host_parse_cdc(RZA1HUsbState *s, UsbCdc *c)
{
    const uint8_t *d = s->cfgdesc;
    int found = -1;
    bool in_data = false;

    c->comm_if = c->data_in_ep = c->data_out_ep = 0;
    for (unsigned i = 0; i + 2 <= s->cfglen && d[i] >= 2 && i + d[i] <= s->cfglen;
         i += d[i]) {
        if (d[i + 1] == 4 && d[i] >= 9) {                  /* interface */
            in_data = false;
            if (d[i + 5] == 0x02 && d[i + 6] == 0x02) {
                found++;
                if (found == (int)c->function) {
                    c->comm_if = d[i + 2];
                }
            } else if (d[i + 5] == 0x0a && found == (int)c->function) {
                in_data = true;
            }
        } else if (d[i + 1] == 5 && d[i] >= 7 && in_data) { /* endpoint */
            if ((d[i + 3] & 3) == 2) {
                if (d[i + 2] & 0x80) {
                    c->data_in_ep = d[i + 2] & 0x0f;
                } else {
                    c->data_out_ep = d[i + 2] & 0x0f;
                }
            }
        }
    }
    rza1h_debug("usb", "host: CDC function %u: interface %u, bulk IN %u, bulk OUT %u",
                c->function, c->comm_if, c->data_in_ep, c->data_out_ep);
    return c->data_in_ep && c->data_out_ep;
}

/* Enumeration as a PC does it, one control transfer per step. */
static void host_next_step(RZA1HUsbState *s)
{
    static const uint8_t line_coding[7] = { 0x00, 0xc2, 0x01, 0x00, 0, 0, 8 }; /* 115200 8N1 */

    /* Two class requests for each connected bridge, after the common enumeration. */
    while (s->hstep >= 6 && s->hstep < 6 + 2 * USB_NCDC &&
           !qemu_chr_fe_backend_connected(&s->cdc[(s->hstep - 6) / 2].chr)) {
        s->hstep += 2;
    }
    if (s->hstep >= 6 + 2 * USB_NCDC) {
        rza1h_debug("usb", "host: configured; CDC bulk data running");
        s->hstate = HOST_RUNNING;
        return;
    }
    switch (s->hstep++) {
    case 0:
        host_setup(s, 0x80, 6, 0x0100, 0, 64, NULL);        /* GET_DESCRIPTOR device */
        break;
    case 1:
        host_setup(s, 0x00, 5, 1, 0, 0, NULL);              /* SET_ADDRESS 1 */
        break;
    case 2:
        host_setup(s, 0x80, 6, 0x0100, 0, 18, NULL);
        break;
    case 3:
        host_setup(s, 0x80, 6, 0x0200, 0, 9, NULL);         /* configuration, header */
        break;
    case 4:
        host_setup(s, 0x80, 6, 0x0200, 0, MIN(s->cfglen, sizeof(s->cfgdesc)), NULL);
        break;
    case 5:
        host_setup(s, 0x00, 9, s->cfgval, 0, 0, NULL);      /* SET_CONFIGURATION */
        break;
    default: {
        int step = s->hstep - 7;
        UsbCdc *c = &s->cdc[step / 2];

        if (!(step & 1)) {
            host_setup(s, 0x21, 0x20, 0, c->comm_if, 7, line_coding);
        } else {
            /* DTR on, RTS off, as before: USB SEND/KEYING can map these to PTT/key. */
            host_setup(s, 0x21, 0x22, 0x0001, c->comm_if, 0, NULL);
        }
        break;
    }
    }
}

static void host_step_done(RZA1HUsbState *s)
{
    UsbXfer *x = &s->xf;
    int step = s->hstep - 1;

    if (x->setup[0] & 0x80) {
        host_hex("IN", x->in, x->in_len);
    }
    if (x->stalled && step <= 5) {
        rza1h_debug("usb", "host: enumeration failed at step %d", step);
        s->hstate = HOST_FAILED;
        return;
    }
    switch (step) {
    case 0:
    case 2:
        memcpy(s->devdesc, x->in, MIN(x->in_len, sizeof(s->devdesc)));
        break;
    case 3:
        s->cfglen = x->in_len >= 4 ? lduw_le_p(&x->in[2]) : 9;
        s->cfgval = x->in_len >= 6 ? x->in[5] : 1;
        break;
    case 4:
        s->cfglen = MIN(x->in_len, sizeof(s->cfgdesc));
        memcpy(s->cfgdesc, x->in, s->cfglen);
        for (int i = 0; i < USB_NCDC; i++) {
            UsbCdc *c = &s->cdc[i];

            if (qemu_chr_fe_backend_connected(&c->chr) && !host_parse_cdc(s, c)) {
                rza1h_debug("usb", "host: no CDC-ACM function %u in the configuration",
                            c->function);
                s->hstate = HOST_FAILED;
                return;
            }
        }
        break;
    case 5:
        if (s->cfgval) {
            set_dvsq(s, DVSQ_CONFIGURED);
        }
        break;
    }
    host_next_step(s);
}

static int pipe_for_ep(RZA1HUsbState *s, unsigned ep, bool in)
{
    for (int n = 1; n < USB_NPIPES; n++) {
        uint16_t cfg = s->pipe[n].cfg;

        if (PIPECFG_TYPE(cfg) && (cfg & PIPECFG_EPNUM) == ep && !!(cfg & PIPECFG_DIR) == in) {
            return n;
        }
    }
    return 0;
}

/* An IN token to pipe n: the packet the firmware handed over, if any. */
static int host_in(RZA1HUsbState *s, int n, uint8_t *out)
{
    UsbPipe *p = &s->pipe[n];
    int len;

    if ((p->ctr & PID_MASK) != PID_BUF || !(p->cfg & PIPECFG_DIR)) {
        return -1;
    }
    if (p->ctr & PIPECTR_ATREPM) {
        return 0;
    }
    if (!p->b.sie) {
        return -1;
    }
    len = p->b.len;
    memcpy(out, p->b.data, len);
    buf_clear(&p->b);
    p->seq = !p->seq;
    s->bempsts |= 1u << n;
    if (!(p->cfg & PIPECFG_BFRE)) {
        s->brdysts |= 1u << n;      /* writable again */
    }
    return len;
}

/* An OUT packet to pipe n. False = NAK (not ready), try again next frame. */
static bool host_out(RZA1HUsbState *s, int n, const uint8_t *d, unsigned len)
{
    UsbPipe *p = &s->pipe[n];
    uint16_t maxp = pipe_maxp(s, n);
    unsigned room = (((p->buf >> 10) & 0x1f) + 1) * 64;
    bool end = len < maxp;  /* a short packet ends the transfer */

    if ((p->ctr & PID_MASK) != PID_BUF || (p->cfg & PIPECFG_DIR) || p->b.full) {
        return false;
    }
    if (p->b.len == 0) {
        p->b.rpos = 0;
        p->b.done = false;
    }
    len = MIN(len, USB_BUF_MAX - p->b.len);
    memcpy(p->b.data + p->b.len, d, len);
    p->b.len += len;
    p->seq = !p->seq;
    /* The transaction counter (29.3.37/38): counts full packets, and the transfer ends when
     * it reaches TRNCNT or on a short packet; either way the count goes back to 0. */
    if (p->trenb) {
        if (!end && ++p->trn_cur >= p->trn_set) {
            end = true;
        }
        if (end) {
            p->trn_cur = 0;
        }
    }
    /* Continuous mode keeps filling the buffer until it is full or the transfer ends;
     * otherwise every packet goes to the CPU. */
    if (!(p->cfg & PIPECFG_CNTMD) || end || p->b.len + maxp > MIN(room, USB_BUF_MAX)) {
        p->b.full = true;
        if (!(p->cfg & PIPECFG_BFRE)) {
            s->brdysts |= 1u << n;
        }
    }
    if ((p->cfg & PIPECFG_SHTNAK) && end) {
        p->ctr &= ~PID_MASK;
    }
    return true;
}

static void host_flush_cdc(UsbCdc *c);

static gboolean usb_chr_writable(void *chan, GIOCondition cond, void *opaque)
{
    UsbCdc *c = opaque;

    c->write_watch = 0;
    if (cond & G_IO_OUT) {
        host_flush_cdc(c);
    }
    return G_SOURCE_REMOVE;
}

/* Retain short writes and EAGAIN; a disconnected client can reconnect and
 * drain its own queue later. USB frames also retry backends without watches. */
static void host_flush_cdc(UsbCdc *c)
{
    if (c->write_watch) {
        return;
    }
    while (!fifo8_is_empty(&c->tx) && qemu_chr_fe_backend_open(&c->chr)) {
        uint32_t n;
        const uint8_t *data = fifo8_peek_bufptr(&c->tx, fifo8_num_used(&c->tx), &n);
        int written = qemu_chr_fe_write(&c->chr, data, n);

        if (written > 0) {
            fifo8_drop(&c->tx, written);
        } else {
            if (!written || errno == EAGAIN) {
                c->write_watch = qemu_chr_fe_add_watch(&c->chr, G_IO_OUT | G_IO_HUP,
                                                      usb_chr_writable, c);
            }
            break;
        }
    }
}

static void usb_chr_event(void *opaque, QEMUChrEvent event)
{
    UsbCdc *c = opaque;

    if (event == CHR_EVENT_CLOSED && c->write_watch) {
        g_source_remove(c->write_watch);
        c->write_watch = 0;
    } else if (event == CHR_EVENT_OPENED) {
        host_flush_cdc(c);
    }
}

static void host_data_frame(RZA1HUsbState *s)
{
    uint8_t pkt[USB_BUF_MAX];
    uint16_t bridged_in = 0;

    for (int i = 0; i < USB_NCDC; i++) {
        UsbCdc *c = &s->cdc[i];
        int in, out, len;

        if (!qemu_chr_fe_backend_connected(&c->chr)) {
            continue;
        }
        in = pipe_for_ep(s, c->data_in_ep, true);
        out = pipe_for_ep(s, c->data_out_ep, false);
        host_flush_cdc(c);
        if (out && !fifo8_is_empty(&c->rx)) {
            UsbPipe *p = &s->pipe[out];

            if ((p->ctr & PID_MASK) == PID_BUF && !p->b.full) {
                unsigned n = MIN(fifo8_num_used(&c->rx), pipe_maxp(s, out));

                for (unsigned j = 0; j < n; j++) {
                    pkt[j] = fifo8_pop(&c->rx);
                }
                host_out(s, out, pkt, n);
                host_hex("bulk OUT", pkt, n);
                qemu_chr_fe_accept_input(&c->chr);
            }
        }
        if (in) {
            bridged_in |= 1u << in;
            /* Do not ACK a packet until its entire payload fits this port's queue. */
            if (fifo8_num_free(&c->tx) >= s->pipe[in].b.len &&
                (len = host_in(s, in, pkt)) > 0) {
                host_hex("bulk IN", pkt, len);
                fifo8_push_all(&c->tx, pkt, len);
            }
        }
        host_flush_cdc(c);
    }
    /* Notifications and unbridged functions keep the old drain-and-drop behaviour.
     * A bridged but blocked IN pipe must never be consumed by this fallback. */
    for (int n = 1; n < USB_NPIPES; n++) {
        if (!(bridged_in & (1u << n)) &&
            (s->pipe[n].cfg & PIPECFG_DIR) && s->pipe[n].b.sie) {
            host_in(s, n, pkt);
        }
    }
}

static void host_frame(void *opaque)
{
    RZA1HUsbState *s = opaque;

    if (!host_connected(s)) {
        host_detach(s);
        return;
    }
    s->frmnum = (s->frmnum + 1) & 0x7ff;
    s->intsts0 |= INTSTS0_SOFR;
    switch (s->hstate) {
    case HOST_ATTACHED:
        usb_bus_reset(s);
        s->hstate = HOST_ENUM;
        s->hstep = 0;
        host_next_step(s);
        break;
    case HOST_ENUM:
        if (host_control_frame(s)) {
            host_step_done(s);
        }
        break;
    case HOST_RUNNING:
        host_data_frame(s);
        break;
    default:
        break;
    }
    usb_update(s);
    timer_mod(s->timer, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) + USB_FRAME_NS);
}

static int usb_chr_can_receive(void *opaque)
{
    UsbCdc *c = opaque;

    return fifo8_num_free(&c->rx);
}

static void usb_chr_receive(void *opaque, const uint8_t *buf, int size)
{
    UsbCdc *c = opaque;

    fifo8_push_all(&c->rx, buf, MIN(size, fifo8_num_free(&c->rx)));
}

/* ---- register access with the model ---- */

/* PIPEnTRE/PIPEnTRN: pipes 1-5 at 0x90, B-F at 0xA4, 9 at 0xB8, A at 0xBC; 4 bytes a pipe. */
static int trn_pipe(hwaddr off)
{
    if (off >= 0x90 && off < 0xa4) {
        return (off - 0x90) / 4 + 1;
    }
    if (off >= 0xa4 && off < 0xb8) {
        return (off - 0xa4) / 4 + 0xb;
    }
    if (off >= 0xb8 && off < 0xc0) {
        return (off - 0xb8) / 4 + 9;
    }
    return 0;
}

static uint16_t usb_reg_read(RZA1HUsbState *s, hwaddr off)
{
    int sel = reg16(s, USB_PIPESEL) & 0xf;

    switch (off) {
    case USB_SYSSTS0:
        /* LNST: J state while the pull-up is on and the bus is idle. */
        return host_connected(s) ? 1 : 0;
    case USB_DVSTCTR0: {
        uint16_t v = reg16(s, off) & ~7;

        if (dvsq(s) != DVSQ_POWERED) {
            v |= reg16(s, USB_SYSCFG0) & SYSCFG0_HSE ? 3 : 2;
        }
        return v;
    }
    case USB_CFIFOSEL:
        return s->fifosel[0] & ~FIFOSEL_REW;
    case USB_D0FIFOSEL:
        return s->fifosel[1] & ~FIFOSEL_REW;
    case USB_D1FIFOSEL:
        return s->fifosel[2] & ~FIFOSEL_REW;
    case USB_CFIFOCTR:
        return usb_fifoctr(s, 0);
    case USB_D0FIFOCTR:
        return usb_fifoctr(s, 1);
    case USB_D1FIFOCTR:
        return usb_fifoctr(s, 2);
    case USB_INTSTS0:
        return usb_intsts0(s);
    case USB_BRDYSTS:
        return s->brdysts;
    case USB_NRDYSTS:
        return s->nrdysts;
    case USB_BEMPSTS:
        return s->bempsts;
    case USB_FRMNUM:
        return s->frmnum;
    case USB_USBADDR:
        return s->addr;
    case USB_DCPCTR:
        return usb_dcpctr(s);
    case USB_PIPECFG:
        return sel ? s->pipe[sel].cfg : 0;
    case USB_PIPEBUF:
        return sel ? s->pipe[sel].buf : 0;
    case USB_PIPEMAXP:
        return sel ? s->pipe[sel].maxp : 0;
    case USB_PIPEPERI:
        return sel ? s->pipe[sel].peri : 0;
    }
    if (off >= USB_PIPE1CTR && off <= USB_PIPEFCTR) {
        return usb_pipectr(s, (off - USB_PIPE1CTR) / 2 + 1);
    }
    if (trn_pipe(off)) {
        UsbPipe *p = &s->pipe[trn_pipe(off)];

        if (off & 2) {
            return p->trenb ? p->trn_cur : p->trn_set;
        }
        return p->trenb ? 0x0200 : 0;
    }
    return reg16(s, off);
}

/* A 16-bit register write; mask = the bits the access covered (a byte write
 * covers half). */
static void usb_reg_write(RZA1HUsbState *s, hwaddr off, uint16_t v, uint16_t mask)
{
    int sel = reg16(s, USB_PIPESEL) & 0xf;
    uint16_t merged = (usb_reg_read(s, off) & ~mask) | (v & mask);

    rza1h_debug("usbreg", "w %02x = %04x/%04x", (unsigned)off, v, mask);
    switch (off) {
    case USB_SYSCFG0:
        set_reg16(s, off, merged);
        if (!(merged & SYSCFG0_USBE)) {
            s->addr = 0;
            s->intsts0 &= ~0x0077;
        }
        host_check_attach(s);
        break;
    case USB_CFIFOSEL:
    case USB_D0FIFOSEL:
    case USB_D1FIFOSEL: {
        int port = off == USB_CFIFOSEL ? 0 : off == USB_D0FIFOSEL ? 1 : 2;
        int n;
        bool tx;
        UsbBuf *b;

        s->fifosel[port] = merged;
        if ((merged & FIFOSEL_REW) && (b = port_buf(s, port, &n, &tx)) && !tx && b->full) {
            b->rpos = 0;
            b->done = false;
        }
        break;
    }
    case USB_CFIFOCTR:
        fifoctr_write(s, 0, v & mask);
        break;
    case USB_D0FIFOCTR:
        fifoctr_write(s, 1, v & mask);
        break;
    case USB_D1FIFOCTR:
        fifoctr_write(s, 2, v & mask);
        break;
    case USB_INTSTS0:
        /* Write-0-to-clear on the status bits the access covered. */
        s->intsts0 &= ~(mask & ~v & INTSTS0_W0C_HOST);
        break;
    case USB_BRDYSTS:
        s->brdysts &= ~(mask & ~v);
        break;
    case USB_NRDYSTS:
        s->nrdysts &= ~(mask & ~v);
        break;
    case USB_BEMPSTS:
        s->bempsts &= ~(mask & ~v);
        break;
    case USB_DCPCTR: {
        uint16_t keep = DCPCTR_CCPL | PID_MASK;

        if (merged & DCPCTR_SQCLR) {
            s->pipe[0].seq = false;
        } else if (merged & DCPCTR_SQSET) {
            s->pipe[0].seq = true;
        }
        set_reg16(s, off, (reg16(s, off) & ~keep) | (merged & keep));
        break;
    }
    case USB_PIPECFG:
        if (sel) {
            bool was_tx = pipe_is_tx(s, sel);

            s->pipe[sel].cfg = merged;
            if (!was_tx && pipe_is_tx(s, sel)) {
                s->brdysts |= 1u << sel;    /* DIR 0 -> 1: the buffer is writable */
            }
        }
        break;
    case USB_PIPEBUF:
        if (sel) {
            s->pipe[sel].buf = merged;
        }
        break;
    case USB_PIPEMAXP:
        if (sel) {
            s->pipe[sel].maxp = merged;
        }
        break;
    case USB_PIPEPERI:
        if (sel) {
            s->pipe[sel].peri = merged;
        }
        break;
    case USB_SYSSTS0:
    case USB_FRMNUM:
    case USB_USBADDR:
        break;
    default:
        if (off >= USB_PIPE1CTR && off <= USB_PIPEFCTR) {
            pipectr_write(s, (off - USB_PIPE1CTR) / 2 + 1, merged);
        } else if (trn_pipe(off)) {
            UsbPipe *p = &s->pipe[trn_pipe(off)];

            if (off & 2) {
                p->trn_set = merged;
            } else {
                p->trenb = merged & 0x0200;
                if (merged & 0x0100) {
                    p->trn_cur = 0;     /* TRCLR */
                }
            }
        } else {
            set_reg16(s, off, merged);
        }
        break;
    }
    usb_update(s);
}

static int fifo_port_index(hwaddr off)
{
    for (int i = 0; i < 3; i++) {
        if (off >= fifo_port[i] && off < fifo_port[i] + 4) {
            return i;
        }
    }
    return -1;
}

static uint64_t usb_read(void *opaque, hwaddr offset, unsigned size)
{
    RZA1HUsbState *s = RZA1H_USB(opaque);
    uint64_t val = 0;
    int port;

    if (!s->host) {
        return usb_read_plain(s, offset, size);
    }
    port = fifo_port_index(offset);
    if (port >= 0) {
        val = fifo_read(s, port, size);
        rza1h_debug("usbreg", "r fifo%d = %0*" PRIx64, port, size * 2, val);
        return val;
    }
    for (unsigned i = 0; i < size; ) {
        hwaddr a = (offset + i) & ~1;
        uint16_t r = usb_reg_read(s, a);

        if (a != USB_INTSTS0 && (a != s->trace_a || r != s->trace_r)) {
            rza1h_debug("usbreg", "r %02x = %04x", (unsigned)a, r);
            s->trace_a = a;
            s->trace_r = r;
        }
        if (((offset + i) & 1) || size - i == 1) {
            val |= (uint64_t)((r >> (8 * ((offset + i) & 1))) & 0xff) << (8 * i);
            i++;
        } else {
            val |= (uint64_t)r << (8 * i);
            i += 2;
        }
    }
    return val;
}

static void usb_write(void *opaque, hwaddr offset, uint64_t value, unsigned size)
{
    RZA1HUsbState *s = RZA1H_USB(opaque);
    int port;

    if (!s->host) {
        usb_write_plain(s, offset, value, size);
        return;
    }
    port = fifo_port_index(offset);
    if (port >= 0) {
        fifo_write(s, port, value, size);
        usb_update(s);
        return;
    }
    for (unsigned i = 0; i < size; ) {
        hwaddr a = (offset + i) & ~1;

        if (((offset + i) & 1) || size - i == 1) {
            unsigned sh = 8 * ((offset + i) & 1);

            usb_reg_write(s, a, ((value >> (8 * i)) & 0xff) << sh, 0xff << sh);
            i++;
        } else {
            usb_reg_write(s, a, value >> (8 * i), 0xffff);
            i += 2;
        }
    }
}

static const MemoryRegionOps usb_ops = {
    .read = usb_read,
    .write = usb_write,
    .valid.min_access_size = 1,
    .valid.max_access_size = 4,
    .endianness = DEVICE_LITTLE_ENDIAN,
};

static bool usb_get_vbus(Object *obj, Error **errp)
{
    return RZA1H_USB(obj)->vbus;
}

/* A cable plugged or pulled: VBSTS follows, VBINT latches the change. */
static void usb_set_vbus(Object *obj, bool on, Error **errp)
{
    RZA1HUsbState *s = RZA1H_USB(obj);

    if (s->vbus != on) {
        if (s->host) {
            s->intsts0 |= INTSTS0_VBINT;
        } else {
            uint16_t sts = lduw_le_p(&s->regs[USB_INTSTS0]) | INTSTS0_VBINT;

            stw_le_p(&s->regs[USB_INTSTS0], sts);
        }
        rza1h_debug("usb", "VBUS %s", on ? "on" : "off");
    }
    s->vbus = on;
    if (s->host) {
        host_check_attach(s);
    }
    usb_update(s);
}

static void usb_reset(DeviceState *dev)
{
    RZA1HUsbState *s = RZA1H_USB(dev);

    memset(s->regs, 0, sizeof(s->regs));
    if (s->host) {
        timer_del(s->timer);
        memset(s->pipe, 0, sizeof(s->pipe));
        for (int n = 1; n < USB_NPIPES; n++) {
            s->pipe[n].maxp = 0x40;
        }
        s->pipe[0].seq = true;
        buf_clear(&s->dcp_rx);
        s->intsts0 = s->brdysts = s->nrdysts = s->bempsts = 0;
        memset(s->fifosel, 0, sizeof(s->fifosel));
        s->frmnum = 0;
        s->addr = 0;
        s->hstate = HOST_OFF;
        set_reg16(s, USB_DCPMAXP, 0x40);
        for (int i = 0; i < USB_NCDC; i++) {
            UsbCdc *c = &s->cdc[i];

            if (qemu_chr_fe_backend_connected(&c->chr)) {
                if (c->write_watch) {
                    g_source_remove(c->write_watch);
                    c->write_watch = 0;
                }
                fifo8_reset(&c->rx);
                fifo8_reset(&c->tx);
                c->comm_if = c->data_in_ep = c->data_out_ep = 0;
            }
        }
    }
    usb_update(s);
}

static void usb_realize(DeviceState *dev, Error **errp)
{
    RZA1HUsbState *s = RZA1H_USB(dev);

    if (qemu_chr_fe_backend_connected(&s->cdc[0].chr) &&
        qemu_chr_fe_backend_connected(&s->cdc[1].chr) &&
        s->cdc[0].function == s->cdc[1].function) {
        error_setg(errp, "USB chardev bridges must select different CDC functions");
        return;
    }
    s->host = qemu_chr_fe_backend_connected(&s->cdc[0].chr) ||
              qemu_chr_fe_backend_connected(&s->cdc[1].chr);
    if (!s->host) {
        return;
    }
    s->dcp_tx = &s->pipe[0].b;
    s->timer = timer_new_ns(QEMU_CLOCK_VIRTUAL, host_frame, s);
    for (int i = 0; i < USB_NCDC; i++) {
        UsbCdc *c = &s->cdc[i];

        if (qemu_chr_fe_backend_connected(&c->chr)) {
            fifo8_create(&c->rx, USB_CHAR_QUEUE);
            fifo8_create(&c->tx, USB_CHAR_QUEUE);
            c->queues_created = true;
            qemu_chr_fe_set_handlers(&c->chr, usb_chr_can_receive, usb_chr_receive,
                                     usb_chr_event, NULL, c, NULL, true);
        }
    }
}

static void usb_init(Object *obj)
{
    RZA1HUsbState *s = RZA1H_USB(obj);

    memory_region_init_io(&s->iomem, obj, &usb_ops, s, TYPE_RZA1H_USB, RZA1H_USB_SIZE);
    sysbus_init_mmio(SYS_BUS_DEVICE(obj), &s->iomem);
    sysbus_init_irq(SYS_BUS_DEVICE(obj), &s->irq);
    object_property_add_bool(obj, "vbus", usb_get_vbus, usb_set_vbus);
}

static void usb_finalize(Object *obj)
{
    RZA1HUsbState *s = RZA1H_USB(obj);

    if (s->timer) {
        timer_free(s->timer);
    }
    for (int i = 0; i < USB_NCDC; i++) {
        UsbCdc *c = &s->cdc[i];

        if (c->write_watch) {
            g_source_remove(c->write_watch);
        }
        if (c->queues_created) {
            fifo8_destroy(&c->rx);
            fifo8_destroy(&c->tx);
        }
    }
}

static const Property usb_properties[] = {
    DEFINE_PROP_CHR("chardev", RZA1HUsbState, cdc[0].chr),
    DEFINE_PROP_UINT32("cdc-function", RZA1HUsbState, cdc[0].function, 0),
    DEFINE_PROP_CHR("chardev-b", RZA1HUsbState, cdc[1].chr),
    DEFINE_PROP_UINT32("cdc-function-b", RZA1HUsbState, cdc[1].function, 1),
};

static void usb_class_init(ObjectClass *oc, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(oc);

    device_class_set_legacy_reset(dc, usb_reset);
    device_class_set_props(dc, usb_properties);
    dc->realize = usb_realize;
}

static const TypeInfo usb_info = {
    .name          = TYPE_RZA1H_USB,
    .parent        = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(RZA1HUsbState),
    .instance_init = usb_init,
    .instance_finalize = usb_finalize,
    .class_init    = usb_class_init,
};

static void usb_register_types(void)
{
    type_register_static(&usb_info);
}

type_init(usb_register_types)
