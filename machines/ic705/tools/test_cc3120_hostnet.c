/* Behavioral socket tests. Real loopback sockets; a small deterministic stand-in for
 * QEMU's clock/fd APIs. Includes the bridge, never reads/asserts on its source text.
 * cc -Wall -Werror -O2 test_cc3120_hostnet.c $(pkg-config --cflags --libs glib-2.0) -o /tmp/cc3120-test
 * SPDX-License-Identifier: GPL-2.0-or-later
 */
#include <assert.h>
#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <glib.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>

#define HOST_SOCKETS 16
#define HOST_PEERS 64
#define ROLE_STA 0
#define ROLE_AP 2
#define ADDR_STATIC 4
#define ARGS_KEEP 2048
#define SCALE_US 1000LL
#define NANOSECONDS_PER_SECOND 1000000000LL
#define REPLY_DELAY_NS 100000LL
#define OP_RESPONSE_BIT 0x8000
#define OP_SELECT 0x9407
#define OP_SELECT_ASYNC 0x1007
#define QEMU_CLOCK_VIRTUAL 0

typedef struct { int64_t due; bool armed; } QEMUTimer;
typedef void IOHandler(void *);
typedef struct IC705Cc3120State IC705Cc3120State;
typedef struct {
    IC705Cc3120State *owner;
    int fd;
    unsigned sd;
    uint16_t pending, rx_len;
    int64_t rx_timeout_ns;
    QEMUTimer *rx_timer;
} Cc3120Socket;
struct IC705Cc3120State {
    uint8_t role, sta_addr_mode, sta_static[16];
    struct in_addr bind_addr, peers[HOST_PEERS];
    uint32_t port_offset;
    unsigned peer_count;
    Cc3120Socket sockets[HOST_SOCKETS];
    bool selecting;
    uint16_t select_read, select_write, ready_read, ready_write;
    QEMUTimer *io_timer, *select_timer;
    uint8_t args[ARGS_KEEP], hdr[4];
    unsigned opcode;
};
static int64_t now;
static struct { int fd; IOHandler *rd, *wr; void *opaque; } watch[HOST_SOCKETS];
static struct { uint16_t op; unsigned len; uint8_t data[2048]; } replies[32];
static unsigned reply_count;
static void put16(uint8_t *p, uint16_t n) { p[0] = n; p[1] = n >> 8; }
static void stw_be_p(uint8_t *p, uint16_t n) { p[0] = n >> 8; p[1] = n; }
static uint16_t lduw_le_p(const uint8_t *p) { return p[0] | p[1] << 8; }
static uint16_t lduw_be_p(const uint8_t *p) { return p[0] << 8 | p[1]; }
static void stl_le_p(uint8_t *p, uint32_t n) { put16(p, n); put16(p + 2, n >> 16); }
static uint32_t ldl_le_p(const uint8_t *p) { return lduw_le_p(p) | (uint32_t)lduw_le_p(p+2) << 16; }
static int ctpop16(uint16_t n) { return __builtin_popcount(n); }
static int64_t qemu_clock_get_ns(int clock) { return now; }
static void timer_mod(QEMUTimer *t, int64_t due) { t->armed = true; t->due = due; }
static void timer_del(QEMUTimer *t) { t->armed = false; }
static int qemu_socket(int domain, int type, int protocol) { return socket(domain, type, protocol); }
static int qemu_accept(int fd, struct sockaddr *a, socklen_t *n) { return accept(fd, a, n); }
static void qemu_set_blocking(int fd, bool block, void *errp) { assert(!block); assert(fcntl(fd, F_SETFL, O_NONBLOCK) == 0); }
static void qemu_set_fd_handler(int fd, IOHandler *rd, IOHandler *wr, void *opaque)
{
    unsigned i;
    for (i = 0; i < HOST_SOCKETS; i++) {
        if (watch[i].fd == fd || watch[i].fd == -1) { break; }
    }
    assert(i < HOST_SOCKETS);
    watch[i].fd = rd || wr ? fd : -1;
    watch[i].rd = rd; watch[i].wr = wr; watch[i].opaque = opaque;
}
static void cc3120_send(IC705Cc3120State *s, uint16_t op, const uint8_t *a,
                        unsigned n, int64_t delay)
{
    assert(reply_count < 32 && n <= 2048);
    replies[reply_count].op = op;
    replies[reply_count].len = n;
    memcpy(replies[reply_count++].data, a, n);
}
#include "../hw/cc3120_hostnet.h"

