/* Text in the radio's own TrueType fonts, drawn into an hb_gfx canvas.
 *
 * The IC-7300 carries two TrueType fonts and the FreeType 2.4.4 engine that its own UI renders
 * them with. These calls use that engine and those fonts, in place, at run time: the SDK holds
 * no font data and no rendered glyphs. Text comes out anti-aliased, in any pixel size and any
 * colour, blended over whatever the canvas already holds.
 *
 *     hb_gfx_open();
 *     hb_ttf *big = hb_ttf_open(HB_TTF_UD, 32);
 *     hb_canvas *c = hb_gfx_canvas();
 *     hb_clear(c, HB_BLACK);
 *     hb_ttf_text(c, big, 10, 10, "Hello from the IC-7300", HB_WHITE);
 *     hb_gfx_present();
 *     hb_ttf_close(big);
 *
 * Strings are UTF-8. A character the font lacks is drawn as its empty .notdef box. Rendered
 * glyphs for ' '..'~' are cached per hb_ttf, so redrawing the same text each frame is cheap;
 * other characters (kana, arrows) are rendered every time.
 *
 * Valid for firmware 1.42 only, like the rest of the SDK (hb/firmware.h); hb_ttf_open returns
 * NULL if the fonts aren't where 1.42 keeps them.
 */
#ifndef HB_TTF_H
#define HB_TTF_H

#include "hb/gfx.h"

typedef enum {
    /* "ICOMp_UD_Medium_JP", Icom's proportional UI font: printable ASCII, a few symbols
     * (arrows, triangles, a star) and the kana and kanji the Japanese menus use. Digits are
     * all the same width. */
    HB_TTF_UD = 0,
    /* "IWA-UD Gothic display M, half-width" (Iwata): every character exactly half an em wide.
     * Printable ASCII and half-width katakana. */
    HB_TTF_UD_HALF = 1,
} hb_ttf_font;

typedef struct hb_ttf hb_ttf;

/* One font at one pixel size (the em height, as in FT_Set_Pixel_Sizes; 6..200). Measured in
 * the emulator: the first open takes about 29 KB of hb heap (FreeType's library, its 16 KB
 * raster pool and the face), each further one 6-9 KB, and every cached character about its
 * bitmap's size (roughly px * px / 2 bytes). hb_ttf_close frees all of it; the engine goes with
 * the last one. NULL if the heap is full or the firmware isn't the one the SDK knows. */
hb_ttf *hb_ttf_open(hb_ttf_font font, int px);
void hb_ttf_close(hb_ttf *f);

/* Draw `utf8` with the top of its line box at y: the baseline is at y + hb_ttf_ascent(f).
 * Returns the advance in pixels, i.e. where the next text would start, relative to x. */
int hb_ttf_text(hb_canvas *c, hb_ttf *f, int x, int y, const char *utf8, hb_color color);
int hb_ttf_width(hb_ttf *f, const char *utf8);

int hb_ttf_ascent(hb_ttf *f);       /* baseline below the top of the line box, pixels */
int hb_ttf_line_height(hb_ttf *f);  /* baseline-to-baseline distance the font asks for */

#endif
