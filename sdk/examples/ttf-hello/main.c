/* Text in the radio's own TrueType fonts (hb/ttf.h), in two fonts and three sizes, under the
 * SDK's 5x7 font for comparison. Tap the X in the top right corner, or press EXIT, to quit.
 *
 * The g_ variables are for the emulator test (test_emu.py), which reads them from guest RAM.
 */
#include "hb/app.h"
#include "hb/gfx.h"
#include "hb/heap.h"
#include "hb/input.h"
#include "hb/ttf.h"

#define BG      HB_RGB(16, 24, 40)
#define EXIT_X  (HB_SCREEN_W - 48)
#define EXIT_S  48

/* One line of text. The test draws its boxes from this table, so it lives in RAM. */
struct line {
    int font, px, x, y;
    hb_color color;
    const char *text;
    int width;                          /* hb_ttf_width(), filled in by main */
};

struct line g_lines[] = {
    { HB_TTF_UD,      32, 12,  10, HB_RGB(255, 255, 255), "Hello from the IC-7300", 0 },
    { HB_TTF_UD,      18, 12,  56, HB_RGB(170, 200, 255), "The radio's own font and FreeType, in an app", 0 },
    { HB_TTF_UD_HALF, 48, 12,  90, HB_RGB(255, 190, 60),  "14.074.000", 0 },
    { HB_TTF_UD_HALF, 18, 12, 150, HB_RGB(120, 230, 140), "IWA-UD half-width: every glyph 1/2 em", 0 },
    { HB_TTF_UD,      18, 12, 182, HB_RGB(255, 140, 140), "\xe3\x82\xa2\xe3\x83\x9e\xe3\x83\x81\xe3\x83\xa5"
                                                         "\xe3\x82\xa2\xe7\x84\xa1\xe7\xb7\x9a  \xe9\x80\x81"
                                                         "\xe4\xbf\xa1 / \xe5\x8f\x97\xe4\xbf\xa1", 0 },
};
#define N_LINES ((int)(sizeof g_lines / sizeof g_lines[0]))
int g_n_lines = N_LINES;               /* read by the test (and used below, so it's kept) */
#define BUILTIN_Y 236                   /* the SDK's own 5x7 font, scale 2, for comparison */

int g_widths_m[2], g_widths_i[2];       /* hb_ttf_width("MMMM") and ("iiii") per font at 18 px */
int g_ascent[N_LINES], g_line_height[N_LINES];
uint32_t g_ms_first, g_ms_cached;       /* drawing all the text: glyphs rendered / from cache */
uint32_t g_frames;
size_t g_heap_before, g_heap_after;     /* free heap before opening and after closing the fonts */
int g_open_failed = -1;                 /* index of a line whose font didn't open, or -1 */

static hb_ttf *g_font[N_LINES];

static void draw(hb_canvas *c, bool exit_armed)
{
    hb_clear(c, BG);
    for (int i = 0; i < g_n_lines; i++)
        hb_ttf_text(c, g_font[i], g_lines[i].x, g_lines[i].y, g_lines[i].text, g_lines[i].color);
    hb_text(c, 12, BUILTIN_Y, "The SDK's built-in 5x7 font", 2, HB_RGB(150, 150, 150));
    hb_fill_rect(c, EXIT_X, 0, EXIT_S, EXIT_S, exit_armed ? HB_RGB(200, 40, 40) : HB_RGB(70, 70, 80));
    for (int d = -1; d <= 1; d++) {
        hb_line(c, EXIT_X + 14 + d, 14, EXIT_X + 33 + d, 33, HB_WHITE);
        hb_line(c, EXIT_X + 33 + d, 14, EXIT_X + 14 + d, 33, HB_WHITE);
    }
}

int main(void)
{
    size_t largest;
    hb_heap_stats(&g_heap_before, &largest);

    for (int i = 0; i < N_LINES; i++) {
        g_font[i] = hb_ttf_open(g_lines[i].font, g_lines[i].px);
        if (!g_font[i]) {
            g_open_failed = i;
            ui_message_box("Can't open the radio's fonts.\nThis SDK knows firmware 1.42 only.");
            return 1;
        }
        g_ascent[i] = hb_ttf_ascent(g_font[i]);
        g_line_height[i] = hb_ttf_line_height(g_font[i]);
    }
    for (int f = 0; f < 2; f++) {       /* lines 1 and 3 are the two fonts at 18 px */
        hb_ttf *t = g_font[f == 0 ? 1 : 3];
        g_widths_m[f] = hb_ttf_width(t, "MMMM");
        g_widths_i[f] = hb_ttf_width(t, "iiii");
    }
    if (!hb_gfx_open())
        return 1;

    /* Time one frame with every glyph rendered by FreeType (the width calls above only cached
     * M and i), then the same frame again from the glyph cache. */
    uint32_t t0 = hb_millis();
    draw(hb_gfx_canvas(), false);
    g_ms_first = hb_millis() - t0;
    t0 = hb_millis();
    draw(hb_gfx_canvas(), false);
    g_ms_cached = hb_millis() - t0;
    for (int i = 0; i < N_LINES; i++)
        g_lines[i].width = hb_ttf_width(g_font[i], g_lines[i].text);
    hb_gfx_present();
    g_frames = 1;

    bool was_down = false, exit_armed = false;
    for (;;) {
        hb_touch t;
        hb_touch_read(&t);
        bool on_x = t.x >= EXIT_X && t.y < EXIT_S;
        if (t.down && !was_down && on_x)
            exit_armed = true;
        if (!t.down && was_down && exit_armed)
            break;
        if (t.down && !on_x)
            exit_armed = false;
        was_down = t.down;
        if (hb_key_down(HB_KEY_EXIT))
            break;
        draw(hb_gfx_canvas(), exit_armed);
        hb_gfx_present();
        g_frames++;
    }
    hb_gfx_close();
    for (int i = 0; i < N_LINES; i++)
        hb_ttf_close(g_font[i]);
    hb_heap_stats(&g_heap_after, &largest);
    return 0;
}
