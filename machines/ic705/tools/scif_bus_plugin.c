/* Observe SCIF0/1/5, port mux writes, BSC and CS1/CS2 without changing the guest.
 * Build against the pinned QEMU's include/plugins/qemu-plugin.h:
 *   cc -shared -fPIC $(pkg-config --cflags glib-2.0) -I qemu/qemu-src/include/plugins \
 *      machines/ic705/tools/scif_bus_plugin.c -o private/out/scif-bus/trace.so
 * Add -plugin private/out/scif-bus/trace.so -d unimp,guest_errors to probe_boot.py.
 * Keep the resulting logs private. CPU accesses are observed here; QEMU's unimp
 * log additionally covers DMA accesses to its empty external-CS regions.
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
    struct qemu_plugin_hwaddr *hw = qemu_plugin_get_hwaddr(info, address);
    uint64_t a = hw ? qemu_plugin_hwaddr_phys_addr(hw) : address;
    bool write = qemu_plugin_mem_is_store(info);
    const char *kind = NULL;

    if (a >= 0x04000000 && a < 0x0c000000) {
        kind = "CS";
    } else if (a >= 0x3fffc000 && a < 0x3fffc100) {
        kind = "BSC";
    } else if ((a >= 0xe8007000 && a < 0xe800702c) ||
               (a >= 0xe8007800 && a < 0xe800782c) ||
               (a >= 0xe8009800 && a < 0xe800982c)) {
        kind = "SCIF";
    } else if (write && ((a >= 0xfcfe3300 && a < 0xfcfe3b00) ||
                         (a >= 0xfcfe7000 && a < 0xfcfe7300))) {
        kind = "PORT";
    }
    if (kind) {
        qemu_plugin_mem_value v = qemu_plugin_mem_get_value(info);
        unsigned int size = 1u << qemu_plugin_mem_size_shift(info);
        uint64_t mask = size >= 8 ? UINT64_MAX : (UINT64_C(1) << (8 * size)) - 1;

        fprintf(stderr, "BUS %s pc=%08" PRIx64 " %c addr=%08" PRIx64
                " size=%u value=%08" PRIx64 "\n", kind,
                (uint64_t)(uintptr_t)opaque, write ? 'W' : 'R', a,
                size, v.data.u64 & mask);
    }
}

static void translate(struct qemu_plugin_tb *tb, void *opaque)
{
    for (size_t i = 0; i < qemu_plugin_tb_n_insns(tb); i++) {
        struct qemu_plugin_insn *insn = qemu_plugin_tb_get_insn(tb, i);

        qemu_plugin_register_vcpu_mem_cb(insn, memory, QEMU_PLUGIN_CB_NO_REGS,
                                        QEMU_PLUGIN_MEM_RW,
                                        (void *)(uintptr_t)qemu_plugin_insn_vaddr(insn));
    }
}

QEMU_PLUGIN_EXPORT int qemu_plugin_install(qemu_plugin_id_t id,
                                         const qemu_info_t *info,
                                         int argc, char **argv)
{
    qemu_plugin_register_vcpu_tb_trans_cb(id, translate, NULL);
    return 0;
}
