/*
 * Per-release addresses for the board models that reach into the firmware's memory.
 *
 * Built 22 Nov 2026, when the older releases (1.11 to 1.41) were first booted. Most of the
 * board is modelled at the register level and does not care which release runs, but a few
 * shortcuts were taken against 1.42 and are keyed on its addresses:
 *
 *  - the front-panel and DSP responders deliver a reply by filling in the SCIF driver's own
 *    receive state, through pointers kept in literal pools (frontpanel.c, dsp.c);
 *  - the RF input seeds the S-meter calibration (rf.c). (The transmitter read RF POWER from
 *    RAM too until 2026-11-23; it now reads the DAC the firmware sets it through, sr595.c.)
 *  - the DSP's identity replies are the versions 1.42's update file installs (fake_dsp.c).
 *
 * Every release moves the first two. On 1.30, 1.42's 0x200b1c84 is the middle of an
 * unrelated function, so the DSP responder would take an instruction for its structure
 * pointer and write each reply somewhere random. And the identity is checked: 1.11 wants
 * DSP 3.09 and FPGA 3.13, so 1.42's 3.11/3.16 raises "DSP/FPGA firmware is wrong version".
 *
 * The table was made by machines/ic7300/tools/fw_profile.py, which finds each 1.42 address
 * in the other release by its surrounding code and takes the DSP Program's tag from the
 * update file's own DSP image (its docstring has the details); a new address belongs there
 * and here together. Choosing at run time, from the version string the running image
 * carries, needs nothing from whoever starts the machine: the panel, the tests and the Mac
 * app all pass a flash image and nothing else, and an SD-card firmware update changes the
 * release under a running machine. A patched image keeps its version string, so it gets its
 * release's row too.
 */
#include "qemu/osdep.h"
#include "qemu/error-report.h"

#include "fw_profile.h"

