/* Homebrew loader: the part of the SDK that is flashed once, appended to body.bin.
 *
 * Entry points, patched into the stock firmware by build.py:
 *
 *   hb_menu_action -- the "Homebrew Apps" row in SET > SD Card (a type-3 settings row; the
 *                     firmware calls it with no arguments on tap). Lists C:\homebrew\*.BIN and
 *                     opens the app picker: a borrowed stock list screen (see below).
 *   hb_idle_hook   -- replaces main_idle_loop's `bl civ_tx_pump`: runs civ_tx_pump as before,
 *                     puts the borrowed screen back once the picker is left, then runs the
 *                     resident app's idle_hook, if it set one (see hb/abi.h).
 *   hb_input_hook  -- replaces main_idle_loop's `bl ui_input_poll_tick`: runs it as before
 *                     unless the resident app has grabbed input (api->input_grab).
 *   hb_audio_hook  -- replaces ssif0_rx_pump_dx_rec's `bl ssif_rx0L_ring_push36` (tick ISR):
 *                     queues the RX-audio block as before, then hands it to the app's
 *                     audio_hook, if set.
 *   hb_menu_draw   -- replaces the screen-draw switch's `bl menu_screen_draw`: draws MENU as
 *                     before, then writes our labels on page 2's empty tiles (graphics task).
 *   hb_menu_cmd    -- g_system_command_table's handler for command 0x37, a MENU tile tap (a
 *                     data patch): our tiles on page 2, the stock handler for everything else.
 *   hb_func_draw, hb_func_cmd_0..9, hb_func_page_cmd -- FUNCTION page 2, active only for the
 *                     resident app's HB_FUNC_TILE records. Page 1 and other callers pass through.
 *   hb_txr_hook    -- replaces voice_play_to_dsp_tick's `bl` to the ring-B push (tx.c): the
 *                     voice-memory keyer's samples, swapped for the app's while it transmits.
 *   hb_dabt_entry, hb_pabt_entry -- the data and prefetch abort vectors (fault.S): a fault in
 *                     the running app ends the app instead of stopping the radio.
 *
 * The picker. The firmware has no free list screen, so we borrow PLAYER SET (screen 0x63,
 * category 0x40, one stock row, deep in the voice-recorder menus): while the picker is up, its
 * category's row list, its title and its saved cursor are ours; the idle hook restores all
 * three the first pass after the user leaves the screen. Each app is one type-3 row whose
 * catalog record lives in the confirmed-unused padding gap build.py reserves; all of them share
 * hb_app_row_action, which finds the tapped row in fw_list_cursor.
 *
 * The MENU tiles. Page 2 of MENU has eight empty tiles. The first becomes APPS, which opens the
 * picker; the other seven go, in file-name order, to apps that ask for one with HB_MENU_TILE()
 * (hb/app.h), and start that app. The stock code still draws each empty tile; we only add a
 * label on top, so a tile looks like FUNCTION's text tiles. sdk/docs/ADDING-TO-MENUS.md has
 * the how and why.
 */
#include <stdbool.h>

#include "loader.h"
#include "hb/firmware.h"
#include "hb/tx.h"

#define APPS_DIR            "C:\\homebrew"
#define CARD_ROOT           "C:\\"
#define MAX_APPS            14          /* catalog slots build.py reserves */
#define APP_CATALOG_FIRST   HB_APP_CATALOG_FIRST /* profile reserves the row before this */
#define PICKER_SCREEN       0x63
#define PICKER_CATEGORY     0x40
#define NAME_MAX            13          /* 8.3 + NUL */

struct hb_loader_api g_api = {
    .abi_version = HB_ABI_VERSION,
    .fw_build = HB_FW_BUILD,
    .idle_hook = 0,
    .input_grab = 0,
    .audio_hook = 0,
    .tx_arm = tx_arm,
    .tx_begin = tx_begin,
    .tx_write = tx_write,
    .tx_end = tx_end,
    .tx_status = tx_status,
};

static uint32_t g_scratch[9];           /* the open RPCs' 36-byte scratch argument */

/* GCC emits calls to this for struct copies (the saved dialog records), even freestanding. */
void *memcpy(void *dst, const void *src, unsigned n)
{
    uint8_t *d = dst;
    const uint8_t *s = src;
    while (n--)
        *d++ = *s++;
    return dst;
}

/* ---- file loading ----------------------------------------------------------------------- */

static int g_handle;
static int32_t g_read_actual;

/* Make instruction fetch see freshly written code: clean D-cache and invalidate I-cache by
 * line over the range, then invalidate the branch predictor. Unverified on real hardware
 * (QEMU models no cache incoherency). */
