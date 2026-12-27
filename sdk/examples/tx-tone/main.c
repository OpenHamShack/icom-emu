/* TX TONE: a tone burst through hb/tx.h, the SDK's transmit path.
 *
 * Put the radio on a frequency you may use, in USB, into a dummy load. ARM asks you, on the
 * radio's own popup, to allow this app to transmit (at most 10 % power, 5 s at a time); then:
 *
 *   1 TONE   1500 Hz for 3 s
 *   2 TONE   700 + 1900 Hz for 3 s (the classic two-tone test)
 *   LONG     1500 Hz with no end: the loader's duration limit stops it at 4 s
 *   STALL    1500 Hz for 1 s, then no more audio: the loader's watchdog stops it
 *   X        exit (which also ends any transmission, and the consent)
 *
 * Any key or a touch stops a transmission at once. The screen shows what the loader reports.
 * The g_ variables are for the emulator test (test_emu.py), which reads them from guest RAM.
 */
#include "hb/app.h"
#include "hb/gfx.h"
#include "hb/input.h"
#include "hb/math.h"
#include "hb/tx.h"

#define BG          HB_RGB(12, 16, 28)
#define BTN         HB_RGB(50, 60, 90)
#define BTN_TX      HB_RGB(200, 40, 40)
#define POWER_PCT   10
#define BURST_MS    3000
#define LONG_MAX_MS 4000
#define STALL_MS    1000
#define AMPLITUDE   0.7f                /* of full scale: enough to reach the ALC */
#define CHUNK       96                  /* samples written per UI pass at most (12 ms) */

enum { SC_NONE, SC_TONE1, SC_TONE2, SC_LONG, SC_STALL, SC_ARM, SC_EXIT };

struct button { int x, y, w, h, scenario; const char *label; };
static const struct button g_buttons[] = {
    {  16,  60, 140, 56, SC_TONE1, "1 TONE" },
    { 170,  60, 140, 56, SC_TONE2, "2 TONE" },
    { 324,  60, 140, 56, SC_LONG,  "LONG" },
    {  16, 128, 140, 56, SC_STALL, "STALL" },
    { 170, 128, 140, 56, SC_ARM,   "ARM" },
    { 432,   0,  48, 48, SC_EXIT,  "X" },
};
#define N_BUTTONS ((int)(sizeof g_buttons / sizeof g_buttons[0]))

/* For the test. */
int g_scenario;                         /* what is running now (SC_*) */
int g_runs;                             /* scenarios finished */
int g_last_rc = 1;                      /* hb_tx_arm/begin's last return (1 = none yet) */
hb_tx_status_t g_status;                /* after the last scenario */
uint32_t g_written;                     /* samples hb_tx_write took, last scenario */
volatile int g_app_done;

static int16_t g_sine[1024];
static uint32_t g_phase[2];

static void tone(int16_t *out, int n, int tones)
{
    /* 32-bit phase accumulators; the top 10 bits index the table */
    static const uint32_t step[2][2] = {
        { 1500u * (1ull << 32) / HB_TX_RATE, 0 },
        { 700u * (1ull << 32) / HB_TX_RATE, 1900u * (1ull << 32) / HB_TX_RATE },
    };
    for (int i = 0; i < n; i++) {
        int s = 0;
        for (int k = 0; k < tones; k++) {
            s += g_sine[g_phase[k] >> 22] / tones;
            g_phase[k] += step[tones - 1][k];
        }
        out[i] = (int16_t)s;
    }
}

static const char *state_name(int s)
{
    static const char *const n[] = { "IDLE", "ARMING", "STARTING", "ON AIR", "ENDING", "STOPPING" };
    return s >= 0 && s < 6 ? n[s] : "?";
}

static const char *reason_name(int r)
{
    static const char *const n[] = { "-", "done", "duration limit", "watchdog", "key", "touch",
                                     "firmware", "refused", "exit" };
    return r >= 0 && r < 9 ? n[r] : "?";
}

static const char *rc_name(int rc)
{
    switch (rc) {
    case 1: return "-";
    case HB_TX_OK: return "OK";
    case HB_TX_ERR_DECLINED: return "declined";
    case HB_TX_ERR_NOT_ARMED: return "not armed: tap ARM first";
    case HB_TX_ERR_PARAMS: return "bad parameters";
    case HB_TX_ERR_MODE: return "the radio isn't in USB";
    case HB_TX_ERR_BUSY: return "busy";
    case HB_TX_ERR_REFUSED: return "refused by the radio";
    case HB_TX_ERR_FILE: return "no carrier file";
    }
    return "?";
}

static char *fmt_uint(char *p, uint32_t v)
{
    char d[10];
    int n = 0;
    do {
        d[n++] = (char)('0' + v % 10);
        v /= 10;
    } while (v);
    while (n)
        *p++ = d[--n];
    *p = 0;
    return p;
}

static char *fmt_str(char *p, const char *s)
{
    while (*s)
        *p++ = *s++;
    *p = 0;
    return p;
}

