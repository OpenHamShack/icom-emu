/*
 * IC-705 WLAN module (IC1101, TI CC3120MOD) as the main CPU's SimpleLink host driver sees it:
 * present, booting when asked, answering every command, and standing in for one Wi-Fi
 * network (station) or the 705's own access point -- events only, no packets.
 *
 * Why it exists (notes/bring-up.md "WLAN module"): 705E140 runs TI's SimpleLink host driver
 * (0x2024e000-0x2025a000) in its own task. The radio's WLAN manager (0x20115e00-0x20117100)
 * hands it commands through a one-byte mailbox (0x206ba8e4) and stays busy (0x20380afa = the
 * command) until the host task has finished it. Command 21, start (0x2024f20c), loops on
 * sl_Start/sl_Stop until sl_Start reports the station role; with nothing on the bus every
 * sl_Start timed out, so the host task never came back and the manager stayed busy for good.
 * Two things wait for that manager to be idle (0x2011604c): the end of MENU > SD Card > Save
 * Setting, and the power-off sequence after a long POWER press. Both hung.
 *
 * Wiring, from the firmware (the schematic's WI_* nets agree on the signals, not the pins):
 *   - SPI: RSPI1 (0xE800D000, spi_Open 0x20251824), 8-bit frames, the RSPI's own SSL.
 *     Up to 8 bytes by programmed I/O, more by DMA with 0xFF clocked out while reading
 *     (0x202515ac). Chip select is not needed to frame the protocol, so it is ignored.
 *   - Host IRQ: GIC ID 445, edge (sl_IfRegIntHdlr 0x20251bc8). Which port pin raises it on
 *     the board is not known; the machine wires this output straight to the GIC.
 *   - nHIB on P2_1 (sl_DeviceEnable 0x20251e84 / sl_DeviceDisable 0x20251e98). P2_0 and P2_4
 *     (module reset and supply, 0x2024ee5c) are left alone: the module boots on nHIB.
 *
 * The protocol is SimpleLink's SPI framing (TI's host driver, driver.c/protocol.h; facts
 * only, no code copied):
 *   - host to module: 21 43 34 12 (sync), opcode u16, length u16, then the length rounded
 *     up to 4 bytes of arguments;
 *   - module to host: the module raises IRQ; the host writes 65 87 78 56 (CNYS) and reads
 *     BA DC CD AB (sync), opcode, length, then an 8-byte response header (TX pool count,
 *     status, max payload, two socket words) and the arguments.
 * A command's response is its opcode without bit 15 (STOP 0x8473 -> 0x0473). The host
 * reads as many argument bytes as it expects whatever the length says, so the model sends
 * no arguments and lets the reads run on into zeros: every status field reads 0, success.
 * Events: INITCOMPLETE (0x0008) with status 1, which sl_Start maps to the station role
 * (StartResponseLUT, 0x20251f18), INIT_DELAY_NS after nHIB rises; after STOP's response,
 * the STOP async event (0x0073, status 0). Everything sent and received is logged under
 * RZA1H_DEBUG=cc3120. An opcode the firmware gets wrong from this will show up there first.
 *
 * The network (24 Nov 2026, notes/wlan-trace.md): what the firmware was seen to wait for
 * when the WLAN menu connects, and nothing more. A connect (or an auto-connect from the
 * stored profile after a restart) gets the connected event and then an IPv4-acquired event
 * (an invented DHCP lease on 192.168.50.0/24, or the static address the firmware set); a
 * wrong passphrase, when "psk" is set, gets a disconnected event instead. The AP role
 * (WLAN_SET_MODE 2) is remembered across restarts like the NWP's flash would, INITCOMPLETE
 * reports it, and the AP's address follows as IPv4-acquired; "join-station" plays a phone
 * joining. RX statistics (the RSSI poll), the station-address read-back, the AP's station
 * count, scan results ("ssid"), socket numbers, select timeouts and a failing DNS lookup are
 * answered because the firmware blocks or misbehaves without them: before the select and
 * disconnect answers, the radio hung on "POWER OFF..." once it had been on a network.
 * With hostnet off sockets carry no data; opt-in host bridging is in cc3120_hostnet.h.
 *
 * Payload trace (-global ic705-cc3120.trace=on, off by default): one stderr line per message
 * in each direction with the opcode, its TI name, the length and every argument byte in hex,
 * plus one line per read saying how many bytes the host actually clocked out of it. The
 * last is how a response's expected size shows up: the host reads what it wants whatever
 * the length says. notes/wlan-trace.md is what came of it. A property rather than another
 * RZA1H_DEBUG name because a trace is asked for per run on the command line (-global), and
 * because RZA1H_DEBUG=all must not suddenly dump kilobytes of socket payload into every
 * other device's log.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include "qemu/bswap.h"
#include "hw/ssi/ssi.h"
#include "hw/core/irq.h"
#include "hw/core/qdev.h"
#include "hw/core/qdev-properties.h"
#include "qapi/error.h"
#include "qemu/module.h"
#include "qemu/timer.h"
#include "qemu/main-loop.h"
#include "qemu/host-utils.h"
#include "qemu/sockets.h"
#include "qom/object.h"

#include "rza1h_debug.h"

#define TYPE_IC705_CC3120 "ic705-cc3120"
OBJECT_DECLARE_SIMPLE_TYPE(IC705Cc3120State, IC705_CC3120)

/* A real CC3120 takes a few hundred ms from nHIB to INITCOMPLETE; the driver waits seconds
 * for it, so the exact figure only moves where in the wait the event lands. */
#define INIT_DELAY_NS   (50 * SCALE_MS)
/* Between a command's last byte and the response IRQ, and between back-to-back messages. */
#define REPLY_DELAY_NS  (100 * SCALE_US)

#define OP_INITCOMPLETE     0x0008
#define OP_STOP_COMMAND     0x8473
#define OP_STOP_ASYNC       0x0073
#define OP_DEVICE_GET       0x8466
#define OP_RESPONSE_BIT     0x8000      /* set on commands, clear on everything we send */
#define OP_WLAN_CONNECT     0x8c80
#define OP_WLAN_DISCONNECT  0x8c81
#define OP_PROFILE_ADD      0x8c83
#define OP_PROFILE_DEL      0x8c85
#define OP_POLICY_SET       0x8c86
#define OP_SCAN_RESULTS_GET 0x8c8c
#define OP_WLAN_SET_MODE    0x8cb4
#define OP_NETCFG_SET       0x8432
#define OP_NETAPP_SET       0x9c0b
#define OP_NETCFG_GET       0x8433
#define OP_RX_STAT_GET      0x8caf
#define OP_GETHOSTBYNAME    0x9c20
#define OP_GETHOSTBYNAME_ASYNC 0x1820
#define OP_SOCKET           0x9401
#define OP_SELECT           0x9407
#define OP_SELECT_ASYNC     0x1007
#define OP_STA_CONNECTED    0x0880
#define OP_STA_DISCONNECTED 0x0881
#define OP_STA_ADDED        0x082e
#define OP_IPV4_ACQUIRED    0x1825
#define OP_IP_LEASED        0x182c