static void cache_sync(uint32_t start, uint32_t len)
{
    for (uint32_t a = start & ~31u; a < start + len; a += 32) {
        __asm__ volatile("mcr p15, 0, %0, c7, c11, 1" :: "r"(a) : "memory");   /* DCCMVAU */
        __asm__ volatile("mcr p15, 0, %0, c7, c5, 1" :: "r"(a) : "memory");    /* ICIMVAU */
    }
    __asm__ volatile("mcr p15, 0, %0, c7, c5, 6\n\tdsb\n\tisb" :: "r"(0) : "memory");
}

/* Read the whole file into HB_APP_REGION in chunks, so no single file RPC has to move up to
 * 1 MB. Returns the length, or -1 on an error or a file bigger than the region. */
#define READ_CHUNK          0x10000u

static uint8_t g_probe;

static int32_t load_file(const char *path)
{
    if (fw_rpc_wait(fw_file_open(path, 0, &g_handle, g_scratch), FW_RPC_ERR_SELECT) != 0)
        return -1;
    uint32_t total = 0;
    int32_t result = -1;
    for (;;) {
        uint32_t want = HB_APP_REGION_SIZE - total;
        if (want > READ_CHUNK)
            want = READ_CHUNK;
        if (want == 0) {                /* region full: anything left means too big */
            g_read_actual = 0;
            if (fw_rpc_wait(fw_file_read(g_handle, &g_probe, 1, &g_read_actual),
                            FW_RPC_ERR_SELECT) == 0 && g_read_actual == 0)
                result = (int32_t)total;
            break;
        }
        g_read_actual = 0;
        if (fw_rpc_wait(fw_file_read(g_handle, (void *)(HB_APP_REGION + total), want,
                                     &g_read_actual), FW_RPC_ERR_SELECT) != 0 ||
            g_read_actual < 0)          /* negative errno, per the wrapper */
            break;
        total += (uint32_t)g_read_actual;
        if ((uint32_t)g_read_actual < want) {           /* short read: end of file */
            result = (int32_t)total;
            break;
        }
    }
    fw_rpc_wait(fw_file_close(g_handle, 0), FW_RPC_ERR_SELECT);
    return result;
}

/* ---- an app that crashes (fault.S) ------------------------------------------------------ */

struct { uint32_t sp, active; } g_guard;
volatile struct hb_fault g_fault;

/* Called from the abort handlers, in abort mode with IRQs masked: no firmware calls. Is this
 * fault the app's, and so ours to recover from? */
int hb_fault_recoverable(uint32_t spsr, uint32_t task_sp, uint32_t pc, uint32_t kind)
{
    if (!g_guard.active || (spsr & 0x1f) != 0x1f ||
        task_sp < HB_APP_REGION || task_sp > HB_APP_REGION + HB_APP_REGION_SIZE)
        return 0;
    uint32_t far, fsr;
    if (kind == 1) {
        __asm__ volatile("mrc p15, 0, %0, c6, c0, 0" : "=r"(far));     /* DFAR */
        __asm__ volatile("mrc p15, 0, %0, c5, c0, 0" : "=r"(fsr));     /* DFSR */
    } else {
        __asm__ volatile("mrc p15, 0, %0, c6, c0, 2" : "=r"(far));     /* IFAR */
        __asm__ volatile("mrc p15, 0, %0, c5, c0, 1" : "=r"(fsr));     /* IFSR */
    }
    g_fault.kind = kind;
    g_fault.pc = pc;
    g_fault.addr = far;
    g_fault.status = fsr;
    g_fault.count++;
    return 1;
}

static char g_app_name[NAME_MAX];
static char g_crash_lines[3][40];
static void func_tiles_clear(void);
static void func_tiles_load(const struct hb_app_header *h, uint32_t len);
static void func_tiles_tick(void);

static char *hex32(char *p, uint32_t v)
{
    *p++ = '0';
    *p++ = 'x';
    for (int i = 7; i >= 0; i--)
        *p++ = "0123456789abcdef"[(v >> (4 * i)) & 15];
    *p = 0;
    return p;
}

static char *copy(char *p, const char *s)
{
    while (*s)
        *p++ = *s++;
    *p = 0;
    return p;
}

#define GR3(off) FW_VDC5_REG(FW_VDC5_GR3, off)

/* Everything the app may have left switched on, as if it had exited: the hooks, the input
 * grab, the canvas (as hb_gfx_close leaves GR3), any transmission and the operator's consent. */
static void app_crashed(void)
{
    g_api.audio_hook = 0;
    g_api.idle_hook = 0;
    g_api.input_grab = 0;
    func_tiles_clear();
    GR3(GR_AB1) = (GR3(GR_AB1) & ~3u) | 1;
    GR3(GR_FLM_RD) &= ~1u;
    GR3(GR_UPDATE) |= 0x11;
    tx_session_end();

    /* about 28 characters fit a popup line */
    copy(copy(copy(g_crash_lines[0], "App "), g_app_name), " crashed.");
    char *p;
    p = copy(g_crash_lines[1], g_fault.kind == 1 ? "Data abort at " : "Prefetch abort at ");
    hex32(p, g_fault.pc);
    copy(g_crash_lines[2], "It was stopped, TX ended.");
    const char *lines[3] = { g_crash_lines[0], g_crash_lines[1], g_crash_lines[2] };
    loader_message(lines, 3);
}

