/* The first homebrew GUI app: a "Hello, world!" popup with an OK button. */
#include "hb/app.h"

/* A tile of its own on MENU page 2, next to APPS (sdk/docs/ADDING-TO-MENUS.md). */
HB_MENU_TILE("HELLO");

int main(void)
{
    ui_message_box("Hello, world!");
    return 0;
}
