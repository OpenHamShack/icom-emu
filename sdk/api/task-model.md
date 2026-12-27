# Task model: creating a task for an app to run in

Scope: what's confirmed about how a task gets created and runs, once it exists. **Excludes** how a new
app's own descriptor would get placed somewhere the scheduler reads it — that's `roadmap.md`'s Phase 2
(injection point), out of scope here per `sdk/README.md`.

Addresses first verified against the live Ghidra project (`body.bin`) 2026-08-30; the RTX identifications below were read from v1.42's disassembly on 22 Nov 2026.

## The kernel is Keil CMSIS-RTOS RTX

Earlier versions of this file described FreeRTOS. The kernel is Keil's CMSIS-RTOS RTX (v4, Cortex-A
port): `notes/kernel-rtos.md`'s "RTOS identity, corrected 22 Nov 2026" section has the evidence (the SVC
handler's `__svc_indirect(0)` convention and `{run, new}` task pair, and the "This product includes RTOS
'RTX' software" notice in Icom's own manuals). Everything below is in RTX terms; addresses are v1.42.

## ✅ Task activation: `itron_act_tsk` is `osThreadCreate`

**`itron_act_tsk`** (`0x20187044`) is the trampoline every known boot-time task goes through, and its code
is RTX's `osThreadCreate(const osThreadDef_t *def, void *argument)` line for line: NULL if called from
an exception mode; called directly when privileged and the kernel isn't running yet (`os_running`,
`0x203909d5`); otherwise through `SVC 0` with the target in R12. The target, `svcThreadCreate`
(`0x201888f4`), rejects a priority outside -3..+3 with error `0x80` (`osErrorParameter`), allocates the
stack from the RTX stack pool (`0x20416198`) when `stacksize` is non-zero (error `0x85`, `osErrorNoMemory`,
if that fails), and calls `rt_tsk_create` with `(priority + 4) | stacksize << 8`. The 16-byte descriptor
is CMSIS-RTOS's `osThreadDef_t`:

```
typedef struct os_thread_def {
    void    (*pthread)(void const *argument);  // +0x00 entry point
    int16_t  tpriority;                         // +0x04 osPriority, -3 (Idle) .. +3 (Realtime)
                                                //       (read with ldrsh; the other half is padding)
    uint32_t instances;                         // +0x08 max instances (was "flags", not decoded)
    uint32_t stacksize;                         // +0x0c bytes; 0 = RTX's default task stack
} osThreadDef_t;
```

11 real call sites are catalogued in [`notes/kernel-rtos.md`](../../notes/kernel-rtos.md)'s "Living
reference: full boot-time task catalog" — every one of them is a live, worked example of a real descriptor.
A few, for concrete shape reference:

| Task | Descriptor addr | Priority | Stack |
|---|---|---|---|
| `voice_recording_file_task` | `0x20016800` | 1 (`osPriorityAboveNormal`) | `0x2000` |
| `sd_menu_dispatch_task` | `0x2002784c` | 0 (`osPriorityNormal`) | `0x1800` |
| `spectrum_scope_fft_task` | `0x201988ec` | -2 (`osPriorityLow`) | `0x400` |
| `sdcard_file_rpc_dispatch_task` | `0x201988ac` | 1 (highest in catalog) | `0x1800` |

**Higher numbers are more urgent**, as in all of CMSIS-RTOS: `svcThreadCreate` maps -3..+3 to RTX's
internal 1..7, and RTX runs the highest ready priority. (This file used to say the opposite, inferred
from the catalog before the API was identified.)

## 🔎 Open: privilege and the CONTEXTIDR write

What is known, statically, from v1.42:
- **Tasks are created privileged.** RTX's `rt_init_stack` (`0x2018772c`; the store of the stack
  magic word is at `0x2018779c`) gives a new task CPSR `0x1f` (System mode) when bit 0 of the RTX
  config byte at `0x20336038` is set, and `0x10` (User mode) otherwise. The image has it set (`01`). So
  the "unprivileged user-mode tasks" this file and `app-requirements.md` used to describe are not what
  the image asks for; a live read of a task's CPSR would confirm it.
