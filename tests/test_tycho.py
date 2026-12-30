import math
import json
import shutil
import subprocess
from pathlib import Path

import cairo
import pytest
from shapely.geometry import box

from tycho import data, labels as lb, typeset as ts
from tycho.geo import fit_frame, make_crs, nice_number
from tycho.spec import Place, load_spec

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples"
needs_data = pytest.mark.skipif(not data.available("land"), reason="run `tycho fetch` first")


def test_harfbuzz_and_cairo_resolve_the_same_font_files():
    """Glyph IDs from HarfBuzz are drawn by cairo; a font mix-up would show as
    different unkerned advances."""
    surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, 4, 4)
    ctx = cairo.Context(surf)
    opts = cairo.FontOptions()
    opts.set_hint_metrics(cairo.HINT_METRICS_OFF)
    ctx.set_font_options(opts)
    for key in ts.FONTS:
        run = ts.shape("Köthen Haworth AVAWAY 1784", key, 10, features={"kern": False})
        ts._set_font(ctx, run)
        cairo_adv = sum(ctx.glyph_extents([cairo.Glyph(g, 0, 0)]).x_advance for g, *_ in run.glyphs)
        assert cairo_adv == pytest.approx(sum(a for *_, a in run.glyphs), abs=0.01), key


def test_kerning_and_tracking():
    plain = ts.shape("AVAWAY", "label", 10, features={"kern": False})
    kerned = ts.shape("AVAWAY", "label", 10)
    tracked = ts.shape("AVAWAY", "label", 10, tracking=100)
    assert kerned.width < plain.width
    assert tracked.width == pytest.approx(kerned.width + 5 * 1.0, abs=0.01)  # 5 gaps x 0.1 em


def test_wrap_respects_width():
    lines = ts.wrap("one two three four five six seven eight nine ten", "text", 9, 60)
    assert len(lines) > 1 and all(r.width <= 60 for r in lines[:-1])


def test_nice_number():
    assert [nice_number(x) for x in (7, 23, 140, 0.3)] == [5, 20, 100, 0.25]


def test_fit_frame_fills_page_rect_and_keeps_region():
    crs = make_crs("laea", -65, 44, -59, 48)
    fr = fit_frame(crs, [(-65, 44), (-59, 48)], 36, 36, 600, 300)
    x, y = fr.ll_to_page(-62, 46)
    assert 36 < float(x) < 636 and 36 < float(y) < 336
    assert (fr.ext[2] - fr.ext[0]) / (fr.ext[3] - fr.ext[1]) == pytest.approx(2.0)


def test_point_label_avoids_obstacles():
    idx = lb.Index((0, 0, 200, 200))
    run = ts.shape("Haworth", "label-bold", 9)
    # Block the preferred upper-right slot.
    idx.add_rect((100, 70, 160, 100), "label", "other")
    p = lb.place_point(idx, "a", "poi", (100, 100), 3, lb.TextBlock([run]))
    assert p is not None
    assert not box(*p.box).intersects(box(100, 70, 160, 100))


def test_point_label_uses_leader_when_crowded():
    idx = lb.Index((0, 0, 300, 300))
    # A non-label obstacle (say an inset) fills the near ring; a leader may cross it.
    idx.add_rect((90, 120, 210, 180), "inset", "x")
    run = ts.shape("Port Isaac Mill", "label-bold", 9)
    p = lb.place_point(idx, "a", "poi", (150, 150), 3, lb.TextBlock([run]), leader=True)
    assert p is not None and p.leader is not None


def test_place_validation():
    with pytest.raises(ValueError):
        Place(id="x", name="X", lon=0, lat=0, status="rumoured")
    with pytest.raises(ValueError):
        Place(id="x", name="X", lon=200, lat=0)


def test_spec_reads_shared_place_files_and_overrides():
    spec = load_spec(EXAMPLES / "book-468.yaml")
    assert [p.id for p in spec.places] == ["hodgenville", "lincolncity", "decatur", "newsalem", "springfield",
                                             "elizabethtown", "vandalia"]
    assert spec.place("springfield").placement == "S"
    assert spec.place("hodgenville").precision == "settlement"  # carried to the audit, not drawn
    assert spec.page_size == (468, 330)
    assert load_spec(EXAMPLES / "lincoln.yaml").page_size == (792, 612)


