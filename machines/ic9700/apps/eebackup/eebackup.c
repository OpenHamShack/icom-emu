/* EEBACKUP - copy an IC-9700's settings EEPROM (all 256 KiB) to the SD card, read-only.
 *
 * Runs on SQ6EMM's patched IC-9700 firmware 20261119v14 only (it checks, see fwsig.h). Writes
 * IC-9700\Backup\EEPROM-<stamp>.bin (the four 64 KiB halves as the chips hold them, 0x50..0x53
 * in order), EEPROM-<stamp>-L.bin (the same bytes in the firmware's logical order) and
 * MANIFEST-<stamp>.txt, and optionally sends the physical image and the manifest over TCP to the
 * host:port in EEBACKUP.CFG. README.md has the design, the evidence and the emulator proof.
 *
 * It never writes the EEPROM, the flash or the settings: the only EEPROM routine it calls is the
 * firmware's read request, and the only writes it makes are files on the SD card.
 * MIT license. */
#include "icap.h"
#include "fw.h"
#include "fwsig.h"
#include "sha256.h"

#define EE_SIZE      0x40000u      /* 4 x 64 KiB halves */
#define EE_HALF      0x20000u      /* chips 0x50/0x51 hold logical blocks with bit 6 clear */
#define EE_CHUNK     256u          /* logical bytes per firmware request: see read_eeprom() */
#define WBUF_SIZE    4096u

/* ---- small text helpers (no libc) ---------------------------------------------------------- */

static char *put_s(char *p, const char *s) { while (*s) *p++ = *s++; *p = 0; return p; }

static char *put_u(char *p, uint32_t v)
{
    char t[11];
    int n = 0;
    do { t[n++] = (char)('0' + v % 10); v /= 10; } while (v);
    while (n) *p++ = t[--n];
    *p = 0;
    return p;
}

static char *put_x(char *p, uint32_t v, int digits)
{
    static const char hx[] = "0123456789abcdef";
    for (int i = digits - 1; i >= 0; i--)
        *p++ = hx[(v >> (4 * i)) & 15];
    *p = 0;
    return p;
}

static char *put_2(char *p, unsigned v) { *p++ = (char)('0' + v / 10 % 10); *p++ = (char)('0' + v % 10); *p = 0; return p; }

static int str_eq_n(const char *a, const char *b, int n)
{
    for (int i = 0; i < n; i++) if (a[i] != b[i]) return 0;
    return 1;
}

static void mem_cpy(void *d, const void *s, uint32_t n)
{
    uint8_t *dp = d; const uint8_t *sp = s;
    while (n--) *dp++ = *sp++;
}

static void mem_zero(void *d, uint32_t n) { uint8_t *dp = d; while (n--) *dp++ = 0; }

/* ---- state ---------------------------------------------------------------------------------- */

static struct {
    char stamp[20];                /* 20261123-140501 */
    char host[64];                 /* EEBACKUP.CFG host=, empty = no TCP */
    uint32_t port;
    int use_fw_fs;                 /* 1: IC-9700\Backup via the firmware; 0: icap_open fallback */
    int tcp;                       /* open TCP handle, or < 0 */
    int flash;                     /* EEBACKUP.CFG flash=0 leaves the 16 MiB boot flash out */
    uint32_t pace;                 /* pace=<ms>: sleep between EEPROM requests (default 0) */
    int stopped;
} g;

/* Progress for the emulator proof (emu_verify.py finds it by the magic and reads it over QMP);
 * nothing on the radio reads it. [1] phase (ST_*), [2] bytes done in the phase, [3] result
 * (0 ok), [4] CPSR at start, [5]/[6] tick at start/end. */
enum { ST_START = 1, ST_EEPROM, ST_FLASH, ST_IDENT, ST_HW, ST_MANIFEST = 8, ST_DONE, ST_REFUSED = 0xe0 };
volatile uint32_t eeb_status[8] = { 0x31424545u /* "EEB1" */ };

static char manifest[3072];
static char *mp = manifest;

static uint8_t chunk[EE_CHUNK];
static uint8_t wbuf_a[WBUF_SIZE], wbuf_b[WBUF_SIZE];

static void line(int n, const char *s) { icap_set_line(n, s); }

