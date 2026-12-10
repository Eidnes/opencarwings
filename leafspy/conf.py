"""Settings for the LeafSpy upload, with defaults. All are optional in
carwings/settings.py; the feature is off unless LEAFSPY_UPLOAD_ENABLED is True."""
from django.conf import settings


def enabled() -> bool:
    return bool(getattr(settings, "LEAFSPY_UPLOAD_ENABLED", False))


def require_https() -> bool:
    # Behind a TLS-terminating proxy this needs SECURE_PROXY_SSL_HEADER set,
    # otherwise request.is_secure() is always False.
    return bool(getattr(settings, "LEAFSPY_REQUIRE_HTTPS", True))


def min_interval_seconds() -> int:
    """Store at most one reading per car per this many seconds."""
    return int(getattr(settings, "LEAFSPY_MIN_INTERVAL_SECONDS", 10))


def max_readings_per_day() -> int:
    return int(getattr(settings, "LEAFSPY_MAX_READINGS_PER_DAY", 5000))


def max_failures_per_hour() -> int:
    """Failed authentication attempts allowed per client IP per hour."""
    return int(getattr(settings, "LEAFSPY_MAX_FAILURES_PER_HOUR", 30))


def trip_gap_minutes() -> int:
    """A pause longer than this starts a new trip."""
    return int(getattr(settings, "LEAFSPY_TRIP_GAP_MINUTES", 10))


def places_db() -> str | None:
    """Path to the offline place-name file (leafspy/places.py), or None to
    show trips without place names."""
    return getattr(settings, "LEAFSPY_PLACES_DB", None) or None
