"""Compose and draw one printed map from a Spec.

The scene (projected geometry + label placement) is computed once and drawn
to every requested surface (PDF, SVG, PNG), so all outputs agree exactly.
"""
from __future__ import annotations

import json
import copy
import dataclasses
import math
import re
import time
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import numpy as np
import shapely
import shapely.ops
from shapely.geometry import LineString, Point, Polygon, box

from . import data, labels as lb, typeset as ts
from .geo import Frame, densify_bounds, fit_frame, make_crs, nice_number
from .spec import APPROXIMATE, Place, Spec
from .theme import get_theme, hexrgb

import cairo

STATUS_TEXT = {
    "documented": "Place recorded in a source",
    "reported": "Place reported in a family or compiled account",
    "candidate": "Candidate place, not established",
}
PROJ_NAMES = {"laea": "Lambert azimuthal equal-area", "lcc": "Lambert conformal conic", "ortho": "Orthographic"}


def C(theme, key):
    return hexrgb(theme[key])


def font(theme, role):
    return theme["fonts"][role]


def effective_zoom(frame: Frame) -> float:
    """Web-map zoom equivalent of the print scale; used to pick Natural Earth
    features by their own min_zoom / min_label attributes."""
    return math.log2(559082264.0 / frame.scale_denominator())


# ---------------------------------------------------------------------------
# Layout
@dataclass
class Layout:
    W: float
    H: float
    frame: tuple[float, float, float, float]  # x, y, w, h
    header: list = field(default_factory=list)  # (run, x, y)
    footer_top: float = 0.0
    footer_cols: dict = field(default_factory=dict)  # name -> (x, w)
    stacked: bool = False
    key_band: tuple | None = None  # (x, y, w, h, ncols): a long key, flowed in columns above the footer


FIG_ROW = 9.5  # line height of the figure footer
KEY_IN_FOOTER = 10  # more keyed places than this: the key leaves the footer for its own band
KEY_BAND_ROW = 11.2
KEY_BAND_COL = 200.0


def _figure_items_from_spec(spec: Spec) -> list[str]:
    items = [_short_status(spec, s) for s in ("documented", "reported", "candidate")
             if any(p.status == s for p in spec.places)]
    if any(p.precision in APPROXIMATE for p in spec.places):
        items.append("Approximate position")
    if any(p.area for p in spec.places):
        items.append("County only")
    items.append("Present-day town")
    return items


def _short_status(spec: Spec, status: str) -> str:
    return (spec.status_labels.get(f"{status}_short") or
            {"documented": "Documented", "reported": "Probable or reported", "candidate": "Candidate"}[status])


def _flow_rows(widths: list[float], avail: float, gap: float = 9.0) -> int:
    rows, x = 1, 0.0
    for w in widths:
        if x and x + w > avail:
            rows, x = rows + 1, 0.0
        x += w + gap
    return rows


