/* Homebrew app API.
 *
 * An app is a plain C program: write `int main(void)`, build it with sdk/tools/build_app.py,
 * drop the resulting NAME.BIN in C:\homebrew\ on the SD card, and start it from
 * MENU > SET > SD Card > Homebrew Apps. It may be up to 1 MB including bss and stack, and
 * hb/heap.h gives it another 448 KB of dynamic memory.
 *
 * main() runs on the radio's UI thread, but on its own stack (a coroutine), so calls that
 * wait -- ui_message_box(), hb_wait_until() -- really do block *your* code while the radio keeps
 * running: the runtime hands control back to the firmware and resumes you once per UI loop pass
 * until whatever you're waiting for has happened. Never busy-wait in a loop instead: nothing on
 * screen updates until you yield.
 */
#ifndef HB_APP_H
#define HB_APP_H

#include <stdbool.h>
#include <stdint.h>

#include "hb/abi.h"

int main(void);

/* Give the firmware one UI loop pass, then continue. */
void hb_yield(void);

/* Yield until done(arg) returns true (checked once per UI loop pass). */
void hb_wait_until(bool (*done)(void *arg), void *arg);

/* Show a popup with `text` and an OK button; returns once it has been dismissed. `text` may
 * hold up to 6 lines separated by '\n'. Returns true if OK was tapped, false if the dialog went
 * away some other way (e.g. the firmware replaced it with one of its own). */
bool ui_message_box(const char *text);

/* Give this app its own tile on MENU page 2, labelled `label` (at most 11 characters; about 7
 * capitals fit). Use it once, at file scope:
 *
 *     HB_MENU_TILE("MINES");
 *
 * The loader finds the tiles when the radio starts and again whenever the app picker opens,
 * and shows up to seven, in file-name order, after the APPS tile. A tap starts the app as the
 * picker would. See sdk/docs/ADDING-TO-MENUS.md. */
#define HB_MENU_TILE(label)                                                             \
    _Static_assert(sizeof(label) <= HB_TILE_LABEL_MAX, "HB_MENU_TILE label too long"); \
    __attribute__((section(".hb_header.tile"), used))                                 \
    static const struct hb_app_tile hb_menu_tile_ = { HB_TILE_MAGIC, label }

/* Add a toggle on FUNCTION page 2 while this app is resident (at most ten). `state` is a
 * pointer to a static volatile uint8_t: zero displays OFF, anything else ON. Both callbacks
 * run on the UI thread, on the app coroutine; they may yield or show a dialog. `hold` may be
 * NULL (a hold then does nothing). See sdk/api/function-tiles.md for lifetime and ordering. */
#define HB_FUNC_TILE_JOIN_(a, b) a##b
#define HB_FUNC_TILE_JOIN(a, b) HB_FUNC_TILE_JOIN_(a, b)
#define HB_FUNC_TILE_STR_(n) #n
#define HB_FUNC_TILE_STR(n) HB_FUNC_TILE_STR_(n)
#define HB_FUNC_TILE_(n, label, state, toggle, hold)                                      \
    _Static_assert(sizeof(label) <= HB_TILE_LABEL_MAX, "HB_FUNC_TILE label too long");    \
    __attribute__((section(".hb_header.func." HB_FUNC_TILE_STR(n)), used, aligned(4)))  \
    static const struct hb_func_tile HB_FUNC_TILE_JOIN(hb_func_tile_, n) = {             \
        HB_FUNC_TILE_MAGIC, label, state, toggle, hold                                  \
    }
#define HB_FUNC_TILE(label, state, toggle, hold)                                         \
    HB_FUNC_TILE_(__COUNTER__, label, state, toggle, hold)

#endif
