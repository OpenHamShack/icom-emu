/*
 * IC-9700: the front unit's CPU at the far end of SCIF4, and the control socket that works
 * its keys, knobs and touch screen ("fpctl").
 *
 * Until 22 Nov this was tools/front_cpu.py on a unix-socket chardev, with the input logic in
 * tools/panel.py. It moved into QEMU because the radios are going into native apps that ship
 * QEMU and no Python: the radio has to boot with nothing outside the process, and the app
 * needs one line protocol for every radio. front_cpu.py stays as the protocol reference;
 * notes/front-panel.md has the register map and how each piece of it was found.
 *
 * The link (9700E150): frames FE <reg> <data...> FD both ways; FD, FE and FF go as FF 0D,
 * FF 0E, FF 0F (main's receive ISR @0x2007b7f8 adds 0xF0 to the byte after FF and drops the
 * frame unless that byte is 0D-0F). A frame from the unit with reg < 0x20 lands in main's
 * live register file at 0x2047a03c + reg. Main opens with FE F0 FD (identify) until answered;
 * the unit acks with FE F0 FD and sends its version in registers 7..12, which main's
 * power-up check (@0x2005c900) wants as "200000" ("2.00-000"). Main then sends F1
 * keepalives and frames of its own (FE 01 01 FD at power-on: the POWER LED, as on the 7300),
 * which are kept in ctl[] for "status" and otherwise not acted on.
 *
 * Bytes to main are paced: main's SCIF4 ISR (@0x2007b684) reads FRDR until FDR says empty
 * and keeps only the last byte, so a byte pushed while the ISR is still in that loop costs
 * the one before it. The pump hands over the next byte only once the last one has been seen
 * taken on two pump ticks in a row, a tick apart, which is what a real line gives (and what
 * hw/rza1/scif.c now does for chardev bytes).
 *
 * The control socket: `-chardev socket,id=fpctl,path=...,server=on,wait=off`, the same id the
 * IC-7300's front panel takes, one command per line, one reply line per command: "ok",
 * "ok <data>", "ok unconfirmed" (done, but the firmware never showed it had taken it), or
 * "err <reason>". The socket, its parser and the cross-radio verbs (key, press, hold, enc,
 * pot, touch, tap, release, power, ptt, list) are the shared hw/parts/fpctl.c, the same code
 * as the IC-705's, so the radios cannot drift apart; this file supplies the 9700's controls
 * and what each verb does here (front_fpctl_ops), plus its own verbs (front_fp_extra).
 * Commands run one at a time, in order: each callback that has to wait calls fpctl_defer()
 * and answers through fpctl_complete() when its steps are done, and fpctl holds later input
 * until then, so a client may pipeline.
 *
 * Why the commands wait, and on what. Every input here was lost on the radio in some way
 * until panel.py learned to wait for the firmware (notes/front-panel.md, "Touch, knobs and
 * lost input"): a key that came and went between two visits of the scanner, a press right
 * after another while main ignores input, a first press after main set its key snapshot to
 * FF, a frame mangled on the way in, a MULTI move swallowed by main's acceleration. Fixed
 * sleeps did not cure it, because the emulator runs at 0.4x real time on the workstation and at some
 * other speed on a Mac; waiting on the firmware's own state does, on any host. So each
 * command is a short list of steps -- write, wait for a RAM condition, sleep -- run by a
 * state machine on a virtual-clock timer. Nothing blocks the main loop; the reply goes out
 * when the last step is done. Waits and timeouts are in guest time, so a paused VM pauses
 * them too.
 *
 * Those RAM conditions are 9700E150's addresses (fw_e150[] below), so they are checked
 * before every command: each address is confirmed by finding it in the literal pool of the
 * main-CPU code that uses it, plus main's "2.00-000" compare string. Both 1.50 builds we
 * have (9700E150.dat, 9700_v14.dat) pass. On any other image, or before main's code is in
 * RAM, or with ram-waits=off, the same steps run on fixed guest-time delays instead (the
 * *_FALLBACK_MS values), which is what front_cpu.py's callers had before panel.py learned
 * to wait.
 *
 * Power: "power 1|0" drives the "pwrk" GPIO out, which the machine wires to its power key
 * (P1_5 and IRQ5, the same as `qom-set /machine pwrk-pressed`). The key is on the front panel
 * on the real radio too, and the native app needs it on the one socket. The
 * careful version panel.py had ("power auto"): hold until main's power state leaves standby,
 * retry if it falls back.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */
#include "qemu/osdep.h"
#include "qemu/bswap.h"
#include "qapi/error.h"
#include "chardev/char.h"
#include "hw/core/irq.h"
#include "hw/core/qdev-properties.h"
#include "hw/core/sysbus.h"
#include "qemu/timer.h"
#include "qom/object.h"

#include "fpctl.h"
#include "rz_a1h.h"
#include "rza1h_debug.h"
#include "rza1_bus.h"
#include "ic9700.h"

OBJECT_DECLARE_SIMPLE_TYPE(IC9700FrontState, IC9700_FRONT)

#define FRONT_REGS       0x20
#define FRONT_KEY_BASE   0x0d
#define FRONT_TOUCH      0x14
#define FRONT_NO_TOUCH   9999
#define FRONT_VER        0x07       /* registers 7..12: the version, "200000" */
#define FRONT_TXQ        1024       /* escaped bytes waiting for main */
#define FRONT_PROTO      1          /* "version" reply; bump when a verb changes meaning */

/* The register file at power-up, as main @0x2007bff4 initialises its own copy: no key down,
 * touch X/Y 9999 (not touching), knob counters 0, AF pots at 01 (minimum) and RF/SQL at 0x80
 * (the RF gain / squelch midpoint). 0x01-0x0c is version text; 7..12 is set at realize. */
static const uint8_t front_idle[FRONT_REGS] = {
    0x00, ' ', ' ', ' ', ' ', ' ', ' ', ' ', ' ', ' ', ' ', ' ', ' ',
    0, 0, 0, 0, 0, 0, 0,
    0x27, 0x0f, 0x27, 0x0f,
    0, 0, 0, 0,
    0x01, 0x80, 0x01, 0x80,
};

/* Named controls: the panel-protocol ids (panel.py's KEYS/ENCODERS/POTS), with the key bit
 * ((reg - 0x0d) * 8 + n) each was matched to in notes/front-panel.md. Bits 34-37, the
 * external keypad's M1-M4, are left out: they do nothing unless its settings are on. */
typedef struct FrontKey {
    const char *name;
    uint8_t bit;
} FrontKey;

static const FrontKey front_keys[] = {
    { "TRANSMIT", 0 }, { "CALL_DR", 1 }, { "VOX_BK_IN", 2 }, { "MENU", 3 },
    { "FUNCTION", 4 }, { "M_SCOPE", 5 }, { "QUICK", 6 }, { "XFC", 7 },
    { "P_AMP_ATT", 8 }, { "NOTCH", 9 }, { "NB", 10 }, { "NR", 11 },
    { "EXIT", 12 }, { "SPEECH_LOCK", 13 }, { "AFC_AUTO_TUNE", 14 }, { "MEMO_PAD", 15 },
    { "SCAN", 16 }, { "TONE", 17 }, { "A_B", 18 }, { "VFO_MEMORY", 19 },
    { "SPLIT", 20 }, { "RIT", 21 }, { "KHZ_M_CH", 22 }, { "PBT", 23 },
    /* SUB_PUSH: lower-left AF/RF knob; hold toggles SUB (Dualwatch) in main firmware.
     * Keep the key as input: a second host-side flag would drift from CI-V 16 59. */
    { "MULTI_PUSH", 26 }, { "MAIN_PUSH", 27 }, { "SUB_PUSH", 28 },
    { "MIC_DOWN", 38 }, { "MIC_UP", 39 },
};
#define FRONT_KEY_TRANSMIT 0
#define KEY_POWER (-2)
#define KEY_PTT   (-3)