static const IC7300FwProfile profiles[] = {
    { "1.43", .version_addr = 0x20069690, .scif3_frame_buf_ptr = 0x200375a8,
      .scif3_status_ptr = 0x200375ac, .scif3_desc_ptr = 0x200375b0,
      .scif5_struct_ptr = 0x200b1ca0, .smeter_cal = 0x203dee04,
      .pre_pwrk_pc = 0x20029b18, .ui_tick = 0x203fc60f,
      .dsp_tag = "31101070", .fpga_tag = "31601130" },
    { "1.42", .version_addr = 0x20069674, .scif3_frame_buf_ptr = 0x20037584,
      .scif3_status_ptr = 0x20037588, .scif3_desc_ptr = 0x2003758c,
      .scif5_struct_ptr = 0x200b1c84, .smeter_cal = 0x203dee04,
      .pre_pwrk_pc = 0x20029b18, .ui_tick = 0x203fc60f,
      .dsp_tag = "31101070", .fpga_tag = "31601130" },
    { "1.41", .version_addr = 0x20069014, .scif3_frame_buf_ptr = 0x20037324,
      .scif3_status_ptr = 0x20037328, .scif3_desc_ptr = 0x2003732c,
      .scif5_struct_ptr = 0x200b14c8, .smeter_cal = 0x203dee04,
      .pre_pwrk_pc = 0x20029874, .ui_tick = 0x203fc60f,
      .dsp_tag = "31101070", .fpga_tag = "31601130" },
    { "1.40", .version_addr = 0x20068e78, .scif3_frame_buf_ptr = 0x200371f0,
      .scif3_status_ptr = 0x200371f4, .scif3_desc_ptr = 0x200371f8,
      .scif5_struct_ptr = 0x200b006c, .smeter_cal = 0x203dee04,
      .pre_pwrk_pc = 0x20029744, .ui_tick = 0x203fc60f,
      .dsp_tag = "31101070", .fpga_tag = "31601130" },
    { "1.30", .version_addr = 0x2006184c, .scif3_frame_buf_ptr = 0x20035580,
      .scif3_status_ptr = 0x20035584, .scif3_desc_ptr = 0x20035588,
      .scif5_struct_ptr = 0x200a4ea8, .smeter_cal = 0x203dde30,
      .pre_pwrk_pc = 0x20028a84, .ui_tick = 0x203fb60f,
      .dsp_tag = "31101070", .fpga_tag = "31601130" },
    { "1.21", .version_addr = 0x2006176c, .scif3_frame_buf_ptr = 0x20035514,
      .scif3_status_ptr = 0x20035518, .scif3_desc_ptr = 0x2003551c,
      .scif5_struct_ptr = 0x200a3f00, .smeter_cal = 0x203d9e30,
      .pre_pwrk_pc = 0x20028a5c, .ui_tick = 0x203f760f,
      .dsp_tag = "31101070", .fpga_tag = "31601130" },
    { "1.20", .version_addr = 0x20061588, .scif3_frame_buf_ptr = 0x20035358,
      .scif3_status_ptr = 0x2003535c, .scif3_desc_ptr = 0x20035360,
      .scif5_struct_ptr = 0x200a3d1c, .smeter_cal = 0x203d9e30,
      .pre_pwrk_pc = 0x200288d8, .ui_tick = 0x203f760f,
      .dsp_tag = "31101070", .fpga_tag = "31601130" },
    { "1.14", .version_addr = 0x20061000, .scif3_frame_buf_ptr = 0x200350d4,
      .scif3_status_ptr = 0x200350d8, .scif3_desc_ptr = 0x200350dc,
      .scif5_struct_ptr = 0x200a2790, .smeter_cal = 0x203d9e2c,
      .pre_pwrk_pc = 0x2002867c, .ui_tick = 0x203f760f,
      .dsp_tag = "31101070", .fpga_tag = "31601130" },
    /* 1.13 and older: the DSP Program and FPGA were updated with the main CPU */
    { "1.13", .version_addr = 0x20060f68, .scif3_frame_buf_ptr = 0x2003503c,
      .scif3_status_ptr = 0x20035040, .scif3_desc_ptr = 0x20035044,
      .scif5_struct_ptr = 0x200a26f8, .smeter_cal = 0x203d9e2c,
      .pre_pwrk_pc = 0x200285e4, .ui_tick = 0x203f760f,
      .dsp_tag = "31101070", .fpga_tag = "31501120" },
    { "1.12", .version_addr = 0x20060f58, .scif3_frame_buf_ptr = 0x2003502c,
      .scif3_status_ptr = 0x20035030, .scif3_desc_ptr = 0x20035034,
      .scif5_struct_ptr = 0x200a26e8, .smeter_cal = 0x203d9e2c,
      .pre_pwrk_pc = 0x200285d4, .ui_tick = 0x203f760f,
      .dsp_tag = "31001060", .fpga_tag = "31401110" },
    { "1.11", .version_addr = 0x2006102c, .scif3_frame_buf_ptr = 0x200350f0,
      .scif3_status_ptr = 0x200350f4, .scif3_desc_ptr = 0x200350f8,
      .scif5_struct_ptr = 0x200a21fc, .smeter_cal = 0x203d9e2c,
      .pre_pwrk_pc = 0x2002871c, .ui_tick = 0x203f75ef,
      .dsp_tag = "30901050", .fpga_tag = "31301100" },
};

static bool runs(AddressSpace *as, const IC7300FwProfile *p)
{
    char want[16], got[16];

    memcpy(want, "IC-7300 Ver\0", 12);
    memcpy(want + 12, p->version, 4);
    address_space_read(as, p->version_addr, MEMTXATTRS_UNSPECIFIED, got, sizeof(got));
    return memcmp(want, got, sizeof(want)) == 0;
}

const IC7300FwProfile *ic7300_fw_profile(AddressSpace *as, bool *known)
{
    /* Checking the cached row costs a 16-byte read, so a release that changes under us (an
     * SD-card update, then a reboot) is noticed, and two radios in one QEMU on different
     * releases still each get their own row (at the price of a rescan when they alternate). */
    static const IC7300FwProfile *cur;

    if (!cur || !runs(as, cur)) {
        cur = NULL;
        for (size_t i = 0; i < ARRAY_SIZE(profiles); i++) {
            if (runs(as, &profiles[i])) {
                cur = &profiles[i];
                info_report("ic7300: firmware %s", cur->version);
                break;
            }
        }
    }
    if (known) {
        *known = cur != NULL;
    }
    return cur ? cur : &profiles[0];
}
