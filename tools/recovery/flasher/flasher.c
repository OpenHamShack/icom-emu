/*
 * RAM-resident SPI-NOR flasher for the RZ/A1H's SPIBSC0, driven over a debugger (JTAG via
 * OpenOCD on a real radio, QEMU's gdbstub in rehearsal). Built for recovering an IC-7300
 * whose boot flash (IC391, EN25Q64) was half-written: no stock tool can program flash behind
 * SPIBSC, so the host loads this into on-chip RAM, fills in the mailbox (flasher.h), points
 * PC at _entry and resumes; the stub does one command and stops at a bkpt.
 *
 * Independent of anything Icom ships: it brings up what it needs itself (module clock, pin
 * mux, SPI operating mode) and assumes nothing about the flash contents, so it works from a
 * cold reset halt on a radio whose base loader is gone.
 *
 * Where the register sequences come from. Every one is copied from code that already runs on
 * this board, not written from the manual alone:
 *   - P9_2..P9_7 to SPIBSC0 (alternate function 2): base.dat's setup_port9_io, flash
 *     0x18004080 (notes/base-loader.md's file offset 0x180040ac minus the 0x2c shift).
 *   - Entering SPI operating mode: the firmware's own driver, which runs from RAM exactly as
 *     this does (body.bin 0x20024cd0): DRCR.SSLN then DRCR.RCF, DRCR = 0, CMNCR = 0x81FFF320.
 *   - Status poll, WREN, erase, page program, WRSR: body.bin 0x20024904, 0x2002497c,
 *     0x20024a60 and 0x20024bb8. Page program sends 32-bit words that the firmware loaded
 *     from RAM with ldr, and then memcmp()s the flash against that RAM, so a word written to
 *     SMWDR0 reaches the flash lowest byte first.
 *   - The SPIBSC0 module clock is STBCR9 bit 3. base.dat never touches it (it runs from the
 *     flash, so the clock is necessarily on); the bit is from the RZ/A1H manual, and the
 *     firmware's use of the same register for RIIC1/RIIC2 (bits 6 and 5) agrees with that
 *     table.
 * One thing is not proven on silicon: the byte order of a 32-bit *read* from SMRDR0. It is
 * assumed to mirror the write. The host checks it before trusting a read (jtag_flash.py
 * compares a read through the stub with the same bytes through the XIP window) and can fall
 * back to 8-bit transfers (FLAG_BYTEWISE), whose lane the firmware's status poll establishes.
 *
 * The flash's own block protection is left to the host: the firmware clears it (WRSR 0)
 * before every erase, and jtag_flash.py does the same when it finds BP bits set.
 */
#include <stdint.h>
#include "flasher.h"

typedef uint32_t u32;
typedef uint16_t u16;
typedef uint8_t u8;

#define REG32(a) (*(volatile u32 *)(a))
#define REG16(a) (*(volatile u16 *)(a))
#define REG8(a)  (*(volatile u8 *)(a))

/* SPIBSC0 */
#define SPIBSC0     0x3FEFA000u
#define CMNCR       REG32(SPIBSC0 + 0x00)
#define DRCR        REG32(SPIBSC0 + 0x0C)
#define SMCR        REG32(SPIBSC0 + 0x20)
#define SMCMR       REG32(SPIBSC0 + 0x24)
#define SMADR       REG32(SPIBSC0 + 0x28)
#define SMENR       REG32(SPIBSC0 + 0x30)
#define SMRDR0      REG32(SPIBSC0 + 0x38)
#define SMWDR0      REG32(SPIBSC0 + 0x40)
#define CMNSR       REG32(SPIBSC0 + 0x48)

#define CMNCR_MD        (1u << 31)      /* 1 = SPI operating mode, 0 = external address read */
#define CMNCR_SPI_MODE  0x81FFF320u     /* the firmware's own value (body.bin 0x20025020) */
#define DRCR_SSLN       (1u << 24)      /* negate SSL held by a burst read */
#define DRCR_RCF        (1u << 9)       /* flush the read cache */
#define SMCR_SPIE       (1u << 0)
#define SMCR_SPIWE      (1u << 1)
#define SMCR_SPIRE      (1u << 2)
#define SMCR_SSLKP      (1u << 8)
#define SMENR_CDE       (1u << 14)
#define SMENR_ADE24     (0x7u << 8)
#define SMENR_SPIDE8    0x8u
#define SMENR_SPIDE32   0xFu
#define CMNSR_TEND      (1u << 0)
#define CMNSR_SSLF      (1u << 1)

