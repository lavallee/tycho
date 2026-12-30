"""Offline geocoding of genealogical place names.

Input: a ``genealogy-place-mentions/1`` document (``flipgen export
place-mentions``, or anything else that writes the format; see
docs/interchange.md). Output: a Tycho gazetteer (a JSON list of places with
coordinates, precision and the evidence of how each was located) plus a list
of names that could not be located.

Everything runs against the pinned GeoNames and Natural Earth files: no
network, no paid geocoder, and every placement says how it was reached.

Place strings in family records are written most-specific first
("Dunganstown, Whitechurch", "Clay Twp., Spencer Co., IN",
"Hirsau, OA. Calw, Wuerttemberg"). Parts to the right narrow the
search (country, state, historic region, county); parts to the left are the
locality and, when present, a parent parish or town that the locality must
lie near. Where a name stays ambiguous, the candidate nearest the same
person's other places wins, and the result is flagged.
"""
from __future__ import annotations

import json
import math
import re
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import yaml

from . import data

MENTIONS_FORMAT = "genealogy-place-mentions/1"
GAZETTEER_FORMAT = "tycho-gazetteer/1"

US_STATES = {"AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "DC", "FL", "GA", "HI", "ID", "IL", "IN", "IA", "KS",
             "KY", "LA", "ME", "MD", "MA", "MI", "MN", "MS", "MO", "MT", "NE", "NV", "NH", "NJ", "NM", "NY", "NC",
             "ND", "OH", "OK", "OR", "PA", "RI", "SC", "SD", "TN", "TX", "UT", "VT", "VA", "WA", "WV", "WI", "WY"}
CA_PROVINCES = {"ON": "08", "QC": "10", "NS": "07", "NB": "04", "PE": "09", "NL": "05", "MB": "03", "BC": "02",
                "AB": "01", "SK": "11"}

EXPAND = {"phila": "philadelphia", "st": "saint", "ste": "sainte", "mt": "mount", "ft": "fort"}


def norm(s: str) -> str:
    """Comparison key: accents folded, German/Dutch digraphs folded, punctuation
    dropped, common abbreviations expanded."""
    s = s.replace("ß", "ss").replace("’", "'")
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()
    s = re.sub(r"[^a-z0-9]+", " ", s).strip()
    s = s.replace("ue", "u").replace("oe", "o").replace("ae", "a").replace("ss", "s")
    words = [EXPAND.get(w, w) for w in s.split()]
    return " ".join(words)


# Context words: country, first-level division(s). Keys are normalised.
REGIONS: dict[str, tuple[str, frozenset | None]] = {}


def _reg(names, cc, admin1=None):
    for n in names:
        REGIONS[norm(n)] = (cc, frozenset(admin1) if admin1 else None)


_reg(["usa", "united states", "us"], "US")
_reg(["canada", "upper canada", "canada west"], "CA")
_reg(["ontario", "upper canada"], "CA", ["08"])
_reg(["quebec", "lower canada", "canada east"], "CA", ["10"])
_reg(["nova scotia"], "CA", ["07"])
_reg(["ireland", "eire"], "IE")
_reg(["northern ireland", "ulster"], "GB", ["NIR"])
_reg(["england"], "GB", ["ENG"])
_reg(["wales"], "GB", ["WLS"])
_reg(["scotland"], "GB", ["SCT"])
_reg(["great britain", "united kingdom", "uk", "britain"], "GB")
_reg(["germany", "deutschland", "prussia", "preussen"], "DE")
_reg(["wurttemberg", "wurtemberg", "wuerttemberg", "baden", "baden wurttemberg", "swabia"], "DE", ["01"])
_reg(["bavaria", "bayern"], "DE", ["02"])
_reg(["hessen", "hesse", "hesse kassel", "kurhessen"], "DE", ["05"])
_reg(["hanover kingdom", "lower saxony", "niedersachsen"], "DE", ["06"])
_reg(["ukraine"], "UA")
_reg(["podolia", "podolia governorate", "podolsk"], "UA", ["09", "23"])
_reg(["volhynia", "volyn"], "UA", ["24", "19", "27"])
_reg(["france"], "FR")
_reg(["netherlands", "holland"], "NL")
_reg(["plymouth colony", "massachusetts bay", "massachusetts bay colony"], "US", ["MA"])
_reg(["west new jersey", "east new jersey"], "US", ["NJ"])
_reg(["dutch east indies", "indonesia"], "ID")
for _st, _name in [("MA", "massachusetts"), ("PA", "pennsylvania"), ("NY", "new york state"), ("NJ", "new jersey"),
                   ("VA", "virginia"), ("NC", "north carolina"), ("OH", "ohio"), ("IN", "indiana"), ("IL", "illinois"),
                   ("IA", "iowa"), ("KY", "kentucky"), ("TN", "tennessee"), ("CA", "california"), ("DE", "delaware"),
                   ("MD", "maryland"), ("NH", "new hampshire"), ("CT", "connecticut"), ("RI", "rhode island"),
                   ("GA", "georgia"), ("KS", "kansas")]:
    _reg([_name], "US", [_st])
# Historic labels that do not narrow to one modern country.
# Historic labels wider than one modern country: they narrow to the successor states.
_RUSSIAN_EMPIRE = ["UA", "RU", "BY", "PL", "LT", "LV", "EE", "MD", "FI", "GE"]
_HABSBURG = ["AT", "CZ", "SK", "HU", "PL", "UA", "RO", "SI", "HR", "IT", "RS", "BA"]
VAGUE = {norm(k): v for k, v in {"russia": _RUSSIAN_EMPIRE, "russian empire": _RUSSIAN_EMPIRE,
                                 "pale of settlement": _RUSSIAN_EMPIRE, "austria": _HABSBURG,
                                 "austria hungary": _HABSBURG, "europe": None}.items()}