static void mf(const char *s) { if (mp + 200 < manifest + sizeof manifest) mp = put_s(mp, s); }

static int stop_requested(void)
{
    if (!g.stopped && icap_should_stop())
        g.stopped = 1;
    return g.stopped;
}

/* ---- firmware checks ------------------------------------------------------------------------ */

/* The firmware routines this app calls sit at fixed addresses in one build. Compare each with the
 * CRC32 fwsig.py took from that build; any difference means another firmware (or a runtime that
 * patched one of them), and the app then calls nothing. */
static int firmware_matches(char *why)
{
    for (int i = 0; i < FWSIG_N; i++) {
        uint32_t crc = crc32_update(0, (const void *)(uintptr_t)fwsig[i].start,
                                    fwsig[i].end - fwsig[i].start);
        if (crc != fwsig[i].crc) {
            char *p = put_s(why, "fw differs: ");
            put_s(p, fwsig[i].name);
            return 0;
        }
    }
    return 1;
}

static uint32_t cpsr(void)
{
    uint32_t v;
    __asm__ volatile("mrs %0, cpsr" : "=r"(v));
    return v;
}

/* ---- output: a file in IC-9700\Backup (firmware FS) or in the app folder (ICAP API) ---------- */

struct out {
    int h;                         /* firmware handle, or ICAP fd */
    int fw;                        /* which of the two */
    uint8_t *buf;
    uint32_t fill, total;
    int err;
    struct sha256 sha;
    uint32_t crc;
};

static int fs_done(int req, uint32_t cat)
{
    /* A request id is > 0xff; anything else failed before it reached the FS task (ICAPRT treats
     * it as -101 too). */
    if (req <= 0xff)
        return -101;
    return (int8_t)((fw_fs_wait_t)FW_FS_WAIT)(req, cat, 0);
}

static int sd_mounted(void) { return *(volatile uint32_t *)FW_SD_MOUNTED == 1; }

static const char backup_dir[] = "C:\\IC-9700\\Backup";

/* Make IC-9700\Backup if it is not there, the way the firmware makes its own folders at mount:
 * ask whether it exists first, so the FS never sees a mkdir of a folder that is already there. */
static int ensure_backup_dir(void)
{
    uint8_t ctx[36];
    if (!sd_mounted())
        return -1;
    mem_zero(ctx, sizeof ctx);
    if (((fw_dir_exists_t)FW_DIR_EXISTS)(backup_dir, ctx, 0, 0) == 0)
        return 0;
    mem_zero(ctx, sizeof ctx);
    return ((fw_mkdir_t)FW_MKDIR)(backup_dir, ctx, 0) == 0 ? 0 : -2;
}

static int out_open(struct out *o, const char *name, uint8_t *buf)
{
    mem_zero(o, sizeof *o);
    o->buf = buf;
    o->h = -1;
    sha256_init(&o->sha);
    if (g.use_fw_fs) {
        char path[96], *p = put_s(path, backup_dir);
        uint8_t ctx[36];
        *p++ = '\\';
        put_s(p, name);
        mem_zero(ctx, sizeof ctx);
        if (!sd_mounted())
            return -1;
        o->fw = 1;
        if (fs_done(((fw_fs_open_t)FW_FS_OPEN)(path, FW_FS_MODE_WRITE, &o->h, ctx), 0x46) < 0)
            return -1;
        return 0;
    }
    o->h = icap_open(name, ICAP_O_WRITE);
    return o->h < 0 ? -1 : 0;
}

static void out_flush(struct out *o)
{
    if (!o->fill || o->err)
        return;
    if (o->fw) {
        uint32_t done = 0;
        int r = fs_done(((fw_fs_write_t)FW_FS_WRITE)(o->h, o->buf, o->fill, &done), 0x46);
        if (r < 0 || done != o->fill)
            o->err = 1;
    } else if (icap_write(o->h, o->buf, o->fill) != (int)o->fill) {
        o->err = 1;
    }
    o->fill = 0;
}

static void out_write(struct out *o, const void *data, uint32_t n)
{
    const uint8_t *p = data;
    sha256_update(&o->sha, data, n);
    o->crc = crc32_update(o->crc, data, n);
    o->total += n;
    while (n) {
        uint32_t k = WBUF_SIZE - o->fill;
        if (k > n) k = n;
        mem_cpy(o->buf + o->fill, p, k);
        o->fill += k; p += k; n -= k;
        if (o->fill == WBUF_SIZE)
            out_flush(o);
    }
}