/*
 * The network around the module (notes/wlan-trace.md). Delays are guest time and only
 * roughly a real association's; nothing in the firmware was seen to depend on them beyond
 * the order: connect response, then the connected event, then the IP.
 */
#define CONNECT_DELAY_NS    (300 * SCALE_MS)    /* connect to associated (or refused) */
#define DHCP_DELAY_NS       (700 * SCALE_MS)    /* associated to a DHCP lease */
#define STATIC_IP_DELAY_NS  (20 * SCALE_MS)     /* associated to a static address being up */
#define RETRY_DELAY_NS      (5 * NANOSECONDS_PER_SECOND)  /* auto-connect after a refusal */
#define AP_UP_DELAY_NS      (50 * SCALE_MS)     /* AP role INITCOMPLETE to its address */
#define DNS_FAIL_DELAY_NS   (2 * NANOSECONDS_PER_SECOND)  /* a name lookup giving up */
#define DNS_NO_RESPONSE     (-6150)             /* SL_ERROR_NET_APP_DNS_QUERY_NO_RESPONSE */

#define ROLE_STA            0                   /* WLAN_SET_MODE / sl_Start roles */
#define ROLE_AP             2
#define NETCFG_AP_STATIONS  3                   /* SL_NETCFG_AP_STATIONS_NUM_CONNECTED */
#define NETCFG_STA_ADDR     7                   /* SL_NETCFG_IPV4_STA_ADDR_MODE */
#define NETCFG_AP_ADDR      8                   /* SL_NETCFG_IPV4_AP_ADDR_MODE */
#define ADDR_STATIC         4                   /* SL_NETCFG_ADDR_STATIC */
#define DISCONNECT_USER     200                 /* SL_WLAN_DISCONNECT_USER_INITIATED */
#define ALREADY_DISCONNECTED (-2071)            /* SL_ERROR_WLAN_WIFI_ALREADY_DISCONNECTED */

enum { NET_IDLE, NET_ASSOC, NET_IP, NET_AP_UP };

/* sync + header + the longest reply we send. A socket datagram is up to 1472 bytes. */
#define MSG_MAX     2048
/* Command argument bytes kept: all of them for anything but an oversized sendto, so the
 * trace shows a whole connect or profile (SSID and key) and replies can read them. */
#define ARGS_KEEP   2048
#define QUEUE_LEN   8

typedef struct {
    uint8_t b[MSG_MAX];
    unsigned len;
} Cc3120Msg;

enum { RX_IDLE, RX_HEADER, RX_ARGS };

#define HOST_SOCKETS 16
#define HOST_PEERS 64

typedef struct {
    IC705Cc3120State *owner;
    int fd;
    unsigned sd;
    uint16_t pending;          /* RECV, RECVFROM, ACCEPT or CONNECT */
    uint16_t rx_len;
    int64_t rx_timeout_ns;
    QEMUTimer *rx_timer;
} Cc3120Socket;

struct IC705Cc3120State {
    SSIPeripheral parent_obj;
    qemu_irq irq;
    QEMUTimer *timer;
    bool awake;                 /* nHIB high */
    /* host -> module */
    uint32_t window;            /* last four MOSI bytes, newest in bits 31:24 */
    int rx_state;
    uint8_t hdr[4];
    unsigned hdr_len, args_left, args_len;
    uint8_t args[ARGS_KEEP];
    uint16_t opcode;
    /* module -> host */
    Cc3120Msg queue[QUEUE_LEN];
    unsigned q_head, q_count;
    Cc3120Msg cur;              /* the message being read, then zeros */
    unsigned cur_pos;
    bool irq_level;
    char *version;              /* "version": "FW/PHY/NWP", dotted; see cc3120_device_get */
    /* The network: "ssid" is the one network a scan finds (none if unset); "psk", if set,
     * is the only passphrase an association succeeds with; "fail-reason" is the reason code
     * a refused one is reported with. */
    char *net_ssid;
    char *net_psk;
    uint32_t fail_reason;
    QEMUTimer *net_timer;
    int net_next;               /* what net_timer does next: NET_* */
    /* What the NWP keeps in its own flash, so across hibernate: role, profile, policies,
     * address modes. A device reset forgets them. */
    uint8_t role;
    bool auto_connect;
    bool profile;
    uint8_t prof_ssid[32], prof_ssid_len, prof_key[64], prof_key_len;
    uint8_t sta_addr_mode;
    uint8_t sta_static[16];     /* SlNetCfgIpV4Args_t: Ip, Mask, Gateway, Dns, u32 each */
    uint8_t ap_addr[16];
    bool ap_addr_set;
    uint8_t dhcp_start[4];      /* the AP's DHCP server pool start, as the firmware set it */
    bool dhcp_set;
    /* Lost on hibernate. */
    bool connected;
    uint8_t conn_ssid[32], conn_ssid_len, conn_key[64], conn_key_len;
    unsigned next_sd;
    unsigned joins;             /* stations that joined the AP, for invented MACs/leases */
    int32_t rssi;               /* "rssi": dBm, what RX statistics report while connected */
    bool ap_ip_event;           /* "ap-ip-event": report the AP's own address as acquired */
    QEMUTimer *select_timer;    /* a select's timeout running out: nothing is ever readable */
    QEMUTimer *dns_timer;       /* a name lookup failing: there is nothing past the AP */
    bool hostnet;               /* opt-in: sockets on the host, never a Wi-Fi interface */
    char *hostaddr;              /* numeric IPv4 bind address, default loopback */
    uint32_t port_offset;
    struct in_addr bind_addr;
    Cc3120Socket sockets[HOST_SOCKETS];
    struct in_addr peers[HOST_PEERS];
    unsigned peer_count;
    bool selecting;
    uint16_t select_read, select_write, ready_read, ready_write;
    QEMUTimer *io_timer;         /* host readiness -> guest-time completion */
    bool trace;                 /* "trace": full-payload log of both directions on stderr */
    bool reading;               /* between CNYS and the host's next sync/CNYS */
    unsigned read_count;        /* bytes the host has clocked out since CNYS */
    uint16_t read_opcode;
    unsigned read_len;
    uint8_t ver[12];            /* FwVersion, PhyVersion, NwpVersion as sl_DeviceGet has them */
};

