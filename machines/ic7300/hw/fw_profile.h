/*
 * Which IC-7300 release is running, and where that release keeps the few things the board
 * models reach into (fw_profile.c says why there are any).
 */
#ifndef IC7300_FW_PROFILE_H
#define IC7300_FW_PROFILE_H

#include "qemu/osdep.h"
#include "system/memory.h"

typedef struct IC7300FwProfile {
    const char *version;          /* "1.42" */
    uint32_t version_addr;        /* "IC-7300 Ver\0" + version, in the running image */
    /* literal-pool words holding the SCIF3 (front panel) driver's pointers (frontpanel.c) */
    uint32_t scif3_frame_buf_ptr, scif3_status_ptr, scif3_desc_ptr;
    uint32_t scif5_struct_ptr;    /* literal holding the SCIF5 (DSP link) job struct (dsp.c) */
    uint32_t smeter_cal;          /* adjustment block: S0/S9/S9+60 readings (rf.c) */
    uint32_t pre_pwrk_pc;         /* where the radio waits, switched off, for POWER (tools) */
    uint32_t ui_tick;             /* the UI's 250 Hz tick byte (webpanel.py's speed) */
    /* what the DSP and FPGA identify as (fake_dsp.c's identity replies): 4+4 chars each */
    const char *dsp_tag, *fpga_tag;
} IC7300FwProfile;

/*
 * The running release's profile. Before the main image is in RAM, or for an image that
 * matches no known release, this is 1.42's (what every model was written against) and
 * `known` is false; the next call looks again.
 */
const IC7300FwProfile *ic7300_fw_profile(AddressSpace *as, bool *known);

#endif
