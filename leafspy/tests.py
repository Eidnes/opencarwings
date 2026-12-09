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
