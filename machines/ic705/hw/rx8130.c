/*
 * Epson RX8130CE real-time clock, I2C 7-bit 0x32 (IC-705 service manual
 * parts list). 705E140 reaches it on RIIC1 right after configuring the
 * charger, and NACKs there stalled boot.
 *
 * Same approach as machines/ic7300/hw/rx8803.c: the time registers are
 * refreshed from qemu_get_timedate() at every read START, so -rtc
 * base=...,clock=vm pins what the radio sees. The RX8130 keeps its clock at
 * 0x10-0x16 (sec, min, hour, week as a one-hot bit, day, month, year, all
 * BCD), not at 0x00 like the RX-8803. The flag register 0x1D reports VLF=0
 * (bit 1, "time lost to low voltage"), so firmware takes the time as valid
 * rather than starting a set-the-clock path. Writes are kept but the next
 * read overwrites the time registers, so setting the clock from the radio
 * does not stick. That matches the 7300 model and is the thing to change if
 * a test needs a guest-set time.
 *
 * Update interrupt (2026-11-22, for the ICAP apps). 705E140 reads the time once, at about
 * 9.7 s of boot, writes Control0 (0x1E) = 0x20, UIE, and then keeps its own clock from the
 * chip's /IRQ: with no interrupt its clock stood still at the boot second for good (the
 * status-bar clock read 12:00 two minutes in, and the time struct at 0x20380653 held
 * second 9 at 30, 60 and 90 s), so the FT8 decoder never saw a period edge and SAT never saw
 * time pass. So: at every second of RTC time (QEMU's virtual clock under clock=vm, which is
 * what the time registers report) the chip sets UF (0x1D bit 5) and, while UIE is set, pulls
 * the "irq" output (open-drain, active low) low for 7.8 ms, then lets it go whether or not
 * UF has been cleared: Epson's update interrupt is a pulse, and the firmware relies on that.
 * It counts edges and never clears UF (the first version held /IRQ low until UF = 0 and got
 * exactly one interrupt, at the UIE write). The board wires it to IRQ0 (RTC_IRQ on P8_2 in
 * the service manual's CPU symbol); 705E140 sets ICR1 to falling edge on IRQ0 at 1.8 s.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include "hw/i2c/i2c.h"
#include "qemu/bcd.h"
#include "qemu/module.h"
#include "qom/object.h"
#include "qemu/timer.h"
#include "hw/core/irq.h"
#include "hw/core/qdev.h"
#include "system/rtc.h"

#include "rza1h_debug.h"

#define TYPE_RX8130 "rx8130"
OBJECT_DECLARE_SIMPLE_TYPE(RX8130State, RX8130)

#define REG_SEC  0x10
#define REG_FLAG 0x1d
#define REG_CTRL0 0x1e
#define FLAG_VLF 0x02
#define FLAG_UF  0x20
#define CTRL0_UIE 0x20

struct RX8130State {
    I2CSlave parent_obj;
    uint8_t regs[0x40];
    uint8_t ptr;
    bool addr_byte;
    QEMUTimer *second, *release;
    qemu_irq irq;               /* /IRQ, active low */
};

#define IRQ_PULSE_NS (NANOSECONDS_PER_SECOND / 128)    /* 7.8 ms */

static void rx8130_release(void *opaque)
{
    qemu_set_irq(((RX8130State *)opaque)->irq, 1);
}

static void rx8130_arm(RX8130State *s)
{
    int64_t now = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);

    timer_mod(s->second, (now / NANOSECONDS_PER_SECOND + 1) * NANOSECONDS_PER_SECOND);
}

static void rx8130_second(void *opaque)
{
    RX8130State *s = opaque;

    s->regs[REG_FLAG] |= FLAG_UF;
    if (s->regs[REG_CTRL0] & CTRL0_UIE) {
        qemu_set_irq(s->irq, 0);
        timer_mod(s->release, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) + IRQ_PULSE_NS);
    }
    rx8130_arm(s);
}

static void rx8130_capture_time(RX8130State *s)
{
    struct tm now;

    qemu_get_timedate(&now, 0);
    s->regs[REG_SEC + 0] = to_bcd(now.tm_sec);
    s->regs[REG_SEC + 1] = to_bcd(now.tm_min);
    s->regs[REG_SEC + 2] = to_bcd(now.tm_hour);
    s->regs[REG_SEC + 3] = 1 << now.tm_wday;
    s->regs[REG_SEC + 4] = to_bcd(now.tm_mday);
    s->regs[REG_SEC + 5] = to_bcd(now.tm_mon + 1);
    s->regs[REG_SEC + 6] = to_bcd(now.tm_year % 100);
    s->regs[REG_FLAG] &= ~FLAG_VLF;
}

static int rx8130_event(I2CSlave *i2c, enum i2c_event event)
{
    RX8130State *s = RX8130(i2c);

    if (event == I2C_START_RECV) {
        rx8130_capture_time(s);
    } else if (event == I2C_START_SEND) {
        s->addr_byte = true;
    }
    return 0;
}

static uint8_t rx8130_recv(I2CSlave *i2c)
{
    RX8130State *s = RX8130(i2c);
    uint8_t v = s->regs[s->ptr];

    rza1h_debug("rx8130", "read reg %02x = %02x", s->ptr, v);
    s->ptr = (s->ptr + 1) & (sizeof(s->regs) - 1);
    return v;
}

static int rx8130_send(I2CSlave *i2c, uint8_t data)
{
    RX8130State *s = RX8130(i2c);

    if (s->addr_byte) {
        s->ptr = data & (sizeof(s->regs) - 1);
        s->addr_byte = false;
        return 0;
    }
    rza1h_debug("rx8130", "write reg %02x = %02x", s->ptr, data);
    s->regs[s->ptr] = data;
    s->ptr = (s->ptr + 1) & (sizeof(s->regs) - 1);
    return 0;
}

static void rx8130_reset(DeviceState *dev)
{
    RX8130State *s = RX8130(dev);

    memset(s->regs, 0, sizeof(s->regs));
    s->ptr = 0;
    s->addr_byte = false;
    rx8130_capture_time(s);
    qemu_set_irq(s->irq, 1);
    rx8130_arm(s);
}

static void rx8130_init(Object *obj)
{
    RX8130State *s = RX8130(obj);

    qdev_init_gpio_out_named(DEVICE(obj), &s->irq, "irq", 1);
    s->second = timer_new_ns(QEMU_CLOCK_VIRTUAL, rx8130_second, s);
    s->release = timer_new_ns(QEMU_CLOCK_VIRTUAL, rx8130_release, s);
}

static void rx8130_class_init(ObjectClass *oc, const void *data)
{
    I2CSlaveClass *isc = I2C_SLAVE_CLASS(oc);

    isc->event = rx8130_event;
    isc->recv = rx8130_recv;
    isc->send = rx8130_send;
    device_class_set_legacy_reset(DEVICE_CLASS(oc), rx8130_reset);
}

static const TypeInfo rx8130_info = {
    .name          = TYPE_RX8130,
    .parent        = TYPE_I2C_SLAVE,
    .instance_size = sizeof(RX8130State),
    .instance_init = rx8130_init,
    .class_init    = rx8130_class_init,
};

static void rx8130_register_types(void)
{
    type_register_static(&rx8130_info);
}

type_init(rx8130_register_types)
