/* The measurements. Each tag's "why" line (emitted once at start) says what it tells us;
 * README.md, "What it measures", has the longer story and which values mean anything in the
 * emulator.
 *
 * Everything here reads. The only stores are into the probe's own memory (its bss and its
 * heap) and the loader's audio_hook slot, which the ABI gives the app (hb/abi.h, v4).
 */
#include "fw142.h"
#include "out.h"
#include "probe.h"

#include "hb/abi.h"
#include "hb/heap.h"
#include "hb/input.h"
#include "hb/firmware.h"

void *memcpy(void *dst, const void *src, size_t n);
struct hb_loader_api *hb__runtime_api(void);    /* sdk/runtime/runtime.c */

#define OSTM_HZ         HB_CLOCK32_HZ   /* P0 (see "clk"); hb_clock32() counts it */

/* ======================================================================================
 * The tick sampler: the loader's audio_hook, 1333 times a second from the 250 us system-tick
 * ISR. It does two jobs, because it is the only code of ours that runs in interrupt context:
 *
 *  - audio: counts what arrives (blocks, samples, energy, peak) against hb_clock32();
 *  - CPU load: notes which RTX task the tick interrupted (os_tsk.run).
 *
 * CPU load, chosen 23 Nov 2026. Two read-only ways were considered. (1) Timing RTX's idle task
 * would need a hook in it or in the task switch: a code patch, so not read-only. (2) A busy-
 * loop counter at lowest priority, calibrated against OSTM, needs a task of our own:
 * osThreadCreate takes a stack from the firmware's pool and changes what the scheduler runs,
 * and the app has no thread of its own anyway (it runs on the UI task). So the probe samples:
 * at each tick it reads which task was running, and the idle task's share of the samples
 * estimates idle time. The idle task is the TCB whose priority byte is 0 (RTX gives every
 * created task 1..7, osPriority + 4; listing of svcThreadCreate). Error: binomial, about
 * +-1.4% at 13 330 samples a window; plus aliasing with anything phase-locked to the 1 kHz
 * RTOS tick (work woken by the tick runs just after it, between samples three times in four).
 * It needs RX audio blocks to flow: no blocks, no samples, and the line says so.
 * ====================================================================================== */

#define MAX_TASK_IDS    256
static volatile uint32_t s_task_hits[MAX_TASK_IDS];    /* by task id, this window */
static volatile uint32_t s_idle_hits, s_samples, s_idle_scope_on, s_samples_scope_on;
static volatile uint32_t s_blocks, s_audio_samples, s_zero_blocks, s_sql_closed_blocks;
static volatile uint32_t s_peak, s_t_first, s_t_last;
static volatile uint64_t s_sumsq;
static volatile bool s_have_first;
/* SCIF3 (front panel) and SCIF5 (DSP): register samples, not byte counts (see "link"). */
static volatile uint32_t s_rx_pending[2], s_tx_busy[2], s_overrun[2];
/* hb_clock32() going backwards, in the tick (s_clock_back_isr) or the UI loop: it never should,
 * and this is the one place its handling of the tick reload meets silicon. */
static volatile uint32_t s_clock_isr_prev, s_clock_back_isr, s_clock_back_ui, s_clock_ui_prev;
static volatile bool s_clock_isr_have;
extern volatile uint32_t hb__clock_owed_gic, hb__clock_owed_seen;    /* sdk/runtime/clock.c */

static const uint8_t k_scif[2] = { 3, 5 };

/* EXIT held at any tick, while our page has the keys. The UI thread can be busy for longer
 * than a quick press (an SD append waits on the card; the emulator under load), and the main
 * loop only sees the key when it runs, so the tick watches too. */
volatile uint32_t g_exit_seen;
extern volatile uint32_t g_shown;

