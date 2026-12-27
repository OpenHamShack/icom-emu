/* Homebrew loader <-> app ABI (v6).
 *
 * The loader (sdk/loader/, flashed once as part of a modified body.bin) reads APP.BIN from the
 * SD card into HB_APP_REGION, checks its header, and calls header->entry(api) on the UI thread
 * (main_idle_loop's context -- the same thread that renders the screen and processes touches).
 *
 * An app that needs to keep running after entry() returns sets api->idle_hook: the loader then
 * calls it once per main_idle_loop pass until the app clears it again. While idle_hook is set the
 * app counts as resident, and the loader refuses to load another APP.BIN over it.
 *
 * An app that wants the touchscreen and keys to itself sets api->input_grab: the loader then
 * skips the firmware's own touch/key handling (ui_input_poll_tick) while keeping its key
 * shadow in sync, so nothing the app sees reaches the screen underneath. The dials are not
 * grabbed.
 *
 * An app that wants the receiver's audio sets api->audio_hook (v4): the loader calls it with
 * every 36-sample block of DX_REC L -- the demodulated RX audio at 48 kHz, before AF gain
 * (notes/dsp-protocol.md) -- right after the firmware has queued the same block for its own
 * reader. It is called from the 250 us system-tick ISR (ssif0_rx_pump_dx_rec), 1333 times a
 * second: copy the samples and return; no firmware calls, no floating point, no waiting. The
 * loader clears it once the app is gone. hb/audio.h wraps it.
 *
 * An app that wants to transmit calls the loader's tx_* functions (v5). Unlike the hooks above
 * they are the loader's, not the app's: the loader keeps the transmit state and every interlock
 * (arming dialog, duration, watchdog, power cap, abort, exit) in its own memory, and drives the
 * firmware's own voice-memory keyer, so an app can only ask. hb/tx.h wraps them, and
 * sdk/api/tx.md says why each interlock is where it is. All five are called on the UI thread.
 *
 * Apps don't normally touch any of this directly -- sdk/runtime/ builds the header and drives
 * idle_hook for them (see hb/app.h).
 */
#ifndef HB_ABI_H
#define HB_ABI_H

#define HB_ABI_VERSION      6u      /* v6: FUNCTION callbacks; v5: tx_*; v4: audio_hook */
#define HB_APP_MAGIC        0x31304248u     /* "HB01" */

/* The homebrew RAM map (v3). 0x20600000-0x207fffff is ordinary cached, executable RAM that
 * the firmware never uses: its own RAM ends with the mode stacks at 0x205dcf60, and a marker
 * sweep plus a static trace found nothing of it above that (notes/memory-map.md). The loader
 * itself sits at 0x20600000.
 *
 *   0x20610000  HB_APP_REGION   1 MB: the app image (code + data + bss + stack)
 *   0x20710000  HB_FB0          two 480x272 RGB565 framebuffers for sdk/runtime/gfx.c
 *   0x20750000  HB_FB1
 *   0x20790000  HB_HEAP         448 KB: hb_malloc() (sdk/runtime/heap.c)
 *   0x20800000  HB_HEAP_END     (above: execute-never, then firmware page tables and GPU RAM)
 */
#define HB_APP_REGION       0x20610000u
#define HB_APP_REGION_SIZE  0x00100000u     /* 1 MB */
#define HB_FB0              0x20710000u
#define HB_FB1              0x20750000u     /* each 480*272*2 = 0x3fc00 bytes */
#define HB_HEAP             0x20790000u
#define HB_HEAP_END         0x20800000u

/* Firmware build the loader was built for -- the runtime refuses to run against any other,
 * since each app embeds addresses for its selected release. */
#define HB_FW_140           0x0140u
#define HB_FW_141           0x0141u
#define HB_FW_142           0x0142u

#ifndef __ASSEMBLER__
#include <stdint.h>

struct hb_app_header {          /* first 16 bytes of APP.BIN, at HB_APP_REGION */
    uint32_t magic;             /* HB_APP_MAGIC */
    uint32_t abi_version;       /* HB_ABI_VERSION the app was built against */
    uint32_t entry;             /* void entry(struct hb_loader_api *) -- absolute address */
    uint32_t image_end;         /* end of the app's RAM footprint (incl. bss + stack) */
};

