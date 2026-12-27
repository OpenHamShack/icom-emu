/* IC-9700 board constants. SPDX-License-Identifier: GPL-2.0-or-later */
#ifndef IC9700_H
#define IC9700_H

#define IC9700_SDRAM_BASE   0x0C000000   /* CS3 */
#define IC9700_SDRAM_SIZE   0x00800000   /* IC102 MT48LC4M16A2P, 64 Mbit */
#define IC9700_CS2_BASE     0x08000000
#define IC9700_CS2_SIZE     0x00010000

#define IC9700_CONFIG_FLASH_BASE 0x1C000000  /* SPIBSC1 window: IC331 */
#define IC9700_CONFIG_FLASH_SIZE 0x01000000

#define IC9700_EEPROM_I2C_ADDR 0x50     /* IC191 0x50/0x51, IC192 0x52/0x53 */
#define IC9700_EEPROM_HALF     0x10000  /* 64 KiB per I2C address */

#define IC9700_RTC_I2C_ADDR    0x32     /* IC251 RX-8803 on RIIC1 */

#define TYPE_IC9700_CS2 "ic9700-cs2"
#define TYPE_IC9700_DVDSP "ic9700-dvdsp"
#define IC9700_FPGA_BASE       0x04000000   /* CS1: FPGA register window, ic9700_fpga.c */
#define IC9700_FPGA_SIZE       0x1000

#define TYPE_IC9700_FPGA "ic9700-fpga"
#define TYPE_IC9700_SCIF3UNIT "ic9700-scif3-unit"
#define TYPE_IC9700_AUDIO "ic9700-audio"
#define TYPE_IC9700_FRONT "ic9700-front"

#endif