@needs_data
def test_colocated_places_share_one_label(tmp_path):
    """A place geocoded onto another's point (a cemetery shown at its town) is named on that label."""
    import dataclasses
    spec = load_spec(EXAMPLES / "illustrative.yaml")
    zen = spec.place("zen")
    spec = dataclasses.replace(spec, places=spec.places + [
        Place(id="cem", name="Old Cemetery", lon=zen.lon, lat=zen.lat, role="secondary", precision="parent")])
    from tycho.render import render
    audit = render(spec, tmp_path, formats=("png",), dpi=72)
    assert audit["labels"]["shared"] == 1
    assert not [d for d in audit["dropped"] if d["label"] == "Old Cemetery"]


@needs_data
@pytest.mark.parametrize("name", ["illustrative", "bronte", "atlantic", "lincoln", "bach", "book-468"])
def test_render_is_clean(tmp_path, name):
    spec = load_spec(EXAMPLES / f"{name}.yaml")
    from tycho.render import render
    audit = render(spec, tmp_path, formats=("pdf", "png"), dpi=72)
    c = audit["checks"]
    assert c["label_overlaps"] == []
    assert c["labels_outside_frame"] == []
    assert c["min_label_pt"] >= 5.5
    in_panels = sum(len(d["places"]) for d in c["details"])
    assert not [d for d in audit["dropped"] if d["kind"] == "poi-detail"], "a family place is missing from its panel"
    assert (audit["labels"]["family_places"] + audit["labels"]["keyed"] + audit["labels"]["shared"] + in_panels
            == len(spec.places))
    assert all(d["sha256"] for d in audit["data"]), "every basemap layer used must be pinned"
    pdf = Path(audit["files"]["pdf"])
    assert pdf.stat().st_size > 10_000
    saved = json.loads((tmp_path / f"{name}.audit.json").read_text())
    assert saved["id"] == name
    if shutil.which("pdffonts"):
        out = subprocess.run(["pdffonts", str(pdf)], capture_output=True, text=True).stdout
        rows = [l for l in out.splitlines()[2:] if l.strip()]
        assert rows and all(" yes yes " in l for l in rows), "all fonts embedded and subset"
    if shutil.which("pdftotext"):
        text = subprocess.run(["pdftotext", str(pdf), "-"], capture_output=True, text=True).stdout
        assert spec.places[0].name.split()[0] in text, "place names stay searchable text"


@needs_data
def test_highlight_from_user_geojson_and_archive_theme(tmp_path):
    """Bring-your-own historical boundary, drawn in the monochrome theme."""
    gj = tmp_path / "hundred.geojson"
    ring = [[-5.7, 50.1], [-5.4, 50.1], [-5.4, 50.22], [-5.7, 50.22], [-5.7, 50.1]]
    gj.write_text(json.dumps({"type": "FeatureCollection", "features": [
        {"type": "Feature", "properties": {"name": "Old hundred (fictional)"},
         "geometry": {"type": "Polygon", "coordinates": [ring]}}]}))
    spec = load_spec(EXAMPLES / "illustrative.yaml")
    spec.base_dir = tmp_path
    spec.highlight = [{"layer": gj.name, "name": "Old hundred (fictional)"}]
    spec.theme = "archive"
    from tycho.render import build_scene, render
    from tycho.theme import get_theme
    sc = build_scene(spec, get_theme("archive"))
    assert len(sc.highlights) == 1 and sc.highlights[0][1] == "Old hundred (fictional)"
    audit = render(spec, tmp_path, formats=("pdf",))
    assert audit["checks"]["label_overlaps"] == []


def test_orthographic_frame_pins_far_side_to_the_limb():
    """Land beyond the horizon of a globe inset must not reach shapely as inf."""
    from shapely.geometry import Polygon
    from tycho.geo import Frame
    crs = make_crs("ortho", -77, 40, -77, 40)
    half = 5.5e6
    fr = Frame(crs, 0, 0, 200, 200, (-half, -half, half, half))
    far = Polygon([(60, 10), (120, 10), (120, 60), (60, 60)])  # Asia, mostly behind a globe centred on North America
    across = Polygon([(-20, 30), (60, 30), (60, 60), (-20, 60)])  # Europe running over the horizon
    for g in (far, across):
        out = fr.to_page(g, clip=False)
        assert out is None or (out.is_valid and all(map(math.isfinite, out.bounds)))