- **The SVC handler's task switch writes `task_id << 8` to CONTEXTIDR** (CP15 c13, from TCB byte 3, at
  `0x2000584c`). Earlier notes read this as per-task ASID/MMU isolation. Whether anything depends on it
  (non-global TLB entries, per-task translation tables) is not known; it may be no more than a tag for
  the debugger or trace.

**Not yet confirmed**: whether a task created through the ordinary `osThreadCreate` path just has working
access to the shared subsystems (SCIF drivers, the graphics stack, the SD filesystem). Given the two points
above it very probably does, since every catalogued task reaches them through ordinary calls.

## ✅ Task-local timing

The RTX tick is OSTM0 at 1 kHz (`g_rtos_tick_count`, `0x20390a78`, `notes/kernel-rtos.md`), so
`osDelay(n)` and RTX's own `os_dly_wait` count milliseconds. The RTX wait/delay entry points in this image
have not been individually named yet; until they are, an app that only needs a periodic loop can read the
tick count (the SDK's `hb_millis()` does) instead of calling the kernel. For finer timing, `hb_clock32()`
combines that count with OSTM0's down-count (`api/clock.md`).

## ✅ Stack overflow checking is off in this build

RTX writes a magic word (`0xE25A2EA5`) at the bottom of every task stack when it creates the task
(`0x2018779c`), and its Cortex-A HAL calls `rt_stk_check` from the SVC task switch after saving the
outgoing task (`bl 0x200b9400` at `0x20005828`). In v1.42 `0x200b9400` is a bare `bx lr`: RTX's
configurable check (`OS_STKCHECK`) is compiled out. Nothing checks a task's stack pointer or the magic
word at a switch, so a coroutine stack outside the RTX-allocated one (the loader's) trips nothing.

## ✅ Where the kernel keeps its tasks (read from v1.42, 23 Nov 2026, for `sdk/examples/probe/`)

- **`os_tsk` = `{run, new}` at `0x20390a70`**: the SVC handler loads it at `0x20005750` (literal
  `0x20005954`) and switches only when the two differ. `run` is the running task's TCB. The tick
  counter (`0x20390a78`) follows it.
- **`os_active_TCB[]` at `0x204201a4`**, indexed by task id - 1: `rt_tsk_create` (`0x20188174`)
  stores each new TCB there. Its length, `os_maxtaskrun`, is the u16 at `0x2033602c` (11);
  `rt_get_TID` (`0x2018763c`) scans up to it. The idle task's TCB is not in the array; it has
  task id 255 and priority 0 (every created task gets 1..7).
- **TCB fields** (`rt_init_stack`, `rt_tsk_create`): `+2` priority, `+3` task id, `+0x26` u16
  stack size in bytes (0 = the default, `(u16 at 0x20336030 >> 2) & 0x3fff` words = 800 bytes),
  `+0x28` saved stack pointer, `+0x2c` stack base (lowest address, holding the magic word),
  `+0x30` the task's entry.
- **No stack fill.** `rt_init_stack` writes the initial frame and the magic word and nothing else,
  so a high-water mark has to assume the stack memory started zeroed (the pool's does, after boot).
- Seen in the emulator: 11 tasks, ids 1-11; the UI task (`main_idle_loop`) is id 2, priority 7.

## Naming caveat

`itron_act_tsk` and its sibling wrappers are named after an early, since-retracted ITRON hypothesis, and
were later described as FreeRTOS trampolines. They are RTX's CMSIS-RTOS API functions (`osThreadCreate`
here), each of which runs its `svc*` body directly or through `SVC 0`. The old names are kept until the
wrappers are renamed together (`notes/kernel-rtos.md`'s open questions #1/#5).
