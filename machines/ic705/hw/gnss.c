/*
 * IC-705 GPS receiver on SCIF2 (a Sony CXD5603-style GNSS module), as a SCIF peer: it
 * acknowledges every command; an optional synthetic position supplies NMEA fixes.
 *
 * What the firmware does (705E140, notes/bring-up.md "GPS module on SCIF2"): the module speaks
 * Sony's line-based GNSS command set over SCIF2 (0xE8008000). The command words sit at
 * 0x2035d6e8-0x2035d760: "GSTP" (stop), "BUP" (backup), "GNS 0x..." (constellations),
 * "ABUP 1", "PSPM 0x1", "BSSL 0x000040EF" (NMEA sentence mask), ...
 * The state machine (0x20123714, state byte 0x204996f8) sends one and then waits, in
 * 0x201235dc, for the module's reply in its 200-byte receive ring: "[GSTP] Done
" and so
 * on, matched against the table at 0x2030c0f4 (one entry per command; one entry is a bare
 * "Done", matched from its 'D'). Without a reply each wait runs out after 5000 counts of the
 * u16 at 0x20380bbc, about 5 s of guest time. Switching off sends GSTP, then BUP, so the
 * radio sat 10 s on "POWER OFF..." before it went on.
 *
 * This was first written as a Bluetooth module (ic705-bt, btmodule.c). The command set is the
 * Sony GNSS one, and machines/ic705/tools/app_run.py --gps showed it: NMEA sent on SCIF2
 * gives the radio a position fix (IO86). The IC-705's Bluetooth module is on SCIF4
 * (btmodule.c). Renamed 22 Nov 2026.
 *
 * Commands go out as "@GSTP\r" and the like. Behaviour: every line the CPU sends (ended by CR
 * or LF) is answered with "[<first word, without the @>] Done\r\n". That covers the bare
 * "Done" entry too, since the matcher skips the bracket and finds the 'D'. Replies go out one
 * byte per BYTE_NS, the next only once the CPU has taken the previous one, as hw/subcpu.c
 * does. Lines are logged under RZA1H_DEBUG=gnss. With fix=on, GGA/GSA/RMC/ZDA
 * use the RTC time source once per virtual second after a Sony start command. No fix is
 * emitted by default. An external SCIF2 chardev replaces this peer (including replies).
 *
 * At boot the firmware sends GSTP every 5 s until it is answered; without this model that
 * went on for as long as the radio ran.
 *
 * SPDX-License-Identifier: GPL-2.0-or-later
 */

#include "qemu/osdep.h"
#include <math.h>
#include "hw/core/qdev.h"
#include "hw/core/qdev-properties.h"
#include "hw/core/sysbus.h"
#include "qemu/module.h"
#include "qapi/error.h"
#include "qapi/visitor.h"
#include "system/rtc.h"
#include "qemu/timer.h"
#include "qom/object.h"

#include "rz_a1h.h"
#include "rza1h_debug.h"

#define TYPE_IC705_GNSS "ic705-gnss"
OBJECT_DECLARE_SIMPLE_TYPE(IC705GnssState, IC705_GNSS)

#define BYTE_NS     (90 * SCALE_US)     /* about 115200 baud */
#define REPLY_NS    (2 * SCALE_MS)      /* the module's own think time, not critical */
#define GNSS_LINE_MAX    64
#define TXQ_LEN     1024

struct IC705GnssState {
    SysBusDevice parent_obj;
    DeviceState *scif;
    QEMUTimer *timer, *second;
    double position[3];        /* latitude/longitude degrees, altitude metres MSL */
    bool fix, configured, running;
    char line[GNSS_LINE_MAX];
    unsigned line_len;
    uint8_t txq[TXQ_LEN];
    unsigned txq_head, txq_count;
};

static void gnss_tick(void *opaque)
{
    IC705GnssState *s = opaque;

    if (s->txq_count && s->scif && !rza1h_scif_rx_pending(s->scif)) {
        rza1h_scif_rx_push(s->scif, s->txq[s->txq_head]);
        s->txq_head = (s->txq_head + 1) % TXQ_LEN;
        s->txq_count--;
    }
    if (s->txq_count) {
        timer_mod(s->timer, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) + BYTE_NS);
    }
}

/* Queue whole records: a stalled receiver must never accumulate stale fixes or
 * receive a truncated sentence. Leave room for command replies between reports. */
