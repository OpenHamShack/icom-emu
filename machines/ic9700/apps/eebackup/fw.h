/* The IC-9700 v14 firmware routines and addresses EEBACKUP uses (main image, SQ6EMM 20261119v14).
 *
 * Why these exist at all: the ICAP API has no EEPROM service and its file API takes plain names in
 * three fixed folders, so an EEPROM backup into IC-9700\Backup\ needs the firmware's own routines.
 * Every one is the routine the firmware itself (or the ICAP runtime) calls for the same job, called
 * the same way, and app_main() checks fwsig.h's CRCs of their code before calling any of them.
 * The evidence for each is in README.md ("How it reads the EEPROM", "How it writes the SD card").
 * MIT license (see sdk/LICENSE for the SDK it builds on). */
#ifndef EEBACKUP_FW_H
#define EEBACKUP_FW_H
#include <stdint.h>

/* EEPROM: the cross-task read request (main @0x200529fc). It waits, IRQs masked, for the
 * firmware's one request slot at 0x20427130 to be free, posts {1, L, buf, len}, and sleeps a
 * tick at a time until the main loop (main @0x200b8f64 -> 0x20052008) has done the read with the
 * synchronous bit-bang routine (main @0x20051ce4) and freed the slot. The main loop runs the lazy
 * settings saver (0x200429b4) in the same pass, so the two never overlap. It is the entry the
 * firmware's own table at 0x202ed730 gives for "read, from a task other than the main loop". */
typedef int (*fw_ee_read_t)(uint32_t logical, void *buf, uint32_t len);
#define FW_EE_READ          0x200529fcu
#define FW_EE_REQ_SLOT      0x20427130u   /* byte: 0 free, 1 read pending, 2 write pending */

/* SD card: requests to the firmware's file-system task. Each returns a request id (> 0xff) or a
 * small error; fs_wait blocks until that request is done and turns the result into 0 or a negative
 * code. The ICAP runtime makes exactly these calls for icap_open/write/close (ICAPRT 0x207f33d0,
 * 0x207f199c, 0x207f1974), with category 0x46; the firmware's own folder creation at SD mount
 * (main @0x20059390) uses the two folder helpers below. */
typedef int (*fw_fs_open_t)(const char *path, uint32_t mode, int *handle, void *ctx36);
typedef int (*fw_fs_write_t)(int handle, const void *buf, uint32_t len, uint32_t *done);
typedef int (*fw_fs_close_t)(int handle, uint32_t zero);
typedef int (*fw_fs_wait_t)(int request, uint32_t category, uint32_t drive);
typedef int (*fw_dir_exists_t)(const char *path, void *ctx36, uint32_t zero, uint32_t drive);
typedef int (*fw_mkdir_t)(const char *path, void *ctx36, uint32_t zero);
#define FW_FS_OPEN          0x201d8b2cu
#define FW_FS_WRITE         0x201d8c34u
#define FW_FS_CLOSE         0x201d8b84u
#define FW_FS_WAIT          0x20056bccu
#define FW_DIR_EXISTS       0x20056e40u   /* opendir + closedir; 0 when the folder exists */
#define FW_MKDIR            0x20058db0u   /* mkdir; 0 on success */
#define FW_FS_MODE_WRITE    0x8601u       /* create/truncate, write: what icap_open(ICAP_O_WRITE) passes */
#define FW_SD_MOUNTED       0x205226ecu   /* word: 1 while drive C: is mounted (ICAPRT checks it) */

#endif
