from datetime import timedelta
from unittest import mock

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from db.models import Car, EVInfo, LocationInfo, SharedAccess, TCUConfiguration, User

from .models import LeafSpyDevice, LeafSpyReading
from .trips import compute_trips

INGEST = "/api/leafspy/update/"
VIN = "SJNFAAZE0U0000001"


def make_car(owner, vin=VIN):
    return Car.objects.create(
        vin=vin, sms_config={}, owner=owner, tcu_configuration=TCUConfiguration.objects.create(),
        location=LocationInfo.objects.create(), ev_info=EVInfo.objects.create(),
    )


@override_settings(LEAFSPY_UPLOAD_ENABLED=True, LEAFSPY_REQUIRE_HTTPS=True, LEAFSPY_MIN_INTERVAL_SECONDS=0)
class IngestTests(TestCase):
    def setUp(self):
        cache.clear()
        self.owner = User.objects.create_user("owner", "owner@example.com", "pw-owner-123")
        self.car = make_car(self.owner)
        self.device = LeafSpyDevice(car=self.car)
        self.secret = self.device.set_new_secret()
        self.device.save()

    def get(self, secure=True, **params):
        query = {"user": "x", "pass": self.secret, "VIN": VIN, **params}
        return self.client.get(INGEST, query, secure=secure)

    def test_valid_reading_is_stored(self):
        r = self.get(Lat="55.67", Long="12.56", SOC="80.5", Speed="12.5", Seq="1", Trip="3", PwrSw="1")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json(), {"status": "0"})
        self.assertEqual(r["Cache-Control"], "no-store")
        reading = LeafSpyReading.objects.get()
        self.assertEqual((reading.lat, reading.lon, reading.soc, reading.trip_number), (55.67, 12.56, 80.5, 3))

    def test_vin_is_case_insensitive(self):
        self.assertEqual(self.get(VIN=VIN.lower()).status_code, 200)

    def test_unknown_vin_disabled_and_wrong_secret_look_the_same(self):
        unknown = self.get(VIN="NOSUCHVIN00000000")
        wrong = self.get(**{"pass": "wrong"})
        self.device.enabled = False
        self.device.save()
        disabled = self.get()
        for r in (unknown, wrong, disabled):
            self.assertEqual(r.status_code, 401)
            self.assertEqual(r.json(), {"status": "1", "error": "auth"})
        self.assertFalse(LeafSpyReading.objects.exists())

    def test_plain_http_is_refused(self):
        r = self.get(secure=False)
        self.assertEqual(r.status_code, 403)
        self.assertFalse(LeafSpyReading.objects.exists())

    @override_settings(LEAFSPY_MAX_FAILURES_PER_HOUR=3)
    def test_failed_attempts_are_limited_per_ip(self):
        for _ in range(3):
            self.get(**{"pass": "wrong"})
        self.assertEqual(self.get().status_code, 429)  # even the right secret, from that IP

    @override_settings(LEAFSPY_UPLOAD_ENABLED=False)
    def test_endpoint_absent_when_disabled_server_wide(self):
        self.assertEqual(self.get().status_code, 404)

    @override_settings(LEAFSPY_MIN_INTERVAL_SECONDS=30)
    def test_min_interval_skips_but_answers_ok(self):
        self.assertEqual(self.get(Seq="1").json(), {"status": "0"})
        self.assertEqual(self.get(Seq="2").json(), {"status": "0"})
        self.assertEqual(LeafSpyReading.objects.count(), 1)

    def test_duplicate_seq_is_dropped(self):
        self.get(Seq="7", Trip="1")
        self.get(Seq="7", Trip="1")
        self.assertEqual(LeafSpyReading.objects.count(), 1)

    @override_settings(LEAFSPY_MAX_READINGS_PER_DAY=2)
    def test_daily_cap(self):
        for seq in range(4):
            self.assertEqual(self.get(Seq=str(seq)).json(), {"status": "0"})
        self.assertEqual(LeafSpyReading.objects.count(), 2)

    def test_fahrenheit_is_converted(self):
        self.get(Tunits="F", BatTemp="68", Amb="32")
        reading = LeafSpyReading.objects.get()
        self.assertAlmostEqual(reading.bat_temp_c, 20.0)
        self.assertAlmostEqual(reading.amb_temp_c, 0.0)

    def test_garbage_values_are_ignored(self):
        self.assertEqual(self.get(Lat="abc", SOC="nan").status_code, 200)
        reading = LeafSpyReading.objects.get()
        self.assertIsNone(reading.lat)
        self.assertIsNone(reading.soc)