static void tick_sample(const int16_t *s, uint32_t n)
{
    uint32_t now = hb_clock32();
    if (s_clock_isr_have && (int32_t)(now - s_clock_isr_prev) < 0)
        s_clock_back_isr++;
    s_clock_isr_prev = now;
    s_clock_isr_have = true;
    if (!s_have_first) {
        s_t_first = now;
        s_have_first = true;
    }
    s_t_last = now;
    s_blocks++;
    s_audio_samples += n;
    uint32_t peak = s_peak, nz = 0;
    uint64_t sq = 0;
    for (uint32_t i = 0; i < n; i++) {
        int32_t v = s[i];
        uint32_t a = (uint32_t)(v < 0 ? -v : v);
        if (a > peak)
            peak = a;
        nz |= a;
        sq += (uint64_t)((int64_t)v * v);
    }
    s_peak = peak;
    s_sumsq += sq;
    if (!nz)
        s_zero_blocks++;
    if (!RD8(SQL_OPEN))
        s_sql_closed_blocks++;

    if (g_shown && (fw_fp_regs[FW_FP_KEYS_FIRST + HB_KEY_EXIT / 8] >> (HB_KEY_EXIT % 8) & 1))
        g_exit_seen = 1;

    uint32_t tcb = RD32(RTX_OS_TSK_RUN);
    bool scope = RD8(SCOPE_MODE) != 0;
    if (tcb >= 0x20000000u && tcb < 0x20800000u) {
        s_samples++;
        s_task_hits[RD8(tcb + TCB_ID)]++;
        bool idle = RD8(tcb + TCB_PRIO) == 0;
        if (idle)
            s_idle_hits++;
        if (scope) {
            s_samples_scope_on++;
            if (idle)
                s_idle_scope_on++;
        }
    }
    for (int i = 0; i < 2; i++) {
        uint32_t b = SCIF_BASE(k_scif[i]);
        uint16_t fdr = RD16(b + SCIF_FDR);
        uint16_t fsr = RD16(b + SCIF_FSR);
        if (fdr & 0x1f)
            s_rx_pending[i]++;
        if ((fdr & 0x1f00) || !(fsr & 0x40))    /* TX FIFO not empty, or TEND clear */
            s_tx_busy[i]++;
        if (RD16(b + SCIF_LSR) & 1)
            s_overrun[i]++;
    }
}

/* ---- small helpers ------------------------------------------------------------------- */

static uint32_t isqrt64(uint64_t v)
{
    uint64_t r = 0, bit = (uint64_t)1 << 62;
    while (bit > v)
        bit >>= 2;
    while (bit) {
        if (v >= r + bit) {
            v -= r + bit;
            r = (r >> 1) + bit;
        } else {
            r >>= 1;
        }
        bit >>= 2;
    }
    return (uint32_t)r;
}

static uint32_t crc32(const volatile uint8_t *p, uint32_t n, uint32_t crc)
{
    crc = ~crc;
    while (n--) {
        crc ^= *p++;
        for (int k = 0; k < 8; k++)
            crc = (crc >> 1) ^ (0xEDB88320u & -(crc & 1));
    }
    return ~crc;
}

/* Copy printable text (at most max chars) from firmware memory into dst. */
static const char *text_at(char *dst, uint32_t addr, int max)
{
    int i = 0;
    for (; i < max; i++) {
        uint8_t c = RD8(addr + i);
        if (c < 0x20 || c > 0x7e)
            break;
        dst[i] = (char)c;
    }
    dst[i] = 0;
    return i ? dst : "-";
}

static uint32_t irq_save(void)
{
    uint32_t cpsr;
    __asm__ volatile("mrs %0, cpsr\n cpsid i" : "=r"(cpsr) :: "memory");
    return cpsr;
}

static void irq_restore(uint32_t cpsr)
{
    __asm__ volatile("msr cpsr_c, %0" :: "r"(cpsr) : "memory");
}

/* ---- identity -------------------------------------------------------------------------- */

static char g_fw_ver[8];
static const char k_ver_key[] = "IC-7300 Ver";   /* sizeof includes the NUL that follows it */

static bool literal_at(uint32_t a)
{
    for (uint32_t k = 0; k < sizeof k_ver_key; k++)
        if (RD8(a + k) != (uint8_t)k_ver_key[k])
            return false;
    return true;
}