# Abbreviated English and Welsh counties used in parish and probate citations.
_ENGLISH_COUNTIES = {
    "wilts": "wiltshire", "worcs": "worcestershire", "beds": "bedfordshire", "hunts": "huntingdonshire",
    "berks": "berkshire", "bucks": "buckinghamshire", "glos": "gloucestershire", "northants": "northamptonshire",
    "oxon": "oxfordshire", "lancs": "lancashire", "yorks": "yorkshire", "derbys": "derbyshire", "notts": "nottinghamshire",
    "hants": "hampshire", "herts": "hertfordshire", "cambs": "cambridgeshire", "leics": "leicestershire",
    "lincs": "lincolnshire", "staffs": "staffordshire", "warks": "warwickshire", "salop": "shropshire",
}
ENGLISH_COUNTIES = {norm(k): norm(v) for k, v in _ENGLISH_COUNTIES.items()}
COUNTY_WORDS = {norm(x) for x in _ENGLISH_COUNTIES.values()} | {norm(x) for x in {
    "suffolk", "norfolk", "essex", "kent", "surrey", "sussex", "devon", "cornwall", "dorset", "somerset",
    "durham", "cumberland", "westmorland", "northumberland", "cheshire", "middlesex", "rutland", "herefordshire",
    "pembrokeshire", "glamorgan", "carmarthenshire", "cardiganshire", "montgomeryshire", "denbighshire",
    "flintshire", "merionethshire", "radnorshire", "breconshire", "monmouthshire", "anglesey", "caernarvonshire",
}}

PRECISION_ORDER = ["address", "settlement", "townland", "locality", "parish", "township", "island", "parent", "county", "region",
                   "country"]
FCODE_PRECISION = {"TWNL": "townland", "ISL": "island", "ISLS": "island", "ISLT": "island", "PPLL": "locality", "LCTY": "locality", "PRSH": "parish", "ADM3": "township", "ADM4": "township",
                   "ADM2": "county", "ADM2H": "county", "ADMD": "county", "ADMDH": "county", "ADM1": "region",
                   "ADM1H": "region"}
FCODE_RANK = {"PPLC": 0, "PPLA": 1, "PPLA2": 2, "PPLA3": 3, "PPL": 4, "PPLA4": 4, "PPLX": 6, "PPLH": 5, "PPLL": 7,
              "TWNL": 7,
              "ADM3": 8, "LCTY": 9, "PRSH": 9, "ADM4": 10, "PPLF": 11, "PPLQ": 12, "PPLW": 13}


_STRIP_PREFIX = re.compile(r"^(?:township of|town of|city of|borough of|village of|parish of|county of|county|"
                           r"municipality of|civil parish of|isle of|island of)\s+")
_STRIP_SUFFIX = re.compile(r"\s+(?:township|twp|county|co|parish|meeting house|monthly meeting|hundred|hd|"
                           r"landkreis|raion|oblast|terytorialna hromada|island|islands)$")


def base_name(s: str) -> str:
    n = norm(s)
    n = _STRIP_PREFIX.sub("", n)
    n = _STRIP_SUFFIX.sub("", n)
    return n


# ---------------------------------------------------------------------------
@dataclass
class Entry:
    gid: int
    name: str
    lon: float
    lat: float
    cc: str
    a1: str
    a2: str
    fclass: str
    fcode: str
    pop: int
    parent: str = ""  # normalised civil parish (Irish townlands)
    county: str = ""


def _km(a: tuple[float, float], b: tuple[float, float]) -> float:
    (lon1, lat1), (lon2, lat2) = a, b
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    x = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 6371.0 * 2 * math.asin(min(1.0, math.sqrt(x)))


class Gazetteer:
    """Name index over GeoNames: full national dumps where fetched, cities500
    elsewhere."""

    def __init__(self):
        self.by_name: dict[str, list[Entry]] = defaultdict(list)
        self.layers: list[str] = []
        full = {k[3:] for k in data.GROUPS["gazetteer"] if k.startswith("gn_") and data.available(k)}
        seen: set[int] = set()
        for cc in sorted(full):
            self._add(f"gn_{cc}", seen)
        for key in ("ie_parishes", "ie_townlands"):
            if data.available(key):
                self._add(key, seen)
        if data.available("towns"):
            self._add("towns", seen, skip_countries=full)
        self.counties = {}
        if data.available("counties_us"):
            self.layers.append("counties_us")
            for f in data.load("counties_us"):
                p = f.props
                self.counties[(p.get("region"), base_name(p.get("name") or ""))] = {
                    "fips": p.get("fips"), "name": p.get("name"), "lon": float(p.get("longitude")),
                    "lat": float(p.get("latitude"))}

    def _add(self, key: str, seen: set, skip_countries: set | None = None):
        self.layers.append(key)
        for f in data.load(key):
            p = f.props
            if p["geonameid"] in seen or (skip_countries and p["country"] in skip_countries):
                continue
            seen.add(p["geonameid"])
            e = Entry(p["geonameid"], p["name"], f.geom.x, f.geom.y, p["country"], p.get("admin1") or "",
                      p.get("admin2") or "", p.get("fclass", "P"), p.get("fcode", "PPL"), p.get("population") or 0,
                      base_name(p.get("parish") or ""), p.get("county") or "")
            names = [p["name"], p.get("asciiname") or p["name"]]
            names += [a for a in p.get("alt") or [] if len(a) < 40 and (a.isascii() or any("À" <= c <= "ž" for c in a))]
            keys = {k for n in names for k in (norm(n), base_name(n))}
            for k in keys:
                if k:
                    self.by_name[k].append(e)

    def find(self, name: str, ctx: "Context", *, kinds=("P", "A", "L", "T")) -> list[Entry]:
        """Exact (normalised) name first; only if nothing matches, the base name
        with administrative words removed ("Township of Clay" -> "clay")."""
        for key in (norm(name), base_name(name)):
            out = [e for e in self.by_name.get(key, []) if e.fclass in kinds and ctx.allows(e)]
            if out:
                return out
        return []