@override_settings(LEAFSPY_UPLOAD_ENABLED=True)
class DeviceSettingsTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user("owner", "owner@example.com", "pw-owner-123")
        self.other = User.objects.create_user("other", "other@example.com", "pw-other-123")
        self.car = make_car(self.owner)
        self.url = reverse("leafspy_device", args=[VIN])

    def test_owner_enables_and_sees_secret_once(self):
        self.client.force_login(self.owner)
        r = self.client.post(self.url, {"action": "enable"})
        self.assertEqual(r.status_code, 200)
        secret = r.context["new_secret"]
        self.assertTrue(secret)
        self.assertTrue(LeafSpyDevice.objects.get(car=self.car).check_secret(secret))
        self.assertIsNone(self.client.get(self.url).context["new_secret"])

    def test_regenerate_invalidates_old_secret(self):
        self.client.force_login(self.owner)
        old = self.client.post(self.url, {"action": "enable"}).context["new_secret"]
        new = self.client.post(self.url, {"action": "regenerate"}).context["new_secret"]
        device = LeafSpyDevice.objects.get(car=self.car)
        self.assertFalse(device.check_secret(old))
        self.assertTrue(device.check_secret(new))

    def test_shared_admin_cannot_manage_secret(self):
        SharedAccess.objects.create(car=self.car, user=self.other, admin_access=True)
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(self.url).status_code, 404)
        self.assertEqual(self.client.post(self.url, {"action": "enable"}).status_code, 404)
        self.assertFalse(LeafSpyDevice.objects.exists())

    def test_anonymous_is_sent_to_signin(self):
        self.assertEqual(self.client.get(self.url).status_code, 302)

    def test_owner_change_clears_secret_and_readings(self):
        device = LeafSpyDevice(car=self.car)
        device.set_new_secret()
        device.save()
        LeafSpyReading.objects.create(car=self.car, lat=55.0, lon=12.0)
        self.car.owner = self.other
        self.car.save()
        self.assertFalse(LeafSpyDevice.objects.exists())
        self.assertFalse(LeafSpyReading.objects.exists())


def reading(car, t, lat, lon, **kw):
    return LeafSpyReading(car=car, received_at=t, lat=lat, lon=lon, **kw)


