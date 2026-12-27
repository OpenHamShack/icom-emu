/* Stock firmware entry points and data used by the homebrew loader and runtime.
 *
 * Stock addresses come from the selected sdk/loader/profiles release. The build
 * tools force-include its generated header. Comments retain the original trace references.
 */
#ifndef HB_FIRMWARE_H
#define HB_FIRMWARE_H

#include <stdint.h>

#ifndef HB_FW_BUILD
#error "Build with sdk/tools/build_app.py or sdk/loader/build.py to select a firmware profile"
#endif

#define FW_FN(addr, ret, args) ((ret (*) args)(addr))

/* ---- CI-V (notes/kernel-rtos.md, "CI-V reply staging") ---------------------------------- */
#define fw_civ_tx_pump              FW_FN(HB_ADDR_fw_civ_tx_pump, void, (void))

/* ---- SD-card file RPC wrappers (sdk/api/filesystem.md) --------------------------------
 * Each posts a request to sdcard_file_rpc_dispatch_task; pass the result to fw_rpc_wait,
 * which blocks until it completes and returns 0 on success. NOTE: fw_rpc_wait is unbounded
 * if the RPC ring is full (notes/kernel-rtos.md). */
#define fw_file_open    FW_FN(HB_ADDR_fw_file_open, int, (const char *path, int flags, int *handle, void *scratch36))
#define fw_file_read    FW_FN(HB_ADDR_fw_file_read, int, (int handle, void *dst, uint32_t len, int32_t *actual))
#define fw_file_close   FW_FN(HB_ADDR_fw_file_close, int, (int handle, int zero))
#define fw_file_write   FW_FN(HB_ADDR_fw_file_write, int, (int handle, const void *src, uint32_t len, int32_t *actual))
#define fw_rpc_wait     FW_FN(HB_ADDR_fw_rpc_wait, int, (int request, int err_select))
/* fw_file_open flags are newlib's: the stock screen-capture writer (0x20023f8c) creates with
 * O_WRONLY | O_CREAT | O_TRUNC | 0x8000 (binary). The write wrapper is RPC 0x12, the same
 * shape as the read (notes/memory-map.md, "Screen capture and voice recording"). */
#define FW_O_CREATE_WRITE 0x8601
#define FW_RPC_ERR_SELECT 0x46

/* Directory listing, same RPC family (ids 6/9/7). Pattern from the stock "does this file
 * exist" lookup FUN_200221cc: open the directory, then read entries by position cookie --
 * set d.pos = d.next_pos and d.name_len before each read -- until the RPC fails (end of
 * directory). Observed live: kind 1 = regular file, with st_mode-style permissions at +0x10
 * (0x1b6 = 0666) and the size at +0x14; the stock folder browser treats kind 2 as directories
 * (skipping "." and ".."), and kind 3 as a long-name entry followed by the entry it names. */
struct fw_dirent {                      /* 0x34 bytes */
    uint8_t   _0[8];
    char     *name;                     /* in: buffer, out: filled */
    uint16_t  name_len;                 /* in: buffer size (stock uses 0x14) */
    uint8_t   kind;                     /* 1 file, 2 directory, 3 long name */
    uint8_t   _f;
    uint32_t  mode;                     /* +0x10 */
    uint32_t  size;                     /* +0x14 */
    uint8_t   _18[0x14];
    uint32_t  pos;                      /* +0x2c in: entry to read */
    uint32_t  next_pos;                 /* +0x30 out: cookie for the next read */
};
#define FW_DIRENT_FILE  1
#define fw_dir_open     FW_FN(HB_ADDR_fw_dir_open, int, (const char *path, int *handle, void *scratch36))
#define fw_dir_read     FW_FN(HB_ADDR_fw_dir_read, int, (int handle, struct fw_dirent *d))
#define fw_dir_close    FW_FN(HB_ADDR_fw_dir_close, int, (int handle))

/* ---- Front panel input (notes/front-panel-report.md) -------------------------------------
 * The RL78 front-panel MCU's 32-byte register file, updated by the SCIF3 RX path on change.
 * +0x13 touch tag (0 = touching, calibrated pixels), +0x14/+0x16 X/Y BE16 (0..479/0..271),
 * +0x0d..+0x11 key bits. The key scanner diffs against the latched shadow copy. */
