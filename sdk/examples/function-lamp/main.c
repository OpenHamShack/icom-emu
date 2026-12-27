/* A resident FUNCTION toggle. No overlay or input grab: the stock UI stays usable. */
#include "hb/app.h"
#include "hb/input.h"

static volatile uint8_t g_lamp;
static volatile uint32_t g_toggle_calls, g_hold_calls;

static void toggle_lamp(void)
{
    g_toggle_calls++;
    g_lamp = !g_lamp;
}

static void hold_lamp(void)
{
    g_hold_calls++;
    g_lamp = 0;
    ui_message_box("Lamp reset.\nTap LAMP to switch it on.\nCLEAR stops the app.");
}

HB_MENU_TILE("LAMP");
HB_FUNC_TILE("LAMP", &g_lamp, toggle_lamp, hold_lamp);

static bool exiting(void *arg)
{
    (void)arg;
    return hb_key_down(HB_KEY_CLEAR);
}

int main(void)
{
    hb_wait_until(exiting, 0);
    return 0;
}
