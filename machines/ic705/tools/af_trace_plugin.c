/* Observe the stock 705E140 AF command builder without altering guest state.
 * Build with the pinned QEMU's plugin header (see af_gain_trace.py).
 * SPDX-License-Identifier: GPL-2.0-or-later
 */
#include <inttypes.h>
#include <stdio.h>
#include <glib.h>
#include "qemu-plugin.h"

QEMU_PLUGIN_EXPORT int qemu_plugin_version = QEMU_PLUGIN_VERSION;

static void memory(unsigned int cpu, qemu_plugin_meminfo_t info,
                   uint64_t address, void *opaque)
{
    qemu_plugin_mem_value value = qemu_plugin_mem_get_value(info);

    /* Every access here is at most 32 bits on this ARM command-builder path. */
    fprintf(stderr, "AFMEM pc=%08" PRIx64 " %c addr=%08" PRIx64
            " size=%u value=%08" PRIx64 "\n", (uint64_t)(uintptr_t)opaque,
            qemu_plugin_mem_is_store(info) ? 'W' : 'R', address,
            1u << qemu_plugin_mem_size_shift(info), value.data.u64 &
            ((UINT64_C(1) << (8u << qemu_plugin_mem_size_shift(info))) - 1));
}

static void translate(struct qemu_plugin_tb *tb, void *opaque)
{
    for (size_t i = 0; i < qemu_plugin_tb_n_insns(tb); i++) {
        struct qemu_plugin_insn *insn = qemu_plugin_tb_get_insn(tb, i);
        uint64_t pc = qemu_plugin_insn_vaddr(insn);

        if ((pc >= 0x2011a7b8 && pc <= 0x2011a830) ||
            (pc >= 0x2000e910 && pc <= 0x2000ea30) ||
            (pc >= 0x20060a5c && pc <= 0x20060a80)) {
            qemu_plugin_register_vcpu_mem_cb(insn, memory, QEMU_PLUGIN_CB_NO_REGS,
                                            QEMU_PLUGIN_MEM_RW,
                                            (void *)(uintptr_t)pc);
        }
    }
}

QEMU_PLUGIN_EXPORT int qemu_plugin_install(qemu_plugin_id_t id,
                                         const qemu_info_t *info,
                                         int argc, char **argv)
{
    qemu_plugin_register_vcpu_tb_trans_cb(id, translate, NULL);
    return 0;
}
