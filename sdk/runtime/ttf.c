/* hb_ttf_*(): text in the radio's own TrueType fonts (see hb/ttf.h).
 *
 * The route, and why it is this one (sdk/api/display.md, "Text in the radio's own fonts", has
 * the evidence in full):
 *
 * The firmware's UI text goes font file -> FreeType 2.4.4 outline -> OpenVG path -> the GPU,
 * driven from ui_graphics_lifecycle_task with that task's EGL context. Calling its string
 * drawing, or OpenVG, from an app would mean sharing that context across tasks (nothing in the
 * firmware guards it) or queueing work into a task we don't own. The FreeType stage, though, is
 * a self-contained library whose state all hangs off an FT_Library and the FT_Faces made from
 * it. So the runtime makes its *own* FT_Library with the firmware's own FreeType code, opens the
 * firmware's own fonts (in place, read-only) as memory faces, and asks FreeType's own smooth
 * rasteriser for coverage bitmaps, which it blends into the app's canvas. The firmware's library,
 * faces and GPU are never touched.
 *
 * Task safety: everything here runs on the UI thread inside the app's coroutine, as every SDK
 * call does. Nothing is shared with the firmware's renderer except read-only code and the
 * read-only font bytes:
 *  - the library's memory functions are ours, over hb_malloc, so FreeType never enters the
 *    firmware's heap (FT_Init_FreeType would have, through FT_New_Memory and malloc);
 *  - the 16 KB raster pool, the TrueType driver's execution context and every glyph slot belong
 *    to our library and faces;
 *  - a scan of the FreeType code (ARM, 0x200f2f00..0x200fd778 and 0x20100f00..0x20146000) for
 *    literal pointers into RAM finds one, a constant table (0x203909e4, resource-fork guessers,
 *    only ever loaded from). There is no static mutable state to collide on.
 *
 * Glyphs load with FT_LOAD_NO_HINTING | FT_LOAD_NO_BITMAP like the firmware's own (0xa), plus
 * FT_LOAD_RENDER, so shapes match its unhinted outlines.
 */
#include <stddef.h>

#include "hb/firmware.h"
#include "hb/heap.h"
#include "hb/ttf.h"

_Static_assert(offsetof(struct fw_ft_face, glyph) == 0x54, "FT_FaceRec.glyph");
_Static_assert(offsetof(struct fw_ft_face, size) == 0x58, "FT_FaceRec.size");
_Static_assert(offsetof(struct fw_ft_glyph_slot, format) == 0x48, "FT_GlyphSlotRec.format");
_Static_assert(offsetof(struct fw_ft_glyph_slot, bitmap) == 0x4c, "FT_GlyphSlotRec.bitmap");
_Static_assert(offsetof(struct fw_ft_glyph_slot, bitmap_left) == 0x64, "FT_GlyphSlotRec.bitmap_left");
_Static_assert(offsetof(struct fw_ft_size, ascender) == 0x18, "FT_Size_Metrics.ascender");

#define CACHE_FIRST 0x20
#define CACHE_LAST  0x7e
#define LOAD_FLAGS  (FW_FT_LOAD_RENDER | FW_FT_LOAD_NO_HINTING | FW_FT_LOAD_NO_BITMAP)

typedef struct {
    int16_t  left, top;                 /* bitmap origin relative to the pen, y up */
    uint16_t w, h;
    int32_t  advance;                   /* 26.6 */
    uint8_t *alpha;                     /* w * h coverage bytes; NULL if blank */
    bool     loaded;
} glyph;

struct hb_ttf {
    struct fw_ft_face *face;
    int ascent, line_height;
    glyph cache[CACHE_LAST - CACHE_FIRST + 1];
};

static void *ft_alloc(struct fw_ft_memory *m, long size)
{
    (void)m;
    return hb_malloc((size_t)size);
}

static void ft_free(struct fw_ft_memory *m, void *block)
{
    (void)m;
    hb_free(block);
}

