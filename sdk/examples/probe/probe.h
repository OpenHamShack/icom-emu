/* Shared between the probe's files. */
#ifndef PROBE_H
#define PROBE_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define PROBE_VERSION   "1.0"
#define WINDOW_MS       10000u          /* one measurement window */
#define BATCH_MAX       12288u          /* text of one window's lines */

/* out.c */
extern char g_batch[BATCH_MAX];
extern uint32_t g_batch_len, g_batch_dropped;

/* civ_out.c */
extern bool g_civ_enabled;
extern uint32_t g_civ_frames, g_civ_skipped;
void civ_send_line(const char *s, int len);

/* sdlog.c */
extern uint32_t g_sd_appends, g_sd_failures, g_sd_bytes, g_sd_fail_step;
extern int32_t g_sd_last_rc;
bool sdlog_append(const char *buf, uint32_t len);

/* main.c: keep the audio drained and EXIT noticed while a slow output step waits. */
void probe_poll(void);

/* measure.c */
void measure_start(void);               /* identity, why-lines, baselines; once */
void measure_window(uint32_t ms);       /* everything that is per window */
void measure_restart_window(void);      /* discard what the sampler has counted so far */
void measure_poll(void);                /* cheap, every UI pass */
void measure_stop(void);

/* What the status page shows (measure.c keeps it current). */
struct probe_status {
    uint32_t windows;
    uint32_t cpu_hz, p0_hz;
    uint32_t idle_permille;             /* last window, 0..1000, or UINT32_MAX if unknown */
    uint32_t audio_sps;                 /* last window */
    uint32_t mem_changed;               /* bytes/pages seen to change, cumulative */
    uint32_t heap_free;
    const char *fw;                     /* main firmware version text */
};
extern struct probe_status g_st;

#endif
