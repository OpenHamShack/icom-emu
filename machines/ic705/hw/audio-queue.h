/* IC-705 speaker backlog, s16le mono at 48 kHz.
 * SPDX-License-Identifier: GPL-2.0-or-later
 */
#ifndef IC705_AUDIO_QUEUE_H
#define IC705_AUDIO_QUEUE_H

#include <stdbool.h>
#include <stdint.h>
#include <string.h>

#define IC705_AUDIO_RATE 48000
#define IC705_AUDIO_BLOCK (IC705_AUDIO_RATE / 100) /* 10 ms */
#define IC705_AUDIO_QUEUE_BYTES (IC705_AUDIO_RATE * 2 * 40 / 1000)

typedef struct IC705AudioQueue {
    uint8_t data[IC705_AUDIO_QUEUE_BYTES];
    unsigned len;
} IC705AudioQueue;

/* A short write may leave the high byte of a sample at the head. Keep that
 * byte to finish the sample on the wire, then discard the oldest whole sample.
 * Everything behind that byte is at most 40 ms old in the guest's sample clock.
 */
static inline bool ic705_audio_queue_put(IC705AudioQueue *q, int16_t sample)
{
    bool dropped = q->len + 2 > sizeof(q->data);

    if (dropped) {
        unsigned keep = q->len & 1;

        memmove(q->data + keep, q->data + keep + 2, q->len - keep - 2);
        q->len -= 2;
    }
    q->data[q->len++] = (uint16_t)sample & 0xff;
    q->data[q->len++] = (uint16_t)sample >> 8;
    return dropped;
}

static inline void ic705_audio_queue_consume(IC705AudioQueue *q, unsigned bytes)
{
    q->len -= bytes;
    memmove(q->data, q->data + bytes, q->len);
}

#endif
