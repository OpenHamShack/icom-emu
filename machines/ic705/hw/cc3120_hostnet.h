/*
 * Opt-in IPv4 SimpleLink socket bridge. Kept next to cc3120.c because these are SPI
 * protocol operations, not a QEMU network card. No host Wi-Fi or guest IP routing.
 *
 * Readiness uses main-loop fd handlers, removed as soon as they fire; completions and
 * deadlines use QEMU_CLOCK_VIRTUAL. An unread socket therefore cannot spin the host.
 * Each distinct host source IPv4 gets an invented .100+ address on the current guest
 * subnet. Ports are unchanged on peers; only local binds get port-offset. This also
 * lets a control login advertise the same peer's serial/audio ports in its payload.
 * No outgoing destination is usable until that host peer has contacted the module.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

static void cc3120_host_watch(IC705Cc3120State *s);

/* SimpleLink's BSD-like error namespace is independent of the host's errno values. */
static int cc3120_host_error(void)
{
    switch (errno) {
    case EAGAIN: return -11;
    case EBADF: return -9;
    case EINVAL: return -22;
    case EADDRINUSE: return -98;
    case ECONNREFUSED: return -111;
    case ENOTCONN: return -107;
    case ETIMEDOUT: return -110;
    case EMSGSIZE: return -90;
    case EMFILE: return -24;
    case EPIPE: return -32;
    default: return -1;
    }
}

static void cc3120_host_reply(IC705Cc3120State *s, uint16_t op, int status, unsigned sd)
{
    uint8_t r[4] = { 0, 0, sd, 0 };

    put16(r, status);
    cc3120_send(s, op, r, sizeof(r), REPLY_DELAY_NS);
}

static void cc3120_host_close(Cc3120Socket *sk)
{
    if (sk->fd >= 0) {
        qemu_set_fd_handler(sk->fd, NULL, NULL, NULL);
        close(sk->fd);
        sk->fd = -1;
    }
    sk->pending = 0;
    sk->rx_timeout_ns = 0;
    timer_del(sk->rx_timer);
}

static void cc3120_host_clear(IC705Cc3120State *s)
{
    for (unsigned i = 0; i < HOST_SOCKETS; i++) {
        cc3120_host_close(&s->sockets[i]);
    }
    s->selecting = false;
    s->ready_read = s->ready_write = 0;
    s->peer_count = 0;
    timer_del(s->io_timer);
}

static int cc3120_host_alloc(IC705Cc3120State *s, int fd)
{
    for (unsigned i = 0; i < HOST_SOCKETS; i++) {
        if (s->sockets[i].fd < 0) {
            s->sockets[i].fd = fd;
            return i;
        }
    }
    return -24;
}

static uint32_t cc3120_host_peer(IC705Cc3120State *s, struct in_addr addr)
{
    unsigned i;
    uint32_t subnet = s->role == ROLE_AP ? 0xc0a83b00 : 0xc0a83200;

    if (s->role == ROLE_STA && s->sta_addr_mode == ADDR_STATIC) {
        subnet = ldl_le_p(s->sta_static) & 0xffffff00;
    }
    for (i = 0; i < s->peer_count; i++) {
        if (s->peers[i].s_addr == addr.s_addr) {
            break;
        }
    }
    if (i == HOST_PEERS) {
        return 0;
    }
    if (i == s->peer_count) {
        s->peers[s->peer_count++] = addr;
    }
    return subnet | (100 + i);
}

static bool cc3120_host_destination(IC705Cc3120State *s, const uint8_t *a,
                                     struct sockaddr_in *addr)
{
    uint32_t ip = ldl_le_p(a + 8);
    unsigned peer = (ip & 255) - 100;

    memset(addr, 0, sizeof(*addr));
    addr->sin_family = AF_INET;
    addr->sin_port = htons(lduw_be_p(a + 4));
    if (peer >= s->peer_count || cc3120_host_peer(s, s->peers[peer]) != ip) {
        return false;
    }
    addr->sin_addr = s->peers[peer];
    return true;
}