#define fw_fp_regs              ((volatile uint8_t *)HB_ADDR_fw_fp_regs)
#define fw_fp_latched           ((volatile uint8_t *)HB_ADDR_fw_fp_latched)
#define FW_FP_TOUCH_TAG         0x13
#define FW_FP_TOUCH_X           0x14
#define FW_FP_TOUCH_Y           0x16
#define FW_FP_KEYS_FIRST        0x0d
#define FW_FP_KEYS_LAST         0x11
/* Touch, keys, auto-repeat and long-press ticking, called once per main_idle_loop pass. */
#define fw_ui_input_poll_tick   FW_FN(HB_ADDR_fw_ui_input_poll_tick, void, (void))
/* Queue one 36-sample DX_REC L block (48 kHz int16) for qso_recorder_rx_audio_block; called by
 * ssif0_rx_pump_dx_rec (0x20060614) from the tick ISR. notes/dsp-protocol.md. */
#define fw_ssif_rx0L_ring_push36 FW_FN(HB_ADDR_fw_ssif_rx0L_ring_push36, void, (const int16_t *block))

/* ---- The voice-memory keyer (sdk/api/tx.md, traced in v1.42 2026-11-23) ----------------
 * T1..T8 on the VOICE screen and CI-V 28 00 0n send C:\IC-7300\VoiceTx\voicetx<n>.wav. The
 * CI-V handler (0x20010664) is the whole sequence: fw_voice_tx_check(slot) must say 0 (it is
 * where the firmware refuses: 3 = TX inhibited here, from 0x2001344c's band and inhibit
 * checks, or a DATA mode, or the file missing), fw_voice_tx_busy() must be 0, then
 * fw_voice_tx_start(slot). The supervisor 0x2004b8e8 (a firmware task) opens the file with
 * the audio player (0x20047c68), whose frames voice_play_to_dsp_tick (0x20067458, from
 * main_idle_loop) hands to fw_voice_txr_push 36 samples at a time while the keyer is busy:
 * ring B, the DSP's transmit input. It raises its PTT request (fw_voice_tx[3]), which the PTT
 * arbiter (0x200653c8) turns into a real key-up only through the firmware's own checks, waits
 * for the radio to be in transmit (state 5), and unkeys when the player reaches the end of
 * the file. fw_voice_tx_stop() is what every stock cancel path calls (keys, PTT, band
 * change...). */
#define fw_voice_tx             ((volatile uint8_t *)HB_ADDR_fw_voice_tx)  /* [0] slot, [1] repeat, [2] state, [3] PTT request */
#define FW_VOICE_TX_STATE       2
#define FW_VOICE_TX_ON_AIR      5           /* state: keyed and playing */
#define fw_voice_tx_check       FW_FN(HB_ADDR_fw_voice_tx_check, int, (unsigned slot))
#define fw_voice_tx_busy        FW_FN(HB_ADDR_fw_voice_tx_busy, int, (void))
#define fw_voice_tx_start       FW_FN(HB_ADDR_fw_voice_tx_start, int, (unsigned slot))
#define fw_voice_tx_stop        FW_FN(HB_ADDR_fw_voice_tx_stop, void, (void))
/* The CI-V handler calls this first when the current screen is 0x52 or 0x61. */
#define fw_voice_tx_leave_screen FW_FN(HB_ADDR_fw_voice_tx_leave_screen, void, (void))
#define fw_voice_tx_paths       ((char (*)[32])HB_ADDR_fw_voice_tx_paths)        /* 8 x "C:\IC-7300\VoiceTx\voicetxN.wav" */
#define fw_voice_tx_missing     ((volatile uint8_t *)HB_ADDR_fw_voice_tx_missing)  /* per slot: 0 = file present */
#define fw_voice_indicator      ((volatile uint8_t *)HB_ADDR_fw_voice_indicator)  /* CI-V sets [0] = 1 */
/* Queue one 12-byte entry (6 samples, 8 kHz int16) on ring B; called only from
 * voice_play_to_dsp_tick's transmit branch (0x20067514). */
#define fw_voice_txr_push       FW_FN(HB_ADDR_fw_voice_txr_push, void, (const void *entry))
#define FW_VOICE_TXR_PUSH_SITE  HB_ADDR_FW_VOICE_TXR_PUSH_SITE