class TripSegmentationTests(TestCase):
    def setUp(self):
        self.car = make_car(User.objects.create_user("o", "o@example.com", "pw-owner-123"))
        self.t0 = timezone.now().replace(microsecond=0)

    def drive(self, start, n, lat0, trip_number=None, power_sw=1):
        # ~110 m north per reading, 30 s apart
        return [reading(self.car, start + timedelta(seconds=30 * i), lat0 + 0.001 * i, 12.5,
                        trip_number=trip_number, power_sw=power_sw, soc=80 - i) for i in range(n)]

    def save(self, rows):
        LeafSpyReading.objects.bulk_create(rows)
        return list(LeafSpyReading.objects.order_by("received_at", "id"))

    def test_time_gap_splits_trips(self):
        rows = self.save(self.drive(self.t0, 10, 55.0) + self.drive(self.t0 + timedelta(hours=1), 10, 55.5))
        trips = compute_trips(rows)
        self.assertEqual(len(trips), 2)
        self.assertAlmostEqual(trips[0].distance_km, 1.0, delta=0.05)
        self.assertEqual(trips[0].soc_start, 80)
        self.assertEqual(trips[0].duration_text, "4 min")

    def test_power_switch_on_splits_trips(self):
        a = self.drive(self.t0, 10, 55.0)
        a[-1].power_sw = 0
        b = self.drive(self.t0 + timedelta(minutes=5), 10, 55.2)
        self.assertEqual(len(compute_trips(self.save(a + b))), 2)

    def test_parked_readings_are_not_a_trip(self):
        parked = [reading(self.car, self.t0 + timedelta(minutes=i), 55.0, 12.5, power_sw=0) for i in range(20)]
        self.assertEqual(compute_trips(self.save(parked)), [])

    def test_missing_gps_fix_is_ignored(self):
        rows = self.drive(self.t0, 10, 55.0)
        rows.insert(3, reading(self.car, self.t0 + timedelta(seconds=95), 0, 0, power_sw=1))
        trips = compute_trips(self.save(rows))
        self.assertEqual(len(trips), 1)
        self.assertAlmostEqual(trips[0].distance_km, 1.0, delta=0.05)


@override_settings(LEAFSPY_UPLOAD_ENABLED=True)
class TripViewTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user("owner", "owner@example.com", "pw-owner-123")
        self.stranger = User.objects.create_user("stranger", "s@example.com", "pw-stranger-1")
        self.car = make_car(self.owner)
        t0 = timezone.now()
        LeafSpyReading.objects.bulk_create([
            reading(self.car, t0 + timedelta(seconds=30 * i), 55.0 + 0.001 * i, 12.5, soc=80 - i, speed_mps=10.0,
                    elevation_m=20.0 + i, power_sw=1) for i in range(10)])

    def test_owner_sees_trip_list_and_detail(self):
        self.client.force_login(self.owner)
        r = self.client.get(reverse("leafspy_trips", args=[VIN]))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(r.context["trips"]), 1)
        trip = r.context["trips"][0]
        d = self.client.get(reverse("leafspy_trip", args=[VIN, trip.id]))
        self.assertEqual(d.status_code, 200)
        self.assertEqual(len(d.context["track"]), 10)
        self.assertContains(d, 'id="leafspy-track"')

    def test_vehicle_journal_lists_leafspy_trips(self):
        self.client.force_login(self.owner)
        r = self.client.get(reverse("probeviewer_home", args=[VIN]))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "LeafSpy trips (GPS track)")
        self.assertContains(r, reverse("leafspy_trips", args=[VIN]))

    def test_stranger_gets_404(self):
        self.client.force_login(self.stranger)
        self.assertEqual(self.client.get(reverse("leafspy_trips", args=[VIN])).status_code, 404)

    def test_unknown_trip_404(self):
        self.client.force_login(self.owner)
        self.assertEqual(self.client.get(reverse("leafspy_trip", args=[VIN, 999999])).status_code, 404)



def _with_demo_middleware():
    from django.conf import settings as s
    return s.MIDDLEWARE + ["leafspy.middleware.DemoReadOnlyMiddleware"]


@override_settings(LEAFSPY_UPLOAD_ENABLED=True, LEAFSPY_DEMO_USERNAME="demo", LEAFSPY_DEMO_PASSWORD="")
class DemoPasswordRequiredTests(TestCase):
    def test_no_demo_account_without_an_explicit_password(self):
        from django.core.exceptions import ImproperlyConfigured
        from .demo import seed_demo
        with self.assertRaises(ImproperlyConfigured):
            seed_demo()
        self.assertFalse(User.objects.filter(username="demo").exists())