static void cc3120_set_irq(IC705Cc3120State *s, bool level)
{
    if (s->irq_level != level) {
        s->irq_level = level;
        qemu_set_irq(s->irq, level);
    }
}

/* Raise IRQ for the next queued message after delay_ns, if one is waiting. */
static void cc3120_schedule(IC705Cc3120State *s, int64_t delay_ns)
{
    if (s->q_count && !s->irq_level) {
        timer_mod(s->timer, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) + delay_ns);
    }
}

static void cc3120_timer(void *opaque)
{
    IC705Cc3120State *s = opaque;

    if (s->awake && s->q_count) {
        rza1h_debug("cc3120", "IRQ up for %02x%02x", s->queue[s->q_head].b[5],
                    s->queue[s->q_head].b[4]);
        cc3120_set_irq(s, true);
    }
}

static void put16(uint8_t *p, uint16_t v)
{
    p[0] = v;
    p[1] = v >> 8;
}

/* TI's names (protocol.h) for what this firmware sends or is sent, to make a trace
 * readable; anything else prints as "?". */
static const char *cc3120_opname(uint16_t op)
{
    static const struct { uint16_t op; const char *name; } names[] = {
        { 0x0008, "INITCOMPLETE" }, { 0x0073, "STOP_ASYNC" }, { 0x8473, "STOP" },
        { 0x0078, "GENERAL_ERROR_ASYNC" }, { 0x0079, "FLOW_CTRL_ASYNC" },
        { 0x8464, "EVENTMASK_SET" }, { 0x8465, "EVENTMASK_GET" },
        { 0x8466, "DEVICE_GET" }, { 0x84b7, "DEVICE_SET" },
        { 0x8432, "NETCFG_SET" }, { 0x8433, "NETCFG_GET" },
        { 0x8c80, "WLAN_CONNECT" }, { 0x8c81, "WLAN_DISCONNECT" },
        { 0x0880, "WLAN_CONNECTED_ASYNC" }, { 0x0881, "WLAN_DISCONNECTED_ASYNC" },
        { 0x082e, "WLAN_STA_ADDED_ASYNC" }, { 0x082f, "WLAN_STA_REMOVED_ASYNC" },
        { 0x8c83, "WLAN_PROFILE_ADD" }, { 0x8c84, "WLAN_PROFILE_GET" },
        { 0x8c85, "WLAN_PROFILE_DEL" }, { 0x8c86, "WLAN_POLICY_SET" },
        { 0x8c87, "WLAN_POLICY_GET" }, { 0x8c8c, "WLAN_SCAN_RESULTS_GET" },
        { 0x8c8d, "WLAN_EXT_SCAN_RESULTS_GET" }, { 0x8c8f, "WLAN_GET_STATUS" },
        { 0x8cac, "WLAN_RX_STAT_START" }, { 0x8cad, "WLAN_RX_STAT_STOP" },
        { 0x8caf, "WLAN_RX_STAT_GET" }, { 0x8cb4, "WLAN_SET_MODE" },
        { 0x8cb5, "WLAN_CFG_SET" }, { 0x8cb6, "WLAN_CFG_GET" },
        { 0x8c98, "WLAN_PROVISIONING" }, { 0x089a, "WLAN_PROVISIONING_STATUS_ASYNC" },
        { 0x08ba, "WLAN_LINK_QUALITY_ASYNC" },
        { 0x9c0a, "NETAPP_START" }, { 0x9c61, "NETAPP_STOP" },
        { 0x9c0b, "NETAPP_SET" }, { 0x9c27, "NETAPP_GET" },
        { 0x9c20, "NETAPP_GETHOSTBYNAME" }, { 0x1820, "NETAPP_GETHOSTBYNAME_ASYNC" },
        { 0x1825, "NETAPP_IPV4_ACQUIRED_ASYNC" }, { 0x1832, "NETAPP_IPV4_LOST_ASYNC" },
        { 0x1833, "NETAPP_DHCP_TIMEOUT_ASYNC" }, { 0x182c, "NETAPP_IP_LEASED_ASYNC" },
        { 0x182d, "NETAPP_IP_RELEASED_ASYNC" }, { 0x1831, "NETAPP_IP_COLLISION_ASYNC" },
        { 0x9c34, "NETAPP_MDNS_REGISTER" },
        { 0x9401, "SOCKET" }, { 0x9402, "CLOSE" }, { 0x9403, "ACCEPT" },
        { 0x1003, "ACCEPT_ASYNC" }, { 0x9404, "BIND" }, { 0x9405, "LISTEN" },
        { 0x9406, "CONNECT" }, { 0x1006, "CONNECT_ASYNC" }, { 0x9407, "SELECT" },
        { 0x1007, "SELECT_ASYNC" }, { 0x9408, "SETSOCKOPT" }, { 0x9409, "GETSOCKOPT" },
        { 0x940a, "RECV" }, { 0x100a, "RECV_ASYNC" }, { 0x940b, "RECVFROM" },
        { 0x100b, "RECVFROM_ASYNC" }, { 0x940c, "SEND" }, { 0x940d, "SENDTO" },
        { 0x100e, "TX_FAILED_ASYNC" }, { 0x100f, "SOCKET_ASYNC" },
        { 0x1010, "SOCKET_CLOSE_ASYNC" },
        { 0xa43c, "FS_OPEN" }, { 0xa43d, "FS_CLOSE" }, { 0xa440, "FS_READ" },
        { 0xa441, "FS_WRITE" }, { 0xa442, "FS_GET_INFO" }, { 0xa443, "FS_DEL" },
    };
    uint16_t cmd = op | OP_RESPONSE_BIT;

    for (unsigned i = 0; i < ARRAY_SIZE(names); i++) {
        if (names[i].op == op) {
            return names[i].name;
        }
    }
    /* A command's response: the command's name. */
    for (unsigned i = 0; i < ARRAY_SIZE(names); i++) {
        if (names[i].op == cmd) {
            return names[i].name;
        }
    }
    return "?";
}