/* The stock one-button dialog with our text, as ui_dialog.c does for apps, but owned by the
 * loader (the app that would normally do it may be the one that crashed). Its record is
 * snapshotted at the first idle pass, before any app can have swapped it. */
static struct fw_message_record g_ok_stock;
static bool g_ok_stock_saved, g_ok_ours;

void loader_message(const char *const *lines, int n)
{
    if (!g_ok_stock_saved)
        return;
    if (fw_dialog_state->active_item)
        fw_ui_dialog_close();           /* the crashed app's own popup, if it had one up */
    struct fw_message_record *rec = &fw_message_records[FW_DIALOG_RECORD_OK];
    *rec = g_ok_stock;
    for (int i = 0; i < 9; i++) {
        const char *s = i < n ? lines[i] : i == FW_MSG_BUTTON_RIGHT ? "OK" : "";
        rec->en[i] = s;
        rec->jp[i] = s;
    }
    rec->flags = 2;
    fw_ui_show_message_dialog(FW_DIALOG_ITEM_OK, 0, 0, 0);
    g_ok_ours = true;
}

static void loader_message_tick(void)
{
    if (!g_ok_stock_saved) {
        g_ok_stock = fw_message_records[FW_DIALOG_RECORD_OK];
        g_ok_stock_saved = true;
    }
    if (g_ok_ours && fw_dialog_state->active_item != FW_DIALOG_ITEM_OK) {
        fw_message_records[FW_DIALOG_RECORD_OK] = g_ok_stock;
        g_ok_ours = false;
    }
}

static void run_app(const char *path)
{
    if (g_api.idle_hook)
        return;                         /* an app is resident; don't load over it */

    func_tiles_clear();                  /* no callbacks may point into the next image */

    int32_t len = load_file(path);
    if (len < (int32_t)sizeof(struct hb_app_header) || len > (int32_t)HB_APP_REGION_SIZE)
        return;

    const struct hb_app_header *h = (const struct hb_app_header *)HB_APP_REGION;
    if (h->magic != HB_APP_MAGIC || h->abi_version != HB_ABI_VERSION)
        return;
    if (h->entry < HB_APP_REGION + sizeof *h || h->entry >= HB_APP_REGION + (uint32_t)len ||
        (h->entry & 3))
        return;
    if (h->image_end < HB_APP_REGION + (uint32_t)len ||
        h->image_end > HB_APP_REGION + HB_APP_REGION_SIZE)
        return;

    cache_sync(HB_APP_REGION, (uint32_t)len);
    int k = 0;
    for (const char *s = path + sizeof APPS_DIR; *s && *s != '.' && k < NAME_MAX - 1; s++)
        g_app_name[k++] = *s;
    g_app_name[k] = 0;
    tx_session_start(g_app_name);       /* a new session starts disarmed */
    if (hb_guard_call((void (*)(void *))h->entry, &g_api))
        app_crashed();
    else if (g_api.idle_hook)
        func_tiles_load(h, (uint32_t)len);
}

/* "C:\homebrew\<name>" into `path`, which must hold APP_PATH_MAX bytes. */
#define APP_PATH_MAX        (sizeof APPS_DIR + NAME_MAX)

static void app_path(char *path, const char *name)
{
    int k = 0;
    for (const char *s = APPS_DIR "\\"; *s; s++)
        path[k++] = *s;
    for (const char *s = name; *s; s++)
        path[k++] = *s;
    path[k] = 0;
}

/* ---- listing C:\homebrew ---------------------------------------------------------------- */

static char g_names[MAX_APPS][NAME_MAX];        /* file names, e.g. "HELLO.BIN" */
static char g_labels[MAX_APPS][NAME_MAX];       /* row labels, e.g. "HELLO" */
static int g_app_count;
static char g_dirent_name[0x14];
static struct fw_dirent g_dirent;

static char upper(char c)
{
    return c >= 'a' && c <= 'z' ? (char)(c - 'a' + 'A') : c;
}

/* Is `name` "<1-8 chars>.BIN" (any case)? Returns the stem length, or 0. */
static int bin_stem_len(const char *name)
{
    int n = 0;
    while (name[n] && n < NAME_MAX)
        n++;
    if (n < 5 || n >= NAME_MAX || name[n - 4] != '.' || upper(name[n - 3]) != 'B' ||
        upper(name[n - 2]) != 'I' || upper(name[n - 1]) != 'N')
        return 0;
    return n - 4;
}

static int name_cmp(const char *a, const char *b)
{
    while (*a && upper(*a) == upper(*b))
        a++, b++;
    return upper(*a) - upper(*b);
}