static int out_close(struct out *o, uint8_t digest[32])
{
    out_flush(o);
    if (o->h >= 0) {
        if (o->fw) {
            if (fs_done(((fw_fs_close_t)FW_FS_CLOSE)(o->h, 0), 0x46) < 0)
                o->err = 1;
        } else if (icap_close(o->h) < 0) {
            o->err = 1;
        }
    }
    o->h = -1;
    sha256_final(&o->sha, digest);
    return o->err ? -1 : 0;
}

static void mf_digest(const char *name, const struct out *o, const uint8_t d[32])
{
    char t[160], *p = t;
    p = put_s(p, "file "); p = put_s(p, name);
    p = put_s(p, " size="); p = put_u(p, o->total);
    p = put_s(p, " crc32="); p = put_x(p, o->crc, 8);
    p = put_s(p, " sha256=");
    for (int i = 0; i < 32; i++) p = put_x(p, d[i], 2);
    p = put_s(p, o->err ? " WRITE-ERROR\n" : "\n");
    mf(t);
}

/* ---- TCP (optional) ------------------------------------------------------------------------- */

static void tcp_send(const void *buf, uint32_t n)
{
    if (g.tcp < 0)
        return;
    if (icap_net_send(g.tcp, buf, n, 10000) != (int)n) {
        icap_net_close(g.tcp);
        g.tcp = -1;
        line(5, "TCP send failed; SD goes on");
    }
}

/* "EEBACKUP1 <name> <size>\n" then the bytes; tools/eebackup_recv.py takes it apart. */
static void tcp_file_header(const char *name, uint32_t size)
{
    char t[96], *p = put_s(t, "EEBACKUP1 ");
    p = put_s(p, name); p = put_s(p, " "); p = put_u(p, size); p = put_s(p, "\n");
    tcp_send(t, (uint32_t)(p - t));
}

/* ---- config --------------------------------------------------------------------------------- */

static void read_config(void)
{
    char b[256];
    int fd = icap_open("EEBACKUP.CFG", ICAP_O_READ), n;
    g.host[0] = 0;
    g.port = 0;
    g.flash = 1;
    g.pace = 0;
    if (fd < 0)
        return;
    n = icap_read(fd, b, sizeof b - 1);
    icap_close(fd);
    if (n <= 0)
        return;
    b[n] = 0;
    for (char *s = b; *s; ) {
        char *e = s;
        while (*e && *e != '\n' && *e != '\r') e++;
        if (str_eq_n(s, "host=", 5)) {
            int i = 0;
            for (char *q = s + 5; q < e && i < (int)sizeof g.host - 1; q++) g.host[i++] = *q;
            g.host[i] = 0;
        } else if (str_eq_n(s, "flash=", 6)) {
            g.flash = s[6] != '0';
        } else if (str_eq_n(s, "pace=", 5)) {
            uint32_t v = 0;
            for (char *q = s + 5; q < e && *q >= '0' && *q <= '9'; q++) v = v * 10 + (uint32_t)(*q - '0');
            g.pace = v > 1000 ? 1000 : v;
        } else if (str_eq_n(s, "port=", 5)) {
            uint32_t v = 0;
            for (char *q = s + 5; q < e && *q >= '0' && *q <= '9'; q++) v = v * 10 + (uint32_t)(*q - '0');
            g.port = v;
        }
        s = e;
        while (*s == '\n' || *s == '\r') s++;
    }
}

/* ---- EEPROM ----------------------------------------------------------------------------------- */

static uint32_t ee_phys(uint32_t L) { return ((L >> 6) & 1) << 17 | (L >> 7) << 6 | (L & 0x3f); }

/* The window shows about 30 characters a line: line 2 is the EEPROM, line 3 the flash, line 4 a
 * bar for whichever is running. */