/* One trace line: "cc3120 vt=SECONDS DIR OPCODE NAME len=LEN: hex, a space every 4 bytes".
 * dir is "H>N" (host to module) or "N>H". */
static void cc3120_trace(IC705Cc3120State *s, const char *dir, uint16_t op, unsigned len,
                         const uint8_t *data, unsigned n)
{
    g_autoptr(GString) line = NULL;

    if (!s->trace) {
        return;
    }
    line = g_string_new(NULL);
    g_string_append_printf(line, "cc3120 vt=%.6f %s %04x %s len=%u:",
                           qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) / 1e9, dir, op,
                           cc3120_opname(op), len);
    for (unsigned i = 0; i < n; i++) {
        g_string_append_printf(line, "%s%02x", i % 4 ? "" : " ", data[i]);
    }
    if (n < len && dir[0] == 'H') {
        g_string_append_printf(line, " ...(%u more not kept)", len - n);
    }
    fprintf(stderr, "%s\n", line->str);
    fflush(stderr);
}

/* A read is over (the host has started the next exchange): say how much it took. */
static void cc3120_read_done(IC705Cc3120State *s, unsigned overrun)
{
    if (s->reading && s->trace) {
        unsigned n = s->read_count > overrun ? s->read_count - overrun : 0;

        fprintf(stderr, "cc3120 vt=%.6f N>H %04x read: host clocked %u of %u bytes%s\n",
                qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) / 1e9, s->read_opcode, n, s->read_len,
                n > s->read_len ? " (the rest read as zeros)" : "");
        fflush(stderr);
    }
    s->reading = false;
}

/* Queue sync, header and args for the host; IRQ follows after delay_ns. */
static void cc3120_send(IC705Cc3120State *s, uint16_t opcode, const uint8_t *args,
                        unsigned nargs, int64_t delay_ns)
{
    static const uint8_t sync[4] = { 0xba, 0xdc, 0xcd, 0xab };      /* 0xABCDDCBA */
    Cc3120Msg *m;

    if (s->q_count == QUEUE_LEN || 16 + nargs > MSG_MAX) {
        rza1h_debug("cc3120", "queue full, dropping %04x", opcode);
        return;
    }
    m = &s->queue[(s->q_head + s->q_count++) % QUEUE_LEN];
    memset(m, 0, sizeof(*m));
    memcpy(m->b, sync, 4);
    put16(&m->b[4], opcode);
    put16(&m->b[6], 8 + nargs);         /* the length counts the 8-byte response header */
    m->b[8] = 16;                       /* TX pool count: room for the host to send */
    m->b[9] = 0;                        /* device status: not connected */
    put16(&m->b[10], 1536);             /* min/max payload */
    memcpy(&m->b[16], args, nargs);
    m->len = 16 + nargs;
    rza1h_debug("cc3120", "-> %04x, %u bytes of args", opcode, nargs);
    /* The 8-byte response header is part of what the length counts, so it is traced too. */
    cc3120_trace(s, "N>H", opcode, 8 + nargs, &m->b[8], 8 + nargs);
    cc3120_schedule(s, delay_ns);
}

/*
 * sl_DeviceGet(SL_DEVICE_GENERAL, SL_DEVICE_GENERAL_VERSION): the WLAN manager's command 5
 * (0x2024ffb0, 0x20116de8) compares FwVersion, PhyVersion and NwpVersion with the 12 bytes
 * at 0x20116b58 and shows "WLAN firmware is wrong version" when they differ. A module that
 * carries the service pack this firmware ships (the .dat's "wlan" part) reports exactly
 * those, so the model does: FW 2.0.0.0, PHY 2.2.0.7, NWP 3.17.0.4. The 8 argument bytes
 * echo the command's (set, option) with status 0 and the payload length.
 */
static void cc3120_device_get(IC705Cc3120State *s)
{
    uint8_t version[20] = { 0 };        /* ChipId (not read), FW, PHY, NWP, RomVersion+pad */
    uint8_t r[8 + sizeof(version)];

    memcpy(&version[4], s->ver, sizeof(s->ver));

    memcpy(r, s->args, 8);
    r[0] = r[1] = 0;                    /* status */
    r[6] = sizeof(version);             /* length */
    r[7] = 0;
    memcpy(&r[8], version, sizeof(version));
    cc3120_send(s, OP_DEVICE_GET & ~OP_RESPONSE_BIT, r, sizeof(r), REPLY_DELAY_NS);
}

/* 32-bit IPv4 address as the host driver keeps it: a number, 192.168.50.23 = 0xc0a83217,
 * little-endian on the wire like every other field. */
static void put_ip(uint8_t *p, uint8_t a, uint8_t b, uint8_t c, uint8_t d)
{
    stl_le_p(p, (uint32_t)a << 24 | b << 16 | c << 8 | d);
}

/* SlWlanEventConnect_t / SlWlanEventDisconnect_t: SsidLen, SsidName[32], Bssid[6], then
 * padding or the reason code. */
static void cc3120_link_event(IC705Cc3120State *s, uint16_t op, uint8_t last)
{
    /* An invented, locally administered BSSID. */
    static const uint8_t bssid[6] = { 0x02, 0x00, 0x5e, 0x10, 0x00, 0x01 };
    uint8_t e[40] = { 0 };

    e[0] = s->conn_ssid_len;
    memcpy(&e[1], s->conn_ssid, s->conn_ssid_len);
    memcpy(&e[33], bssid, 6);
    e[39] = last;
    cc3120_send(s, op, e, sizeof(e), REPLY_DELAY_NS);
}

static void cc3120_connect(IC705Cc3120State *s, const uint8_t *ssid, unsigned ssid_len,
                           const uint8_t *key, unsigned key_len, int64_t delay_ns)
{
    s->conn_ssid_len = MIN(ssid_len, sizeof(s->conn_ssid));
    memcpy(s->conn_ssid, ssid, s->conn_ssid_len);
    s->conn_key_len = MIN(key_len, sizeof(s->conn_key));
    memcpy(s->conn_key, key, s->conn_key_len);
    s->net_next = NET_ASSOC;
    timer_mod(s->net_timer, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) + delay_ns);
}

/* The station drops off its network: the event, if it was on one. */
static void cc3120_disconnect(IC705Cc3120State *s, uint8_t reason)
{
    timer_del(s->net_timer);
    s->net_next = NET_IDLE;
    if (s->connected) {
        s->connected = false;
        cc3120_link_event(s, OP_STA_DISCONNECTED, reason);
    }
}

