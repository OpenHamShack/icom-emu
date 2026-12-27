/*
 * The flasher stub's interface to the host: the header at the start of the image and the
 * mailbox the host fills in before each run. jtag_flash.py mirrors these layouts (FLASHER_*
 * there); change both together and bump FLASHER_VERSION.
 *
 * The header sits at a fixed offset (0x20, right after the vector table) and carries every
 * address the host needs, so the host reads them from flasher.bin itself instead of parsing
 * an ELF or hard-coding a memory map that could drift from the linker script.
 */
#ifndef FLASHER_H
#define FLASHER_H

#include <stdint.h>

#define FLASHER_MAGIC    0x4653484Fu    /* "OHSF" little-endian */
#define FLASHER_VERSION  1u

struct flasher_header {
    uint32_t magic;
    uint32_t version;
    uint32_t load_addr;     /* where the image must be written */
    uint32_t entry;         /* set PC here (ARM state, SVC, IRQ/FIQ masked) to run a command */
    uint32_t done;          /* a command ends at this bkpt */
    uint32_t fault;         /* an unexpected exception ends at this bkpt */
    uint32_t mailbox;
    uint32_t buf;           /* data buffer for READ/PROGRAM/CRC */
    uint32_t buf_size;
    uint32_t stack_top;
    uint32_t bss_start;     /* the host zeroes [bss_start, bss_end) after loading */
    uint32_t bss_end;
};

enum flasher_cmd {
    CMD_PING = 1,           /* result = FLASHER_VERSION; proves the stub runs */
    CMD_ID = 2,             /* result = JEDEC ID, manufacturer in bits 23:16 */
    CMD_RDSR = 3,           /* result = status register */
    CMD_READ = 4,           /* len bytes from flash addr to buf */
    CMD_ERASE_4K = 5,       /* the 4 KiB sector containing addr */
    CMD_ERASE_64K = 6,      /* the 64 KiB block containing addr */
    CMD_PROGRAM = 7,        /* len bytes from buf to flash addr; result = pages programmed */
    CMD_CRC = 8,            /* CRC-32 of each arg-byte granule of [addr, addr+len) into buf */
    CMD_WRSR = 9,           /* write status register = arg (clears block protection) */
    CMD_XIP = 10,           /* leave SPI mode: back to external address space read mode */
};

#define FLAG_BYTEWISE  (1u << 0)    /* 8-bit SPI data transfers instead of 32-bit */

enum flasher_status {
    ST_OK = 0,
    ST_BAD_CMD = 1,
    ST_BAD_ARGS = 2,
    ST_TIMEOUT_TEND = 3,    /* the controller never finished a transfer */
    ST_TIMEOUT_WIP = 4,     /* the flash stayed busy */
    ST_NO_WEL = 5,          /* WREN did not set the write-enable latch */
    ST_SSL_STUCK = 6,       /* chip select would not negate when leaving read mode */
    ST_RUNNING = 0xFFFFFFFFu,   /* set at entry; still there afterwards means it never finished */
};

struct flasher_mailbox {
    uint32_t cmd;
    uint32_t addr;
    uint32_t len;
    uint32_t buf;
    uint32_t arg;
    uint32_t flags;
    uint32_t status;
    uint32_t result;
    uint32_t fault_vector;  /* filled in by the exception path: vector index 1..7 */
    uint32_t fault_lr;
    uint32_t fault_spsr;
};

#endif
