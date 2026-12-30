# Tycho

Tycho makes print-quality maps for family history. You describe a map in a
short YAML file. Tycho renders it to a vector PDF, with PNG and SVG if you want
them.

A family-history map has one job: show a few places clearly, with enough
geography around them to see why they mattered. Tycho draws the family's places
in one style and the modern background in another, quieter one.

![The Brontës in the West Riding of Yorkshire](docs/gallery/bronte.png)

| | |
|---|---|
| ![Abraham Lincoln's homes](docs/gallery/lincoln.png) | ![Four Atlantic crossings](docs/gallery/atlantic.png) |
| ![Six generations of Bachs, on a 6x9 page](docs/gallery/bach.png) | ![A fictional family in Cornwall](docs/gallery/illustrative.png) |

The examples are public history, except the Cornish family, which is invented.

## Quick start

You need:

- [uv](https://docs.astral.sh/uv/) and Python 3.13 or later (uv can install Python);
- the cairo library with its headers, and a C compiler. On Debian or Ubuntu:
  `sudo apt install libcairo2-dev pkg-config build-essential`;
- `gs` and `qpdf`, only for CMYK output.

Tycho has been tested on Linux only. Run it from a clone: it reads its fonts and
data from the repository folder.

```bash
git clone https://github.com/lavallee/tycho
cd tycho
uv sync
uv run tycho fetch                               # base map data, about 77 MB
uv run tycho render examples/bronte.yaml -o out
```

This writes `out/bronte.pdf`, `out/bronte.png` and `out/bronte.audit.json`.

The other downloads are optional. They add detail:

```bash
uv run tycho fetch detail                        # full-resolution coastlines, about 150 MB
uv run tycho fetch local examples/bronte.yaml    # hills and rivers for one map
uv run tycho fetch gazetteer                     # place names for `tycho geocode`, about 115 MB
```

`fetch local` takes any number of specs. Hills for all the examples come to
about 370 MB. Rivers come from a shared public server and can take a minute per
tile; run the command again if a tile fails. Rendering itself never uses the
network. If data is missing, the map is drawn without it and the audit file says
what to fetch.

The gallery images were made with `detail` and `local` data.

To render every example and fail on any label problem:

```bash
uv run tycho render examples/*.yaml -o out --strict
```

`--strict` exits with an error if labels overlap, a label leaves the frame, or a
detail panel cannot name one of its places.

## A map file

```yaml
id: bronte
title: The Brontës in the West Riding
subtitle: Hartshead, Thornton and Haworth, 1811–1861
caption: >-
  Patrick Brontë’s parishes and his daughters’ school at Mirfield.
page: letter                  # letter legal tabloid a4 a3 book-6x9 book-8x10 square-8
orientation: landscape        # or give any size: page: {width: 468pt, height: 330pt}
places:
  - {id: haworth, name: Haworth, lon: -1.948, lat: 53.829, note: "parsonage, 1820–1861"}
  - {id: thornton, name: Thornton, lon: -1.852, lat: 53.790, note: "four children b. 1816–1820"}
  - {id: mirfield, name: Mirfield, lon: -1.696, lat: 53.673, role: secondary}
extent: {places: all, pad: 0.45}             # or {bounds: [west, south, east, north]}
focus: {places: all, pad_pt: 34}             # fades everything outside this area
projection: laea                             # auto | laea | lcc | ortho | any PROJ string
```

| Place field | Meaning |
|---|---|
| `status` | `documented` (filled), `reported` (hollow), `candidate` (dashed). The shape carries the meaning, so it survives greyscale printing. |
| `role` | `focus` (large, bold) or `secondary` (smaller). |
| `note` | A line in italics under the name: dates, events. |
| `symbol` | `circle` `square` `diamond` `triangle` `star` `cross`. |
| `placement` | `auto`, a compass hint (`NE`, `SW`…), `key` (numbered, listed under the map), or `none`. |
| `precision`, `evidence` | Copied to the audit file. `parish`, `township`, `county` and `parent` also get a pale "approximate" halo. |

Several maps can share one file of places. List it in `places_files`, pick from
it with `use_places`, and adjust single places with `place_overrides`.
`examples/lincoln.yaml` and `examples/book-468.yaml` do this.

Other keys:

- `journeys`: schematic arrows between places, styled by status.
- `highlight`: tint an area. Name a state or country (`{layer: states, name: Ohio}`),
  match a US county by code (`{layer: counties_us, where: {fips: US18147}}`), or
  give your own GeoJSON file (`{layer: my-county.geojson, name: ...}`).
- `inset`: a small locator map. `auto`, `none`, or `{corner, width, zoom_out}`.
- `details`: magnified panels for crowded places. See below.
- `labels: key`: number every place.
- `graticule`, `context` (`{places, rivers, marine, admin, regions, density}`),
  `terrain`, `detail` (`auto|on|off`), `credit`.
- `theme`: `heirloom` (warm) or `archive` (near-monochrome), with `theme_overrides`.

## Maps for a book

Set `page` to the exact size you need and use `furniture: figure`. That layout
is the map and one thin band with the legend and scale. It has no title, caption
or credit, because the book supplies those.

```yaml
id: book-468
page: {width: 468pt, height: 330pt}
furniture: figure
places_files: [data/lincoln-places.json]
extent: {places: all, pad: 0.16}
theme_overrides: {paper: "#ffffff"}
```

```bash
uv run tycho render examples/book-468.yaml -o out -f pdf
```

![A map 468 pt wide, for a book page](docs/gallery/book-468.png)

The result is a one-page vector PDF, 468 pt (6.5 in) wide.
[Aldus](https://github.com/lavallee/aldus), a typesetter for family-history
books, places one-page vector PDFs as maps at 468 pt or 225 pt wide. Make the map
at the width it will be printed, so that the type keeps its size. At 225 pt there
is room for only a few places.

The credit still has to appear somewhere in the book. Copy it from `credit` in
the map's `.audit.json`. See [NOTICE.md](NOTICE.md).

`tycho figures DIR` makes one such map per chapter from files written by a
genealogy tool. The default size is 4.52 × 3.4 in; change it with `--width` and
`--height`. It writes a PDF, a 360 dpi PNG and a `figures.json` with captions and
credits. The format is in [docs/interchange.md](docs/interchange.md).

## From genealogy records

You can give Tycho place names instead of coordinates. It reads a small JSON file
that lists who, what event, what year, and the place as the record names it. It
finds the places offline.

```bash
uv run tycho fetch base gazetteer
uv run tycho geocode examples/data/bach.mentions.json \
    --overrides examples/data/bach.overrides.yaml -o out/bach.gazetteer.json
```

A map file then uses the result through `places_files`, and can filter it with
`places_select`. [flip-genealogy](https://github.com/lavallee/flip-genealogy)
writes the input file with `flipgen export place-mentions`; any tool can. The
format is in [docs/interchange.md](docs/interchange.md).

Tycho reads a place from right to left: country, state, county, parish, then the
village. When a name is ambiguous it prefers the one nearest the family's other
places. It records how it placed each name and how sure it is. Names it cannot
place are listed, not guessed. You can settle those in an overrides file, as the
example does for Köthen.

Coverage is full for the United States, Canada, Ireland, Great Britain, Germany,
Ukraine, France and the Netherlands. Elsewhere it knows towns of 500 people or
more.

## Lines of descent

A map can follow one line of a family:

```yaml
places_files: [data/bach.gazetteer.json]
lineage: {from: carl-philipp-emanuel-bach, follow: father}   # father | mother | surname
```

Tycho places each person at their birth or baptism place, or else at their
earliest recorded place. It numbers the generations from the eldest and joins them
with arcs. An arc is dashed if any link under it is only probable. The caption
names any generation with no known place. See `examples/bach.yaml`.

## Detail panels

When places crowd together, Tycho adds up to two magnified panels in free corners
of the map. `examples/atlantic.yaml` shows one. `details: none` turns them off.
`details: [{places: [a, b], corner: SE}]` chooses them yourself.

## Hills and rivers

Small-scale maps use Natural Earth's shaded relief. Maps finer than about
1:4,000,000 use Copernicus elevation data. Relief is the one
part of the PDF that is an image; lines and type are vector. Turn it off with
`terrain: off`, or soften it with `terrain: {strength: 0.6}`.

Maps finer than about 1:1,500,000 can use named rivers from OpenStreetMap.
`tycho fetch local` gets both kinds of data for a map and its panels.
`tycho fetch dem` and `tycho fetch osm` get one kind.

## CMYK

`-f cmyk` also writes `<id>.cmyk.pdf`. Text is black ink only, and the paper
colour becomes no ink. The audit reports the total ink. This is a CMYK file, not a
validated PDF/X, so ask your printer what they need.

## The audit file

Every render writes `<id>.audit.json`. It holds an independent check for
overlapping or clipped labels, the smallest type size, the projection and scale,
each place's position and evidence, anything left off, the full credit line, and
the URL, hash and licence of each base-map file used.

A clean audit does not prove a good map. Look at it too.

## Data and licences

`tycho fetch` downloads each file once into `data/` and checks its SHA-256
against `data/sources.lock.json`. GeoNames, Townlands.ie and OpenStreetMap change
over time, so a new download from them is recorded with its new hash instead of
refused. That changes the lock file in your clone, which is expected. Files from
Natural Earth, GSHHG and Copernicus must match.

| Source | Licence | Used for |
|---|---|---|
| [Natural Earth](https://www.naturalearthdata.com/) | public domain | coast, water, boundaries, names, US counties, small-scale relief |
| [GSHHG 2.3.7](https://www.soest.hawaii.edu/pwessel/gshhg/) | LGPL 3.0 or later | detailed coastlines, lakes, rivers, borders |
| [GeoNames](https://www.geonames.org/) | CC BY 4.0 | present-day towns; geocoding |
| [Townlands.ie](https://www.townlands.ie/) | ODbL, © OpenStreetMap contributors | Irish townlands, parishes and counties |
| [OpenStreetMap](https://www.openstreetmap.org/copyright) | ODbL, © OpenStreetMap contributors | local rivers and canals |
| [Copernicus DEM GLO-90](https://spacedata.copernicus.eu/collections/copernicus-digital-elevation-model) | Copernicus DEM licence, free with a set notice | relief on regional and local maps |

Full-page maps print the credits their sources ask for. If you publish a map
without that line, add the credits yourself. [NOTICE.md](NOTICE.md) says what each
source needs. The fonts are Source Serif 4 and Source Sans 3, under the SIL Open
Font License, kept in `fonts/` with their licences.

## Limits

- Town names and borders are modern, and labelled so. For historical borders,
  supply your own GeoJSON.
- Places known only by county are drawn as areas in the US and Ireland. Elsewhere
  they are points.
- The geocoder knows the two-letter code of every US state, but the full name of
  only some. Write `TX`, not `Texas`.
- There is no GEDCOM reader.
- A lineage map follows one parent per generation. It does not draw a full
  ancestor fan.

## Development

```bash
uv run pytest -q
```

Tests that need map data are skipped until you run `tycho fetch` and
`tycho fetch gazetteer`. The GitHub workflow runs only when started by hand, and
runs only the tests that need no data. Notes for contributors are in
[AGENTS.md](AGENTS.md).

## Licence

MIT. See [LICENSE](LICENSE). Fonts and map data have their own terms, listed in
[NOTICE.md](NOTICE.md).
