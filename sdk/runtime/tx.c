/* Transmit (hb/tx.h): thin waits around the loader's tx_* functions. The loader holds the
 * state and every interlock; all the runtime adds is blocking the app's coroutine, never the
 * radio, while the loader and the firmware do their part. */
#include "hb/firmware.h"
#include "hb/tx.h"
#include "runtime_internal.h"

static bool screen_free(void *arg)
{
    (void)arg;
    return fw_dialog_state->active_item == 0;
}

static bool state_is_not(void *arg)
{
    hb_tx_status_t s;
    hb__runtime_api()->tx_status(&s);
    return s.state != (uint8_t)(uintptr_t)arg;
}

static bool idle(void *arg)
{
    (void)arg;
    hb_tx_status_t s;
    hb__runtime_api()->tx_status(&s);
    return s.state == HB_TX_IDLE;
}

int hb_tx_arm(const hb_tx_params *p)
{
    struct hb_loader_api *api = hb__runtime_api();
    hb_wait_until(screen_free, 0);      /* don't knock a firmware popup off the screen */
    int r = api->tx_arm(p);
    if (r <= 0)
        return r;
    hb_wait_until(state_is_not, (void *)(uintptr_t)HB_TX_ARMING);
    hb_tx_status_t s;
    api->tx_status(&s);
    return s.armed ? HB_TX_OK : HB_TX_ERR_DECLINED;
}

int hb_tx_begin(const hb_tx_params *p)
{
    struct hb_loader_api *api = hb__runtime_api();
    int r = api->tx_begin(p);
    if (r <= 0)
        return r;
    hb_wait_until(state_is_not, (void *)(uintptr_t)HB_TX_STARTING);
    hb_tx_status_t s;
    api->tx_status(&s);
    if (s.state == HB_TX_ON)
        return HB_TX_OK;
    hb_wait_until(idle, 0);             /* refused: let the firmware put everything back */
    return HB_TX_ERR_REFUSED;
}

int hb_tx_write(const int16_t *samples, size_t n)
{
    return hb__runtime_api()->tx_write(samples, (uint32_t)n);
}

void hb_tx_end(void)
{
    hb__runtime_api()->tx_end(0);
    hb_wait_until(idle, 0);
}

void hb_tx_abort(void)
{
    hb__runtime_api()->tx_end(1);
    hb_wait_until(idle, 0);
}

void hb_tx_status(hb_tx_status_t *s)
{
    hb__runtime_api()->tx_status(s);
}