/* CPG and ports */
#define STBCR9          REG8(0xFCFE0438u)
#define STBCR9_SPIBSC0  (1u << 3)
#define PORT9_MASK      0xFCu           /* P9_2 SPBCLK_0, P9_3 SPBSSL_0, P9_4..7 SPBIO00..30 */
#define PIBC9           REG16(0xFCFE7024u)
#define PBDC9           REG16(0xFCFE7124u)
#define PIPC9           REG16(0xFCFE7224u)
#define PM9             REG16(0xFCFE3324u)
#define PMC9            REG16(0xFCFE3424u)
#define PFC9            REG16(0xFCFE3524u)
#define PFCE9           REG16(0xFCFE3624u)
#define PFCAE9          REG16(0xFCFE3A24u)

/* EN25Q64 commands (all single-bit SPI, so they do not depend on the XIP read setup) */
#define OP_WRSR     0x01
#define OP_PP       0x02
#define OP_READ     0x03
#define OP_RDSR     0x05
#define OP_WREN     0x06
#define OP_SE4K     0x20
#define OP_RDID     0x9F
#define OP_BE64K    0xD8
#define SR_WIP      0x01
#define SR_WEL      0x02
#define PAGE        256u

/* Loop bounds, not times: the stub knows nothing about the clock tree it finds. A transfer
 * ends in well under a microsecond; a 64 KiB erase takes up to about 2 s, and one status poll
 * costs at least a microsecond, so 20 M polls leaves a wide margin without hanging forever. */
#define TEND_LOOPS  1000000u
#define WIP_LOOPS   20000000u

struct flasher_mailbox mailbox;

static int saved_valid, pins_done;
static u32 saved_cmncr, saved_drcr;
static u32 crc_table[256];

static int wait_tend(void)
{
    for (u32 i = 0; i < TEND_LOOPS; i++) {
        if (CMNSR & CMNSR_TEND) {
            return ST_OK;
        }
    }
    return ST_TIMEOUT_TEND;
}

/* One SPIBSC transfer. keep = leave SSL asserted, so the next transfer continues the command. */
static int xfer(u32 enr, u32 smcr, int keep)
{
    SMENR = enr;
    SMCR = smcr | SMCR_SPIE | (keep ? SMCR_SSLKP : 0);
    return wait_tend();
}

static int command(u8 op, int keep)
{
    SMCMR = (u32)op << 16;
    return xfer(SMENR_CDE, 0, keep);
}

static int command_addr(u8 op, u32 addr, int keep)
{
    SMCMR = (u32)op << 16;
    SMADR = addr;
    return xfer(SMENR_CDE | SMENR_ADE24, 0, keep);
}

static int read_status(u8 *sr)
{
    int st = command(OP_RDSR, 1);

    if (st == ST_OK) {
        st = xfer(SMENR_SPIDE8, SMCR_SPIRE, 0);
    }
    *sr = SMRDR0 & 0xff;
    return st;
}

static int wait_ready(void)
{
    u8 sr = SR_WIP;

    for (u32 i = 0; i < WIP_LOOPS; i++) {
        int st = read_status(&sr);

        if (st != ST_OK) {
            return st;
        }
        if (!(sr & SR_WIP)) {
            return ST_OK;
        }
    }
    return ST_TIMEOUT_WIP;
}

static int write_enable(void)
{
    u8 sr;
    int st = command(OP_WREN, 0);

    if (st == ST_OK) {
        st = read_status(&sr);
    }
    if (st == ST_OK && !(sr & SR_WEL)) {
        st = ST_NO_WEL;
    }
    return st;
}

/* Module clock and pin mux, once per load. The mux is base.dat's sequence, but it is skipped
 * when the pins already carry SPIBSC0: rewriting it briefly hands them back to GPIO, and
 * there is no reason to glitch chip select on a flash we are about to program. */
static void hw_init(void)
{
    if (STBCR9 & STBCR9_SPIBSC0) {
        STBCR9 &= ~STBCR9_SPIBSC0;
        (void)STBCR9;               /* the manual's dummy read after an STBCR write */
    }
    if (pins_done) {
        return;
    }
    pins_done = 1;
    if ((PMC9 & PORT9_MASK) == PORT9_MASK && (PFC9 & PORT9_MASK) == PORT9_MASK &&
        !(PFCE9 & PORT9_MASK) && !(PFCAE9 & PORT9_MASK)) {
        return;
    }
    PIBC9 &= ~PORT9_MASK;
    PBDC9 &= ~PORT9_MASK;
    PM9 |= PORT9_MASK;
    PMC9 &= ~PORT9_MASK;
    PIPC9 &= ~PORT9_MASK;
    PBDC9 |= PORT9_MASK;
    PFC9 |= PORT9_MASK;
    PFCE9 &= ~PORT9_MASK;
    PFCAE9 &= ~PORT9_MASK;
    PIPC9 |= PORT9_MASK;
    PMC9 |= PORT9_MASK;
}