@lru_cache(maxsize=1)
def gazetteer() -> Gazetteer:
    return Gazetteer()


# ---------------------------------------------------------------------------
@dataclass
class Context:
    allowed: list[tuple[str, frozenset | None]] = field(default_factory=list)  # (cc, admin1s)
    admin2: tuple[str, str, str] | None = None  # (cc, a1, a2)
    anchor: tuple[float, float] | None = None
    anchor_km: float = 35.0
    anchor_tight: bool = False  # a named parent locality: never widen past it
    anchor_decisive: bool = False  # nearest-to-anchor may settle a tie (parent locality, district seat)
    pref_a1: list = field(default_factory=list)  # states to try first when a county names none
    notes: list[str] = field(default_factory=list)

    def allows(self, e: Entry) -> bool:
        # Townland entries carry no GeoNames admin2 code; the anchor distance limits them instead.
        if self.admin2 and e.a2 and (e.cc, e.a1, e.a2) != self.admin2:
            return False
        if not self.allowed:
            return True
        return any(e.cc == cc and (a1 is None or e.a1 in a1) for cc, a1 in self.allowed)

    def narrow(self, cc: str, a1: frozenset | None):
        if not self.allowed:
            self.allowed = [(cc, a1)]
            return
        # Intersect: keep the more specific of compatible constraints.
        merged = []
        for c0, s0 in self.allowed:
            if c0 != cc:
                continue
            if s0 is None:
                merged.append((cc, a1))
            elif a1 is None:
                merged.append((cc, s0))
            else:
                inter = s0 & a1
                if inter:
                    merged.append((cc, frozenset(inter)))
        self.allowed = merged or [(cc, a1)]


@dataclass
class Result:
    query: str
    label: str
    lon: float | None = None
    lat: float | None = None
    precision: str = "unresolved"
    method: str = ""
    confidence: str = ""
    matched: str = ""
    geonameid: int | None = None
    cc: str = ""
    area: dict | None = None
    candidates: int = 0
    pending: list | None = None  # ambiguous candidates awaiting the family-cluster pass
    explicit: bool = False  # the place string itself named a country/region/county
    needs_hint: bool = False  # no context at all: resolve only with the person's other places
    a1: str = ""
    reason: str = ""

    @property
    def ok(self) -> bool:
        return self.lon is not None


_YEARISH = re.compile(r"\s*(?:~|ca\.\s*)?\b1[0-9]\d\d\b.*$")
_RELIGIOUS = re.compile(r"\s+(?:MM|MH|RC|PR|C of E|Mtg|Meeting|Church|CoI|Presbyterian|Parish Church)\.?$", re.I)


def _split(place: str) -> list[str]:
    s = re.sub(r"\[[^\]]*\]|\([^)]*\)", "", place)
    s = _YEARISH.sub("", s) if not re.match(r"^\d", s) else s
    parts = [p.strip(" ;") for p in s.split(",")]
    return [p for p in parts if p]


def _county_part(part: str) -> tuple[str, str] | None:
    """('Spencer', 'suffix') for 'Spencer Co.'; ('Wexford', 'prefix') for 'Co. Wexford'."""
    m = re.match(r"^(?:Co\.|County)\s+(.+)$", part)
    if m:
        return m.group(1), "prefix"
    m = re.match(r"^(.+?)\s+(?:Co\.?|County)$", part)
    if m:
        return m.group(1), "suffix"
    n = norm(part).rstrip(".")
    if n in ENGLISH_COUNTIES:
        return ENGLISH_COUNTIES[n], "shire"
    if n in COUNTY_WORDS or n.endswith("shire"):
        return n, "shire"
    return None