static void gnss_queue(IC705GnssState *s, const char *record)
{
    size_t len = strlen(record);

    if (len > TXQ_LEN - s->txq_count) {
        return;
    }
    for (const char *p = record; *p; p++) {
        s->txq[(s->txq_head + s->txq_count++) % TXQ_LEN] = *p;
    }
    if (!timer_pending(s->timer)) {
        timer_mod(s->timer, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) + REPLY_NS);
    }
}

static void gnss_sentence(IC705GnssState *s, const char *body)
{
    unsigned checksum = 0;
    g_autofree char *line = NULL;

    for (const char *p = body; *p; p++) {
        checksum ^= (uint8_t)*p;
    }
    line = g_strdup_printf("$%s*%02X\r\n", body, checksum);
    gnss_queue(s, line);
}

/* Integer formatting avoids locale-dependent decimal separators and rounds minutes
 * before splitting degrees, including carry at e.g. 55.9999999 degrees. */
static char *gnss_coordinate(double degrees, unsigned width)
{
    int64_t units = llround(fabs(degrees) * 600000);

    return g_strdup_printf("%0*u%02u.%04u", width,
                           (unsigned)(units / 600000),
                           (unsigned)(units / 10000 % 60), (unsigned)(units % 10000));
}

static void gnss_arm(IC705GnssState *s)
{
    int64_t now = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);

    if (s->running && s->configured && s->scif) {
        timer_mod(s->second, (now / NANOSECONDS_PER_SECOND + 1) *
                             NANOSECONDS_PER_SECOND);
    } else {
        timer_del(s->second);
    }
}

static void gnss_second(void *opaque)
{
    IC705GnssState *s = opaque;
    struct tm now;
    g_autofree char *lat = gnss_coordinate(s->position[0], 2);
    g_autofree char *lon = gnss_coordinate(s->position[1], 3);
    g_autofree char *gga = NULL, *rmc = NULL, *zda = NULL;
    char hms[16];
    int64_t alt = llround(s->position[2] * 10);
    int64_t magnitude = alt < 0 ? -alt : alt;
    char ns = s->position[0] < 0 ? 'S' : 'N';
    char ew = s->position[1] < 0 ? 'W' : 'E';

    gnss_arm(s);
    if (s->txq_count) {
        return;                 /* skip this epoch if the previous one is still pending */
    }
    /* Same source as RX8130: -rtc base=...,clock=vm gives repeatable UTC. */
    qemu_get_timedate(&now, 0);
    strftime(hms, sizeof(hms), "%H%M%S.00", &now);
    gga = g_strdup_printf("GPGGA,%s,%s,%c,%s,%c,%d,%02d,0.9,%s%" PRId64
                          ".%d,M,50.0,M,,", hms, lat, ns, lon, ew,
                          s->fix ? 1 : 0, s->fix ? 8 : 0, alt < 0 ? "-" : "",
                          magnitude / 10, (int)(magnitude % 10));
    rmc = g_strdup_printf("GPRMC,%s,%c,%s,%c,%s,%c,0.0,0.0,%02d%02d%02d,,,%c",
                          hms, s->fix ? 'A' : 'V', lat, ns, lon, ew, now.tm_mday,
                          now.tm_mon + 1, now.tm_year % 100, s->fix ? 'A' : 'N');
    zda = g_strdup_printf("GPZDA,%s,%02d,%02d,%04d,00,00", hms, now.tm_mday,
                          now.tm_mon + 1, now.tm_year + 1900);
    gnss_sentence(s, gga);
    gnss_sentence(s, s->fix ?
                  "GPGSA,A,3,02,05,07,13,15,20,24,30,,,,,1.5,0.9,1.2" :
                  "GPGSA,A,1,,,,,,,,,,,,,1.5,0.9,1.2");
    gnss_sentence(s, rmc);
    gnss_sentence(s, zda);
    rza1h_debug("gnss", "%s", rmc);
}

static bool gnss_get_fix(Object *obj, Error **errp)
{
    return IC705_GNSS(obj)->fix;
}

static void gnss_set_fix(Object *obj, bool value, Error **errp)
{
    IC705GnssState *s = IC705_GNSS(obj);

    s->fix = value;
    s->configured |= value;
    gnss_arm(s);
}

static void gnss_get_position(Object *obj, Visitor *v, const char *name,
                              void *opaque, Error **errp)
{
    visit_type_number(v, name, &IC705_GNSS(obj)->position[(uintptr_t)opaque], errp);
}