/* MAIN DIAL: 16-bit big-endian count at 0x18, 12 counts per detent (one tuning step). Main
 * adds the counts left over from the last step to a move in a byte (@0x200385d4), so one
 * frame carries at most 20 detents (240 counts); a 252-count move tuned nothing.
 * MULTI: 8-bit count at 0x1b, one per detent, one detent per frame, because lists move one
 * row per move whatever its size. */
typedef struct FrontEncoder {
    const char *name;
    uint8_t reg, width, per_detent, max_detents;
} FrontEncoder;

static const FrontEncoder front_encoders[] = {
    { "MAIN_DIAL", 0x18, 2, 12, 20 },
    { "MULTI", 0x1b, 1, 1, 1 },
};
#define FRONT_ENC_MULTI 1

typedef struct FrontPot {
    const char *name;
    uint8_t reg;
} FrontPot;

static const FrontPot front_pots[] = {
    { "AF_MAIN", 0x1c }, { "RF_SQL_MAIN", 0x1d }, { "AF_SUB", 0x1e }, { "RF_SQL_SUB", 0x1f },
};

/* 9700E150's RAM, as the waits read it. "pool" is where main's code holds the address as a
 * literal, which fw_check() reads to confirm the image is one these addresses belong to
 * (0: derived from the entry before, no literal of its own). */
typedef enum FwSym {
    FW_SNAPSHOT,    /* main's snapshot of the front registers, compared by the key and dial
                     * code; set to all-FF at times (@0x2006ca74) */
    FW_LIVE,        /* the registers as main's SCIF4 receive ISR last wrote them */
    FW_TOUCH_FLAGS, /* main's touch handler (@0x200eff50): bit 6 finger down, bit 5 it landed
                     * off any button and is ignored until lifted */
    FW_KNOB_FLAGS,  /* bit 5: MULTI's acceleration window is open (@0x2003b9bc) */
    FW_BUSY_MAIN,   /* byte 0 set: input ignored for ~0.7 s after an accepted press */
    FW_BUSY_SUB,    /* the same for the other band's record, 12 bytes on */
    FW_POWER_STATE, /* 3 in power-off standby; 0 once powering on (bring-up.md gate 5) */
    FW_HOLD_FLAGS,  /* bit 7: a key's long press is pending (@0x2006cbd4) */
    FW_N
} FwSym;

typedef struct FwAddr {
    uint32_t addr, pool;
} FwAddr;

static const FwAddr fw_e150[FW_N] = {
    [FW_SNAPSHOT]    = { 0x2047a01c, 0x200141a0 },
    [FW_LIVE]        = { 0x2047a03c, 0x20006fa8 },
    [FW_TOUCH_FLAGS] = { 0x204af1ae, 0x200efcc0 },
    [FW_KNOB_FLAGS]  = { 0x2041013e, 0x200390f0 },
    [FW_BUSY_MAIN]   = { 0x204169f8, 0x2000bf80 },
    [FW_BUSY_SUB]    = { 0x20416a04, 0 },
    [FW_POWER_STATE] = { 0x2041039a, 0x2000fca4 },
    [FW_HOLD_FLAGS]  = { 0x204103ae, 0x200099a0 },
};
/* Main's front-CPU version compare string (@0x2005c900 compares with it). */
#define FW_VERSION_STR_ADDR 0x2005cab8
#define FW_VERSION_STR      "2.00-000"

/* Timing, in guest milliseconds. Timeouts first: how long a wait on the firmware may take
 * before the command goes on and answers "ok unconfirmed". panel.py's were wall seconds on
 * a host running the guest at ~0.4x, so these are generous. */
#define POLL_NS            (1 * SCALE_MS)   /* a main-loop pass is ~8 ms of guest time */
#define LAND_MS            40       /* a frame not in main's live copy by then is sent again */
#define LAND_TRIES         5
#define QUIET_MS           3000
#define SNAP_MS            1000
#define TOUCH_MS           1000
#define HOLD_ARM_MS        2000
#define HOLD_DONE_MS       4000     /* 125 ticks (1 s) is the usual hold, 0x25 the short one */
#define KNOB_IDLE_MS       3000
#define STANDBY_MS         30000
#define POWERED_MS         3000
#define POWER_SETTLE_MS    1000     /* after the release, before checking it stayed on */
#define POWER_TRIES        5
#define TOUCH_TRIES        3
#define TAP_MS             100
#define PRESS_MS           50       /* ptt's TRANSMIT push: under any hold time by far */
/* press NAME without MS. Shorter than the 705's 300: some 9700 keys have a 0.3 s hold
 * (0x25 ticks, @0x2006cbd4), and the release waits for the scanner to see the press anyway. */
#define DEFAULT_PRESS_MS   100
/* Without the firmware's RAM to watch: fixed delays standing in for each wait. */
#define LAND_FALLBACK_MS     20
#define SNAP_FALLBACK_MS     100    /* the scanner visits each key byte every ~5 passes */
#define TOUCH_FALLBACK_MS    100
#define HOLD_FALLBACK_MS     1500
#define KNOB_FALLBACK_MS     1000   /* MULTI's acceleration window, ~80 ticks */
#define POWERED_FALLBACK_MS  300    /* the firmware wants 90 ms */

typedef enum StepKind {
    ST_WRITE,       /* set registers in the mirror, send them, wait until main has them */
    ST_WAIT,        /* wait for a firmware condition (WaitKind) */
    ST_SLEEP,
    ST_UNSTICK,     /* undo main's all-FF key snapshot for one key byte, if it is set */
    ST_ENC,         /* the next chunk of an encoder turn */
    ST_TOUCH_TRY,
    ST_TOUCH_CHECK,
    ST_PWRK,        /* drive the power key */
    ST_POWER_TRY,
    ST_POWER_CHECK,
    ST_RELEASE_LATER, /* hand the key's release to a press slot (press NAME [MS]) */
} StepKind;

typedef enum WaitKind {
    W_QUIET,        /* main takes input again (both busy bytes clear) */
    W_SNAP_NOT_FF,  /* snapshot[reg] != 0xff */
    W_SNAP_HAS,     /* snapshot[reg] & mask */
    W_SNAP_EQ,      /* snapshot[reg..reg+len) == data */
    W_TOUCH,        /* touch flag bit 6 == flag */
    W_HOLD_ARMED,   /* long press pending */
    W_HOLD_DONE,    /* ... and no longer */
    W_KNOB_IDLE,    /* MULTI's acceleration window closed */
    W_STANDBY,      /* power state == 3 */
    W_POWERED,      /* power state != 3 */
} WaitKind;

typedef enum OnTimeout {
    TO_UNCONFIRMED, /* go on; the reply says "ok unconfirmed" */
    TO_SKIP_NEXT,   /* the same, and skip the following step (it waits on this one) */
    TO_FAIL,        /* stop; reply "err <why>" */
} OnTimeout;