/* Optional, right after the header: "give me a tile on the MENU screen" (sdk/docs/
 * ADDING-TO-MENUS.md). hb/app.h's HB_MENU_TILE() emits it. The loader reads the first 32 bytes
 * of every app at boot and gives each one that carries this record a tile on MENU page 2, which
 * starts the app directly. Without it, offset 16 holds _hb_start's first instruction (crt0.S,
 * `ldr r1, =__bss_start`, 0xe59f1xxx), which can never read "HBT1". So no version bump was
 * needed: a v4 loader that predates tiles ignores the record, and this loader ignores its
 * absence. */
#define HB_TILE_MAGIC       0x31544248u     /* "HBT1" */
#define HB_TILE_LABEL_MAX   12              /* bytes, NUL included */

struct hb_app_tile {            /* bytes 16..31 of APP.BIN, if present */
    uint32_t magic;             /* HB_TILE_MAGIC */
    char label[HB_TILE_LABEL_MAX];  /* NUL-terminated; about 7 capitals fit the tile */
};

/* Optional FUNCTION records, after the header and optional MENU record, before entry code.
 * Only the resident app's records are active. The loader copies labels and state into its
 * own draw snapshot; the graphics task never follows app pointers. See api/function-tiles.md. */
#define HB_FUNC_TILE_MAGIC  0x31464248u     /* "HBF1" */
#define HB_FUNC_TILE_MAX    10

struct hb_func_tile {
    uint32_t magic;
    char label[HB_TILE_LABEL_MAX];
    volatile uint8_t *state;    /* zero = OFF, nonzero = ON */
    void (*toggle)(void);       /* required; on release */
    void (*hold)(void);         /* optional; after 200 UI ticks, instead of toggle */
};
_Static_assert(sizeof(struct hb_func_tile) == 28, "FUNCTION record layout changed");

/* Transmit (v5). Field meanings are in hb/tx.h, which apps include instead of this. */
struct hb_tx_request {
    uint32_t max_ms;            /* longest single transmission the app wants, <= HB_TX_MAX_MS */
    uint8_t  max_power_pct;     /* 1..100: a ceiling, applied below the operator's RF POWER */
    uint8_t  mode;              /* HB_TX_MODE_*: the mode the radio must already be in */
    uint8_t  _pad[2];
};

struct hb_tx_status {
    uint8_t  state;             /* HB_TX_IDLE, _ARMING, _STARTING, _ON, _ENDING, _STOPPING */
    uint8_t  armed;             /* the operator said YES for this app session */
    uint8_t  end_reason;        /* HB_TX_END_*: why the last transmission ended */
    uint8_t  refusal;           /* the firmware's own refusal code when it was refused */
    uint32_t sent;              /* samples that went out on air this transmission */
    uint32_t on_ms;             /* time on air this transmission, ms */
    uint32_t underruns;         /* samples of silence substituted because the app was late */
    uint32_t queued;            /* samples waiting in the loader's queue */
    uint8_t  power_pct;         /* RF POWER in force for this transmission, % */
    uint8_t  operator_pct;      /* the operator's RF POWER setting, % */
    uint8_t  _pad[2];
};

struct hb_loader_api {
    uint32_t abi_version;               /* HB_ABI_VERSION */
    uint32_t fw_build;                  /* HB_FW_140 / HB_FW_141 / HB_FW_142 */
    void (*volatile idle_hook)(void);   /* app-owned: called every main_idle_loop pass if set */
    volatile uint32_t input_grab;       /* app-owned: nonzero = firmware ignores touch/keys */
    /* app-owned (v4): called from the tick ISR with each 36-sample 48 kHz RX-audio block */
    void (*volatile audio_hook)(const int16_t *samples, uint32_t n);
    /* loader-owned (v5): transmit, see hb/tx.h for what each does and returns */
    int (*tx_arm)(const struct hb_tx_request *req);
    int (*tx_begin)(const struct hb_tx_request *req);
    int (*tx_write)(const int16_t *samples, uint32_t n);
    void (*tx_end)(int now);
    void (*tx_status)(struct hb_tx_status *out);
    /* v6: loader queues one FUNCTION callback; runtime consumes it on the app coroutine.
     * It may yield, including from a dialog. Callbacks are serialized, never reentrant. */
    void (*volatile func_tile_callback)(void);
};

typedef void (*hb_app_entry_fn)(struct hb_loader_api *api);
#endif

#endif
