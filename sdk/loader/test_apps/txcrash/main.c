/* A deliberately faulting app, for the loader's crash interlock (sdk/api/tx.md, "Abort"):
 * it arms, transmits a tone, and a second into the transmission reads unmapped memory.
 * The loader must end the app, unkey the radio and keep the radio running. Never useful
 * on a real radio; it exists for sdk/examples/tx-tone/test_emu.py.
 */
#include "hb/app.h"
#include "hb/input.h"
#include "hb/tx.h"

int g_stage;                            /* for the test: 1 armed, 2 on air, 3 about to fault */

int main(void)
{
    static const hb_tx_params p = { .max_ms = 5000, .max_power_pct = 10, .mode = HB_TX_MODE_USB };
    static int16_t buf[96];
    for (int i = 0; i < 96; i++)
        buf[i] = (int16_t)((i / 8) % 2 ? 12000 : -12000);       /* 500 Hz square-ish */
    if (hb_tx_arm(&p) != HB_TX_OK)
        return 0;
    g_stage = 1;
    if (hb_tx_begin(&p) != HB_TX_OK)
        return 0;
    g_stage = 2;
    uint32_t t0 = hb_millis();
    while (hb_millis() - t0 < 1000) {
        hb_tx_write(buf, 96);
        hb_yield();
    }
    g_stage = 3;
    return (int)*(volatile uint32_t *)0x30000000;   /* unmapped: a data abort */
}
