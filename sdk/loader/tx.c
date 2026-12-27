/* Transmit for apps (ABI v5): the app's audio goes out through the firmware's own voice-memory
 * keyer, and every interlock lives here, in the loader, where an app's bug can't switch it off.
 * sdk/api/tx.md is the design; this is the mechanism.
 *
 * How a transmission runs:
 *
 *   tx_begin    borrows voice-memory slot T8: its file name now names our carrier file (a
 *               silent 8 kHz WAV, HB_TX_MAX_MS plus a margin long, made at arming), and its
 *               "file present" flag says yes. Then the same sequence as
 *               CI-V 28 00 08: the firmware's own check (which refuses out of band, inhibited
 *               or in a DATA mode), its busy check, and its start.
 *   the keyer   the firmware's supervisor opens the file, raises its PTT request, and its PTT
 *               arbiter keys the radio through the usual checks. While it plays, every
 *               36-sample frame goes through hb_txr_hook on its way to ring B (the DSP's
 *               transmit input), where the carrier's silence is swapped for the app's queued
 *               samples -- but only once the radio really is on air (state 5), so nothing the
 *               app queued is lost to the TX/RX switching.
 *   the end     the app's hb_tx_end (queue played out), or an interlock, calls the firmware's
 *               own stop, the one every stock cancel path calls; or the firmware ends it
 *               itself (end of the carrier file, PTT, a protection). Once its keyer is idle the
 *               slot goes back exactly as it was.
 *   the power   while a transmission is ours, hb_rf_power_hook caps the RF POWER value the
 *               firmware turns into the PA's set point (its POCV computation, 0x2002044c).
 *               Writing the setting's RAM copy doesn't hold: the firmware reloads it from the
 *               band's stored setting at key-up (seen: 25 poked, POCV 255 on air). The hook
 *               sits after nothing and before everything: the firmware's own reductions (its
 *               50 % limit, the calibration, temperature and SWR protection) still apply to
 *               the capped value, and the operator's setting is never written.
 *
 * Everything here runs on the UI thread: main_idle_loop calls the ticks, the app's calls come
 * from its coroutine on the same thread, and voice_play_to_dsp_tick (hence hb_txr_hook) is
 * called from main_idle_loop too. So there are no races between them.
 */
#include "loader.h"
#include "hb/firmware.h"
#include "hb/tx.h"

#define SLOT                7               /* T8: the last one the operator would record */
#define CARRIER_PATH        "C:\\homebrew\\HBTX.WAV"
#define CARRIER_MS          (HB_TX_MAX_MS + 2000)   /* the firmware plays some during key-up */
#define CARRIER_SAMPLES     (CARRIER_MS / 1000 * HB_TX_RATE)
#define START_TIMEOUT_MS    3000            /* key-up takes ~150 ms; give up well after */
#define STOP_TIMEOUT_MS     2000
#define WATCHDOG_SAMPLES    (HB_TX_WATCHDOG_MS * HB_TX_RATE / 1000)
#define ARM_ITEM            HB_VALUE_FW_DIALOG_ITEM_ARM            /* stock "Load the preset memory?" YES/NO */
#define ARM_RECORD          HB_VALUE_FW_DIALOG_RECORD_ARM

enum { ARM_NONE, ARM_UP, ARM_YES, ARM_NO };

static struct {
    /* the app session */
    const char *app;
    bool armed;
    struct hb_tx_request armed_req;
    int arm_answer;
    bool carrier_ok;

    /* the current transmission */
    uint8_t state;
    struct hb_tx_request req;
    uint32_t begin_ms, on_ms, stop_ms;
    uint32_t sent, max_samples, starve, underruns;
    uint8_t end_reason, pending_reason, refusal;
    bool stopping_by_us;

    /* what we borrowed, to put back */
    bool slot_borrowed;
    char slot_path[32];
    uint8_t slot_missing;
    bool power_capped;
    uint8_t power_cap, power_operator;  /* 0..255, RF POWER's own scale */

