/*
 * RZ/A1H USB 2.0 host/function module (USB0, USB1): see usb.c.
 * SPDX-License-Identifier: GPL-2.0-or-later
 */
#ifndef RZA1H_USB_H
#define RZA1H_USB_H

#define TYPE_RZA1H_USB "rza1h-usb"
#define RZA1H_USB0_BASE 0xE8010000
#define RZA1H_USB1_BASE 0xE8207000
#define RZA1H_USB_SIZE  0x00000200
#define RZA1H_USB0_IRQ  73          /* USBI0; USBI1 is 74 */

#endif