static void cc3120_host_select_done(IC705Cc3120State *s)
{
    uint8_t r[8] = { 0 };
    unsigned nr = ctpop16(s->ready_read & s->select_read);
    unsigned nw = ctpop16(s->ready_write & s->select_write);

    if (!s->selecting) {
        return;
    }
    put16(r, nr + nw);
    r[2] = nr;
    r[3] = nw;
    put16(r + 4, s->ready_read & s->select_read);
    put16(r + 6, s->ready_write & s->select_write);
    s->selecting = false;
    s->ready_read = s->ready_write = 0;
    timer_del(s->select_timer);
    cc3120_host_watch(s);
    cc3120_send(s, OP_SELECT_ASYNC, r, sizeof(r), REPLY_DELAY_NS);
}

static void cc3120_host_rx_timeout(void *opaque)
{
    Cc3120Socket *sk = opaque;
    IC705Cc3120State *s = sk->owner;
    uint16_t op = sk->pending;
    uint8_t r[12] = { 0, 0, sk->sd, 2 };

    sk->pending = 0;
    if (op) {
        put16(r, -11);
        cc3120_send(s, op & ~0x8400, r, op == 0x940b ? 12 : 4, REPLY_DELAY_NS);
    }
    cc3120_host_watch(s);
}

/* Complete a pending receive/accept/connect if it can make progress now. */
static void cc3120_host_receive(Cc3120Socket *sk)
{
    IC705Cc3120State *s = sk->owner;
    struct sockaddr_in addr = { 0 };
    socklen_t alen = sizeof(addr);
    uint8_t r[12 + 1472] = { 0, 0, sk->sd, 2 };
    uint16_t op = sk->pending;
    unsigned desc = op == 0x940b || op == 0x9403 ? 12 : 4;
    int n;

    if (op == 0x9403) {
        int fd = qemu_accept(sk->fd, (struct sockaddr *)&addr, &alen);

        n = fd;
        if (fd >= 0) {
            qemu_set_blocking(fd, false, NULL);
            n = cc3120_host_alloc(s, fd);
            if (n < 0) {
                close(fd);
                errno = EMFILE;
            }
        }
    } else if (op == 0x9406) {
        int err = 0;
        socklen_t len = sizeof(err);

        n = getsockopt(sk->fd, SOL_SOCKET, SO_ERROR, &err, &len);
        if (!n && err) {
            errno = err;
            n = -1;
        }
    } else {
        n = recvfrom(sk->fd, r + desc, MIN(sk->rx_len, 1472), 0,
                     (struct sockaddr *)&addr, &alen);
    }
    if (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) {
        return;
    }
    sk->pending = 0;
    timer_del(sk->rx_timer);
    put16(r, n < 0 ? cc3120_host_error() : n);
    if (desc == 12 && n >= 0) {
        stw_be_p(r + 4, ntohs(addr.sin_port));
        stl_le_p(r + 8, cc3120_host_peer(s, addr.sin_addr));
    }
    cc3120_send(s, (op & ~OP_RESPONSE_BIT) & ~0x0400, r,
                desc + (n > 0 && (op == 0x940a || op == 0x940b) ? n : 0), REPLY_DELAY_NS);
}

static void cc3120_host_io(void *opaque)
{
    IC705Cc3120State *s = opaque;

    if (s->selecting && ((s->ready_read & s->select_read) ||
                        (s->ready_write & s->select_write))) {
        cc3120_host_select_done(s);
    }
    for (unsigned i = 0; i < HOST_SOCKETS; i++) {
        if (s->sockets[i].pending) {
            cc3120_host_receive(&s->sockets[i]);
        }
    }
    cc3120_host_watch(s);
}

static void cc3120_host_readable(void *opaque)
{
    Cc3120Socket *sk = opaque;
    IC705Cc3120State *s = sk->owner;

    s->ready_read |= 1u << sk->sd;
    qemu_set_fd_handler(sk->fd, NULL, NULL, NULL);
    timer_mod(s->io_timer, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) + REPLY_DELAY_NS);
}