static void cc3120_net_timer(void *opaque)
{
    IC705Cc3120State *s = opaque;
    uint8_t ip[12];
    int next = s->net_next;

    s->net_next = NET_IDLE;
    if (!s->awake) {
        return;
    }
    switch (next) {
    case NET_ASSOC:
        if (s->net_psk && *s->net_psk &&
            (strlen(s->net_psk) != s->conn_key_len ||
             memcmp(s->net_psk, s->conn_key, s->conn_key_len))) {
            /* Refused: what the NWP reports when the 4-way handshake fails. With the
             * auto-connect policy and a profile it goes on trying, as the real one does. */
            cc3120_link_event(s, OP_STA_DISCONNECTED, s->fail_reason);
            if (s->auto_connect && s->profile) {
                cc3120_connect(s, s->prof_ssid, s->prof_ssid_len, s->prof_key,
                               s->prof_key_len, RETRY_DELAY_NS);
            }
            break;
        }
        s->connected = true;
        cc3120_link_event(s, OP_STA_CONNECTED, 0);
        s->net_next = NET_IP;
        timer_mod(s->net_timer, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) +
                  (s->sta_addr_mode == ADDR_STATIC ? STATIC_IP_DELAY_NS : DHCP_DELAY_NS));
        break;
    case NET_IP:
        /* SlIpV4AcquiredAsync_t: Ip, Gateway, Dns. Static: what the firmware set. DHCP:
         * an invented lease on 192.168.50.0/24. */
        if (s->sta_addr_mode == ADDR_STATIC) {
            memcpy(&ip[0], &s->sta_static[0], 4);
            memcpy(&ip[4], &s->sta_static[8], 4);
            memcpy(&ip[8], &s->sta_static[12], 4);
        } else {
            put_ip(&ip[0], 192, 168, 50, 23);
            put_ip(&ip[4], 192, 168, 50, 1);
            put_ip(&ip[8], 192, 168, 50, 1);
        }
        cc3120_send(s, OP_IPV4_ACQUIRED, ip, sizeof(ip), REPLY_DELAY_NS);
        break;
    case NET_AP_UP:
        /* In the AP role the NWP reports its own address as acquired, as TI's AP examples
         * wait for. Unset, TI's default AP address 10.123.45.1. */
        if (s->ap_addr_set) {
            memcpy(&ip[0], &s->ap_addr[0], 4);
            memcpy(&ip[4], &s->ap_addr[8], 4);
            memcpy(&ip[8], &s->ap_addr[12], 4);
        } else {
            put_ip(&ip[0], 10, 123, 45, 1);
            put_ip(&ip[4], 10, 123, 45, 1);
            put_ip(&ip[8], 10, 123, 45, 1);
        }
        cc3120_send(s, OP_IPV4_ACQUIRED, ip, sizeof(ip), REPLY_DELAY_NS);
        break;
    }
}

/* A phone joins the AP: STA_ADDED with its MAC, then the DHCP server's lease to it. */
static void cc3120_set_join(Object *obj, bool value, Error **errp)
{
    IC705Cc3120State *s = IC705_CC3120(obj);
    uint8_t added[8] = { 0x02, 0x00, 0x5e, 0x20, 0x00, 0 };
    uint8_t lease[16];
    uint32_t ip;

    if (!value) {
        return;
    }
    if (!s->awake || s->role != ROLE_AP) {
        error_setg(errp, "ic705-cc3120: a station can only join while the module is up as AP");
        return;
    }
    added[5] = ++s->joins;
    cc3120_send(s, OP_STA_ADDED, added, sizeof(added), REPLY_DELAY_NS);
    /* SlIpLeasedAsync_t: IpAddress, LeaseTime (s), Mac[6], pad. */
    ip = s->dhcp_set ? ldl_le_p(s->dhcp_start) : ldl_le_p(s->ap_addr_set ? s->ap_addr :
                                                         (const uint8_t[4]){ 1, 45, 123, 10 }) + 1;
    stl_le_p(&lease[0], ip + s->joins - 1);
    stl_le_p(&lease[4], 24 * 3600);
    memcpy(&lease[8], added, 6);
    lease[14] = lease[15] = 0;
    cc3120_send(s, OP_IP_LEASED, lease, sizeof(lease), REPLY_DELAY_NS);
}

static bool cc3120_get_join(Object *obj, Error **errp)
{
    return false;
}

/* Scan results: the one network "ssid" names, if any (SlWlanNetworkEntry_t). */
static void cc3120_scan_results(IC705Cc3120State *s)
{
    uint8_t r[4 + 44] = { 0 };
    unsigned n = 0;

    if (s->net_ssid && *s->net_ssid && s->args[0] == 0 && s->args[1] > 0) {
        size_t len = MIN(strlen(s->net_ssid), 32);
        uint8_t *e = &r[4];

        memcpy(e, s->net_ssid, len);
        memcpy(&e[32], (const uint8_t[6]){ 0x02, 0x00, 0x5e, 0x10, 0x00, 0x01 }, 6);
        e[38] = len;
        e[39] = (uint8_t)-55;           /* RSSI, dBm */
        /* WPA2, CCMP group and pairwise cipher, PSK key management */
        put16(&e[40], 0x0400 | 0x80 | 0x08 | 2 << 11);
        e[42] = 6;                      /* channel */
        n = 1;
    }
    put16(&r[0], n);                    /* status: the number of entries */
    cc3120_send(s, OP_SCAN_RESULTS_GET & ~OP_RESPONSE_BIT, r, 4 + 44 * n, REPLY_DELAY_NS);
}

/* sl_NetCfgGet(SL_NETCFG_IPV4_STA_ADDR_MODE): the descriptor (Status, ConfigId, ConfigOpt =
 * the address mode, ConfigLen) and SlNetCfgIpV4Args_t, the address the station has now. */
static void cc3120_netcfg_get(IC705Cc3120State *s)
{
    uint8_t r[8 + 16] = { 0 };

    put16(&r[2], NETCFG_STA_ADDR);
    put16(&r[4], s->sta_addr_mode ? s->sta_addr_mode : 1);
    put16(&r[6], 16);
    if (s->sta_addr_mode == ADDR_STATIC) {
        memcpy(&r[8], s->sta_static, 16);
    } else if (s->connected) {
        put_ip(&r[8], 192, 168, 50, 23);
        put_ip(&r[12], 255, 255, 255, 0);
        put_ip(&r[16], 192, 168, 50, 1);
        put_ip(&r[20], 192, 168, 50, 1);
    }
    cc3120_send(s, OP_NETCFG_GET & ~OP_RESPONSE_BIT, r, sizeof(r), REPLY_DELAY_NS);
}