static void *ft_realloc(struct fw_ft_memory *m, long cur, long size, void *block)
{
    (void)m;
    (void)cur;
    return hb_realloc(block, (size_t)size);
}

static struct fw_ft_memory g_memory = { 0, ft_alloc, ft_free, ft_realloc };
static void *g_library;
static int g_open_count;

/* A TrueType file starts with sfnt version 0x00010000. Checked before FreeType sees the
 * pointer, so a firmware that keeps its fonts elsewhere fails here, not inside FreeType. */
static bool blob_ok(const volatile struct fw_font_blob *b)
{
    const uint8_t *p = b->base;
    return p && b->size > 12 && b->size < 0x100000 &&
           p[0] == 0 && p[1] == 1 && p[2] == 0 && p[3] == 0;
}

hb_ttf *hb_ttf_open(hb_ttf_font font, int px)
{
    if ((unsigned)font > HB_TTF_UD_HALF || px < 6 || px > 200)
        return 0;
    const volatile struct fw_font_blob *blob = &fw_font_blobs[font];
    if (!blob_ok(blob))
        return 0;
    if (!g_library) {
        if (fw_FT_New_Library(&g_memory, &g_library) != 0) {
            g_library = 0;
            return 0;
        }
        fw_FT_Add_Default_Modules(g_library);
    }
    hb_ttf *f = hb_calloc(1, sizeof *f);
    if (f && fw_FT_New_Memory_Face(g_library, blob->base, (long)blob->size, 0, &f->face) == 0) {
        if (fw_FT_Set_Pixel_Sizes(f->face, 0, (unsigned)px) == 0) {
            const struct fw_ft_size *s = f->face->size;
            f->ascent = (s->ascender + 63) >> 6;
            f->line_height = (s->height + 32) >> 6;
            g_open_count++;
            return f;
        }
        fw_FT_Done_Face(f->face);
    }
    hb_free(f);
    if (g_open_count == 0) {
        fw_FT_Done_Library(g_library);
        g_library = 0;
    }
    return 0;
}

void hb_ttf_close(hb_ttf *f)
{
    if (!f)
        return;
    for (unsigned i = 0; i < sizeof f->cache / sizeof f->cache[0]; i++)
        hb_free(f->cache[i].alpha);
    fw_FT_Done_Face(f->face);
    hb_free(f);
    if (--g_open_count == 0) {
        fw_FT_Done_Library(g_library);
        g_library = 0;
    }
}

int hb_ttf_ascent(hb_ttf *f)
{
    return f ? f->ascent : 0;
}

int hb_ttf_line_height(hb_ttf *f)
{
    return f ? f->line_height : 0;
}

/* Next code point from a UTF-8 string; malformed bytes come out as U+FFFD one at a time. */
static uint32_t utf8_next(const char **ps)
{
    const uint8_t *s = (const uint8_t *)*ps;
    uint32_t c = *s++;
    int more = c >= 0xf0 ? 3 : c >= 0xe0 ? 2 : c >= 0xc0 ? 1 : 0;
    if (c >= 0x80 && (more == 0 || c >= 0xf8)) {
        *ps = (const char *)s;
        return 0xfffd;
    }
    c &= more ? 0x3fu >> more : 0x7fu;    /* the lead byte's payload bits */
    for (int i = 0; i < more; i++, s++) {
        if ((*s & 0xc0) != 0x80) {
            *ps = (const char *)s;
            return 0xfffd;
        }
        c = c << 6 | (*s & 0x3f);
    }
    *ps = (const char *)s;
    return c;
}

/* Render one character into g (owning a fresh coverage copy when `keep`, else pointing at the
 * glyph slot's buffer, valid until the next load). */
