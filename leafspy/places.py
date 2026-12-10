"""Offline place names for the start and end of LeafSpy trips.

Looks a WGS84 coordinate up in a read-only SQLite file built from an
OpenStreetMap extract (Geofabrik, ODbL) and returns the nearest street and
town. The file is not part of this repository: point LEAFSPY_PLACES_DB in
settings at it (build one with `manage.py leafspy_build_places`). Without it the
feature is simply off. Everything happens on this server:
coordinates are never sent anywhere, and the module never touches the
network. Only the countries the file was built from are covered (the
`bbox` meta entry); anything else gets no name. More countries = rebuild the
file from more extracts, no code change.

Like mail/MQTT this is best-effort: if the data file is missing or unreadable,
lookup() just returns None (logged once) and the pages render as they did
before the feature existed. The file is read on disk via SQLite, never loaded
into memory as a whole.

The address model follows Danish addresses (postal code + postal town, plus an
optional smaller place name), which is what the current data file covers.

File format:
  meta(key PRIMARY KEY, value)   source, attribution, attribution_url, licence,
                                 bbox (JSON list of [lat_min, lat_max, lon_min, lon_max]),
                                 built_at, points
  streets(id INTEGER PRIMARY KEY, name)
  localities(id INTEGER PRIMARY KEY, postnr, postnrnavn, bynavn)
      postnrnavn = the postal town (addr:city); bynavn = a smaller local
      place name (addr:place / village) or NULL
  points(cell, lat_e5, lon_e5, street_id, locality_id)  WITHOUT ROWID
      lat_e5/lon_e5 are WGS84 degrees * 1e5 as integers; cell is cell_of(lat, lon).
"""
import json
import logging
import math
import sqlite3
import threading
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

log = logging.getLogger("leafspy.places")

# Set by reset() in tests; otherwise read from settings on first use.
DB_PATH: Path | None = None

# Grid used to find candidate points without scanning the table: about
# 550 m (lat) x 630 m (lon at 56°N) per cell.
CELL_LAT = 0.005
CELL_LON = 0.01

STREET_MAX_M = 150     # nearest address point further away than this: town only
LOCALITY_MAX_M = 2000  # ...and further than this: no name at all



# The file's schema, shared with the builder and the tests so writer and
# reader can't drift apart.
SCHEMA = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE streets (id INTEGER PRIMARY KEY, name TEXT NOT NULL);
CREATE TABLE localities (id INTEGER PRIMARY KEY, postnr TEXT NOT NULL,
                         postnrnavn TEXT NOT NULL, bynavn TEXT);
CREATE TABLE points (cell INTEGER NOT NULL, lat_e5 INTEGER NOT NULL, lon_e5 INTEGER NOT NULL,
                     street_id INTEGER NOT NULL, locality_id INTEGER NOT NULL,
                     PRIMARY KEY (cell, lat_e5, lon_e5, street_id)) WITHOUT ROWID;
