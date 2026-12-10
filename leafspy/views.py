
from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext
from django.views.decorators.http import require_GET, require_http_methods

from db.models import Car
from tculink.coordinators import CommonPermissions
from ui.utils import get_permission_car_or_404

from . import conf, places
from .models import LeafSpyDevice, LeafSpyReading, hash_secret
from .trips import compute_trips, has_position

_DUMMY_HASH = hash_secret("no-such-device")


def _answer(status: str, http_status: int = 200, error: str | None = None) -> JsonResponse:
    body = {"status": status}
    if error:
        body["error"] = error
    response = JsonResponse(body, status=http_status)
    response["Cache-Control"] = "no-store"
    return response


def _failed(ip: str) -> JsonResponse:
    key = f"leafspy:fail:{ip}"
    cache.add(key, 0, timeout=3600)
    try:
        cache.incr(key)
    except ValueError:
        cache.set(key, 1, timeout=3600)
    # One answer for every failure (unknown VIN, upload disabled, wrong
    # secret), so the endpoint doesn't reveal which VINs are registered.
    return _answer("1", 401, "auth")


def _float(request, name):
    try:
        value = float(request.GET[name])
    except (KeyError, ValueError):
        return None
    return value if value == value else None  # drop NaN


def _int(request, name):
    value = _float(request, name)
    return int(value) if value is not None else None


def _celsius(value, tunits):
    if value is not None and (tunits or "").strip().upper().startswith("F"):
        return round((value - 32) * 5 / 9, 2)
    return value


@require_GET
def ingest(request):
    """LeafSpy's server upload. The query string carries the device secret in
    plain text, so this path must be kept out of access logs."""
    if not conf.enabled():
        raise Http404
    if conf.require_https() and not request.is_secure():
        return _answer("1", 403, "https required")

    ip = request.META.get("REMOTE_ADDR", "")
    if (cache.get(f"leafspy:fail:{ip}") or 0) >= conf.max_failures_per_hour():
        return _answer("1", 429, "too many attempts")

    vin = request.GET.get("VIN", "").strip().upper()
    secret = request.GET.get("pass", "")
    device = (LeafSpyDevice.objects.select_related("car")
              .filter(car__vin=vin, enabled=True).first()) if vin else None
    if device is None:
        hash_secret(secret)  # same work as the known-VIN path
        return _failed(ip)
    if not device.check_secret(secret):
        return _failed(ip)

    now = timezone.now()
    car = device.car
    LeafSpyDevice.objects.filter(pk=device.pk).update(last_seen_at=now)

    # Volume limits. Skipped readings still get "status":"0" so the app
    # doesn't report errors.
    last = LeafSpyReading.objects.filter(car=car).order_by("-received_at", "-id").first()
    seq, trip = _int(request, "Seq"), _int(request, "Trip")
    if last is not None:
        if (now - last.received_at).total_seconds() < conf.min_interval_seconds():
            return _answer("0")
        if seq is not None and last.seq == seq and last.trip_number == trip:
            return _answer("0")
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    if LeafSpyReading.objects.filter(car=car, received_at__gte=day_start).count() >= conf.max_readings_per_day():
        return _answer("0")

    tunits = request.GET.get("Tunits")
    LeafSpyReading.objects.create(
        car=car, received_at=now,
        lat=_float(request, "Lat"), lon=_float(request, "Long"),
        elevation_m=_float(request, "Elv"), speed_mps=_float(request, "Speed"),
        soc=_float(request, "SOC"), gids=_int(request, "Gids"), odo_km=_float(request, "Odo"),
        trip_number=trip, seq=seq, power_sw=_int(request, "PwrSw"),
        bat_temp_c=_celsius(_float(request, "BatTemp"), tunits),
        amb_temp_c=_celsius(_float(request, "Amb"), tunits),
    )
    return _answer("0")


def _owned_car_or_404(request, vin) -> Car:
    """Owner only: shared users (including shared admins) can't manage the
    device secret."""
    if not conf.enabled():
        raise Http404
    return get_object_or_404(Car, vin=vin, owner=request.user)


@login_required(login_url="signin")
@require_http_methods(["GET", "POST"])
def device_settings(request, vin):
    car = _owned_car_or_404(request, vin)
    device = LeafSpyDevice.objects.filter(car=car).first()
    new_secret = None
    if request.method == "POST":
        action = request.POST.get("action")
        if action in ("enable", "regenerate"):
            if device is None:
                device = LeafSpyDevice(car=car)
            new_secret = device.set_new_secret()
            device.enabled = True
            device.save()
        elif action == "disable" and device is not None:
            device.enabled = False
            device.save()
        elif action == "delete_readings":
            LeafSpyReading.objects.filter(car=car).delete()
    server_url = request.build_absolute_uri(reverse("leafspy_ingest"))
    return render(request, "leafspy/device.html", {
        "car": car, "device": device, "new_secret": new_secret,
        "server_url": server_url,
        "reading_count": LeafSpyReading.objects.filter(car=car).count(),
    })


def _trips_for(request, vin):
    if not conf.enabled():
        raise Http404
    car, _ = get_permission_car_or_404(vin, request.user, CommonPermissions.READ_PROBE)
    readings = list(LeafSpyReading.objects.filter(car=car).order_by("received_at", "id"))
    return car, compute_trips(readings)


@login_required(login_url="signin")
def trip_list(request, vin):
    car, trips = _trips_for(request, vin)
    return render(request, "leafspy/trips.html", {
        "car": car, "trips": list(reversed(trips)), "is_owner": car.owner_id == request.user.id,
        "place_credit": places.attribution() if any(t.place_route for t in trips) else None,
    })


@login_required(login_url="signin")
def trip_detail(request, vin, trip_id):
    car, trips = _trips_for(request, vin)
    trip = next((t for t in trips if t.id == trip_id), None)
    if trip is None:
        raise Http404
    t0 = trip.start
    series = [{
        "t": round((r.received_at - t0).total_seconds() / 60, 2),
        "soc": r.soc,
        "speed": round(r.speed_mps * 3.6, 1) if r.speed_mps is not None else None,
        "elv": r.elevation_m,
    } for r in trip.readings]
    track = [[r.lat, r.lon] for r in trip.readings if has_position(r)]
    start, end = trip.start_place, trip.end_place
    return render(request, "leafspy/trip_detail.html", {
        "car": car, "trip": trip,
        "track": track, "series": series,
        # Street-level names for the map markers' popups (None = no popup).
        "place_names": {"start": start.long if start else None, "end": end.long if end else None,
                        "start_label": gettext("Start"), "end_label": gettext("End")},
        "place_credit": places.attribution() if (start or end) else None,
    })
