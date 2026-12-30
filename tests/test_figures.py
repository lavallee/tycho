import json
import shutil
import subprocess

import pytest

from tycho import data

needs_gazetteer = pytest.mark.skipif(
    not (data.available("gn_IE") and data.available("ie_townlands") and data.available("ie_counties")),
    reason="run `tycho fetch base gazetteer` first")


def _mentions(rows, chapter=None):
    doc = {"format": "genealogy-place-mentions/1", "mentions": [
        {"person": p, "name": n, "surname": n.split()[-1], "event": "residence", "year": y, "place": pl,
         "grade": "documented"} for p, n, pl, y in rows]}
    if chapter:
        doc["chapter"] = chapter
    return doc


@needs_gazetteer
def test_figures_directory_contract(tmp_path):
    """A producer writes book + chapter mention files; tycho answers with
    figures.json, one PDF/PNG per chapter, and a caption naming what was left off."""
    from tycho.figures import build_figures
    ch1 = [("a", "Patrick Example", "Dunganstown, Whitechurch, Co. Wexford", 1823), ("b", "Bridget Sample", "New Ross, Co. Wexford", 1849),
           ("c", "Ann Specimen", "Co. Wexford", 1851)]
    ch2 = [("d", "Mary Example", "Moneygall, Co. Offaly", 1830), ("e", "Mary Sample", "Hodgenville, KY", 1883)]
    (tmp_path / "book.mentions.json").write_text(json.dumps(_mentions(ch1 + ch2)))
    (tmp_path / "ch01.mentions.json").write_text(json.dumps(_mentions(ch1, {"number": 1})))
    (tmp_path / "ch02.mentions.json").write_text(json.dumps(_mentions(ch2, {"number": 2})))
    man = build_figures(tmp_path, dpi=100, log=lambda *_: None)
    assert man["format"] == "tycho-figures/1"
    c1, c2 = man["chapters"]["ch01"], man["chapters"]["ch02"]
    assert (tmp_path / c1["pdf"]).is_file() and (tmp_path / c1["png"]).is_file()
    assert set(c1["places"]) == {"Dunganstown", "New Ross", "Co. Wexford"}
    assert c1["checks"]["label_overlaps"] == []
    # Offaly and Kentucky cannot share a chapter figure: the smaller group is named, not drawn.
    assert [e["name"] for e in c2["elsewhere"]] and "Not shown" in c2["caption"]
    assert c1["credit_short"].startswith("Map data:") and "OpenStreetMap" in c1["credit_short"]
    if shutil.which("pdfinfo"):
        info = subprocess.run(["pdfinfo", str(tmp_path / c1["pdf"])], capture_output=True, text=True).stdout
        assert "325.44 x 244.8 pts" in info  # 4.52 x 3.4 in


@needs_gazetteer
def test_irish_county_only_place_is_drawn_as_the_county(tmp_path):
    from tycho.geocode import build
    from tycho.render import render
    from tycho.spec import load_spec
    places, _, _ = build(_mentions([("a", "Ann Specimen", "Co. Wexford", 1838)]))
    assert places[0]["area"] == {"layer": "ie_counties", "name": "Wexford"}
    (tmp_path / "g.json").write_text(json.dumps({"format": "tycho-gazetteer/1", "places": places}))
    (tmp_path / "m.yaml").write_text("id: wx\npage: {width: 4in, height: 3in}\nfurniture: figure\n"
                                     "places_files: [g.json]\nextent: {bounds: [-7.3, 52.0, -6.0, 52.9]}\n"
                                     "terrain: off\n")
    audit = render(load_spec(tmp_path / "m.yaml"), tmp_path, formats=("pdf",))
    assert audit["places"][0]["drawn_as"] == "area"


def test_terrain_tile_names_and_plan_without_data(tmp_path, monkeypatch):
    from tycho import terrain
    assert terrain.tile_name(53, -8) == "Copernicus_DSM_COG_30_N53_00_W008_00_DEM"
    assert terrain.tile_name(-1, 6) == "Copernicus_DSM_COG_30_S01_00_E006_00_DEM"
    assert terrain.tiles_for((-8.5, 53.2, -7.1, 53.9)) == [(53, -9), (53, -8)]
    monkeypatch.setattr(terrain, "COP_DIR", tmp_path)
    monkeypatch.setattr(terrain, "ABSENT", tmp_path / "absent.json")

    class F:  # a frame at local scale
        def scale_denominator(self):
            return 250_000
    plan = terrain.plan(F(), (-8.5, 53.2, -7.1, 53.9))
    assert not plan["ready"] and len(plan["missing"]) == 2 and "tycho fetch dem" in plan["hint"]