/* ---- Operating mode and RF POWER -------------------------------------------------------- */
#define fw_mode_byte            (*(volatile uint8_t *)HB_ADDR_fw_mode_byte) /* high nibble: 0 LSB 1 USB 2 CW 3 CW-R 4 RTTY 5 RTTY-R 6 AM 7 FM */
#define fw_data_mode            (*(volatile uint8_t *)HB_ADDR_fw_data_mode) /* low 2 bits: D1..D3, 0 = off */
/* RF POWER in force, 0..255 (= 0..100 %): a RAM copy of the band group's stored setting
 * (0x203de4cc + group + 0x266), reloaded from it at key-up and on band changes (0x20045ecc,
 * 0x2006c81c), so writing it does not hold. 0x2002044c turns it into the PA's set point,
 * POCV, through the factory calibration; the loader caps it there (sdk/loader/tx.c). */
#define fw_rf_power_now         (*(volatile uint8_t *)HB_ADDR_fw_rf_power_now)
#define FW_POCV_RF_POWER_LOAD   HB_ADDR_FW_POCV_RF_POWER_LOAD  /* ldr r0, =0x203902e0; ldrb r4, [r0] */

/* ---- Exception vectors -----------------------------------------------------------------
 * The base loader points VBAR at 0x20005000 (notes/base-loader.md), whose eight
 * `ldr pc, [pc, #24]` take their handlers from the literals at 0x20005020. The stock data and
 * prefetch abort handlers end in `b .` for anything but a few fixed cases, with IRQs masked:
 * the whole radio stops, transmitter and all. */
#define FW_VECTOR_PABT_LITERAL  HB_ADDR_FW_VECTOR_PABT_LITERAL
#define FW_VECTOR_DABT_LITERAL  HB_ADDR_FW_VECTOR_DABT_LITERAL
#define FW_STOCK_PABT           HB_ADDR_FW_STOCK_PABT
#define FW_STOCK_DABT           HB_ADDR_FW_STOCK_DABT

/* ---- Time ------------------------------------------------------------------------------ */
/* RTX's os_time: +1 per RTOS tick in rtos_tick_handler (0x20188084), i.e. per OSTM0 interval
 * of CMP + 1 = 32001 counts at 32 MHz (measured 1 kHz). sdk/runtime/clock.c builds
 * hb_clock32() on it. */
#define fw_tick_ms              (*(volatile uint32_t *)HB_ADDR_fw_tick_ms)

/* ---- VDC5 channel 0 graphics planes (sdk/runtime/gfx.c; RZ/A1H HW manual ch. 35) -------
 * The firmware draws its UI into GR2 (RGB565 480x272, AB1 DISP_SEL = BLEND); GR0/GR1 are
 * off and GR3 -- the top of the fixed GR0 < GR1 < GR2 < GR3 stack -- is left at LOWER, i.e.
 * transparent. Offsets per plane: */
#define FW_VDC5_GR2             0xfcff7700u
#define FW_VDC5_GR3             0xfcff7780u
#define GR_UPDATE   0x00        /* b0 IBUS_VEN, b4 P_VEN, b8 UPDATE; read 1 until applied */
#define GR_FLM_RD   0x04        /* b0 = read enable */
#define GR_FLM1     0x08
#define GR_FLM2     0x0c        /* framebuffer base */
#define GR_FLM3     0x10        /* [30:16] line stride */
#define GR_FLM4     0x14
#define GR_FLM5     0x18        /* [26:16] lines - 1 */
#define GR_FLM6     0x1c        /* [31:28] format (0 = RGB565), [26:16] width - 1, [12:10] swap */
#define GR_AB1      0x20        /* [1:0] DISP_SEL: 0 back, 1 lower, 2 current, 3 blend */
#define GR_AB2      0x24        /* {VS, VW} */
#define GR_AB3      0x28        /* {HS, HW} */
#define GR_AB4      0x2c
#define GR_AB5      0x30
#define GR_AB6      0x34
#define GR_AB7      0x38
#define FW_VDC5_REG(plane, off) (*(volatile uint32_t *)((plane) + (off)))