static void identity(void)
{
    char t[16];
    uint32_t ver = 0;
    if (literal_at(BODY_VER_142))
        ver = BODY_VER_142 + sizeof k_ver_key;
    for (uint32_t a = BODY_START; a < BODY_SCAN_END - 16 && !ver; a++)
        if (RD8(a) == 'I' && literal_at(a))
            ver = a + sizeof k_ver_key;
    text_at(g_fw_ver, ver ? ver : BODY_START, ver ? 7 : 0);
    g_st.fw = g_fw_ver;

    out_begin("id");
    out_kv_s("main", g_fw_ver);
    out_kv_x("main_at", ver);
    out_kv_s("dsp_prog", text_at(t, DSP_IDENTITY + 0x00, 12));
    out_kv_s("dsp_data", text_at(t, DSP_IDENTITY + 0x0d, 12));
    out_kv_s("fpga", text_at(t, DSP_IDENTITY + 0x1a, 12));
    for (int i = 0; i < 3; i++) {               /* "xx.xx.xx" */
        fmt_x(t + 3 * i, RD8(FP_LATCHED + 1 + i), 2);
        t[3 * i + 2] = i < 2 ? '.' : 0;
    }
    out_kv_s("front_raw", t);
    out_end();

    static const char slot_b_tag[] = "SX3765 V1.00-003";
    bool slot_b = true;
    for (int i = 0; i < 16; i++)
        slot_b = slot_b && RD8(FLASH_MARKER + i) == (uint8_t)slot_b_tag[i];
    out_begin("id");
    out_kv_x("diode_scan", RD32(DIODE_SCAN));
    out_kv_u("region_code", RD8(REGION_CODE));
    out_kv_x("civ_addr", RD8(CIV_OWN_ADDRESS));
    out_kv_x("eeprom_crc", crc32((const volatile uint8_t *)EEPROM_MIRROR, EEPROM_MIRROR_LEN, 0));
    out_kv_s("slot", slot_b ? "B" : "A");
    out_kv_x("marker_crc", crc32((const volatile uint8_t *)FLASH_MARKER, 16, 0));
    out_end();
}

/* ---- clocks ---------------------------------------------------------------------------- */

static uint32_t g_ostm_prev, g_ms_prev;

/* A fixed loop, timed with hb_clock32(): the fastest of five, in 32 MHz counts. It is not a cycle
 * count (caches, branch prediction, the emulator's translation), but the same number from the
 * emulator and the radio gives their speed ratio. */
static uint32_t bench(void)
{
    uint32_t best = UINT32_MAX;
    for (int r = 0; r < 5; r++) {
        uint32_t t0 = hb_clock32();
        for (volatile uint32_t i = 0; i < 20000; i++)
            ;
        uint32_t dt = hb_clock32() - t0;
        if (dt < best)
            best = dt;
    }
    return best;
}

static void clocks(void)
{
    uint16_t frqcr = RD16(CPG_FRQCR), frqcr2 = RD16(CPG_FRQCR2);
    /* The PLL output isn't readable: it is EXTAL x 30, or USB_X1 / 4 x 32, chosen by the MD_CLK
     * pin (manual 6.1). P0 is fixed at PLL / 12, and the RTOS tick says P0 = 32 MHz, so
     * PLL = 384 MHz (12.8 MHz x 30, or 48 MHz / 4 x 32): the "pll_hz" field is that inference.
     * Nothing on the radio checks it: the tick and OSTM0 share P0, so only the log's own
     * timestamps against the receiving PC's clock can (a tick of 32001 counts is 1.00003 ms). */
    const uint32_t pll = 12u * OSTM_HZ;
    uint32_t ifc = (frqcr >> 8) & 3, gfc = frqcr2 & 3;
    uint32_t cpu = ifc == 0 ? pll : ifc == 1 ? pll / 3 * 2 : ifc == 3 ? pll / 3 : 0;
    uint32_t g = gfc == 1 ? pll / 3 * 2 : gfc == 3 ? pll / 3 : 0;
    g_st.cpu_hz = cpu;
    g_st.p0_hz = pll / 12;
    out_begin("clk");
    out_kv_x("frqcr", frqcr);
    out_kv_x("frqcr2", frqcr2);
    out_kv_u("pll_hz", pll);
    out_kv_u("cpu_hz", cpu);
    out_kv_u("g_hz", g);
    out_kv_u("b_hz", pll / 3);
    out_kv_u("p1_hz", pll / 6);
    out_kv_u("p0_hz", pll / 12);
    out_kv_u("bench_ostm", bench());
    out_end();
}