static void gnss_set_position(Object *obj, Visitor *v, const char *name,
                              void *opaque, Error **errp)
{
    static const double low[] = { -90, -180, -10000 };
    static const double high[] = { 90, 180, 100000 };
    unsigned i = (uintptr_t)opaque;
    double value;

    if (!visit_type_number(v, name, &value, errp)) {
        return;
    }
    if (!isfinite(value) || value < low[i] || value > high[i]) {
        error_setg(errp, "%s must be finite and in [%g, %g]", name, low[i], high[i]);
        return;
    }
    IC705_GNSS(obj)->position[i] = value;
}

/* A byte the main CPU wrote to SCIF2. */
static void gnss_tx(Object *peer, uint8_t byte)
{
    IC705GnssState *s = IC705_GNSS(peer);

    if (byte == '\r' || byte == '\n') {
        if (s->line_len) {
            s->line[s->line_len] = 0;
            const char *word = s->line[0] == '@' ? s->line + 1 : s->line;

            rza1h_debug("gnss", "cmd \"%s\"", s->line);
            s->line[strcspn(s->line, " ")] = 0;
            g_autofree char *reply = g_strdup_printf("[%s] Done\r\n", word);

            gnss_queue(s, reply);
            if (!strcmp(word, "GSTP") || !strcmp(word, "BUP")) {
                s->running = false;
            } else if (!strcmp(word, "GCD") || !strcmp(word, "GWR") ||
                       !strcmp(word, "GSR") || !strcmp(word, "GSP") ||
                       !strcmp(word, "GS")) {
                s->running = true;
            }
            gnss_arm(s);
            s->line_len = 0;
        }
    } else if (byte >= 0x20 && byte < 0x7f && s->line_len < GNSS_LINE_MAX - 1) {
        s->line[s->line_len++] = byte;
    }
}

static void gnss_reset(DeviceState *dev)
{
    IC705GnssState *s = IC705_GNSS(dev);

    timer_del(s->timer);
    timer_del(s->second);
    s->running = false;
    s->line_len = 0;
    s->txq_head = s->txq_count = 0;
}

static void gnss_init(Object *obj)
{
    IC705GnssState *s = IC705_GNSS(obj);

    s->timer = timer_new_ns(QEMU_CLOCK_VIRTUAL, gnss_tick, s);
    s->second = timer_new_ns(QEMU_CLOCK_VIRTUAL, gnss_second, s);
}

static void gnss_finalize(Object *obj)
{
    IC705GnssState *s = IC705_GNSS(obj);

    timer_free(s->timer);
    timer_free(s->second);
}

static const Property gnss_props[] = {
    DEFINE_PROP_LINK("scif", IC705GnssState, scif, TYPE_DEVICE, DeviceState *),
};

static void gnss_class_init(ObjectClass *oc, const void *data)
{
    DeviceClass *dc = DEVICE_CLASS(oc);
    RZA1HScifPeerClass *pc = RZA1H_SCIF_PEER_CLASS(oc);

    static const char *const names[] = { "lat", "lon", "alt" };

    for (uintptr_t i = 0; i < ARRAY_SIZE(names); i++) {
        object_class_property_add(oc, names[i], "number", gnss_get_position,
                                  gnss_set_position, NULL, (void *)i);
    }
    object_class_property_add_bool(oc, "fix", gnss_get_fix, gnss_set_fix);
    object_class_property_set_description(oc, "lat", "Latitude in degrees, -90..90");
    object_class_property_set_description(oc, "lon", "Longitude in degrees, -180..180");
    object_class_property_set_description(oc, "alt", "Altitude MSL in metres, -10000..100000");
    object_class_property_set_description(oc, "fix", "Synthetic GPS fix (default off)");
    device_class_set_props(dc, gnss_props);
    device_class_set_legacy_reset(dc, gnss_reset);
    pc->tx = gnss_tx;
}

static const TypeInfo gnss_info = {
    .name          = TYPE_IC705_GNSS,
    .parent        = TYPE_SYS_BUS_DEVICE,
    .instance_size = sizeof(IC705GnssState),
    .instance_init = gnss_init,
    .instance_finalize = gnss_finalize,
    .class_init    = gnss_class_init,
    .interfaces    = (const InterfaceInfo[]) {
        { TYPE_RZA1H_SCIF_PEER },
        { }
    },
};

static void gnss_register_types(void)
{
    type_register_static(&gnss_info);
}

type_init(gnss_register_types)