/* ---- SET-style list screens (notes/ui-menu.md, "SET-style settings-list engine") -------- */
struct fw_settings_category {           /* g_settings_category_registry entry */
    uint32_t        count;
    const uint32_t *list;               /* entries: type | (val << 16); type 3 = catalog item */
    uint32_t        flags;
};
struct fw_settings_item {               /* g_settings_item_catalog record, 20 bytes */
    void      (*action)(void);          /* type-3 row tapped; row index in fw_list_cursor */
    int       (*query)(uint8_t *out);   /* NULL = always selectable */
    uint32_t    flags;                  /* low byte = render kind, 0 = plain label */
    const char *en;
    const char *jp;
};
struct fw_screen_descriptor {           /* g_screen_descriptor_table, indexed by screen - 0x13 */
    void       *render;
    uint8_t     _4[4];
    const char *title_en;
    const char *row_label_en;           /* how a parent list labels this screen */
    const char *title_jp;
    const char *row_label_jp;
};

#define fw_settings_registry    ((volatile struct fw_settings_category *)HB_ADDR_fw_settings_registry)
#define fw_settings_catalog     ((volatile struct fw_settings_item *)HB_ADDR_fw_settings_catalog)
#define fw_screen_descriptors   ((volatile struct fw_screen_descriptor *)HB_ADDR_fw_screen_descriptors)
#define fw_current_screen       (*(volatile uint8_t *)HB_ADDR_fw_current_screen)
#define fw_list_cursor          (*(volatile uint16_t *)HB_ADDR_fw_list_cursor)
/* Per-category saved list cursor (EEPROM-backed region 2). */
#define fw_saved_cursor(cat)    (*(volatile uint32_t *)(HB_ADDR_fw_saved_cursor + 0x288 + (cat) * 4))

#define fw_operating_mode_change_dispatch FW_FN(HB_ADDR_fw_operating_mode_change_dispatch, void, (unsigned screen))

/* Stock placeholder row: non-selectable, no-op action. */
#define FW_PLACEHOLDER_ACTION   ((void (*)(void))HB_ADDR_FW_PLACEHOLDER_ACTION)
#define FW_PLACEHOLDER_QUERY    ((int (*)(uint8_t *))HB_ADDR_FW_PLACEHOLDER_QUERY)
#define FW_ITEM_FLAGS_PLAIN     0x00010700u     /* same as the stock "Format" row */

/* ---- The MENU screen's tile grid (notes/ui-menu.md, "Tile screens: MENU and FUNCTION";
 * sdk/docs/ADDING-TO-MENUS.md) --------------------------------------------------------------
 *
 * MENU has two pages of ten tiles. Page 2 shows eight empty tiles before PRESET and SET.
 * Drawing is code, not data: fw_menu_screen_draw draws every part (title, tiles, page dots,
 * back) with hard-coded part and picture ids, and is called from the screen-draw switch at
 * 0x2008068c. It runs on the graphics task, not the UI thread. Each tile is redrawn only when
 * the whole screen is (bit 0 of fw_ui_redraw_all) or the cursor has moved
 * (fw_menu_draw_state[2] != fw_menu_draw_prev[2]); page 2 is showing while
 * fw_menu_draw_state[1] == 2.
 *
 * Taps are data: the touch zone (0xe8..0xf1, the same zones on both pages) maps through
 * g_touch_zone_command_table (0x2019d530, {u16 command, u8 slot, u8 hold}) to system command
 * 0x37 with the slot in fw_touch_slot, and g_system_command_table sends 0x37 to
 * fw_menu_tile_cmd. That handler beeps, picks the tile from the page (fw_menu_page, 0 or 1)
 * and the slot, and arms the tile's action through fw_push_or_hold_arm so it runs on release.
 * On page 2 it returns 0 for slots 0-7. */