/* hb_clock32() against the tick count over the window: CMP + 1 (32001) per tick if the clock
 * holds together, a reading one tick off at either end shows as a few counts either way. */
static void clock_drift(uint32_t ms)
{
    uint32_t o = hb_clock32(), t = hb_millis();
    if (g_ms_prev && t != g_ms_prev) {
        out_begin("clk");
        out_kv_u("ostm_per_ms", (o - g_ostm_prev) / (t - g_ms_prev));
        out_kv_u("ostm_cmp", RD32(OSTM0_CMP));
        out_kv_u("window_ms", ms);
        out_kv_u("clock_back_tick", s_clock_back_isr);
        out_kv_u("clock_back_ui", s_clock_back_ui);
        out_kv_u("clock_owed_gic", hb__clock_owed_gic);
        out_kv_u("clock_owed_seen", hb__clock_owed_seen);
        out_end();
    }
    g_ostm_prev = o;
    g_ms_prev = t;
}

/* ---- memory ---------------------------------------------------------------------------- */

#define GAP_LEN         (GAP_END - GAP_START)
#define PATTERN_WORDS   (192u * 1024u / 4u)

static uint8_t *g_gap_copy;             /* our heap: the gap as it was at start */
static uint32_t *g_pattern;             /* our heap: a pattern only we write */
static uint32_t g_gap_changed_bytes, g_gap_first_change = 0, g_pattern_bad;

static uint32_t pattern_word(uint32_t i)
{
    uint32_t a = (uint32_t)&g_pattern[i];
    return a ^ 0x5A3CC3A5u ^ (a << 13);
}

static void memory_start(void)
{
    g_gap_copy = hb_malloc(GAP_LEN);
    g_pattern = hb_malloc(PATTERN_WORDS * 4);
    uint32_t zero = 0, ff = 0;
    for (uint32_t i = 0; i < GAP_LEN; i++) {
        uint8_t b = RD8(GAP_START + i);
        if (g_gap_copy)
            g_gap_copy[i] = b;
        zero += b == 0;
        ff += b == 0xff;
    }
    if (g_pattern)
        for (uint32_t i = 0; i < PATTERN_WORDS; i++)
            g_pattern[i] = pattern_word(i);
    out_begin("mem");
    out_kv_x("gap", GAP_START);
    out_kv_u("gap_bytes", GAP_LEN);
    out_kv_u("gap_zero_bytes", zero);
    out_kv_u("gap_ff_bytes", ff);
    out_kv_x("gap_crc", crc32((const volatile uint8_t *)GAP_START, GAP_LEN, 0));
    out_kv_x("pattern", (uint32_t)g_pattern);
    out_kv_u("pattern_bytes", g_pattern ? PATTERN_WORDS * 4 : 0);
    out_end();
}

