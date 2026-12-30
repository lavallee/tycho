"""Map specifications: a YAML file describes one printed map."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

import yaml

PAGE_SIZES = {  # points, portrait
    "letter": (612, 792),
    "legal": (612, 1008),
    "tabloid": (792, 1224),
    "a4": (595.28, 841.89),
    "a3": (841.89, 1190.55),
    "book-6x9": (432, 648),
    "book-8x10": (576, 720),
    "square-8": (576, 576),
}

STATUSES = ("documented", "reported", "candidate")
ROLES = ("focus", "secondary")
SYMBOLS = ("circle", "square", "diamond", "triangle", "star", "cross")


def length_pt(v) -> float:
    """'0.5in', '12mm', '1.2cm', '18pt' or a bare number (points)."""
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip()
    for unit, k in (("in", 72.0), ("mm", 72 / 25.4), ("cm", 72 / 2.54), ("pt", 1.0)):
        if s.endswith(unit):
            return float(s[: -len(unit)]) * k
    return float(s)


@dataclass
class Place:
    id: str
    name: str
    lon: float
    lat: float
    status: str = "documented"
    role: str = "focus"
    note: str = ""  # sub-label: dates, events ("b. 1823 · m. 1847")
    symbol: str = "circle"
    precision: str = ""
    evidence: str | list = ""
    placement: str | None = None  # 'auto', 'key', 'none', or a compass hint like 'NE'
    number: int | None = None
    area: dict | None = None  # {layer: counties_us, fips: ...}: draw the area, not a point
    mentions: int = 0
    meta: dict = field(default_factory=dict)  # everything else a gazetteer carried (people, geocode, sides...)

    def __post_init__(self):
        if self.status not in STATUSES:
            raise ValueError(f"place {self.id}: status must be one of {STATUSES}")
        if self.role not in ROLES:
            raise ValueError(f"place {self.id}: role must be one of {ROLES}")
        if self.symbol not in SYMBOLS:
            raise ValueError(f"place {self.id}: symbol must be one of {SYMBOLS}")
        if not (-180 <= self.lon <= 180 and -90 <= self.lat <= 90):
            raise ValueError(f"place {self.id}: coordinates out of range")


@dataclass
class Journey:
    src: str
    dst: str
    status: str = "reported"
    label: str = ""


@dataclass
class Spec:
    id: str
    title: str = ""
    subtitle: str = ""
    caption: str = ""
    credit: str = ""
    page: str = "letter"
    orientation: str = "landscape"
    margin: float = 36.0
    theme: str = "heirloom"
    theme_overrides: dict = field(default_factory=dict)
    projection: str = "auto"
    extent: dict = field(default_factory=dict)  # {bounds: [w,s,e,n]} | {places: [...], pad: f}
    focus: dict | None = None  # {places|bounds|feature, pad, dim}
    highlight: list = field(default_factory=list)  # [{layer, name|where, label}]
    context: dict = field(default_factory=dict)
    inset: dict | str | bool = "auto"
    labels: str = "auto"  # auto | key
    graticule: bool | float = True
    detail: str = "auto"  # auto | on | off: full-resolution GSHHG shoreline for local maps
    details: str | list | None = "auto"  # auto | none | [{places: [ids], corner, width}]: magnified panels
    furniture: str = "full"  # full (title, legend, key, caption, credits) | figure (map + compact band, for books)
    terrain: str | dict = "auto"  # auto | on | off | {strength, dpi, exaggeration}
    status_labels: dict = field(default_factory=dict)  # legend wording per status, e.g. from a gazetteer
    places_select: dict = field(default_factory=dict)
    places: list[Place] = field(default_factory=list)
    journeys: list[Journey] = field(default_factory=list)
    base_dir: Path = Path(".")

    @property
    def page_size(self) -> tuple[float, float]:
        if isinstance(self.page, dict):  # {width: 4.52in, height: 3.3in}
            return length_pt(self.page["width"]), length_pt(self.page["height"])
        w, h = PAGE_SIZES[self.page]
        return (max(w, h), min(w, h)) if self.orientation == "landscape" else (min(w, h), max(w, h))

    def place(self, pid: str) -> Place:
        for p in self.places:
            if p.id == pid:
                return p
        raise KeyError(f"unknown place id {pid!r}")


APPROXIMATE = {"parent", "county", "parish", "township"}  # drawn with an "approximate position" halo


def _load_places(raw, base: Path, meta_out: dict | None = None) -> list[Place]:
    out: list[Place] = []
    items = raw
    if isinstance(raw, (str, Path)):
        items = json.loads((base / raw).read_text())
    if isinstance(items, dict) and items.get("format", "").startswith("tycho-gazetteer/"):
        if meta_out is not None:
            meta_out.setdefault("status_labels", items.get("status_meaning") or {})
            meta_out.setdefault("gazetteer_data", []).extend(items.get("data") or [])
            meta_out.setdefault("unresolved", []).extend(items.get("unresolved") or [])
            if items.get("lineage"):
                meta_out["lineage"] = items["lineage"]
        items = items["places"]
    elif isinstance(items, dict):  # {id: {...}} (a plain shared places file)
        items = [{"id": k, **v} for k, v in items.items()]
    fields = Place.__dataclass_fields__
    for d in items:
        d = dict(d)
        name = d.pop("name", None) or d.pop("label", None) or d["id"]
        allowed = {k: v for k, v in d.items() if k in fields and k != "meta"}
        meta = {k: v for k, v in d.items() if k not in fields}
        out.append(Place(name=name, meta=meta, **allowed))
    return out


def select_places(places: list[Place], sel: dict) -> list[Place]:
    """Filter gazetteer places for one map.

    keys: bounds [w,s,e,n] | countries [..] | sides [..] | surnames [..] |
    min_mentions n | precision [..] (allowed) | max n (most-mentioned first) |
    focus_min_mentions n (others become secondary) |
    label_min_mentions n (others drawn without a label)"""
    out = []
    for p in places:
        m = p.meta
        if "bounds" in sel:
            w, s_, e, n = sel["bounds"]
            if not (w <= p.lon <= e and s_ <= p.lat <= n):
                continue
        if "countries" in sel and m.get("country") not in sel["countries"]:
            continue
        if "sides" in sel and not set(m.get("sides") or []) & set(sel["sides"]):
            continue
        if "surnames" in sel and not {x.lower() for x in m.get("surnames") or []} & {x.lower() for x in sel["surnames"]}:
            continue
        if p.mentions < sel.get("min_mentions", 0):
            continue
        if "precision" in sel and p.precision not in sel["precision"]:
            continue
        out.append(p)
    out.sort(key=lambda p: -p.mentions)
    if "max" in sel:
        out = out[: sel["max"]]
    for p in out:
        if p.mentions < sel.get("focus_min_mentions", 0):
            p.role = "secondary"
        if p.mentions < sel.get("label_min_mentions", 0) and p.placement is None:
            p.placement = "none"
    return out


def load_spec(path: str | Path) -> Spec:
    path = Path(path)
    raw = yaml.safe_load(path.read_text())
    base = path.parent
    places: list[Place] = []
    gaz_meta: dict = {}
    for src in raw.pop("places_files", []) or []:
        places += _load_places(src, base, gaz_meta)
    lineage_journeys: list = []
    if raw.get("lineage"):
        from . import lineage
        places, lineage_journeys, rows = lineage.apply(raw.pop("lineage"), places, gaz_meta.get("lineage") or {})
        gaz_meta["lineage_rows"] = rows
        gaps = [f"{i + 1}, {r['name']}" for i, r in enumerate(rows) if not r["place"]]
        if gaps:
            # Say who is on the line but not on the map, rather than letting an arc imply a place.
            word = "Generation" if len(gaps) == 1 else "Generations"
            raw["caption"] = (raw.get("caption") or "").rstrip() + \
                f" {word} {'; '.join(gaps)}: no place recorded, so not drawn."
    if raw.get("places_select"):
        places = select_places(places, raw["places_select"])
    if "places" in raw:
        places += _load_places(raw.pop("places"), base)
    # Later definitions override earlier ones (so a spec can restyle a shared file entry).
    by_id: dict[str, Place] = {}
    for p in places:
        by_id[p.id] = p
    if "use_places" in raw:  # keep only these ids from shared files, in this order
        keep = raw.pop("use_places")
        by_id = {k: by_id[k] for k in keep}
    for pid, over in (raw.pop("place_overrides", None) or {}).items():
        p = by_id[pid]
        for k, v in over.items():
            setattr(p, "name" if k == "label" else k, v)
        p.__post_init__()
    journeys = [Journey(src=j["from"], dst=j["to"], status=j.get("status", "reported"), label=j.get("label", ""))
                for j in raw.pop("journeys", []) or []] + lineage_journeys
    if "margin" in raw:
        raw["margin"] = length_pt(raw["margin"])
    theme_overrides = raw.pop("theme_overrides", {}) or {}
    status_labels = {**gaz_meta.get("status_labels", {}), **(raw.pop("status_labels", None) or {})}
    spec = Spec(id=raw.pop("id", path.stem), places=list(by_id.values()), journeys=journeys,
                theme_overrides=theme_overrides, base_dir=base, status_labels=status_labels, **raw)
    spec.gazetteer = gaz_meta  # type: ignore[attr-defined]
    for j in spec.journeys:
        spec.place(j.src), spec.place(j.dst)
    if spec.furniture == "figure":
        if "graticule" not in raw:
            spec.graticule = False
        if "inset" not in raw:
            spec.inset = "none"
        if "margin" not in raw:
            spec.margin = 2.0
    if not isinstance(spec.page, dict) and spec.page not in PAGE_SIZES:
        raise ValueError(f"page must be one of {sorted(PAGE_SIZES)}")
    return spec