#define fw_menu_screen_draw     FW_FN(HB_ADDR_fw_menu_screen_draw, void, (void))
#define fw_menu_tile_cmd        FW_FN(HB_ADDR_fw_menu_tile_cmd, int, (void))
#define FW_CMD_MENU_TILE        0x37
#define fw_system_command_table ((volatile uint32_t *)HB_ADDR_fw_system_command_table)   /* 279 x {id, handler} */
#define fw_menu_draw_state      ((volatile uint8_t *)HB_ADDR_fw_menu_draw_state)
#define fw_menu_draw_prev       ((volatile uint8_t *)HB_ADDR_fw_menu_draw_prev)
#define fw_ui_redraw_all        (*(volatile uint8_t *)HB_ADDR_fw_ui_redraw_all)
#define fw_menu_page            (*(volatile uint8_t *)HB_ADDR_fw_menu_page)   /* 0x203de174 + 0x1f */
#define fw_touch_slot           (*(volatile uint8_t *)HB_ADDR_fw_touch_slot)
#define FW_MENU_P2_PART0        0x14f   /* the parts of page 2's empty tiles: 0x14f..0x156 */
#define FW_MENU_P2_FREE         8
/* The key beep every tile handler starts with. */
#define fw_key_beep             FW_FN(HB_ADDR_fw_key_beep, int, (void))
/* Arm a push-or-hold: short_fn runs on release, long_fn once held `threshold` UI ticks (4 ms
 * each; tiles use 0x25). notes/ui-menu.md, "Function screens, soft keys and long presses". */
#define fw_push_or_hold_arm     FW_FN(HB_ADDR_fw_push_or_hold_arm, void, (int (*short_fn)(void), \
                                                         int (*long_fn)(void), unsigned threshold, int flag))
/* What the SET tile's action does with screen 0x13: close MENU, then open `screen` on top of
 * the screen MENU was opened from. */
#define fw_menu_open_screen     FW_FN(HB_ADDR_fw_menu_open_screen, int, (unsigned screen))
/* Draw `len` bytes of `s` into a part: `font` 1, `size` in pixels (MENU's title 0xe, FUNCTION's
 * labels 0x11), `colour` a palette index (0xc white, 0x19 grey), `pos` {x, y} relative to the
 * part's origin, `align` 0 left, 1 centre, 2 right. The string is read during the call. */
#define fw_part_text            FW_FN(HB_ADDR_fw_part_text, void, (int layer, unsigned part, const char *s, \
                                                         unsigned len, int font, int size, int colour, \
                                                         const uint16_t *pos, int align, int flag))

/* FUNCTION uses the same draw buffers, but its cursor is at +0x23 and each tile also tests
 * its own state bytes. Comparing only MENU's +2 cursor misses e.g. a physical NB press. */
#define fw_function_screen_draw FW_FN(HB_ADDR_fw_function_screen_draw, void, (void))
#define fw_command_noop         FW_FN(HB_ADDR_fw_command_noop, int, (void))
#define fw_menu_dot_cmd         FW_FN(HB_ADDR_fw_menu_dot_cmd, int, (void))
#define fw_menu_mode            (*(volatile uint8_t *)HB_ADDR_fw_menu_mode)   /* 5 MENU, 6 FUNCTION */
#define fw_ui_change_flags      (*(volatile uint8_t *)HB_ADDR_fw_ui_change_flags)   /* bit 6: rebuild/redraw */
#define fw_function_zone_count (*(volatile uint8_t *)HB_ADDR_fw_function_zone_count)
#define fw_part_clear           FW_FN(HB_ADDR_fw_part_clear, void, (int layer, unsigned part, int colour))
#define fw_part_button          FW_FN(HB_ADDR_fw_part_button, void, (int layer, unsigned part, \
                                                       unsigned middle, unsigned left, unsigned right))
#define fw_part_picture         FW_FN(HB_ADDR_fw_part_picture, void, (int layer, unsigned part, unsigned picture, \
                                                       const uint16_t *offset))
#define fw_part_frame           FW_FN(HB_ADDR_fw_part_frame, void, (int layer, unsigned part, unsigned picture))

/* ---- Popup message dialogs (notes/ui-menu.md, "Popup message dialogs") ------------------
 *
 * A dialog is an *item* (index into fw_dialog_items) whose message byte selects a *message
 * record* (index into fw_message_records) holding the text. The item's type byte fixes the
 * layout: 0 = no buttons (progress), 1 = one button, 2 = two buttons, 8 = timed toast. Each
 * language has 9 string slots: 0-5 are text lines, 6/7 the left/right button labels (a
 * one-button dialog uses 7), 8 is always empty. Unused slots point at "" (never NULL).
 *
 * Only one dialog is up at a time; its live state is fw_dialog_state. A button tap calls the
 * matching callback as `int cb(uint8_t *result)` on the UI thread; returning 2 without
 * touching *result is what the stock no-callback path does (the dialog then closes).
 */