def geocode_one(place: str, gz: Gazetteer, hints: list[tuple[str, frozenset | None]] | None = None,
                pref_a1: list[str] | None = None) -> Result:
    parts = _split(place)
    res = Result(query=place, label=parts[0] if parts else place)
    if not parts:
        res.reason = "empty"
        return res
    ctx = Context()
    county = None
    oberamt = None
    rest = list(parts)
    # Consume context from the right.
    while rest:
        last = rest[-1]
        n = norm(last)
        if last.upper() in US_STATES and len(last) == 2:
            ctx.narrow("US", frozenset([last.upper()]))
        elif last.upper() in CA_PROVINCES and len(last) == 2:
            ctx.narrow("CA", frozenset([CA_PROVINCES[last.upper()]]))
        elif re.fullmatch(r"[A-Z]{2}/[A-Z]{2}", last) and all(x in US_STATES for x in last.split("/")):
            ctx.narrow("US", frozenset(last.split("/")))
        elif n in REGIONS:
            ctx.narrow(*REGIONS[n])
        elif n in VAGUE:
            if VAGUE[n] and not ctx.allowed:
                ctx.allowed = [(cc, None) for cc in VAGUE[n]]
            ctx.notes.append(f"historic '{last}' read as its successor states")
        elif re.match(r"^(?:OA|Oberamt|Amt|R\.?B\.?|Regierungsbezirk|Uyezd|Kreis)\b", last, re.I) or \
                re.search(r"\b(?:Uyezd|Amts?)$", last):
            name = re.sub(r"^(?:OA|Oberamt|Amt|R\.?B\.?|Regierungsbezirk|Kreis)\.?\s*|\s+(?:Uyezd|Amts?)$", "", last).strip()
            oberamt = oberamt or name
        elif _county_part(last):
            county = county or _county_part(last)
        else:
            break
        rest.pop()
        if not rest:
            break
    # "Spencer Co." with no state is not context enough: which state's county?
    explicit = bool(ctx.allowed or oberamt or (county and county[1] != "suffix"))
    if county and county[1] == "shire" and not ctx.allowed:
        ctx.narrow("GB", frozenset(["ENG", "WLS"]))  # "Lyme Regis, Dorset", "Haworth, Yorks."
    if not ctx.allowed and hints:
        ctx.allowed = list(hints)
        ctx.pref_a1 = list(pref_a1 or [])
        ctx.notes.append("country taken from the same person's other places")
    elif not explicit and not hints:
        res.needs_hint = True
        res.reason = "no country or region named"
        return res

    # County: a point (and for US counties, an area to draw).
    county_hit = None
    if county:
        cname, style = county
        cname = US_COUNTY_ALIASES.get(norm(cname), cname)
        if any(cc == "US" for cc, _ in ctx.allowed):
            for cc, a1s in ctx.allowed:
                if cc != "US":
                    continue
                for st in (sorted(a1s) if a1s else ctx.pref_a1 + sorted(US_STATES - set(ctx.pref_a1))):
                    for alt in re.split(r"/", cname):
                        c = gz.counties.get((st, base_name(alt)))
                        if c:
                            county_hit = ("US", st, c)
                            break
                    if county_hit:
                        break
        if county_hit:
            _, st, c = county_hit
            for e in gz.find(c["name"], Context(allowed=[("US", frozenset([st]))]), kinds=("A",)):
                if e.fcode == "ADM2":
                    ctx.admin2 = ("US", st, e.a2)
                    break
            ctx.anchor, ctx.anchor_km = (c["lon"], c["lat"]), 80
            ctx.narrow("US", frozenset([st]))
        else:
            look = ctx if ctx.allowed else Context(allowed=[("IE", None), ("GB", frozenset(["NIR"]))])
            hits = [e for e in gz.find(cname, look, kinds=("A",)) if e.fcode.startswith("ADM")]
            hits.sort(key=lambda e: (e.fcode not in ("ADM2", "ADM2H"), e.fcode.endswith("H")))
            if hits:
                e = hits[0]
                county_hit = (e.cc, e.a1, {"name": e.name, "lon": e.lon, "lat": e.lat, "gid": e.gid})
                ctx.narrow(e.cc, frozenset([e.a1]) if e.a1 else None)
                if e.fcode == "ADM2":
                    ctx.admin2 = (e.cc, e.a1, e.a2)
                ctx.anchor, ctx.anchor_km = (e.lon, e.lat), 80

    if oberamt:
        hits = gz.find(oberamt, ctx, kinds=("P",))
        if hits:
            e = min(hits, key=lambda e: FCODE_RANK.get(e.fcode, 20))
            ctx.anchor, ctx.anchor_km, ctx.anchor_decisive = (e.lon, e.lat), 60, True
            ctx.notes.append(f"in the district of {e.name}")

    # Settlements: rest[0] is the locality; rest[1:] are parent localities.
    names = [_settlement_name(r) for r in rest]
    names = [n for n in names if n]
    parent = None
    for pname in reversed(names[1:]):
        cands = _near(_find_first(gz, _alternatives(pname), ctx), ctx, keep_if_empty=False)
        if cands:
            e = _best(cands, anchor=ctx.anchor)
            parent = e
            ctx.anchor, ctx.anchor_km, ctx.anchor_tight, ctx.anchor_decisive = (e.lon, e.lat), 25, True, True
            ctx.narrow(e.cc, frozenset([e.a1]) if e.a1 else None)
            ctx.notes.append(f"parent locality {e.name}")
    if names:
        alts = _alternatives(names[0])
        res.label = _display(rest[0])
        if len(names) > 1:
            # A townland named with its civil parish: take the one in that parish.
            pnames = {base_name(a) for n in names[1:] for a in _alternatives(n)}
            look = Context(allowed=ctx.allowed, admin2=None)
            inparish = [e for a in alts for e in gz.find(a, look) if e.parent and e.parent in pnames]
            if inparish:
                e = _best(inparish, anchor=ctx.anchor)
                res.candidates = len(inparish)
                _fill(res, e, "in-named-parish", ctx, "high" if len(_distinct(inparish)) == 1 else "medium")
                return res
        cands = _near(_find_first(gz, alts, ctx), ctx)
        if cands and _RELIGIOUS.search(rest[0]):
            # "Whitechurch RC": a church parish; prefer the parish over same-named townlands.
            parishes = [e for e in cands if e.fcode == "PRSH"]
            if parishes:
                cands = parishes
        if cands:
            res.candidates = len(cands)
            distinct = _distinct(cands)
            if len(distinct) == 1 or (ctx.anchor is not None and ctx.anchor_decisive):
                e = _best(cands, anchor=ctx.anchor)
                return _fill(res, e, "anchored" if ctx.anchor and len(distinct) > 1 else "unique", ctx,
                             "high" if len(distinct) == 1 else "medium")
            res.pending = distinct
            res.explicit = explicit
            res.reason = f"{len(distinct)} places named {names[0]!r}"
            return res
        if parent is not None:
            # The locality is not in the gazetteer: show it at its parent and say so.
            _fill(res, parent, "parent-locality", ctx, "low")
            res.precision = "parent"
            if re.match(r"^\d", names[0]):  # a street address: the town is the honest label
                res.label, res.precision = parent.name, FCODE_PRECISION.get(parent.fcode, "settlement")
            res.reason = f"{names[0]!r} not in gazetteer; shown at {parent.name}"
            return res
    if county_hit:
        cc, a1, c = county_hit
        res.lon, res.lat = c["lon"], c["lat"]
        res.precision, res.method, res.confidence = "county", "county", "high"
        res.matched, res.cc, res.a1 = c["name"], cc, a1
        res.geonameid = c.get("gid")
        res.label = _county_label(place, c, cc)
        if c.get("fips"):
            res.area = {"layer": "counties_us", "fips": c["fips"]}
        elif cc in ("IE", "GB") and county:
            irish = _irish_county(county[0])
            if irish:
                res.area = {"layer": "ie_counties", "name": irish}
                res.label = f"Co. {irish}"
        if names:
            # The locality is not in the gazetteer: map the county, never a guessed point.
            res.reason = f"{names[0]!r} not found; shown as its county"
        return res
    if ctx.allowed and len(ctx.allowed) == 1 and not names:
        cc, a1 = ctx.allowed[0]
        res.precision, res.reason = ("region" if a1 else "country"), "only a region or country is named"
        res.cc = cc
        return res
    res.reason = res.reason or "not found in gazetteer"
    return res