/* sl_WlanRxStatGet: SlWlanGetRxStatResponse_t (76 bytes). The firmware polls it every 5 s
 * while connected; the two average RSSIs are what a signal-strength display would use. */
static void cc3120_rx_stat(IC705Cc3120State *s)
{
    uint8_t r[76] = { 0 };
    uint32_t now_us = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) / SCALE_US;

    if (s->connected) {
        stl_le_p(&r[0], 1000);          /* valid packets */
        put16(&r[12], (uint16_t)s->rssi);   /* average data/control RSSI */
        put16(&r[14], (uint16_t)s->rssi);   /* average management RSSI */
        stl_le_p(&r[68], now_us - 5000000);
        stl_le_p(&r[72], now_us);
    }
    cc3120_send(s, OP_RX_STAT_GET & ~OP_RESPONSE_BIT, r, sizeof(r), REPLY_DELAY_NS);
}

#include "cc3120_hostnet.h"

/* Bridge off: preserve the original timeout-only network. */
static void cc3120_select_timer(void *opaque)
{
    IC705Cc3120State *s = opaque;

    if (s->awake) {
        if (s->hostnet) {
            cc3120_host_select_done(s);
        } else {
            cc3120_send(s, OP_SELECT_ASYNC, (const uint8_t[8]){ 0 }, 8, REPLY_DELAY_NS);
        }
    }
}

/* NetAppGetHostByNameIPv4AsyncResponse_t: Status, two pads, Ip0. */
static void cc3120_dns_timer(void *opaque)
{
    IC705Cc3120State *s = opaque;
    uint8_t r[8] = { 0 };

    if (s->awake) {
        put16(&r[0], (uint16_t)DNS_NO_RESPONSE);
        cc3120_send(s, OP_GETHOSTBYNAME_ASYNC, r, sizeof(r), REPLY_DELAY_NS);
    }
}

/* Remember what the firmware tells the NWP that changes how it behaves later. */
static void cc3120_note(IC705Cc3120State *s)
{
    const uint8_t *a = s->args;
    unsigned n = MIN(s->args_len, ARGS_KEEP);

    switch (s->opcode) {
    case OP_WLAN_SET_MODE:
        if (n >= 1) {
            s->role = a[0];
        }
        break;
    case OP_POLICY_SET:                 /* SlWlanPolicySetGet_t: Type, pad, Option, Len */
        if (n >= 4 && a[0] == 0x10) {
            s->auto_connect = a[2] & 1;
        }
        break;
    case OP_PROFILE_ADD:                /* SlWlanAddGetProfile_t, then SSID, then key */
        if (n >= 12 && 12u + a[2] + a[10] <= n && a[2] <= 32 && a[10] <= 64) {
            s->profile = true;
            s->prof_ssid_len = a[2];
            memcpy(s->prof_ssid, &a[12], a[2]);
            s->prof_key_len = a[10];
            memcpy(s->prof_key, &a[12 + a[2]], a[10]);
        }
        break;
    case OP_PROFILE_DEL:
        if (n >= 1 && (a[0] == 0xff || a[0] == 0)) {
            s->profile = false;
        }
        break;
    case OP_NETCFG_SET:                 /* SlNetCfgSetGet_t: Status, Id, Opt, Len; data */
        if (n >= 8 && lduw_le_p(&a[2]) == NETCFG_STA_ADDR) {
            s->sta_addr_mode = a[4];
            if (a[4] == ADDR_STATIC && n >= 24) {
                memcpy(s->sta_static, &a[8], 16);
            }
        } else if (n >= 24 && lduw_le_p(&a[2]) == NETCFG_AP_ADDR && a[4] == ADDR_STATIC) {
            memcpy(s->ap_addr, &a[8], 16);
            s->ap_addr_set = true;
        }
        break;
    case OP_NETAPP_SET:                 /* SlNetAppSetGet_t: Status, AppId, Opt, Len; data */
        /* DHCP server (2), basic option (0): lease time, pool start, pool end */
        if (n >= 20 && lduw_le_p(&a[2]) == 2 && lduw_le_p(&a[4]) == 0) {
            memcpy(s->dhcp_start, &a[12], 4);
            s->dhcp_set = true;
        }
        break;
    }
}