static void progress(int ln, const char *what, uint32_t done, uint32_t total)
{
    char t[40], *p = put_s(t, what);
    uint32_t bars = done * 24 / total;
    p = put_s(p, " "); p = put_u(p, done >> 10); p = put_s(p, "/"); p = put_u(p, total >> 10);
    put_s(p, " KiB");
    line(ln, t);
    p = put_s(t, "[");
    for (uint32_t i = 0; i < 24; i++) *p++ = i < bars ? '#' : '.';
    put_s(p, "]");
    line(4, t);
}

static void show_done(int ln, const char *what, const uint8_t d[32], int err)
{
    char t[40], *q = put_s(t, what);
    q = put_s(q, err ? " WRITE ERROR " : " ok, sha ");
    for (int i = 0; i < 4; i++) q = put_x(q, d[i], 2);
    line(ln, t);
}

/* Read the whole EEPROM through the firmware's own cross-task read request, EE_CHUNK logical bytes
 * at a time. Each request makes the main loop bit-bang that many bytes, during which it does
 * nothing else (about 25 ms for 256 bytes at 100 kHz), so the chunk is kept small; the app sleeps
 * in the request and between requests, and every other task keeps its priority over it.
 *
 * A logical 256-byte chunk is four 64-byte blocks: blocks 0 and 2 are consecutive bytes of chips
 * 0x50/0x51 and blocks 1 and 3 of 0x52/0x53 (ee_phys). The physical file is the chips in address
 * order, so the 0x50/0x51 half is streamed as it arrives and the 0x52/0x53 half waits in the heap
 * until the end. */
static int read_eeprom(uint8_t *high)
{
    char name_p[48], name_l[48], *p;
    struct out op, ol;
    uint8_t dp[32], dl[32];
    fw_ee_read_t ee_read = (fw_ee_read_t)FW_EE_READ;
    uint32_t t0 = icap_ticks(), L;
    int r = 0;

    p = put_s(name_p, "EEPROM-"); p = put_s(p, g.stamp); put_s(p, ".bin");
    p = put_s(name_l, "EEPROM-"); p = put_s(p, g.stamp); put_s(p, "-L.bin");
    if (out_open(&op, name_p, wbuf_a) < 0 || out_open(&ol, name_l, wbuf_b) < 0) {
        line(6, "cannot create the backup files");
        return -1;
    }
    tcp_file_header(name_p, EE_SIZE);

    for (L = 0; L < EE_SIZE && !stop_requested(); L += EE_CHUNK) {
        ee_read(L, chunk, EE_CHUNK);
        out_write(&ol, chunk, EE_CHUNK);
        for (uint32_t b = 0; b < EE_CHUNK; b += 64) {
            uint32_t ph_addr = ee_phys(L + b);
            if (ph_addr < EE_HALF) {
                out_write(&op, chunk + b, 64);
                tcp_send(chunk + b, 64);
            } else {
                mem_cpy(high + (ph_addr - EE_HALF), chunk + b, 64);
            }
        }
        eeb_status[2] = L + EE_CHUNK;
        if (g.pace)
            icap_sleep_ms(g.pace);   /* gentler on a busy main loop; the emulator's stress run uses it */
        if ((L & 0xfff) == 0)
            progress(2, "EEPROM", L, EE_SIZE);
    }
    if (!g.stopped) {
        for (uint32_t o = 0; o < EE_HALF; o += WBUF_SIZE) {
            out_write(&op, high + o, WBUF_SIZE);
            tcp_send(high + o, WBUF_SIZE);
        }
        progress(2, "EEPROM", EE_SIZE, EE_SIZE);
    }
    if (out_close(&op, dp) < 0 || out_close(&ol, dl) < 0)
        r = -1;
    if (g.stopped)
        return -2;

    mf_digest(name_p, &op, dp);
    mf_digest(name_l, &ol, dl);
    {
        char t[200], *q = t;
        q = put_s(q, "eeprom bytes=262144 read_ms="); q = put_u(q, icap_ticks() - t0);
        q = put_s(q, " via=fw@0x200529fc chunk="); q = put_u(q, EE_CHUNK);
        q = put_s(q, " pace_ms="); q = put_u(q, g.pace);
        q = put_s(q, "\neeprom order: physical = 0x50,0x51,0x52,0x53 x 64 KiB; logical L -> physical "
                     "((L>>6)&1)<<17 | (L>>7)<<6 | (L&0x3f)\n");
        mf(t);
    }
    show_done(2, "EEPROM 256 KiB", dp, r);
    return r;
}

