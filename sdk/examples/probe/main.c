/* IC-7300 probe: a read-only measurement app for the day there is a real radio.
 *
 * Every WINDOW_MS it measures what the emulator cannot tell us (clocks, CPU load, memory, RX
 * audio, the front-panel and DSP links, identity) and sends the lines as CI-V frames and to
 * \homebrew\probe.log. README.md says what each line means and why the probe cannot change
 * the radio.
 *
 * The screen is a small status page on the SDK canvas. EXIT (the key or the button) quits;
 * CI-V toggles the CI-V copy of the output (the SD log always gets every line); RADIO hides
 * the page for 30 s so the radio's own screen can be used, e.g. to switch the scope on and
 * off while the probe measures.
 */
#include "out.h"
#include "probe.h"

#include "hb/app.h"
#include "hb/gfx.h"
#include "hb/input.h"

#define HIDE_MS         30000u
#define REDRAW_MS       1000u

#define BG              HB_RGB(16, 20, 32)
#define FG              HB_RGB(220, 224, 232)
#define DIM             HB_RGB(130, 136, 150)
#define OK_C            HB_RGB(80, 220, 120)
#define BTN_C           HB_RGB(60, 70, 100)
#define EXIT_C          HB_RGB(170, 50, 50)

enum { B_NONE, B_EXIT, B_CIV, B_RADIO };

struct btn { int x, y, w, h; const char *label; };
static const struct btn g_btn[] = {
    [B_EXIT]  = { 384, 216, 88, 48, "EXIT" },
    [B_CIV]   = { 8, 216, 160, 48, 0 },             /* label drawn from state */
    [B_RADIO] = { 180, 216, 192, 48, "RADIO 30S" },
};

struct probe_status g_st = { .idle_permille = UINT32_MAX };

/* Exported for the emulator test (test_emu.py reads them with nm). */
volatile uint32_t g_quit;               /* 1 once EXIT was asked for */
volatile uint32_t g_flushes;            /* windows written out */
volatile uint32_t g_shown = 1;          /* overlay up */

extern volatile uint32_t g_exit_seen;   /* measure.c: EXIT seen by the tick */
static uint32_t g_hide_until;
static int g_touch_btn;
static bool g_exit_key_was_down;

static int hit(int x, int y)
{
    for (int i = 1; i < (int)(sizeof g_btn / sizeof g_btn[0]); i++) {
        const struct btn *b = &g_btn[i];
        if (x >= b->x && x < b->x + b->w && y >= b->y && y < b->y + b->h)
            return i;
    }
    return B_NONE;
}

static void show(bool on);

/* Input, once per UI pass and from inside slow output steps (probe_poll). */
static void poll_input(void)
{
    if (!g_shown) {
        if ((int32_t)(hb_millis() - g_hide_until) >= 0)
            show(true);
        return;
    }
    bool exit_down = hb_key_down(HB_KEY_EXIT);
    if ((exit_down && !g_exit_key_was_down) || (g_exit_seen && !g_exit_key_was_down))
        g_quit = 1;
    g_exit_key_was_down = exit_down;
    g_exit_seen = 0;

    hb_touch t;
    hb_touch_read(&t);
    if (t.down) {
        if (!g_touch_btn)
            g_touch_btn = hit(t.x, t.y) ?: -1;
        return;
    }
    int b = g_touch_btn;
    g_touch_btn = 0;
    if (b == B_EXIT)
        g_quit = 1;
    else if (b == B_CIV)
        g_civ_enabled = !g_civ_enabled;
    else if (b == B_RADIO) {
        g_hide_until = hb_millis() + HIDE_MS;
        show(false);
    }
}

void probe_poll(void)
{
    measure_poll();
    poll_input();
}

static void line(hb_canvas *c, int row, const char *label, const char *value, hb_color col)
{
    int y = 38 + row * 19;
    hb_text(c, 8, y, label, 2, DIM);
    hb_text(c, 8 + 12 * 12, y, value, 2, col);
}

/* "<n><suffix>" into buf; returns buf. */
static const char *num(char *buf, uint32_t v, const char *suffix)
{
    int n = fmt_u(buf, v);
    while (*suffix)
        buf[n++] = *suffix++;
    buf[n] = 0;
    return buf;
}

static const char *pct(char *buf, uint32_t permille)
{
    if (permille == UINT32_MAX)
        return "N/A";
    int n = fmt_u(buf, permille / 10);
    buf[n++] = '.';
    buf[n++] = (char)('0' + permille % 10);
    buf[n++] = '%';
    buf[n] = 0;
    return buf;
}