static void cc3120_command(IC705Cc3120State *s)
{
    rza1h_debug("cc3120", "<- command %04x, %u bytes", s->opcode, s->hdr[2] | s->hdr[3] << 8);
    cc3120_trace(s, "H>N", s->opcode, s->hdr[2] | s->hdr[3] << 8, s->args,
                 MIN(MIN(s->args_len, ARGS_KEEP), (unsigned)(s->hdr[2] | s->hdr[3] << 8)));
    if (!(s->opcode & OP_RESPONSE_BIT)) {
        return;                         /* not a command; nothing to answer */
    }
    if (s->opcode == OP_DEVICE_GET && s->args_len >= 8 && s->args[4] == 12) {
        cc3120_device_get(s);
        return;
    }
    if (s->hostnet && cc3120_host_command(s)) {
        return;
    }
    cc3120_note(s);
    switch (s->opcode) {
    case OP_SCAN_RESULTS_GET:
        cc3120_scan_results(s);
        return;
    case OP_RX_STAT_GET:
        cc3120_rx_stat(s);
        return;
    case OP_NETCFG_GET:
        if (s->args_len >= 8 && lduw_le_p(&s->args[2]) == NETCFG_STA_ADDR) {
            cc3120_netcfg_get(s);
            return;
        }
        if (s->args_len >= 8 && lduw_le_p(&s->args[2]) == NETCFG_AP_STATIONS) {
            /* Polled every 5 s in the AP role: how many stations are on the AP. */
            uint8_t r[12] = { 0 };

            put16(&r[2], NETCFG_AP_STATIONS);
            put16(&r[6], 1);
            r[8] = s->role == ROLE_AP ? s->joins : 0;
            cc3120_send(s, s->opcode & ~OP_RESPONSE_BIT, r, sizeof(r), REPLY_DELAY_NS);
            return;
        }
        break;
    case OP_WLAN_DISCONNECT:
        /* Not on a network: the NWP says so instead of succeeding. The firmware's power-off
         * (after an NWP restart that dropped the link) waits for a disconnected event when
         * this returns 0, and none comes: the radio hung on "POWER OFF...". */
        if (!s->connected) {
            uint8_t r[4] = { 0 };

            timer_del(s->net_timer);
            s->net_next = NET_IDLE;
            put16(r, (uint16_t)ALREADY_DISCONNECTED);
            cc3120_send(s, s->opcode & ~OP_RESPONSE_BIT, r, sizeof(r), REPLY_DELAY_NS);
            return;
        }
        break;
    case OP_SOCKET: {
        /* SlSocketResponse_t: StatusOrLen (the descriptor), Sd, pad. Numbered from 0 as
         * the NWP does, so binds and closes say which socket they are for. */
        uint8_t r[4] = { s->next_sd, 0, s->next_sd, 0 };

        s->next_sd++;
        cc3120_send(s, s->opcode & ~OP_RESPONSE_BIT, r, sizeof(r), REPLY_DELAY_NS);
        return;
    }
    }
    cc3120_send(s, s->opcode & ~OP_RESPONSE_BIT, NULL, 0, REPLY_DELAY_NS);
    switch (s->opcode) {
    case OP_WLAN_CONNECT:               /* SlWlanConnectCommon_t (9 bytes), SSID, key */
        if (s->args_len >= 9 && 9u + s->args[1] + s->args[8] <= MIN(s->args_len, ARGS_KEEP)) {
            cc3120_disconnect(s, DISCONNECT_USER);
            cc3120_connect(s, &s->args[9], s->args[1], &s->args[9 + s->args[1]], s->args[8],
                           CONNECT_DELAY_NS);
        }
        break;
    case OP_WLAN_DISCONNECT:
        cc3120_disconnect(s, DISCONNECT_USER);
        break;
    case OP_SELECT:
        /* SlSelectCommand_t: Nfds, counts, pad, ReadFds, WriteFds, tv_usec (in 1024 us
         * units, as the host driver shifts it), tv_sec; 0xffff/0xffff is no timeout. Nothing
         * is ever ready, so the async answer comes when the timeout runs out. */
        if (s->args_len >= 12) {
            uint16_t usec = lduw_le_p(&s->args[8]), sec = lduw_le_p(&s->args[10]);

            if (usec != 0xffff || sec != 0xffff) {
                timer_mod(s->select_timer, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) +
                          sec * NANOSECONDS_PER_SECOND + usec * 1024 * SCALE_US);
            }
        }
        break;
    case OP_GETHOSTBYNAME:
        timer_mod(s->dns_timer, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) + DNS_FAIL_DELAY_NS);
        break;
    case OP_PROFILE_ADD:
        /* With the auto-connect policy on, a new profile is tried straight away. */
        if (s->auto_connect && s->profile && s->role == ROLE_STA && !s->connected &&
            s->net_next == NET_IDLE) {
            cc3120_connect(s, s->prof_ssid, s->prof_ssid_len, s->prof_key, s->prof_key_len,
                           CONNECT_DELAY_NS);
        }
        break;
    }
    if (s->opcode == OP_STOP_COMMAND) {
        /* sl_Stop waits for this after the response; status 0 = stopped. */
        cc3120_send(s, OP_STOP_ASYNC, (const uint8_t[4]){ 0 }, 4, REPLY_DELAY_NS);
    }
}

static uint32_t cc3120_transfer(SSIPeripheral *dev, uint32_t mosi)
{
    IC705Cc3120State *s = IC705_CC3120(dev);
    uint8_t b = mosi, miso = 0;

    if (!s->awake) {
        return 0xff;
    }
    if (s->cur_pos < s->cur.len) {
        miso = s->cur.b[s->cur_pos++];
    }

    switch (s->rx_state) {
    case RX_HEADER:
        s->hdr[s->hdr_len++] = b;
        if (s->hdr_len == 4) {
            s->opcode = s->hdr[0] | s->hdr[1] << 8;
            s->args_left = ROUND_UP(s->hdr[2] | s->hdr[3] << 8, 4);
            s->args_len = 0;
            s->rx_state = s->args_left ? RX_ARGS : RX_IDLE;
            if (!s->args_left) {
                cc3120_command(s);
            }
        }
        return miso;
    case RX_ARGS:
        if (s->args_len < ARGS_KEEP) {
            s->args[s->args_len] = b;
        }
        s->args_len++;
        if (!--s->args_left) {
            s->rx_state = RX_IDLE;
            cc3120_command(s);
        }
        return miso;
    }

    s->window = (s->window >> 8) | (uint32_t)b << 24;
    s->read_count++;
    if (s->window == 0x12344321) {              /* 21 43 34 12: a command follows */
        cc3120_read_done(s, 4);
        s->rx_state = RX_HEADER;
        s->hdr_len = 0;
        s->window = 0;
    } else if (s->window == 0x56788765) {       /* 65 87 78 56: the host starts a read */
        s->window = 0;
        cc3120_read_done(s, 4);
        cc3120_set_irq(s, false);
        if (s->q_count) {
            rza1h_debug("cc3120", "host reads %02x%02x", s->queue[s->q_head].b[5],
                        s->queue[s->q_head].b[4]);
            s->cur = s->queue[s->q_head];
            s->q_head = (s->q_head + 1) % QUEUE_LEN;
            s->q_count--;
        } else {
            rza1h_debug("cc3120", "read with nothing queued");
            s->cur.len = 0;
        }
        s->cur_pos = 0;
        s->reading = true;
        s->read_count = 0;
        s->read_opcode = s->cur.len ? s->cur.b[4] | s->cur.b[5] << 8 : 0;
        s->read_len = s->cur.len;
        /* The host only starts the next read after finishing this one, so the next IRQ
         * may go up now. */
        cc3120_schedule(s, REPLY_DELAY_NS);
    }
    return miso;
}

static void cc3120_hibernate(IC705Cc3120State *s)
{
    if (s->hostnet) {
        cc3120_host_clear(s);
    }
    timer_del(s->timer);
    s->q_head = s->q_count = 0;
    s->cur.len = s->cur_pos = 0;
    s->rx_state = RX_IDLE;
    s->window = 0;
    s->reading = false;
    cc3120_set_irq(s, false);
    timer_del(s->net_timer);
    timer_del(s->select_timer);
    timer_del(s->dns_timer);
    s->net_next = NET_IDLE;
    s->connected = false;
    s->next_sd = 0;
    s->joins = 0;
}