static void cc3120_host_writable(void *opaque)
{
    Cc3120Socket *sk = opaque;
    IC705Cc3120State *s = sk->owner;

    s->ready_write |= 1u << sk->sd;
    qemu_set_fd_handler(sk->fd, NULL, NULL, NULL);
    timer_mod(s->io_timer, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) + REPLY_DELAY_NS);
}

static void cc3120_host_watch(IC705Cc3120State *s)
{
    for (unsigned i = 0; i < HOST_SOCKETS; i++) {
        Cc3120Socket *sk = &s->sockets[i];
        unsigned bit = 1u << i;
        bool rd = sk->pending && sk->pending != 0x9406;
        bool wr = sk->pending == 0x9406;

        if (sk->fd < 0) {
            continue;
        }
        rd |= s->selecting && (s->select_read & bit) && !(s->ready_read & bit);
        wr |= s->selecting && (s->select_write & bit) && !(s->ready_write & bit);
        qemu_set_fd_handler(sk->fd, rd ? cc3120_host_readable : NULL,
                           wr ? cc3120_host_writable : NULL, sk);
    }
}

static bool cc3120_host_command(IC705Cc3120State *s)
{
    const uint8_t *a = s->args;
    unsigned len = s->hdr[2] | s->hdr[3] << 8;
    unsigned sd = len >= 3 ? a[2] & 15 : 0;
    unsigned op = s->opcode;
    struct sockaddr_in addr = { .sin_family = AF_INET, .sin_addr = s->bind_addr };
    Cc3120Socket *sk;
    int result = 0;

    if (op < 0x9401 || op > 0x940d) {
        return false;
    }
    if (op == 0x9401) {
        int fd;

        if (len < 4 || a[0] != 2 || (a[1] != 1 && a[1] != 2)) {
            cc3120_host_reply(s, 0x1401, -97, 0);
            return true;
        }
        fd = qemu_socket(AF_INET, a[1] == 1 ? SOCK_STREAM : SOCK_DGRAM, 0);
        result = fd < 0 ? cc3120_host_error() : cc3120_host_alloc(s, fd);
        if (fd >= 0) {
            if (result < 0) {
                close(fd);
            } else {
                qemu_set_blocking(fd, false, NULL);
            }
        }
        cc3120_host_reply(s, 0x1401, result, MAX(result, 0));
        return true;
    }
    if (op == OP_SELECT) {
        if (len < 12 || s->selecting) {
            cc3120_host_reply(s, 0x1407, -22, 0);
            return true;
        }
        s->select_read = lduw_le_p(a + 4);
        s->select_write = lduw_le_p(a + 6);
        s->ready_read = s->ready_write = 0;
        /* Snapshot once per guest select, so a zero timeout still sees data that
         * was already queued. Subsequent changes use fd callbacks, never a poll timer. */
        for (unsigned i = 0; i < HOST_SOCKETS; i++) {
            unsigned bit = 1u << i;
            GPollFD pfd = { .fd = s->sockets[i].fd };

            if (!((s->select_read | s->select_write) & bit)) {
                continue;
            }
            if (pfd.fd < 0) {
                cc3120_host_reply(s, 0x1407, -9, 0);
                return true;
            }
            pfd.events = (s->select_read & bit ? G_IO_IN : 0) |
                         (s->select_write & bit ? G_IO_OUT : 0);
            g_poll(&pfd, 1, 0);
            if (pfd.revents & (G_IO_IN | G_IO_HUP | G_IO_ERR)) {
                s->ready_read |= bit;
            }
            if (pfd.revents & (G_IO_OUT | G_IO_HUP | G_IO_ERR)) {
                s->ready_write |= bit;
            }
        }
        s->selecting = true;
        cc3120_host_reply(s, 0x1407, 0, 0);
        cc3120_host_watch(s);
        if ((s->ready_read & s->select_read) || (s->ready_write & s->select_write)) {
            timer_mod(s->io_timer, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) + REPLY_DELAY_NS);
        }
        if (lduw_le_p(a + 8) != 0xffff || lduw_le_p(a + 10) != 0xffff) {
            timer_mod(s->select_timer, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) +
                      lduw_le_p(a + 10) * NANOSECONDS_PER_SECOND +
                      lduw_le_p(a + 8) * 1024 * SCALE_US + REPLY_DELAY_NS);
        }
        return true;
    }
    if (op == 0x9402 || op == 0x9403 || op == 0x9405 || op == 0x9408 || op == 0x9409) {
        sd = a[0] & 15;
    }
    sk = &s->sockets[sd];
    if (len < 4 || sk->fd < 0) {
        cc3120_host_reply(s, op & ~OP_RESPONSE_BIT, -9, sd);
        return true;
    }
    switch (op) {
    case 0x9402:
        cc3120_host_close(sk);
        break;
    case 0x9404: {
        unsigned port = len >= 12 ? lduw_be_p(a + 4) : 65536;

        if (port && (port > 65535 || s->port_offset > 65535 - port)) {
            result = -22;
            break;
        }
        addr.sin_port = htons(port ? port + s->port_offset : 0);
        result = bind(sk->fd, (struct sockaddr *)&addr, sizeof(addr));
        if (result < 0) {
            result = cc3120_host_error();
        }
        break;
    }
    case 0x9405:
        result = listen(sk->fd, a[1]);
        if (result < 0) {
            result = cc3120_host_error();
        }
        break;
    case 0x9408:
        /* RCVTIMEO is implemented in virtual time; host sockets always stay nonblocking. */
        if (a[1] == 1 && a[2] == 20 && a[3] == 8 && len >= 12) {
            sk->rx_timeout_ns = ldl_le_p(a + 4) * NANOSECONDS_PER_SECOND +
                                ldl_le_p(a + 8) * SCALE_US;
        } else {
            result = -92;
        }
        break;
    case 0x9409:
        result = -92;
        break;
    case 0x9403:
    case 0x940a:
    case 0x940b:
    case 0x9406:
        if (sk->pending) {
            result = -11;
            break;
        }
        if (op == 0x9406) {
            if (len < 12 || !cc3120_host_destination(s, a, &addr)) {
                result = -101;
                break;
            }
            result = connect(sk->fd, (struct sockaddr *)&addr, sizeof(addr));
            if (result < 0 && errno != EINPROGRESS) {
                result = cc3120_host_error();
                break;
            }
        }
        sk->pending = op;
        sk->rx_len = lduw_le_p(a);
        /* Receive operations have only an async response; accept/connect also ack. */
        if (op == 0x9403 || op == 0x9406) {
            cc3120_host_reply(s, op & ~OP_RESPONSE_BIT, 0, sd);
        }
        if (sk->rx_timeout_ns) {
            timer_mod(sk->rx_timer, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) + sk->rx_timeout_ns);
        }
        cc3120_host_watch(s);
        return true;
    case 0x940c:
    case 0x940d: {
        unsigned desc = op == 0x940d ? 12 : 4;
        unsigned n = lduw_le_p(a);

        if (len < desc || n > ARGS_KEEP - desc || n > len - desc) {
            result = -90;
        } else if (op == 0x940d && !cc3120_host_destination(s, a, &addr)) {
            result = -101;
        } else {
            result = sendto(sk->fd, a + desc, n, 0,
                            op == 0x940d ? (struct sockaddr *)&addr : NULL,
                            op == 0x940d ? sizeof(addr) : 0);
            if (result < 0) {
                result = cc3120_host_error();
            }
        }
        /* SimpleLink data writes use TX-pool flow control, not a command ack. */
        if (result < 0) {
            uint8_t r[4] = { 0, 0, sd, 0 };

            put16(r, result);
            cc3120_send(s, 0x100e, r, sizeof(r), REPLY_DELAY_NS);
        }
        return true;
    }
    }
    cc3120_host_reply(s, op & ~OP_RESPONSE_BIT, result, sd);
    return true;
}