/* ---- boot flash ------------------------------------------------------------------------------ */

/* IC181, the 16 MiB S25FL127S the radio boots from (bootstrap, slots A and B, the marker at
 * 0xff0000), read only through SPIBSC0's memory-mapped window. The firmware reads that window
 * itself (the marker and slot headers, main @0x20068368), so a read is nothing new to the chip.
 * The one time it is not safe is while the SD firmware updater has SPIBSC0 in SPI mode: it first
 * makes the window no-access in the MMU (main @0x201069b4), then sets CMNCR.MD, and undoes both
 * the other way round (0x2005b5e8). So each piece is copied with IRQs masked (the updater cannot
 * run in between on this single core) after checking both the section descriptor and MD; when
 * either says no, the app waits and tries again. No SPI command is ever issued. */
#define FLASH_WIN        0x18000000u
#define FLASH_SIZE       0x01000000u
#define FLASH_PIECE      2048u          /* ~70 us of masked IRQs at the window's quad-read speed */
#define SPIBSC0_CMNCR    0x3fefa000u
#define L1_TABLE         0x20000000u    /* TTBR0 0x20000009 (main @0x201066f0) */
#define L1_XIP_ATTR      0x0008dc06u    /* the descriptor main gives the window while it is in XIP */

static uint8_t piece[FLASH_PIECE];

static int privileged(void) { return (cpsr() & 0x1f) != 0x10; }

static int flash_copy_piece(uint32_t off)
{
    uint32_t va = FLASH_WIN + off, ok;
    volatile uint32_t *l1 = (volatile uint32_t *)(L1_TABLE + 4 * (va >> 20));
    uint32_t irq = 0;

    if (privileged())
        __asm__ volatile("mrs %0, cpsr\n\tcpsid i" : "=r"(irq) :: "memory");
    ok = *l1 == ((va & 0xfff00000u) | L1_XIP_ATTR) && !(*(volatile uint32_t *)SPIBSC0_CMNCR & 0x80000000u);
    if (ok)
        mem_cpy(piece, (const void *)(uintptr_t)va, FLASH_PIECE);
    if (privileged() && !(irq & 0x80))
        __asm__ volatile("cpsie i" ::: "memory");
    return ok ? 0 : -1;
}

static int read_flash(void)
{
    char name[48], *p;
    struct out o;
    uint8_t d[32];
    uint32_t t0 = icap_ticks(), waits = 0;
    int r;

    p = put_s(name, "FLASH-"); p = put_s(p, g.stamp); put_s(p, ".bin");
    if (out_open(&o, name, wbuf_a) < 0) {
        line(6, "cannot create the flash file");
        return -1;
    }
    tcp_file_header(name, FLASH_SIZE);
    for (uint32_t off = 0; off < FLASH_SIZE && !stop_requested(); ) {
        if (flash_copy_piece(off) < 0) {
            /* The updater has the chip (or the descriptor is not the one v14 uses): wait. */
            if (++waits > 600) {
                line(6, "flash window not readable: given up");
                break;
            }
            icap_sleep_ms(100);
            continue;
        }
        out_write(&o, piece, FLASH_PIECE);
        tcp_send(piece, FLASH_PIECE);
        off += FLASH_PIECE;
        eeb_status[2] = off;
        if ((off & 0x3ffff) == 0) {
            progress(3, "FLASH", off, FLASH_SIZE);
            icap_yield();
        }
    }
    r = out_close(&o, d);
    if (g.stopped)
        return -2;
    if (o.total != FLASH_SIZE)
        r = -1;
    mf_digest(name, &o, d);
    show_done(3, o.total == FLASH_SIZE ? "FLASH 16 MiB" : "FLASH short", d, r);
    {
        char t[160], *q = t;
        q = put_s(q, "flash IC181 bytes="); q = put_u(q, o.total);
        q = put_s(q, " read_ms="); q = put_u(q, icap_ticks() - t0);
        q = put_s(q, " via=XIP window 0x18000000 (no SPI commands)\n"
                     "flash IC331 (config: FPGA, DV-DSP): not read; SPIBSC1 is never in XIP mode and its window is unmapped\n");
        mf(t);
    }
    return r;
}

