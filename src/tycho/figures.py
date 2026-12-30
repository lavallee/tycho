"""Book figures: one small map per chapter from place-mention files.

``tycho figures DIR`` reads a directory written by a genealogy tool:

- ``book.mentions.json``: every mention in the book (``genealogy-place-mentions/1``);
- ``chNN.mentions.json``: the mentions for chapter NN (same format).

It geocodes the whole book once (so the family's other places can settle
ambiguous names), then renders ``chNN.pdf`` (vector) and ``chNN.png`` (raster
for page-layout tools that cannot place PDF) for each chapter, and writes
``figures.json``: per chapter the files, a suggested caption, the credit line,
the places shown, and the places left off (too far away, or unlocated).

The directory is the whole contract; nothing here knows about the producer.
"""
from __future__ import annotations

import json
from pathlib import Path

from .geocode import GAZETTEER_FORMAT, MENTIONS_FORMAT, _km, run as geocode_run
from .spec import Place, Spec, select_places

CLUSTER_KM = 450.0  # places further apart than this are shown on different maps


def _clusters(places: list[Place]) -> list[list[Place]]:
    """Single-linkage groups of places within CLUSTER_KM of each other."""
    groups: list[list[Place]] = []
    for p in sorted(places, key=lambda p: -p.mentions):
        near = [g for g in groups if any(_km((p.lon, p.lat), (q.lon, q.lat)) <= CLUSTER_KM for q in g)]
        if not near:
            groups.append([p])
            continue
        merged = [p]
        for g in near:
            merged += g
            groups.remove(g)
        groups.append(merged)
    return sorted(groups, key=lambda g: -sum(p.mentions for p in g))


def _places_for_people(gaz: dict, people: set[str]) -> list[Place]:
    out = []
    for d in gaz["places"]:
        ids = set(d.get("person_ids") or [])
        if not ids & people:
            continue
        d = dict(d)
        name = d.pop("name")
        fields = Place.__dataclass_fields__
        allowed = {k: v for k, v in d.items() if k in fields and k != "meta"}
        p = Place(name=name, meta={k: v for k, v in d.items() if k not in fields}, **allowed)
        # Only this chapter's people count toward the label and size.
        ms = [m for m in d.get("mention_index") or [] if m["person"] in people]
        if ms:
            p.mentions = len(ms)
            surnames = []
            for m in ms:
                if m["surname"] and m["surname"] not in surnames:
                    surnames.append(m["surname"])
            years = sorted(m["year"] for m in ms if m.get("year"))
            note = ", ".join(surnames[:3]) + (f" +{len(surnames) - 3}" if len(surnames) > 3 else "")
            if years:
                note += f" · {years[0]}" + (f"–{years[-1]}" if years[-1] != years[0] else "")
            p.note = note
        out.append(p)
    return out


def build_figures(directory: Path, *, width: str = "4.52in", height: str = "3.4in",
                  overrides: Path | None = None, dpi: int = 360, log=print) -> dict:
    from .render import render

    directory = Path(directory)
    book = directory / "book.mentions.json"
    if not book.exists():
        raise FileNotFoundError(f"{book} missing (the producer writes it with the chapter files)")
    doc = json.loads(book.read_text())
    if doc.get("format") != MENTIONS_FORMAT:
        raise ValueError(f"{book}: expected {MENTIONS_FORMAT}")
    gaz_path = directory / "gazetteer.json"
    geocode_run(book, gaz_path, overrides, log=log)
    gaz = json.loads(gaz_path.read_text())
    assert gaz["format"] == GAZETTEER_FORMAT
    unresolved = {u["place"]: u for u in gaz["unresolved"]}

    manifest = {"format": "tycho-figures/1", "gazetteer": gaz_path.name, "chapters": {}}
    for ch_file in sorted(directory.glob("ch*.mentions.json")):
        ch = ch_file.name.split(".")[0]
        cdoc = json.loads(ch_file.read_text())
        people = {m["person"] for m in cdoc["mentions"]}
        places = _places_for_people(gaz, people)
        entry: dict = {"places": [], "elsewhere": [], "unlocated": sorted(
            {m["place"] for m in cdoc["mentions"] if m["place"] in unresolved})}
        if not places:
            entry["reason"] = "no located places"
            manifest["chapters"][ch] = entry
            continue
        groups = _clusters(places)
        shown = groups[0]
        for g in groups[1:]:
            entry["elsewhere"] += [{"name": p.name, "mentions": p.mentions} for p in g]
        # Small scale maps of one or two points read badly: pad generously.
        lons = [p.lon for p in shown]
        lats = [p.lat for p in shown]
        span_km = max(_km((min(lons), min(lats)), (max(lons), max(lats))), 1.0)
        pad = 0.25 if span_km > 80 else (0.8 if span_km > 15 else 2.5)
        spec = Spec(id=ch, page={"width": width, "height": height}, orientation="landscape", furniture="figure",
                    margin=2.0, graticule=False, inset="none", places=select_places(shown, {}),
                    extent={"places": "all", "pad": pad}, projection="laea",
                    status_labels={**(gaz.get("status_meaning") or {}),
                                   "documented_short": "Link documented",
                                   "reported_short": "Link probable",
                                   "candidate_short": "Candidate"},
                    context={"density": 0.55}, base_dir=directory,
                    theme_overrides={"page": "#ffffff"})
        spec.gazetteer = {"gazetteer_data": gaz.get("data", []), "unresolved": []}  # type: ignore[attr-defined]
        if span_km <= 1.0:  # one point: show the place in its surroundings
            p0 = shown[0]
            d = 0.35
            spec.extent = {"bounds": [p0.lon - d * 1.6, p0.lat - d, p0.lon + d * 1.6, p0.lat + d]}
        audit = render(spec, directory, formats=("pdf", "png"), dpi=dpi)
        entry.update({
            "pdf": f"{ch}.pdf", "png": f"{ch}.png", "dpi": dpi,
            "width_in": spec.page_size[0] / 72, "height_in": spec.page_size[1] / 72,
            "places": [p["name"] for p in audit["places"]],
            "scale": f"1:{audit['scale_denominator']:,}",
            "checks": {k: audit["checks"][k] for k in ("label_overlaps", "labels_outside_frame")},
            "credit": audit.get("credit", ""),
            "credit_short": audit.get("credit_short", ""),
        })
        names = ", ".join(entry["places"][:4]) + (" and other places" if len(entry["places"]) > 4 else "")
        cap = f"Places named in this chapter's records: {names}."
        if entry["elsewhere"]:
            cap += " Not shown (too far for this map): " + ", ".join(e["name"] for e in entry["elsewhere"][:4]) + "."
        entry["caption"] = cap
        manifest["chapters"][ch] = entry
        log(f"{ch}: {len(entry['places'])} places, {entry['scale']}")
    (directory / "figures.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=1) + "\n")
    return manifest

