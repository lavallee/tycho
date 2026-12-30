"""tycho command line."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def _fetch_local(spec_paths, *, dem: bool, want_osm: bool) -> None:
    """Elevation tiles and OSM waterways for every frame a spec draws: the main
    map and any magnified detail panels (layout computed, nothing written)."""
    from . import osm, terrain
    from .render import build_scene, frame_for
    from .spec import load_spec
    from .theme import get_theme

    for sp in spec_paths:
        spec = load_spec(sp)
        theme = get_theme(spec.theme, spec.theme_overrides)
        frames = [(spec.id, frame_for(spec, theme))]
        if spec.details not in (None, "none", False) and spec.furniture == "full":
            try:
                sc = build_scene(spec, theme)
                frames += [(f"{spec.id} detail {i + 1}", d["scene"].frame) for i, d in enumerate(sc.details)]
            except Exception as ex:  # layout depends on data not fetched yet; the main frame is enough
                print(f"{spec.id}: detail panels not computed ({ex})")
        for name, fr in frames:
            w, s_, e, n = fr.geo_bounds(pad=0)
            denom = fr.scale_denominator()
            if dem:
                if denom > terrain.SMALL_SCALE:
                    print(f"{name}: small scale, uses Natural Earth relief (tycho fetch)")
                else:
                    # Pad: the final frame can grow a little once the key and legend are laid out.
                    print(f"{name}: dem {terrain.fetch_tiles((w - 0.6, s_ - 0.4, e + 0.6, n + 0.4))}")
            if want_osm:
                if denom > osm.LOCAL_SCALE:
                    print(f"{name}: 1:{denom:,.0f} is too small for OSM waterways; skipped")
                else:
                    print(f"{name}: osm {osm.fetch_tiles((w - 0.3, s_ - 0.2, e + 0.3, n + 0.2))}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="tycho", description="Print-quality maps for family history.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fetch", help="download and pin data: base | detail | gazetteer | <layer> | dem SPEC...")
    f.add_argument("layers", nargs="*")
    r = sub.add_parser("render", help="render map specs to PDF/PNG/SVG")
    r.add_argument("specs", nargs="+", type=Path)
    r.add_argument("-o", "--out", type=Path, default=Path("out"))
    r.add_argument("-f", "--formats", default="pdf,png")
    r.add_argument("--dpi", type=int, default=200, help="PNG preview resolution")
    r.add_argument("--strict", action="store_true", help="exit non-zero on any label overlap or overflow")
    sub.add_parser("layers", help="list basemap layers and their custody")
    fg = sub.add_parser("figures", help="chapter maps for a book: DIR with book.mentions.json + chNN.mentions.json")
    fg.add_argument("dir", type=Path)
    fg.add_argument("--width", default="4.52in")
    fg.add_argument("--height", default="3.4in")
    fg.add_argument("--dpi", type=int, default=360)
    fg.add_argument("--overrides", type=Path)
    g = sub.add_parser("geocode", help="locate a genealogy-place-mentions/1 file -> tycho gazetteer")
    g.add_argument("mentions", type=Path)
    g.add_argument("-o", "--out", type=Path, required=True)
    g.add_argument("--overrides", type=Path, help="YAML of reviewed fixes: place string -> lon/lat | geonameid | skip")
    a = ap.parse_args(argv)

    if a.cmd == "fetch":
        if a.layers[:1] in (["osm"], ["local"], ["dem"]):
            _fetch_local(a.layers[1:], dem=a.layers[0] in ("dem", "local"), want_osm=a.layers[0] in ("osm", "local"))
            return 0
        from .data import fetch
        fetch(a.layers or None)
        return 0
    if a.cmd == "layers":
        from .data import LAYERS, read_lock
        lock = read_lock()
        for k, l in LAYERS.items():
            pin = lock.get(l.file, {}).get("sha256", "")[:12] or "not fetched"
            print(f"{k:15s} {l.file:42s} {pin:12s} {l.purpose}")
        return 0

    if a.cmd == "figures":
        from .figures import build_figures
        man = build_figures(a.dir, width=a.width, height=a.height, overrides=a.overrides, dpi=a.dpi)
        bad = [c for c, e in man["chapters"].items() if e.get("checks", {}).get("label_overlaps")]
        print(f"{len(man['chapters'])} chapters -> {a.dir / 'figures.json'}" + (f"; overlaps in {bad}" if bad else ""))
        return 1 if bad else 0
    if a.cmd == "geocode":
        from .geocode import run
        st = run(a.mentions, a.out, a.overrides)
        print(f"{st['resolved_strings']}/{st['place_strings']} place names located; "
              f"{st['mentions_placed']}/{st['mentions']} mentions; {st['places']} map places")
        print(f"  by method: {st['by_method']}")
        print(f"  by precision: {st['by_precision']}")
        return 0

    from .render import render
    from .spec import load_spec
    bad = 0
    for p in a.specs:
        spec = load_spec(p)
        audit = render(spec, a.out, formats=tuple(a.formats.split(",")), dpi=a.dpi)
        c = audit["checks"]
        lost = [d["label"] for d in audit["dropped"] if d["kind"] == "poi-detail"]  # a family place not shown
        status = "ok" if not (c["label_overlaps"] or c["labels_outside_frame"] or lost) else "CHECK"
        bad += status != "ok"
        print(f"{spec.id}: {status}  1:{audit['scale_denominator']:,}  labels={json.dumps(audit['labels'])}  "
              f"dropped={len(audit['dropped'])}  {audit['seconds']}s")
        for k in ("label_overlaps", "labels_outside_frame"):
            if c[k]:
                print(f"  {k}: {c[k]}")
        if lost:
            print(f"  family places missing from detail panels: {lost}")
    return 1 if (a.strict and bad) else 0


if __name__ == "__main__":
    sys.exit(main())