    /* abort: what was already down when the transmission began doesn't count */
    uint8_t keys_down[FW_FP_KEYS_LAST - FW_FP_KEYS_FIRST + 1];
    bool touch_down;
    bool arm_finger;            /* the finger that answered the popup is still down */

    /* the arming dialog borrows the stock record and hides the app's canvas */
    struct fw_message_record saved_record;
    uint32_t saved_ab1, saved_flm_rd, saved_grab;
} g;

/* The app's audio, queued ahead. A power of two, indexed by free-running counters. */
static int16_t g_ring[HB_TX_QUEUE];
static volatile uint32_t g_wr, g_rd;

static uint32_t now_ms(void)
{
    return fw_tick_ms;
}

static bool in_tx(void)
{
    return g.state == HB_TX_STARTING || g.state == HB_TX_ON || g.state == HB_TX_ENDING;
}

/* ---- the carrier file ------------------------------------------------------------------- */

static int g_handle;
static uint32_t g_scratch[9];
static int32_t g_actual;

static void wav_header(uint8_t *h)
{
    static const uint8_t tmpl[44] = {
        'R', 'I', 'F', 'F', 0, 0, 0, 0, 'W', 'A', 'V', 'E',
        'f', 'm', 't', ' ', 16, 0, 0, 0, 1, 0, 1, 0,            /* PCM, mono */
        0x40, 0x1f, 0, 0, 0x80, 0x3e, 0, 0, 2, 0, 16, 0,        /* 8000 Hz, 16000 B/s, 16-bit */
        'd', 'a', 't', 'a', 0, 0, 0, 0,
    };
    uint32_t data = CARRIER_SAMPLES * 2, riff = data + 36;
    for (int i = 0; i < 44; i++)
        h[i] = tmpl[i];
    for (int i = 0; i < 4; i++) {
        h[4 + i] = (uint8_t)(riff >> (8 * i));
        h[40 + i] = (uint8_t)(data >> (8 * i));
    }
}

/* The keyer needs a file to play; its samples are thrown away, so it is silence, and its
 * length is a ceiling the firmware enforces by itself: at its end the keyer unkeys whatever
 * the loader thinks. Made once, checked each arming (a mismatched header is remade; a file cut
 * short only ends transmissions early). */
static bool carrier_ready(void)
{
    uint8_t want[44], got[44];
    wav_header(want);
    if (fw_rpc_wait(fw_file_open(CARRIER_PATH, 0, &g_handle, g_scratch), FW_RPC_ERR_SELECT) == 0) {
        g_actual = 0;
        int r = fw_rpc_wait(fw_file_read(g_handle, got, 44, &g_actual), FW_RPC_ERR_SELECT);
        fw_rpc_wait(fw_file_close(g_handle, 0), FW_RPC_ERR_SELECT);
        bool same = r == 0 && g_actual == 44;
        for (int i = 0; same && i < 44; i++)
            same = got[i] == want[i];
        if (same)
            return true;
    }
    if (fw_rpc_wait(fw_file_open(CARRIER_PATH, FW_O_CREATE_WRITE, &g_handle, g_scratch),
                    FW_RPC_ERR_SELECT) != 0)
        return false;
    bool ok = fw_rpc_wait(fw_file_write(g_handle, want, 44, &g_actual), FW_RPC_ERR_SELECT) == 0 &&
              g_actual == 44;
    /* The queue is idle while arming, so it is the zeros we write. */
    for (uint32_t i = 0; i < HB_TX_QUEUE; i++)
        g_ring[i] = 0;
    for (uint32_t left = CARRIER_SAMPLES * 2; ok && left; ) {
        uint32_t n = left < sizeof g_ring ? left : sizeof g_ring;
        ok = fw_rpc_wait(fw_file_write(g_handle, g_ring, n, &g_actual), FW_RPC_ERR_SELECT) == 0 &&
             g_actual == (int32_t)n;
        left -= n;
    }
    fw_rpc_wait(fw_file_close(g_handle, 0), FW_RPC_ERR_SELECT);
    return ok;
}

/* ---- the arming dialog -------------------------------------------------------------------- */

static char g_lines[6][40];