/* ---- identity and hardware snapshot ------------------------------------------------------------ */

/* Text lines "<name> <address> <width> <value>", values in hex (ASCII fields also as text), so
 * emu_verify.py can read the same addresses from the emulator and compare. Every address here is a
 * RAM variable the firmware fills at boot, or a register with no read side effect; README.md lists
 * each with the reason. */
static char tbuf[6144];
static char *tp;

static void t_raw(const char *s) { if (tp + 160 < tbuf + sizeof tbuf) tp = put_s(tp, s); }

static void t_val(const char *name, uint32_t addr, int width, uint32_t v)
{
    char l[96], *p = put_s(l, name);
    p = put_s(p, " 0x"); p = put_x(p, addr, 8);
    p = put_s(p, width == 8 ? " 8 0x" : width == 16 ? " 16 0x" : " 32 0x");
    p = put_x(p, v, width / 4);
    put_s(p, "\n");
    t_raw(l);
}

static void t_r8(const char *n, uint32_t a)  { t_val(n, a, 8, *(volatile uint8_t *)a); }
static void t_r16(const char *n, uint32_t a) { t_val(n, a, 16, *(volatile uint16_t *)a); }
static void t_r32(const char *n, uint32_t a) { t_val(n, a, 32, *(volatile uint32_t *)a); }

/* "<name> <address> bytes <n> <hex> "<printable>"" for a run of bytes. */
static void t_bytes(const char *name, uint32_t addr, const uint8_t *b, int n)
{
    char l[200], *p = put_s(l, name);
    p = put_s(p, " 0x"); p = put_x(p, addr, 8);
    p = put_s(p, " bytes "); p = put_u(p, (uint32_t)n); p = put_s(p, " ");
    for (int i = 0; i < n; i++) p = put_x(p, b[i], 2);
    p = put_s(p, " \"");
    for (int i = 0; i < n; i++) *p++ = (b[i] >= 0x20 && b[i] < 0x7f && b[i] != '"') ? (char)b[i] : '.';
    put_s(p, "\"\n");
    t_raw(l);
}

static void t_ram(const char *name, uint32_t addr, int n)
{
    uint8_t b[64];
    for (int i = 0; i < n; i++) b[i] = *(volatile uint8_t *)(addr + i);
    t_bytes(name, addr, b, n);
}

static void t_ee(const char *name, uint32_t L, int n)
{
    uint8_t b[64];
    ((fw_ee_read_t)FW_EE_READ)(L, b, (uint32_t)n);
    t_bytes(name, L, b, n);
}

static int write_text(const char *prefix, const char *body, uint32_t n)
{
    char name[48], *p;
    struct out o;
    uint8_t d[32];
    int r;
    p = put_s(name, prefix); p = put_s(p, g.stamp); put_s(p, ".txt");
    if (out_open(&o, name, wbuf_a) < 0)
        return -1;
    out_write(&o, body, n);
    r = out_close(&o, d);
    mf_digest(name, &o, d);
    tcp_file_header(name, n);
    tcp_send(body, n);
    return r;
}