/* External address read mode -> SPI operating mode. The read-mode settings are saved the
 * first time, so CMD_XIP can put back exactly what was there (the boot ROM's defaults after a
 * cold reset, base.dat's quad-I/O setup after a warm one). */
static int spi_mode(void)
{
    int st;

    if (CMNCR & CMNCR_MD) {
        return ST_OK;
    }
    if (!saved_valid) {
        saved_cmncr = CMNCR;
        saved_drcr = DRCR;
        saved_valid = 1;
    }
    st = wait_tend();
    if (st != ST_OK) {
        return st;
    }
    DRCR = (DRCR & ~DRCR_RCF) | DRCR_SSLN;
    for (u32 i = 0; (CMNSR & CMNSR_SSLF); i++) {
        if (i >= TEND_LOOPS) {
            return ST_SSL_STUCK;
        }
    }
    DRCR = (DRCR & ~DRCR_SSLN) | DRCR_RCF;
    DRCR = 0;
    CMNCR = CMNCR_SPI_MODE;
    (void)CMNCR;
    return ST_OK;
}

static int xip_mode(void)
{
    int st;

    if (!(CMNCR & CMNCR_MD)) {
        return ST_OK;
    }
    st = wait_tend();
    if (st != ST_OK) {
        return st;
    }
    if (saved_valid) {
        CMNCR = saved_cmncr & ~CMNCR_MD;
        DRCR = (saved_drcr & ~DRCR_SSLN) | DRCR_RCF;
    } else {
        /* Entered already in SPI mode, so nothing to restore: base.dat's own read-mode
         * CMNCR (config_spi then setup_spi), keeping the burst settings DRCR has. */
        CMNCR = ((CMNCR & 0xFE000C87u) | 0x017F7300u) & 0x7F7F7FDCu;
        DRCR |= DRCR_RCF;
    }
    (void)DRCR;
    return ST_OK;
}

static int flash_id(u32 *id)
{
    int st = command(OP_RDID, 1);

    *id = 0;
    for (int i = 0; i < 3 && st == ST_OK; i++) {
        st = xfer(SMENR_SPIDE8, SMCR_SPIRE, i < 2);
        *id = (*id << 8) | (SMRDR0 & 0xff);
    }
    return st;
}

/* Stream n bytes from flash addr. sink(ctx, word, nbytes) takes each 1- or 4-byte piece. */
typedef void (*sink_fn)(void *ctx, u32 data, u32 nbytes);

static int flash_stream(u32 addr, u32 n, int bytewise, sink_fn sink, void *ctx)
{
    int st = command_addr(OP_READ, addr, n != 0);

    while (st == ST_OK && n) {
        u32 step = (!bytewise && n >= 4) ? 4 : 1;

        st = xfer(step == 4 ? SMENR_SPIDE32 : SMENR_SPIDE8, SMCR_SPIRE, n > step);
        sink(ctx, step == 4 ? SMRDR0 : (SMRDR0 & 0xff), step);
        n -= step;
    }
    return st;
}

static void sink_buf(void *ctx, u32 data, u32 nbytes)
{
    u8 **p = ctx;

    if (nbytes == 4) {
        *(u32 *)*p = data;          /* the buffer is word-aligned whenever 4 bytes are left */
    } else {
        **p = data;
    }
    *p += nbytes;
}

struct crc_ctx {
    u32 crc, left, granule;
    u32 *out;
};

static void crc_init(void)
{
    if (crc_table[1]) {
        return;
    }
    for (u32 i = 0; i < 256; i++) {
        u32 c = i;

        for (int k = 0; k < 8; k++) {
            c = (c & 1) ? 0xEDB88320u ^ (c >> 1) : c >> 1;
        }
        crc_table[i] = c;
    }
}

/* zlib's CRC-32, one value per granule, so the host can compare with zlib.crc32(). */
static void sink_crc(void *ctx, u32 data, u32 nbytes)
{
    struct crc_ctx *c = ctx;

    for (u32 i = 0; i < nbytes; i++, data >>= 8) {
        c->crc = crc_table[(c->crc ^ data) & 0xff] ^ (c->crc >> 8);
        if (--c->left == 0) {
            *c->out++ = ~c->crc;
            c->crc = 0xFFFFFFFFu;
            c->left = c->granule;
        }
    }
}