def compute_layout(spec: Spec, theme: dict, key_rows: int = 0) -> Layout:
    W, H = spec.page_size
    m = spec.margin
    if spec.furniture == "bare":  # a detail panel: the whole page is map
        return Layout(W, H, (0.0, 0.0, W, H), [], H, {}, False)
    if spec.furniture == "figure":
        # A book figure: map, then one compact band (legend items inline, scale
        # bar, numbered key). Title, caption and credits belong to the book's caption.
        f, s = font(theme, "legend")
        s *= 0.92
        inner_w = W - 2 * m
        scale_w = min(110.0, inner_w * 0.3)
        widths = [ts.shape(t, f, s).width + 16 for t in _figure_items_from_spec(spec)]
        rows = _flow_rows(widths, inner_w - scale_w - 10)
        band = max(rows * FIG_ROW, 20) + 4
        if key_rows:
            band += math.ceil(key_rows / 2) * FIG_ROW + 3
        frame = (m, m, inner_w, H - 2 * m - band - 5)
        return Layout(W, H, frame, [], H - m - band, {"legend": (m, inner_w - scale_w - 10),
                                                       "scale": (m + inner_w - scale_w, scale_w),
                                                       "key": (m, inner_w)}, False)
    tick_band = 10.0 if spec.graticule else 0.0
    header = []
    y = m
    if spec.title:
        f, s = font(theme, "title")
        r = ts.shape(spec.title, f, s, tracking=4)
        y += r.ascent
        header.append((r, m, y))
        y += r.descent
    if spec.subtitle:
        f, s = font(theme, "subtitle")
        r = ts.shape(spec.subtitle, f, s)
        y += 4 + r.ascent
        header.append((r, m, y))
        y += r.descent
    top = y + (10 if header else 0) + tick_band
    inner_w = W - 2 * m
    stacked = inner_w < 430
    band = None
    if key_rows > KEY_IN_FOOTER:
        ncols = max(2, int(inner_w // KEY_BAND_COL))
        band = (m, 0.0, inner_w, math.ceil(key_rows / ncols) * KEY_BAND_ROW + 4, ncols)
        key_rows = 0  # not in a footer column
    # Footer: caption | (key) | legend | scale.
    cols = {}
    if stacked:
        cols = {"caption": (m, inner_w), "legend": (m, inner_w * 0.62), "scale": (m + inner_w * 0.66, inner_w * 0.34)}
        if key_rows:
            cols["key"] = (m, inner_w)
    else:
        gap = 16
        if key_rows:
            widths = {"caption": 0.38, "key": 0.24, "legend": 0.22, "scale": 0.16}
        else:
            widths = {"caption": 0.50, "legend": 0.30, "scale": 0.20}
        x = m
        usable = inner_w - gap * (len(widths) - 1)
        for k, frac in widths.items():
            cols[k] = (x, usable * frac)
            x += usable * frac + gap
    footer_h = _footer_height(spec, theme, cols, stacked, key_rows)
    band_h = band[3] + 8 if band else 0.0
    bottom = H - m - footer_h - band_h - tick_band - 8
    fx, fw = m + (tick_band if spec.graticule else 0), inner_w - 2 * (tick_band if spec.graticule else 0)
    frame = (fx, top, fw, bottom - top)
    if band:
        band = (band[0], bottom + tick_band + 8, band[2], band[3], band[4])
    return Layout(W, H, frame, header, bottom + tick_band + 8 + band_h, cols, stacked, band)


def _caption_lines(spec, theme, width):
    f, s = font(theme, "caption")
    return ts.wrap(spec.caption, f, s, width) if spec.caption else []


LEGEND_ROW = 11.5
KEY_FONT = ("label", 7.2)


def _legend_texts_from_spec(spec: Spec) -> list[str]:
    """Upper bound of legend rows, before the scene exists."""
    rows = [spec.status_labels.get(s) or STATUS_TEXT[s] for s in ("documented", "reported", "candidate")
            if any(p.status == s for p in spec.places)]
    rows += ["Approximate: shown at the parish, township or county named", "County named in the record"]
    rows += ["Reported move (schematic)"] * len({j.status for j in spec.journeys})
    rows += [h.get("label", h.get("name", "")) for h in spec.highlight or []]
    rows += ["Present-day town, for orientation", "Modern international boundary", "Modern state or provincial boundary"]
    return rows


def _legend_height(texts, theme, width) -> float:
    f, s = font(theme, "legend")
    return sum(LEGEND_ROW + (len(ts.wrap(t, f, s, width - 20)) - 1) * s * 1.15 for t in texts)


def _key_lines(p: Place, width: float):
    txt = p.name + (f" — {p.note}" if p.note else "")
    return ts.wrap(txt, *KEY_FONT, width - 14)


def _one_line(txt: str, width: float):
    """A key entry cut to one line, with an ellipsis when the note runs over."""
    run = ts.shape(txt, *KEY_FONT)
    if run.width <= width:
        return run
    words = txt.split()
    while len(words) > 1:
        words.pop()
        run = ts.shape(" ".join(words).rstrip(" —,;") + "…", *KEY_FONT)
        if run.width <= width:
            return run
    return run


def _footer_height(spec, theme, cols, stacked, key_rows):
    cap = _caption_lines(spec, theme, cols["caption"][1])
    cap_h = sum(r.size * 1.3 for r in cap) + 26  # + credit lines
    legend_h = _legend_height(_legend_texts_from_spec(spec), theme, cols["legend"][1])
    key_h = key_rows * 2 * 9.2 + 4 if key_rows else 0  # entries may wrap to two lines
    if stacked:
        return max(legend_h, 56) + 8 + (key_h + 6 if key_rows else 0) + cap_h
    return max(cap_h, legend_h, key_h, 40)


# ---------------------------------------------------------------------------
# Scene
@dataclass
class Scene:
    spec: Spec
    theme: dict
    layout: Layout
    frame: Frame
    z: float
    land: object = None
    water: object = None
    lakes: object = None
    ripples: list = field(default_factory=list)
    rivers: list = field(default_factory=list)  # (geom, width, rank) drawn
    river_names: list = field(default_factory=list)  # (geom, name, rank) for lettering
    detail: bool = False
    terrain: tuple | None = None  # (shadow A8, light A8, info)
    terrain_plan: dict | None = None
    osm_plan: dict | None = None
    osm_used: bool = False
    state_lines: object = None
    country_lines: object = None
    graticule: list = field(default_factory=list)
    ticks: list = field(default_factory=list)  # (side, pos, text)
    highlights: list = field(default_factory=list)  # (geom, label)
    focus: object = None
    markers: list = field(default_factory=list)  # dicts
    areas: list = field(default_factory=list)
    details: list = field(default_factory=list)  # magnified panels: {rect, region, scene, places}  # family places known only as an area (a county): dicts
    context_dots: list = field(default_factory=list)  # (x, y, r, major)
    labels: list = field(default_factory=list)  # Placed, in draw order
    poi_labels: list = field(default_factory=list)
    shared_labels: int = 0  # places named on a co-located place's label
    journeys: list = field(default_factory=list)
    inset: dict | None = None
    key: list = field(default_factory=list)  # (number, place)
    dropped: list = field(default_factory=list)
    layers_used: set = field(default_factory=set)


def _resolve_region(spec: Spec):
    ext = spec.extent or {}
    if "bounds" in ext:
        w, s, e, n = ext["bounds"]
        return densify_bounds(w, s, e, n), (w, s, e, n), ext.get("pad", 0.02)
    ids = ext.get("places")
    pts = [(p.lon, p.lat) for p in spec.places if ids in (None, "all") or p.id in ids]
    if not pts:
        raise ValueError("extent needs bounds or at least one place")
    lons, lats = zip(*pts)
    return pts, (min(lons), min(lats), max(lons), max(lats)), ext.get("pad", 0.22)


def _union_layer(frame: Frame, keys, *, min_area=0.0):
    geoms = []
    gb = frame.geo_bounds()
    for k in keys:
        for f in data.query(k, gb):
            g = frame.to_page(f.geom)
            if g is not None and not g.is_empty and (min_area == 0 or g.area >= min_area):
                geoms.append(g)
    return shapely.union_all(geoms) if geoms else Polygon()


def _features_in_frame(frame: Frame, key: str):
    gbox = box(*frame.geo_bounds())
    for f in data.query(key, frame.geo_bounds()):
        if f.geom.intersects(gbox):
            yield f


def _name(props) -> str:
    for k in ("name_en", "name", "namealt"):
        v = props.get(k)
        if v and isinstance(v, str) and v.strip():
            return v.strip()
    return ""


def _highlighted(props, h: dict) -> bool:
    """``where: {fips: US18147}`` matches properties exactly; ``name`` matches any of the usual name fields."""
    if "where" in h:
        return all(str(props.get(k.lower())) == str(v) for k, v in h["where"].items())
    return "name" not in h or _match(props, h["name"])


def _match(props, name: str) -> bool:
    name = name.lower()
    for k in ("name", "name_en", "name_alt", "admin", "geounit", "gn_name", "woe_name", "name_long"):
        v = props.get(k)
        if isinstance(v, str) and v.lower() == name:
            return True
    return False


def frame_for(spec: Spec, theme: dict) -> Frame:
    """The map frame a spec will get, without building the scene."""
    key_ids = {p.id for p in spec.places if spec.labels == "key" or p.placement == "key"}
    layout = compute_layout(spec, theme, key_rows=len(key_ids))
    region_pts, bounds, pad = _resolve_region(spec)
    fx, fy, fw, fh = layout.frame
    return fit_frame(make_crs(spec.projection, *bounds), region_pts, fx, fy, fw, fh, pad=pad)


def build_scene(spec: Spec, theme: dict, key_ids: set | None = None) -> Scene:
    key_ids = set(key_ids or ())
    key_ids |= {p.id for p in spec.places if spec.labels == "key" or p.placement == "key"}
    layout = compute_layout(spec, theme, key_rows=len(key_ids))
    region_pts, bounds, pad = _resolve_region(spec)
    crs = make_crs(spec.projection, *bounds)
    fx, fy, fw, fh = layout.frame
    frame = fit_frame(crs, region_pts, fx, fy, fw, fh, pad=pad)
    z = effective_zoom(frame)
    sc = Scene(spec, theme, layout, frame, z)
    ctx_cfg = {"places": True, "rivers": True, "marine": True, "admin": True, "regions": True, "density": 1.0,
               **(spec.context or {})}

    # --- physical base -----------------------------------------------------------
    # Local maps (finer than ~1:2M) switch to full-resolution GSHHG shorelines,
    # lakes, rivers and borders when the detail pack has been fetched.
    want = str(spec.detail).lower()
    sc.detail = want in ("on", "true") or (want == "auto" and z > 7.0 and data.available("land_f"))
    if sc.detail:
        sc.layers_used |= {"land_f", "lakes_f", "lake_islands_f"}
        land = _union_layer(frame, ["land_f"])
        lakes = _union_layer(frame, ["lakes_f"], min_area=0.8)
        islands = _union_layer(frame, ["lake_islands_f"], min_area=0.3)
        if not islands.is_empty:
            lakes = lakes.difference(islands)
    else:
        sc.layers_used |= {"land", "minor_islands", "lakes"}
        land = _union_layer(frame, ["land", "minor_islands"])
        lake_keys = ["lakes"] + (["lakes_na", "lakes_eu"] if z > 6 else [])
        sc.layers_used |= set(lake_keys)
        lakes = _union_layer(frame, lake_keys, min_area=1.2)
    frect = frame.rect
    _build_terrain(sc, spec, bounds)
    sc.land = land
    sc.lakes = lakes.intersection(land) if not lakes.is_empty else lakes
    sc.water = frect.difference(land)
    sc.ripples = []
    for d, a in theme.get("ripples", []):
        ring = land.buffer(d, quad_segs=4).boundary.intersection(sc.water)
        if not ring.is_empty:
            sc.ripples.append((ring.simplify(0.15), a))

    sc.osm_plan = None
    if ctx_cfg["rivers"]:
        from . import osm
        sc.osm_plan = osm.plan(frame)
    if ctx_cfg["rivers"] and sc.osm_plan.get("use"):
        _osm_rivers(sc, frame, theme)
    elif ctx_cfg["rivers"]:
        river_keys = ["rivers"] + (["rivers_na", "rivers_eu"] if z > 6.5 else [])
        sc.layers_used |= set(river_keys)
        for k in river_keys:
            for f in _features_in_frame(frame, k):
                mz = f.props.get("min_zoom") or 0
                if mz and mz > z + 1.0:
                    continue
                g = frame.to_page(f.geom)
                if g is None or g.length < 4:
                    continue
                rank = int(f.props.get("scalerank") or 6)
                widths = theme["river_width"]
                w = widths[min(len(widths) - 1, max(0, (rank - 1) // 2))]
                sc.river_names.append((g, _name(f.props), rank))
                if not sc.detail:
                    sc.rivers.append((g, w, rank))
        if sc.detail:
            # GSHHG rivers are unnamed: they draw the network; Natural Earth names it.
            sc.layers_used.add("rivers_f")
            widths = theme["river_width"]
            for f in _features_in_frame(frame, "rivers_f"):
                g = frame.to_page(f.geom)
                if g is None or g.length < 3:
                    continue
                lvl = int(str(f.props.get("level", "L04")).lstrip("L") or 4)
                sc.rivers.append((g, widths[min(len(widths) - 1, lvl)], lvl))

    if ctx_cfg["admin"]:
        # GSHHG national borders match its shoreline; its internal borders cover
        # only a few countries, so states/provinces always come from Natural Earth.
        ckey = "borders_f" if sc.detail else "country_lines"
        sc.layers_used.add(ckey)
        sc.country_lines = _union_layer(frame, [ckey])
        if z > 4.8:
            sc.layers_used.add("state_lines")
            sc.state_lines = _union_layer(frame, ["state_lines"]).intersection(land.buffer(1.0))

    # --- graticule ----------------------------------------------------------------
    if spec.graticule:
        _build_graticule(sc)

    # --- highlights and focus ------------------------------------------------------
    for h in spec.highlight or []:
        key = h.get("layer", "states")
        if key in data.LAYERS:
            sc.layers_used.add(key)
            if "name" not in h and "where" not in h:
                raise ValueError(f"highlight {h} needs a name or where")
            feats = [f for f in data.load(key) if _highlighted(f.props, h)]
        else:
            feats = [f for f in data.load_geojson(spec.base_dir / key) if _highlighted(f.props, h)]
        if not feats:
            raise ValueError(f"highlight {h} matched no features")
        g = shapely.union_all([frame.to_page(f.geom) for f in feats if frame.to_page(f.geom) is not None])
        if not g.is_empty:
            sc.highlights.append((_snap_to_land(g, land), h.get("label", h.get("name"))))

    if spec.focus:
        sc.focus = _focus_polygon(sc, spec.focus)

    index = lb.Index(frect.bounds)

    # --- markers --------------------------------------------------------------------
    numbered = 0
    for p in spec.places:
        x, y = (float(v) for v in frame.ll_to_page(p.lon, p.lat))
        if not frect.contains(Point(x, y)):
            sc.dropped.append({"label": p.name, "kind": "poi", "reason": "outside frame"})
            continue
        if p.area:
            g = _area_geometry(sc, p.area)
            # Draw the area itself when it is big enough to read; otherwise a point
            # with the "approximate position" halo.
            if g is not None and g.area >= 120:
                rp = g.representative_point()
                a = {"place": p, "geom": g, "x": rp.x, "y": rp.y, "numbered": p.id in key_ids, "r": 4.4}
                if a["numbered"]:
                    numbered += 1
                    p.number = numbered
                    index.add(Point(rp.x, rp.y).buffer(5.3, quad_segs=4), "marker", p.id)
                sc.areas.append(a)
                continue
        in_key = p.id in key_ids
        if in_key:
            numbered += 1
            p.number = numbered
        r = (5.0 if in_key else 3.2) if p.role == "focus" else (4.4 if in_key else 2.3)
        sc.markers.append({"place": p, "x": x, "y": y, "r": r, "numbered": in_key, "anchor": None})
    _separate_numbered(sc.markers)
    for m_ in sc.markers:
        m_["approx"] = m_["place"].precision in APPROXIMATE
        index.add(Point(m_["x"], m_["y"]).buffer(m_["r"] + 0.9, quad_segs=4), "marker", m_["place"].id)
        if m_["anchor"]:
            index.add(LineString([m_["anchor"], (m_["x"], m_["y"])]).buffer(0.8), "marker", m_["place"].id)

    # --- detail panels ----------------------------------------------------------------
    sc.details = _plan_details(sc, index)
    # A place named in a panel needs no key number; renumber the rest so the key has no gaps.
    in_panel = {p.id for d in sc.details for p in d["places"]}
    n_key = 0
    for m_ in sorted(sc.markers + sc.areas, key=lambda m_: m_["place"].number or 0):
        p = m_["place"]
        if m_["numbered"] and p.id in in_panel:
            m_["numbered"], p.number = False, None
            if "geom" not in m_:
                m_["r"] = 3.2 if p.role == "focus" else 2.3
        elif m_["numbered"]:
            n_key += 1
            p.number = n_key

    # --- inset -----------------------------------------------------------------------
    wide = (frame.ext[2] - frame.ext[0]) > 3.5e6  # already a continental view
    if spec.inset not in (False, "none", None) and not (spec.inset == "auto" and wide):
        _build_inset(sc, index)

    # --- labels: family places first ---------------------------------------------------
    placed_poi = []
    in_detail = {p.id for d in sc.details for p in d["places"]}
    order = sorted(sc.markers, key=lambda m_: (m_["place"].role != "focus", m_["place"].lat * -1))
    # Places at one point (a cemetery geocoded to its town) share the first one's label: a second
    # label could never clear the first marker.
    guests: dict[str, list] = {}
    hosts: list[dict] = []
    for m_ in order:
        p = m_["place"]
        if p.id in in_detail or m_["numbered"] or p.placement == "none":
            continue
        host = next((h for h in hosts if (round(h["place"].lon, 4), round(h["place"].lat, 4)) ==
                     (round(p.lon, 4), round(p.lat, 4))), None)
        if host is None:
            hosts.append(m_)
        else:
            guests.setdefault(host["place"].id, []).append(m_)
            m_["shares_label"] = host["place"].id
    sc.shared_labels = sum(len(g) for g in guests.values())
    for m_ in order:
        p = m_["place"]
        if p.id in in_detail:
            continue  # named in its detail panel
        if m_.get("shares_label"):
            continue  # named on its host's label
        if m_["numbered"] or p.placement == "none":
            if m_["numbered"]:
                sc.key.append((p.number, p))
            continue
        role = "poi" if p.role == "focus" else "poi_secondary"
        f, s = font(theme, role)
        lines = [ts.shape(p.name, f, s)]
        if p.note:
            nf, ns = font(theme, "poi_note")
            lines.append(ts.shape(p.note, nf, ns))
        extra = [ts.shape(g["place"].name + (f", {g['place'].note}" if g["place"].note else ""),
                          *font(theme, "poi_secondary")) for g in guests.get(p.id, [])]
        lines += extra
        blk = lb.TextBlock(lines, leading=1.08)
        max_leader = 34.0 if spec.furniture in ("figure", "bare") else 60.0
        placed = lb.place_point(index, p.id, "poi", (m_["x"], m_["y"]), m_["r"], blk, hint=p.placement, leader=True,
                                max_leader=max_leader)
        if placed is None and p.note and "; " in p.note:
            # A long note (several people at one place): one line per person.
            nf, ns = font(theme, "poi_note")
            parts = p.note.split("; ")
            blk = lb.TextBlock([lines[0]] + [ts.shape(x, nf, ns) for x in parts] + extra, leading=1.08)
            placed = lb.place_point(index, p.id, "poi", (m_["x"], m_["y"]), m_["r"], blk, hint=p.placement,
                                    leader=True, max_leader=max_leader)
        if placed is None:
            sc.dropped.append({"label": p.name, "kind": "poi", "reason": "no free position; moved to key"})
            m_["needs_key"] = True
            for g in guests.get(p.id, []):
                g["needs_key"] = True
            continue
        placed.style = {"role": role}
        lb.commit(index, placed)
        placed_poi.append(placed)
    # Areas (counties named without a closer place): label inside, else beside.
    for a in sorted(sc.areas, key=lambda a: -a["geom"].area):
        p = a["place"]
        if p.id in in_detail:
            continue
        if a["numbered"]:
            sc.key.append((p.number, p))
            continue
        if p.placement == "none":
            continue
        f, s = font(theme, "poi" if p.role == "focus" else "poi_secondary")
        lines = [ts.shape(p.name, f, s)]
        if p.note:
            lines.append(ts.shape(p.note, *font(theme, "poi_note")))
        placed = lb.place_area(index, p.id, "poi", a["geom"], [lb.TextBlock(lines, leading=1.08)], inset=2.0)
        if placed is None:
            rp = a["geom"].representative_point()
            placed = lb.place_point(index, p.id, "poi", (rp.x, rp.y), 1.0, lb.TextBlock(lines, leading=1.08),
                                    leader=True)
        if placed is None:
            sc.dropped.append({"label": p.name, "kind": "poi-area", "reason": "no free position; moved to key"})
            a["needs_key"] = True
            continue
        placed.style = {"role": "area"}
        lb.commit(index, placed)
        placed_poi.append(placed)
    sc.poi_labels = placed_poi

    # Journeys are drawn under labels; their curves become soft obstacles.
    for j in spec.journeys:
        a = next((m_ for m_ in sc.markers + sc.areas if m_["place"].id == j.src), None)
        b = next((m_ for m_ in sc.markers + sc.areas if m_["place"].id == j.dst), None)
        if a and b and math.hypot(a["x"] - b["x"], a["y"] - b["y"]) > a["r"] + b["r"] + 7:
            pts = _arc(a, b)
            sc.journeys.append({"pts": pts, "status": j.status, "label": j.label})
            index.add(LineString(pts).buffer(0.8), "journey", f"j:{j.src}-{j.dst}")

    # --- context labels ----------------------------------------------------------------
    avoid_all = None
    if ctx_cfg["marine"]:
        _label_water(sc, index)
    if ctx_cfg["admin"]:
        _label_admin(sc, index)
    if ctx_cfg["places"]:
        _label_context_places(sc, index, ctx_cfg["density"])
    if ctx_cfg["rivers"]:
        _label_rivers(sc, index)
    if ctx_cfg["regions"]:
        _label_regions(sc, index)
    del avoid_all
    return sc


def _osm_rivers(sc: "Scene", frame, theme) -> None:
    """OpenStreetMap rivers and canals: named, ranked by their length on the sheet."""
    from . import osm

    sc.osm_used = True
    ways = osm.waterways(frame.geo_bounds(pad=0.02))
    groups: dict[tuple, list] = {}
    for w in ways:
        groups.setdefault((w["name"], w["type"]), []).append(LineString(w["coords"]))
    widths = theme["river_width"]
    km_per_pt = frame.m_per_pt / 1000
    for (nm, kind), lines in groups.items():
        g = frame.to_page(shapely.union_all(lines))
        if g is None or g.is_empty or g.length < 3:
            continue
        km = g.length * km_per_pt
        if not nm:
            rank = 9
        else:
            rank = 2 if km >= 150 else 4 if km >= 60 else 6 if km >= 20 else 8
        w = widths[-1] if (rank == 9 or kind == "canal") else widths[min(len(widths) - 1, rank // 2 - 1)]
        sc.rivers.append((g, w, rank))
        if nm and (km >= 6 or g.length > 60):
            sc.river_names.append((g, nm, rank))


def _build_terrain(sc: "Scene", spec: Spec, bounds) -> None:
    from . import terrain

    cfg = spec.terrain if isinstance(spec.terrain, dict) else {"mode": spec.terrain}
    mode = str(cfg.get("mode", "auto")).lower()
    if mode in ("off", "false", "none"):
        return
    gb = sc.frame.geo_bounds(pad=0)
    plan = terrain.plan(sc.frame, gb)
    sc.terrain_plan = plan
    if not plan["ready"]:
        return
    shadow, light, info = terrain.shade(sc.frame, cfg.get("dpi", 200), exaggeration=cfg.get("exaggeration"))
    info["strength"] = cfg.get("strength", 1.0)
    sc.terrain = (shadow, light, info)
    if info["source"] == "naturalearth-sr50m":
        sc.layers_used.add("relief_50m")


def _a8(arr):
    h, w = arr.shape
    stride = cairo.ImageSurface.format_stride_for_width(cairo.FORMAT_A8, w)
    buf = np.zeros((h, stride), np.uint8)
    buf[:, :w] = arr
    return cairo.ImageSurface.create_for_data(bytearray(buf.tobytes()), cairo.FORMAT_A8, w, h, stride)


def draw_terrain(ctx, sc: "Scene"):
    if sc.terrain is None:
        return
    th, fr = sc.theme, sc.frame
    shadow, light, info = sc.terrain
    k = shadow.shape[1] / fr.w
    st = info.get("strength", 1.0)
    ctx.save()
    ctx.new_path()
    add_path(ctx, sc.land.difference(sc.lakes) if not sc.lakes.is_empty else sc.land)
    ctx.set_fill_rule(cairo.FILL_RULE_EVEN_ODD)
    ctx.clip()
    ctx.translate(fr.x, fr.y)
    ctx.scale(1 / k, 1 / k)
    for arr, col, alpha in ((shadow, "relief_shadow", th["relief_shadow_alpha"]),
                            (light, "relief_light", th["relief_light_alpha"])):
        ctx.set_source_rgba(*C(th, col), min(1.0, alpha * st))
        surf = _a8(arr)
        pat = cairo.SurfacePattern(surf)
        pat.set_filter(cairo.FILTER_GOOD)
        ctx.mask(pat)
    ctx.restore()


def _snap_to_land(area, land):
    """Fit an administrative polygon to the shoreline actually drawn. Land
    pieces mostly inside the area (islands, peninsulas) are taken whole;
    pieces it only touches are clipped to it."""
    if land.is_empty:
        return area
    parts = []
    for piece in getattr(land, "geoms", [land]):
        inter = piece.intersection(area)
        if inter.is_empty:
            continue
        parts.append(piece if inter.area >= 0.6 * piece.area else inter)
    return shapely.union_all(parts) if parts else area


def _area_geometry(sc: "Scene", area: dict):
    layer = area.get("layer")
    if layer not in data.LAYERS or not data.available(layer):
        return None
    sc.layers_used.add(layer)
    for f in data.load(layer):
        p = f.props
        if (layer == "counties_us" and p.get("fips") == area.get("fips")) or \
                (layer == "ie_counties" and p.get("name_tag") == area.get("name")):
            return sc.frame.to_page(f.geom)
    return None


def _separate_numbered(markers: list[dict]) -> None:
    """Numbered discs are large; where two would overlap, move the later one
    out on a short leader and keep a small dot at its true position."""
    placed: list[dict] = []
    for m_ in markers:
        if m_["numbered"]:
            x0, y0 = m_["x"], m_["y"]

            def clash(x, y):
                return any(math.hypot(x - o["x"], y - o["y"]) < m_["r"] + o["r"] + 1.2 for o in placed) or any(
                    o["anchor"] and math.hypot(x - o["anchor"][0], y - o["anchor"][1]) < m_["r"] + 1.5 for o in placed)

            if clash(x0, y0):
                for ring in (1.0, 1.6, 2.3):
                    dist = (m_["r"] * 2 + 3) * ring
                    spot = next(((x0 + dist * math.cos(a), y0 + dist * math.sin(a)) for a in
                                 [math.radians(d) for d in (-45, 0, -90, 45, 180, -135, 90, 135)]
                                 if not clash(x0 + dist * math.cos(a), y0 + dist * math.sin(a))), None)
                    if spot:
                        m_["anchor"] = (x0, y0)
                        m_["x"], m_["y"] = spot
                        break
        placed.append(m_)


def _focus_polygon(sc: Scene, focus: dict):
    fr = sc.frame
    if "bounds" in focus:
        w, s, e, n = focus["bounds"]
        ring = [(w + (e - w) * t / 40, s) for t in range(41)] + [(e, s + (n - s) * t / 40) for t in range(41)] + \
               [(e - (e - w) * t / 40, n) for t in range(41)] + [(w, n - (n - s) * t / 40) for t in range(41)]
        xs, ys = fr.ll_to_page([p[0] for p in ring], [p[1] for p in ring])
        return Polygon(zip(xs, ys))
    if "feature" in focus:
        f = focus["feature"]
        key = f.get("layer", "states")
        feats = [x for x in data.load(key) if _match(x.props, f["name"])]
        sc.layers_used.add(key)
        g = shapely.union_all([fr.to_page(x.geom) for x in feats if fr.to_page(x.geom) is not None])
        return g.buffer(focus.get("pad_pt", 6), quad_segs=8)
    ids = focus.get("places")
    pts = [fr.ll_to_page(p.lon, p.lat) for p in sc.spec.places if ids in (None, "all") or p.id in ids]
    hull = shapely.MultiPoint([(float(x), float(y)) for x, y in pts]).convex_hull
    pad = focus.get("pad_pt", 28)
    return hull.buffer(pad, quad_segs=16)


def _arc(a, b):
    """A gentle great-circle-free arc between two markers (schematic)."""
    x0, y0, x1, y1 = a["x"], a["y"], b["x"], b["y"]
    mx, my = (x0 + x1) / 2, (y0 + y1) / 2
    dx, dy = x1 - x0, y1 - y0
    L = math.hypot(dx, dy) or 1
    bend = 0.18 * L
    cx, cy = mx - dy / L * bend, my + dx / L * bend
    pts = []
    for i in range(41):
        t = i / 40
        x = (1 - t) ** 2 * x0 + 2 * (1 - t) * t * cx + t * t * x1
        y = (1 - t) ** 2 * y0 + 2 * (1 - t) * t * cy + t * t * y1
        pts.append((x, y))
    # Trim to marker edges.
    line = LineString(pts)
    s0 = a["r"] + 2.0
    s1 = line.length - b["r"] - 2.5
    if s1 <= s0:
        return pts
    return list(shapely.ops.substring(line, s0, s1).coords)


def _build_graticule(sc: Scene):
    fr = sc.frame
    w, s, e, n = fr.geo_bounds(pad=0)
    span = max(e - w, n - s)
    step = sc.spec.graticule if isinstance(sc.spec.graticule, (int, float)) and sc.spec.graticule is not True else \
        nice_number(span / 4.5)
    step = max(step, 0.25)
    lines = []
    lon = math.ceil(w / step) * step
    while lon <= e:
        lines.append(("lon", lon, LineString([(lon, s + t * (n - s) / 60) for t in range(61)])))
        lon += step
    lat = math.ceil(s / step) * step
    while lat <= n:
        lines.append(("lat", lat, LineString([(w + t * (e - w) / 120, lat) for t in range(121)])))
        lat += step
    frect = fr.rect
    edges = {"top": LineString([(fr.x, fr.y), (fr.x + fr.w, fr.y)]),
             "bottom": LineString([(fr.x, fr.y + fr.h), (fr.x + fr.w, fr.y + fr.h)]),
             "left": LineString([(fr.x, fr.y), (fr.x, fr.y + fr.h)]),
             "right": LineString([(fr.x + fr.w, fr.y), (fr.x + fr.w, fr.y + fr.h)])}
    for kind, val, ll in lines:
        g = fr.to_page(ll, clip=False, simplify=0)
        if g is None:
            continue
        sc.graticule.append(g.intersection(frect))
        sides = ("top", "bottom") if kind == "lon" else ("left", "right")
        for side in sides:
            hit = g.intersection(edges[side])
            for pt in getattr(hit, "geoms", [hit]):
                if pt.is_empty or pt.geom_type != "Point":
                    continue
                sc.ticks.append((side, (pt.x, pt.y), _deg(val, kind, step)))


def _deg(v, kind, step):
    hemi = ("E" if v >= 0 else "W") if kind == "lon" else ("N" if v >= 0 else "S")
    a = abs(v)
    if step >= 1:
        return f"{a:.0f}°{hemi}"
    d = int(a)
    mnt = round((a - d) * 60)
    return f"{d}°{mnt:02d}′{hemi}"


DETAIL_CLUSTER_PT = 16.0  # family places closer than this on the page get a magnified panel


def _plan_details(sc: "Scene", index: lb.Index) -> list:
    """Magnified panels for family places too crowded to name at the map's scale
    (four generations in two neighbouring villages on a transatlantic map)."""
    spec = sc.spec
    if spec.furniture in ("bare", "figure") or spec.details in (None, "none", False):
        return []
    groups: list[list] = []
    if spec.details == "auto":
        pts = [m_ for m_ in sc.markers + sc.areas if m_["place"].placement != "key"]  # an asked-for key wins
        for m_ in sorted(pts, key=lambda m_: -m_["place"].mentions):
            near = [g for g in groups if any(math.hypot(m_["x"] - o["x"], m_["y"] - o["y"]) < DETAIL_CLUSTER_PT
                                             for o in g)]
            merged = [m_] + [o for g in near for o in g]
            for g in near:
                groups.remove(g)
            groups.append(merged)
        # Not one point on the ground (a cemetery geocoded onto its town shares that town's label instead).
        groups = [g for g in groups if len({(round(o["place"].lon, 4), round(o["place"].lat, 4)) for o in g}) >= 2]
        groups.sort(key=lambda g: -sum(1 if o["place"].role == "focus" else 0.3 for o in g))
        groups = groups[:2]
    else:
        for d in spec.details:
            ids = set(d.get("places") or [])
            groups.append([m_ for m_ in sc.markers + sc.areas if m_["place"].id in ids])
    out = []
    fr = sc.frame
    taken = []
    for gi, g in enumerate(groups):
        cfg = spec.details[gi] if isinstance(spec.details, list) else {}
        w = cfg.get("width", min(200.0, fr.w * 0.3))
        h = w * cfg.get("aspect", 0.72)
        m = 7.0
        corners = {"SW": (fr.x + m, fr.y + fr.h - h - m), "SE": (fr.x + fr.w - w - m, fr.y + fr.h - h - m),
                   "NW": (fr.x + m, fr.y + m), "NE": (fr.x + fr.w - w - m, fr.y + m)}
        gx = sum(o["x"] for o in g) / len(g)
        gy = sum(o["y"] for o in g) / len(g)
        best = None
        for name, (x, y) in corners.items():
            r = box(x - 4, y - 4, x + w + 4, y + h + 4)
            if any(r.intersects(t) for t in taken):
                continue
            cost = sum(1 for m_ in sc.markers if r.contains(Point(m_["x"], m_["y"]))) * 1e6
            cost += sum(1 for j in spec.journeys) and 0
            cost += r.intersection(sc.land).area * 0.5 + math.hypot(x + w / 2 - gx, y + h / 2 - gy) * 60
            if cfg.get("corner") == name:
                cost = -1
            if best is None or cost < best[0]:
                best = (cost, name, x, y)
        if best is None:
            break
        _, corner, x, y = best
        ids = {o["place"].id for o in g}
        places = [copy.deepcopy(o["place"]) for o in g]
        for p in places:
            p.number = None
            p.placement = None if p.placement in ("key", "none") else p.placement
        lons = [p.lon for p in places]
        lats = [p.lat for p in places]
        cx, cy = (min(lons) + max(lons)) / 2, (min(lats) + max(lats)) / 2
        aspect = w / h
        coslat = max(math.cos(math.radians(cy)), 0.2)
        # Half-height (degrees of latitude) that holds every place on both axes, with room for labels.
        hy = max((max(lats) - min(lats)) / 2, (max(lons) - min(lons)) * coslat / 2 / aspect) * 1.45 + 0.03
        hx = hy * aspect / coslat
        sub = dataclasses.replace(
            spec, id=f"{spec.id}-detail{gi + 1}", page={"width": f"{w}pt", "height": f"{h}pt"}, furniture="bare",
            margin=0.0, title="", subtitle="", caption="", graticule=False, inset="none", details=None,
            places=places, journeys=[j for j in spec.journeys if j.src in ids and j.dst in ids],
            extent={"bounds": [cx - hx, cy - hy, cx + hx, cy + hy], "pad": 0.0},
            focus=None, highlight=[], projection="laea", context={**(spec.context or {}), "density": 0.7})
        sub.gazetteer = getattr(spec, "gazetteer", {})  # type: ignore[attr-defined]
        sub_sc = build_scene(sub, sc.theme)
        lost = [m_["place"].name for m_ in sub_sc.markers + sub_sc.areas if m_.get("needs_key")]
        shown = {m_["place"].id for m_ in sub_sc.markers + sub_sc.areas}
        outside = [p.name for p in places if p.id not in shown]
        if (lost or outside) and spec.details == "auto":
            continue  # a panel that cannot name everyone in it helps nobody: they stay on the main map (or its key)
        # An asked-for panel is kept; there is no key in a panel, so say what it could not show.
        sc.dropped += [{"label": n, "kind": "poi-detail", "reason": "no room in detail panel"} for n in lost]
        sc.dropped += [{"label": n, "kind": "poi-detail", "reason": "outside detail panel"} for n in outside]
        taken.append(box(x - 4, y - 4, x + w + 4, y + h + 4))
        sc.layers_used |= sub_sc.layers_used
        # The magnified area, outlined on the main map.
        sf = sub_sc.frame
        edge = [(sf.x + sf.w * t, sf.y) for t in (0, 1)] + [(sf.x + sf.w, sf.y + sf.h), (sf.x, sf.y + sf.h)]
        lon, lat = sf.page_to_ll([e[0] for e in edge], [e[1] for e in edge])
        px, py = fr.ll_to_page(lon, lat)
        region = Polygon(zip(px, py))
        if region.area < 16:
            region = Point(gx, gy).buffer(6, quad_segs=2).envelope
        out.append({"rect": (x, y, w, h), "corner": corner, "region": region, "scene": sub_sc,
                    "places": [o["place"] for o in g]})
        index.add_rect((x - 3, y - 3, x + w + 3, y + h + 3), "inset", f"detail{gi + 1}")
        index.add(region.buffer(1.0), "marker", f"detail{gi + 1}-region")
    return out


def _draw_detail(ctx, sc: "Scene", d: dict):
    th = sc.theme
    x, y, w, h = d["rect"]
    # Callout: region outline and a leader to the panel's nearest corner.
    stroke(ctx, d["region"].exterior, C(th, "frame"), 0.5)
    rb = d["region"].bounds
    rc = ((rb[0] + rb[2]) / 2, (rb[1] + rb[3]) / 2)
    pc = min(((x, y), (x + w, y), (x, y + h), (x + w, y + h)), key=lambda c: math.hypot(c[0] - rc[0], c[1] - rc[1]))
    ln = LineString([rc, pc])
    ln = ln.difference(d["region"])
    stroke(ctx, ln, C(th, "halo"), 1.6)
    stroke(ctx, ln, C(th, "frame"), 0.4)
    ctx.save()
    ctx.new_path()
    ctx.rectangle(x, y, w, h)
    ctx.clip()
    ctx.translate(x, y)
    draw_scene(ctx, d["scene"])
    ctx.restore()
    ctx.new_path()
    ctx.rectangle(x, y, w, h)
    ctx.set_source_rgb(*C(th, "frame"))
    ctx.set_line_width(0.6)
    ctx.stroke()
    f, s = font(th, "legend")
    denom = d["scene"].frame.scale_denominator()
    run = ts.shape(f"Detail, about 1:{float(f'{denom:.2g}'):,.0f}", f, s * 0.82)
    fill(ctx, box(x + 2, y + h - run.height - 4, x + run.width + 6, y + h - 1.5), C(th, "halo"))
    ts.draw(ctx, run, x + 4, y + h - 4 + 0.5 - run.descent, C(th, "muted"))


def _build_inset(sc: Scene, index: lb.Index):
    fr = sc.frame
    cfg = sc.spec.inset if isinstance(sc.spec.inset, dict) else {}
    iw = cfg.get("width", min(150.0, fr.w * 0.2))
    ih = iw * cfg.get("aspect", 0.78)
    m = 7.0
    corners = {
        "NW": (fr.x + m, fr.y + m), "NE": (fr.x + fr.w - iw - m, fr.y + m),
        "SW": (fr.x + m, fr.y + fr.h - ih - m), "SE": (fr.x + fr.w - iw - m, fr.y + fr.h - ih - m),
    }
    want = cfg.get("corner")
    best = None
    for name, (x, y) in corners.items():
        r = box(x - 4, y - 4, x + iw + 4, y + ih + 4)
        cost = sum(1 for m_ in sc.markers if r.contains(Point(m_["x"], m_["y"]))) * 1e6
        if sc.focus is not None:
            cost += r.intersection(sc.focus).area * 50
        cost += r.intersection(sc.land).area
        if want == name:
            cost = -1
        if best is None or cost < best[0]:
            best = (cost, name, x, y)
    _, corner, x, y = best
    # Inset geography: same centre, ~7x wider ground extent.
    cx, cy = fr.x + fr.w / 2, fr.y + fr.h / 2
    lon0, lat0 = (float(v) for v in fr.page_to_ll(cx, cy))
    ground_w = (fr.ext[2] - fr.ext[0]) * cfg.get("zoom_out", 7.0)
    ground_w = min(max(ground_w, 1.6e6), 1.1e7)
    kind = "ortho" if ground_w > 5e6 else "laea"
    from .geo import make_crs as _mk
    crs = _mk(kind, lon0, lat0, lon0, lat0)
    half_w, half_h = ground_w / 2, ground_w / 2 * ih / iw
    ifr = Frame(crs, x, y, iw, ih, (-half_w, -half_h, half_w, half_h))
    sc.layers_used |= {"land_50m", "countries_50m", "lakes_50m"}
    land = _union_layer(ifr, ["land_50m"])
    lakes = _union_layer(ifr, ["lakes_50m"], min_area=0.5)
    borders = []
    for f in data.query("countries_50m", ifr.geo_bounds()):
        g = ifr.to_page(f.geom.boundary if hasattr(f.geom, "boundary") else f.geom, simplify=0.2)
        if g is not None:
            borders.append(g)
    borders = shapely.union_all(borders).intersection(land.buffer(-0.2)) if borders else None
    # Main frame footprint in inset coordinates.
    n = 30
    edge = ([(fr.x + fr.w * t / n, fr.y) for t in range(n + 1)] + [(fr.x + fr.w, fr.y + fr.h * t / n) for t in range(n + 1)]
            + [(fr.x + fr.w * (1 - t / n), fr.y + fr.h) for t in range(n + 1)] + [(fr.x, fr.y + fr.h * (1 - t / n)) for t in range(n + 1)])
    lon, lat = fr.page_to_ll([p[0] for p in edge], [p[1] for p in edge])
    px, py = ifr.ll_to_page(lon, lat)
    footprint = Polygon(zip(px, py))
    sc.inset = {"frame": ifr, "land": land, "lakes": lakes, "borders": borders, "footprint": footprint,
                "corner": corner, "projection": kind}
    index.add_rect((x - 3, y - 3, x + iw + 3, y + ih + 3), "inset", "inset")


# --- context labelling ----------------------------------------------------------
def _split_variants(name: str, max_lines: int = 3) -> list[list[str]]:
    words = name.split()
    out = [[name]]
    if len(words) >= 2:
        best = min(range(1, len(words)), key=lambda i: abs(len(" ".join(words[:i])) - len(" ".join(words[i:]))))
        out.append([" ".join(words[:best]), " ".join(words[best:])])
    if len(words) >= 3 and max_lines >= 3:
        k = len(words)
        a, b = k // 3 or 1, 2 * k // 3 or 2
        out.append([" ".join(words[:a]), " ".join(words[a:b]), " ".join(words[b:])])
    return out


def _blocks(name: str, role_font, sizes, *, upper=False, tracking=0, max_lines=3):
    f, base = role_font
    text = name.upper() if upper else name
    blocks = []
    for sz in sizes:
        for variant in _split_variants(text, max_lines):
            blocks.append(lb.TextBlock([ts.shape(t, f, base * sz, tracking=tracking) for t in variant], leading=1.18))
    return blocks


def _label_water(sc: Scene, index: lb.Index):
    fr, th = sc.frame, sc.theme
    sc.layers_used.add("marine")
    sea = sc.water
    feats = []
    for f in _features_in_frame(fr, "marine"):
        nm = _name(f.props)
        if not nm:
            continue
        ml = f.props.get("min_label") or 0
        if ml and ml > sc.z + 1.5:
            continue
        g = fr.to_page(f.geom, simplify=0.5)
        if g is None:
            continue
        g = g.intersection(sea)
        if g.area < 400:
            continue
        feats.append((int(f.props.get("scalerank") or 5), -g.area, nm, g, f.props.get("featurecla", "")))
    for rank, _, nm, g, cla in sorted(feats):
        big = cla.lower() in ("ocean", "sea") or rank <= 1
        sizes = [1.25, 1.1, 1.0, 0.9] if big else [1.0, 0.92, 0.85]
        blocks = _blocks(nm, font(th, "marine"), sizes, upper=big, tracking=220 if big else 60)
        p = lb.place_area(index, f"marine:{nm}", "marine", g, blocks, inset=2.5)
        if p:
            p.style = {"color": "water_text"}
            lb.commit(index, p)
            sc.labels.append(p)
        else:
            sc.dropped.append({"label": nm, "kind": "marine", "reason": "no room"})
    # Lakes large enough to hold their own name.
    for f in _features_in_frame(fr, "lakes"):
        nm = _name(f.props)
        if not nm:
            continue
        g = fr.to_page(f.geom)
        if g is None or g.area < 250:
            continue
        blocks = _blocks(nm, font(th, "lake"), [1.0, 0.9], tracking=30)
        p = lb.place_area(index, f"lake:{nm}", "lake", g, blocks, inset=1.2)
        if p:
            p.style = {"color": "water_text"}
            lb.commit(index, p)
            sc.labels.append(p)


def _label_admin(sc: Scene, index: lb.Index):
    fr, th = sc.frame, sc.theme
    land = sc.land
    jobs = []
    sc.layers_used |= {"countries", "states"}
    for f in _features_in_frame(fr, "countries"):
        nm = f.props.get("name") or _name(f.props)
        if _mostly_offpage(fr, f.geom):
            continue  # a local map inside one country: naming the country adds nothing
        g = fr.to_page(f.geom, simplify=0.5)
        if g is None:
            continue
        g = g.intersection(land)
        if g.area < 2500:
            continue
        jobs.append((0, -g.area, nm, g, "country"))
    if sc.z > 4.6:
        for f in _features_in_frame(fr, "states"):
            nm = _name(f.props)
            ml = f.props.get("min_label") or 0
            if not nm or (ml and ml > sc.z + 1.5):
                continue
            g = fr.to_page(f.geom, simplify=0.5)
            if g is None:
                continue
            g = g.intersection(land)
            if g.area < 1500:
                continue
            jobs.append((1, -g.area, nm, g, "state"))
    n_countries = sum(1 for j in jobs if j[4] == "country")
    for _, _, nm, g, kind in sorted(jobs, key=lambda j: (j[0], j[1])):
        if kind == "country" and n_countries == 1 and sc.z > 6.5:
            continue  # a single-country regional map: the country name adds nothing
        role = font(th, kind)
        sizes = [1.2, 1.0, 0.9] if kind == "country" else [1.0, 0.9]
        blocks = _blocks(nm, role, sizes, upper=True, tracking=260 if kind == "country" else 180, max_lines=2)
        p = lb.place_area(index, f"{kind}:{nm}", kind, g, blocks, inset=3)
        if p:
            p.style = {"color": "area_text"}
            lb.commit(index, p, pad=2)
            sc.labels.append(p)
        else:
            sc.dropped.append({"label": nm, "kind": kind, "reason": "no room"})


def _mostly_offpage(fr: Frame, geom, ratio: float = 6.0) -> bool:
    """True when a named area is much larger than the whole map (its name
    would describe the sheet, not a place on it). Compared as lon/lat boxes,
    which is crude but never clipped to the frame."""
    w, s_, e, n = fr.geo_bounds(pad=0)
    fw, fs, fe, fn = geom.bounds
    frame_box = max((e - w) * (n - s_), 1e-9)
    return (fe - fw) * (fn - fs) > ratio * frame_box


def _label_context_places(sc: Scene, index: lb.Index, density: float):
    fr, th = sc.frame, sc.theme
    poi_xy = [(m_["x"], m_["y"], m_["place"].name.lower()) for m_ in sc.markers]
    cands = []
    # Regional and local maps use GeoNames towns (500+ people); wider maps use
    # Natural Earth's curated populated places.
    use_towns = sc.z > 6.0 and data.available("towns")
    key = "towns" if use_towns else "places"
    sc.layers_used.add(key)
    for f in _features_in_frame(fr, key):
        if use_towns:
            pop = f.props.get("population") or 0
            major = f.props.get("fcode") in ("PPLC", "PPLA") or pop >= 100_000
            sort_key = (0 if f.props.get("fcode") in ("PPLC", "PPLA") else 1, -pop)
            nm = f.props.get("name") or ""
        else:
            mz = f.props.get("min_zoom") or 0
            if mz > sc.z + 1.2:
                continue
            major = bool(f.props.get("adm0cap")) or (f.props.get("scalerank") or 9) <= 3
            sort_key = (mz, f.props.get("scalerank") or 9, -(f.props.get("pop_max") or 0))
            nm = f.props.get("name") or ""
        x, y = (float(v) for v in fr.ll_to_page(f.geom.x, f.geom.y))
        if not (fr.x + 4 < x < fr.x + fr.w - 4 and fr.y + 4 < y < fr.y + fr.h - 4):
            continue
        if use_towns and f.props.get("country") == "IE":
            nm = _english_name(f.props.get("geonameid"), nm)
        if not nm or nm[-1].isdigit() or _admin_like(nm):  # reserve/lot numbers and council areas are not towns
            continue
        # Never compete with the family's own places.
        near_same = max(fr.w, fr.h) * 0.25  # same name nearby: the family's place already marks it
        if any(math.hypot(x - px, y - py) < 10 or (_same_place(pn, nm) and math.hypot(x - px, y - py) < near_same)
               for px, py, pn in poi_xy):
            continue
        cands.append((sort_key, nm, x, y, major))
    budget = int(fr.w * fr.h / 72 / 72 * 0.6 * density)
    n = 0
    seen = set()
    for _, nm, x, y, major in sorted(cands, key=lambda c: c[0]):
        if nm in seen:
            continue
        seen.add(nm)
        if n >= budget:
            break
        r = 1.5 if major else 1.15
        dot = Point(x, y).buffer(r + 0.8, quad_segs=4)
        if index.hits(dot):
            continue
        blk = lb.TextBlock([ts.shape(nm, *font(th, "place_major" if major else "place"))])
        p = lb.place_point(index, f"place:{nm}", "place", (x, y), r, blk)
        if p is None:
            continue
        p.style = {"color": "muted"}
        lb.commit(index, p, pad=0.8)
        index.add(dot, "marker", f"place:{nm}")
        sc.labels.append(p)
        sc.context_dots.append((x, y, r, major))
        n += 1


@lru_cache(maxsize=1)
def _admin2_names() -> frozenset:
    if not data.available("gn_admin2"):
        return frozenset()
    return frozenset(r[1] for r in data.table("gn_admin2") if len(r) > 1)


# Irish-language forms GeoNames uses for some towns: the article "An"/"Na" or an
# eclipsed initial ("gCearr", "bPort"). Accented English names (Dún Laoghaire) are left alone.
_IRISH = re.compile(r"^(?:An|Na)\s|\s(?:gC|bP|dT|mB|nG|bhF|tS)[a-zá-ú]")


@lru_cache(maxsize=1)
def _ie_alternates() -> dict:
    if not data.available("gn_IE"):
        return {}
    return {f.props["geonameid"]: f.props.get("alt") or [] for f in data.load("gn_IE")}


def _english_name(gid, name: str) -> str:
    """GeoNames gives some Irish towns their Irish name ("An Muileann gCearr");
    a reader of an English-language family history looks for "Mullingar"."""
    if not _IRISH.search(name):
        return name
    for alt in _ie_alternates().get(gid, []):
        if alt.isascii() and alt[:1].isupper() and not _IRISH.search(alt) and len(alt.split()) <= 2 \
                and not alt.isupper() and not set(alt.lower().split()) & set(name.lower().split()):
            return alt
    return name


def _admin_like(name: str) -> bool:
    """GeoNames lists some council areas as populated places ("South Dublin",
    "Londonderry County Borough"); they are not towns a reader can find."""
    return bool(re.search(r"\b(?:County Borough|Borough Council|District|Municipality)\b", name)) or \
        (name in _admin2_names() and " " in name)


def _same_place(poi_name: str, town: str) -> bool:
    a = poi_name.lower().replace("&", " ").replace(" and ", " ").split()
    b = town.lower()
    return b in poi_name.lower() or (a and a[0] == b.split()[0])


def _label_rivers(sc: Scene, index: lb.Index):
    th = sc.theme
    by_name: dict[str, list] = {}
    for g, nm, rank in sc.river_names:
        if nm:
            by_name.setdefault(nm, []).append((g, rank))
    order = sorted(by_name.items(), key=lambda kv: (min(r for _, r in kv[1]), -sum(g.length for g, _ in kv[1])))
    for nm, parts in order[:14]:
        g = shapely.line_merge(shapely.union_all([p for p, _ in parts]))
        f, s = font(th, "river")
        run = ts.shape(nm, f, s, tracking=70)
        p = lb.place_line(index, f"river:{nm}", "river", g, run)
        if p:
            p.style = {"color": "water_text"}
            lb.commit(index, p, pad=0.6)
            sc.labels.append(p)


def _label_regions(sc: Scene, index: lb.Index):
    fr, th = sc.frame, sc.theme
    sc.layers_used.add("regions")
    for f in _features_in_frame(fr, "regions"):
        nm = _name(f.props)
        ml = f.props.get("min_label") or 0
        if not nm or (ml and ml > sc.z + 1.0) or str(f.props.get("featurecla", "")).lower() == "continent":
            continue
        if _mostly_offpage(fr, f.geom, ratio=3.0):
            continue  # "British Isles" across a county map
        g = fr.to_page(f.geom, simplify=0.5)
        if g is None or g.area < 1800:
            continue
        g = g.intersection(sc.land)
        if any(p.owner.split(":", 1)[-1].lower() == nm.lower() for p in sc.labels):
            continue  # already named as a state, country or sea
        blocks = _blocks(nm, font(th, "region"), [1.0, 0.9], upper=True, tracking=200, max_lines=2)
        p = lb.place_area(index, f"region:{nm}", "region", g, blocks, inset=3)
        if p:
            p.style = {"color": "region_text"}
            lb.commit(index, p, pad=2)
            sc.labels.append(p)


# ---------------------------------------------------------------------------
# Drawing
def add_path(ctx: cairo.Context, g) -> None:
    if g is None or g.is_empty:
        return
    t = g.geom_type
    if t == "Polygon":
        for ring in [g.exterior, *g.interiors]:
            cs = ring.coords
            ctx.move_to(*cs[0])
            for c in cs[1:]:
                ctx.line_to(*c)
            ctx.close_path()
    elif t in ("LineString", "LinearRing"):
        cs = g.coords
        if len(cs) < 2:
            return
        ctx.move_to(*cs[0])
        for c in cs[1:]:
            ctx.line_to(*c)
    elif hasattr(g, "geoms"):
        for sub in g.geoms:
            add_path(ctx, sub)


def fill(ctx, g, color, alpha=1.0):
    ctx.new_path()
    add_path(ctx, g)
    ctx.set_fill_rule(cairo.FILL_RULE_EVEN_ODD)
    ctx.set_source_rgba(*color, alpha)
    ctx.fill()


def stroke(ctx, g, color, width, dash=None, alpha=1.0, cap=cairo.LINE_CAP_ROUND):
    ctx.new_path()
    if g is not None and g.geom_type in ("Polygon", "MultiPolygon"):
        g = g.boundary
    add_path(ctx, g)
    ctx.set_source_rgba(*color, alpha)
    ctx.set_line_width(width)
    ctx.set_line_cap(cap)
    ctx.set_line_join(cairo.LINE_JOIN_ROUND)
    ctx.set_dash(dash or [])
    ctx.stroke()
    ctx.set_dash([])


def draw_symbol(ctx, sym, x, y, r):
    ctx.new_path()
    if sym == "circle":
        ctx.arc(x, y, r, 0, 2 * math.pi)
    elif sym == "square":
        s = r * 0.9
        ctx.rectangle(x - s, y - s, 2 * s, 2 * s)
    elif sym == "diamond":
        s = r * 1.25
        ctx.move_to(x, y - s); ctx.line_to(x + s, y); ctx.line_to(x, y + s); ctx.line_to(x - s, y); ctx.close_path()
    elif sym == "triangle":
        s = r * 1.3
        ctx.move_to(x, y - s); ctx.line_to(x + s * 0.92, y + s * 0.6); ctx.line_to(x - s * 0.92, y + s * 0.6)
        ctx.close_path()
    elif sym == "star":
        for i in range(10):
            rr = r * 1.35 if i % 2 == 0 else r * 0.6
            a = -math.pi / 2 + i * math.pi / 5
            (ctx.move_to if i == 0 else ctx.line_to)(x + rr * math.cos(a), y + rr * math.sin(a))
        ctx.close_path()
    elif sym == "cross":
        s, t = r * 1.2, r * 0.38
        ctx.move_to(x - t, y - s); ctx.line_to(x + t, y - s); ctx.line_to(x + t, y - t * 0.6)
        ctx.line_to(x + s * 0.8, y - t * 0.6); ctx.line_to(x + s * 0.8, y + t * 1.2); ctx.line_to(x + t, y + t * 1.2)
        ctx.line_to(x + t, y + s); ctx.line_to(x - t, y + s); ctx.line_to(x - t, y + t * 1.2)
        ctx.line_to(x - s * 0.8, y + t * 1.2); ctx.line_to(x - s * 0.8, y - t * 0.6); ctx.line_to(x - t, y - t * 0.6)
        ctx.close_path()


def draw_marker(ctx, th, status, sym, x, y, r, number=None):
    accent, paper = C(th, "accent"), C(th, "paper")
    draw_symbol(ctx, sym, x, y, r + 0.7)  # paper knock-out ring
    ctx.set_source_rgb(*paper)
    ctx.fill()
    draw_symbol(ctx, sym, x, y, r)
    if status == "documented":
        ctx.set_source_rgb(*accent)
        ctx.fill()
    else:
        ctx.set_source_rgb(*paper)
        ctx.fill_preserve()
        ctx.set_source_rgb(*accent)
        ctx.set_line_width(0.95 if r > 2.5 else 0.8)
        ctx.set_dash([1.3, 0.9] if status == "candidate" else [])
        ctx.stroke()
        ctx.set_dash([])
    if number is not None:
        run = ts.shape(str(number), "sans-bold", r * 1.25)
        col = paper if status == "documented" else accent
        ts.draw(ctx, run, x - run.width / 2, y + r * 0.42, col)


def draw_block(ctx, th, p: lb.Placed, color, halo=True):
    for run, (x, y) in zip(p.block.lines, p.origins):
        ts.draw(ctx, run, x, y, color, halo=C(th, "halo") if halo else None, halo_width=1.8)


def draw_scene(ctx: cairo.Context, sc: Scene):
    th, fr, lay, spec = sc.theme, sc.frame, sc.layout, sc.spec
    opts = cairo.FontOptions()
    opts.set_hint_metrics(cairo.HINT_METRICS_OFF)
    opts.set_hint_style(cairo.HINT_STYLE_NONE)
    ctx.set_font_options(opts)

    ctx.set_source_rgb(*C(th, "page" if "page" in th else "paper"))
    ctx.paint()

    # --- map body, clipped -------------------------------------------------------
    ctx.save()
    ctx.rectangle(fr.x, fr.y, fr.w, fr.h)
    ctx.clip()
    fill(ctx, fr.rect, C(th, "water"))
    for g in sc.graticule:
        stroke(ctx, g.intersection(sc.water), C(th, "graticule"), th["graticule_width"])
    for ring, a in sc.ripples:
        stroke(ctx, ring, C(th, "water_ripple"), 0.3, alpha=a)
    fill(ctx, sc.land, C(th, "land"))
    for g, _ in sc.highlights:
        fill(ctx, g.intersection(sc.land), C(th, "highlight_fill"))
    for a in sc.areas:
        fill(ctx, a["geom"].intersection(sc.land), C(th, "accent_soft"),
             0.75 if a["place"].status == "documented" else 0.4)
    fill(ctx, sc.lakes, C(th, "water"))
    draw_terrain(ctx, sc)
    stroke(ctx, sc.lakes, C(th, "lake_stroke"), 0.3)
    for g, w, _ in sorted(sc.rivers, key=lambda r: -r[2]):
        stroke(ctx, g, C(th, "river"), w)
    if sc.state_lines is not None:
        stroke(ctx, sc.state_lines, C(th, "state_line"), th["state_width"], dash=th["state_dash"])
    if sc.country_lines is not None and not sc.country_lines.is_empty:
        stroke(ctx, sc.country_lines, C(th, "country_ribbon"), th["country_ribbon_width"], alpha=0.85)
        stroke(ctx, sc.country_lines, C(th, "country_line"), th["country_width"], dash=th["country_dash"],
               cap=cairo.LINE_CAP_BUTT)
    stroke(ctx, sc.land, C(th, "coast"), th["coast_width"])

    # Context labels and town dots (dimmed with the background outside focus).
    for x, y, r, major in sc.context_dots:
        ctx.new_path()
        if major:
            ctx.rectangle(x - r, y - r, 2 * r, 2 * r)
        else:
            ctx.arc(x, y, r, 0, 2 * math.pi)
        ctx.set_source_rgb(*C(th, "context_dot"))
        ctx.fill()
    for p in sc.labels:
        col = C(th, p.style.get("color", "muted"))
        if p.path is not None:
            run, pts, start, offset = p.path
            ts.draw_on_path(ctx, run, pts, start, col, halo=C(th, "water"), halo_width=1.2, offset=offset)
        else:
            halo = p.kind in ("place", "state", "country", "region")
            draw_block(ctx, th, p, col, halo=halo)

    # Focus: feathered wash over everything outside the area of interest.
    if sc.focus is not None:
        dim = (spec.focus or {}).get("dim", th["dim_alpha"])
        steps, feather = 6, (spec.focus or {}).get("feather_pt", 14)
        paper = C(th, "paper")
        prev = sc.focus
        for i in range(1, steps + 1):
            nxt = sc.focus.buffer(feather * i / steps, quad_segs=8)
            fill(ctx, nxt.difference(prev), paper, dim * (i - 0.5) / steps)
            prev = nxt
        fill(ctx, fr.rect.difference(prev), paper, dim)

    for g, _ in sc.highlights:
        stroke(ctx, g, C(th, "highlight_line"), 0.75)
    for a in sc.areas:
        dash = None if a["place"].status == "documented" else ([2.0, 1.2] if a["place"].status == "reported" else [0.8, 1.2])
        stroke(ctx, a["geom"], C(th, "accent"), 0.6, dash=dash)

    for j in sc.journeys:
        ln = LineString(j["pts"])
        dash = None if j["status"] == "documented" else ([3, 2] if j["status"] == "reported" else [1, 1.6])
        stroke(ctx, ln, C(th, "halo"), 2.4)
        stroke(ctx, ln, C(th, "journey"), 0.9, dash=dash, cap=cairo.LINE_CAP_BUTT)
        (x1, y1), (x0, y0) = j["pts"][-1], j["pts"][-3]
        a = math.atan2(y1 - y0, x1 - x0)
        ctx.new_path()
        ctx.move_to(x1, y1)
        for da in (2.6, -2.6):
            ctx.line_to(x1 - 5 * math.cos(a + da / 6), y1 - 5 * math.sin(a + da / 6))
        ctx.close_path()
        ctx.set_source_rgb(*C(th, "journey"))
        ctx.fill()

    # Family places.
    for p in sc.poi_labels:
        if p.leader:
            stroke(ctx, LineString(p.leader), C(th, "halo"), 1.6)
            stroke(ctx, LineString(p.leader), C(th, "muted"), 0.4)
    for m_ in sc.markers:
        if m_.get("anchor"):
            ax, ay = m_["anchor"]
            ln = LineString([(ax, ay), (m_["x"], m_["y"])])
            stroke(ctx, ln, C(th, "halo"), 1.8)
            stroke(ctx, ln, C(th, "accent"), 0.5)
            ctx.new_path()
            ctx.arc(ax, ay, 1.3, 0, 2 * math.pi)
            ctx.set_source_rgb(*C(th, "accent"))
            ctx.fill()
    for m_ in sc.markers:
        if m_.get("approx"):
            ctx.new_path()
            ctx.arc(m_["x"], m_["y"], m_["r"] + 3.6, 0, 2 * math.pi)
            ctx.set_source_rgba(*C(th, "accent"), 0.16)
            ctx.fill()
    for a in sc.areas:
        if a["numbered"]:
            draw_marker(ctx, th, a["place"].status, "circle", a["x"], a["y"], a["r"], a["place"].number)
    for m_ in sorted(sc.markers, key=lambda m_: m_["r"]):
        pl = m_["place"]
        draw_marker(ctx, th, pl.status, pl.symbol, m_["x"], m_["y"], m_["r"],
                    pl.number if m_["numbered"] else None)
    for p in sc.poi_labels:
        draw_block(ctx, th, p, C(th, "ink"))

    if sc.inset:
        _draw_inset(ctx, sc)
    for d in sc.details:
        _draw_detail(ctx, sc, d)
    ctx.restore()

    # --- frame and ticks -----------------------------------------------------------
    ctx.new_path()
    ctx.rectangle(fr.x, fr.y, fr.w, fr.h)
    ctx.set_source_rgb(*C(th, "frame"))
    ctx.set_line_width(th["frame_width"])
    ctx.stroke()
    tf, tsz = font(th, "tick")
    for side, (x, y), text in sc.ticks:
        ctx.new_path()
        L = 3.0
        if side == "top":
            ctx.move_to(x, y); ctx.line_to(x, y - L)
        elif side == "bottom":
            ctx.move_to(x, y); ctx.line_to(x, y + L)
        elif side == "left":
            ctx.move_to(x, y); ctx.line_to(x - L, y)
        else:
            ctx.move_to(x, y); ctx.line_to(x + L, y)
        ctx.set_line_width(0.4)
        ctx.set_source_rgb(*C(th, "frame"))
        ctx.stroke()
        run = ts.shape(text, tf, tsz)
        if side in ("top", "bottom"):
            if x - run.width / 2 < fr.x - 2 or x + run.width / 2 > fr.x + fr.w + 2:
                continue
            ty = y - L - 1.5 if side == "top" else y + L + 1.5 + run.ascent
            ts.draw(ctx, run, x - run.width / 2, ty, C(th, "muted"))
        else:
            if y - run.width / 2 < fr.y - 2 or y + run.width / 2 > fr.y + fr.h + 2:
                continue
            ctx.save()
            ctx.translate(x - L - 1.5 if side == "left" else x + L + 1.5, y)
            ctx.rotate(-math.pi / 2 if side == "left" else math.pi / 2)
            ts.draw(ctx, run, -run.width / 2, 0, C(th, "muted"))
            ctx.restore()

    # --- header ---------------------------------------------------------------------
    for i, (run, x, y) in enumerate(lay.header):
        ts.draw(ctx, run, x, y, C(th, "ink") if i == 0 else C(th, "muted"))

    if spec.furniture == "figure":
        _draw_figure_footer(ctx, sc)
    elif spec.furniture != "bare":
        _draw_footer(ctx, sc)


def _draw_inset(ctx, sc: Scene):
    th, ins = sc.theme, sc.inset
    ifr: Frame = ins["frame"]
    ctx.save()
    ctx.rectangle(ifr.x - 2.5, ifr.y - 2.5, ifr.w + 5, ifr.h + 5)
    ctx.set_source_rgb(*C(th, "paper"))
    ctx.fill()
    ctx.rectangle(ifr.x, ifr.y, ifr.w, ifr.h)
    ctx.clip()
    fill(ctx, ifr.rect, C(th, "water"))
    fill(ctx, ins["land"], C(th, "land"))
    fill(ctx, ins["lakes"], C(th, "water"))
    if ins["borders"] is not None:
        stroke(ctx, ins["borders"], C(th, "country_line"), 0.3, alpha=0.7)
    stroke(ctx, ins["land"], C(th, "coast"), 0.3)
    fp = ins["footprint"]
    fill(ctx, fp, C(th, "accent"), 0.12)
    stroke(ctx, fp, C(th, "accent"), 0.9)
    ctx.restore()
    ctx.new_path()
    ctx.rectangle(ifr.x, ifr.y, ifr.w, ifr.h)
    ctx.set_source_rgb(*C(th, "frame"))
    ctx.set_line_width(0.45)
    ctx.stroke()


def _scale_bar(ctx, sc: Scene, x, y, width):
    th, fr = sc.theme, sc.frame
    cx, cy = fr.x + fr.w / 2, fr.y + fr.h / 2
    m_per_pt = fr.ground_distance((cx - 50, cy), (cx + 50, cy)) / 100
    f, s = font(th, "legend")
    ink = C(th, "ink")
    rows = []
    for unit, k in (("km", 1000.0), ("mi", 1609.344)):
        total = nice_number(width * 0.8 * m_per_pt / k)
        rows.append((unit, total, total * k / m_per_pt))
    yy = y
    for unit, total, Lpt in rows:
        segs = 4 if str(total)[0] in "124" else 5
        for i in range(segs):
            ctx.new_path()
            ctx.rectangle(x + Lpt * i / segs, yy, Lpt / segs, 2.6)
            ctx.set_source_rgb(*(ink if i % 2 == 0 else C(th, "paper")))
            ctx.fill_preserve()
            ctx.set_source_rgb(*ink)
            ctx.set_line_width(0.35)
            ctx.stroke()
        for v, xx in ((0, x), (total / 2, x + Lpt / 2), (total, x + Lpt)):
            label = f"{v:g}" + (f" {unit}" if v == total else "")
            run = ts.shape(label, f, s * 0.86)
            ts.draw(ctx, run, xx - (0 if v == total else run.width / 2), yy + 2.6 + run.ascent + 1.6, C(th, "muted"))
        yy += 18
    denom = fr.scale_denominator()
    # Two significant figures: nice_number() floors to 1/2/2.5/5 and would understate 1:4.4M as 1:2.5M.
    approx = float(f"{denom:.2g}")
    run = ts.shape(f"Scale about 1:{approx:,.0f} at centre", f, s * 0.86)
    ts.draw(ctx, run, x, yy + run.ascent, C(th, "muted"))
    return yy + run.height


def _legend_rows(sc: Scene):
    th = sc.theme
    rows = []
    statuses = [s for s in ("documented", "reported", "candidate") if any(m_["place"].status == s for m_ in sc.markers)]
    for s in statuses:
        rows.append(("marker", s, sc.spec.status_labels.get(s) or STATUS_TEXT[s]))
    if any(m_.get("approx") for m_ in sc.markers):
        rows.append(("approx", None, "Approximate: shown at the parish, township or county named"))
    if sc.areas:
        rows.append(("area", None, "County named in the record, no closer place (modern county outline)"
                     if any(a["place"].area.get("layer") == "counties_us" for a in sc.areas)
                     else "County named in the record, no closer place"))
    if sc.journeys:
        for s in sorted({j["status"] for j in sc.journeys}, key=["documented", "reported", "candidate"].index):
            rows.append(("journey", s, {"documented": "Documented move", "reported": "Reported move (schematic)",
                                        "candidate": "Possible move (schematic)"}[s]))
    for _, label in sc.highlights:
        if label:
            rows.append(("highlight", None, label))
    if sc.context_dots:
        rows.append(("town", None, "Present-day town, for orientation"))
    if sc.country_lines is not None and not sc.country_lines.is_empty:
        rows.append(("border", None, "Modern international boundary"))
    if sc.state_lines is not None and not sc.state_lines.is_empty:
        rows.append(("state", None, "Modern state or provincial boundary"))
    return rows


def _legend_symbol(ctx, th, kind, status, lx, cy):
    """Draw one legend swatch with its left edge at lx, centred on cy (about 14 pt wide)."""
    if kind == "marker":
        draw_marker(ctx, th, status, "circle", lx + 4, cy, 3.0)
    elif kind == "journey":
        ln = LineString([(lx, cy), (lx + 14, cy)])
        stroke(ctx, ln, C(th, "journey"), 0.9, dash=None if status == "documented" else (
            [3, 2] if status == "reported" else [1, 1.6]), cap=cairo.LINE_CAP_BUTT)
    elif kind == "approx":
        ctx.new_path(); ctx.arc(lx + 4, cy, 6.2, 0, 2 * math.pi)
        ctx.set_source_rgba(*C(th, "accent"), 0.16); ctx.fill()
        draw_marker(ctx, th, "documented", "circle", lx + 4, cy, 2.3)
    elif kind == "area":
        ctx.new_path(); ctx.rectangle(lx, cy - 3.5, 9, 7)
        ctx.set_source_rgba(*C(th, "accent_soft"), 0.75); ctx.fill_preserve()
        ctx.set_source_rgb(*C(th, "accent")); ctx.set_line_width(0.6); ctx.stroke()
    elif kind == "highlight":
        ctx.new_path(); ctx.rectangle(lx, cy - 3.5, 9, 7)
        ctx.set_source_rgb(*C(th, "highlight_fill")); ctx.fill_preserve()
        ctx.set_source_rgb(*C(th, "highlight_line")); ctx.set_line_width(0.75); ctx.stroke()
    elif kind == "town":
        ctx.new_path(); ctx.arc(lx + 4, cy, 1.2, 0, 2 * math.pi)
        ctx.set_source_rgb(*C(th, "context_dot")); ctx.fill()
    elif kind == "border":
        ln = LineString([(lx, cy), (lx + 14, cy)])
        stroke(ctx, ln, C(th, "country_ribbon"), th["country_ribbon_width"])
        stroke(ctx, ln, C(th, "country_line"), th["country_width"], dash=th["country_dash"], cap=cairo.LINE_CAP_BUTT)
    elif kind == "state":
        stroke(ctx, LineString([(lx, cy), (lx + 14, cy)]), C(th, "state_line"), th["state_width"] + 0.1,
               dash=th["state_dash"])


def _draw_footer(ctx, sc: Scene):
    th, lay, spec = sc.theme, sc.layout, sc.spec
    top = lay.footer_top
    f, s = font(th, "legend")
    ink, muted = C(th, "ink"), C(th, "muted")
    # Legend
    lx, lw = lay.footer_cols["legend"]
    y = top
    for kind, status, text in _legend_rows(sc):
        cy = y + 4
        _legend_symbol(ctx, th, kind, status, lx, cy)
        lines = ts.wrap(text, f, s, lw - 20)
        for i, line in enumerate(lines):
            ts.draw(ctx, line, lx + 19, cy + 2.4 + i * s * 1.15, ink if kind == "marker" else muted)
        y += LEGEND_ROW + (len(lines) - 1) * s * 1.15
    # Scale
    sx, sw = lay.footer_cols["scale"]
    scale_end = _scale_bar(ctx, sc, sx, top + 1, sw)
    row2 = max(y, scale_end) + 8  # stacked layout: what follows the legend/scale row
    # Key
    if sc.key and lay.key_band:
        bx, by, bw, bh, ncols = lay.key_band
        col_w = bw / ncols
        rows = math.ceil(len(sc.key) / ncols)
        for i, (n, p) in enumerate(sorted(sc.key, key=lambda kv: kv[0])):
            kx, ky = bx + (i // rows) * col_w, by + (i % rows) * KEY_BAND_ROW
            num = ts.shape(f"{n}", "sans-bold", 6.6)
            ts.draw(ctx, num, kx + 8 - num.width, ky + 6.6, C(th, "accent"))
            ts.draw(ctx, _one_line(p.name + (f" — {p.note}" if p.note else ""), col_w - 20), kx + 12, ky + 6.6, ink)
    if sc.key and "key" in lay.footer_cols:
        kx, kw = lay.footer_cols["key"]
        ky = row2 if lay.stacked else top
        for n, p in sorted(sc.key, key=lambda kv: kv[0]):
            num = ts.shape(f"{n}", "sans-bold", 6.6)
            ts.draw(ctx, num, kx + 8 - num.width, ky + 6.6, C(th, "accent"))
            for line in _key_lines(p, kw):
                ts.draw(ctx, line, kx + 12, ky + 6.6, ink)
                ky += 9.2
            ky += 2.5
        if lay.stacked:
            row2 = ky + 6
    # Caption + credit
    cx, cw = lay.footer_cols["caption"]
    cy = row2 if lay.stacked else top
    cf, cs = font(th, "caption")
    for i, line in enumerate(ts.wrap(spec.caption, cf, cs, cw) if spec.caption else []):
        cy_line = cy + cs + i * cs * 1.3
        ts.draw(ctx, line, cx, cy_line, ink)
    ncap = len(ts.wrap(spec.caption, cf, cs, cw)) if spec.caption else 0
    crf, crs = font(th, "credit")
    credit = credit_text(sc)
    for i, line in enumerate(ts.wrap(credit, crf, crs, cw)):
        ts.draw(ctx, line, cx, cy + ncap * cs * 1.3 + 6 + crs + i * crs * 1.25, muted)


def _draw_figure_footer(ctx, sc: Scene):
    th, lay = sc.theme, sc.layout
    f, s = font(th, "legend")
    s *= 0.92
    ink, muted = C(th, "ink"), C(th, "muted")
    lx, lw = lay.footer_cols["legend"]
    items = []
    for kind, status, text in _legend_rows(sc):
        if kind == "marker":
            text = _short_status(sc.spec, status)
        elif kind == "approx":
            text = "Approximate position"
        elif kind == "area":
            text = "County only"
        elif kind == "town":
            text = "Present-day town"
        elif kind in ("border", "state"):
            text = {"border": "Modern border", "state": "Modern state/province line"}[kind]
        items.append((kind, status, ts.shape(text, f, s)))
    x, y = lx, lay.footer_top + 5
    for kind, status, run in items:
        w = run.width + 16
        if x > lx and x + w > lx + lw:
            x, y = lx, y + FIG_ROW
        _legend_symbol(ctx, th, kind, status, x, y)
        ts.draw(ctx, run, x + (17 if kind in ("journey", "border", "state") else 12), y + 2.2,
                ink if kind == "marker" else muted)
        x += w + 9 + (5 if kind in ("journey", "border", "state") else 0)
    sx, sw = lay.footer_cols["scale"]
    _compact_scale(ctx, sc, sx, lay.footer_top + 1, sw)
    if sc.key:
        kx, kw = lay.footer_cols["key"]
        ky = max(y + FIG_ROW, lay.footer_top + 22)
        col_w = kw / 2
        for i, (n, p) in enumerate(sorted(sc.key, key=lambda kv: kv[0])):
            cx = kx + (i % 2) * col_w
            cy = ky + (i // 2) * FIG_ROW
            num = ts.shape(f"{n}", "sans-bold", s)
            ts.draw(ctx, num, cx + 7 - num.width, cy, C(th, "accent"))
            line = ts.wrap(p.name + (f" — {p.note}" if p.note else ""), "label", s, col_w - 16)[0]
            ts.draw(ctx, line, cx + 10, cy, ink)


def _compact_scale(ctx, sc: Scene, x, y, width):
    th, fr = sc.theme, sc.frame
    cx, cy = fr.x + fr.w / 2, fr.y + fr.h / 2
    m_per_pt = fr.ground_distance((cx - 50, cy), (cx + 50, cy)) / 100
    f, s = font(th, "legend")
    ink = C(th, "ink")
    km = nice_number(width * 0.62 * m_per_pt / 1000)
    L = km * 1000 / m_per_pt
    x0 = x + width - L - 4
    for i in range(4):
        ctx.new_path()
        ctx.rectangle(x0 + L * i / 4, y + 2, L / 4, 2.2)
        ctx.set_source_rgb(*(ink if i % 2 == 0 else C(th, "paper")))
        ctx.fill_preserve()
        ctx.set_source_rgb(*ink)
        ctx.set_line_width(0.3)
        ctx.stroke()
    mi = km / 1.609344
    for v, xx, anchor in ((0, x0, 0.5), (km, x0 + L, 1.0)):
        run = ts.shape(f"{v:g}" + (" km" if v else ""), f, s * 0.8)
        ts.draw(ctx, run, xx - run.width * anchor, y + 4.2 + run.ascent + 1.2, C(th, "muted"))
    run = ts.shape(f"≈ {mi:.3g} mi", f, s * 0.78)
    ts.draw(ctx, run, x0 + L - run.width, y + 18, C(th, "muted"))


def _scenes(sc: Scene) -> list[Scene]:
    """The main map and its detail panels: a panel can use sources the main map does not."""
    return [sc] + [d["scene"] for d in sc.details]


def _relief_sources(sc: Scene) -> set[str]:
    return {x.terrain[2]["source"] for x in _scenes(sc) if x.terrain is not None}


def credit_short(sc: Scene) -> str:
    """One line for a book caption; the full text (credit_text) belongs in the
    book's map-sources note."""
    names = []
    for k in sorted(sc.layers_used):
        n = {"naturalearth": "Natural Earth", "gshhg": "GSHHG", "geonames": "GeoNames",
             "townlands": "Townlands.ie/© OpenStreetMap contributors"}.get(data.LAYERS[k].source)
        if n and n not in names:
            names.append(n)
    gz = (getattr(sc.spec, "gazetteer", {}) or {}).get("gazetteer_data", [])
    if any("Townlands" in d.get("source", "") for d in gz) and "Townlands.ie/© OpenStreetMap contributors" not in names:
        names.append("Townlands.ie/© OpenStreetMap contributors")
    if any(d.get("source", "").startswith("GeoNames") for d in gz) and "GeoNames" not in names:
        names.append("GeoNames")
    if any(x.osm_used for x in _scenes(sc)) and "Townlands.ie/© OpenStreetMap contributors" not in names:
        names.append("© OpenStreetMap contributors")
    relief = _relief_sources(sc)
    if "copernicus-glo90" in relief:
        names.append("Copernicus DEM")
    if "naturalearth-sr50m" in relief:
        names.append("Natural Earth relief")
    return f"Map data: {', '.join(dict.fromkeys(names))}. Modern towns and boundaries, for orientation."


def credit_text(sc: Scene) -> str:
    m = re.search(r"\+proj=(\w+)", sc.frame.crs.srs)
    kind = m.group(1) if m else sc.frame.crs.name
    proj = PROJ_NAMES.get(kind, kind)
    srcs = []
    for k in sorted(sc.layers_used):
        label = {"naturalearth": "Natural Earth (public domain)", "gshhg": "GSHHG shorelines (LGPL)",
                 "geonames": "GeoNames towns (CC BY 4.0)",
                 "townlands": "Townlands.ie county outlines, © OpenStreetMap contributors (ODbL)",
                 }.get(data.LAYERS[k].source, data.SOURCES[data.LAYERS[k].source]["name"])
        if label not in srcs:
            srcs.append(label)
    gz = (getattr(sc.spec, "gazetteer", {}) or {}).get("gazetteer_data", [])
    located = []
    if any(d.get("source", "").startswith("GeoNames") for d in gz):
        located.append("GeoNames (CC BY 4.0)")
    if any("Townlands" in d.get("source", "") for d in gz) or "ie_counties" in sc.layers_used:
        located.append("Townlands.ie, © OpenStreetMap contributors (ODbL)")
    loc = f" Family places located with {' and '.join(located)}." if located else ""
    if any(x.osm_used for x in _scenes(sc)):
        from .osm import CREDIT as OSM_CREDIT
        loc += f" Rivers: {OSM_CREDIT}."
    relief = _relief_sources(sc)
    if "naturalearth-sr50m" in relief:
        loc += " Relief: Natural Earth."
    if "copernicus-glo90" in relief:
        from .terrain import COP_CREDIT
        loc += f" Relief: {COP_CREDIT}."
    base = (f"Base map: {', '.join(srcs)}.{loc} Coastlines, boundaries and towns are modern, shown for "
            f"orientation; they are not historical jurisdictions. Place markers are reference points, not surveyed "
            f"locations. Projection: {proj}.")
    return (sc.spec.credit + " " if sc.spec.credit else "") + base


# ---------------------------------------------------------------------------
def render(spec: Spec, out_dir: Path, formats=("pdf", "png", "svg"), dpi: int = 200) -> dict:
    t0 = time.time()
    theme = get_theme(spec.theme, spec.theme_overrides)
    sc = build_scene(spec, theme)
    keyed: set = set()
    for _ in range(4):  # keying one place enlarges its marker, which can push a neighbour into the key too
        fallback = {m_["place"].id for m_ in sc.markers + sc.areas if m_.get("needs_key")}
        if not fallback:
            break
        keyed |= {m_["place"].id for m_ in sc.markers + sc.areas if m_["numbered"]} | fallback
        sc = build_scene(spec, theme, key_ids=keyed)
    out_dir.mkdir(parents=True, exist_ok=True)
    W, H = sc.layout.W, sc.layout.H
    files = {}
    for fmt in formats:
        path = out_dir / f"{spec.id}.{fmt}"
        if fmt == "pdf":
            surf = cairo.PDFSurface(str(path), W, H)
            surf.set_metadata(cairo.PDF_METADATA_TITLE, spec.title or spec.id)
            surf.set_metadata(cairo.PDF_METADATA_CREATOR, "tycho")
            surf.set_metadata(cairo.PDF_METADATA_SUBJECT, spec.caption[:300] if spec.caption else "")
            ctx = cairo.Context(surf)
            draw_scene(ctx, sc)
            surf.finish()
        elif fmt == "svg":
            surf = cairo.SVGSurface(str(path), W, H)
            surf.set_document_unit(cairo.SVG_UNIT_PT)
            ctx = cairo.Context(surf)
            draw_scene(ctx, sc)
            surf.finish()
        elif fmt == "png":
            k = dpi / 72
            surf = cairo.ImageSurface(cairo.FORMAT_RGB24, int(W * k), int(H * k))
            ctx = cairo.Context(surf)
            ctx.scale(k, k)
            draw_scene(ctx, sc)
            surf.write_to_png(str(path))
        elif fmt == "cmyk":
            continue  # after the RGB PDF exists
        files[fmt] = str(path)
    press_report = None
    if "cmyk" in formats:
        from . import press
        src = Path(files["pdf"]) if "pdf" in files else out_dir / f".{spec.id}.rgb.pdf"
        if "pdf" not in files:
            surf = cairo.PDFSurface(str(src), W, H)
            draw_scene(cairo.Context(surf), sc)
            surf.finish()
        dst = out_dir / f"{spec.id}.cmyk.pdf"
        press_report = press.to_cmyk(src, dst, theme)
        if "pdf" not in files:
            src.unlink()
        files["cmyk"] = str(dst)
    audit = make_audit(sc, files, time.time() - t0)
    if press_report is not None:
        audit["checks"]["press"] = press_report
    (out_dir / f"{spec.id}.audit.json").write_text(json.dumps(audit, indent=2, ensure_ascii=False) + "\n")
    return audit


def make_audit(sc: Scene, files: dict, seconds: float) -> dict:
    # Independent overlap check of every placed label box (not trusting the placer).
    boxes = []
    for p in sc.poi_labels + sc.labels:
        if p.box is not None:
            boxes.append((p.owner, box(*p.box)))
        elif p.path is not None:
            run, pts, start, off = p.path
            boxes.append((p.owner, shapely.union_all(lb.glyph_boxes(run, pts, start, off, pad=0))))
    overlaps = []
    for i in range(len(boxes)):
        for j in range(i + 1, len(boxes)):
            if boxes[i][1].intersection(boxes[j][1]).area > 0.5:
                overlaps.append([boxes[i][0], boxes[j][0]])
    fr = sc.frame
    inner = box(fr.x - 0.01, fr.y - 0.01, fr.x + fr.w + 0.01, fr.y + fr.h + 0.01)
    outside = [o for o, g in boxes if not inner.contains(g)]
    sizes = [r.size for p in sc.poi_labels + sc.labels if p.block for r in p.block.lines]
    sizes += [p.path[0].size for p in sc.labels if p.path]
    kinds: dict[str, int] = {}
    for p in sc.labels:
        kinds[p.kind] = kinds.get(p.kind, 0) + 1
    return {
        "id": sc.spec.id,
        "files": files,
        "page": {"size": sc.spec.page, "orientation": sc.spec.orientation, "points": [sc.layout.W, sc.layout.H]},
        "projection": fr.crs.srs,
        "scale_denominator": round(fr.scale_denominator()),
        "effective_zoom": round(sc.z, 2),
        "places": [{"id": m_["place"].id, "name": m_["place"].name, "status": m_["place"].status,
                    "role": m_["place"].role, "page_xy": [round(m_["x"], 1), round(m_["y"], 1)],
                    "keyed": m_["numbered"], "evidence": m_["place"].evidence, "precision": m_["place"].precision,
                    "drawn_as": "approximate point" if m_.get("approx") else "point",
                    "geocode": m_["place"].meta.get("geocode")}
                   for m_ in sc.markers] +
                  [{"id": a["place"].id, "name": a["place"].name, "status": a["place"].status,
                    "precision": a["place"].precision, "drawn_as": "area", "area": a["place"].area,
                    "evidence": a["place"].evidence, "geocode": a["place"].meta.get("geocode")} for a in sc.areas],
        "labels": {"family_places": len(sc.poi_labels), "keyed": len(sc.key), "shared": sc.shared_labels, **kinds},
        "dropped": sc.dropped,
        "checks": {
            "label_overlaps": overlaps,
            "labels_outside_frame": outside,
            "min_label_pt": round(min(sizes), 2) if sizes else None,
            "inset": sc.inset["corner"] if sc.inset else None,
            "details": [{"corner": d["corner"], "places": [p.name for p in d["places"]],
                         "scale_denominator": round(d["scene"].frame.scale_denominator())} for d in sc.details],
            "waterways": ("openstreetmap" if sc.osm_used else
                          {"source": "naturalearth/gshhg", **({"osm_missing": sc.osm_plan["missing"][:12],
                                                               "run": sc.osm_plan["hint"]}
                                                              if sc.osm_plan and sc.osm_plan.get("missing") else {})}),
            "terrain": (sc.terrain[2] if sc.terrain else
                        ({"skipped": "missing data", "run": sc.terrain_plan.get("hint"),
                          "missing": sc.terrain_plan.get("missing", [])[:12]} if sc.terrain_plan else None)),
        },
        "credit": credit_text(sc),
        "credit_short": credit_short(sc),
        "data": data.custody(sorted(sc.layers_used)),
        "gazetteer": {"data": (getattr(sc.spec, "gazetteer", {}) or {}).get("gazetteer_data", []),
                      "unresolved_in_source": len((getattr(sc.spec, "gazetteer", {}) or {}).get("unresolved", []))},
        "fonts": sorted({ts.FONTS[k].file for k in ts.FONTS}),
        "seconds": round(seconds, 2),
    }
