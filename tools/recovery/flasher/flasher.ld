/*
 * Memory map of the flasher stub in the RZ/A1H's on-chip RAM (0x20000000-0x209FFFFF).
 *
 * 0x20020000 is the first address past the 128 KiB data-retention RAM (0x20000000-
 * 0x2001FFFF). That RAM is write-protected out of reset until SYSCR3 enables it (base.dat's
 * reset path writes SYSCR3 = 0x0F before using it), so a stub put there after a cold reset
 * halt would silently fail to load. The large-capacity RAM from 0x20020000 is writable from
 * reset. Nothing the stub needs survives a reset or matters to the firmware: the host always
 * reset-halts first and the firmware decompresses itself to 0x20005000 afresh on the next boot.
 *
 *   0x20020000  code, data, bss (at most 16 KiB; the build fails otherwise)
 *   0x20028000  top of the stack (16 KiB below it)
 *   0x20030000  64 KiB data buffer: one erase block per round trip
 */
ENTRY(_entry)

MEMORY
{
    STUB  (rwx) : ORIGIN = 0x20020000, LENGTH = 16K
    STACK (rw)  : ORIGIN = 0x20024000, LENGTH = 16K
    BUF   (rw)  : ORIGIN = 0x20030000, LENGTH = 64K
}

SECTIONS
{
    .vectors : { KEEP(*(.vectors)) } > STUB
    .header  : { KEEP(*(.header)) } > STUB
    .text    : { *(.text*) *(.rodata*) } > STUB
    .data    : { *(.data*) . = ALIGN(4); } > STUB
    .bss (NOLOAD) : {
        __bss_start = .;
        *(.bss* COMMON)
        . = ALIGN(4);
        __bss_end = .;
    } > STUB
    __stack_top = ORIGIN(STACK) + LENGTH(STACK);
    __buf_start = ORIGIN(BUF);
    __buf_end = ORIGIN(BUF) + LENGTH(BUF);
    __buf_size = LENGTH(BUF);
    /DISCARD/ : { *(.ARM.exidx*) *(.ARM.attributes) *(.comment) }
}

ASSERT(ADDR(.header) == ORIGIN(STUB) + 0x20, "the header must sit right after the vectors")