static void add_app(const char *name)
{
    int stem = bin_stem_len(name);
    if (!stem)
        return;
    /* Insertion sort, so the picker lists apps alphabetically. When full, keep the first
     * MAX_APPS names in that order, whatever order the directory returns them in. */
    if (g_app_count == MAX_APPS) {
        if (name_cmp(name, g_names[MAX_APPS - 1]) >= 0)
            return;
        g_app_count--;
    }
    int i = g_app_count++;
    for (; i > 0 && name_cmp(name, g_names[i - 1]) < 0; i--) {
        for (int k = 0; k < NAME_MAX; k++) {
            g_names[i][k] = g_names[i - 1][k];
            g_labels[i][k] = g_labels[i - 1][k];
        }
    }
    int k = 0;
    for (; name[k]; k++)
        g_names[i][k] = name[k];
    g_names[i][k] = 0;
    for (k = 0; k < stem; k++)
        g_labels[i][k] = name[k];
    g_labels[i][k] = 0;
}

static void scan_apps(void)
{
    int dir;
    g_app_count = 0;
    if (fw_rpc_wait(fw_dir_open(APPS_DIR, &dir, g_scratch), FW_RPC_ERR_SELECT) != 0)
        return;
    g_dirent.name = g_dirent_name;
    g_dirent.next_pos = 0;
    for (int guard = 0; guard < 512; guard++) {     /* never trust the end marker alone */
        g_dirent.pos = g_dirent.next_pos;
        g_dirent.name_len = sizeof g_dirent_name;
        g_dirent_name[0] = 0;
        if (fw_rpc_wait(fw_dir_read(dir, &g_dirent), FW_RPC_ERR_SELECT) != 0)
            break;                                  /* end of directory (or an error) */
        g_dirent_name[sizeof g_dirent_name - 1] = 0;
        if (g_dirent.kind == FW_DIRENT_FILE && g_dirent.size >= sizeof(struct hb_app_header) &&
            g_dirent.size <= HB_APP_REGION_SIZE)
            add_app(g_dirent_name);
    }
    fw_rpc_wait(fw_dir_close(dir), FW_RPC_ERR_SELECT);
}

/* ---- the picker screen ------------------------------------------------------------------ */

static uint32_t g_rows[MAX_APPS];
static bool g_picker_active;
static struct {
    uint32_t count;
    const uint32_t *list;
    const char *title_en, *title_jp;
    uint32_t saved_cursor;
} g_stock;

static const char g_title[] = "HOMEBREW APPS";
static const char g_no_apps[] = "No apps in \\homebrew";

static void hb_app_row_action(void)
{
    unsigned i = fw_list_cursor;
    if (i >= (unsigned)g_app_count)
        return;
    char path[APP_PATH_MAX];
    app_path(path, g_names[i]);
    run_app(path);
}

static void set_row(int i, void (*action)(void), int (*query)(uint8_t *), const char *label)
{
    volatile struct fw_settings_item *it = &fw_settings_catalog[APP_CATALOG_FIRST + i];
    it->action = action;
    it->query = query;
    it->flags = FW_ITEM_FLAGS_PLAIN;
    it->en = label;
    it->jp = label;
    g_rows[i] = 3u | ((uint32_t)(APP_CATALOG_FIRST + i) << 16);
}

static void picker_restore(void)
{
    volatile struct fw_settings_category *cat = &fw_settings_registry[PICKER_CATEGORY];
    volatile struct fw_screen_descriptor *d = &fw_screen_descriptors[PICKER_SCREEN - 0x13];
    cat->count = g_stock.count;
    cat->list = g_stock.list;
    d->title_en = g_stock.title_en;
    d->title_jp = g_stock.title_jp;
    fw_saved_cursor(PICKER_CATEGORY) = g_stock.saved_cursor;
    g_picker_active = false;
}

static void scan_tiles(void);

/* `from_menu`: the MENU tile, rather than the SD CARD row. Each opens the screen the way its
 * own neighbours do -- the row with a plain dispatch, which pushes SD CARD so EXIT returns to
 * it; the tile as the SET tile does, closing MENU first. */
static void open_picker(bool from_menu)
{
    if (g_api.idle_hook || g_picker_active)
        return;

    scan_apps();
    scan_tiles();
    int rows = g_app_count;
    for (int i = 0; i < g_app_count; i++)
        set_row(i, hb_app_row_action, 0, g_labels[i]);
    if (rows == 0) {
        set_row(0, FW_PLACEHOLDER_ACTION, FW_PLACEHOLDER_QUERY, g_no_apps);
        rows = 1;
    }

    volatile struct fw_settings_category *cat = &fw_settings_registry[PICKER_CATEGORY];
    volatile struct fw_screen_descriptor *d = &fw_screen_descriptors[PICKER_SCREEN - 0x13];
    g_stock.count = cat->count;
    g_stock.list = cat->list;
    g_stock.title_en = d->title_en;
    g_stock.title_jp = d->title_jp;
    g_stock.saved_cursor = fw_saved_cursor(PICKER_CATEGORY);

    cat->list = g_rows;
    cat->count = (uint32_t)rows;
    d->title_en = g_title;
    d->title_jp = g_title;
    fw_saved_cursor(PICKER_CATEGORY) = 0;
    g_picker_active = true;

    if (from_menu)
        fw_menu_open_screen(PICKER_SCREEN);
    else
        fw_operating_mode_change_dispatch(PICKER_SCREEN);
}

