/* A resident app with neither optional record. FUNCTION must stay entirely stock. */
#include "hb/app.h"
#include "hb/input.h"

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