@override_settings(LEAFSPY_UPLOAD_ENABLED=True, LEAFSPY_DEMO_USERNAME="demo", LEAFSPY_DEMO_PASSWORD="demo-password")
class DemoAccountTests(TestCase):
    def setUp(self):
        from django.test.utils import override_settings as ovr
        self._mw = ovr(MIDDLEWARE=_with_demo_middleware())
        self._mw.enable()
        from .demo import seed_demo
        self.car = seed_demo()
        self.demo = User.objects.get(username="demo")

    def tearDown(self):
        self._mw.disable()

    def test_seed_creates_recent_trips_and_is_repeatable(self):
        from .demo import seed_demo, JOURNEYS
        first = LeafSpyReading.objects.filter(car=self.car).count()
        seed_demo()
        self.assertEqual(LeafSpyReading.objects.filter(car=self.car).count(), first)
        trips = compute_trips(list(LeafSpyReading.objects.filter(car=self.car).order_by("received_at", "id")))
        self.assertEqual(len(trips), len(JOURNEYS))
        self.assertTrue(all(t.end <= timezone.now() for t in trips))
        self.assertFalse(self.demo.is_staff or self.demo.is_superuser)

    def test_demo_can_sign_in_and_browse_trips(self):
        self.assertTrue(self.client.login(username="demo", password="demo-password"))
        r = self.client.get(reverse("leafspy_trips", args=[self.car.vin]))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(r.context["trips"]), 7)

    def test_demo_cannot_change_anything(self):
        self.client.login(username="demo", password="demo-password")
        r = self.client.post(reverse("leafspy_device", args=[self.car.vin]), {"action": "regenerate"})
        self.assertIn(r.status_code, (302, 403))
        r = self.client.post(reverse("leafspy_device", args=[self.car.vin]), {"action": "delete_readings"})
        self.assertTrue(LeafSpyReading.objects.filter(car=self.car).exists())
        r = self.client.patch(f"/api/car/{self.car.vin}/", data="{}", content_type="application/json")
        self.assertEqual(r.status_code, 403)

    def test_demo_cannot_get_api_tokens(self):
        r = self.client.post("/api/token/obtain/", {"username": "demo", "password": "demo-password"},
                             content_type="application/json")
        self.assertEqual(r.status_code, 403)

    def test_other_users_are_not_restricted(self):
        owner = User.objects.create_user("real", "real@example.com", "pw-real-1234")
        make_car(owner, vin="SJNFAAZE0U0000009")
        self.client.force_login(owner)
        r = self.client.post(reverse("leafspy_device", args=["SJNFAAZE0U0000009"]), {"action": "enable"})
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.context["new_secret"])

    def test_demo_signout_allowed(self):
        self.client.login(username="demo", password="demo-password")
        self.client.get("/signout")
        self.assertNotIn("_auth_user_id", self.client.session)


# --- Offline place names (leafspy/places.py) ---------------------------------
# A tiny synthetic data file per test: no real OpenStreetMap data, no network.

M_PER_DEG_LAT = 111_195.0
BASE_LAT, BASE_LON = 55.6400, 12.0800  # a made-up street near Roskilde
DK_BOX = "[[54.5, 57.8, 8.0, 15.2]]"


def north(lat, metres):
    return lat + metres / M_PER_DEG_LAT


def build_place_file(path):
    import sqlite3
    from . import places
    conn = sqlite3.connect(path)
    conn.executescript(places.SCHEMA)
    conn.executemany("INSERT INTO meta VALUES (?, ?)", [
        ("attribution", "© OpenStreetMap contributors"),
        ("attribution_url", "https://www.openstreetmap.org/copyright"),
        ("licence", "ODbL 1.0"),
        ("bbox", DK_BOX),
    ])
    conn.executemany("INSERT INTO streets VALUES (?, ?)", [(1, "Algade"), (2, "Byvej")])
    conn.executemany("INSERT INTO localities VALUES (?, ?, ?, ?)",
                     [(1, "4000", "Roskilde", None), (2, "4000", "Roskilde", "Gundsømagle")])
    pts = [(BASE_LAT, BASE_LON, 1, 1), (north(BASE_LAT, 5000), BASE_LON, 2, 2)]
    conn.executemany("INSERT INTO points VALUES (?, ?, ?, ?, ?)",
                     [(places.cell_of(la, lo), round(la * 1e5), round(lo * 1e5), s, l) for la, lo, s, l in pts])
    conn.commit()
    conn.close()
    return path


