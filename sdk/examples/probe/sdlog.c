/* Appending to C:\homebrew\probe.log through the firmware's own file RPCs.
 *
 * The SDK has only the read half of the file API (hb/firmware.h); the write half comes from
 * the 1.42 listing, 23 Nov 2026:
 *   - write: 0x200bc6fc, RPC 0x12, (handle, buf, len, &actual), the sibling of read 0x200bc6a4;
 *     notes/memory-map.md traced all six firmware callers.
 *   - open flags, newlib's O_ values plus 0x8000 (O_BINARY): the firmware's own file writers
 *     (0x20023f8c, 0x200242a8) create with 0x8601 = O_CREAT | O_TRUNC | O_WRONLY; the voice
 *     recorder reopens an existing file to patch its RIFF header with 2 = O_RDWR (0x2006b498),
 *     which doesn't truncate. (0x8400, the recorder's first open, fails with -5 on a file that
 *     isn't there: it is O_TRUNC without O_CREAT, so the recorder must make the file first.)
 * So: find the file's size in the directory listing, open it with 2 (or create it with 0x8601
 * when it is not there), seek to the end, write, close. A probe started again carries on the
 * same log; each start begins with a "start" line.
 *
 * This is one of the probe's two deliberate writes (the other is CI-V, civ_out.c), and it only
 * ever touches this one file in \homebrew\: the path is a constant.
 */
#include "probe.h"

#include "hb/firmware.h"

#define fw_file_seek    FW_FN(HB_ADDR_fw_file_seek, int, (int handle, uint32_t offset, int zero, int32_t *actual))

#define OPEN_WRITE      2               /* O_RDWR: an existing file, kept */
#define OPEN_CREATE     0x8601          /* O_BINARY | O_TRUNC | O_CREAT | O_WRONLY */

static const char DIR_PATH[] = "C:\\homebrew";
static const char LOG_PATH[] = "C:\\homebrew\\probe.log";
static const char LOG_NAME[] = "PROBE.LOG";     /* as the listing shows it (8.3, upper case) */

uint32_t g_sd_appends, g_sd_failures, g_sd_bytes;
int32_t g_sd_last_rc;                   /* first failure's return code and step, reported in */
uint32_t g_sd_fail_step;                /* the exit line: 1 create, 2 open, 3 seek, 4 write, 5 close */
uint32_t g_sd_size;                     /* where the next append goes */
static bool g_sd_known;

static bool same_name(const char *a, const char *b)
{
    for (; *a || *b; a++, b++) {
        char x = *a >= 'a' && *a <= 'z' ? *a - 32 : *a;
        if (x != *b)
            return false;
    }
    return true;
}

/* The log's current size from the directory, or false if it isn't there. */
static bool find_size(uint32_t *size)
{
    int dir;
    uint8_t scratch[36];
    if (fw_rpc_wait(fw_dir_open(DIR_PATH, &dir, scratch), FW_RPC_ERR_SELECT) != 0)
        return false;
    bool found = false;
    char name[0x14];
    struct fw_dirent d = {0};
    for (int guard = 0; guard < 512 && !found; guard++) {
        d.name = name;
        d.name_len = sizeof name;
        d.pos = d.next_pos;
        if (fw_rpc_wait(fw_dir_read(dir, &d), FW_RPC_ERR_SELECT) != 0)
            break;
        name[sizeof name - 1] = 0;
        if (d.kind == FW_DIRENT_FILE && same_name(name, LOG_NAME)) {
            *size = d.size;
            found = true;
        }
    }
    fw_rpc_wait(fw_dir_close(dir), FW_RPC_ERR_SELECT);
    return found;
}

static bool fail(uint32_t step, int rc)
{
    g_sd_failures++;
    if (!g_sd_fail_step) {
        g_sd_fail_step = step;
        g_sd_last_rc = rc;
    }
    return false;
}

bool sdlog_append(const char *buf, uint32_t len)
{
    uint8_t scratch[36];
    int h, rc;
    int32_t actual = 0;

    if (!g_sd_known) {
        g_sd_known = true;
        if (!find_size(&g_sd_size))
            g_sd_size = 0;
        else
            goto exists;
        rc = fw_rpc_wait(fw_file_open(LOG_PATH, OPEN_CREATE, &h, scratch), FW_RPC_ERR_SELECT);
        if (rc != 0) {
            g_sd_known = false;         /* no card yet, perhaps: try again next window */
            return fail(1, rc);
        }
        goto opened;
    }
exists:
    rc = fw_rpc_wait(fw_file_open(LOG_PATH, OPEN_WRITE, &h, scratch), FW_RPC_ERR_SELECT);
    if (rc != 0) {
        g_sd_known = false;             /* the card was changed? look again next time */
        return fail(2, rc);
    }
    if (g_sd_size) {
        rc = fw_rpc_wait(fw_file_seek(h, g_sd_size, 0, &actual), FW_RPC_ERR_SELECT);
        if (rc != 0) {
            fw_rpc_wait(fw_file_close(h, 0), FW_RPC_ERR_SELECT);
            return fail(3, rc);
        }
    }
opened:
    actual = 0;
    rc = fw_rpc_wait(fw_file_write(h, buf, len, &actual), FW_RPC_ERR_SELECT);
    int rc_close = fw_rpc_wait(fw_file_close(h, 0), FW_RPC_ERR_SELECT);
    if (rc != 0 || actual != (int32_t)len)
        return fail(4, rc ? rc : (int)actual);
    if (rc_close != 0)
        return fail(5, rc_close);
    g_sd_size += len;
    g_sd_bytes += len;
    g_sd_appends++;
    return true;
}