void hb_menu_action(void)
{
    open_picker(false);
}

/* ---- MENU tiles ------------------------------------------------------------------------- */

#define TILE_SCAN_FIRST_MS  3000        /* the first boot scan, after the idle loop starts */
#define TILE_SCAN_RETRY_MS  5000        /* while the card isn't readable yet... */
#define TILE_SCAN_TRIES     12          /* ...for about a minute; the picker rescans anyway */
#define TILE_HOLD_TICKS     0x25        /* the stock tiles' push-or-hold threshold */

struct tile_set {
    int count;                          /* app tiles, after APPS */
    char file[FW_MENU_P2_FREE - 1][NAME_MAX];
    char label[FW_MENU_P2_FREE - 1][HB_TILE_LABEL_MAX];
};

/* The draw hook runs on the graphics task while the UI thread may be rescanning, so a scan
 * fills the set that isn't published and then swaps one pointer: the drawer sees one set or
 * the other, never half of each. */
static struct tile_set g_tile_sets[2];
static struct tile_set *volatile g_tiles = &g_tile_sets[0];
static int g_tile_tries;
static uint32_t g_tile_next_ms;
static bool g_tile_clock_started, g_tiles_scanned;
static int g_pending_tile;              /* the tile whose action is armed */

static const char g_apps_label[] = "APPS";

static struct {
    struct hb_app_header h;
    struct hb_app_tile t;
} g_head;

/* The first 32 bytes of `name`: the header, and the tile record if there is one. */
static bool read_head(const char *name)
{
    char path[APP_PATH_MAX];
    app_path(path, name);
    if (fw_rpc_wait(fw_file_open(path, 0, &g_handle, g_scratch), FW_RPC_ERR_SELECT) != 0)
        return false;
    g_read_actual = 0;
    bool ok = fw_rpc_wait(fw_file_read(g_handle, &g_head, sizeof g_head, &g_read_actual),
                          FW_RPC_ERR_SELECT) == 0 && g_read_actual == (int32_t)sizeof g_head;
    fw_rpc_wait(fw_file_close(g_handle, 0), FW_RPC_ERR_SELECT);
    return ok;
}

/* Which listed apps want a tile. Uses the picker's sorted list, so run scan_apps() first. */
static void scan_tiles(void)
{
    struct tile_set *next = g_tiles == &g_tile_sets[0] ? &g_tile_sets[1] : &g_tile_sets[0];
    next->count = 0;
    for (int i = 0; i < g_app_count && next->count < FW_MENU_P2_FREE - 1; i++) {
        if (!read_head(g_names[i]) || g_head.h.magic != HB_APP_MAGIC ||
            g_head.h.abi_version != HB_ABI_VERSION || g_head.t.magic != HB_TILE_MAGIC)
            continue;
        int n = next->count++;
        for (int k = 0; k < NAME_MAX; k++)
            next->file[n][k] = g_names[i][k];
        int k = 0;
        for (; k < HB_TILE_LABEL_MAX - 1 && g_head.t.label[k]; k++)
            next->label[n][k] = g_head.t.label[k];
        next->label[n][k] = 0;
    }
    g_tiles = next;
    g_tiles_scanned = true;
}

/* At boot, from the idle hook: the card may not be mounted the first time, so keep trying
 * for a while. A card with no \homebrew counts as scanned (no tiles). */
static void boot_tile_scan(void)
{
    uint32_t now = fw_tick_ms;
    if (!g_tile_clock_started) {
        g_tile_clock_started = true;
        g_tile_next_ms = now + TILE_SCAN_FIRST_MS;
        return;
    }
    if ((int32_t)(now - g_tile_next_ms) < 0)
        return;
    int dir;
    if (fw_rpc_wait(fw_dir_open(APPS_DIR, &dir, g_scratch), FW_RPC_ERR_SELECT) == 0) {
        fw_rpc_wait(fw_dir_close(dir), FW_RPC_ERR_SELECT);
        scan_apps();
        scan_tiles();
        return;
    }
    /* No \homebrew. If the card itself is readable that is the answer (no tiles); if not, it
     * may still be mounting, or there's no card: try again later, but not for ever. */
    bool card = fw_rpc_wait(fw_dir_open(CARD_ROOT, &dir, g_scratch), FW_RPC_ERR_SELECT) == 0;
    if (card)
        fw_rpc_wait(fw_dir_close(dir), FW_RPC_ERR_SELECT);
    if (card || ++g_tile_tries >= TILE_SCAN_TRIES)
        g_tiles_scanned = true;         /* opening the picker scans again anyway */
    g_tile_next_ms = now + TILE_SCAN_RETRY_MS;
}