"""


def cell_of(lat: float, lon: float) -> int:
    return math.floor(lat / CELL_LAT) * 100000 + math.floor((lon + 180) / CELL_LON)


@dataclass(frozen=True)
class Place:
    street: str | None
    postnr: str
    postnrnavn: str
    bynavn: str | None
    distance_m: int

    @property
    def short(self) -> str:
        """Town level, for the trip list: the local place name if the data has one,
        otherwise the postal district ("Valby", "Gundsømagle")."""
        return self.bynavn or self.postnrnavn

    @property
    def long(self) -> str:
        """Street level, for the trip detail page, in Danish address style:
        "Algade, 4000 Roskilde" / "Byvej, Gundsømagle, 4000 Roskilde"."""
        parts = [p for p in (self.street, self.bynavn) if p]
        parts.append(f"{self.postnr} {self.postnrnavn}")
        return ", ".join(parts)


_lock = threading.Lock()
_conn: sqlite3.Connection | None = None
_disabled = False
_boxes: list = []  # coverage boxes from the file's meta, to skip lookups abroad


def _path() -> Path | None:
    if DB_PATH is not None:
        return DB_PATH
    from . import conf
    configured = conf.places_db()
    return Path(configured) if configured else None


def _connection() -> sqlite3.Connection | None:
    global _conn, _disabled
    if _conn is not None or _disabled:
        return _conn
    path = _path()
    if path is None:
        _disabled = True
        return None
    if not path.is_file():
        _disabled = True
        log.info("Place names disabled: %s not found", path)
        return None
    conn = None
    try:
        conn = sqlite3.connect(f"file:{path.as_posix()}?mode=ro&immutable=1", uri=True,
                               check_same_thread=False)
        conn.execute("SELECT 1 FROM points LIMIT 1").fetchall()  # fail now, not on first trip
        row = conn.execute("SELECT value FROM meta WHERE key = 'bbox'").fetchone()
        boxes = json.loads(row[0]) if row else []
    except (sqlite3.Error, ValueError) as exc:
        if conn is not None:
            conn.close()  # don't keep a handle on a bad file
        _disabled = True
        log.warning("Place names disabled: cannot read %s (%s)", path, exc)
        return None
    _boxes[:] = boxes
    _conn = conn
    return _conn


def _distance_m(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    h = (math.sin((p2 - p1) / 2) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2)
    return 2 * 6371000.0 * math.asin(math.sqrt(h))


def _row_distance(lat, lon, row):
    return _distance_m(lat, lon, row[0] / 1e5, row[1] / 1e5)


_NEAREST_SQL = """
SELECT p.lat_e5, p.lon_e5, s.name, l.postnr, l.postnrnavn, l.bynavn
FROM points p
JOIN streets s ON s.id = p.street_id
JOIN localities l ON l.id = p.locality_id
WHERE p.cell IN ({cells})
ORDER BY (p.lat_e5 - :lat) * (p.lat_e5 - :lat) + (p.lon_e5 - :lon) * (p.lon_e5 - :lon) * :k
LIMIT 1
"""


def _nearest(conn, lat, lon, ring):
    lat_i = math.floor(lat / CELL_LAT)
    lon_i = math.floor((lon + 180) / CELL_LON)
    cells = [(lat_i + dy) * 100000 + lon_i + dx
             for dy in range(-ring, ring + 1) for dx in range(-ring, ring + 1)]
    sql = _NEAREST_SQL.format(cells=",".join(str(c) for c in cells))
    # Equirectangular ordering in SQL picks the candidate; haversine below
    # gives the real distance. k = cos²(lat) scales longitude degrees.
    params = {"lat": round(lat * 1e5), "lon": round(lon * 1e5), "k": math.cos(math.radians(lat)) ** 2}
    return conn.execute(sql, params).fetchone()


@lru_cache(maxsize=20000)
def _lookup_rounded(lat: float, lon: float) -> Place | None:
    global _disabled
    with _lock:
        conn = _connection()
        if conn is None:
            return None
        try:
            # The 3x3 block is exact for anything closer than one cell
            # (~550 m), which covers every street-level answer; beyond
            # that a nearer point may sit further out, so widen to 7x7.
            row = _nearest(conn, lat, lon, 1)
            if row is None or _row_distance(lat, lon, row) > CELL_LAT * 111000:
                row = _nearest(conn, lat, lon, 3)
        except sqlite3.Error as exc:
            _disabled = True
            log.warning("Place names disabled after lookup error: %s", exc)
            return None
    if row is None:
        return None
    p_lat, p_lon, street, postnr, postnrnavn, bynavn = row
    dist = _row_distance(lat, lon, row)
    if dist > LOCALITY_MAX_M:
        return None
    return Place(street=street if dist <= STREET_MAX_M else None, postnr=postnr,
                 postnrnavn=postnrnavn, bynavn=bynavn, distance_m=round(dist))


def lookup(lat, lon) -> Place | None:
    """Nearest street and town for a WGS84 point in Denmark, town only if no
    address is near, or None (abroad, nothing within LOCALITY_MAX_M, no data
    file). Never raises."""
    if lat is None or lon is None or _disabled:
        return None
    try:
        lat, lon = float(lat), float(lon)
    except (TypeError, ValueError):
        return None
    with _lock:
        if _connection() is None:
            return None
    if _boxes and not any(b[0] <= lat <= b[1] and b[2] <= lon <= b[3] for b in _boxes):
        return None
    # ~11 m rounding: the cache key, and finer than the data (thinned to ~50 m).
    return _lookup_rounded(round(lat, 4), round(lon, 4))


def route_label(start: Place | None, end: Place | None) -> str | None:
    """Town-level label for the trip lists: "Valby → Roskilde", "From Valby",
    "To Roskilde", or None. The same town at both ends is named once."""
    from django.utils.translation import gettext
    s = start.short if start else None
    e = end.short if end else None
    if s and e:
        return s if s == e else f"{s} → {e}"
    if s:
        return gettext("From %(place)s") % {"place": s}
    if e:
        return gettext("To %(place)s") % {"place": e}
    return None


def attribution() -> dict | None:
    """Credit required by the data's licence (ODbL for OpenStreetMap):
    {"text", "url", "licence"} from the file's meta, or None without data."""
    with _lock:
        conn = _connection()
        if conn is None:
            return None
        try:
            meta = dict(conn.execute(
                "SELECT key, value FROM meta WHERE key IN ('attribution', 'attribution_url', 'licence')"))
        except sqlite3.Error:
            return None
    if not meta.get("attribution"):
        return None
    return {"text": meta["attribution"], "url": meta.get("attribution_url"), "licence": meta.get("licence")}


def reset(path: Path | str | None = None) -> None:
    """Drop the open file and cache and read the path from settings again, or
    use `path` instead. For tests and for picking up a rebuilt file without a
    restart."""
    global _conn, DB_PATH, _disabled
    with _lock:
        if _conn is not None:
            _conn.close()
        _conn = None
        _disabled = False
        _boxes.clear()
        DB_PATH = Path(path) if path is not None else None
    _lookup_rounded.cache_clear()