static void draw(int pressed)
{
    hb_canvas *c = hb_gfx_canvas();
    hb_tx_status_t s;
    hb_tx_status(&s);
    bool on = s.state == HB_TX_ON || s.state == HB_TX_ENDING;

    hb_clear(c, BG);
    hb_text(c, 16, 16, "TX TONE", 3, HB_WHITE);
    hb_text(c, 180, 22, s.armed ? "ARMED" : "not armed", 2,
            s.armed ? HB_RGB(255, 190, 60) : HB_RGB(150, 150, 150));
    for (int i = 0; i < N_BUTTONS; i++) {
        const struct button *b = &g_buttons[i];
        hb_color col = b->scenario == g_scenario && on ? BTN_TX :
                       b->scenario == pressed ? HB_RGB(90, 110, 160) : BTN;
        hb_fill_rect(c, b->x, b->y, b->w, b->h, col);
        hb_text(c, b->x + 12, b->y + b->h / 2 - 7, b->label, 2, HB_WHITE);
    }
    char line[64], *p;
    p = fmt_str(line, "state ");
    p = fmt_str(p, state_name(s.state));
    p = fmt_str(p, "   power ");
    p = fmt_uint(p, s.power_pct);
    p = fmt_str(p, "% (RF POWER ");
    p = fmt_uint(p, s.operator_pct);
    fmt_str(p, "%)");
    hb_text(c, 16, 200, line, 2, on ? HB_RGB(255, 90, 90) : HB_WHITE);
    p = fmt_str(line, "last: ");
    p = fmt_str(p, reason_name(s.end_reason));
    p = fmt_str(p, ", ");
    p = fmt_uint(p, s.sent / (HB_TX_RATE / 1000));
    p = fmt_str(p, " ms sent, ");
    p = fmt_uint(p, s.underruns);
    fmt_str(p, " late");
    hb_text(c, 16, 224, line, 2, HB_RGB(170, 200, 255));
    p = fmt_str(line, "call: ");
    fmt_str(p, rc_name(g_last_rc));
    hb_text(c, 16, 248, line, 2, HB_RGB(170, 200, 255));
    hb_gfx_present();
}

static const hb_tx_params g_params = {
    .max_ms = 5000, .max_power_pct = POWER_PCT, .mode = HB_TX_MODE_USB,
};

/* One transmission: `ms` of tone (0 = until the loader ends it), then, if `stall`, no more
 * audio at all. The screen is redrawn twice a second while on air: drawing holds the UI
 * thread, which is also what pumps the audio to the modulator. */
static void transmit(int tones, uint32_t ms, uint32_t max_ms, bool stall)
{
    hb_tx_params p = g_params;
    p.max_ms = max_ms;
    g_phase[0] = g_phase[1] = 0;
    g_written = 0;
    g_last_rc = hb_tx_begin(&p);
    if (g_last_rc != HB_TX_OK)
        return;
    uint32_t total = ms * (HB_TX_RATE / 1000), redraw = hb_millis();
    int16_t buf[CHUNK];
    for (;;) {
        hb_tx_status_t s;
        hb_tx_status(&s);
        if (s.state != HB_TX_ON)
            break;                      /* the loader or the firmware ended it */
        if (!(stall && g_written >= STALL_MS * (HB_TX_RATE / 1000)) && (ms == 0 || g_written < total)) {
            /* only what the queue has room for, so every sample made is taken */
            uint32_t n = HB_TX_QUEUE - s.queued;
            if (n > CHUNK)
                n = CHUNK;
            if (ms && total - g_written < n)
                n = total - g_written;
            tone(buf, (int)n, tones);
            int took = hb_tx_write(buf, n);
            if (took < 0)
                break;
            g_written += (uint32_t)took;
        } else if (ms && !stall && g_written >= total) {
            break;
        }
        if (hb_millis() - redraw >= 500) {
            draw(SC_NONE);
            redraw = hb_millis();
        }
        hb_yield();
    }
    /* Plays out what is queued, then unkeys; if the loader or the firmware has already
     * ended it, this just waits until the radio is back in receive. */
    hb_tx_end();
}

int main(void)
{
    for (int i = 0; i < 1024; i++)
        g_sine[i] = (int16_t)(AMPLITUDE * 32767 * hb_sinf(6.2831853f * i / 1024));
    if (!hb_gfx_open())
        return 0;
    int held = SC_NONE;
    for (;;) {
        draw(held);
        hb_touch t;
        hb_touch_read(&t);
        int hit = SC_NONE;
        for (int i = 0; t.down && i < N_BUTTONS; i++) {
            const struct button *b = &g_buttons[i];
            if (t.x >= b->x && t.x < b->x + b->w && t.y >= b->y && t.y < b->y + b->h)
                hit = b->scenario;
        }
        if (hb_key_down(HB_KEY_EXIT))
            break;
        if (t.down) {
            held = hit;
            continue;
        }
        int run = held;                 /* act on release, like the radio's own buttons */
        held = SC_NONE;
        if (run == SC_EXIT)
            break;
        if (run == SC_NONE)
            continue;
        g_scenario = run;
        switch (run) {
        case SC_ARM:   g_last_rc = hb_tx_arm(&g_params); break;
        case SC_TONE1: transmit(1, BURST_MS, g_params.max_ms, false); break;
        case SC_TONE2: transmit(2, BURST_MS, g_params.max_ms, false); break;
        case SC_LONG:  transmit(1, 0, LONG_MAX_MS, false); break;
        case SC_STALL: transmit(1, 0, g_params.max_ms, true); break;
        }
        hb_tx_status(&g_status);
        g_scenario = SC_NONE;
        g_runs++;
    }
    hb_gfx_close();
    g_app_done = 1;
    return 0;
}