typedef struct Step {
    uint8_t kind, wait, on_timeout;
    uint8_t reg, len, mask, bit;
    bool flag;              /* WRITE: mask is a key bit to set (1) or clear (0); also
                             * TOUCH_TRY/W_TOUCH: finger down; PWRK: level */
    bool bit_mode;          /* WRITE: data from mask/flag at run time, not data[] */
    uint8_t data[4];
    int32_t n;              /* ms for WAIT/SLEEP; detents left for ENC; x/y packed */
    int32_t fallback_ms;    /* WAIT without firmware RAM */
    const char *why;        /* TO_FAIL's reply */
} Step;

/* A timed press ("press NAME [MS]") replies once the key is down, and its release runs on
 * its own, so it is not held up behind whatever command comes next (a 14 s exact MULTI turn
 * would otherwise make any press a long one). */
#define FRONT_NPRESS 8

typedef struct FrontPress {
    struct IC9700FrontState *s;
    QEMUTimer *timer;
    int bit;                        /* -1: free */
    int phase;                      /* 0 down, 1 releasing, 2 checking the release landed */
    int tries;
    int64_t give_up;
} FrontPress;

struct IC9700FrontState {
    SysBusDevice parent_obj;
    DeviceState *scif;              /* "scif": SCIF4 */
    MemoryRegion *memory;           /* "memory": the SoC's bus, for the waits */
    AddressSpace memory_as;
    AddressSpace *as;
    Chardev *fpctl_chr;             /* "fpctl-chardev": the control socket's chardev, or none (the shared fpctl device itself becomes the child "fpctl") */
    DeviceState *fp;                /* the shared fpctl part on it */
    char *version;                  /* "version": what registers 7..12 report */
    bool ram_waits;                 /* "ram-waits": wait on the firmware where it is known */
    uint32_t pace_ns;               /* "pace-ns": pump tick */
    qemu_irq pwrk;                  /* power key, 1 = pressed */

    uint8_t regs[FRONT_REGS];       /* what the unit reports: the mirror of main's live copy */
    uint8_t ctl[FRONT_REGS];        /* main's own frames to the unit (ctl[1] bit 0: POWER LED) */
    uint8_t ver[6];
    uint32_t identifies;

    /* Main -> unit frame being parsed. */
    uint8_t in[FRONT_REGS + 1];
    int in_len;
    bool in_frame, in_esc;

    /* Unit -> main bytes, escaped, and their pump. */
    uint8_t txq[FRONT_TXQ];
    int txq_head, txq_len;
    QEMUTimer *pump;
    bool pump_armed, pushed, seen_empty;

    /* The command in progress. */
    GArray *steps;                  /* of Step */
    guint pos;
    bool active, entered, unconfirmed, fw_ok;
    bool reset_reply;               /* a command cut short by a reset still owes "err reset" */
    int64_t deadline, give_up;      /* current step's next resend or timeout / last chance */
    int attempt;                    /* WRITE: sends so far */
    int last_attempts;              /* the last WRITE's: 1 = landed clean */
    int touch_tries, power_tries;
    bool ptt;                       /* TRANSMIT toggled on by "ptt 1" */
    QEMUTimer *op_timer;
    FrontPress press[FRONT_NPRESS];
};

/* ---- firmware RAM ---- */

static uint8_t fw_byte(IC9700FrontState *s, FwSym sym, int off)
{
    uint8_t v = 0;

    address_space_read(s->as, fw_e150[sym].addr + off, MEMTXATTRS_UNSPECIFIED, &v, 1);
    return v;
}

static bool fw_mem_eq(IC9700FrontState *s, FwSym sym, int off, const uint8_t *want, int n)
{
    uint8_t v[FRONT_REGS];

    address_space_read(s->as, fw_e150[sym].addr + off, MEMTXATTRS_UNSPECIFIED, v, n);
    return !memcmp(v, want, n);
}

/* Is the running image one fw_e150[] describes? Checked per command, not latched: until the
 * loader has copied main into RAM it reads as zeros, and an SD-card update can put another
 * build there before its watchdog reset. A dozen small reads. */
static bool fw_check(IC9700FrontState *s)
{
    uint8_t str[sizeof(FW_VERSION_STR) - 1];

    if (!s->ram_waits) {
        return false;
    }
    address_space_read(s->as, FW_VERSION_STR_ADDR, MEMTXATTRS_UNSPECIFIED, str, sizeof(str));
    if (memcmp(str, FW_VERSION_STR, sizeof(str))) {
        return false;
    }
    for (int i = 0; i < FW_N; i++) {
        uint8_t w[4];

        if (!fw_e150[i].pool) {
            continue;
        }
        address_space_read(s->as, fw_e150[i].pool, MEMTXATTRS_UNSPECIFIED, w, 4);
        if (ldl_le_p(w) != fw_e150[i].addr) {
            return false;
        }
    }
    return true;
}

/* ---- unit -> main ---- */

static void front_pump_arm(IC9700FrontState *s)
{
    if (!s->pump_armed) {
        s->pump_armed = true;
        timer_mod(s->pump, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) + s->pace_ns);
    }
}

/* One tick: hand main the next byte once the last has been taken and seen taken on the
 * tick before too (see the file comment). */
static void front_pump(void *opaque)
{
    IC9700FrontState *s = opaque;

    s->pump_armed = false;
    if (rza1h_scif_rx_pending(s->scif)) {
        s->seen_empty = false;
        front_pump_arm(s);
        return;
    }
    if (s->pushed && !s->seen_empty) {
        s->seen_empty = true;
        front_pump_arm(s);
        return;
    }
    s->pushed = false;
    if (!s->txq_len) {
        return;
    }
    rza1h_scif_rx_push(s->scif, s->txq[s->txq_head]);
    s->txq_head = (s->txq_head + 1) % FRONT_TXQ;
    s->txq_len--;
    s->pushed = true;
    s->seen_empty = false;
    front_pump_arm(s);
}

static void front_send_frame(IC9700FrontState *s, uint8_t type, const uint8_t *data, int len)
{
    uint8_t f[2 * (FRONT_REGS + 1) + 2];
    int n = 0;

    f[n++] = 0xfe;
    for (int i = -1; i < len; i++) {
        uint8_t b = i < 0 ? type : data[i];

        if (b >= 0xfd) {
            f[n++] = 0xff;
            b -= 0xf0;
        }
        f[n++] = b;
    }
    f[n++] = 0xfd;
    if (s->txq_len + n > FRONT_TXQ) {
        rza1h_debug("front", "queue full, frame %02x dropped", type);
        return;
    }
    for (int i = 0; i < n; i++) {
        s->txq[(s->txq_head + s->txq_len++) % FRONT_TXQ] = f[i];
    }
    front_pump_arm(s);
}

/* ---- main -> unit ---- */

static void front_frame_in(IC9700FrontState *s)
{
    uint8_t type;

    if (!s->in_len) {
        return;
    }
    type = s->in[0];
    if (type == 0xf0) {
        /* Ack the identify, then report the version, every time: main repeats it until
         * answered and accepts after two. */
        s->identifies++;
        front_send_frame(s, 0xf0, NULL, 0);
        front_send_frame(s, FRONT_VER, s->ver, sizeof(s->ver));
        if (s->identifies <= 4) {
            rza1h_debug("front", "identify %u answered, version %.6s", s->identifies, s->ver);
        }
    } else if (type < FRONT_REGS) {
        int n = MIN(s->in_len - 1, FRONT_REGS - type);

        memcpy(&s->ctl[type], &s->in[1], n);
        rza1h_debug("front", "main sets unit register %02x+%d, POWER LED %s", type, n,
                    s->ctl[1] & 1 ? "on" : "off");
    }
}