static void draw(void)
{
    hb_canvas *c = hb_gfx_canvas();
    char b[24];
    hb_clear(c, BG);
    hb_text(c, 8, 8, "IC-7300 PROBE " PROBE_VERSION, 2, FG);
    hb_text(c, 300, 8, "READ ONLY", 2, OK_C);
    line(c, 0, "RUNNING", num(b, g_st.windows, " WINDOWS"), OK_C);
    line(c, 1, "FIRMWARE", g_st.fw ? g_st.fw : "?", FG);
    line(c, 2, "CPU CLOCK", num(b, g_st.cpu_hz / 1000000, " MHZ"), FG);
    line(c, 3, "IDLE", pct(b, g_st.idle_permille), FG);
    line(c, 4, "RX AUDIO", num(b, g_st.audio_sps, " SPS"), FG);
    line(c, 5, "C HEAP FREE", num(b, g_st.heap_free, " B"), FG);
    line(c, 6, "MEM CHANGED", num(b, g_st.mem_changed, ""), g_st.mem_changed ? EXIT_C : FG);
    line(c, 7, "SD LOG", g_sd_failures ? num(b, g_sd_failures, " FAILED") : num(b, g_sd_appends, " WRITES"),
         g_sd_failures ? EXIT_C : FG);
    line(c, 8, "CIV FRAMES", num(b, g_civ_frames, ""), FG);
    for (int i = 1; i < (int)(sizeof g_btn / sizeof g_btn[0]); i++) {
        const struct btn *bt = &g_btn[i];
        const char *label = i == B_CIV ? (g_civ_enabled ? "CIV ON" : "CIV OFF") : bt->label;
        hb_fill_rect(c, bt->x, bt->y, bt->w, bt->h, i == B_EXIT ? EXIT_C : BTN_C);
        hb_text(c, bt->x + (bt->w - hb_text_width(label, 2)) / 2, bt->y + 17, label, 2, FG);
    }
    hb_gfx_present();
}

static void show(bool on)
{
    if (on && !g_shown) {
        hb_gfx_open();
        g_shown = 1;
        g_exit_key_was_down = true;     /* a key held while hidden isn't a press */
        draw();
    } else if (!on && g_shown) {
        hb_gfx_close();
        g_shown = 0;
    }
}

/* One window's lines out: the SD log first (it is the complete copy), then CI-V. */
static void flush(void)
{
    if (!g_batch_len)
        return;
    sdlog_append(g_batch, g_batch_len);
    uint32_t start = 0;
    for (uint32_t i = 0; i + 1 < g_batch_len; i++) {
        if (g_batch[i] == '\r' && g_batch[i + 1] == '\n') {
            civ_send_line(g_batch + start, (int)(i - start));
            probe_poll();
            start = i + 2;
        }
    }
    g_batch_len = 0;
    g_flushes++;
}

int main(void)
{
    hb_gfx_open();                      /* the page first: the start-up output takes seconds */
    draw();
    measure_start();
    draw();
    flush();

    measure_restart_window();           /* the start-up output's time isn't a window's */
    uint32_t t_last = hb_millis(), t_draw = t_last;
    while (!g_quit) {
        probe_poll();
        uint32_t now = hb_millis();
        if (now - t_last >= WINDOW_MS) {
            measure_window(now - t_last);
            t_last = now;
            g_st.windows++;
            flush();
        }
        if (g_shown && now - t_draw >= REDRAW_MS) {
            t_draw = now;
            draw();                     /* waits for the flip, yielding */
        } else {
            hb_yield();
        }
    }

    measure_stop();
    out_begin("exit");
    out_kv_u("windows", g_st.windows);
    out_kv_u("lines", out_lines());     /* this one included */
    out_kv_u("civ_frames", g_civ_frames);
    out_kv_u("civ_skipped", g_civ_skipped);
    out_kv_u("sd_appends", g_sd_appends);      /* before this last one */
    out_kv_u("sd_failures", g_sd_failures);
    out_kv_u("sd_fail_step", g_sd_fail_step);
    out_kv_i("sd_fail_rc", g_sd_last_rc);
    out_kv_u("batch_dropped", g_batch_dropped);
    out_end();
    flush();
    if (g_shown)
        hb_gfx_close();
    return 0;
}