struct fw_dialog_item {                 /* 16 bytes */
    uint8_t  type;
    uint8_t  _1;
    uint16_t timeout[2];
    uint8_t  message;                   /* index into fw_message_records */
    uint8_t  _7;
    void    *hook8;
    void   (*on_activate)(void);
};

struct fw_message_record {              /* 0x4c bytes */
    uint32_t    flags;                  /* 0 plain, 1 caution, 2 error */
    const char *en[9];
    const char *jp[9];                  /* Shift-JIS; ASCII is valid Shift-JIS */
};

#define FW_MSG_TEXT_LINES   6
#define FW_MSG_BUTTON_LEFT  6
#define FW_MSG_BUTTON_RIGHT 7           /* also the only button of a one-button dialog */

typedef int (*fw_dialog_cb)(uint8_t *result);

struct fw_dialog_state {
    uint8_t      active_item;           /* 0 = no dialog */
    uint8_t      button;                /* last button index tapped */
    uint16_t     timeout;
    uint8_t      _4;
    uint8_t      flags;
    uint16_t     _6;
    fw_dialog_cb cb_primary;            /* button 0 (OK / YES) */
    fw_dialog_cb cb_secondary;          /* button 1 (NO / CANCEL) */
};

#define fw_dialog_items     ((volatile struct fw_dialog_item *)HB_ADDR_fw_dialog_items)
#define fw_message_records  ((struct fw_message_record *)HB_ADDR_fw_message_records)
#define fw_dialog_state     ((volatile struct fw_dialog_state *)HB_ADDR_fw_dialog_state)

/* Clears the live dialog (+0, +8, +0xc), as stock callbacks do before returning 3. */
#define fw_ui_dialog_close  FW_FN(HB_ADDR_fw_ui_dialog_close, void, (void))
#define fw_ui_show_message_dialog \
    FW_FN(HB_ADDR_fw_ui_show_message_dialog, void, (int item, fw_dialog_cb primary, fw_dialog_cb secondary, int flag))

/* Stock one-button dialog "The USB SEND/Keying settings were corrected." [OK] -- shown only
 * after a settings load that had to fix those settings. The runtime borrows it for
 * ui_message_box(), swapping the record's text for the duration. */
#define FW_DIALOG_ITEM_OK       HB_VALUE_FW_DIALOG_ITEM_OK
#define FW_DIALOG_RECORD_OK     HB_VALUE_FW_DIALOG_RECORD_OK

/* ---- FreeType 2.4.4, the engine behind the firmware's own text (sdk/api/display.md, "Text in
 * the radio's own fonts") -----------------------------------------------------------------
 *
 * The firmware draws its UI text with a stock FreeType 2.4.4 under a thin "TxtRender_FT2_*" /
 * "TxtRender_VG_*" layer that turns each glyph's outline into an OpenVG path. Each entry point
 * below was identified from that layer's own error strings, which name the call they follow
 * ("ERROR!! FT_New_Memory_Face, %d @ TxtRender_FT2_Create" at 0x2007aca8, and so on), and the
 * three calls FT_Init_FreeType consists of from its body (0x200fd6e8: FT_New_Memory 0x201451b4,
 * FT_New_Library, FT_Add_Default_Modules). The version is what FT_New_Library stores at
 * library+0x0c/0x10/0x14: 2, 4, 4. The default module table (0x203444cc) includes truetype,
 * sfnt and smooth, so FT_LOAD_RENDER gives anti-aliased 8-bit coverage bitmaps. All ARM code.
 *
 * Deliberately absent: FT_Init_FreeType / FT_New_Memory. They allocate from the firmware's own
 * malloc; the SDK builds its library with FT_New_Library and an FT_Memory over hb_malloc
 * instead (runtime/ttf.c says why). */
