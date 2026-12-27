/*
 * The live receiver (rf.c): a socket a source process (machines/ic7300/tools/rf_bridge.py)
 * streams a real receiver's audio, signal level and spectrum into, and the hooks it drives
 * in the DSP and FPGA models. The protocol is in rf.c's file comment.
 */
#ifndef IC7300_RF_H
#define IC7300_RF_H

#include "qemu/osdep.h"

#define TYPE_IC7300_RF "ic7300-rf"

/* dsp.c: `n` s16le samples at `rate` Hz for the af/fmt sources; the S-meter's DSP reading
 * (0..1023, see fake_dsp_set_s_level); back to the tone/file sources; is the speaker
 * socket being listened to. */
void ic7300_dsp_rf_audio(DeviceState *dsp, const uint8_t *pcm, unsigned n, unsigned rate);
void ic7300_dsp_rf_level(DeviceState *dsp, int raw);
void ic7300_dsp_rf_off(DeviceState *dsp);
bool ic7300_dsp_audio_listening(DeviceState *dsp);
/* The DSP's receive settings as "key=value ..." (fake_dsp_describe), for the "dsp" line. */
void ic7300_dsp_describe(DeviceState *dsp, char *buf, size_t n);

#endif