static void front_tx(Object *peer, uint8_t b)
{
    IC9700FrontState *s = IC9700_FRONT(peer);

    if (b == 0xfe) {
        s->in_frame = true;
        s->in_esc = false;
        s->in_len = 0;
    } else if (!s->in_frame) {
        return;
    } else if (b == 0xfd) {
        s->in_frame = false;
        front_frame_in(s);
    } else if (b == 0xff) {
        s->in_esc = true;
    } else if (s->in_len < (int)sizeof(s->in)) {
        /* Main's own escape: notes say byte - 0x10 (bring-up.md gate 11), its receiver
         * wants byte - 0xF0. Take either. */
        if (s->in_esc) {
            b = b < 0x10 ? b + 0xf0 : b + 0x10;
        }
        s->in[s->in_len++] = b;
        s->in_esc = false;
    }
}

/* ---- timed presses ---- */

static void front_press_free(FrontPress *p)
{
    timer_del(p->timer);
    p->bit = -1;
}

/* A press's release, run on its own timer: the same rules as "key NAME 0" -- not before
 * main's snapshot has the press, and sent again until main's live copy has it. */
static void front_press_timer(void *opaque)
{
    FrontPress *p = opaque;
    IC9700FrontState *s = p->s;
    int64_t now = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);
    int reg;
    uint8_t mask;
    bool fw;

    if (p->bit < 0) {
        return;
    }
    reg = FRONT_KEY_BASE + p->bit / 8;
    mask = 1 << (p->bit % 8);
    fw = fw_check(s);
    switch (p->phase) {
    case 0:
        p->phase = 1;
        p->give_up = now + SNAP_MS * SCALE_MS;
        /* fall through */
    case 1:
        if (fw && !(fw_byte(s, FW_SNAPSHOT, reg) & mask) && now < p->give_up) {
            timer_mod(p->timer, now + POLL_NS);
            return;
        }
        s->regs[reg] &= ~mask;
        front_send_frame(s, reg, &s->regs[reg], 1);
        p->phase = 2;
        p->tries = 1;
        timer_mod(p->timer, now + LAND_MS * SCALE_MS);
        return;
    default:
        if (!fw || fw_mem_eq(s, FW_LIVE, reg, &s->regs[reg], 1) || p->tries >= LAND_TRIES) {
            front_press_free(p);
            return;
        }
        if (!s->txq_len) {
            front_send_frame(s, reg, &s->regs[reg], 1);
            p->tries++;
        }
        timer_mod(p->timer, now + LAND_MS * SCALE_MS);
    }
}

static FrontPress *front_press_slot(IC9700FrontState *s, int bit)
{
    FrontPress *free_slot = NULL;

    for (int i = 0; i < FRONT_NPRESS; i++) {
        if (s->press[i].bit == bit) {
            return &s->press[i];
        }
        if (s->press[i].bit < 0 && !free_slot) {
            free_slot = &s->press[i];
        }
    }
    return free_slot;
}

/* A key pressed or released by another command takes over from its timed press. */
static void front_press_cancel(IC9700FrontState *s, int bit)
{
    for (int i = 0; i < FRONT_NPRESS; i++) {
        if (s->press[i].bit == bit) {
            front_press_free(&s->press[i]);
        }
    }
}

/* ---- steps ---- */

static Step step_write(uint8_t reg, const uint8_t *data, int len)
{
    Step st = { .kind = ST_WRITE, .reg = reg, .len = len };

    memcpy(st.data, data, len);
    return st;
}

static Step step_bit(int bit, bool down)
{
    return (Step) { .kind = ST_WRITE, .reg = FRONT_KEY_BASE + bit / 8, .len = 1,
                    .mask = 1 << (bit % 8), .flag = down, .bit_mode = true };
}

static Step step_wait(WaitKind w, int ms, int fallback_ms)
{
    return (Step) { .kind = ST_WAIT, .wait = w, .n = ms, .fallback_ms = fallback_ms };
}

static Step step_sleep(int ms)
{
    return (Step) { .kind = ST_SLEEP, .n = ms };
}

static void steps_add(IC9700FrontState *s, Step st)
{
    g_array_append_val(s->steps, st);
}

/* Insert after the current step; several in order. */
static void steps_next(IC9700FrontState *s, const Step *st, int n)
{
    g_array_insert_vals(s->steps, s->pos + 1, st, n);
}

static bool wait_met(IC9700FrontState *s, const Step *st)
{
    uint8_t v;

    switch (st->wait) {
    case W_QUIET:
        return !fw_byte(s, FW_BUSY_MAIN, 0) && !fw_byte(s, FW_BUSY_SUB, 0);
    case W_SNAP_NOT_FF:
        return fw_byte(s, FW_SNAPSHOT, st->reg) != 0xff;
    case W_SNAP_HAS:
        return fw_byte(s, FW_SNAPSHOT, st->reg) & st->mask;
    case W_SNAP_EQ:
        return fw_mem_eq(s, FW_SNAPSHOT, st->reg, st->data, st->len);
    case W_TOUCH:
        return !!(fw_byte(s, FW_TOUCH_FLAGS, 0) & 0x40) == st->flag;
    case W_HOLD_ARMED:
        return fw_byte(s, FW_HOLD_FLAGS, 0) & 0x80;
    case W_HOLD_DONE:
        return !(fw_byte(s, FW_HOLD_FLAGS, 0) & 0x80);
    case W_KNOB_IDLE:
        return !(fw_byte(s, FW_KNOB_FLAGS, 0) & 0x20);
    case W_STANDBY:
        return fw_byte(s, FW_POWER_STATE, 0) == 3;
    case W_POWERED:
        v = fw_byte(s, FW_POWER_STATE, 0);
        return v != 3;
    }
    return true;
}

#define STEP_DONE  0
#define STEP_FAIL  (-1)

/* Run the current step; entry is true on its first call. Returns STEP_DONE, STEP_FAIL, or
 * the virtual time (ns) to be called again at. Inserts any follow-on steps last, since
 * inserting may move the array (st is not used after). */