static void memory_window(void)
{
    uint32_t changed = 0, first = 0;
    if (g_gap_copy) {
        for (uint32_t i = 0; i < GAP_LEN; i++) {
            uint8_t b = RD8(GAP_START + i);
            if (b != g_gap_copy[i]) {
                if (!changed)
                    first = GAP_START + i;
                changed++;
                g_gap_copy[i] = b;      /* count each change once */
            }
        }
    }
    g_gap_changed_bytes += changed;
    if (changed && !g_gap_first_change)
        g_gap_first_change = first;
    uint32_t bad = 0, bad_first = 0;
    if (g_pattern)
        for (uint32_t i = 0; i < PATTERN_WORDS; i++)
            if (g_pattern[i] != pattern_word(i)) {
                if (!bad)
                    bad_first = (uint32_t)&g_pattern[i];
                bad++;
                g_pattern[i] = pattern_word(i);
            }
    g_pattern_bad += bad;
    g_st.mem_changed = g_gap_changed_bytes + g_pattern_bad;

    out_begin("mem");
    out_kv_u("gap_changed", changed);
    out_kv_x("gap_first", first);
    out_kv_u("gap_changed_total", g_gap_changed_bytes);
    out_kv_u("pattern_bad_words", bad);
    out_kv_x("pattern_first", bad_first);
    out_kv_u("pattern_bad_total", g_pattern_bad);
    out_end();

    /* The firmware's C heap: walk the free list (address order, first fit). */
    uint32_t free_b = 0, blocks = 0, largest = 0, p = RD32(CHEAP_FREE_HEAD);
    bool ok = true;
    while (p && blocks < 4096) {
        if (p < CHEAP_START || p >= CHEAP_END || (p & 3)) {
            ok = false;
            break;
        }
        uint32_t sz = RD32(p);
        free_b += sz;
        if (sz > largest)
            largest = sz;
        blocks++;
        p = RD32(p + 4);
    }
    g_st.heap_free = free_b;
    out_begin("heap");
    out_kv_u("free_bytes", free_b);
    out_kv_u("free_blocks", blocks);
    out_kv_u("largest", largest);
    out_kv_u("arena_bytes", CHEAP_END - CHEAP_START);
    out_kv_s("list", ok ? "ok" : "broken");
    out_end();
}

/* RTX doesn't fill stacks here (rt_init_stack writes only the magic word at the bottom), so
 * the high-water mark is the lowest word that isn't zero: right if the stack memory was zero
 * when the task started, as the pool's is after boot. A task that reused another's stack would
 * read as deeper than it is, never shallower. */
static void stacks(void)
{
    uint32_t n = RD16(RTX_MAXTASKRUN);
    uint32_t def = ((RD16(RTX_STACKINFO) >> 2) & 0x3fff) * 4u;
    uint32_t run = RD32(RTX_OS_TSK_RUN);
    for (uint32_t i = 0; i < n && i < 64; i++) {
        uint32_t tcb = RD32(RTX_ACTIVE_TCB + 4 * i);
        if (tcb < 0x20000000u || tcb >= 0x20800000u)
            continue;
        uint32_t base = RD32(tcb + TCB_STACK);
        uint32_t size = RD16(tcb + TCB_STACK_SIZE);
        size = size ? size & ~3u : def;
        uint32_t untouched = 0;
        if (base >= 0x20000000u && base + size <= 0x20800000u) {
            uint32_t a = base + 4;
            while (a < base + size && RD32(a) == 0)
                a += 4;
            untouched = a - base - 4;
        }
        out_begin("stack");
        out_kv_u("id", RD8(tcb + TCB_ID));
        out_kv_u("prio", RD8(tcb + TCB_PRIO));
        out_kv_x("entry", RD32(tcb + TCB_PTASK));
        out_kv_x("base", base);
        out_kv_u("size", size);
        out_kv_u("max_used", size - 4 - untouched);
        out_kv_u("headroom", untouched);
        out_kv_s("magic", RD32(base) == RTX_STACK_MAGIC ? "ok" : "BAD");
        out_kv_s("running", tcb == run ? "yes" : "no");
        out_end();
    }
}

/* ---- per window: the sampler's results ------------------------------------------------- */

struct snap {
    uint32_t task_hits[MAX_TASK_IDS];
    uint32_t idle, samples, idle_scope, samples_scope;
    uint32_t blocks, audio_samples, zero_blocks, sql_closed, peak, t_first, t_last;
    uint64_t sumsq;
    uint32_t rx_pending[2], tx_busy[2], overrun[2];
};
static struct snap g_snap;

