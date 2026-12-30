# Notes for contributors and coding agents

- Setup: `uv sync`, then `uv run tycho fetch` (and `uv run tycho fetch detail` for GSHHG). Data lives in `data/`
  (gitignored except `sources.lock.json`); never commit archives or `data/cache/`.
- Verify a change: `uv run pytest -q` and `uv run tycho render examples/*.yaml -o out --strict`, then look at
  the PNGs. A clean audit is necessary, not sufficient: overlaps are checked by code, readability is checked by eye.
- Refresh the README gallery after visible changes:
  `uv run tycho render examples/*.yaml -o docs/gallery -f png --dpi 110 && rm docs/gallery/*.audit.json`.
- Print rules live in `src/tycho/theme.py`: no stroke under 0.25 pt, no type under 5.5 pt, status shown by symbol
  form (never colour alone).
- Genealogy honesty: modern towns and boundaries are context and must stay labelled as modern; journeys are
  schematic. Invented detail belongs only in `examples/illustrative.yaml`, which says it is fictional.
- Examples and tests use public history or invented people. Never commit a private family's names or places.
- Fonts resolve through a private fontconfig (`typeset.py`); keep the HarfBuzz/cairo advance test passing when
  adding fonts. Keep each font's licence beside it.
- Genealogy tools reach Tycho only through `genealogy-place-mentions/1` (docs/interchange.md). Do not import a
  genealogy package; change the format by bumping its version on both sides.
- Geocoding must never guess: an unplaceable name goes to `unresolved` with a reason, and a reviewed fix goes in an
  overrides file with its evidence.
- Book figures: `tycho figures DIR` is a directory contract (docs/interchange.md, `tycho-figures/1`). Keep the
  manifest keys stable; flip-genealogy reads `png`, `pdf`, `caption`, `credit_short`, `credit`, `width_in`, `dpi`.
- Rivers and relief for a new local map: `tycho fetch local SPEC` (DEM tiles and OSM waterways, main frame and detail
  panels). Read `checks.terrain` and `checks.waterways` in the audit: a missing tile renders flat, silently on the
  page. Overpass can take 30-60 s a tile.
- A new data source needs its licence in `data.SOURCES`, its credit in `render.credit_text` and a row in `NOTICE.md`.
- Press files: `-f cmyk` needs gs and qpdf; check `checks.press` (TAC <= 300, black type CMY 0). Do not call the
  output PDF/X.
- Lineage maps must never imply a place: unplaced generations go in the caption, arcs take the weakest link grade
  they span.