class PlaceFileMixin:
    def setUp(self):
        import tempfile
        from pathlib import Path
        from . import places
        super().setUp()
        self._tmp = tempfile.TemporaryDirectory()
        self.place_file = build_place_file(Path(self._tmp.name) / "places.sqlite")
        places.reset(self.place_file)

    def tearDown(self):
        from . import places
        places.reset()  # back to settings, and close the file before deleting it
        self._tmp.cleanup()
        super().tearDown()


class PlaceLookupTests(PlaceFileMixin, TestCase):
    def test_point_near_street_gives_street_and_town(self):
        from . import places
        p = places.lookup(north(BASE_LAT, 40), BASE_LON)
        self.assertEqual((p.street, p.short, p.long), ("Algade", "Roskilde", "Algade, 4000 Roskilde"))

    def test_local_place_name_is_used(self):
        from . import places
        p = places.lookup(north(BASE_LAT, 5000), BASE_LON + 0.0005)
        self.assertEqual((p.short, p.long), ("Gundsømagle", "Byvej, Gundsømagle, 4000 Roskilde"))

    def test_far_from_street_gives_town_only_then_nothing(self):
        from . import places
        p = places.lookup(north(BASE_LAT, 800), BASE_LON)
        self.assertEqual((p.street, p.long), (None, "4000 Roskilde"))
        self.assertIsNone(places.lookup(north(BASE_LAT, 2600), BASE_LON))

    def test_abroad_and_bad_input_give_none(self):
        from . import places
        self.assertIsNone(places.lookup(52.52, 13.40))  # Berlin, outside the file's coverage
        self.assertIsNone(places.lookup(None, None))
        self.assertIsNone(places.lookup("x", "y"))

    def test_route_label(self):
        from . import places
        a = places.lookup(BASE_LAT, BASE_LON)
        b = places.lookup(north(BASE_LAT, 5000), BASE_LON)
        self.assertEqual(places.route_label(a, b), "Roskilde → Gundsømagle")
        self.assertEqual(places.route_label(a, a), "Roskilde")
        self.assertEqual(places.route_label(a, None), "From Roskilde")
        self.assertEqual(places.route_label(None, b), "To Gundsømagle")
        self.assertIsNone(places.route_label(None, None))

    def test_attribution_comes_from_the_file(self):
        from . import places
        self.assertEqual(places.attribution(), {"text": "© OpenStreetMap contributors",
                                                "url": "https://www.openstreetmap.org/copyright",
                                                "licence": "ODbL 1.0"})


class PlaceFileMissingTests(TestCase):
    def tearDown(self):
        from . import places
        places.reset()

    @override_settings(LEAFSPY_PLACES_DB=None)
    def test_not_configured_means_no_names(self):
        from . import places
        places.reset()
        self.assertIsNone(places.lookup(BASE_LAT, BASE_LON))
        self.assertIsNone(places.attribution())

    @override_settings(LEAFSPY_PLACES_DB="/no/such/places.sqlite")
    def test_missing_file_is_logged_once_and_gives_no_names(self):
        from . import places
        places.reset()
        with self.assertLogs("leafspy.places", "INFO") as logs:
            self.assertIsNone(places.lookup(BASE_LAT, BASE_LON))
            self.assertIsNone(places.lookup(BASE_LAT, BASE_LON))
        self.assertEqual(len(logs.records), 1)

    def test_unreadable_file_gives_no_names(self):
        import tempfile
        from pathlib import Path
        from . import places
        with tempfile.TemporaryDirectory() as d:
            bad = Path(d) / "places.sqlite"
            bad.write_bytes(b"not a database")
            places.reset(bad)
            with self.assertLogs("leafspy.places", "WARNING"):
                self.assertIsNone(places.lookup(BASE_LAT, BASE_LON))
            places.reset()


