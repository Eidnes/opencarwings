"""Builds the offline place-name file that leafspy/places.py looks trip
start/end points up in. Run by hand, once, wherever osmium is installed:

    pip install osmium          # only for this command, not a runtime dependency
    python manage.py leafspy_build_places denmark-latest.osm.pbf --out /data/places.sqlite

then set LEAFSPY_PLACES_DB to the output file. The server never needs network
access for place names.

Input: OpenStreetMap country extracts from Geofabrik, e.g.
https://download.geofabrik.de/europe/denmark-latest.osm.pbf (no login, about
500 MB). Each address node gives: street = addr:street, postal code =
addr:postcode, postal town = addr:city, local place name = addr:place. House
numbers are not kept. Points are thinned to one per street/locality per
~THIN_M metres, far finer than STREET_MAX_M in leafspy/places.py.

The display format ("Algade, 4000 Roskilde") and the coverage are tuned for
Denmark, whose OSM addresses are imported from the official register (about
2.6 million points). Other countries work if their OSM addresses carry
addr:street/addr:postcode/addr:city; check coverage before relying on it.
More countries: pass more extracts. Each adds its own coverage box, and the
lookup only answers inside those boxes.

Licence: OpenStreetMap data is ODbL 1.0, (c) OpenStreetMap contributors. The
credit goes into the file's meta table and is shown next to the names. The
file is a derived database: if you publish it, it must be under the ODbL.
"""
import datetime as dt
import json
import sqlite3
import time
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from leafspy.places import SCHEMA, cell_of

THIN_M = 50
BOX_MARGIN_DEG = 0.02  # ~2 km around the outermost address, so edge points still count


def read_extract(osmium, path, thin_lat, thin_lon, points, streets, localities):
    """Adds the thinned address points of one .osm.pbf to the shared dicts.
    Returns (count of address nodes, coverage box)."""
    n = 0
    lat_min = lon_min = 999.0
    lat_max = lon_max = -999.0
    fp = osmium.FileProcessor(str(path), osmium.osm.NODE).with_filter(osmium.filter.KeyFilter("addr:street"))
    for node in fp:
        t = node.tags
        street, postnr, town = t.get("addr:street"), t.get("addr:postcode"), t.get("addr:city")
        if not (street and postnr and town) or not node.location.valid():
            continue
        n += 1
        lat, lon = node.location.lat, node.location.lon
        lat_min, lat_max = min(lat_min, lat), max(lat_max, lat)
        lon_min, lon_max = min(lon_min, lon), max(lon_max, lon)
        sid = streets.setdefault(street, len(streets) + 1)
        lid = localities.setdefault((postnr, town, t.get("addr:place") or None), len(localities) + 1)
        key = (sid, lid, round(lat / thin_lat), round(lon / thin_lon))
        if key not in points:
            points[key] = (round(lat * 1e5), round(lon * 1e5))
    box = [round(lat_min - BOX_MARGIN_DEG, 3), round(lat_max + BOX_MARGIN_DEG, 3),
           round(lon_min - BOX_MARGIN_DEG, 3), round(lon_max + BOX_MARGIN_DEG, 3)]
    return n, box


class Command(BaseCommand):
    help = "Build the offline place-name file for LeafSpy trips from OpenStreetMap .osm.pbf extract(s)."

    def add_arguments(self, parser):
        parser.add_argument("inputs", nargs="+", type=Path, help="OpenStreetMap .osm.pbf extract(s)")
        parser.add_argument("--out", type=Path, required=True, help="output file, e.g. /data/places.sqlite")

    def handle(self, *args, inputs, out, **options):
        try:
            import osmium
        except ImportError:
            raise CommandError("This command needs osmium: pip install osmium")
        for path in inputs:
            if not path.is_file():
                raise CommandError(f"{path} not found")

        thin_lat = THIN_M / 111_195
        thin_lon = THIN_M / (111_195 * 0.56)  # cos(56°); finer further south is harmless
        points, streets, localities = {}, {}, {}
        boxes, sources, total = [], [], 0
        for path in inputs:
            t0 = time.time()
            n, box = read_extract(osmium, path, thin_lat, thin_lon, points, streets, localities)
            self.stdout.write(f"{path.name}: {n} address points, box {box}, {time.time() - t0:.0f} s")
            total += n
            boxes.append(box)
            header = osmium.io.Reader(str(path), osmium.osm.osm_entity_bits.NOTHING).header()
            stamp = header.get("osmosis_replication_timestamp") or "unknown"
            sources.append(f"{path.name} (OSM data as of {stamp})")

        out.parent.mkdir(parents=True, exist_ok=True)
        tmp = out.with_suffix(".tmp")
        tmp.unlink(missing_ok=True)
        conn = sqlite3.connect(tmp)
        conn.executescript(SCHEMA)
        meta = {
            "source": "OpenStreetMap via Geofabrik: " + "; ".join(sources),
            "attribution": "© OpenStreetMap contributors",
            "attribution_url": "https://www.openstreetmap.org/copyright",
            "licence": "ODbL 1.0",
            "bbox": json.dumps(boxes),
            "built_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
            "address_points_in": str(total),
            "points": str(len(points)),
        }
        conn.executemany("INSERT INTO meta VALUES (?, ?)", meta.items())
        conn.executemany("INSERT INTO streets VALUES (?, ?)", ((i, s) for s, i in streets.items()))
        conn.executemany("INSERT INTO localities VALUES (?, ?, ?, ?)",
                         ((i, p, town, place) for (p, town, place), i in localities.items()))
        conn.executemany(
            "INSERT OR IGNORE INTO points VALUES (?, ?, ?, ?, ?)",
            ((cell_of(la / 1e5, lo / 1e5), la, lo, sid, lid) for (sid, lid, _, _), (la, lo) in points.items()),
        )
        conn.commit()
        conn.execute("VACUUM")
        conn.close()
        tmp.replace(out)
        self.stdout.write(f"{out}: {len(points)} points, {len(streets)} street names, "
                          f"{len(localities)} localities, {out.stat().st_size / 1e6:.1f} MB")