static bool render(hb_ttf *f, uint32_t code, glyph *g, bool keep)
{
    unsigned index = fw_FT_Get_Char_Index(f->face, code);
    if (fw_FT_Load_Glyph(f->face, index, LOAD_FLAGS) != 0)
        return false;
    const struct fw_ft_glyph_slot *slot = f->face->glyph;
    const struct fw_ft_bitmap *bm = &slot->bitmap;
    g->advance = slot->advance_x;
    g->left = (int16_t)slot->bitmap_left;
    g->top = (int16_t)slot->bitmap_top;
    g->w = g->h = 0;
    g->alpha = 0;
    if (bm->pixel_mode != FW_FT_PIXEL_MODE_GRAY || bm->width <= 0 || bm->rows <= 0 || !bm->buffer)
        return true;                    /* a space, or nothing we can draw */
    g->w = (uint16_t)bm->width;
    g->h = (uint16_t)bm->rows;
    if (!keep) {
        if (bm->pitch != bm->width)     /* blit() wants packed rows; render() copies them */
            keep = true;
        else
            g->alpha = bm->buffer;
    }
    if (keep) {
        g->alpha = hb_malloc((size_t)g->w * g->h);
        if (!g->alpha) {
            g->w = g->h = 0;
            return true;                /* out of heap: advance, draw nothing */
        }
        for (int y = 0; y < g->h; y++)
            for (int x = 0; x < g->w; x++)
                g->alpha[y * g->w + x] = bm->buffer[y * bm->pitch + x];
    }
    return true;
}

static const glyph *lookup(hb_ttf *f, uint32_t code, glyph *scratch)
{
    if (code >= CACHE_FIRST && code <= CACHE_LAST) {
        glyph *g = &f->cache[code - CACHE_FIRST];
        if (!g->loaded) {
            if (!render(f, code, g, true))
                return 0;
            g->loaded = true;
        }
        return g;
    }
    return render(f, code, scratch, false) ? scratch : 0;
}

static inline hb_color blend(hb_color bg, hb_color fg, unsigned a)
{
    if (a >= 255)
        return fg;
    /* Per channel: bg + (fg - bg) * a / 255, on the 5/6/5-bit fields. */
    int br = bg >> 11, bgn = (bg >> 5) & 63, bb = bg & 31;
    int fr = fg >> 11, fgn = (fg >> 5) & 63, fb = fg & 31;
    int r = br + ((fr - br) * (int)a + 127) / 255;
    int gg = bgn + ((fgn - bgn) * (int)a + 127) / 255;
    int b = bb + ((fb - bb) * (int)a + 127) / 255;
    return (hb_color)(r << 11 | gg << 5 | b);
}

static void blit(hb_canvas *c, const glyph *g, int x0, int y0, hb_color color)
{
    for (int y = 0; y < g->h; y++) {
        int py = y0 + y;
        if (py < 0 || py >= c->h)
            continue;
        hb_color *row = c->pixels + py * c->stride;
        const uint8_t *src = g->alpha + y * g->w;
        for (int x = 0; x < g->w; x++) {
            int px = x0 + x;
            if (src[x] && px >= 0 && px < c->w)
                row[px] = blend(row[px], color, src[x]);
        }
    }
}

/* Lay out (and, with a canvas, draw) one string. The pen moves in 26.6 so unhinted advances
 * don't accumulate rounding; each glyph lands on the nearest whole pixel. */
static int run(hb_canvas *c, hb_ttf *f, int x, int y, const char *s, hb_color color)
{
    if (!f || !s)
        return 0;
    int32_t pen = 0;
    int baseline = y + f->ascent;
    while (*s) {
        glyph scratch;
        const glyph *g = lookup(f, utf8_next(&s), &scratch);
        if (!g)
            continue;
        if (c && g->alpha)
            blit(c, g, x + ((pen + 32) >> 6) + g->left, baseline - g->top, color);
        pen += g->advance;
    }
    return (pen + 32) >> 6;
}

int hb_ttf_text(hb_canvas *c, hb_ttf *f, int x, int y, const char *utf8, hb_color color)
{
    return run(c, f, x, y, utf8, color);
}

int hb_ttf_width(hb_ttf *f, const char *utf8)
{
    return run(0, f, 0, 0, utf8, 0);
}
