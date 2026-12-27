/*
 * IC-705 controls for the shared front-panel control socket (ic705_fpctl.c).
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#ifndef IC705_FPCTL_H
#define IC705_FPCTL_H

#include "chardev/char.h"

void ic705_fpctl_attach(Object *machine, Chardev *chr);

#endif