static int write_ident(void)
{
    tp = put_s(tbuf, "# EEBACKUP identity: name address width|bytes value. RAM is filled by the firmware at boot.\n");
    t_ram("main.version", 0x20005050u, 16);               /* "SX3913 V5.43-E00" in the image header */
    t_ram("main.release", 0x2007c484u, 4);                /* "1.50" as the version screen shows it */
    t_ram("vt.sub_unit", 0x204799dcu, 8);                 /* version table (main @0x200801d4 labels) */
    t_ram("vt.sub_unit2", 0x204799e4u, 8);
    t_ram("vt.fpga_program", 0x204799ecu, 12);
    t_r8("vt.fpga_program_ok", 0x204799f8u);
    t_ram("vt.fpga_data", 0x204799f9u, 12);
    t_r8("vt.fpga_data_ok", 0x20479a05u);
    t_ram("vt.dv_dsp", 0x20479a06u, 8);
    t_ram("vt.dv_dsp_frame", 0x20479a0eu, 8);
    t_r8("vt.dv_dsp_ok", 0x20479a16u);
    t_r8("vt.sub_unit_ok", 0x20479e5cu);
    t_ram("front_cpu.version", 0x2047a043u, 6);
    t_ram("destination", 0x204103efu, 4);                 /* from the sub-CPU unit, mirrored to EEPROM 0x3fc81 */
    t_ram("mac", 0x2041067bu, 6);                         /* what the Network menu shows */
    t_r32("ether.mahr", 0xe82035c0u);                     /* MAC as loaded into the ETHER */
    t_r32("ether.malr", 0xe82035c8u);
    t_r8("phy.link", 0x20411198u);                        /* the 20 ms PHY poller's result: 0 none .. 4 100 full */
    t_ee("eeprom.destination", 0x3fc81u, 4);
    t_ee("eeprom.signature", 0x3fcc0u, 16);
    t_ee("eeprom.mac", 0x3fcd0u, 6);
    t_ee("eeprom.mac_marker", 0x3fce0u, 16);
    t_raw("serial none: the firmware keeps no serial number we could find; the MAC is the only per-unit value\n");
    {
        char l[64], *p = put_s(l, "icap.fw_build - 32 0x");
        p = put_x(p, icap_fw_build(), 8);
        put_s(p, "\n");
        t_raw(l);
    }
    return write_text("IDENT-", tbuf, (uint32_t)(tp - tbuf));
}

static int write_hw(void)
{
    static const char *const fpga_n[5] = { "fpga.7ec", "fpga.7f0", "fpga.7f4", "fpga.7f8", "fpga.7fc" };
    char n[16];
    tp = put_s(tbuf, "# EEBACKUP hardware snapshot: read-only, side-effect-free registers (README.md)\n");
    for (int i = 0; i < 5; i++)                           /* FPGA identity, static after configuration */
        t_r32(fpga_n[i], 0x040007ecu + 4 * (uint32_t)i);
    for (uint32_t a = 0x204b68f4u; a < 0x204b6a80u; a += 4) {   /* main's shadow of the FPGA registers it polls */
        char *p = put_s(n, "fpga.shadow");
        put_x(p, a & 0xfff, 3);
        t_r32(n, a);
    }
    t_r8("cpld.4", 0x08000004u);                          /* CPLD inputs main only reads */
    t_r8("cpld.6", 0x08000006u);
    t_r8("cpld.8", 0x08000008u);                          /* FPGA configuration status */
    t_r8("cpld.a", 0x0800000au);
    for (uint32_t i = 0; i < 12; i++) {                   /* pin levels */
        char *p = put_s(n, "gpio.ppr"); put_u(p, i);
        t_r16(n, 0xfcfe3200u + 4 * i);
    }
    for (uint32_t i = 1; i < 12; i++) {                   /* output latches */
        char *p = put_s(n, "gpio.p"); put_u(p, i);
        t_r16(n, 0xfcfe3000u + 4 * i);
    }
    t_r32("spibsc0.cmncr", SPIBSC0_CMNCR);
    t_r32("spibsc1.cmncr", 0x3fefb000u);
    return write_text("HW-", tbuf, (uint32_t)(tp - tbuf));
}

/* ---- main ------------------------------------------------------------------------------------- */

static void make_stamp(void)
{
    struct icap_time t;
    char *p = g.stamp;
    if (icap_clock_now(&t) == 0) {
        p = put_u(p, t.year); p = put_2(p, t.mon); p = put_2(p, t.day); *p++ = '-';
        p = put_2(p, t.hour); p = put_2(p, t.min); put_2(p, t.sec);
    } else {
        p = put_s(p, "T"); put_u(p, icap_ticks());
    }
}