static int64_t step_run(IC9700FrontState *s, Step *st, bool entry, int64_t now)
{
    switch (st->kind) {
    case ST_WRITE:
        /* The mirror is the truth, and what is checked and re-sent: a timed press's release
         * (front_press_timer) can change a key byte while this waits. Registers are state,
         * not events, so sending one again is harmless, and it is the cure for a frame main's
         * ISR mangled (front-panel.md). Not while the last copy is still queued, though, or
         * a slow guest gets a queue of duplicates; and never past give_up, so a command sent
         * while main is not reading SCIF4 at all (standby) still gets its reply. */
        if (entry) {
            if (st->bit_mode) {
                uint8_t v = s->regs[st->reg];

                st->data[0] = st->flag ? v | st->mask : v & ~st->mask;
            }
            memcpy(&s->regs[st->reg], st->data, st->len);
            s->attempt = 0;
            s->give_up = now + (int64_t)LAND_TRIES * LAND_MS * SCALE_MS;
            s->deadline = now;
        } else if (!s->fw_ok) {
            if (now < s->deadline) {
                return s->deadline;
            }
            s->last_attempts = 1;
            return STEP_DONE;
        } else if (fw_mem_eq(s, FW_LIVE, st->reg, &s->regs[st->reg], st->len)) {
            s->last_attempts = s->attempt;
            return STEP_DONE;
        } else if (now >= s->give_up) {
            s->unconfirmed = true;
            s->last_attempts = 0;
            rza1h_debug("front", "register %02x never landed", st->reg);
            return STEP_DONE;
        }
        if (now < s->deadline || (s->attempt && s->txq_len)) {
            return now + POLL_NS;
        }
        front_send_frame(s, st->reg, &s->regs[st->reg], st->len);
        s->attempt++;
        if (!s->fw_ok) {
            s->deadline = now + LAND_FALLBACK_MS * SCALE_MS;
            return s->deadline;
        }
        s->deadline = now + LAND_MS * SCALE_MS;
        return now + POLL_NS;

    case ST_WAIT:
        if (entry) {
            s->deadline = now + (int64_t)(s->fw_ok ? st->n : st->fallback_ms) * SCALE_MS;
        }
        if (!s->fw_ok) {
            return now >= s->deadline ? STEP_DONE : s->deadline;
        }
        if (wait_met(s, st)) {
            return STEP_DONE;
        }
        if (now < s->deadline) {
            return now + POLL_NS;
        }
        rza1h_debug("front", "wait %d timed out", st->wait);
        if (st->on_timeout == TO_FAIL) {
            return STEP_FAIL;
        }
        s->unconfirmed = true;
        if (st->on_timeout == TO_SKIP_NEXT && s->pos + 1 < s->steps->len) {
            s->pos++;
        }
        return STEP_DONE;

    case ST_SLEEP:
        if (entry) {
            s->deadline = now + (int64_t)st->n * SCALE_MS;
        }
        return now >= s->deadline ? STEP_DONE : s->deadline;

    case ST_UNSTICK: {
        /* After main sets its key snapshot to FF (@0x2006ca74), the first change it sees in
         * a byte cannot read as a press, so a lone press is lost. Re-send the byte's idle
         * value until the snapshot shows it. */
        Step more[2];

        if (!s->fw_ok || fw_byte(s, FW_SNAPSHOT, st->reg) != 0xff ||
            s->regs[st->reg] == 0xff) {
            return STEP_DONE;
        }
        more[0] = step_write(st->reg, &s->regs[st->reg], 1);
        more[1] = step_wait(W_SNAP_NOT_FF, SNAP_MS, SNAP_FALLBACK_MS);
        more[1].reg = st->reg;
        steps_next(s, more, 2);
        return STEP_DONE;
    }

    case ST_ENC: {
        /* One chunk, then this step again for the rest. Each chunk waits until main's
         * snapshot has it, so the next is a separate move (MULTI @0x2003b9a4, MAIN DIAL
         * @0x200386fc compare live with snapshot once per pass). flag: exact, i.e. wait out
         * MULTI's acceleration first so N detents are N steps on value screens too. */
        const FrontEncoder *e = &front_encoders[st->reg];
        int chunk = MAX(-(int)e->max_detents, MIN((int)e->max_detents, st->n));
        uint32_t v = 0;
        Step more[5];
        int k = 0;

        if (!st->n) {
            return STEP_DONE;
        }
        for (int i = 0; i < e->width; i++) {
            v = v << 8 | s->regs[e->reg + i];
        }
        v += chunk * e->per_detent;
        if (st->reg == FRONT_ENC_MULTI && st->flag) {
            more[k++] = step_wait(W_KNOB_IDLE, KNOB_IDLE_MS, KNOB_FALLBACK_MS);
        }
        more[k++] = step_wait(W_QUIET, QUIET_MS, 0);
        more[k] = (Step) { .kind = ST_WRITE, .reg = e->reg, .len = e->width };
        for (int i = 0; i < e->width; i++) {
            more[k].data[i] = v >> (8 * (e->width - 1 - i));
        }
        k++;
        more[k] = step_wait(W_SNAP_EQ, SNAP_MS, SNAP_FALLBACK_MS);
        more[k].reg = e->reg;
        more[k].len = e->width;
        memcpy(more[k].data, more[k - 1].data, e->width);
        k++;
        more[k] = *st;
        more[k++].n -= chunk;
        steps_next(s, more, k);
        return STEP_DONE;
    }

    case ST_TOUCH_TRY: {
        /* Main reads touch once per main-loop pass and acts on the first pass that finds
         * the finger on a button, so the finger stays down until its touch flag says main
         * has seen it, and up until it has seen that. ST_TOUCH_CHECK handles a frame that
         * arrived mangled and put the finger off any button first. */
        Step more[4];
        uint8_t d[4];
        int k = 0;
        uint16_t x = st->flag ? (uint32_t)st->n >> 16 : FRONT_NO_TOUCH;
        uint16_t y = st->flag ? (uint32_t)st->n & 0xffff : FRONT_NO_TOUCH;

        if (s->touch_tries++ >= TOUCH_TRIES) {
            s->unconfirmed = true;
            return STEP_DONE;
        }
        stw_be_p(d, x);
        stw_be_p(d + 2, y);
        if (st->flag) {
            more[k++] = step_wait(W_QUIET, QUIET_MS, 0);
        }
        more[k++] = step_write(FRONT_TOUCH, d, 4);
        more[k] = step_wait(W_TOUCH, TOUCH_MS, TOUCH_FALLBACK_MS);
        more[k++].flag = st->flag;
        more[k] = *st;
        more[k++].kind = ST_TOUCH_CHECK;
        steps_next(s, more, k);
        return STEP_DONE;
    }

    case ST_TOUCH_CHECK: {
        /* Retry only when the frame did not land first time and main has the finger
         * parked off any button (flag bit 5): a frame that merely landed late has already
         * pressed the button, and pressing again would page twice. */
        uint8_t up[4];
        Step more[3];

        if (!s->fw_ok || s->last_attempts == 1 || !st->flag ||
            !(fw_byte(s, FW_TOUCH_FLAGS, 0) & 0x20)) {
            return STEP_DONE;
        }
        stw_be_p(up, FRONT_NO_TOUCH);
        stw_be_p(up + 2, FRONT_NO_TOUCH);
        more[0] = step_write(FRONT_TOUCH, up, 4);
        more[1] = step_wait(W_TOUCH, TOUCH_MS, TOUCH_FALLBACK_MS);
        more[1].flag = false;
        more[2] = *st;
        more[2].kind = ST_TOUCH_TRY;
        steps_next(s, more, 3);
        return STEP_DONE;
    }

    case ST_PWRK:
        qemu_set_irq(s->pwrk, st->flag);
        return STEP_DONE;

    case ST_POWER_TRY: {
        /* Main's IRQ5 handler powers up only if P1_5 is still low 90 ms after it runs, and
         * it can run late, after a timed release. So hold until the power state leaves
         * standby, and no longer: holding POWER on a running radio turns it off again. */
        Step more[5];

        if (s->power_tries++ >= POWER_TRIES) {
            s->unconfirmed = true;
            return STEP_DONE;
        }
        more[0] = (Step) { .kind = ST_PWRK, .flag = true };
        more[1] = step_wait(W_POWERED, POWERED_MS, POWERED_FALLBACK_MS);
        more[2] = (Step) { .kind = ST_PWRK, .flag = false };
        more[3] = step_sleep(POWER_SETTLE_MS);
        more[4] = (Step) { .kind = ST_POWER_CHECK };
        steps_next(s, more, 5);
        return STEP_DONE;
    }

    case ST_POWER_CHECK:
        if (s->fw_ok && fw_byte(s, FW_POWER_STATE, 0) == 3) {
            Step again = { .kind = ST_POWER_TRY };

            rza1h_debug("front", "power press %d not taken; again", s->power_tries);
            s->unconfirmed = false;     /* only the last try counts */
            steps_next(s, &again, 1);
        }
        return STEP_DONE;

    case ST_RELEASE_LATER: {
        FrontPress *p = front_press_slot(s, st->bit);

        if (!p) {
            return STEP_FAIL;       /* checked at parse time; cannot happen */
        }
        p->bit = st->bit;
        p->phase = 0;
        timer_mod(p->timer, now + (int64_t)st->n * SCALE_MS);
        return STEP_DONE;
    }
    }
    return STEP_DONE;
}

