/*
 * IC-705 SSIF audio peer (audio.c).
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#ifndef IC705_AUDIO_H
#define IC705_AUDIO_H

#include "chardev/char.h"

#define TYPE_IC705_AUDIO "ic705-audio"

/* Optional speaker stream; raw s16le mono, one sample per 48 kHz SSIF0 frame. */
void ic705_audio_attach_output(Object *audio, Chardev *chr);
void ic705_audio_set_gain_word(Object *audio, uint32_t word);
void ic705_audio_set_rx_open(Object *audio, bool open);
void ic705_audio_reset_output(Object *audio);

/* Give SSIF3's right slot (the band scope stream) a word source; NULL for silence. */
void ic705_audio_set_scope(Object *audio, uint32_t (*word)(void *opaque), void *opaque);

/* The carriers the IF DSP model has in the passband: beat frequencies and input levels.
 * Played as receive audio while "af" is "band". */
#define IC705_MAX_CARRIERS 8
void ic705_audio_set_carriers(Object *audio, int n, const double *hz, const double *dbm);

/* The "af" source's level as a fraction of full scale (a tone's LEVEL, a file's peak); 0
 * for band or off. The S-meter follows it. */
double ic705_audio_af_level(Object *audio);

/* dspfpga.c: feed the IF DSP/FPGA model's band-scope stream into the audio peer. */
void ic705_dspfpga_attach_scope(DeviceState *dspfpga, Object *audio);

/*
 * The IF DSP model's raw S-meter scale (10 bits, class-1 word bits 25:16): the three points of
 * the firmware's own default HF S-meter adjustment (the record at 0x202d78f4 that a first
 * power-up writes to the EEPROM), at the service manual's S0, S9 and S9+60 input levels.
 * Between them the model is linear in dB.
 */
#define IC705_SMETER_RAW_S0     61      /* -97 dBm */
#define IC705_SMETER_RAW_S9     252     /* -73 dBm */
#define IC705_SMETER_RAW_S9P60  558     /* -13 dBm */

#endif