static char *put(char *p, char *end, const char *s)
{
    while (*s && p < end - 1)
        *p++ = *s++;
    *p = 0;
    return p;
}

static char *put_uint(char *p, char *end, uint32_t v)
{
    char d[10];
    int n = 0;
    do {
        d[n++] = (char)('0' + v % 10);
        v /= 10;
    } while (v);
    while (n && p < end - 1)
        *p++ = d[--n];
    *p = 0;
    return p;
}

static const char *mode_name(unsigned m)
{
    switch (m) {
    case HB_TX_MODE_LSB: return "LSB";
    case HB_TX_MODE_USB: return "USB";
    case HB_TX_MODE_AM:  return "AM";
    case HB_TX_MODE_FM:  return "FM";
    }
    return "?";
}

static int on_yes(uint8_t *result)
{
    (void)result;
    g.arm_answer = ARM_YES;
    return 2;                           /* close, as the stock no-callback path does */
}

static int on_no(uint8_t *result)
{
    (void)result;
    g.arm_answer = ARM_NO;
    return 2;
}

#define GR3(off) FW_VDC5_REG(FW_VDC5_GR3, off)

/* The firmware draws its dialogs on GR2, under the app's canvas on GR3, and only sees the
 * touch screen while the app hasn't grabbed it. So the loader, not the app, takes both away
 * while the operator is being asked: an app can't hide the question or answer it. */
static void canvas_hide(void)
{
    g.saved_ab1 = GR3(GR_AB1);
    g.saved_flm_rd = GR3(GR_FLM_RD);
    g.saved_grab = g_api.input_grab;
    GR3(GR_AB1) = (g.saved_ab1 & ~3u) | 1;          /* DISP_SEL = LOWER */
    GR3(GR_FLM_RD) = g.saved_flm_rd & ~1u;
    GR3(GR_UPDATE) |= 0x11;
    g_api.input_grab = 0;
}

static void canvas_restore(void)
{
    GR3(GR_AB1) = g.saved_ab1;
    GR3(GR_FLM_RD) = g.saved_flm_rd;
    GR3(GR_UPDATE) |= 0x111;
    /* Keep the grab off until the finger that answered has lifted (tx_idle_tick), or the
     * lift lands on the app as a tap. */
}

int tx_arm(const struct hb_tx_request *req)
{
    if (!g.app || req->max_ms == 0 || req->max_ms > HB_TX_MAX_MS || req->max_power_pct == 0 ||
        req->max_power_pct > 100 || mode_name(req->mode)[0] == '?')
        return HB_TX_ERR_PARAMS;
    if (g.state != HB_TX_IDLE)
        return HB_TX_ERR_BUSY;
    if (g.armed && req->max_ms <= g.armed_req.max_ms &&
        req->max_power_pct <= g.armed_req.max_power_pct && req->mode == g.armed_req.mode)
        return HB_TX_OK;                /* already allowed this much */
    volatile struct fw_dialog_item *item = &fw_dialog_items[ARM_ITEM];
    if (item->type != 2 || item->message != ARM_RECORD)
        return HB_TX_ERR_DECLINED;      /* not the table we were built against: never arm */
    if (fw_dialog_state->active_item)
        return HB_TX_ERR_BUSY;          /* the runtime waits for a free screen first */
    if (!g.carrier_ok)
        g.carrier_ok = carrier_ready();
    if (!g.carrier_ok)
        return HB_TX_ERR_FILE;

    g.armed = false;
    char *p, *e;
    /* The two-button popup has room for four lines of about 28 characters above its buttons
     * (the stock ones use three). The operator has to be able to read the limits. */
    p = g_lines[0]; e = p + sizeof g_lines[0];
    p = put(p, e, g.app);
    put(p, e, " wants to transmit");
    p = g_lines[1]; e = p + sizeof g_lines[1];
    p = put(p, e, "up to ");
    p = put_uint(p, e, (req->max_ms + 999) / 1000);
    p = put(p, e, " s at ");
    p = put_uint(p, e, req->max_power_pct);
    p = put(p, e, "% power, ");
    p = put(p, e, mode_name(req->mode));
    put(p, e, ".");
    put(g_lines[2], g_lines[2] + 40, "Any key or touch stops it.");
    put(g_lines[3], g_lines[3] + 40, "Allow until the app exits?");
    g_lines[4][0] = g_lines[5][0] = 0;

    struct fw_message_record *rec = &fw_message_records[ARM_RECORD];
    g.saved_record = *rec;
    for (int i = 0; i < 9; i++) {
        const char *s = i < 6 ? g_lines[i] : i == FW_MSG_BUTTON_LEFT ? "YES" :
                        i == FW_MSG_BUTTON_RIGHT ? "NO" : "";
        rec->en[i] = s;
        rec->jp[i] = s;
    }
    rec->flags = 1;                     /* the caution style the stock uses for risky YES/NOs */
    g.armed_req = *req;
    g.arm_answer = ARM_UP;
    g.state = HB_TX_ARMING;
    canvas_hide();
    fw_ui_show_message_dialog(ARM_ITEM, on_yes, on_no, 0);
    return 1;                           /* pending: the runtime waits for state != ARMING */
}