/* The command's one reply, through the shared part (which then runs any input queued
 * behind it). */
static void front_reply(IC9700FrontState *s, const char *line)
{
    rza1h_debug("front", "fpctl reply: %s", line);
    if (s->fp) {
        fpctl_complete(s->fp, line);
    }
}

static void op_finish(IC9700FrontState *s, const char *err)
{
    g_autofree char *line = err ? g_strdup_printf("err %s", err) : NULL;

    timer_del(s->op_timer);
    g_array_set_size(s->steps, 0);
    s->active = false;
    front_reply(s, line ? line : s->unconfirmed ? "ok unconfirmed" : "ok");
}

static void op_run(IC9700FrontState *s)
{
    int64_t now = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);

    while (s->pos < s->steps->len) {
        Step *st = &g_array_index(s->steps, Step, s->pos);
        const char *why = st->why;
        int64_t r = step_run(s, st, !s->entered, now);

        s->entered = true;
        if (r == STEP_FAIL) {
            op_finish(s, why ? why : "timeout");
            return;
        }
        if (r != STEP_DONE) {
            timer_mod(s->op_timer, r);
            return;
        }
        s->pos++;
        s->entered = false;
    }
    op_finish(s, NULL);
}

/* Also how a command cut short by a reset gets its reply (front_reset). */
static void op_timer_cb(void *opaque)
{
    IC9700FrontState *s = opaque;

    if (s->active) {
        op_run(s);
    } else if (s->reset_reply) {
        s->reset_reply = false;
        front_reply(s, "err reset");
    }
}

/* ---- commands ---- */

/* The ids fpctl lists and checks names against, NULL-terminated, filled from the tables
 * above at realize so each name is written once. fpctl has already folded what the client
 * sent ("M.SCOPE" -> "M_SCOPE") and checked it is in these lists. */
static const char *front_key_ids[ARRAY_SIZE(front_keys) + 3];       /* + POWER, PTT */
static const char *front_encoder_ids[ARRAY_SIZE(front_encoders) + 1];
static const char *front_pot_ids[ARRAY_SIZE(front_pots) + 1];

static void front_fill_ids(void)
{
    int n = 0;

    for (int i = 0; i < ARRAY_SIZE(front_keys); i++) {
        front_key_ids[n++] = front_keys[i].name;
    }
    front_key_ids[n++] = "POWER";
    front_key_ids[n++] = "PTT";
    front_key_ids[n] = NULL;
    for (int i = 0; i < ARRAY_SIZE(front_encoders); i++) {
        front_encoder_ids[i] = front_encoders[i].name;
    }
    front_encoder_ids[ARRAY_SIZE(front_encoders)] = NULL;
    for (int i = 0; i < ARRAY_SIZE(front_pots); i++) {
        front_pot_ids[i] = front_pots[i].name;
    }
    front_pot_ids[ARRAY_SIZE(front_pots)] = NULL;
}

/* A key bit 0..39, KEY_POWER, KEY_PTT, or -1. */
static int find_key(const char *id)
{
    if (!strcmp(id, "POWER")) {
        return KEY_POWER;
    }
    if (!strcmp(id, "PTT")) {
        return KEY_PTT;
    }
    for (int i = 0; i < ARRAY_SIZE(front_keys); i++) {
        if (!strcmp(id, front_keys[i].name)) {
            return front_keys[i].bit;
        }
    }
    return -1;
}

static int find_encoder(const char *id)
{
    for (int i = 0; i < ARRAY_SIZE(front_encoders); i++) {
        if (!strcmp(id, front_encoders[i].name)) {
            return i;
        }
    }
    return -1;
}

static int find_pot(const char *id)
{
    for (int i = 0; i < ARRAY_SIZE(front_pots); i++) {
        if (!strcmp(id, front_pots[i].name)) {
            return front_pots[i].reg;
        }
    }
    return -1;
}

/* "1"/"down"/"on" or "0"/"up"/"off"; -1 for anything else (the raw "bit" verb's level). */
static int parse_level(const char *a)
{
    if (!strcmp(a, "1") || !g_ascii_strcasecmp(a, "down") || !g_ascii_strcasecmp(a, "on")) {
        return 1;
    }
    if (!strcmp(a, "0") || !g_ascii_strcasecmp(a, "up") || !g_ascii_strcasecmp(a, "off")) {
        return 0;
    }
    return -1;
}

static bool parse_int(const char *a, int base, long lo, long hi, long *out)
{
    char *end;
    long v;

    errno = 0;
    v = strtol(a, &end, base);
    if (errno || end == a || *end || v < lo || v > hi) {
        return false;
    }
    *out = v;
    return true;
}

static void add_key_down(IC9700FrontState *s, int bit)
{
    Step un = { .kind = ST_UNSTICK, .reg = FRONT_KEY_BASE + bit / 8 };

    steps_add(s, step_wait(W_QUIET, QUIET_MS, 0));
    steps_add(s, un);
    steps_add(s, step_bit(bit, true));
}

/* The scanner visits each key byte only now and then, so a short click can come and go
 * between visits: hold the release until main's snapshot has the press. */
static void add_key_up(IC9700FrontState *s, int bit)
{
    Step w = step_wait(W_SNAP_HAS, SNAP_MS, SNAP_FALLBACK_MS);

    w.reg = FRONT_KEY_BASE + bit / 8;
    w.mask = 1 << (bit % 8);
    steps_add(s, w);
    steps_add(s, step_bit(bit, false));
}

static void add_press(IC9700FrontState *s, int bit)
{
    add_key_down(s, bit);
    steps_add(s, step_sleep(PRESS_MS));
    add_key_up(s, bit);
}

static void add_touch(IC9700FrontState *s, bool down, int x, int y)
{
    Step st = { .kind = ST_TOUCH_TRY, .flag = down, .n = (int32_t)((uint32_t)x << 16 | y) };

    steps_add(s, st);
}

static void add_power(IC9700FrontState *s, bool down)
{
    Step st = { .kind = ST_PWRK, .flag = down };

    steps_add(s, st);
}

/* Provisional. No PTT input is modelled on the 9700 yet (neither the mic's PTT nor the ACC
 * SEND line is in notes/front-panel.md), and TRANSMIT is a toggle: a push starts
 * transmitting, the next stops it. So ptt keeps its own idea of the state and pushes
 * TRANSMIT when that changes; a TRANSMIT pushed some other way puts the two out of step. */
static void add_ptt(IC9700FrontState *s, bool on)
{
    if (on != s->ptt) {
        s->ptt = on;
        add_press(s, FRONT_KEY_TRANSMIT);
    }
}

static char *front_status(IC9700FrontState *s)
{
    return g_strdup_printf("ok radio=ic9700 proto=%d waits=%s identified=%u power-led=%d "
                           "ptt=%d version=%.6s vms=%" PRId64,
                           FRONT_PROTO, fw_check(s) ? "ram" : "timed", s->identifies,
                           s->ctl[1] & 1, s->ptt, s->ver,
                           qemu_clock_get_ms(QEMU_CLOCK_VIRTUAL));
}