@override_settings(LEAFSPY_UPLOAD_ENABLED=True)
class PlaceNameViewTests(PlaceFileMixin, TestCase):
    """A trip from Algade (Roskilde) to Byvej (Gundsømagle), 5 km north."""

    def setUp(self):
        super().setUp()
        self.owner = User.objects.create_user("owner", "owner@example.com", "pw-owner-123")
        self.car = make_car(self.owner)
        t0 = timezone.now()
        LeafSpyReading.objects.bulk_create([
            reading(self.car, t0 + timedelta(seconds=30 * i), north(BASE_LAT, 5000 * i / 9), BASE_LON,
                    soc=80 - i, power_sw=1) for i in range(10)])
        self.client.force_login(self.owner)

    def test_trip_list_shows_route_and_credit(self):
        r = self.client.get(reverse("leafspy_trips", args=[VIN]))
        self.assertContains(r, "Roskilde → Gundsømagle")
        self.assertContains(r, 'href="https://www.openstreetmap.org/copyright"')
        self.assertContains(r, "ODbL 1.0")

    def test_trip_detail_shows_street_level_names_and_popups(self):
        trip_id = self.client.get(reverse("leafspy_trips", args=[VIN])).context["trips"][0].id
        r = self.client.get(reverse("leafspy_trip", args=[VIN, trip_id]))
        self.assertContains(r, "Algade, 4000 Roskilde")
        self.assertContains(r, "Byvej, Gundsømagle, 4000 Roskilde")
        self.assertEqual(r.context["place_names"]["start"], "Algade, 4000 Roskilde")
        self.assertContains(r, 'id="leafspy-places"')
        self.assertContains(r, 'href="https://www.openstreetmap.org/copyright"')

    def test_vehicle_journal_shows_route(self):
        r = self.client.get(reverse("probeviewer_home", args=[VIN]))
        self.assertContains(r, "Roskilde → Gundsømagle")
        self.assertContains(r, 'href="https://www.openstreetmap.org/copyright"')

    def test_trip_abroad_has_no_names_or_credit(self):
        LeafSpyReading.objects.all().delete()
        t0 = timezone.now()
        LeafSpyReading.objects.bulk_create([
            reading(self.car, t0 + timedelta(seconds=30 * i), 52.52 + 0.001 * i, 13.40, power_sw=1)
            for i in range(10)])
        r = self.client.get(reverse("leafspy_trips", args=[VIN]))
        self.assertEqual(len(r.context["trips"]), 1)
        self.assertNotContains(r, "→ ")
        self.assertNotContains(r, "openstreetmap.org/copyright")
        trip_id = r.context["trips"][0].id
        d = self.client.get(reverse("leafspy_trip", args=[VIN, trip_id]))
        self.assertEqual(d.context["place_names"]["start"], None)
        self.assertNotContains(d, "openstreetmap.org/copyright")

    def test_pages_work_without_the_file(self):
        from . import places
        with override_settings(LEAFSPY_PLACES_DB=None):
            places.reset()
            r = self.client.get(reverse("leafspy_trips", args=[VIN]))
            self.assertEqual(r.status_code, 200)
            self.assertNotContains(r, "Gundsømagle")
            self.assertNotContains(r, "openstreetmap.org/copyright")
            trip_id = r.context["trips"][0].id
            self.assertEqual(self.client.get(reverse("leafspy_trip", args=[VIN, trip_id])).status_code, 200)
            self.assertEqual(self.client.get(reverse("probeviewer_home", args=[VIN])).status_code, 200)

    def test_lookups_never_touch_the_network(self):
        import socket
        with mock.patch.object(socket.socket, "connect", side_effect=AssertionError("network used")):
            from . import places
            places.reset(self.place_file)
            self.assertEqual(places.lookup(BASE_LAT, BASE_LON).short, "Roskilde")
