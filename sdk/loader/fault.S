/* Catching an app's crash (ABI v5), so that it doesn't take the radio with it.
 *
 * Stock, a data or prefetch abort ends in the firmware's handler spinning in abort mode with
 * IRQs masked (FW_STOCK_DABT/PABT, notes in hb/firmware.h): the whole radio stops where it
 * is, and if it was transmitting it stays keyed. build.py points those two vectors here.
 *
 * All app code runs on the UI task, inside hb_guard_call: the loader calls the app's entry and
 * its idle hook (which is where the runtime switches into main()) through it. hb_guard_call
 * saves the loader's own frame. If an abort arrives while that call is active, from the
 * UI task's mode (SYS) with that task's stack inside the app's region (the coroutine's stack,
 * so it was the app running, or a firmware function the app called), the handler returns
 * not to the faulting instruction but to hb_guard_resume, in that same mode, which unwinds to
 * the saved frame and makes hb_guard_call return 1. The loader then tears the app down and
 * stops any transmission (loader.c, app_crashed). Anything else -- a fault in another task, in
 * an interrupt (an app's audio_hook included), or outside an app -- goes to the stock handler
 * exactly as before.
 *
 * Undefined instructions are not caught: the firmware's undefined handler is also its lazy
 * VFP switch and returns for those, and telling the cases apart is the firmware's business.
 */
    .syntax unified
    .arm
    .text

    .global hb_guard_call
    .global hb_dabt_entry
    .global hb_pabt_entry

/* int hb_guard_call(void (*fn)(void *), void *arg) */
hb_guard_call:
    push    {r4-r12, lr}                /* ten words: the stack stays 8-byte aligned */
    ldr     r2, =g_guard
    str     sp, [r2]                    /* g_guard.sp */
    mov     r3, #1
    str     r3, [r2, #4]                /* g_guard.active */
    mov     r3, r0
    mov     r0, r1
    blx     r3
    ldr     r2, =g_guard
    mov     r3, #0
    str     r3, [r2, #4]
    mov     r0, #0
    pop     {r4-r12, pc}

/* Entered from the abort handler, in the interrupted mode, with its IRQ mask as it was. */
hb_guard_resume:
    ldr     r2, =g_guard
    ldr     sp, [r2]
    mov     r3, #0
    str     r3, [r2, #4]
    mov     r0, #1
    pop     {r4-r12, pc}

/* Both aborts run in abort mode (0x17). r3 = kind, r2 = the faulting instruction. */
.macro abort_entry kind, back, stock
    push    {r0-r3, r12, lr}
    mov     r3, #\kind
    sub     r2, lr, #\back
    mrs     r0, spsr
    cps     #0x1f                       /* SYS shares USR's sp: the interrupted task's */
    mov     r1, sp
    cps     #0x17
    and     r12, sp, #4                 /* align for the C call, as the stock handlers do */
    sub     sp, sp, r12
    push    {r12, lr}
    bl      hb_fault_recoverable        /* (spsr, task sp, pc, kind) */
    pop     {r12, lr}
    add     sp, sp, r12
    cmp     r0, #0
    pop     {r0-r3, r12, lr}
    bne     1f
    ldr     pc, =\stock                 /* not ours: the stock handler, registers untouched */
1:  mrs     r0, spsr
    bic     r0, r0, #0x20               /* return in ARM state... */
    ldr     r1, =0x0600fc00
    bic     r0, r0, r1                  /* ...with no IT block */
    msr     spsr_cxsf, r0
    ldr     lr, =hb_guard_resume
    movs    pc, lr
.endm

hb_dabt_entry:
    abort_entry 1, 8, HB_ADDR_FW_STOCK_DABT
hb_pabt_entry:
    abort_entry 2, 4, HB_ADDR_FW_STOCK_PABT

    .ltorg
