import json

import pytest

from tycho import data

needs_gazetteer = pytest.mark.skipif(
    not (data.available("gn_US") and data.available("gn_DE") and data.available("ie_townlands")
         and data.available("counties_us")),
    reason="run `tycho fetch base gazetteer` first")


@pytest.fixture(scope="module")
def gz():
    from tycho import geocode
    return geocode.gazetteer()


def test_norm_folds_accents_and_digraphs():
    from tycho.geocode import base_name, norm
    assert norm("Württemberg") == norm("Wuerttemberg")
    assert norm("Weißenfels") == norm("Weissenfels")
    assert base_name("Township of Clay") == "clay"
    assert base_name("Dodge City") == "dodge city"  # "city" is part of the name


@needs_gazetteer
@pytest.mark.parametrize("query,expect,precision", [
    ("Clay Twp., Spencer Co., IN", "Township of Clay", "township"),
    ("Hirsau, OA. Calw, Wuerttemberg", "Hirsau", "settlement"),
    ("Bratslav, Podolia", "Bratslav", "settlement"),
    ("Nemyriv, Bratslav Uyezd, Podolia", "Nemyriv", "settlement"),
    ("Dunganstown, Whitechurch, Co. Wexford", "Dunganstown", "townland"),
    ("Moneygall, Co. Offaly", "Moneygall", "settlement"),
    ("Stanbury, Haworth, Yorks.", "Stanbury", "settlement"),
])
def test_qualified_places(gz, query, expect, precision):
    from tycho.geocode import geocode_one
    r = geocode_one(query, gz)
    assert r.ok, r.reason
    assert r.matched == expect and r.precision == precision


@needs_gazetteer
def test_county_only_is_an_area_not_a_point(gz):
    from tycho.geocode import geocode_one
    r = geocode_one("Spencer Co., IN", gz)
    assert r.precision == "county" and r.area == {"layer": "counties_us", "fips": "US18147"}
    assert r.label == "Spencer Co."


@needs_gazetteer
def test_townland_is_taken_from_the_named_parish(gz):
    """Ireland has several Dunganstowns; the one in Whitechurch parish is meant."""
    from tycho.geocode import geocode_one
    r = geocode_one("Dunganstown, Whitechurch, Co. Wexford", gz)
    assert r.method == "in-named-parish"
    assert abs(r.lat - 52.345) < 0.05 and abs(r.lon + 6.981) < 0.05


def _doc(*rows):
    return {"format": "genealogy-place-mentions/1", "mentions": [
        {"person": p, "name": n, "surname": n.split()[-1], "event": "residence", "year": y, "place": pl,
         "grade": g} for p, n, pl, y, g in rows]}


@needs_gazetteer
def test_family_context_resolves_bare_and_ambiguous_names():
    from tycho.geocode import build
    doc = _doc(
        ("a", "Anna Muster", "Hirsau, OA. Calw, Wuerttemberg", 1600, "documented"),
        ("b", "Hans Beispiel", "Hirsau", 1640, "documented"),
        ("c", "Jacob Probe", "Gechingen, Wuerttemberg", 1610, "probable"),
        ("c", "Jacob Probe", "Calw, Wuerttemberg", 1612, "probable"),
        ("d", "Karl Muster", "Appolonia", 1677, "documented"),  # a given name, not a place
    )
    places, unresolved, stats = build(doc)
    by = {p["name"]: p for p in places}
    assert by["Hirsau"]["mentions"] == 2  # bare "Hirsau" joined the qualified one
    assert by["Hirsau"]["note"].startswith(("Muster", "Beispiel"))
    assert by["Gechingen"]["status"] == "reported"  # probable link -> hollow marker
    assert [u["place"] for u in unresolved] == ["Appolonia"]


@needs_gazetteer
def test_overrides_and_format_check(tmp_path):
    from tycho.geocode import build, load_overrides, run
    ov = tmp_path / "ov.yaml"
    ov.write_text('"The parsonage": {geonameid: 2647278, label: Haworth, note: "reviewed"}\n"Nowhere": {skip: true}\n')
    doc = _doc(("x", "R. Example", "The parsonage", 1820, "documented"), ("y", "Z", "Nowhere", 1700, "documented"))
    places, unresolved, _ = build(doc, load_overrides(ov))
    assert places[0]["name"] == "Haworth" and places[0]["geocode"]["method"] == "override"
    assert unresolved[0]["precision"] == "skipped"
    with pytest.raises(ValueError):
        build({"format": "something-else/1", "mentions": []})
    src = tmp_path / "m.json"
    src.write_text(json.dumps(doc))
    run(src, tmp_path / "g.json", ov)
    gaz = json.loads((tmp_path / "g.json").read_text())
    assert gaz["format"] == "tycho-gazetteer/1" and gaz["status_meaning"]["documented"]


@needs_gazetteer
def test_gazetteer_places_render_with_selection(tmp_path):
    from tycho.geocode import build
    from tycho.render import render
    from tycho.spec import load_spec
    doc = _doc(
        ("a", "Thomas Example", "Spencer Co., IN", 1817, "documented"),
        ("b", "John Sample", "Clay Twp., Spencer Co., IN", 1829, "documented"),
        ("c", "Jacob Specimen", "Rockport, Spencer Co., IN", 1832, "probable"),
    )
    places, unresolved, stats = build(doc)
    (tmp_path / "gaz.json").write_text(json.dumps({"format": "tycho-gazetteer/1", "places": places,
                                                   "status_meaning": {"documented": "Link documented"}}))
    (tmp_path / "m.yaml").write_text(
        "id: sp\ntitle: Spencer County\npage: letter\nplaces_files: [gaz.json]\n"
        "places_select: {bounds: [-87.6, 37.5, -86.4, 38.6]}\nextent: {bounds: [-87.5, 37.7, -86.5, 38.4]}\n")
    spec = load_spec(tmp_path / "m.yaml")
    assert {p.name for p in spec.places} == {"Spencer Co.", "Clay Twp.", "Rockport"}
    audit = render(spec, tmp_path, formats=("pdf",))
    drawn = {p["name"]: p["drawn_as"] for p in audit["places"]}
    assert drawn["Spencer Co."] == "area"
    assert drawn["Clay Twp."] == "approximate point"
    assert drawn["Rockport"] == "point"
    assert audit["checks"]["label_overlaps"] == []