static void command(IC705Cc3120State *s, unsigned op, unsigned len)
{
    s->opcode = op;
    put16(s->hdr + 2, len);
    assert(cc3120_host_command(s));
}
static int sock_create(IC705Cc3120State *s, unsigned type)
{
    s->args[0] = 2; s->args[1] = type;
    command(s, 0x9401, 4);
    assert(replies[reply_count-1].op == 0x1401);
    return (int16_t)lduw_le_p(replies[reply_count-1].data);
}
static uint16_t bound_port(IC705Cc3120State *s, unsigned sd)
{
    struct sockaddr_in a;
    socklen_t len = sizeof(a);
    memset(s->args, 0, 12); s->args[2] = sd; s->args[3] = 0x20;
    command(s, 0x9404, 12);
    assert((int16_t)lduw_le_p(replies[reply_count-1].data) == 0);
    assert(getsockname(s->sockets[sd].fd, (struct sockaddr *)&a, &len) == 0);
    return ntohs(a.sin_port);
}
static void dispatch(IC705Cc3120State *s)
{
    GPollFD p[HOST_SOCKETS];
    for (unsigned i = 0; i < HOST_SOCKETS; i++) {
        p[i] = (GPollFD){ .fd = watch[i].fd, .events =
            (watch[i].rd ? G_IO_IN : 0) | (watch[i].wr ? G_IO_OUT : 0) };
    }
    assert(g_poll(p, HOST_SOCKETS, 1000) > 0);
    for (unsigned i = 0; i < HOST_SOCKETS; i++) {
        IOHandler *cb = p[i].revents & G_IO_IN ? watch[i].rd :
                        p[i].revents & G_IO_OUT ? watch[i].wr : NULL;
        void *opaque = watch[i].opaque;
        if (cb) { cb(opaque); assert(watch[i].fd == -1); }
    }
    /* fd callbacks must defer protocol completion until guest time advances. */
    assert(s->io_timer->armed && s->io_timer->due > now);
    now = s->io_timer->due;
    timer_del(s->io_timer);
    cc3120_host_io(s);
}
static void receive(IC705Cc3120State *s, unsigned sd, unsigned op)
{
    memset(s->args, 0, 12); put16(s->args, 128); s->args[2] = sd;
    command(s, op, 4);
    dispatch(s);
}
int main(void)
{
    IC705Cc3120State s = { 0 };
    QEMUTimer io = { 0 }, sel = { 0 }, rx[HOST_SOCKETS] = { 0 };
    struct sockaddr_in addr = { .sin_family = AF_INET, .sin_addr.s_addr = htonl(INADDR_LOOPBACK) };
    int client, sd;
    char buf[16];
    struct timeval timeout = { .tv_sec = 2 };
    s.bind_addr = addr.sin_addr; s.io_timer = &io; s.select_timer = &sel;
    for (unsigned i = 0; i < HOST_SOCKETS; i++) {
        watch[i].fd = -1;
        s.sockets[i] = (Cc3120Socket){ .owner = &s, .fd = -1, .sd = i, .rx_timer = &rx[i] };
    }
    sd = sock_create(&s, 2); assert(sd == 0);
    addr.sin_port = htons(bound_port(&s, sd));
    client = socket(AF_INET, SOCK_DGRAM, 0); assert(client >= 0);
    setsockopt(client, SOL_SOCKET, SO_RCVTIMEO, &timeout, sizeof(timeout));
    assert(sendto(client, "hello", 5, 0, (struct sockaddr *)&addr, sizeof(addr)) == 5);
    /* Zero-timeout select must report a datagram already waiting. */
    memset(s.args, 0, 12); s.args[0] = 1; s.args[1] = 1; put16(s.args+4, 1);
    command(&s, OP_SELECT, 12);
    assert(io.armed); now = io.due; cc3120_host_io(&s);
    assert(replies[reply_count-1].op == 0x1007);
    assert(lduw_le_p(replies[reply_count-1].data+4) == 1);
    receive(&s, sd, 0x940b);
    assert(replies[reply_count-1].op == 0x100b);
    assert(replies[reply_count-1].len == 17);
    assert(replies[reply_count-1].data[3] == 2);
    assert(!memcmp(replies[reply_count-1].data+12, "hello", 5));
    assert(ldl_le_p(replies[reply_count-1].data+8) == 0xc0a83264);
    memcpy(s.args, replies[reply_count-1].data, 12);
    put16(s.args, 5); memcpy(s.args+12, "reply", 5);
    command(&s, 0x940d, 17);
    assert(recv(client, buf, sizeof(buf), 0) == 5 && !memcmp(buf, "reply", 5));
    close(client);
    /* Empty select has one guest deadline, no host polling timer. */
    memset(s.args, 0, 12); put16(s.args+4, 1); put16(s.args+8, 195);
    command(&s, OP_SELECT, 12);
    assert(sel.armed && sel.due == now + 195 * 1024 * SCALE_US + REPLY_DELAY_NS);
    cc3120_host_select_done(&s);
    assert(lduw_le_p(replies[reply_count-1].data) == 0);
    /* Virtual receive timeout and correct async error envelope. */
    s.sockets[sd].rx_timeout_ns = 200000000;
    memset(s.args, 0, 4); put16(s.args, 128); command(&s, 0x940b, 4);
    assert(rx[sd].armed && rx[sd].due == now + 200000000);
    cc3120_host_rx_timeout(&s.sockets[sd]);
    assert(replies[reply_count-1].op == 0x100b);
    assert((int16_t)lduw_le_p(replies[reply_count-1].data) == -11);
    cc3120_host_clear(&s);
    assert(!s.peer_count && s.sockets[0].fd == -1);
    reply_count = 0;
    /* TCP listen, async accept, stream receive/send, and descriptor reuse. */
    sd = sock_create(&s, 1); assert(sd == 0);
    addr.sin_port = htons(bound_port(&s, sd));
    memset(s.args, 0, 4); s.args[1] = 1; command(&s, 0x9405, 4);
    client = socket(AF_INET, SOCK_STREAM, 0); assert(client >= 0);
    setsockopt(client, SOL_SOCKET, SO_RCVTIMEO, &timeout, sizeof(timeout));
    assert(connect(client, (struct sockaddr *)&addr, sizeof(addr)) == 0);
    memset(s.args, 0, 4); command(&s, 0x9403, 4); dispatch(&s);
    assert(replies[reply_count-1].op == 0x1003);
    assert(lduw_le_p(replies[reply_count-1].data) == 1);
    assert(send(client, "tcp", 3, 0) == 3);
    receive(&s, 1, 0x940a);
    assert(replies[reply_count-1].op == 0x100a && replies[reply_count-1].len == 7);
    assert(!memcmp(replies[reply_count-1].data+4, "tcp", 3));
    memset(s.args, 0, 4); put16(s.args, 3); s.args[2] = 1; memcpy(s.args+4, "yes", 3);
    command(&s, 0x940c, 7);
    assert(recv(client, buf, sizeof(buf), 0) == 3 && !memcmp(buf, "yes", 3));
    s.args[0] = 1; command(&s, 0x9402, 4);
    assert(sock_create(&s, 2) == 1);
    close(client); cc3120_host_clear(&s);
    /* Port offset must not wrap a guest bind onto an unrelated host service. */
    sd = sock_create(&s, 2); assert(sd == 0);
    s.port_offset = 65535;
    memset(s.args, 0, 12); s.args[3] = 0x20; stw_be_p(s.args + 4, 2);
    command(&s, 0x9404, 12);
    assert((int16_t)lduw_le_p(replies[reply_count-1].data) == -22);
    cc3120_host_clear(&s);
    /* Reject invalid domain rather than opening an unintended host family. */
    s.args[0] = 10; command(&s, 0x9401, 4);
    assert((int16_t)lduw_le_p(replies[reply_count-1].data) == -97);
    puts("PASS: UDP translation, select readiness/deadline, receive timeout, TCP accept/recv/send, close/reset");
    return 0;
}