@lru_cache(maxsize=1)
def _irish_counties() -> dict[str, str]:
    if not data.available("ie_counties"):
        return {}
    return {base_name(f.props.get("name_tag") or ""): f.props.get("name_tag") for f in data.load("ie_counties")}


def _irish_county(name: str) -> str | None:
    n = base_name(name)
    return _irish_counties().get({"derry": "londonderry"}.get(n, n))


US_COUNTY_ALIASES = {"la": "los angeles", "phila": "philadelphia", "philadelphia": "philadelphia"}


def _settlement_name(part: str) -> str:
    n = _RELIGIOUS.sub("", part).strip()
    n = re.sub(r"\s+(?:Twp\.?|Twps\.?|Township|Hd\.?|Hundred)$", "", n).strip()
    return n


def _find_first(gz: "Gazetteer", alts: list[str], ctx: Context) -> list[Entry]:
    """'Haworth / Stanbury': the first alternative names the place; the others
    are only tried if it is not found."""
    for a in alts:
        hits = gz.find(a, ctx)
        if hits:
            return hits
    return []


def _display(part: str) -> str:
    """Map label: the record's own wording, minus meeting/church abbreviations
    and alternatives ('Haworth / Stanbury MM' -> 'Haworth')."""
    d = re.sub(r"\s+(?:MM|MH|RC|PR|Mtg)\.?$", "", part).strip()
    return _alternatives(d)[0] if re.search(r"\s/\s|\s&\s", d) else d


def _alternatives(name: str) -> list[str]:
    return [a.strip() for a in re.split(r"\s*/\s*|\s+&\s+|\s+and\s+", name) if a.strip()] or [name]


def _is_context(part: str) -> bool:
    n = norm(part)
    return n in REGIONS or (part.upper() in US_STATES and len(part) == 2) or n in VAGUE or bool(_county_part(part))


def _county_label(place: str, c: dict, cc: str) -> str:
    if cc == "US":
        return f"{c['name']} Co."
    if cc == "IE" or (cc == "GB" and "NIR" in str(c)):
        for p in _split(place):
            if _county_part(p):
                cname = _county_part(p)[0]
                return f"Co. {cname.title()}" if not p.startswith("Co.") else p
    for p in _split(place):
        if _county_part(p):
            return p
    return c["name"]


def _near(cands: list[Entry], ctx: Context, keep_if_empty: bool = True) -> list[Entry]:
    """Candidates near the context anchor. If none are near (a district seat
    can be far from its villages), keep the rest and let distance rank them."""
    if ctx.anchor is None or not cands:
        return cands
    close = [e for e in cands if _km((e.lon, e.lat), ctx.anchor) <= ctx.anchor_km]
    if close or not keep_if_empty or ctx.anchor_tight:
        return close
    return [e for e in cands if _km((e.lon, e.lat), ctx.anchor) <= ctx.anchor_km * 2.5]


def _distinct(cands: list[Entry]) -> list[Entry]:
    """Collapse entries for the same place (a village and its parish, a town
    and its island or township) that sit within 15 km of each other."""
    out: list[Entry] = []
    for e in sorted(cands, key=lambda e: (FCODE_RANK.get(e.fcode, 20), -e.pop)):
        # Townlands are small: two of the same name 10 km apart are different places.
        if not any(_km((e.lon, e.lat), (o.lon, o.lat)) < (2 if "TWNL" in (e.fcode, o.fcode) else 15) for o in out):
            out.append(e)
    return out


def _best(cands: list[Entry], anchor=None) -> Entry:
    def key(e):
        d = _km((e.lon, e.lat), anchor) if anchor else 0
        return (round(d / 5), FCODE_RANK.get(e.fcode, 20), -e.pop)
    return min(cands, key=key)