static void cc3120_nhib(void *opaque, int n, int level)
{
    IC705Cc3120State *s = opaque;

    if (!!level == s->awake) {
        return;
    }
    s->awake = level;
    rza1h_debug("cc3120", "nHIB %s", level ? "high: booting" : "low: hibernate");
    cc3120_hibernate(s);
    if (s->awake) {
        /* Status 1: the station role (sl_Start returns 0); 3: AP (sl_Start returns 2), the
         * role the last WLAN_SET_MODE chose. ChipId and MoreData are not read by anything
         * the firmware does with the result. */
        cc3120_send(s, OP_INITCOMPLETE, (const uint8_t[12]){ s->role == ROLE_AP ? 3 : 1 }, 12,
                    INIT_DELAY_NS);
        if (s->role == ROLE_AP && s->ap_ip_event) {
            s->net_next = NET_AP_UP;
            timer_mod(s->net_timer, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) + INIT_DELAY_NS +
                      AP_UP_DELAY_NS);
        } else if (s->auto_connect && s->profile) {
            cc3120_connect(s, s->prof_ssid, s->prof_ssid_len, s->prof_key, s->prof_key_len,
                           INIT_DELAY_NS + CONNECT_DELAY_NS);
        }
    }
}

static void cc3120_realize(SSIPeripheral *dev, Error **errp)
{
    IC705Cc3120State *s = IC705_CC3120(dev);
    /* 705E140's service pack. Releases up to 1.12 ship an older one and compare against
     * FW 2.0.0.0, PHY 2.2.0.6, NWP 3.11.1.0 (the same as Icom's release notes list), so the
     * launcher passes what the release expects (build_flash.py finds the table in the main
     * image); unset keeps this. */
    g_auto(GStrv) part = g_strsplit(s->version ? s->version : "2.0.0.0/2.2.0.7/3.17.0.4",
                                    "/", -1);

    for (int i = 0; i < 3; i++) {
        unsigned v[4];
        char end;

        if (!part[i] || sscanf(part[i], "%u.%u.%u.%u%c", &v[0], &v[1], &v[2], &v[3], &end) != 4 ||
            v[0] > 255 || v[1] > 255 || v[2] > 255 || v[3] > 255) {
            error_setg(errp, "ic705-cc3120: version must be FW/PHY/NWP, each a.b.c.d, not '%s'",
                       s->version);
            return;
        }
        for (int j = 0; j < 4; j++) {
            s->ver[i * 4 + j] = v[j];
        }
    }
    if (s->hostnet && !inet_aton(s->hostaddr ? s->hostaddr : "127.0.0.1", &s->bind_addr)) {
        error_setg(errp, "ic705-cc3120: hostaddr must be numeric IPv4");
        return;
    }
    s->io_timer = timer_new_ns(QEMU_CLOCK_VIRTUAL, cc3120_host_io, s);
    for (unsigned i = 0; i < HOST_SOCKETS; i++) {
        Cc3120Socket *sk = &s->sockets[i];

        sk->fd = -1;
        sk->sd = i;
        sk->owner = s;
        sk->rx_timer = timer_new_ns(QEMU_CLOCK_VIRTUAL, cc3120_host_rx_timeout, sk);
    }
    qdev_init_gpio_out_named(DEVICE(dev), &s->irq, "irq", 1);
    qdev_init_gpio_in_named(DEVICE(dev), cc3120_nhib, "nhib", 1);
    s->timer = timer_new_ns(QEMU_CLOCK_VIRTUAL, cc3120_timer, s);
    s->net_timer = timer_new_ns(QEMU_CLOCK_VIRTUAL, cc3120_net_timer, s);
    s->select_timer = timer_new_ns(QEMU_CLOCK_VIRTUAL, cc3120_select_timer, s);
    s->dns_timer = timer_new_ns(QEMU_CLOCK_VIRTUAL, cc3120_dns_timer, s);
}

static void cc3120_reset(DeviceState *dev)
{
    IC705Cc3120State *s = IC705_CC3120(dev);

    s->awake = false;
    cc3120_hibernate(s);
    s->role = ROLE_STA;
    s->auto_connect = s->profile = s->ap_addr_set = s->dhcp_set = false;
    s->sta_addr_mode = 0;
    s->joins = 0;
}

static const Property cc3120_props[] = {
    DEFINE_PROP_BOOL("hostnet", IC705Cc3120State, hostnet, false),
    DEFINE_PROP_STRING("hostaddr", IC705Cc3120State, hostaddr),
    DEFINE_PROP_UINT32("port-offset", IC705Cc3120State, port_offset, 1000),
    DEFINE_PROP_STRING("version", IC705Cc3120State, version),
    DEFINE_PROP_BOOL("trace", IC705Cc3120State, trace, false),
    DEFINE_PROP_STRING("ssid", IC705Cc3120State, net_ssid),
    DEFINE_PROP_STRING("psk", IC705Cc3120State, net_psk),
    /* SL_WLAN_DISCONNECT_FOURWAY_HANDSHAKE_TIMEOUT: a wrong WPA2 passphrase */
    DEFINE_PROP_UINT32("fail-reason", IC705Cc3120State, fail_reason, 15),
    DEFINE_PROP_INT32("rssi", IC705Cc3120State, rssi, -55),
    /* Off: an AP that never says its address is up, to see what the firmware needs. */
    DEFINE_PROP_BOOL("ap-ip-event", IC705Cc3120State, ap_ip_event, true),
};

static void cc3120_class_init(ObjectClass *oc, const void *data)
{
    SSIPeripheralClass *k = SSI_PERIPHERAL_CLASS(oc);

    device_class_set_props(DEVICE_CLASS(oc), cc3120_props);
    /* qom-set /machine/wlan join-station true: a phone joins the 705's access point. */
    object_class_property_add_bool(oc, "join-station", cc3120_get_join, cc3120_set_join);

    device_class_set_legacy_reset(DEVICE_CLASS(oc), cc3120_reset);
    k->realize = cc3120_realize;
    k->transfer = cc3120_transfer;
    k->cs_polarity = SSI_CS_NONE;
}

static const TypeInfo cc3120_info = {
    .name          = TYPE_IC705_CC3120,
    .parent        = TYPE_SSI_PERIPHERAL,
    .instance_size = sizeof(IC705Cc3120State),
    .class_init    = cc3120_class_init,
};

static void cc3120_register_types(void)
{
    type_register_static(&cc3120_info);
}

type_init(cc3120_register_types)