static void take_snapshot(void)
{
    struct snap *s = &g_snap;
    uint32_t c = irq_save();
    for (int i = 0; i < MAX_TASK_IDS; i++) {
        s->task_hits[i] = s_task_hits[i];
        s_task_hits[i] = 0;
    }
    s->idle = s_idle_hits; s->samples = s_samples;
    s->idle_scope = s_idle_scope_on; s->samples_scope = s_samples_scope_on;
    s->blocks = s_blocks; s->audio_samples = s_audio_samples;
    s->zero_blocks = s_zero_blocks; s->sql_closed = s_sql_closed_blocks;
    s->peak = s_peak; s->sumsq = s_sumsq;
    s->t_first = s_t_first; s->t_last = s_t_last;
    for (int i = 0; i < 2; i++) {
        s->rx_pending[i] = s_rx_pending[i];
        s->tx_busy[i] = s_tx_busy[i];
        s->overrun[i] = s_overrun[i];
        s_rx_pending[i] = s_tx_busy[i] = s_overrun[i] = 0;
    }
    s_idle_hits = s_samples = s_idle_scope_on = s_samples_scope_on = 0;
    s_blocks = s_audio_samples = s_zero_blocks = s_sql_closed_blocks = s_peak = 0;
    s_sumsq = 0;
    s_have_first = false;
    irq_restore(c);
}

static uint32_t permille(uint32_t a, uint32_t b)
{
    return b ? (uint32_t)((uint64_t)a * 1000u / b) : UINT32_MAX;
}

static void cpu_audio_link(uint32_t ms)
{
    struct snap *s = &g_snap;
    uint32_t scope = RD8(SCOPE_MODE);

    out_begin("cpu");
    out_kv_u("samples", s->samples);
    if (s->samples) {
        out_kv_milli("idle_pct", permille(s->idle, s->samples) * 100);
        out_kv_milli("idle_pct_scope_on", s->samples_scope ? permille(s->idle_scope, s->samples_scope) * 100 : 0);
        out_kv_u("samples_scope_on", s->samples_scope);
        uint32_t off = s->samples - s->samples_scope;
        out_kv_milli("idle_pct_scope_off", off ? permille(s->idle - s->idle_scope, off) * 100 : 0);
    } else {
        out_kv_s("idle_pct", "unknown(no-audio-ticks)");
    }
    out_kv_u("scope_mode", scope);
    out_kv_u("screen", fw_current_screen);
    out_end();
    g_st.idle_permille = permille(s->idle, s->samples);

    /* Share of samples per task id, busiest first, ids with at least 0.5%. */
    out_begin("tasks");
    for (int shown = 0; shown < 12; shown++) {
        uint32_t best = 0, id = 0;
        for (int i = 0; i < MAX_TASK_IDS; i++)
            if (s->task_hits[i] > best) {
                best = s->task_hits[i];
                id = (uint32_t)i;
            }
        if (!best || best * 200u < s->samples)
            break;
        char k[6];
        int n = 0;
        k[n++] = 't';
        n += fmt_u(k + n, id);
        k[n] = 0;
        out_kv_milli(k, permille(best, s->samples) * 100);
        s->task_hits[id] = 0;
    }
    out_end();

    uint32_t dt = s->t_last - s->t_first;
    uint32_t sps = 0;
    if (dt && s->blocks > 1) {
        /* samples from the 2nd block on arrived within dt */
        uint64_t per = (uint64_t)(s->audio_samples - s->audio_samples / s->blocks) * OSTM_HZ;
        sps = (uint32_t)(per / dt);
    }
    g_st.audio_sps = sps;
    uint32_t rms = s->audio_samples ? isqrt64(s->sumsq / s->audio_samples) : 0;
    out_begin("audio");
    out_kv_u("blocks", s->blocks);
    out_kv_u("samples", s->audio_samples);
    out_kv_u("sps_ostm", sps);
    out_kv_u("sps_tick", ms ? (uint32_t)((uint64_t)s->audio_samples * 1000u / ms) : 0);
    out_kv_u("rms", rms);
    out_kv_u("peak", s->peak);
    out_kv_u("zero_blocks", s->zero_blocks);
    out_kv_u("blocks_sql_closed", s->sql_closed);
    out_kv_u("sql_open_now", RD8(SQL_OPEN));
    out_kv_u("sql_level", RD8(SQL_LEVEL));
    out_kv_u("af_pot", fw_fp_regs[FP_AF_POT]);
    out_end();

    for (int i = 0; i < 2; i++) {
        uint32_t b = SCIF_BASE(k_scif[i]);
        uint32_t smr = RD16(b + SCIF_SMR), brr = RD8(b + SCIF_BRR), emr = RD16(b + SCIF_EMR);
        /* manual 19.3.8: baud = P1 / (32 or 64 for ABCS) * 2^(2n-1) * (N+1), n = SMR.CKS */
        uint32_t div = ((emr & 1) ? 32u : 64u) * (1u << (2 * (smr & 3))) / 2u * (brr + 1);
        out_begin("link");
        out_kv_s("ch", i == 0 ? "scif3-front" : "scif5-dsp");
        out_kv_u("samples", s->blocks);
        out_kv_milli("rx_pending_pct", permille(s->rx_pending[i], s->blocks) * 100);
        out_kv_milli("tx_busy_pct", permille(s->tx_busy[i], s->blocks) * 100);
        out_kv_u("overrun_samples", s->overrun[i]);
        out_kv_x("smr", smr);
        out_kv_u("brr", brr);
        out_kv_x("scr", RD16(b + SCIF_SCR));
        out_kv_u("baud", div ? 12u * OSTM_HZ / 6u / div : 0);
        out_end();
    }
}

