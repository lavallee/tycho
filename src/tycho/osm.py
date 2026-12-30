"""Named local waterways from OpenStreetMap, for large-scale maps.

Natural Earth and GSHHG carry only big rivers, and GSHHG's are unnamed. For
local maps (finer than about 1:1,500,000) Tycho can use OpenStreetMap rivers
and canals, fetched once per 1° tile through the Overpass API with
``tycho fetch osm SPEC...`` and pinned like every other file. Rendering never
queries the network; without tiles the map falls back to Natural Earth/GSHHG
and the audit says which tiles are missing.

Data © OpenStreetMap contributors, ODbL 1.0.
"""
from __future__ import annotations

import json
import math
import time
import urllib.parse
import urllib.request
from functools import lru_cache
from pathlib import Path

from shapely.geometry import LineString

from . import data

OVERPASS = "https://overpass-api.de/api/interpreter"
OSM_DIR = data.DATA_DIR / "osm" / "waterways"
LOCAL_SCALE = 1.5e6  # finer than this: use OSM waterways when present
CREDIT = "OpenStreetMap waterways, © OpenStreetMap contributors (ODbL)"
SIMPLIFY_DEG = 0.0003  # ~30 m: invisible at any print scale Tycho uses for OSM


def tile_id(lat: int, lon: int) -> str:
    return f"{'N' if lat >= 0 else 'S'}{abs(lat):02d}{'E' if lon >= 0 else 'W'}{abs(lon):03d}"


def tiles_for(bounds) -> list[tuple[int, int]]:
    w, s, e, n = bounds
    return [(la, lo) for la in range(math.floor(s), math.ceil(n)) for lo in range(math.floor(w), math.ceil(e))]


def tile_path(lat: int, lon: int) -> Path:
    return OSM_DIR / f"{tile_id(lat, lon)}.json"


def _query(lat: int, lon: int) -> dict:
    q = (f'[out:json][timeout:180];(way["waterway"~"^(river|canal)$"]'
         f'({lat},{lon},{lat + 1},{lon + 1}););out tags geom;')
    body = urllib.parse.urlencode({"data": q}).encode()
    req = urllib.request.Request(OVERPASS, data=body, headers={"User-Agent": "tycho-map-renderer/0.1"})
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=240) as r:
                return json.loads(r.read())
        except Exception:  # Overpass rate limits and times out under load: back off
            if attempt == 3:
                raise
            time.sleep(20 * (attempt + 1))
    raise RuntimeError("unreachable")


def fetch_tiles(bounds, log=print) -> dict:
    OSM_DIR.mkdir(parents=True, exist_ok=True)
    lock = data.read_lock()
    got, failed = 0, []
    for la, lo in tiles_for(bounds):
        path = tile_path(la, lo)
        rel = str(path.relative_to(data.DATA_DIR))
        fresh = not path.exists()
        if fresh:
            try:
                raw = _query(la, lo)
            except Exception as ex:  # one bad tile must not lose the others' pins; plan() reports it missing
                failed.append(tile_id(la, lo))
                log(f"OSM waterways {tile_id(la, lo)} not fetched ({ex}); re-run to retry")
                continue
            ways = []
            for el in raw.get("elements", []):
                pts = [(p["lon"], p["lat"]) for p in el.get("geometry") or []]
                if len(pts) < 2:
                    continue
                g = LineString(pts).simplify(SIMPLIFY_DEG)
                t = el.get("tags") or {}
                ways.append({"id": el["id"], "type": t.get("waterway"),
                             "name": t.get("name") or t.get("name:en") or "",
                             "coords": [[round(x, 5), round(y, 5)] for x, y in g.coords]})
            doc = {"tile": tile_id(la, lo), "osm_base": (raw.get("osm3s") or {}).get("timestamp_osm_base"),
                   "licence": "ODbL 1.0, © OpenStreetMap contributors", "ways": ways}
            path.write_text(json.dumps(doc, ensure_ascii=False, separators=(",", ":")))
            got += 1
            log(f"fetched OSM waterways {tile_id(la, lo)}: {len(ways)} ways")
            time.sleep(2)
        digest = data._sha256(path)
        pin = lock.get(rel)
        if fresh:
            pin = None  # OpenStreetMap changes daily, so a new download is pinned again, not refused
        if pin and pin["sha256"] != digest:
            raise RuntimeError(f"{rel}: sha256 does not match its pin")
        if not pin:
            lock[rel] = {"url": OVERPASS, "sha256": digest, "source": "osm"}
    data.LOCK.write_text(json.dumps(dict(sorted(lock.items())), indent=2) + "\n")
    return {"fetched": got, "failed": failed} if failed else {"fetched": got}


def plan(frame) -> dict:
    if frame.scale_denominator() > LOCAL_SCALE:
        return {"use": False, "reason": "small scale"}
    gb = frame.geo_bounds(pad=0)
    missing = [tile_id(la, lo) for la, lo in tiles_for(gb) if not tile_path(la, lo).exists()]
    return {"use": not missing, "missing": missing, "hint": "tycho fetch osm <spec>" if missing else ""}


@lru_cache(maxsize=128)
def _tile(lat: int, lon: int) -> tuple:
    return tuple(json.loads(tile_path(lat, lon).read_text())["ways"])


def waterways(bounds) -> list[dict]:
    """Ways in ``bounds``, deduplicated across tiles (a way crossing a tile edge
    is returned by both tiles)."""
    seen, out = set(), []
    for la, lo in tiles_for(bounds):
        if not tile_path(la, lo).exists():
            continue  # an all-sea or unfetched edge tile; plan() decides whether OSM is used at all
        for w in _tile(la, lo):
            if w["id"] in seen:
                continue
            seen.add(w["id"])
            out.append(w)
    return out