/*
 * The verbs, as fpctl hands them over (hw/parts/fpctl.c has the protocol):
 *   key NAME 1|0          a named key down / up; NAME may also be POWER or PTT
 *   hold NAME             press until the firmware has run the key's long press, then
 *                         release; the reply comes after the release
 *   press NAME [MS]       press, release MS guest ms later (default 100); replies once the
 *                         key is down, the release runs on its own
 *   enc NAME +-N [exact]  turn MAIN_DIAL or MULTI N detents. Default: like a hand (MULTI
 *                         accelerates on value screens); exact waits that out, one step per
 *                         detent everywhere ("fast" is accepted as the default)
 *   pot NAME 0..255       AF_MAIN, RF_SQL_MAIN, AF_SUB, RF_SQL_SUB
 *   touch X Y | release   finger down at LCD pixel X,Y (480x272) / finger up
 *   tap X Y               touch, 100 guest ms, release
 *   power 1|0             hold / release the power key
 *   ptt 1|0               transmit (provisional: see add_ptt)
 *   list                  ok keys=... encoders=... pots=... (answered by fpctl itself)
 * 9700 extensions (front_fp_extra):
 *   power auto            from standby, press until the radio is on (err if not in standby)
 *   bit N 1|0             front key bit N (0..39) raw: no busy or snapshot waits
 *   reg HH HEX            raw register write, up to 4 bytes, e.g. "reg 18 0005"
 *   get                   ok <64 hex>: the 32 registers as the unit reports them
 *   status | version      ok radio=ic9700 proto=N waits=ram|timed ... vms=<guest ms>
 *
 * Each callback builds the command's steps (front_begin, add_*), then front_go() runs them.
 * Steps that wait make the command deferred: fpctl gets its reply from op_finish(), and
 * holds back the client's next line until then. A command with no steps (ptt already in
 * that state) answers "ok" straight away, as before.
 */
static IC9700FrontState *front_begin(void *opaque)
{
    IC9700FrontState *s = opaque;

    g_array_set_size(s->steps, 0);
    s->fw_ok = fw_check(s);
    s->unconfirmed = false;
    s->touch_tries = s->power_tries = 0;
    return s;
}

/* Run the steps built; deferred first, because they may all finish at once (a lone
 * power-key step), and then op_finish() answers from inside this call. */
static void front_go(IC9700FrontState *s)
{
    if (!s->steps->len) {
        return;
    }
    fpctl_defer(s->fp);
    s->active = true;
    s->pos = 0;
    s->entered = false;
    op_run(s);
}

static void front_fp_key(void *opaque, const char *id, bool down, Error **errp)
{
    IC9700FrontState *s = front_begin(opaque);
    int bit = find_key(id);

    if (bit == KEY_POWER) {
        add_power(s, down);
    } else if (bit == KEY_PTT) {
        add_ptt(s, down);
    } else if (bit < 0) {
        error_setg(errp, "unknown key %s", id);
        return;
    } else {
        front_press_cancel(s, bit);
        if (down) {
            add_key_down(s, bit);
        } else {
            add_key_up(s, bit);
        }
    }
    front_go(s);
}

/* ms: 0 when none was given, -1 when it was not a number (fpctl.h). */
static void front_fp_press(void *opaque, const char *id, int ms, Error **errp)
{
    IC9700FrontState *s = front_begin(opaque);
    Step later = { .kind = ST_RELEASE_LATER, .n = ms ? ms : DEFAULT_PRESS_MS };
    int bit = find_key(id);

    if (bit < 0) {
        error_setg(errp, "unknown key %s", id);
        return;
    }
    if (ms < 0 || ms > 30000) {
        error_setg(errp, "press time is 1..30000 ms");
        return;
    }
    front_press_cancel(s, bit);
    if (!front_press_slot(s, bit)) {
        error_setg(errp, "too many timed presses at once");
        return;
    }
    later.bit = bit;
    add_key_down(s, bit);
    steps_add(s, later);
    front_go(s);
}

/* Main times holds in its own ticks and clears bit 7 of its hold flags when the long
 * callback has run; waiting on that makes a hold exact on any host. A key with no long
 * action never arms it: that wait times out and the reply is "ok unconfirmed". Without the
 * firmware's RAM the key is held HOLD_FALLBACK_MS. */
static void front_fp_hold(void *opaque, const char *id, Error **errp)
{
    IC9700FrontState *s = front_begin(opaque);
    Step armed = step_wait(W_HOLD_ARMED, HOLD_ARM_MS, HOLD_FALLBACK_MS);
    int bit = find_key(id);

    if (bit < 0) {
        error_setg(errp, "unknown key %s", id);
        return;
    }
    armed.on_timeout = TO_SKIP_NEXT;
    front_press_cancel(s, bit);
    add_key_down(s, bit);
    steps_add(s, armed);
    steps_add(s, step_wait(W_HOLD_DONE, HOLD_DONE_MS, 0));
    add_key_up(s, bit);
    front_go(s);
}

static void front_fp_enc(void *opaque, const char *id, int steps, bool exact, Error **errp)
{
    IC9700FrontState *s = front_begin(opaque);
    int e = find_encoder(id);
    Step st = { .kind = ST_ENC, .reg = e, .n = steps, .flag = exact };

    if (e < 0) {
        error_setg(errp, "unknown encoder %s", id);
        return;
    }
    if (steps < -100000 || steps > 100000) {
        error_setg(errp, "bad detent count");
        return;
    }
    steps_add(s, st);
    front_go(s);
}

static void front_fp_pot(void *opaque, const char *id, int value, Error **errp)
{
    IC9700FrontState *s = front_begin(opaque);
    int reg = find_pot(id);
    uint8_t b = value;

    if (reg < 0) {
        error_setg(errp, "unknown pot %s", id);
        return;
    }
    steps_add(s, step_write(reg, &b, 1));
    front_go(s);
}

static bool front_touch_ok(int x, int y, Error **errp)
{
    if (x < 0 || x > 479 || y < 0 || y > 271) {
        error_setg(errp, "touch is X 0..479, Y 0..271");
        return false;
    }
    return true;
}

/* down false is "release" (x, y are -1 then). */
static void front_fp_touch(void *opaque, int x, int y, bool down, Error **errp)
{
    IC9700FrontState *s = front_begin(opaque);

    if (down && !front_touch_ok(x, y, errp)) {
        return;
    }
    add_touch(s, down, down ? x : 0, down ? y : 0);
    front_go(s);
}

static void front_fp_tap(void *opaque, int x, int y, Error **errp)
{
    IC9700FrontState *s = front_begin(opaque);

    if (!front_touch_ok(x, y, errp)) {
        return;
    }
    add_touch(s, true, x, y);
    steps_add(s, step_sleep(TAP_MS));
    add_touch(s, false, 0, 0);
    front_go(s);
}

/* The 9700's own verbs (see above). Every line fpctl does not take comes here, so this
 * answers the unknown ones too, with the full list. A command that runs steps returns
 * "ok", which fpctl ignores once front_go() has deferred it. */