/* ---- the why-lines --------------------------------------------------------------------- */

static void whys(void)
{
    out_why("start", "probe " PROBE_VERSION " started; read-only; one window every 10 s; "
            "lines go to CI-V (to F0, cmd 7F) and \\homebrew\\probe.log");
    out_why("id", "which firmware, DSP/FPGA and front-panel code this radio runs, its region "
            "diodes, its settings (EEPROM mirror CRC) and which flash slot booted");
    out_why("clk", "the clocks the firmware set (FRQCR/FRQCR2); bench_ostm: this CPU's speed "
            "vs the emulator's; ostm_per_ms (= ostm_cmp + 1) and clock_back_* (= 0) check "
            "the SDK's hb_clock32");
    out_why("cpu", "how busy the radio is: idle share of 1333/s samples of the running RTX "
            "task, with the scope on and off");
    out_why("tasks", "which tasks use the CPU (share of samples by RTX task id)");
    out_why("mem", "whether anything writes RAM the homebrew loader relies on being free: "
            "0x205DD000-0x205FFFFF, and a pattern in the app's own heap");
    out_why("heap", "the firmware's C heap: free bytes, fragments and largest block");
    out_why("stack", "each RTX task's deepest stack use (no fill pattern in this RTX: "
            "assumes zeroed stacks)");
    out_why("audio", "the RX-audio tap: real sample rate against hb_clock32, level (RMS/peak of "
            "int16), and whether blocks keep coming with the squelch closed");
    out_why("link", "front-panel (SCIF3) and DSP (SCIF5) links: no firmware byte counters "
            "exist, so FIFO/status sampled at 1333/s, plus the baud the registers give");
    out_why("exit", "the probe stopped cleanly; counts of lines, frames and SD appends");
}

/* ---- entry points ---------------------------------------------------------------------- */

void measure_start(void)
{
    whys();
    out_begin("start");
    out_kv_s("version", PROBE_VERSION);
    out_kv_u("abi", HB_ABI_VERSION);
    out_end();
    identity();
    clocks();
    memory_start();
    stacks();
    g_ostm_prev = hb_clock32();
    g_ms_prev = hb_millis();
    struct hb_loader_api *api = hb__runtime_api();
    if (api && api->abi_version >= 4)
        api->audio_hook = tick_sample;
}

void measure_window(uint32_t ms)
{
    take_snapshot();
    clock_drift(ms);
    cpu_audio_link(ms);
    memory_window();
    if (g_st.windows % 6 == 0)          /* every minute: they change slowly */
        stacks();
}

void measure_restart_window(void)
{
    take_snapshot();
    g_ostm_prev = hb_clock32();
    g_ms_prev = hb_millis();
}

void measure_poll(void)
{
    uint32_t now = hb_clock32();
    if (s_clock_ui_prev && (int32_t)(now - s_clock_ui_prev) < 0)
        s_clock_back_ui++;
    s_clock_ui_prev = now;
}

void measure_stop(void)
{
    struct hb_loader_api *api = hb__runtime_api();
    if (api)
        api->audio_hook = 0;
    identity();                         /* the EEPROM CRC again: unchanged, or the user changed a setting */
}