static void arm_finish(void)
{
    fw_message_records[ARM_RECORD] = g.saved_record;
    canvas_restore();
    g.armed = g.arm_answer == ARM_YES;
    g.arm_answer = ARM_NONE;
    g.arm_finger = true;                /* hold the grab until the finger lifts */
    g.state = HB_TX_IDLE;
}

/* ---- one transmission ------------------------------------------------------------------- */

static void put_back(void)
{
    if (g.slot_borrowed) {
        for (int i = 0; i < 32; i++)
            fw_voice_tx_paths[SLOT][i] = g.slot_path[i];
        fw_voice_tx_missing[SLOT] = g.slot_missing;
        g.slot_borrowed = false;
    }
    g.power_capped = false;             /* the next key-up computes the operator's power */
}

static void finish(uint8_t reason)
{
    put_back();
    g.end_reason = reason;
    g.state = HB_TX_IDLE;
}

/* Ask the firmware to stop: its own cancel, as a key press or PTT would. */
static void stop(uint8_t reason)
{
    if (!in_tx())
        return;
    g.pending_reason = reason;
    g.stopping_by_us = true;
    g.state = HB_TX_STOPPING;
    g.stop_ms = now_ms();
    fw_voice_tx_stop();
}

static uint8_t pct_of(uint8_t raw)
{
    return (uint8_t)((raw * 100u + 127) / 255);
}

int tx_begin(const struct hb_tx_request *req)
{
    if (!g.armed)
        return HB_TX_ERR_NOT_ARMED;
    if (req->max_ms == 0 || req->max_ms > g.armed_req.max_ms || req->max_power_pct == 0 ||
        req->max_power_pct > g.armed_req.max_power_pct || req->mode != g.armed_req.mode)
        return HB_TX_ERR_PARAMS;
    if (g.state != HB_TX_IDLE || fw_voice_tx[FW_VOICE_TX_STATE] != 0)
        return HB_TX_ERR_BUSY;
    if ((fw_mode_byte >> 4) != req->mode || (fw_data_mode & 3))
        return HB_TX_ERR_MODE;

    g.req = *req;
    g.sent = g.starve = g.underruns = g.on_ms = 0;
    g.max_samples = req->max_ms * (HB_TX_RATE / 1000);
    g.end_reason = HB_TX_END_NONE;
    g.refusal = 0;
    g.stopping_by_us = false;
    g_rd = g_wr = 0;
    for (int k = FW_FP_KEYS_FIRST; k <= FW_FP_KEYS_LAST; k++)
        g.keys_down[k - FW_FP_KEYS_FIRST] = fw_fp_regs[k];
    g.touch_down = fw_fp_regs[FW_FP_TOUCH_TAG] == 0;

    /* Borrow T8 for the carrier. */
    for (int i = 0; i < 32; i++)
        g.slot_path[i] = fw_voice_tx_paths[SLOT][i];
    g.slot_missing = fw_voice_tx_missing[SLOT];
    const char *cp = CARRIER_PATH;
    int i = 0;
    for (; cp[i]; i++)
        fw_voice_tx_paths[SLOT][i] = cp[i];
    for (; i < 32; i++)
        fw_voice_tx_paths[SLOT][i] = 0;
    fw_voice_tx_missing[SLOT] = 0;
    g.slot_borrowed = true;

    /* Cap the power: never above the operator's setting, never above the app's ceiling. */
    g.power_operator = fw_rf_power_now;
    g.power_cap = (uint8_t)(req->max_power_pct * 255u / 100);
    g.power_capped = true;

    /* CI-V 28 00 08's sequence (0x20010664). */
    int r = fw_voice_tx_check(SLOT);
    if (r != 0 || fw_voice_tx_busy()) {
        g.refusal = (uint8_t)(r ? r : 0x80);
        finish(HB_TX_END_REFUSED);
        return r ? HB_TX_ERR_REFUSED : HB_TX_ERR_BUSY;
    }
    if (fw_current_screen == 0x52 || fw_current_screen == 0x61)
        fw_voice_tx_leave_screen();
    fw_voice_tx_start(SLOT);
    fw_voice_indicator[0] = 1;
    g.begin_ms = now_ms();
    g.state = HB_TX_STARTING;
    return 1;                           /* pending: the runtime waits for state != STARTING */
}

