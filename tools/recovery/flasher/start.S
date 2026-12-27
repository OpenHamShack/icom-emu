/*
 * Entry, exit and exception plumbing for the flasher stub.
 *
 * The host sets PC = _entry with the CPU in ARM state, SVC mode, IRQ and FIQ masked, and
 * resumes. Every run ends at one of two bkpt instructions:
 *   _done   the command finished; the mailbox has status and result.
 *   _fault  an exception the stub did not expect; the mailbox says which vector.
 * On real silicon under OpenOCD, bkpt halts the core (OpenOCD enables halting debug). QEMU
 * turns a guest bkpt into a prefetch abort instead, so the host also puts a breakpoint on
 * both addresses; the stub's own bkpt is what makes it independent of the host doing so.
 *
 * Nothing here assumes the state the CPU was halted in. The MMU, caches and branch predictor
 * are switched off, exactly as base.dat does before it jumps into the firmware (notes/base-
 * loader.md, step 5), so data the host wrote through the debugger is what executes and what
 * gets programmed. Exceptions are pointed at the stub's own vector table, so a fault reports
 * itself instead of running whatever the flash (perhaps half-erased) has at 0x18000000.
 */
    .syntax unified
    .arm
    .section .vectors, "ax"
    .global _vectors
    .align 5                            /* VBAR needs 32-byte alignment */
_vectors:
    b   _entry                          /* reset: not used, but harmless */
    b   vec_undef
    b   vec_svc
    b   vec_pabort
    b   vec_dabort
    b   vec_unused
    b   vec_irq
    b   vec_fiq

    /* struct flasher_header, at offset 0x20 -- see flasher.h */
    .section .header, "a"
    .global flasher_hdr
flasher_hdr:
    .word 0x4653484F                    /* FLASHER_MAGIC */
    .word 1                             /* FLASHER_VERSION */
    .word _vectors
    .word _entry
    .word _done
    .word _fault
    .word mailbox
    .word __buf_start
    .word __buf_size
    .word __stack_top
    .word __bss_start
    .word __bss_end

    .text
    .global _entry
_entry:
    cpsid   if
    ldr     sp, =__stack_top
    mrc     p15, 0, r0, c1, c0, 0       /* SCTLR */
    bic     r0, r0, #0x1                /* M: MMU */
    bic     r0, r0, #0x4                /* C: data cache */
    bic     r0, r0, #0x800              /* Z: branch prediction */
    bic     r0, r0, #0x1000             /* I: instruction cache */
    bic     r0, r0, #0x2000             /* V: low vectors, so VBAR applies */
    mcr     p15, 0, r0, c1, c0, 0
    mov     r0, #0
    mcr     p15, 0, r0, c7, c5, 0       /* ICIALLU: drop anything fetched before the load */
    mcr     p15, 0, r0, c7, c5, 6       /* BPIALL */
    dsb
    isb
    ldr     r0, =_vectors
    mcr     p15, 0, r0, c12, c0, 0      /* VBAR */
    isb
    bl      flasher_main
    .global _done
_done:
    bkpt    #0
    b       _done

vec_undef:  mov r0, #1
            b   fault_common
vec_svc:    mov r0, #2
            b   fault_common
vec_pabort: mov r0, #3
            b   fault_common
vec_dabort: mov r0, #4
            b   fault_common
vec_unused: mov r0, #5
            b   fault_common
vec_irq:    mov r0, #6
            b   fault_common
vec_fiq:    mov r0, #7
fault_common:
    ldr     r1, =mailbox
    str     r0, [r1, #32]               /* fault_vector */
    str     lr, [r1, #36]               /* fault_lr */
    mrs     r2, spsr
    str     r2, [r1, #40]               /* fault_spsr */
    .global _fault
_fault:
    bkpt    #1
    b       _fault
