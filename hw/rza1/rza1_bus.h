/*
 * The bus a bus-mastering RZ/A1H model reads and writes guest memory through.
 *
 * Why not just address_space_memory: a radio may carry two RZ/A1-class CPUs (the IC-7610's
 * main and display CPUs, 2026-11-21), each with its own address map at the same physical
 * addresses, so a model that masters the bus (DMAC, OpenVG, VDC5 scan-out, the SPIBSC flash
 * window) must use its own SoC's memory. The SoC sets each such model's "memory" link to its
 * container; a model with the link unset falls back to system memory.
 */
#ifndef HW_RZA1_BUS_H
#define HW_RZA1_BUS_H

#include "system/address-spaces.h"
#include "system/memory.h"

static inline AddressSpace *rza1h_bus_as(MemoryRegion *mr, AddressSpace *own,
                                         const char *name)
{
    if (!mr) {
        return &address_space_memory;
    }
    address_space_init(own, mr, name);
    return own;
}

#endif