int app_main(const struct icap_svc *svc)
{
    char t[96], *p;
    uint8_t *high;

    icap_use(svc);
    icap_clear();
    g.tcp = -1;
    eeb_status[1] = ST_START;
    eeb_status[4] = cpsr();
    eeb_status[5] = icap_ticks();
    line(0, "Read-only backup to SD card");

    if (!icap_is_ic9700()) {
        line(2, "IC-9700 only");
        eeb_status[1] = ST_REFUSED;
        goto idle;
    }
    if (!firmware_matches(t)) {
        line(2, t);
        line(3, "needs SQ6EMM v14; nothing done");
        eeb_status[1] = ST_REFUSED;
        goto idle;
    }
    high = icap_heap();
    if (!high || icap_heap_size() < EE_HALF) {
        line(2, "no heap; nothing done");
        eeb_status[1] = ST_REFUSED;
        goto idle;
    }

    make_stamp();
    read_config();
    p = put_s(manifest, "EEBACKUP manifest\nstamp="); p = put_s(p, g.stamp);
    p = put_s(p, "\nradio=IC-9700 icap_fw_build=0x"); p = put_x(p, icap_fw_build(), 8);
    p = put_s(p, " cpsr=0x"); p = put_x(p, cpsr(), 8);
    p = put_s(p, "\nfirmware=SQ6EMM 20261119v14 (fwsig ok)\n");
    mp = p;

    g.use_fw_fs = ensure_backup_dir() == 0;
    line(1, g.use_fw_fs ? "into IC-9700\\Backup" : "into IC-9700\\Apps (no Backup)");
    mf(g.use_fw_fs ? "folder=IC-9700\\Backup\n" : "folder=IC-9700\\Apps\n");

    if (g.host[0] && g.port) {
        p = put_s(t, "TCP: "); p = put_s(p, g.host); p = put_s(p, ":"); put_u(p, g.port);
        line(5, t);
        if (icap_net_status() == 0)
            g.tcp = icap_net_open(g.host, g.port, 0, 8000);
        if (g.tcp < 0) {
            p = put_s(t, "TCP failed (-"); p = put_u(p, (uint32_t)-g.tcp); put_s(p, "), SD only");
            line(5, t);
        }
    }

    /* Opening the app's window makes the radio save its menu position (three small EEPROM writes
     * within about 0.1 s on the emulator). Waiting a moment first means the backup holds the
     * settings as they are after that rather than half-way through; it is about consistency,
     * not safety (the reads are serialised with every write either way). */
    for (int i = 0; i < 15 && !stop_requested(); i++)
        icap_sleep_ms(100);

    {
        int r;
        eeb_status[1] = ST_EEPROM;
        r = read_eeprom(high);
        eeb_status[3] |= r ? 1 : 0;
        if (r == -2) {
            line(6, "stopped: backup incomplete");
            eeb_status[3] |= 0x80;
            eeb_status[1] = ST_DONE;
            goto done;
        }
        line(6, r ? "EEPROM: SD write error" : "");
    }

    if (g.flash) {
        int r;
        eeb_status[1] = ST_FLASH;
        eeb_status[2] = 0;
        r = read_flash();
        eeb_status[3] |= r ? 2 : 0;
        if (r == -2) {
            line(6, "stopped: backup incomplete");
            eeb_status[3] |= 0x80;
            eeb_status[1] = ST_DONE;
            goto done;
        }
        line(6, r ? "FLASH incomplete: see manifest" : "");
    }

    eeb_status[1] = ST_IDENT;
    if (write_ident() < 0)
        eeb_status[3] |= 4;
    eeb_status[1] = ST_HW;
    if (write_hw() < 0)
        eeb_status[3] |= 8;
    line(4, "");
    line(6, eeb_status[3] ? "finished WITH ERRORS" : "IDENT, HW, MANIFEST written");

    /* The manifest last, so its presence says the backup finished. */
    eeb_status[1] = ST_MANIFEST;
    {
        struct out o;
        uint8_t d[32];
        char name[48];
        p = put_s(name, "MANIFEST-"); p = put_s(p, g.stamp); put_s(p, ".txt");
        uint32_t n = (uint32_t)(mp - manifest);
        if (out_open(&o, name, wbuf_a) == 0) {
            out_write(&o, manifest, n);
            out_close(&o, d);
        }
        tcp_file_header(name, n);
        tcp_send(manifest, n);
        tcp_send("END\n", 4);
    }
    line(7, "Done. EXIT to close.");
    eeb_status[6] = icap_ticks();
    eeb_status[1] = ST_DONE;

done:
    if (g.tcp >= 0) {
        icap_net_close(g.tcp);
        g.tcp = -1;
        line(5, "TCP: sent");   /* a failed send already said so and closed it */
    }
idle:
    while (!icap_should_stop())
        icap_sleep_ms(200);
    return 0;
}
