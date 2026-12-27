/* Line formatting and the per-window batch (see out.h).
 *
 * Lines collect in one batch buffer; probe_flush() (main.c) then hands the whole batch to the
 * CI-V side, line by line, and to the SD log as a single append. One SD append per window,
 * rather than one per line, keeps the probe's own SD traffic to one open/seek/write/close every
 * ten seconds: the card is shared with the firmware's recorder and screen capture, and every
 * file RPC queues behind theirs.
 */
#include "out.h"
#include "probe.h"

#include "hb/input.h"

size_t strlen(const char *s);
void *memcpy(void *dst, const void *src, size_t n);

static char g_line[OUT_LINE_MAX + 2];
static int g_len;
static uint32_t g_seq;

char g_batch[BATCH_MAX];
uint32_t g_batch_len;
uint32_t g_batch_dropped;               /* lines that didn't fit a batch */

int fmt_u(char *dst, uint32_t v)
{
    char tmp[10];
    int n = 0, i = 0;
    do {
        tmp[n++] = (char)('0' + v % 10);
        v /= 10;
    } while (v);
    while (n)
        dst[i++] = tmp[--n];
    return i;
}

int fmt_x(char *dst, uint32_t v, int digits)
{
    for (int i = 0; i < digits; i++)
        dst[i] = "0123456789abcdef"[(v >> (4 * (digits - 1 - i))) & 0xf];
    return digits;
}

static void put(char c)
{
    if (g_len < OUT_LINE_MAX)
        g_line[g_len++] = (c >= 0x20 && c <= 0x7e) ? c : '?';
}

void out_str(const char *s)
{
    while (*s)
        put(*s++);
}

static void put_buf(const char *b, int n)
{
    for (int i = 0; i < n; i++)
        put(b[i]);
}

void out_begin(const char *tag)
{
    char num[10];
    g_len = 0;
    out_str("P ");
    put_buf(num, fmt_u(num, ++g_seq));
    put(' ');
    put_buf(num, fmt_u(num, hb_millis()));
    put(' ');
    out_str(tag);
}

static void key(const char *k)
{
    put(' ');
    out_str(k);
    put('=');
}

void out_kv_s(const char *k, const char *v)
{
    key(k);
    out_str(v);
}

void out_kv_u(const char *k, uint32_t v)
{
    char num[10];
    key(k);
    put_buf(num, fmt_u(num, v));
}

void out_kv_i(const char *k, int32_t v)
{
    char num[10];
    key(k);
    if (v < 0) {
        put('-');
        v = -v;
    }
    put_buf(num, fmt_u(num, (uint32_t)v));
}

void out_kv_x(const char *k, uint32_t v)
{
    char num[8];
    key(k);
    out_str("0x");
    put_buf(num, fmt_x(num, v, 8));
}

void out_kv_milli(const char *k, uint32_t v)
{
    char num[10];
    key(k);
    put_buf(num, fmt_u(num, v / 1000));
    put('.');
    num[0] = (char)('0' + v / 100 % 10);
    num[1] = (char)('0' + v / 10 % 10);
    num[2] = (char)('0' + v % 10);
    put_buf(num, 3);
}

void out_end(void)
{
    if (g_batch_len + (uint32_t)g_len + 2 > BATCH_MAX) {
        g_batch_dropped++;
        return;
    }
    memcpy(g_batch + g_batch_len, g_line, (size_t)g_len);
    g_batch_len += (uint32_t)g_len;
    g_batch[g_batch_len++] = '\r';      /* CRLF: the log opens cleanly in Notepad too */
    g_batch[g_batch_len++] = '\n';
}

void out_why(const char *tag, const char *text)
{
    out_begin(tag);
    out_str(".why ");
    out_str(text);
    out_end();
}

uint32_t out_lines(void)
{
    return g_seq;
}
