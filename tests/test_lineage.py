import json
import shutil

import pytest

from tycho import data
from tycho.lineage import apply, walk
from tycho.spec import Place

PEOPLE = {
    "a": {"name": "Anna Old", "surname": "Old", "sex": "F"},
    "g1": {"name": "Hans Bei", "surname": "Bei", "sex": "M"},
    "g2": {"name": "Jakob Bei", "surname": "Bei", "sex": "M"},
    "g3": {"name": "Karl Bei", "surname": "Bei", "sex": "M"},
    "g4": {"name": "Wil Bei", "surname": "Bei", "sex": "M"},
}
LINKS = [
    {"parent": "g1", "child": "g2", "grade": "documented"},
    {"parent": "a", "child": "g2", "grade": "documented"},
    {"parent": "g2", "child": "g3", "grade": "inferred"},
    {"parent": "g3", "child": "g4", "grade": "documented"},
]


def _place(pid, name, lon, lat, mentions):
    return Place(id=pid, name=name, lon=lon, lat=lat, meta={
        "person_ids": sorted({m[0] for m in mentions}),
        "mention_index": [{"person": p, "surname": "", "year": y, "event": e} for p, y, e in mentions]})


def test_walk_follows_father_and_records_link_grades():
    chain = walk("g4", PEOPLE, LINKS, "father")
    assert [p for p, _ in chain] == ["g4", "g3", "g2", "g1"]
    assert [g for _, g in chain] == [None, "documented", "inferred", "documented"]
    assert [p for p, _ in walk("g2", PEOPLE, LINKS, "mother")] == ["g2", "a"]


def test_apply_numbers_generations_skips_unplaced_and_keeps_weakest_grade():
    places = [_place("hirsau", "Hirsau", 8.7, 48.7, [("g1", 1700, "birth"), ("g2", 1730, "birth")]),
              _place("milwaukee", "Milwaukee", -87.906, 43.039, [("g4", 1850, "residence")]),
              _place("elsewhere", "Elsewhere", 0, 0, [("zz", 1800, "birth")])]
    kept, journeys, rows = apply({"from": "g4", "follow": "father", "others": "none"}, places,
                                 {"people": PEOPLE, "links": LINKS})
    assert {p.id for p in kept} == {"hirsau", "milwaukee"}
    gr = next(p for p in kept if p.id == "hirsau")
    assert gr.note == "1. Hans Bei, b. 1700; 2. Jakob Bei, b. 1730"
    # Karl (generation 3) has no place: the move Hirsau -> Milwaukee crosses his inferred link,
    # so it must not be drawn as documented.
    assert [(j.src, j.dst, j.status) for j in journeys] == [("hirsau", "milwaukee", "reported")]
    assert [r["place"] for r in rows] == ["Hirsau", "Hirsau", None, "Milwaukee"]


def test_apply_refuses_people_not_exported():
    with pytest.raises(ValueError, match="living people are never exported"):
        apply({"from": "someone-living"}, [], {"people": PEOPLE, "links": LINKS})


needs_base = pytest.mark.skipif(not data.available("land"), reason="run `tycho fetch` first")


@needs_base
def test_detail_panel_for_crowded_places(tmp_path):
    from tycho.render import render
    from tycho.spec import load_spec
    (tmp_path / "m.yaml").write_text(
        "id: d\npage: letter\norientation: landscape\nterrain: off\n"
        "places:\n"
        "  - {id: hirsau, name: Hirsau, lon: 8.736, lat: 48.735, note: '2. Jakob Bei'}\n"
        "  - {id: calw, name: Calw, lon: 8.740, lat: 48.714, note: '1. Hans Bei'}\n"
        "  - {id: milwaukee, name: Milwaukee, lon: -87.906, lat: 43.039}\n"
        "journeys:\n  - {from: calw, to: hirsau, status: documented}\n"
        "  - {from: hirsau, to: milwaukee, status: reported}\n"
        "extent: {places: all, pad: 0.15}\n")
    audit = render(load_spec(tmp_path / "m.yaml"), tmp_path, formats=("pdf",))
    det = audit["checks"]["details"]
    assert len(det) == 1 and set(det[0]["places"]) == {"Hirsau", "Calw"}
    assert det[0]["scale_denominator"] < audit["scale_denominator"] / 20
    assert audit["checks"]["label_overlaps"] == []


@needs_base
@pytest.mark.skipif(not (shutil.which("gs") and shutil.which("qpdf") and shutil.which("fix-qdf")),
                    reason="needs ghostscript and qpdf")
def test_cmyk_press_pdf_puts_type_on_black_only(tmp_path):
    from tycho.render import render
    from tycho.spec import load_spec
    (tmp_path / "m.yaml").write_text(
        "id: p\ntitle: Press test\npage: letter\nterrain: off\n"
        "places:\n  - {id: a, name: Penzance, lon: -5.537, lat: 50.119}\n"
        "extent: {bounds: [-5.9, 49.9, -4.8, 50.5]}\n")
    audit = render(load_spec(tmp_path / "m.yaml"), tmp_path, formats=("pdf", "cmyk"))
    press = audit["checks"]["press"]
    assert (tmp_path / "p.cmyk.pdf").is_file()
    assert press["theme_colours_mapped"].get("ink", 0) > 0 and press["theme_colours_mapped"].get("paper", 0) > 0
    assert press["black_type_cmy_p95"] < 1.0  # heavy black is K only
    assert press["tac_ok"], press
    assert press["unprinted_fraction"] > 0.05  # the margins are paper, not a cream tint
    json.dumps(audit)


def test_osm_tile_ids():
    from tycho import osm
    assert osm.tile_id(48, 9) == "N48E009" and osm.tile_id(-1, -75) == "S01W075"
    assert osm.tiles_for((8.85, 48.6, 9.7, 49.05)) == [(48, 8), (48, 9), (49, 8), (49, 9)]


def test_new_osm_download_is_pinned_again_but_an_altered_file_is_refused(tmp_path, monkeypatch):
    """OpenStreetMap changes daily, so a pin from someone else's download must not block a new one."""
    from tycho import osm
    monkeypatch.setattr(data, "DATA_DIR", tmp_path)
    monkeypatch.setattr(data, "LOCK", tmp_path / "sources.lock.json")
    monkeypatch.setattr(osm, "OSM_DIR", tmp_path / "osm")
    monkeypatch.setattr(osm, "_query", lambda la, lo: {"elements": []})
    monkeypatch.setattr(osm.time, "sleep", lambda s: None)
    data.LOCK.write_text(json.dumps({"osm/N50W006.json": {"url": osm.OVERPASS, "sha256": "0" * 64, "source": "osm"}}))
    bounds = (-5.9, 50.1, -5.1, 50.9)
    assert osm.fetch_tiles(bounds, log=lambda *_: None) == {"fetched": 1}
    assert data.read_lock()["osm/N50W006.json"]["sha256"] != "0" * 64
    osm.tile_path(50, -6).write_text("{}")
    with pytest.raises(RuntimeError, match="does not match its pin"):
        osm.fetch_tiles(bounds, log=lambda *_: None)


def test_highlight_where_picks_one_of_several_same_named_areas():
    from tycho.render import _highlighted
    indiana, kentucky = {"name": "Spencer", "fips": "US18147"}, {"name": "Spencer", "fips": "US21215"}
    h = {"layer": "counties_us", "where": {"fips": "US18147"}}
    assert _highlighted(indiana, h) and not _highlighted(kentucky, h)
    assert _highlighted(kentucky, {"layer": "counties_us", "name": "spencer"})