static const char *tile_label(const struct tile_set *t, unsigned slot)
{
    if (slot == 0)
        return g_apps_label;
    if (slot - 1 < (unsigned)t->count)
        return t->label[slot - 1];
    return 0;
}

/* The tile's label, as FUNCTION draws its tile names: font 1, 17 px, white, centred. Only
 * when the stock code has just redrawn the tile underneath -- the same test it uses -- since
 * text drawn again over itself would thicken. */
void hb_menu_draw(void)
{
    bool redraw = (fw_ui_redraw_all & 1) || fw_menu_draw_state[2] != fw_menu_draw_prev[2];
    fw_menu_screen_draw();
    if (!redraw || fw_menu_draw_state[1] != 2)
        return;
    const struct tile_set *t = g_tiles;
    for (unsigned slot = 0; slot < FW_MENU_P2_FREE; slot++) {
        const char *label = tile_label(t, slot);
        if (!label)
            break;
        unsigned len = 0;
        while (label[len])
            len++;
        static const uint16_t pos[2] = { 45, 50 };
        fw_part_text(1, FW_MENU_P2_PART0 + slot, label, len, 1, 0x11, 0xc, pos, 1, 0);
    }
}

static int tile_action(void)
{
    int slot = g_pending_tile;
    if (slot == 0) {
        open_picker(true);
        return 0;
    }
    const struct tile_set *t = g_tiles;
    if (slot - 1 >= t->count)
        return 0;
    char path[APP_PATH_MAX];
    app_path(path, t->file[slot - 1]);
    run_app(path);
    return 0;
}

/* Command 0x37. Page 2's slots 0-7 do nothing in stock firmware, so a tap there that lands on
 * one of our tiles is ours; every other tap goes to the stock handler unchanged. */
int hb_menu_cmd(void)
{
    unsigned slot = fw_touch_slot;
    if (fw_menu_page != 1 || slot >= FW_MENU_P2_FREE || !tile_label(g_tiles, slot))
        return fw_menu_tile_cmd();
    fw_key_beep();
    g_pending_tile = (int)slot;
    fw_push_or_hold_arm(tile_action, tile_action, TILE_HOLD_TICKS, 0);
    return 1;
}

/* ---- FUNCTION page 2 -------------------------------------------------------------------- */

/* The first eleven pointers are the stock FUNCTION list, checked by build.py. Dot ids are
 * unused entries inside the stock zone-command table (not padding beyond its end). The
 * published list starts at count 11; only a resident app with valid records enables 13. */
static const uint16_t g_func_dot_zones[2][5] = {
    { 0x16e, 151, 212, 216, 268 },
    { 0x171, 246, 305, 216, 268 },
};
const void *const g_func_zones[13] = {
    (void *)HB_ADDR_FUNCTION_ZONE_RECTS_0, (void *)HB_ADDR_FUNCTION_ZONE_RECTS_1, (void *)HB_ADDR_FUNCTION_ZONE_RECTS_2, (void *)HB_ADDR_FUNCTION_ZONE_RECTS_3,
    (void *)HB_ADDR_FUNCTION_ZONE_RECTS_4, (void *)HB_ADDR_FUNCTION_ZONE_RECTS_5, (void *)HB_ADDR_FUNCTION_ZONE_RECTS_6, (void *)HB_ADDR_FUNCTION_ZONE_RECTS_7,
    (void *)HB_ADDR_FUNCTION_ZONE_RECTS_8, (void *)HB_ADDR_FUNCTION_ZONE_RECTS_9, (void *)HB_ADDR_FUNCTION_ZONE_RECTS_10,
    g_func_dot_zones[0], g_func_dot_zones[1],
};

static const struct hb_func_tile *g_func_records[HB_FUNC_TILE_MAX];
static unsigned g_func_count, g_func_pending;
static bool g_func_dirty;
static uint8_t g_func_page, g_func_last_mode;

struct func_view {
    unsigned count;
    char label[HB_FUNC_TILE_MAX][HB_TILE_LABEL_MAX];
    uint8_t state[HB_FUNC_TILE_MAX];
};
static struct func_view g_func_views[2];
static struct func_view *volatile g_func_view = &g_func_views[0];
static uint32_t g_func_generation;

static void func_redraw(void)
{
    fw_ui_change_flags |= 0x40;
}

static void func_tiles_clear(void)
{
    if (g_func_count)
        g_func_dirty = true;
    g_func_count = 0;
    g_api.func_tile_callback = 0;
}

static bool func_code_valid(void (*fn)(void), uint32_t end)
{
    uint32_t a = (uint32_t)fn;
    return a >= HB_APP_REGION + sizeof(struct hb_app_header) && a < end && !(a & 3);
}

