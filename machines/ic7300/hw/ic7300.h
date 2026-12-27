/*
 * IC-7300 board devices -- everything ic7300.c attaches to the RZ/A1H SoC that is the
 * IC-7300's own board rather than the chip. Each one is keyed on this radio's wiring or
 * firmware, so none of it may move back into hw/rza1 (see CLAUDE.md).
 */
#ifndef IC7300_H
#define IC7300_H

#include "chardev/char.h"

/* sr595.c: the serial bus on port 2 -- the 74AHC595 latches (band filters, preamp,
 * attenuator, PA low-pass filters, audio switches) and IC121, the R2A20169SA DAC. */
#define TYPE_IC7300_SR595 "ic7300-sr595"
typedef enum { IC7300_MSTB1, IC7300_MSTB2, IC7300_PSTB, IC7300_NUM_LATCHES } IC7300Latch;
#define IC7300_MSTB1_NASBS (1u << 16)    /* IC1303 QA: set while the tuner is on (dsp.c) */
/* IC121's outputs as the schematic numbers them (Ao1..Ao12) */
enum { IC7300_DAC_HFID1V = 1, IC7300_DAC_HFID2V, IC7300_DAC_DIDV, IC7300_DAC_IREFV,
       IC7300_DAC_POCV, IC7300_DAC_ICCV, IC7300_DAC_FANV, IC7300_DAC_BANV, IC7300_DAC_REFV,
       IC7300_DAC_DRIV };
/* A latch's outputs (bit 0 = QA of the chip nearest the CPU), 0 while DRESH disables them */
uint32_t ic7300_bus_latch(DeviceState *bus, IC7300Latch which);
/* A DAC channel's code, 0..255: (code + 1) / 256 of 5 V */
uint8_t ic7300_bus_dac(DeviceState *bus, int ao);

/* tuner.c: the internal antenna tuner unit on P7_1..P7_9, SCIF7 and AN6/AN7. */
#define TYPE_IC7300_TUNER "ic7300-tuner"
/*
 * One step of the RF path, from dsp.c's PA model: `fwd_w` watts forward from the PA at
 * `freq_hz` (0 W in receive). Updates the tuner's detector outputs, and returns the
 * reflection coefficient's magnitude the PA sees through the tuner (and its pad).
 */
double ic7300_tuner_rf(DeviceState *tuner, double freq_hz, double fwd_w);
/* Make the antenna a plain resistance of 50 * swr ohms on every band (dsp.c's
 * "antenna-swr", kept as the simple control it always was). */
void ic7300_tuner_set_swr(DeviceState *tuner, double swr);

/* fake_fpga.c: the band-scope FPGA, an SSI peripheral on RSPI2. */
#define TYPE_IC7300_FPGA "ic7300-fpga"

/* frontpanel.c: the RL78 front CPU behind SCIF3 -- its report, and the window's input. The
 * control socket is hw/parts/fpctl.c, with ic7300_fpctl.c naming the controls; these are
 * what it acts through (offsets and bits are the report's, see frontpanel.c). */
#define TYPE_IC7300_FRONTPANEL "ic7300-frontpanel"
void ic7300_frontpanel_key(DeviceState *fp, int off, int bit, bool down);
void ic7300_frontpanel_turn(DeviceState *fp, int off, int n);
void ic7300_frontpanel_pot(DeviceState *fp, int off, int value);
void ic7300_frontpanel_touch(DeviceState *fp, int x, int y, bool down);
void ic7300_frontpanel_report(DeviceState *fp, uint8_t out[32]);
char *ic7300_frontpanel_command(DeviceState *fp, int argc, char **argv);

/* ic7300_fpctl.c: the front-panel control socket, -chardev socket,id=fpctl,... */
void ic7300_fpctl_attach(Object *machine, Chardev *chr, DeviceState *fp, DeviceState *dsp);

/* dsp.c: the IF-DSP behind SCIF5 (command link) -- see fake_dsp.h for the model. */
#define TYPE_IC7300_DSP "ic7300-dsp"
bool ic7300_dsp_ptt(DeviceState *dsp);
bool ic7300_dsp_transmitting(DeviceState *dsp);
/* The board parts the PA model reads: the serial bus (POCV, NASBS) and the tuner. */
void ic7300_dsp_attach_board(DeviceState *dsp, DeviceState *bus, DeviceState *tuner);

#endif
