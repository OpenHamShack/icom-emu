#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Check manually transcribed SAT window readings against independent SGP4.

Requires python sgp4 (MIT), e.g. sgp4==2.25, and the actual private SAT.TLE
used on the card. Never downloads or changes elements. --sample is repeatable:
UTC,AZ_DEG,EL_DEG,RANGE_KM,RX_HZ,TX_HZ,SECONDS_LEFT. Keep screenshots private;
transcribe the UTC displayed in each screenshot, not its host file timestamp.
"""
from __future__ import annotations

import argparse
import datetime as dt
import math
from pathlib import Path

from sgp4.api import Satrec, jday
from sgp4.propagation import gstime

from webpanel import gps_position


class Orbit:
    def __init__(self, tle, norad, position):
        lines = tle.read_text().splitlines()
        pairs = [(a, b) for a, b in zip(lines, lines[1:])
                 if a.startswith(f"1 {norad:05d}") and b.startswith(f"2 {norad:05d}")]
        if len(pairs) != 1:
            raise ValueError(f"expected one element pair for NORAD {norad}")
        self.satellite = Satrec.twoline2rv(*pairs[0])
        lat, lon, alt = position
        self.lat, self.lon = map(math.radians, (lat, lon))
        # Geodetic observer on the WGS84 ellipsoid; distances and velocities in km.
        f = 1 / 298.257223563
        e2 = f * (2 - f)
        n = 6378.137 / math.sqrt(1 - e2 * math.sin(self.lat) ** 2)
        self.site = ((n + alt / 1000) * math.cos(self.lat) * math.cos(self.lon),
                     (n + alt / 1000) * math.cos(self.lat) * math.sin(self.lon),
                     (n * (1 - e2) + alt / 1000) * math.sin(self.lat))

    def at(self, utc):
        jd, fr = jday(utc.year, utc.month, utc.day, utc.hour, utc.minute,
                      utc.second + utc.microsecond / 1e6)
        epoch = self.satellite.jdsatepoch + self.satellite.jdsatepochF
        if abs(jd + fr - epoch) > 7:
            raise ValueError("sample is outside SAT's seven-day element age window")
        error, r, v = self.satellite.sgp4(jd, fr)
        if error:
            raise ValueError(f"SGP4 error {error}")
        theta = gstime(jd + fr)
        c, s = math.cos(theta), math.sin(theta)
        x, y, z = c * r[0] + s * r[1], -s * r[0] + c * r[1], r[2]
        dx, dy, dz = (a - b for a, b in zip((x, y, z), self.site))
        slat, clat = math.sin(self.lat), math.cos(self.lat)
        slon, clon = math.sin(self.lon), math.cos(self.lon)
        east = -slon * dx + clon * dy
        north = -slat * clon * dx - slat * slon * dy + clat * dz
        up = clat * clon * dx + clat * slon * dy + slat * dz
        distance = math.sqrt(dx * dx + dy * dy + dz * dz)
        # Rotate TEME velocity into Earth-fixed axes, including Earth's rotation.
        omega = 7.292115e-5
        velocity = (c * v[0] + s * v[1] + omega * y,
                    -s * v[0] + c * v[1] - omega * x, v[2])
        rate = sum(a * b for a, b in zip((dx, dy, dz), velocity)) / distance
        return (math.degrees(math.atan2(east, north)) % 360,
                math.degrees(math.atan2(up, math.hypot(east, north))), distance, rate)

    def horizon(self, utc, direction):
        if self.at(utc)[1] <= 0:
            raise ValueError("sample is not inside a visible pass")
        inside = utc
        for _ in range(120):
            outside = inside + dt.timedelta(seconds=10 * direction)
            if self.at(outside)[1] <= 0:
                break
            inside = outside
        else:
            raise ValueError("no horizon crossing within 20 minutes")
        for _ in range(14):
            middle = inside + (outside - inside) / 2
            if self.at(middle)[1] > 0:
                inside = middle
            else:
                outside = middle
        return inside + (outside - inside) / 2


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--tle", type=Path, required=True)
    ap.add_argument("--gps", type=gps_position, default=(56.0, -3.2, 50.0))
    ap.add_argument("--norad", type=int, default=25544)
    ap.add_argument("--rx", type=float, default=437800000, help="nominal downlink Hz")
    ap.add_argument("--tx", type=float, default=145990000, help="nominal uplink Hz")
    ap.add_argument("--sample", action="append", required=True)
    a = ap.parse_args()
    orbit = Orbit(a.tle, a.norad, a.gps)
    for sample in a.sample:
        timestamp, *numbers = sample.split(",")
        utc = dt.datetime.fromisoformat(timestamp)
        if utc.tzinfo:
            utc = utc.astimezone(dt.timezone.utc).replace(tzinfo=None)
        az, el, km, rx, tx, left = map(float, numbers)
        want_az, want_el, want_km, rate = orbit.at(utc)
        want_rx = a.rx * (1 - rate / 299792.458)
        want_tx = a.tx * (1 + rate / 299792.458)
        aos, los = orbit.horizon(utc, -1), orbit.horizon(utc, 1)
        print(f"{timestamp}: SGP4 AZ {want_az:.2f} EL {want_el:.2f} {want_km:.2f} km; "
              f"RX {want_rx:.0f} TX {want_tx:.0f}; AOS {aos:%H:%M:%S} LOS {los:%H:%M:%S}")
        # Whole-degree/km display rounding and VFO updates independent of the clock row.
        assert abs((az - want_az + 180) % 360 - 180) < 1, "azimuth differs"
        assert abs(el - want_el) < 1, "elevation differs"
        assert abs(km - want_km) < 2, "range differs"
        assert abs(rx - want_rx) < 100, "downlink Doppler differs"
        assert abs(tx - want_tx) < 40, "uplink Doppler differs"
        # SAT caches an approximate pass window, separately from its live geometry:
        # its LOS was 11 s late with the 25 Nov elements and 17 s late with the
        # 22 Nov ones, so the error depends on the pass, not a fixed offset. 30 s
        # still fails a countdown for the wrong pass or position (minutes out).
        assert abs(left - (los - utc).total_seconds()) < 30, "LOS countdown differs"
    print(f"PASS: {len(a.sample)} SAT window readings agree with independent SGP4")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