int tx_write(const int16_t *s, uint32_t n)
{
    if (g.state != HB_TX_STARTING && g.state != HB_TX_ON)
        return HB_TX_ERR_ENDED;
    uint32_t room = HB_TX_QUEUE - (g_wr - g_rd);
    if (n > room)
        n = room;
    for (uint32_t i = 0; i < n; i++)
        g_ring[(g_wr + i) & (HB_TX_QUEUE - 1)] = s[i];
    g_wr += n;
    return (int)n;
}

void tx_end(int now)
{
    if (now)
        stop(HB_TX_END_APP);
    else if (g.state == HB_TX_ON || g.state == HB_TX_STARTING)
        g.state = HB_TX_ENDING;         /* the hook stops once the queue has played out */
}

void tx_status(struct hb_tx_status *o)
{
    o->state = g.state;
    o->armed = g.armed;
    o->end_reason = g.end_reason;
    o->refusal = g.refusal;
    o->sent = g.sent;
    o->on_ms = g.state == HB_TX_ON || g.state == HB_TX_ENDING ? now_ms() - g.on_ms : g.on_ms;
    o->underruns = g.underruns;
    o->queued = g_wr - g_rd;
    uint8_t op = in_tx() || g.state == HB_TX_STOPPING ? g.power_operator : fw_rf_power_now;
    o->power_pct = pct_of(g.power_cap < op ? g.power_cap : op);
    o->operator_pct = pct_of(op);
}

/* Patched into the firmware's POCV computation (0x20020450): the RF POWER value it is about
 * to turn into the PA's set point. Capped while a transmission of ours is in force; the
 * operator's own value otherwise. Called on whichever task computes it; reads only. */
uint32_t hb_rf_power_hook(void)
{
    uint32_t v = fw_rf_power_now;
    if (g.power_capped && v > g.power_cap)
        v = g.power_cap;
    return v;
}

/* voice_play_to_dsp_tick's transmit branch: one entry of 6 samples on its way to ring B. Only
 * ours while our transmission runs; the operator's own voice memories pass untouched. */
void hb_txr_hook(const void *entry)
{
    if (!in_tx() && g.state != HB_TX_STOPPING) {
        fw_voice_txr_push(entry);
        return;
    }
    int16_t out[6] = { 0 };
    if ((g.state == HB_TX_ON || g.state == HB_TX_ENDING) &&
        fw_voice_tx[FW_VOICE_TX_STATE] == FW_VOICE_TX_ON_AIR) {
        for (int i = 0; i < 6; i++) {
            if (g_rd != g_wr) {
                out[i] = g_ring[g_rd & (HB_TX_QUEUE - 1)];
                g_rd++;
                g.starve = 0;
            } else {
                g.starve++;
                if (g.state == HB_TX_ON)
                    g.underruns++;
            }
        }
        g.sent += 6;
    }
    fw_voice_txr_push(out);
}