static char *front_fp_extra(void *opaque, int argc, char **argv)
{
    IC9700FrontState *s = front_begin(opaque);
    long v;
    int lv;

    if (!g_ascii_strcasecmp(argv[0], "power") && argc == 2 &&
        !g_ascii_strcasecmp(argv[1], "auto")) {
        Step standby = step_wait(W_STANDBY, STANDBY_MS, 0);
        Step first = { .kind = ST_POWER_TRY };

        standby.on_timeout = TO_FAIL;
        standby.why = "not in standby";
        steps_add(s, standby);
        steps_add(s, first);
    } else if (!g_ascii_strcasecmp(argv[0], "bit") && argc == 3 &&
               (lv = parse_level(argv[2])) >= 0) {
        if (!parse_int(argv[1], 10, 0, 39, &v)) {
            return g_strdup("err bit is 0..39");
        }
        front_press_cancel(s, v);
        steps_add(s, step_bit(v, lv));
    } else if (!g_ascii_strcasecmp(argv[0], "reg") && argc == 3) {
        size_t n = strlen(argv[2]) / 2;
        uint8_t d[4];

        if (!parse_int(argv[1], 16, 0, FRONT_REGS - 1, &v) || strlen(argv[2]) % 2 || !n ||
            n > sizeof(d) || v + n > FRONT_REGS) {
            return g_strdup("err reg HH HEX: up to 4 bytes within 00..1f");
        }
        for (size_t i = 0; i < n; i++) {
            char h[3] = { argv[2][2 * i], argv[2][2 * i + 1], 0 };

            if (!g_ascii_isxdigit(h[0]) || !g_ascii_isxdigit(h[1])) {
                return g_strdup("err bad hex");
            }
            d[i] = strtol(h, NULL, 16);
        }
        steps_add(s, step_write(v, d, n));
    } else if (!g_ascii_strcasecmp(argv[0], "get") && argc == 1) {
        char hex[2 * FRONT_REGS + 1];

        for (int i = 0; i < FRONT_REGS; i++) {
            snprintf(hex + 2 * i, 3, "%02x", s->regs[i]);
        }
        return g_strdup_printf("ok %s", hex);
    } else if ((!g_ascii_strcasecmp(argv[0], "status") ||
                !g_ascii_strcasecmp(argv[0], "version")) && argc == 1) {
        return front_status(s);
    } else {
        return g_strdup("err unknown command (list, key, press, hold, enc, pot, touch, tap, "
                        "release, ptt, power, bit, reg, get, status)");
    }
    front_go(s);
    return g_strdup("ok");
}

static const FpctlOps front_fpctl_ops = {
    .keys = front_key_ids,
    .encoders = front_encoder_ids,
    .pots = front_pot_ids,
    .key = front_fp_key,
    .enc = front_fp_enc,
    .pot = front_fp_pot,
    .touch = front_fp_touch,
    .extra = front_fp_extra,
    .press = front_fp_press,
    .hold = front_fp_hold,
    .tap = front_fp_tap,
};

/* ---- device ---- */

static void front_reset(DeviceState *dev)
{
    IC9700FrontState *s = IC9700_FRONT(dev);

    /* A command in progress (the firmware's own watchdog reset after an SD update, say)
     * is answered "err reset" a poll later, from op_timer_cb, not from inside the reset:
     * answering lets fpctl run whatever input queued behind it, and that must not touch
     * the registers before they are reset below. */
    timer_del(s->pump);
    timer_del(s->op_timer);
    if (s->active || s->reset_reply) {
        g_array_set_size(s->steps, 0);
        s->active = false;
        s->reset_reply = true;
        timer_mod(s->op_timer, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) + POLL_NS);
    }
    memcpy(s->regs, front_idle, FRONT_REGS);
    memcpy(&s->regs[FRONT_VER], s->ver, sizeof(s->ver));
    memset(s->ctl, 0, sizeof(s->ctl));
    s->identifies = 0;
    s->in_frame = s->in_esc = false;
    s->in_len = 0;
    s->txq_head = s->txq_len = 0;
    s->pump_armed = s->pushed = s->seen_empty = false;
    s->ptt = false;
    for (int i = 0; i < FRONT_NPRESS; i++) {
        front_press_free(&s->press[i]);
    }
}

static void front_realize(DeviceState *dev, Error **errp)
{
    IC9700FrontState *s = IC9700_FRONT(dev);
    const char *v = s->version ? s->version : "2.00-000";
    int n = 0;

    if (!s->scif) {
        error_setg(errp, "ic9700-front: \"scif\" link not set");
        return;
    }
    /* "X.YY-ZZZ" or "XYYZZZ" into registers 7..12, as main formats them back. */
    for (; *v && n < 6; v++) {
        if (*v != '.' && *v != '-') {
            s->ver[n++] = *v;
        }
    }
    if (n != 6 || *v) {
        error_setg(errp, "ic9700-front: version \"%s\" is not X.YY-ZZZ", s->version);
        return;
    }
    s->as = rza1h_bus_as(s->memory, &s->memory_as, "ic9700-front");
    s->pump = timer_new_ns(QEMU_CLOCK_VIRTUAL, front_pump, s);
    s->op_timer = timer_new_ns(QEMU_CLOCK_VIRTUAL, op_timer_cb, s);
    s->steps = g_array_new(false, true, sizeof(Step));
    for (int i = 0; i < FRONT_NPRESS; i++) {
        s->press[i].s = s;
        s->press[i].bit = -1;
        s->press[i].timer = timer_new_ns(QEMU_CLOCK_VIRTUAL, front_press_timer, &s->press[i]);
    }
    front_fill_ids();
    if (s->fpctl_chr) {
        s->fp = fpctl_create(OBJECT(dev), s->fpctl_chr, &front_fpctl_ops, s);
    }
}

static void front_init(Object *obj)
{
    IC9700FrontState *s = IC9700_FRONT(obj);

    qdev_init_gpio_out_named(DEVICE(obj), &s->pwrk, "pwrk", 1);
}

static const Property front_props[] = {
    DEFINE_PROP_LINK("scif", IC9700FrontState, scif, TYPE_DEVICE, DeviceState *),
    DEFINE_PROP_LINK("memory", IC9700FrontState, memory, TYPE_MEMORY_REGION, MemoryRegion *),
    /* The control socket's chardev, handed to the shared fpctl part at realize. A link,
     * not a chardev property: that would claim the chardev for this device's own
     * frontend, and fpctl needs it. */
    DEFINE_PROP_LINK("fpctl-chardev", IC9700FrontState, fpctl_chr, TYPE_CHARDEV, Chardev *),
    /* What main @0x2005c900 accepts on 9700E150; anything else starts the 32 KiB front
     * firmware update, which this model does not answer. */
    DEFINE_PROP_STRING("version", IC9700FrontState, version),
    DEFINE_PROP_BOOL("ram-waits", IC9700FrontState, ram_waits, true),
    /* Two ticks per byte at least (see front_pump): 200 us gives ~0.4 ms a byte, about a
     * byte time at the link's rate, and a 4-byte frame in a few ms of guest time. */
    DEFINE_PROP_UINT32("pace-ns", IC9700FrontState, pace_ns, 200 * SCALE_US),
};

static void front_class_init(ObjectClass *oc, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(oc);
    RZA1HScifPeerClass *pc = RZA1H_SCIF_PEER_CLASS(oc);

    dc->realize = front_realize;
    device_class_set_legacy_reset(dc, front_reset);
    device_class_set_props(dc, front_props);
    pc->tx = front_tx;
}

static const TypeInfo front_info = {
    .name          = TYPE_IC9700_FRONT,
    .parent        = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(IC9700FrontState),
    .instance_init = front_init,
    .class_init    = front_class_init,
    .interfaces    = (const InterfaceInfo[]) {
        { TYPE_RZA1H_SCIF_PEER },
        { }
    },
};

static void front_register(void)
{
    type_register_static(&front_info);
}
type_init(front_register)