/* Only after entry initialized the app and yielded. No app pointer is used by the drawer.
 * Invalid records disable the whole set, rather than publishing a partially checked set. */
static void func_tiles_load(const struct hb_app_header *h, uint32_t len)
{
    uint32_t end = HB_APP_REGION + len;
    uint32_t p = HB_APP_REGION + sizeof *h;
    if (p + sizeof(struct hb_app_tile) <= end && *(const uint32_t *)p == HB_TILE_MAGIC)
        p += sizeof(struct hb_app_tile);
    unsigned n = 0;
    while (p + sizeof(uint32_t) <= end &&
           *(const uint32_t *)p == HB_FUNC_TILE_MAGIC) {
        if (p + sizeof(struct hb_func_tile) > end)
            return;
        const struct hb_func_tile *t = (const void *)p;
        unsigned k = 0;
        while (k < HB_TILE_LABEL_MAX && t->label[k])
            k++;
        if (n == HB_FUNC_TILE_MAX || p + sizeof *t > h->entry || k == HB_TILE_LABEL_MAX ||
            (uint32_t)t->state < HB_APP_REGION || (uint32_t)t->state >= h->image_end ||
            !func_code_valid(t->toggle, end) || (t->hold && !func_code_valid(t->hold, end)))
            return;
        g_func_records[n++] = t;
        p += sizeof *t;
    }
    g_func_count = n;
    g_func_dirty = true;
}

/* UI thread, after the app slice. Publish an immutable copy for drawing, including labels:
 * even a crash or another app load can't leave the graphics task reading app memory. */
static void func_tiles_tick(void)
{
    if (!g_api.idle_hook)
        func_tiles_clear();
    struct func_view *old = g_func_view;
    bool changed = g_func_dirty || old->count != g_func_count;
    for (unsigned i = 0; i < g_func_count; i++)
        if (old->state[i] != !!*g_func_records[i]->state)
            changed = true;
    if (changed) {
        g_func_dirty = false;
        struct func_view *next = old == &g_func_views[0] ? &g_func_views[1] : &g_func_views[0];
        next->count = g_func_count;
        for (unsigned i = 0; i < g_func_count; i++) {
            memcpy(next->label[i], g_func_records[i]->label, HB_TILE_LABEL_MAX);
            next->state[i] = !!*g_func_records[i]->state;
        }
        __asm__ volatile("dmb" ::: "memory");
        g_func_view = next;
        g_func_generation++;
        fw_function_zone_count = g_func_count ? 13 : 11;
        if (!g_func_count)
            g_func_page = 0;
        func_redraw();
    }
    uint8_t mode = fw_menu_mode;
    if (mode == 6 && g_func_last_mode != 6 && g_func_page) {
        g_func_page = 0;
        func_redraw();
    }
    g_func_last_mode = mode;
}

static int func_queue(bool hold)
{
    if (g_func_page && fw_menu_mode == 6 && g_func_pending < g_func_count &&
        g_api.idle_hook && !g_api.func_tile_callback) {
        const struct hb_func_tile *t = g_func_records[g_func_pending];
        g_api.func_tile_callback = hold ? t->hold : t->toggle;
    }
    return 0;
}

static int func_toggle(void) { return func_queue(false); }
static int func_hold(void) { return func_queue(true); }

static int func_command(unsigned slot, int (*stock)(void))
{
    if (fw_menu_mode != 6 || !g_func_page || !g_func_count)
        return stock();
    fw_key_beep();
    g_func_pending = slot;
    fw_push_or_hold_arm(func_toggle, func_hold, 0xc8, 0);
    return 1;                           /* empty page-2 slots must also consume the touch */
}

#define FUNC_COMMAND(slot, addr) \
    int hb_func_cmd_##slot(void) { return func_command(slot, FW_FN(addr, int, (void))); }
FUNC_COMMAND(0, HB_ADDR_FUNCTION_HANDLERS_0)
FUNC_COMMAND(1, HB_ADDR_FUNCTION_HANDLERS_1)
FUNC_COMMAND(2, HB_ADDR_FUNCTION_HANDLERS_2)
FUNC_COMMAND(3, HB_ADDR_FUNCTION_HANDLERS_3)
FUNC_COMMAND(4, HB_ADDR_FUNCTION_HANDLERS_4)
FUNC_COMMAND(5, HB_ADDR_FUNCTION_HANDLERS_5)
FUNC_COMMAND(6, HB_ADDR_FUNCTION_HANDLERS_6)
FUNC_COMMAND(7, HB_ADDR_FUNCTION_HANDLERS_7)
FUNC_COMMAND(8, HB_ADDR_FUNCTION_HANDLERS_8)
FUNC_COMMAND(9, HB_ADDR_FUNCTION_HANDLERS_9)