/* ---- the ticks --------------------------------------------------------------------------- */

void tx_idle_tick(void)
{
    uint8_t fw = fw_voice_tx[FW_VOICE_TX_STATE];
    switch (g.state) {
    case HB_TX_ARMING:
        if (fw_dialog_state->active_item != ARM_ITEM || g.arm_answer != ARM_UP)
            arm_finish();
        break;
    case HB_TX_STARTING:
        if (fw == FW_VOICE_TX_ON_AIR) {
            g.state = HB_TX_ON;
            g.on_ms = now_ms();
        } else if (fw == 0) {
            finish(HB_TX_END_REFUSED);  /* the firmware gave up before keying */
        } else if (now_ms() - g.begin_ms > START_TIMEOUT_MS) {
            stop(HB_TX_END_REFUSED);
        }
        break;
    case HB_TX_ON:
    case HB_TX_ENDING:
        if (fw == 0) {
            g.on_ms = now_ms() - g.on_ms;
            finish(HB_TX_END_FIRMWARE); /* PTT, time-out, protection, end of carrier... */
            break;
        }
        if (g.sent >= g.max_samples || now_ms() - g.on_ms > g.req.max_ms + 1000)
            stop(HB_TX_END_DURATION);
        else if (g.state == HB_TX_ENDING && g_rd == g_wr)
            stop(HB_TX_END_APP);
        else if (g.starve >= WATCHDOG_SAMPLES)
            stop(HB_TX_END_WATCHDOG);
        if (g.state == HB_TX_STOPPING)
            g.on_ms = now_ms() - g.on_ms;
        break;
    case HB_TX_STOPPING:
        if (fw == 0) {
            finish(g.pending_reason);
        } else if (now_ms() - g.stop_ms > STOP_TIMEOUT_MS) {
            fw_voice_tx_stop();         /* ask again; never leave it keyed quietly */
            g.stop_ms = now_ms();
        }
        break;
    }
    /* After arming, the grab comes back once the answering finger has lifted. */
    if (g.arm_finger && fw_fp_regs[FW_FP_TOUCH_TAG] != 0) {
        g.arm_finger = false;
        if (g.app && g.saved_grab)
            g_api.input_grab = g.saved_grab;
        g.saved_grab = 0;
    }
}

/* Any key, or a touch, ends a transmission at once. Read straight from the front panel's
 * register file, so it works whether or not the app has grabbed input. A key or finger that
 * was already down when the transmission began counts once it has been let go. */
void tx_input_tick(void)
{
    if (!in_tx())
        return;
    for (int k = FW_FP_KEYS_FIRST; k <= FW_FP_KEYS_LAST; k++) {
        uint8_t now = fw_fp_regs[k], *was = &g.keys_down[k - FW_FP_KEYS_FIRST];
        if (now & ~*was) {
            stop(HB_TX_END_KEY);
            return;
        }
        *was &= now;
    }
    bool touch = fw_fp_regs[FW_FP_TOUCH_TAG] == 0;
    if (touch && !g.touch_down) {
        stop(HB_TX_END_TOUCH);
        return;
    }
    g.touch_down = touch;
}

void tx_session_start(const char *app_name)
{
    g.app = app_name;
    g.armed = false;
}

/* The app has gone (returned, or crashed): no transmission outlives it, and nor does the
 * operator's consent. If it went while the arming popup was up, the popup goes too. */
void tx_session_end(void)
{
    if (g.state == HB_TX_ARMING) {
        g.arm_answer = ARM_NO;
        if (fw_dialog_state->active_item == ARM_ITEM)
            fw_ui_dialog_close();
        arm_finish();
    }
    if (in_tx())
        stop(HB_TX_END_EXIT);
    g.armed = false;
    g.saved_grab = 0;
    g.arm_finger = false;
    g.app = 0;
}
