"""Basemap data: a registry of open datasets, fetched once and held under
custody (URL + SHA-256 pinned in ``data/sources.lock.json``).

Rendering never touches the network. ``tycho fetch`` downloads anything missing,
records its hash on first fetch, and refuses a file whose hash no longer matches
the lock (trust on first use, then pinned).

Sources
- Natural Earth 1:10m/1:50m (public domain): coast, water, boundaries, names.
- GSHHG 2.3.7 full resolution (LGPL): detailed shorelines, lakes, rivers and
  borders for local maps (finer than about 1:2,000,000).
- GeoNames (CC BY 4.0): present-day towns of 500+ people for context, and national
  dumps for geocoding.
- Townlands.ie (ODbL): Irish townlands, civil parishes and counties.

Elevation tiles are handled by ``terrain.py`` and OpenStreetMap rivers by ``osm.py``.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import pickle
import urllib.request
import zipfile
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import shapefile
import shapely
from shapely.geometry import Point, box, shape

ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = ROOT / "data"
LOCK = DATA_DIR / "sources.lock.json"
CACHE_DIR = DATA_DIR / "cache"
NE_BASE = "https://naciscdn.org/naturalearth"

SOURCES = {
    "naturalearth": {"name": "Natural Earth", "licence": "public domain",
                     "terms": "https://www.naturalearthdata.com/about/terms-of-use/"},
    "gshhg": {"name": "GSHHG 2.3.7 (Wessel & Smith)", "licence": "LGPL-3.0-or-later",
              "terms": "https://www.soest.hawaii.edu/pwessel/gshhg/"},
    "geonames": {"name": "GeoNames", "licence": "CC BY 4.0", "terms": "https://www.geonames.org/about.html"},
    "copernicus": {"name": "Copernicus DEM GLO-90", "licence": "Copernicus DEM licence (free, attribution)",
                   "terms": "https://spacedata.copernicus.eu/documents/20123/121286/CSCDA_ESA_Mission-specific+Annex_31_Oct_22.pdf"},
    "townlands": {"name": "Townlands.ie (© OpenStreetMap contributors)", "licence": "ODbL 1.0",
                  "terms": "https://www.townlands.ie/page/download/"},
}


@dataclass(frozen=True)
class Layer:
    key: str  # tycho's name for the layer
    source: str  # key into SOURCES
    url: str
    file: str  # path under data/
    members: tuple[str, ...] = ()  # shapefile stems inside the archive (empty: the only one)
    purpose: str = ""
    fmt: str = "shp"  # shp | geonames
    rolling: bool = False  # upstream republishes in place (GeoNames: daily; Townlands.ie: from time to time)

    @property
    def path(self) -> Path:
        return DATA_DIR / self.file


def _ne(key, scale, theme, name, purpose):
    stem = f"ne_{scale}_{name}"
    return Layer(key, "naturalearth", f"{NE_BASE}/{scale}/{theme}/{stem}.zip", f"naturalearth/{stem}.zip",
                 purpose=purpose)


# Countries whose full GeoNames dumps are fetched for geocoding. Add a code to
# widen coverage; cities500 already covers towns of 500+ people everywhere.
GAZETTEER_COUNTRIES = ["US", "CA", "IE", "GB", "DE", "UA", "FR", "NL"]

GSHHG_URL = "https://www.soest.hawaii.edu/pwessel/gshhg/gshhg-shp-2.3.7.zip"
GSHHG_FILE = "gshhg/gshhg-shp-2.3.7.zip"


def _gs(key, members, purpose):
    return Layer(key, "gshhg", GSHHG_URL, GSHHG_FILE, tuple(members), purpose)


LAYERS: dict[str, Layer] = {
    l.key: l
    for l in [
        _ne("land", "10m", "physical", "land", "land polygons (coast)"),
        _ne("minor_islands", "10m", "physical", "minor_islands", "small islands missing from land"),
        _ne("lakes", "10m", "physical", "lakes", "lakes and reservoirs"),
        _ne("lakes_na", "10m", "physical", "lakes_north_america", "supplementary North American lakes"),
        _ne("lakes_eu", "10m", "physical", "lakes_europe", "supplementary European lakes"),
        _ne("rivers", "10m", "physical", "rivers_lake_centerlines", "principal rivers"),
        _ne("rivers_na", "10m", "physical", "rivers_north_america", "supplementary North American rivers"),
        _ne("rivers_eu", "10m", "physical", "rivers_europe", "supplementary European rivers"),
        _ne("marine", "10m", "physical", "geography_marine_polys", "named seas, gulfs, bays, straits"),
        _ne("regions", "10m", "physical", "geography_regions_polys", "named physical regions"),
        _ne("countries", "10m", "cultural", "admin_0_countries", "modern countries (polygons, names)"),
        _ne("country_lines", "10m", "cultural", "admin_0_boundary_lines_land", "modern international boundaries"),
        _ne("states", "10m", "cultural", "admin_1_states_provinces", "modern states/provinces (polygons, names)"),
        _ne("state_lines", "10m", "cultural", "admin_1_states_provinces_lines", "modern state/province boundaries"),
        _ne("places", "10m", "cultural", "populated_places", "modern populated places for context"),
        _ne("counties_us", "10m", "cultural", "admin_2_counties", "US counties (geocoding and county-level places)"),
        _ne("land_50m", "50m", "physical", "land", "generalised land for inset locators"),
        _ne("countries_50m", "50m", "cultural", "admin_0_countries", "generalised countries for inset locators"),
        _ne("lakes_50m", "50m", "physical", "lakes", "generalised lakes for inset locators"),
        Layer("relief_50m", "naturalearth", "https://naciscdn.org/naturalearth/50m/raster/SR_50M.zip",
              "naturalearth/SR_50M.zip", purpose="shaded relief for small-scale maps", fmt="raster"),
        _gs("land_f", ["GSHHS_shp/f/GSHHS_f_L1"], "full-resolution shoreline (local maps)"),
        _gs("lakes_f", ["GSHHS_shp/f/GSHHS_f_L2"], "full-resolution lakes (local maps)"),
        _gs("lake_islands_f", ["GSHHS_shp/f/GSHHS_f_L3"], "islands in lakes (local maps)"),
        _gs("rivers_f", [f"WDBII_shp/f/WDBII_river_f_L{n:02d}" for n in range(1, 5)],
            "full-resolution permanent rivers (local maps)"),
        _gs("borders_f", ["WDBII_shp/f/WDBII_border_f_L1"], "full-resolution national borders (local maps)"),
        _gs("state_borders_f", ["WDBII_shp/f/WDBII_border_f_L2"], "full-resolution internal borders (local maps)"),
        Layer("towns", "geonames", "https://download.geonames.org/export/dump/cities500.zip",
              "geonames/cities500.zip", purpose="present-day towns of 500+ people", fmt="geonames",
              rolling=True),
        Layer("gn_admin1", "geonames", "https://download.geonames.org/export/dump/admin1CodesASCII.txt",
              "geonames/admin1CodesASCII.txt", purpose="names of first-level divisions (geocoding)",
              fmt="table", rolling=True),
        Layer("gn_admin2", "geonames", "https://download.geonames.org/export/dump/admin2Codes.txt",
              "geonames/admin2Codes.txt", purpose="names of second-level divisions (geocoding)",
              fmt="table", rolling=True),
        *[Layer(f"gn_{cc}", "geonames", f"https://download.geonames.org/export/dump/{cc}.zip",
                f"geonames/{cc}.zip", purpose=f"full {cc} gazetteer: villages, townlands, townships (geocoding)",
                fmt="geonames-full", rolling=True)
          for cc in GAZETTEER_COUNTRIES],
        Layer("ie_townlands", "townlands", "https://www.townlands.ie/static/downloads/townlands-no-geom.csv.zip",
              "townlands/townlands-no-geom.csv.zip", purpose="Irish townlands, all 32 counties (geocoding)",
              fmt="townlands", rolling=True),
        Layer("ie_counties", "townlands", "https://www.townlands.ie/static/downloads/counties.zip",
              "townlands/counties.zip", purpose="Irish counties, all 32 (county-only places as areas)",
              rolling=True),
        Layer("ie_parishes", "townlands", "https://www.townlands.ie/static/downloads/civil_parishes-no-geom.csv.zip",
              "townlands/civil_parishes-no-geom.csv.zip", purpose="Irish civil parishes (geocoding)",
              fmt="townlands", rolling=True),
    ]
}

# `tycho fetch` gets "base"; GSHHG (150 MB) is opt-in with `tycho fetch detail`;
# full national gazetteers for geocoding family places with `tycho fetch gazetteer`.
_GAZ = [k for k, l in LAYERS.items() if l.fmt in ("geonames-full", "townlands") or k == "ie_counties"]
GROUPS = {
    "base": [k for k, l in LAYERS.items() if l.source != "gshhg" and k not in _GAZ],
    "detail": [k for k, l in LAYERS.items() if l.source == "gshhg"],
    "gazetteer": _GAZ,
}


def available(key: str) -> bool:
    return LAYERS[key].path.exists()


def _sha256(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def read_lock() -> dict:
    return json.loads(LOCK.read_text()) if LOCK.exists() else {}


def fetch(keys: list[str] | None = None, *, log=print) -> dict:
    """Download missing archives and pin their hashes. Returns the lock."""
    lock = read_lock()
    wanted: list[str] = []
    for k in keys or ["base"]:
        wanted += GROUPS.get(k, [k])
    done: set[str] = set()
    for key in wanted:
        layer = LAYERS[key]
        if layer.file in done:
            continue
        done.add(layer.file)
        layer.path.parent.mkdir(parents=True, exist_ok=True)
        fresh = not layer.path.exists()
        if fresh:
            log(f"fetch {layer.url}")
            req = urllib.request.Request(layer.url, headers={"User-Agent": "tycho-map-renderer/0.1"})
            tmp = layer.path.with_suffix(".part")
            with urllib.request.urlopen(req, timeout=300) as r, tmp.open("wb") as f:
                while chunk := r.read(1 << 20):
                    f.write(chunk)
            tmp.rename(layer.path)
        digest = _sha256(layer.path)
        pinned = lock.get(layer.file)
        if pinned and pinned["sha256"] != digest and fresh and layer.rolling:
            log(f"re-pinned {layer.file} {digest[:12]} (rolling source; was {pinned['sha256'][:12]})")
            pinned = None
        if pinned and pinned["sha256"] != digest:
            raise RuntimeError(f"{layer.file}: sha256 {digest} does not match pinned {pinned['sha256']}. "
                               "Delete the file to re-fetch, or update the lock deliberately.")
        if not pinned:
            lock[layer.file] = {"url": layer.url, "sha256": digest, "source": layer.source}
            log(f"pinned {layer.file} {digest[:12]}")
    LOCK.write_text(json.dumps(dict(sorted(lock.items())), indent=2) + "\n")
    return lock


def custody(keys) -> list[dict]:
    """Provenance records for the layers a map used."""
    lock = read_lock()
    out = []
    for k in sorted(set(keys)):
        layer = LAYERS[k]
        src = SOURCES[layer.source]
        out.append({"layer": k, "file": layer.file, "members": list(layer.members), "url": layer.url,
                    "sha256": lock.get(layer.file, {}).get("sha256"), "source": src["name"],
                    "licence": src["licence"], "terms": src["terms"]})
    return out


@dataclass
class Feature:
    geom: object  # shapely geometry, lon/lat
    props: dict


@lru_cache(maxsize=None)
def load(key: str) -> tuple[Feature, ...]:
    """All features of a layer. Parsed data is cached as WKB under
    ``data/cache`` (derived and rebuildable; keyed by archive size and mtime)."""
    layer = LAYERS[key]
    if not layer.path.exists():
        hint = "tycho fetch detail" if layer.source == "gshhg" else "tycho fetch"
        raise FileNotFoundError(f"{layer.path} missing; run `{hint}`")
    st = layer.path.stat()
    cache = CACHE_DIR / f"{key}.{st.st_size}.{int(st.st_mtime)}.v{PARSE_VERSION}.pkl"
    if cache.exists():
        with cache.open("rb") as f:
            wkbs, props = pickle.load(f)
        return tuple(Feature(g, p) for g, p in zip(shapely.from_wkb(wkbs), props))
    if layer.fmt in ("table", "raster"):
        raise ValueError(f"{key} is a lookup table; use data.table()")
    if layer.fmt == "townlands":
        feats = _parse_townlands(layer)
    else:
        feats = _parse_geonames(layer) if layer.fmt.startswith("geonames") else _parse_shp(layer)
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    for old in CACHE_DIR.glob(f"{key}.*.pkl"):
        old.unlink()
    with cache.open("wb") as f:
        pickle.dump((shapely.to_wkb([x.geom for x in feats]), [x.props for x in feats]), f, protocol=5)
    return feats


@lru_cache(maxsize=None)
def _tree(key: str):
    feats = load(key)
    return shapely.STRtree([f.geom for f in feats]), feats


def query(key: str, bounds: tuple[float, float, float, float]) -> list[Feature]:
    """Features whose envelope intersects a lon/lat bbox."""
    tree, feats = _tree(key)
    return [feats[i] for i in sorted(tree.query(box(*bounds)))]


def _parse_shp(layer: Layer) -> tuple[Feature, ...]:
    feats = []
    with zipfile.ZipFile(layer.path) as z:
        names = z.namelist()
        stems = list(layer.members) or [next(n for n in names if n.lower().endswith(".shp"))[:-4]]
        for stem in stems:

            def member(ext: str, stem=stem):
                return io.BytesIO(z.read(next(n for n in names if n.lower() == (stem + ext).lower())))

            r = shapefile.Reader(shp=member(".shp"), shx=member(".shx"), dbf=member(".dbf"), encoding="utf-8",
                                 encodingErrors="replace")
            fields = [f[0] for f in r.fields[1:]]
            level = stem.rsplit("_", 1)[-1]
            for sr in r.iterShapeRecords():
                shp, rec = sr.shape, sr.record
                if shp is None or rec is None or shp.shapeType == 0 or not shp.points:
                    continue
                props = {k.lower(): v for k, v in zip(fields, rec)}
                props.setdefault("level", level)
                geom = shape(shp.__geo_interface__)  # type: ignore[arg-type]
                if not geom.is_valid:
                    geom = shapely.make_valid(geom)
                feats.append(Feature(geom, props))
    return tuple(feats)


# Full dumps keep populated places, administrative units and named localities
# (Irish townlands are PPLL/LCTY; US townships are ADM3; parishes are PRSH).
_FULL_CLASSES = {"P", "A", "L"}
_ISLANDS = {"ISL", "ISLS", "ISLT"}  # records often name only the island
PARSE_VERSION = 2  # bump when parsing changes so caches rebuild


def _parse_geonames(layer: Layer) -> tuple[Feature, ...]:
    cols = ["geonameid", "name", "asciiname", "alternatenames", "latitude", "longitude", "fclass", "fcode",
            "country", "cc2", "admin1", "admin2", "admin3", "admin4", "population", "elevation", "dem",
            "timezone", "modified"]
    full = layer.fmt == "geonames-full"
    feats = []
    with zipfile.ZipFile(layer.path) as z:
        member = next(n for n in z.namelist() if n.endswith(".txt") and "readme" not in n.lower())
        with z.open(member) as raw:
            rows = csv.reader(io.TextIOWrapper(raw, encoding="utf-8"), delimiter="\t", quoting=csv.QUOTE_NONE)
            for row in rows:
                d = dict(zip(cols, row))
                if full:
                    if d.get("fclass") not in _FULL_CLASSES and d.get("fcode") not in _ISLANDS:
                        continue
                elif d.get("fclass") != "P":
                    continue
                alts = [a for a in (d.get("alternatenames") or "").split(",") if a and not a.startswith("http")]
                feats.append(Feature(Point(float(d["longitude"]), float(d["latitude"])), {
                    "name": d["name"], "asciiname": d["asciiname"], "alt": alts[:40],
                    "geonameid": int(d["geonameid"]), "fclass": d["fclass"], "fcode": d["fcode"],
                    "country": d["country"], "admin1": d["admin1"], "admin2": d["admin2"],
                    "population": int(d["population"] or 0),
                }))
    return tuple(feats)


def _unmojibake(s: str) -> str:
    """townlands.ie CSVs are UTF-8 encoded twice ('MhichÃ­l')."""
    try:
        return s.encode("latin-1").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return s


NI_COUNTIES = {"antrim", "armagh", "down", "fermanagh", "londonderry", "derry", "tyrone"}
IE_PROVINCE = {
    **{c: "L" for c in ("carlow", "dublin", "kildare", "kilkenny", "laois", "longford", "louth", "meath", "offaly",
                        "westmeath", "wexford", "wicklow")},
    **{c: "M" for c in ("clare", "cork", "kerry", "limerick", "tipperary", "waterford")},
    **{c: "C" for c in ("galway", "leitrim", "mayo", "roscommon", "sligo")},
    **{c: "U" for c in ("cavan", "donegal", "monaghan")},
}


def _parse_townlands(layer: Layer) -> tuple[Feature, ...]:
    """Townlands and civil parishes. Each keeps its civil parish and county, so
    'Dunganstown, Whitechurch' can pick the Dunganstown that lies in Whitechurch."""
    parishes = {}
    if layer.key == "ie_townlands" and available("ie_parishes"):
        for f in load("ie_parishes"):
            parishes[f.props["osm_id"]] = f.props["name"]
    feats = []
    with zipfile.ZipFile(layer.path) as z:
        member = next(n for n in z.namelist() if n.endswith(".csv"))
        with z.open(member) as raw:
            for row in csv.DictReader(io.TextIOWrapper(raw, encoding="utf-8", errors="replace")):
                row = {k: _unmojibake(v or "") for k, v in row.items()}
                try:
                    lon, lat = float(row["LONGITUDE"]), float(row["LATITUDE"])
                except (KeyError, ValueError):
                    continue
                county = (row.get("CO_NAME") or row.get("CO_NAMES") or "").split(";")[0].strip()
                c = county.lower()
                cc, a1 = ("GB", "NIR") if c in NI_COUNTIES else ("IE", IE_PROVINCE.get(c, ""))
                name = row.get("NAME_EN") or row.get("NAME_TAG")
                alts = [x for x in (row.get("NAME_TAG"), row.get("NAME_GA"), row.get("ALT_NAME"), row.get("ALT_NAME_G"))
                        if x and x != name]
                parish = parishes.get(row.get("CP_OSM_ID", ""), row.get("CP_NAME", "")) if layer.key == "ie_townlands" \
                    else ""
                feats.append(Feature(Point(lon, lat), {
                    "name": name, "asciiname": name, "alt": alts, "osm_id": row.get("OSM_ID", ""),
                    "geonameid": -abs(int(row.get("OSM_ID") or 0)) or None,
                    "fclass": "L" if layer.key == "ie_townlands" else "A",
                    "fcode": "TWNL" if layer.key == "ie_townlands" else "PRSH",
                    "country": cc, "admin1": a1, "admin2": "", "population": 0,
                    "parish": parish, "county": county, "barony": row.get("BAR_NAME", ""),
                    "url": row.get("T_IE_URL", ""),
                }))
    return tuple(feats)


@lru_cache(maxsize=None)
def table(key: str) -> list[list[str]]:
    """Rows of a tab-separated lookup file (GeoNames admin codes)."""
    layer = LAYERS[key]
    if not layer.path.exists():
        raise FileNotFoundError(f"{layer.path} missing; run `tycho fetch`")
    with layer.path.open(encoding="utf-8") as f:
        return [line.rstrip("\n").split("\t") for line in f if line.strip()]


def load_geojson(path: Path) -> tuple[Feature, ...]:
    """User-supplied layers (historical county lines, parish boundaries...)."""
    doc = json.loads(Path(path).read_text())
    feats = doc["features"] if doc.get("type") == "FeatureCollection" else [doc]
    return tuple(Feature(shape(f["geometry"]), {k.lower(): v for k, v in (f.get("properties") or {}).items()})
                 for f in feats if f.get("geometry"))