/* Dot zones use command 0x38 with slots 0/1, like MENU. Its other callers stay stock. */
int hb_func_page_cmd(void)
{
    if (fw_menu_mode != 6)
        return fw_menu_dot_cmd();
    if (g_func_count && fw_touch_slot <= 1) {
        /* Stock uses a NON-NULL release no-op. A NULL short callback leaves bit 7
         * armed after release, suppressing the next gesture in the touch scanner. */
        fw_push_or_hold_arm(fw_command_noop, 0, 0, 1);
        if (g_func_page != fw_touch_slot) {
            g_func_page = fw_touch_slot;
            func_redraw();
        }
    }
    return 1;
}

void hb_func_draw(void)
{
    /* Copy before any firmware call can yield the graphics task. A short IRQ-masked copy
     * prevents the UI from publishing twice and reusing this buffer halfway through it. */
    uint32_t cpsr;
    __asm__ volatile("mrs %0, cpsr\n\tcpsid i\n\tdmb" : "=r"(cpsr) :: "memory");
    struct func_view view = *g_func_view;
    uint32_t generation = g_func_generation;
    unsigned page = g_func_page;
    __asm__ volatile("msr cpsr_c, %0" :: "r"(cpsr) : "memory");

    static uint32_t drawn_generation;
    static unsigned drawn_page = 2;
    bool redraw = (fw_ui_redraw_all & 1) || generation != drawn_generation || page != drawn_page;
    /* FUNCTION's tests cover bytes +1..+0x23 (including per-function values and cursor).
     * Save this before the stock draw: its caller subsequently updates the previous frame. */
    for (unsigned i = 0; i < 0x24; i++)
        if (fw_menu_draw_state[i] != fw_menu_draw_prev[i])
            redraw = true;
    fw_function_screen_draw();
    drawn_generation = generation;
    drawn_page = page;
    if (!view.count || !redraw)
        return;
    if (page) {
        for (unsigned i = 0; i < HB_FUNC_TILE_MAX; i++) {
            unsigned part = 0x142 + i;
            bool on = i < view.count && view.state[i];
            fw_part_clear(1, part, 9);
            fw_part_button(1, part, 0xcf + 3 * on, 0xce + 3 * on, 0xd0 + 3 * on);
            if (i < view.count) {
                unsigned len = 0;
                while (view.label[i][len])
                    len++;
                static const uint16_t name_pos[2] = { 45, 26 }, state_pos[2] = { 45, 69 };
                fw_part_text(1, part, view.label[i], len, 1, 0x11, on ? 0xc : 0x19, name_pos, 1, 0);
                fw_part_text(1, part, on ? "ON" : "OFF", on ? 2 : 3, 1, 0xe,
                             on ? 0x18 : 0x1a, state_pos, 1, 0);
            }
            if (fw_menu_draw_state[0x23] == i + 1)
                fw_part_frame(1, part, 0x11d);
        }
    }
    static const uint16_t zero[2] = { 0, 0 };
    for (unsigned i = 0; i < 2; i++) {
        fw_part_clear(1, 0x15a + i, 9);
        fw_part_picture(1, 0x15a + i, 0x15f + i, zero);
        if (i == page)
            fw_part_frame(1, 0x15a + i, 0x15e);
    }
}

void hb_idle_hook(void)
{
    fw_civ_tx_pump();
    if (!g_tiles_scanned && !g_picker_active && !g_api.idle_hook)
        boot_tile_scan();
    if (g_picker_active && fw_current_screen != PICKER_SCREEN)
        picker_restore();
    loader_message_tick();
    tx_idle_tick();
    void (*hook)(void) = g_api.idle_hook;
    if (hook) {
        if (hb_guard_call((void (*)(void *))hook, 0))
            app_crashed();
    } else {
        g_api.input_grab = 0;           /* no app, no grab -- whatever the app left behind */
        g_api.audio_hook = 0;
        tx_session_end();               /* and no transmission or consent outlives it */
    }
    func_tiles_tick();
}

/* Runs in the tick ISR (see hb/abi.h). The stock push first, so the firmware's own reader
 * sees exactly what it always did. */
void hb_audio_hook(const int16_t *block)
{
    fw_ssif_rx0L_ring_push36(block);
    void (*hook)(const int16_t *, uint32_t) = g_api.audio_hook;
    if (hook)
        hook(block, 36);
}

void hb_input_hook(void)
{
    tx_input_tick();                    /* any key or touch ends a transmission */
    if (!g_api.input_grab) {
        fw_ui_input_poll_tick();
        return;
    }
    /* Grabbed: the firmware sees no touch or key activity. Keep the key scanner's shadow
     * equal to the live bits, so keys held or released meanwhile don't turn into presses
     * once the grab ends. */
    for (int k = FW_FP_KEYS_FIRST; k <= FW_FP_KEYS_LAST; k++)
        fw_fp_latched[k] = fw_fp_regs[k];
}