struct fw_ft_memory {                   /* FT_MemoryRec */
    void  *user;
    void *(*alloc)(struct fw_ft_memory *m, long size);
    void  (*free)(struct fw_ft_memory *m, void *block);
    void *(*realloc)(struct fw_ft_memory *m, long cur_size, long new_size, void *block);
};
struct fw_ft_bitmap {                   /* FT_Bitmap */
    int       rows, width, pitch;
    uint8_t  *buffer;
    int16_t   num_grays;
    uint8_t   pixel_mode;               /* 2 = FT_PIXEL_MODE_GRAY, 1 byte of coverage per pixel */
    uint8_t   palette_mode;
    void     *palette;
};
struct fw_ft_glyph_slot {               /* FT_GlyphSlotRec, the fields we read */
    uint8_t   _0[0x40];
    int32_t   advance_x, advance_y;     /* +0x40, 26.6 */
    uint32_t  format;                   /* +0x48, 'bits' once rendered */
    struct fw_ft_bitmap bitmap;         /* +0x4c */
    int32_t   bitmap_left, bitmap_top;  /* +0x64 */
};
struct fw_ft_size {                     /* FT_SizeRec */
    void     *face;
    uint8_t   _4[8];                    /* generic */
    uint16_t  x_ppem, y_ppem;           /* +0x0c, FT_Size_Metrics from here */
    int32_t   x_scale, y_scale;
    int32_t   ascender, descender, height, max_advance;    /* +0x18, 26.6 pixels */
};
struct fw_ft_face {                     /* FT_FaceRec, the fields we read */
    uint8_t   _0[0x44];
    uint16_t  units_per_em;             /* +0x44 */
    int16_t   ascender, descender, height;
    uint8_t   _4c[8];
    struct fw_ft_glyph_slot *glyph;     /* +0x54: TxtRender reads it here */
    struct fw_ft_size       *size;      /* +0x58 */
};
#define FW_FT_LOAD_NO_HINTING   0x2
#define FW_FT_LOAD_RENDER       0x4
#define FW_FT_LOAD_NO_BITMAP    0x8     /* TxtRender loads with NO_HINTING | NO_BITMAP (0xa) */
#define FW_FT_PIXEL_MODE_GRAY   2

#define fw_FT_New_Library       FW_FN(HB_ADDR_fw_FT_New_Library, int, (struct fw_ft_memory *m, void **alibrary))
#define fw_FT_Add_Default_Modules FW_FN(HB_ADDR_fw_FT_Add_Default_Modules, void, (void *library))
#define fw_FT_Done_Library      FW_FN(HB_ADDR_fw_FT_Done_Library, int, (void *library))
#define fw_FT_New_Memory_Face   FW_FN(HB_ADDR_fw_FT_New_Memory_Face, int, (void *library, const void *base, long size, \
                                                         long face_index, struct fw_ft_face **aface))
#define fw_FT_Done_Face         FW_FN(HB_ADDR_fw_FT_Done_Face, int, (struct fw_ft_face *face))
#define fw_FT_Set_Pixel_Sizes   FW_FN(HB_ADDR_fw_FT_Set_Pixel_Sizes, int, (struct fw_ft_face *face, unsigned w, unsigned h))
#define fw_FT_Get_Char_Index    FW_FN(HB_ADDR_fw_FT_Get_Char_Index, unsigned, (struct fw_ft_face *face, unsigned long code))
#define fw_FT_Load_Glyph        FW_FN(HB_ADDR_fw_FT_Load_Glyph, int, (struct fw_ft_face *face, unsigned glyph_index, \
                                                         int32_t load_flags))

/* The two embedded fonts (container chunks 1 and 2, notes/container-format.md), as the base and
 * size the boot code leaves for TxtRender: its font loader (around 0x200ae284) passes them
 * straight to FT_New_Memory_Face. [0] is chunk 1, "ICOMp_UD_Medium_JP"; [1] chunk 2, Iwata's
 * half-width UD Gothic. Both point into the serial flash's XIP window (0x18210004 and
 * 0x18240004 in 1.42, read live in the emulator), so they're read-only. Read at run time,
 * never copied: the fonts are Iwata's and Icom's, and stay in the radio. */
struct fw_font_blob {
    const uint8_t *base;
    uint32_t       size;
};
#define fw_font_blobs           ((volatile struct fw_font_blob *)HB_ADDR_fw_font_blobs)   /* [2] */

#endif
