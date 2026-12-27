/* Ten records, without a MENU record: exercise every wrapped command and record ordering. */
#include "hb/app.h"
#include "hb/input.h"

static volatile uint8_t g_state[10];
static volatile uint32_t g_toggles[10], g_holds[10];
static volatile uint32_t g_callback_context, g_callback_sp;

static void observe(void)
{
    uint32_t context, sp;
    __asm__ volatile("mrc p15, 0, %0, c13, c0, 1\n\tmov %1, sp"
                     : "=r"(context), "=r"(sp));
    g_callback_context = context;
    g_callback_sp = sp;
}

#define TILE(n) \
    static void toggle_##n(void) { observe(); g_toggles[n]++; g_state[n] = !g_state[n]; } \
    static void hold_##n(void) { observe(); g_holds[n]++; g_state[n] = 0; } \
    HB_FUNC_TILE("T" #n, &g_state[n], toggle_##n, hold_##n)

TILE(0);
TILE(1);
TILE(2);
TILE(3);
TILE(4);
TILE(5);
TILE(6);
TILE(7);
TILE(8);
TILE(9);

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