def _fill(res: Result, e: Entry, method: str, ctx: Context, confidence: str) -> Result:
    res.lon, res.lat = e.lon, e.lat
    res.precision = FCODE_PRECISION.get(e.fcode, "settlement")
    res.method, res.confidence = method, confidence
    res.matched, res.geonameid, res.cc, res.a1 = e.name, e.gid, e.cc, e.a1
    if ctx.notes:
        res.reason = "; ".join(ctx.notes)
    return res


# ---------------------------------------------------------------------------
STATUS_FROM_GRADE = {"documented": "documented", "probable": "reported", "inferred": "reported",
                     "compiled-only": "candidate", "candidate": "candidate"}
GRADE_ORDER = ["documented", "probable", "inferred", "compiled-only", "candidate"]


def _slug(s: str) -> str:
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-")


def load_overrides(path: Path | None) -> dict[str, dict]:
    if not path or not Path(path).exists():
        return {}
    raw = yaml.safe_load(Path(path).read_text()) or {}
    return {norm(k): v for k, v in raw.items()}


def build(mentions_doc: dict, overrides: dict | None = None, log=print) -> tuple[list[dict], list[dict], dict]:
    if mentions_doc.get("format") != MENTIONS_FORMAT:
        raise ValueError(f"expected format {MENTIONS_FORMAT!r}, got {mentions_doc.get('format')!r}")
    overrides = overrides or {}
    gz = gazetteer()
    mentions = mentions_doc["mentions"]
    by_place: dict[str, list[dict]] = defaultdict(list)
    for m in mentions:
        by_place[m["place"]].append(m)

    results: dict[str, Result] = {}
    for place in by_place:
        ov = overrides.get(norm(place))
        if ov is not None:
            results[place] = _override(place, ov, gz)
            continue
        results[place] = geocode_one(place, gz)

    people_of = {place: {m["person"] for m in ms} for place, ms in by_place.items()}

    def resolved_points(exclude: str):
        return [(r.lon, r.lat) for q, r in results.items() if r.ok and q != exclude]

    def cluster_pick(place: str, r: Result, allow_dominant: bool) -> bool:
        """Choose among same-named candidates: the one with the most of the
        family's other places within 50 km (the same person's first)."""
        # A candidate already chosen for the same name in a more specific string wins.
        key = base_name(_alternatives(_settlement_name(_split(place)[0]))[0]) if _split(place) else ""
        for q, x in results.items():
            if q == place or not x.ok or x.method in ("parent-locality", "county") or not x.geonameid:
                continue
            if _split(q) and base_name(_alternatives(_settlement_name(_split(q)[0]))[0]) == key:
                hit = next((e for e in r.pending if e.gid == x.geonameid), None)
                if hit is not None:
                    n_cand = len(r.pending)
                    _fill(r, hit, "same-name-specific", Context(), "medium")
                    r.reason = f"{n_cand} candidates; the one {q!r} resolves to"
                    r.pending = None
                    return True
        mine = [(x.lon, x.lat) for q, x in results.items() if x.ok and q != place and people_of[q] & people_of[place]]
        everyone = resolved_points(place)
        for pts, who in ((mine, "the same person's"), (everyone, "the family's")):
            if not pts:
                continue
            scored = [(sum(1 for pt in pts if _km((e.lon, e.lat), pt) <= 50), e) for e in r.pending]
            scored.sort(key=lambda t: (-t[0], min(_km((t[1].lon, t[1].lat), pt) for pt in pts)))
            best_n, e = scored[0]
            runner = scored[1][0] if len(scored) > 1 else 0
            if best_n >= 1 and best_n > runner:
                n_cand = len(r.pending)
                _fill(r, e, "family-cluster", Context(), "medium" if best_n >= 2 else "low")
                r.reason = f"{n_cand} candidates; {best_n} of {who} other places lie within 50 km of this one"
                r.pending = None
                return True
        if allow_dominant:
            ranked = sorted(r.pending, key=lambda e: (FCODE_RANK.get(e.fcode, 20), -e.pop))
            top, nxt = ranked[0], (ranked[1] if len(ranked) > 1 else None)
            if nxt is None or (FCODE_RANK.get(top.fcode, 20) <= 2 and top.pop >= 10 * max(nxt.pop, 1)):
                n_cand = len(r.pending)
                _fill(r, top, "dominant", Context(), "low")
                r.reason = f"{n_cand} candidates; the dominant one ({top.name}, pop. {top.pop:,}) taken"
                r.pending = None
                return True
        r.reason = f"ambiguous: {len(r.pending)} places named {r.label!r}; add an override"
        return False

    # Pass 2: places that named their own context but stayed ambiguous.
    for place, r in results.items():
        if r.pending and r.explicit:
            cluster_pick(place, r, allow_dominant=True)

    # Pass 3: bare names reuse a fully qualified resolution of the same name
    # elsewhere in the document ("Hirsau" -> "Hirsau, OA. Calw, ...").
    qualified: dict[str, Result] = {}
    for place, r in results.items():
        if r.ok and r.method not in ("parent-locality",) and len(_split(place)) > 1 \
                and r.precision not in ("region", "country", "parent") and not _county_part(_split(place)[0]):
            qualified.setdefault(base_name(_alternatives(_settlement_name(_split(place)[0]))[0]), r)
    for place, r in list(results.items()):
        if r.ok or not (r.needs_hint or r.pending) or not _split(place):
            continue
        q = qualified.get(base_name(_alternatives(_settlement_name(_split(place)[0]))[0]))
        if q is not None and len(_split(place)) == 1:
            results[place] = Result(query=place, label=r.label or _split(place)[0], lon=q.lon, lat=q.lat,
                                    precision=q.precision, method="same-name-qualified", confidence="medium",
                                    matched=q.matched, geonameid=q.geonameid, cc=q.cc, a1=q.a1, area=q.area,
                                    reason=f"as {q.query!r}")

    # Pass 4: no context in the string -> use the countries and states of the
    # same person's other places (else the family's main countries), and accept
    # a match only if it lies near the family's other places or clearly dominates.
    doc_cc = Counter(x.cc for q, x in results.items() if x.ok and x.cc for _ in by_place[q])
    total = sum(doc_cc.values()) or 1
    family_cc = [cc for cc, n in doc_cc.most_common() if n / total >= 0.05]
    for place, r in list(results.items()):
        if r.ok or not r.needs_hint:
            continue
        mine = [(x.lon, x.lat, x.cc, x.a1) for q, x in results.items()
                if x.ok and x.cc and q != place and people_of[q] & people_of[place]]
        if mine:
            by_cc: dict[str, set] = defaultdict(set)
            for _, _, cc, a1 in mine:
                by_cc[cc].add(a1 or None)
            own = set(by_cc)
            if ("GB" in by_cc and "NIR" in by_cc["GB"]) or "IE" in by_cc:  # one island, two states
                by_cc.setdefault("IE", set()).add(None)
                by_cc.setdefault("GB", set()).add("NIR")
            tries = [[(cc, None if None in a1s else frozenset(a1s)) for cc, a1s in by_cc.items()],
                     # Widen to whole countries only for countries the person was actually recorded in.
                     [(cc, None) for cc in by_cc if cc in own] +
                     [(cc, frozenset(a1s)) for cc, a1s in by_cc.items() if cc not in own]]
            pref = [a1 for _, _, cc, a1 in mine if cc == "US" and a1]
            pref = [a for a, _ in Counter(pref).most_common()]
            anchors = [(lon, lat) for lon, lat, _, _ in mine]
            why = "the same person's other places"
        else:
            tries = [[(cc, None) for cc in family_cc]] if family_cc else []
            anchors = [(x.lon, x.lat) for x in results.values() if x.ok]
            why = "the family's main countries"
            pref = []
        if not tries:
            r.reason = "no country or region named, and nothing to infer one from"
            continue
        new = None
        person_states = {(cc, a1) for _, _, cc, a1 in mine if a1}
        for hints in tries:
            r2 = geocode_one(place, gz, hints=hints, pref_a1=pref)
            if r2.pending:
                cluster_pick(place, r2, allow_dominant=not mine)
            if r2.ok:
                d = min(_km((r2.lon, r2.lat), a) for a in anchors) if anchors else 0
                same_state = (r2.cc, r2.a1) in person_states
                if d <= 200 or same_state or r2.method == "dominant":
                    new = r2
                    break
                r.reason = (f"only match ({r2.matched}, {r2.cc}) is {d:.0f} km from {why}; add an override")
            elif r2.pending:
                r.reason = r2.reason
        if new is None and mine and family_cc and not r.reason.startswith("only match"):
            # A world city named bare ("Los Angeles") for someone whose other places are abroad.
            r2 = geocode_one(place, gz, hints=[(cc, None) for cc in family_cc])
            cands = r2.pending or ([] if not r2.ok else None)
            big = [e for e in (r2.pending or []) if e.pop >= 1_000_000 and e.fclass == "P"]
            if r2.ok and r2.geonameid and any(e.gid == r2.geonameid and e.pop >= 1_000_000
                                              for e in gz.by_name.get(norm(r2.matched), [])):
                new, why = r2, "a city of over a million in the family's main countries"
            elif len(big) == 1:
                _fill(r2, big[0], "dominant", Context(), "low")
                r2.pending = None
                new, why = r2, "a city of over a million in the family's main countries"
            del cands
        if new is not None:
            new.confidence = "low" if new.confidence == "high" else new.confidence
            new.method = new.method + "+inferred-country"
            note = f"country inferred from {why}"
            new.reason = f"{new.reason}; {note}" if new.reason else note
            results[place] = new

    # Aggregate mentions into places.
    groups: dict[tuple, dict] = {}
    unresolved = []
    for place, r in results.items():
        ms = by_place[place]
        if not r.ok:
            unresolved.append({"place": place, "mentions": len(ms), "people": sorted({m["name"] for m in ms})[:6],
                               "precision": r.precision, "reason": r.reason})
            continue
        key = (r.geonameid or (round(r.lon, 3), round(r.lat, 3)), r.precision, json.dumps(r.area, sort_keys=True) if r.area else None)
        g = groups.setdefault(key, {"results": [], "mentions": []})
        g["results"].append(r)
        g["mentions"] += ms
    # The same name resolved twice a few km apart (a townland at its parish and
    # at the parish's village) is one place on the map: keep the more precise.
    merged: list[dict] = []
    for g in sorted(groups.values(), key=lambda g: PRECISION_ORDER.index(g["results"][0].precision)
                    if g["results"][0].precision in PRECISION_ORDER else 99):
        r0 = g["results"][0]
        twin = next((m for m in merged if base_name(m["results"][0].label) == base_name(r0.label)
                     and not r0.area and not m["results"][0].area
                     and _km((r0.lon, r0.lat), (m["results"][0].lon, m["results"][0].lat)) <= 8), None)
        if twin is None:
            merged.append(g)
        else:
            twin["results"] += g["results"]
            twin["mentions"] += g["mentions"]
    places = [_aggregate(g) for g in merged]
    places.sort(key=lambda p: (-p["mentions"], p["name"]))
    ids = Counter()
    for p in places:
        ids[p["id"]] += 1
        if ids[p["id"]] > 1:
            p["id"] = f"{p['id']}-{ids[p['id']]}"
    unresolved.sort(key=lambda u: (-u["mentions"], u["place"]))
    stats = {"place_strings": len(results), "resolved_strings": sum(r.ok for r in results.values()),
             "mentions": len(mentions),
             "mentions_placed": sum(len(by_place[p]) for p, r in results.items() if r.ok),
             "places": len(places),
             "by_method": dict(Counter(r.method for r in results.values() if r.ok)),
             "by_precision": dict(Counter(p["precision"] for p in places)),
             "gazetteer_layers": gz.layers}
    return places, unresolved, stats


