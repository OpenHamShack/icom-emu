/* The probe's output: text lines, each sent twice, as CI-V frames (civ_out.c) and appended to
 * \homebrew\probe.log on the SD card (sdlog.c). README.md, "Reading the output", is the
 * format's specification; read_probe.py is its reader.
 *
 * A line is built in place and finished with out_end():
 *
 *     out_begin("clk");
 *     out_kv_u("cpu_hz", hz);
 *     out_end();
 *
 * which produces "P 17 52310 clk cpu_hz=400000000": the line number, the radio's millisecond
 * clock, the tag, then the fields. Only printable ASCII (0x20-0x7e) ever leaves: anything else
 * becomes '?', so no byte of a line can be mistaken for a CI-V preamble or terminator.
 */
#ifndef PROBE_OUT_H
#define PROBE_OUT_H

#include <stdint.h>

#define OUT_LINE_MAX    200

void out_begin(const char *tag);
void out_str(const char *s);                    /* raw text, no separator */
void out_kv_s(const char *key, const char *v);
void out_kv_u(const char *key, uint32_t v);
void out_kv_i(const char *key, int32_t v);
void out_kv_x(const char *key, uint32_t v);     /* 0x-prefixed, 8 digits */
void out_kv_milli(const char *key, uint32_t v_milli);  /* v/1000 with 3 decimals */
void out_end(void);

/* The "what this tells us" line for a tag: "P n ms <tag>.why <text>". */
void out_why(const char *tag, const char *text);

/* Lines finished so far, and how many the CI-V side had to drop (bus busy too long). */
uint32_t out_lines(void);

/* Small formatting helpers shared with the status page. */
int fmt_u(char *dst, uint32_t v);
int fmt_x(char *dst, uint32_t v, int digits);

#endif
