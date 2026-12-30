# Interchange: `genealogy-place-mentions/1`

Tycho and genealogy tools meet at one small JSON file. Neither side imports the
other. A genealogy tool says *where its records place people*; Tycho decides
*where those places are* and *how to draw them*.

```
flipgen export place-mentions  ──►  mentions.json  ──►  tycho geocode  ──►  gazetteer.json  ──►  tycho render
(or any tool that writes the format)                   (offline, pinned data)     (reviewable)        (spec selects places)
```

flip-genealogy documents the same contract in its `docs/place-mentions.md`.
A change to the format bumps the version suffix; Tycho rejects formats it does
not know.

## The mentions file

```json
{
  "format": "genealogy-place-mentions/1",
  "title": "The Bach family",
  "proband": "carl-philipp-emanuel-bach",
  "privacy": {"living_included": false, "people_excluded": 3},
  "grades": {"documented": "…", "probable": "…"},
  "note": "Grades describe the person's place in the tree, not proof of each event's place.",
  "mentions": [
    {
      "person": "johann-ambrosius-bach",
      "name": "Johann Ambrosius Bach",
      "surname": "Bach",
      "side": "paternal",
      "generation": 4,
      "grade": "documented",
      "event": "birth",
      "date": "1645",
      "year": 1645,
      "place": "Erfurt, Germany",
      "raw": "b. 1645, Erfurt",
      "evidence": ["erfurt-baptisms"],
      "from": "bio"
    }
  ]
}
```

| Field | Required | Meaning |
|---|---|---|
| `format` | yes | `genealogy-place-mentions/1` |
| `mentions[].person` | yes | Stable person id. |
| `mentions[].place` | yes | The place as the record names it, most specific part first. Never geocoded by the producer. |
| `mentions[].event` | yes | `birth`, `baptism`, `marriage`, `death`, `burial`, `residence`, `immigration` or `other`. |
| `mentions[].name`, `surname` | recommended | Used for the place's sub-label (surnames and years). |
| `mentions[].year`, `date` | recommended | Year as an integer; `date` as written. |
| `mentions[].grade` | recommended | `documented`, `probable`, `inferred`, `compiled-only` or `candidate`. Tycho maps these to its three marker forms. |
| `side`, `generation`, `evidence`, `raw` | optional | Carried into the gazetteer for selection and audit. |
| `lon`, `lat` | optional | Reserved: a producer that already knows coordinates may give them. |

Producers must leave living and private people out unless the user asks
otherwise, and record that in `privacy`.

### Optional: `people` and `links`

A producer may add who descends from whom, so a consumer can draw a line of
descent:

```json
"people": {"johann-ambrosius-bach": {"name": "Johann Ambrosius Bach", "surname": "Bach", "sex": "M", "generation": 4}},
"links": [{"parent": "johann-ambrosius-bach", "child": "johann-sebastian-bach", "grade": "documented"}]
```

`links[].grade` is the grade of that parent-child link. Any link touching an
excluded (living or private) person must be left out, and such people must not
appear in `people`. Consumers that do not draw lineages ignore both blocks.
Tycho copies them into the gazetteer (`lineage`) for `lineage:` specs.

## What Tycho does with it

`tycho geocode mentions.json -o gazetteer.json --overrides overrides.yaml`
locates each distinct place string against pinned, offline data:

- GeoNames national dumps (US, CA, IE, GB, DE, UA, FR, NL; `tycho fetch gazetteer`)
  and cities500 elsewhere;
- Townlands.ie (OpenStreetMap, ODbL) for Irish townlands and civil parishes;
- Natural Earth US counties, so a record that names only a county is drawn
  as that county's area rather than a guessed point.

Strings are read right to left: country, state, historic region
(Württemberg, Podolia, Plymouth Colony, Russia), county, district seat
(`OA. Calw`, `Bratslav Uyezd`), then parent locality and locality.
Where a name stays ambiguous, the candidate with the most of the family's other
places within 50 km wins, and the result says so. A string with no context at
all is resolved only within the countries of the same person's other places,
and rejected if the only match is far from them.

Every gazetteer place records its `precision` (`settlement`, `townland`,
`township`, `parish`, `parent`, `county`, `island`), `method`, `confidence`
and notes. Names that cannot be located are listed under `unresolved` with the
reason. Reviewed fixes go in an overrides file:

```yaml
"Köthen, Germany":
  geonameid: 2885237
  note: "Köthen in Anhalt, where Bach was court Kapellmeister from 1717."
"At sea":
  skip: true
  reason: "not a place on land; left off the maps"
```

A map spec then selects from the gazetteer:

```yaml
places_files: [out/gazetteer.json]
places_select:
  bounds: [10.0, 50.6, 12.6, 51.9]          # or countries, sides, surnames
  precision: [settlement, townland, parish, township, parent]
  min_mentions: 1
  focus_min_mentions: 3                         # others drawn as secondary
  label_min_mentions: 1                         # others drawn unlabelled
```

The legend uses the gazetteer's wording for the three marker forms, so a map
says "the person's link in the tree is documented" rather than claiming each
place is proven. Places at parish, township or county precision carry a pale
halo; county-only places are tinted areas.

## Book figures: `tycho-figures/1`

For books there is a second, directory-shaped contract. The producer writes
`book.mentions.json` (every mention in the book) and `chNN.mentions.json` (one
per chapter, same format, optionally with `"chapter": {"number", "title"}`),
then runs `tycho figures DIR`. Tycho writes, in the same directory:

```json
{
  "format": "tycho-figures/1",
  "gazetteer": "gazetteer.json",
  "chapters": {
    "ch03": {
      "pdf": "ch03.pdf", "png": "ch03.png", "dpi": 360, "width_in": 4.52, "height_in": 3.4,
      "places": ["Haworth", "Thornton", "Hartshead", "Birstall"],
      "elsewhere": [{"name": "Penzance", "mentions": 2}],
      "unlocated": ["England"],
      "scale": "1:250,000",
      "caption": "Places named in this chapter's records: … Not shown (too far for this map): Penzance.",
      "credit_short": "Map data: GSHHG, Natural Earth, GeoNames, … Modern towns and boundaries, for orientation.",
      "credit": "Base map: … (full attribution, once per book)",
      "checks": {"label_overlaps": [], "labels_outside_frame": []}
    }
  }
}
```

The whole book is geocoded once, so a chapter's ambiguous names are settled by
the family's places in other chapters. A chapter whose places fall in two
regions (Yorkshire and Cornwall) gets the larger group drawn and the rest named
in `elsewhere`. A consumer must treat a missing or failed `figures.json` as "no
external maps" and carry on.