static int erase(u8 op, u32 addr)
{
    int st = write_enable();

    if (st == ST_OK) {
        st = command_addr(op, addr, 0);
    }
    if (st == ST_OK) {
        st = wait_ready();
    }
    return st;
}

static int page_is_blank(const u8 *p, u32 n)
{
    for (u32 i = 0; i < n; i += 4) {
        if (*(const u32 *)(p + i) != 0xFFFFFFFFu) {
            return 0;
        }
    }
    return 1;
}

static int page_program(u32 addr, const u8 *src, u32 n, int bytewise)
{
    int st = write_enable();

    if (st == ST_OK) {
        st = command_addr(OP_PP, addr, 1);
    }
    for (u32 i = 0; st == ST_OK && i < n; ) {
        u32 step = bytewise ? 1 : 4;

        SMWDR0 = bytewise ? src[i] : *(const u32 *)(src + i);
        st = xfer(bytewise ? SMENR_SPIDE8 : SMENR_SPIDE32, SMCR_SPIWE, i + step < n);
        i += step;
    }
    if (st == ST_OK) {
        st = wait_ready();
    }
    return st;
}

static int program(u32 addr, const u8 *src, u32 len, int bytewise, u32 *pages)
{
    *pages = 0;
    while (len) {
        u32 n = PAGE - (addr & (PAGE - 1));     /* never cross a page: it would wrap */
        int st;

        if (n > len) {
            n = len;
        }
        if (!page_is_blank(src, n)) {
            st = page_program(addr, src, n, bytewise);
            if (st != ST_OK) {
                return st;
            }
            (*pages)++;
        }
        addr += n;
        src += n;
        len -= n;
    }
    return ST_OK;
}

static int write_status(u8 value)
{
    int st = write_enable();

    if (st == ST_OK) {
        st = command(OP_WRSR, 1);
    }
    if (st == ST_OK) {
        SMWDR0 = value;
        st = xfer(SMENR_SPIDE8, SMCR_SPIWE, 0);
    }
    if (st == ST_OK) {
        st = wait_ready();
    }
    return st;
}

static int in_buf(u32 buf, u32 len)
{
    extern u8 __buf_start[], __buf_end[];

    return buf >= (u32)__buf_start && len <= (u32)__buf_end - buf && !(buf & 3);
}

static int run(struct flasher_mailbox *m)
{
    int bytewise = m->flags & FLAG_BYTEWISE;
    int st;

    hw_init();
    if (m->cmd == CMD_PING) {
        m->result = FLASHER_VERSION;
        return ST_OK;
    }
    if (m->cmd == CMD_XIP) {
        return xip_mode();
    }
    st = spi_mode();
    if (st != ST_OK) {
        return st;
    }
    switch (m->cmd) {
    case CMD_ID:
        return flash_id(&m->result);
    case CMD_RDSR: {
        u8 sr = 0;

        st = read_status(&sr);
        m->result = sr;
        return st;
    }
    case CMD_READ: {
        u8 *p = (u8 *)m->buf;

        if (!in_buf(m->buf, m->len)) {
            return ST_BAD_ARGS;
        }
        return flash_stream(m->addr, m->len, bytewise, sink_buf, &p);
    }
    case CMD_ERASE_4K:
        return erase(OP_SE4K, m->addr);
    case CMD_ERASE_64K:
        return erase(OP_BE64K, m->addr);
    case CMD_PROGRAM:
        if (!in_buf(m->buf, m->len) || (m->addr & 3) || (m->len & 3)) {
            return ST_BAD_ARGS;
        }
        return program(m->addr, (const u8 *)m->buf, m->len, bytewise, &m->result);
    case CMD_CRC: {
        /* A power-of-two granule: the Cortex-A9 has no divide instruction, and dragging in
         * libgcc for one division is not worth it. */
        struct crc_ctx c = { 0xFFFFFFFFu, m->arg, m->arg, (u32 *)m->buf };
        u32 count;

        if (!m->arg || (m->arg & (m->arg - 1)) || (m->len & (m->arg - 1))) {
            return ST_BAD_ARGS;
        }
        count = m->len >> __builtin_ctz(m->arg);
        if (count > 0x3FFFFFFFu || !in_buf(m->buf, count * 4)) {
            return ST_BAD_ARGS;
        }
        crc_init();
        m->result = count;
        return flash_stream(m->addr, m->len, bytewise, sink_crc, &c);
    }
    case CMD_WRSR:
        return write_status(m->arg);
    default:
        return ST_BAD_CMD;
    }
}

void flasher_main(void)
{
    mailbox.status = ST_RUNNING;
    mailbox.result = 0;
    mailbox.status = run(&mailbox);
}
