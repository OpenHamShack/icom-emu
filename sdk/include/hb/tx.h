/* Transmit: audio out through the radio's own voice-memory keyer.
 *
 * The app never keys the radio. hb_tx_begin() asks the firmware to send a voice memory, the
 * same thing tapping T1..T8 on the VOICE screen or CI-V 28 00 0n does, and the loader swaps the
 * memory's (silent) samples for the app's on their way to the modulator. So the firmware does
 * all of the keying and keeps every protection it has: band edges and the market version's
 * transmit ranges, TX inhibit, the time-out timer, SWR and temperature protection, the TX/RX
 * switching sequence. sdk/api/tx.md has the design, the alternatives and why each interlock
 * is where it is.
 *
 * The loader enforces, whatever the app does:
 *   - nothing transmits until the operator taps YES on the radio's own "arm" popup, which
 *     hb_tx_arm() raises, and that consent ends when the app exits;
 *   - one transmission lasts at most the armed max_ms (never more than HB_TX_MAX_MS);
 *   - if the app's audio runs dry for HB_TX_WATCHDOG_MS, the transmission ends;
 *   - power is capped at max_power_pct and never above the operator's RF POWER setting;
 *   - any front-panel key or a touch ends it at once, as does the app exiting or crashing.
 *
 * Audio is 8 kHz mono int16 (HB_TX_RATE), the keyer's own rate: usable up to about 3.6 kHz,
 * which covers FT8, WSPR and voice. It is pumped from the UI loop, so yield often while
 * transmitting (an app that holds the UI thread for tens of ms starves the modulator, and the
 * gap goes out as silence).
 *
 * Typical use:
 *
 *     hb_tx_params p = { .max_ms = 15000, .max_power_pct = 10, .mode = HB_TX_MODE_USB };
 *     if (hb_tx_arm(&p) != HB_TX_OK) return 0;            // operator said NO
 *     if (hb_tx_begin(&p) != HB_TX_OK) { ... refused ... }
 *     while (more audio) {
 *         n = hb_tx_write(buf, len);                       // takes what fits, never blocks
 *         if (n < 0) break;                                // TX ended (see hb_tx_status)
 *         hb_yield();
 *     }
 *     hb_tx_end();                                         // drains, then unkeys
 */
#ifndef HB_TX_H
#define HB_TX_H

#include <stddef.h>
#include <stdint.h>

#include "hb/abi.h"

#define HB_TX_RATE          8000    /* samples per second, mono int16 */
#define HB_TX_MAX_MS        20000   /* hard ceiling on one transmission */
#define HB_TX_WATCHDOG_MS   500     /* audio that runs dry this long ends the transmission */
#define HB_TX_QUEUE         4096    /* samples the loader queues ahead (512 ms) */

/* The mode the radio must already be in, by the firmware's own mode numbers (the high nibble
 * of its operating-mode byte; CI-V numbers them differently). The firmware's voice keyer sends
 * only in the voice modes and refuses the DATA modes (USB-D and so on), so for FT8 or WSPR use
 * plain USB with COMP off and TBW WIDE. The loader checks; it never changes the operator's
 * mode. */
enum {
    HB_TX_MODE_LSB = 0,
    HB_TX_MODE_USB = 1,
    HB_TX_MODE_AM  = 6,
    HB_TX_MODE_FM  = 7,
};

typedef struct hb_tx_request hb_tx_params;
typedef struct hb_tx_status hb_tx_status_t;

/* Return codes. */
#define HB_TX_OK            0
#define HB_TX_ERR_DECLINED  (-1)    /* the operator said NO, or the popup went away */
#define HB_TX_ERR_NOT_ARMED (-2)    /* hb_tx_arm() first */
#define HB_TX_ERR_PARAMS    (-3)    /* more than armed, or out of range */
#define HB_TX_ERR_MODE      (-4)    /* the radio isn't in params.mode */
#define HB_TX_ERR_BUSY      (-5)    /* already transmitting, or the radio is busy (a voice
                                       memory, a recording, another popup) */
#define HB_TX_ERR_REFUSED   (-6)    /* the firmware wouldn't transmit here: band edge, TX
                                       inhibit, a DATA mode... (status.refusal says which) */
#define HB_TX_ERR_FILE      (-7)    /* couldn't make the keyer's carrier file on the card */
#define HB_TX_ERR_ENDED     (-8)    /* hb_tx_write(): the transmission is over */

/* status.state */
enum {
    HB_TX_IDLE = 0,
    HB_TX_ARMING,                   /* the arm popup is up */
    HB_TX_STARTING,                 /* asked the firmware; RF not up yet */
    HB_TX_ON,                       /* on air */
    HB_TX_ENDING,                   /* hb_tx_end(): playing out the queue */
    HB_TX_STOPPING,                 /* stop asked; waiting for the firmware to unkey */
};

/* status.end_reason */
enum {
    HB_TX_END_NONE = 0,
    HB_TX_END_APP,                  /* hb_tx_end(), queue played out */
    HB_TX_END_DURATION,             /* reached max_ms */
    HB_TX_END_WATCHDOG,             /* the app's audio ran dry */
    HB_TX_END_KEY,                  /* a front-panel key */
    HB_TX_END_TOUCH,                /* a touch */
    HB_TX_END_FIRMWARE,             /* the firmware ended it: PTT, time-out timer, protection,
                                       a frequency change out of band... */
    HB_TX_END_REFUSED,              /* never keyed: the firmware refused or didn't key in time */
    HB_TX_END_EXIT,                 /* the app exited (or crashed) */
};

/* Show the radio's own YES/NO popup asking the operator to allow transmitting with these
 * limits, and wait for the answer. Hides the app's canvas and releases input while it is up.
 * HB_TX_OK once allowed: the consent covers this app session, up to these limits. */
int hb_tx_arm(const hb_tx_params *p);

/* Start one transmission and wait until RF is up (or it was refused). p must be within what
 * was armed. Audio may be queued with hb_tx_write() as soon as this returns. */
int hb_tx_begin(const hb_tx_params *p);

/* Queue up to n samples; returns how many were taken (0 when the queue is full), or
 * HB_TX_ERR_ENDED once the transmission is over. Never blocks. */
int hb_tx_write(const int16_t *samples, size_t n);

/* Let the queued audio play out, then unkey; returns once the radio is back in receive. Also
 * the way to wait for the end after the loader or the firmware ended a transmission (status
 * then says why). */
void hb_tx_end(void);

/* Stop at once and wait for the radio to unkey. */
void hb_tx_abort(void);

void hb_tx_status(hb_tx_status_t *s);

#endif