def _override(place: str, ov: dict, gz: Gazetteer) -> Result:
    label = ov.get("label") or _display(_split(place)[0])
    if ov.get("skip"):
        return Result(query=place, label=label, precision="skipped", reason=ov.get("reason", "skipped by override"))
    if "geonameid" in ov:
        for es in gz.by_name.values():
            for e in es:
                if e.gid == int(ov["geonameid"]):
                    r = _fill(Result(query=place, label=label), e, "override", Context(), "reviewed")
                    r.precision = ov.get("precision", r.precision)
                    r.reason = ov.get("note", "")
                    return r
        return Result(query=place, label=label, reason=f"override geonameid {ov['geonameid']} not in gazetteer")
    return Result(query=place, label=label, lon=float(ov["lon"]), lat=float(ov["lat"]),
                  precision=ov.get("precision", "settlement"), method="override", confidence="reviewed",
                  matched=ov.get("source", "manual"), cc=ov.get("country", ""), reason=ov.get("note", ""))


def _aggregate(g: dict) -> dict:
    rs: list[Result] = g["results"]
    ms: list[dict] = g["mentions"]
    r0 = max(rs, key=lambda r: (PRECISION_ORDER.index(r.precision) * -1, len(r.query)))
    labels = Counter(r.label for r in rs for _ in range(1))
    label = labels.most_common(1)[0][0]
    surnames = Counter(m.get("surname") or m["name"].split()[-1] for m in ms)
    years = sorted(m["year"] for m in ms if m.get("year"))
    best_grade = min((m.get("grade") or "candidate" for m in ms), key=lambda g: GRADE_ORDER.index(g)
                     if g in GRADE_ORDER else 9)
    sur = [s for s, _ in surnames.most_common(3)]
    more = len(surnames) - len(sur)
    note = ", ".join(sur) + (f" +{more}" if more > 0 else "")
    if years:
        note += f" · {years[0]}" + (f"–{years[-1]}" if years[-1] != years[0] else "")
    events = Counter(m["event"] for m in ms)
    sides = sorted({m.get("side") for m in ms if m.get("side")})
    gens = sorted({m["generation"] for m in ms if m.get("generation") is not None})
    worst_conf = min((r.confidence for r in rs), key=["reviewed", "high", "medium", "low"].index)
    out = {
        "id": _slug(label) or "place",
        "name": label,
        "lon": round(r0.lon, 5),
        "lat": round(r0.lat, 5),
        "status": STATUS_FROM_GRADE.get(best_grade, "candidate"),
        "grade": best_grade,
        "note": note,
        "precision": r0.precision,
        "mentions": len(ms),
        "people": sorted({m["name"] for m in ms}),
        "person_ids": sorted({m["person"] for m in ms}),
        "mention_index": [{"person": m["person"], "surname": m.get("surname") or "", "year": m.get("year"),
                           "event": m["event"]} for m in ms],
        "surnames": [s for s, _ in surnames.most_common()],
        "events": dict(events),
        "years": [years[0], years[-1]] if years else None,
        "sides": sides,
        "generations": gens,
        "country": r0.cc,
        "evidence": sorted({e for m in ms for e in (m.get("evidence") or [])})[:8],
        "geocode": {"queries": sorted({r.query for r in rs}), "matched": r0.matched, "geonameid": r0.geonameid,
                    "method": r0.method, "confidence": worst_conf,
                    "notes": sorted({r.reason for r in rs if r.reason})},
    }
    if r0.area:
        out["area"] = r0.area
    return out


def run(mentions_path: Path, out_path: Path, overrides_path: Path | None = None, log=print) -> dict:
    doc = json.loads(Path(mentions_path).read_text())
    places, unresolved, stats = build(doc, load_overrides(overrides_path), log=log)
    gaz = {"format": GAZETTEER_FORMAT, "source": {"file": str(mentions_path), "title": doc.get("title", ""),
                                                   "privacy": doc.get("privacy", {})},
           # Legend wording: status here is the person's link grade in the tree, not proof of each place.
           "status_meaning": {"documented": "Family place; the person's link in the tree is documented",
                              "reported": "Family place; the person's link is probable or inferred",
                              "candidate": "Family place; the link is a candidate or compiled only"},
           "stats": stats, "data": data.custody(stats["gazetteer_layers"]), "places": places,
           "unresolved": unresolved}
    if doc.get("links"):
        gaz["lineage"] = {"people": doc.get("people") or {}, "links": doc["links"]}
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    Path(out_path).write_text(json.dumps(gaz, ensure_ascii=False, indent=1) + "\n")
    return stats
