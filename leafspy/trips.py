"""Group LeafSpy readings into trips.

LeafSpy's own Trip number isn't reliable on its own: it only changes once the
car starts moving and it can repeat. So a new trip starts on a time gap
longer than LEAFSPY_TRIP_GAP_MINUTES, on the power switch going from off to
on, or when the Trip number changes. Segments without real movement (e.g.
readings while parked and charging) are dropped. Trips aren't stored; they
are derived from the readings on demand.
"""
import math
from dataclasses import dataclass, field
from datetime import timedelta
from functools import cached_property

from . import conf, places

MIN_TRIP_DISTANCE_KM = 0.2


def haversine_km(lat1, lon1, lat2, lon2) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def has_position(r) -> bool:
    # LeafSpy sends 0/0 (or nothing) before the phone has a GPS fix.
    return r.lat is not None and r.lon is not None and not (r.lat == 0 and r.lon == 0)


@dataclass
class Trip:
    readings: list = field(default_factory=list)

    @property
    def id(self) -> int:
        """Stable id for URLs: the id of the trip's first reading."""
        return self.readings[0].id

    @property
    def start(self):
        return self.readings[0].received_at

    @property
    def end(self):
        return self.readings[-1].received_at

    @property
    def duration(self) -> timedelta:
        return self.end - self.start

    @property
    def duration_text(self) -> str:
        minutes = round(self.duration.total_seconds() / 60)
        return f"{minutes // 60} h {minutes % 60} min" if minutes >= 60 else f"{minutes} min"

    @property
    def points(self) -> list:
        return [r for r in self.readings if has_position(r)]

    @property
    def distance_km(self) -> float:
        pts = self.points
        return sum(haversine_km(a.lat, a.lon, b.lat, b.lon) for a, b in zip(pts, pts[1:]))

    @property
    def odo_distance_km(self):
        odos = [r.odo_km for r in self.readings if r.odo_km]
        return max(odos) - min(odos) if len(odos) >= 2 else None

    @property
    def soc_start(self):
        return next((r.soc for r in self.readings if r.soc is not None), None)

    @property
    def soc_end(self):
        return next((r.soc for r in reversed(self.readings) if r.soc is not None), None)

    @property
    def max_speed_kmh(self):
        speeds = [r.speed_mps for r in self.readings if r.speed_mps is not None]
        return max(speeds) * 3.6 if speeds else None

    @property
    def avg_speed_kmh(self):
        hours = self.duration.total_seconds() / 3600
        return self.distance_km / hours if hours > 0 else None

    # Place names come from an offline file on this server (places.py); no
    # coordinate is sent anywhere. None when there is no name or no file.
    @cached_property
    def start_place(self):
        pts = self.points
        return places.lookup(pts[0].lat, pts[0].lon) if pts else None

    @cached_property
    def end_place(self):
        pts = self.points
        return places.lookup(pts[-1].lat, pts[-1].lon) if pts else None

    @property
    def place_route(self):
        """Town level, for the trip lists: "Valby → Roskilde"."""
        return places.route_label(self.start_place, self.end_place)


def compute_trips(readings) -> list[Trip]:
    """readings: LeafSpyReading objects ordered by received_at."""
    gap = timedelta(minutes=conf.trip_gap_minutes())
    segments: list[Trip] = []
    current = Trip()
    prev = None
    for r in readings:
        new_trip = False
        if prev is not None:
            if r.received_at - prev.received_at > gap:
                new_trip = True
            elif prev.power_sw == 0 and r.power_sw == 1:
                new_trip = True
            elif (prev.trip_number is not None and r.trip_number is not None
                  and r.trip_number != prev.trip_number):
                new_trip = True
        if new_trip and current.readings:
            segments.append(current)
            current = Trip()
        current.readings.append(r)
        prev = r
    if current.readings:
        segments.append(current)
    return [t for t in segments if len(t.points) >= 2 and t.distance_km >= MIN_TRIP_DISTANCE_KM]
