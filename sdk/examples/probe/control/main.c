/* The read-only test's control app (test_emu.py): does nothing but hold the screen until EXIT.
 *
 * Starting any app from the picker makes the firmware record the tapped row in EEPROM region 2
 * (a 4-byte list entry at EEPROM 0x1f58), before the app's first instruction runs. Launched
 * the same way as the probe, this shows which EEPROM changes a launch causes by itself, so the
 * test can tell them from anything the probe does.
 */
#include "hb/app.h"
#include "hb/gfx.h"
#include "hb/input.h"

volatile unsigned g_ctrl_running;       /* for the test, via nm */

int main(void)
{
    hb_gfx_open();                      /* grab input, as the probe does, so EXIT stays ours */
    hb_canvas *c = hb_gfx_canvas();
    hb_clear(c, HB_RGB(40, 40, 40));
    hb_text(c, 20, 120, "CONTROL - EXIT TO QUIT", 2, HB_WHITE);
    hb_gfx_present();
    g_ctrl_running = 1;
    while (!hb_key_down(HB_KEY_EXIT))
        hb_yield();
    while (hb_key_down(HB_KEY_EXIT))
        hb_yield();
    return 0;
}
