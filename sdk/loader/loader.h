/* What the loader's files share. Not part of the app ABI. */
#ifndef HB_LOADER_H
#define HB_LOADER_H

#include <stdbool.h>
#include <stdint.h>

#include "hb/abi.h"

extern struct hb_loader_api g_api;

/* tx.c: the transmit engine (sdk/api/tx.md). */
void tx_session_start(const char *app_name);    /* an app is about to run: disarmed */
void tx_session_end(void);                      /* the app is gone: stop, disarm */
void tx_idle_tick(void);                        /* every main_idle_loop pass */
void tx_input_tick(void);                       /* every pass, before the input poll */
void hb_txr_hook(const void *entry);            /* patched into voice_play_to_dsp_tick */
uint32_t hb_rf_power_hook(void);                /* patched into the POCV computation */
int tx_arm(const struct hb_tx_request *req);
int tx_begin(const struct hb_tx_request *req);
int tx_write(const int16_t *samples, uint32_t n);
void tx_end(int now);
void tx_status(struct hb_tx_status *out);

/* fault.S: run app code so that a fault in it comes back here instead of stopping the radio.
 * Returns 0 when fn returned, 1 when it faulted (g_fault says how). */
int hb_guard_call(void (*fn)(void *), void *arg);
struct hb_fault {
    uint32_t count;
    uint32_t kind;              /* 1 data abort, 2 prefetch abort */
    uint32_t pc;                /* the faulting instruction */
    uint32_t addr;              /* DFAR / IFAR */
    uint32_t status;            /* DFSR / IFSR */
};
extern volatile struct hb_fault g_fault;

/* Borrowing the stock one-button dialog (also ui_dialog.c's). */
void loader_message(const char *const *lines, int n);

#endif
