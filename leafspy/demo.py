"""Seed the read-only demo account (LEAFSPY_DEMO_USERNAME) with a car and
LeafSpy trips along real roads.

The road geometry is demo_routes.json: OSRM routes between public city
centres (OpenStreetMap data, (c) OpenStreetMap contributors, ODbL) with
synthetic elevation, stored as [lat, lon, cumulative_km, road_speed_kmh,
elevation_m] roughly every 400 m. No real vehicle or person's data is used.
Re-seeding replaces the demo's readings, so trip dates stay recent.
"""
import json
from datetime import timedelta
from pathlib import Path

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.db import transaction
from django.utils import timezone

from db.models import Car, EVInfo, LocationInfo, TCUConfiguration, User

from .models import LeafSpyDevice, LeafSpyReading

ROUTES_FILE = Path(__file__).resolve().parent / "demo_routes.json"
DEMO_VIN = "LEAFSPYDEMO000001"
SOC_PER_KM = 0.4          # % per km, roughly a 30 kWh Leaf
# (route, reversed, start hour local-ish UTC, starting SOC)
JOURNEYS = [
    ("kbh-roskilde", False, 7, 90), ("kbh-roskilde", True, 16, 75),
    ("kbh-helsingor", False, 9, 95), ("kbh-helsingor", True, 15, 72),
    ("kbh-slagelse", False, 8, 95), ("kbh-slagelse", True, 17, 92),
    ("oslo-rjukan", False, 10, 96),
]


def _demo_car(user: User) -> Car:
    car = Car.objects.filter(vin=DEMO_VIN).first()
    if car is None:
        car = Car.objects.create(
            vin=DEMO_VIN, nickname="Demo Leaf", owner=user, sms_config={"provider": "manual"},
            tcu_type="ficosa2016", tcu_model="DEMO", tcu_serial="DEMO", iccid="DEMO",
            tcu_configuration=TCUConfiguration.objects.create(),
            location=LocationInfo.objects.create(), ev_info=EVInfo.objects.create(),
        )
    elif car.owner_id != user.id:
        raise RuntimeError(f"{DEMO_VIN} belongs to another account; not touching it")
    return car


def _journey_readings(car, points, start, soc0, trip_number):
    rows, t, seq = [], start, 0
    km0 = points[0][2]
    prev = None
    for lat, lon, km, speed_kmh, elv in points:
        if prev is not None:
            seg_km = abs(km - prev[2])
            t += timedelta(hours=seg_km / max(speed_kmh, 15))
        seq += 1
        rows.append(LeafSpyReading(
            car=car, received_at=t, lat=lat, lon=lon, elevation_m=elv,
            speed_mps=round(speed_kmh / 3.6, 2), soc=round(max(soc0 - abs(km - km0) * SOC_PER_KM, 5), 1),
            trip_number=trip_number, seq=seq, power_sw=1,
        ))
        prev = (lat, lon, km)
    return rows


@transaction.atomic
def seed_demo(password: str | None = None, now=None) -> Car | None:
    username = getattr(settings, "LEAFSPY_DEMO_USERNAME", None)
    if not username:
        return None
    # No built-in default: a demo account only exists with a password the
    # operator chose (and is happy to publish).
    password = password or getattr(settings, "LEAFSPY_DEMO_PASSWORD", None)
    if not password:
        raise ImproperlyConfigured("LEAFSPY_DEMO_USERNAME is set but LEAFSPY_DEMO_PASSWORD is not.")
    user = User.objects.filter(username=username).first()
    if user is None:
        user = User(username=username, email=f"{username}@example.com")
    user.is_staff = user.is_superuser = False
    user.set_password(password)
    user.save()

    car = _demo_car(user)
    device = LeafSpyDevice.objects.filter(car=car).first() or LeafSpyDevice(car=car)
    device.set_new_secret()  # random and never shown: nobody can upload to the demo
    device.enabled = True
    device.save()

    routes = json.loads(ROUTES_FILE.read_text(encoding="utf-8"))["routes"]
    now = now or timezone.now()
    today = now.replace(minute=0, second=0, microsecond=0)
    LeafSpyReading.objects.filter(car=car).delete()
    rows = []
    for i, (name, rev, hour, soc0) in enumerate(JOURNEYS):
        points = routes[name]["points"]
        if rev:
            points = list(reversed(points))
        days_ago = len(JOURNEYS) - i  # one journey per day, oldest first
        start = (today - timedelta(days=days_ago)).replace(hour=hour)
        rows += _journey_readings(car, points, start, soc0, trip_number=100 + i)
    LeafSpyReading.objects.bulk_create(rows)
    LeafSpyDevice.objects.filter(pk=device.pk).update(last_seen_at=rows[-1].received_at)
    return car

