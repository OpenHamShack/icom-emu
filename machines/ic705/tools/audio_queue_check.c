/* Execute the speaker queue used by audio.c, without firmware or QEMU.
 * SPDX-License-Identifier: GPL-2.0-or-later
 */
#include <assert.h>
#include <stdio.h>
#include "../hw/audio-queue.h"

static unsigned sample_at(const IC705AudioQueue *q, unsigned byte)
{
    return q->data[byte] | q->data[byte + 1] << 8;
}

int main(void)
{
    IC705AudioQueue q = { 0 };
    const unsigned frames = IC705_AUDIO_QUEUE_BYTES / 2;
    unsigned drops = 0;

    /* A second of stalled output must retain only the newest 40 ms. */
    for (unsigned i = 0; i < IC705_AUDIO_RATE; i++) {
        drops += ic705_audio_queue_put(&q, i);
        assert(q.len <= sizeof(q.data));
    }
    assert(frames * 1000 / IC705_AUDIO_RATE <= 40);
    assert(q.len == frames * 2);
    assert(drops == IC705_AUDIO_RATE - frames);
    for (unsigned i = 0; i < frames; i++) {
        assert(sample_at(&q, i * 2) == IC705_AUDIO_RATE - frames + i);
    }
    puts("PASS: stalled output keeps the newest 40 ms");

    /* Complete a partially written sample, then play the newest whole ones.
     * Exercise every possible short-write length, including odd byte counts.
     */
    for (unsigned written = 1; written < frames * 2; written++) {
        unsigned keep = written & 1;

        q.len = 0;
        for (unsigned i = 0; i < frames; i++) {
            assert(!ic705_audio_queue_put(&q, 0x4000 + i));
        }
        uint8_t pending = q.data[written];
        ic705_audio_queue_consume(&q, written);
        drops = 0;
        for (unsigned i = frames; i < frames * 2; i++) {
            drops += ic705_audio_queue_put(&q, 0x4000 + i);
        }
        assert(drops == frames - written / 2);
        assert(q.len == frames * 2 - keep);
        if (keep) {
            assert(q.data[0] == pending);
        }
        for (unsigned i = 0; i < (q.len - keep) / 2; i++) {
            assert(sample_at(&q, keep + i * 2) == 0x4000 + frames + keep + i);
        }
        /* Draining the whole queue must leave it ready for a new connection. */
        ic705_audio_queue_consume(&q, q.len);
        assert(q.len == 0);
    }
    puts("PASS: every short-write length preserves s16le framing and fresh audio");
    return 0;
}
