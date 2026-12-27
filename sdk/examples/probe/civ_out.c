/* The probe's lines as CI-V frames (README.md, "Reading the output", has the format).
 *
 * Why frames, not raw ASCII: the only safe way out of the radio's CI-V port is the firmware's
 * own reply path. civ_tx_pump (main_idle_loop, every pass) sends whatever a CI-V command
 * handler has staged in rxbuf+0x66, through the echo-checked, collision-handling byte sender.
 * Raw ASCII would mean writing SCIF0's transmit register ourselves, past that sender and past
 * the rule that the probe writes no peripheral register; and on a [REMOTE] bus shared with an
 * amplifier or tuner, an unframed burst is exactly what the collision logic exists to prevent.
 * So each line goes out the way civ-hello-world proved (notes/kernel-rtos.md, "CI-V reply
 * staging"): stage [to][from][cmd][payload][FD] in rxbuf+0x66, set the ready flag, then set
 * drv bit 0x40, last. The pump adds the FE FE preamble.
 *
 * Why these addresses: frames go to 0xF0, which no Icom radio or controller uses (radios are
 * 0x02-0xA4, controllers conventionally 0xE0-0xEF, 0x00 is broadcast), with command 0x7F,
 * which is not in the radio's command table (0x00-0x2A). A CI-V program that keeps only frames
 * addressed to its own controller address, as hamlib and the logging programs do, discards
 * them without looking further; one that keeps everything sees an unknown command for an
 * unknown address. Payload bytes are printable ASCII, so never 0xFD/0xFE.
 *
 * Staging only happens when the reply path is idle (rxbuf[0] == 0, no reply waiting, drv's
 * send/receive bits clear, byte position 0): a real command arriving meanwhile always wins,
 * and we wait for the next idle pass. That wait is bounded (CIV_IDLE_WAIT_MS); a line that
 * cannot go out in time is counted and skipped, never forced. The SD log keeps every line
 * regardless.
 *
 * This runs only from the app's coroutine, i.e. on the UI thread between civ_tx_pump runs:
 * the same thread as every real handler, so the only concurrency is the SCIF0 receive ISR,
 * and IRQs are masked for the few stores of the staging itself, as civ_tx_pump masks them.
 */
#include "probe.h"

#include "hb/app.h"
#include "hb/input.h"

/* notes/kernel-rtos.md, "CI-V reply staging" (1.42, byte-verified 2026-09-25). */
#define CIV_RXBUF       ((volatile uint8_t *)HB_ADDR_probe_CIV_RXBUF)
#define CIV_REPLY       0x66            /* staged reply, <= 100 bytes, FD-terminated */
#define CIV_READY       0xca            /* reply-ready flag */
#define CIV_DRV         (*(volatile uint8_t *)HB_ADDR_probe_CIV_DRV)
#define CIV_DRV_POS     (*(volatile uint8_t *)HB_ADDR_probe_CIV_DRV_POS)
#define CIV_OWN_ADDR    (*(volatile uint8_t *)HB_ADDR_probe_CIV_OWN_ADDRESS)

#define CIV_PROBE_TO    0xF0
#define CIV_PROBE_CMD   0x7F
#define CIV_CHUNK       88              /* text bytes per frame: 3 + 2 + 88 + FD = 94 <= 100 */
#define CIV_IDLE_WAIT_MS 2000

bool g_civ_enabled = true;
uint32_t g_civ_frames, g_civ_skipped;

static uint8_t g_frame_seq;

static bool civ_idle(void)
{
    return CIV_RXBUF[0] == 0 && CIV_RXBUF[CIV_READY] == 0 && (CIV_DRV & 0x78) == 0
           && CIV_DRV_POS == 0;
}

/* Stage one frame if the path is idle; false if something else holds it. */
static bool try_stage(uint8_t kind, const char *text, int n)
{
    bool ok = false;
    __asm__ volatile("cpsid i" ::: "memory");
    if (civ_idle()) {
        volatile uint8_t *p = CIV_RXBUF + CIV_REPLY;
        *p++ = CIV_PROBE_TO;
        *p++ = CIV_OWN_ADDR;
        *p++ = CIV_PROBE_CMD;
        *p++ = kind;
        *p++ = (uint8_t)(0x30 + (g_frame_seq & 0x3f));
        for (int i = 0; i < n; i++)
            *p++ = (uint8_t)text[i];
        *p = 0xFD;
        CIV_RXBUF[CIV_READY] = 1;
        CIV_DRV |= 0x40;                /* last: the pump may take it from now on */
        ok = true;
    }
    __asm__ volatile("cpsie i" ::: "memory");
    return ok;
}

static uint32_t g_wait_start;
static bool idle_or_timeout(void *arg)
{
    (void)arg;
    return civ_idle() || hb_millis() - g_wait_start > CIV_IDLE_WAIT_MS;
}

/* Send one line (no CR/LF) as one or more frames: 'C' frames carry the start and middle of a
 * long line, the 'L' frame its end. */
void civ_send_line(const char *s, int len)
{
    if (!g_civ_enabled)
        return;
    int off = 0;
    do {
        int n = len - off > CIV_CHUNK ? CIV_CHUNK : len - off;
        uint8_t kind = off + n < len ? 'C' : 'L';
        g_wait_start = hb_millis();
        for (;;) {
            if (try_stage(kind, s + off, n))
                break;
            if (hb_millis() - g_wait_start > CIV_IDLE_WAIT_MS) {
                g_civ_skipped++;
                return;                 /* the rest of this line is dropped with it */
            }
            hb_wait_until(idle_or_timeout, 0);
        }
        g_frame_seq++;
        g_civ_frames++;
        off += n;
    } while (off < len);
}
