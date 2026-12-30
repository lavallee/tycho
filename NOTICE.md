# Third-party fonts and data

Tycho's own code is under the MIT licence (`LICENSE`). The items below have
their own terms. Every map Tycho draws at full layout prints a credit line that
names the sources it used. In the `figure` layout the map carries no credit:
copy `credit` or `credit_short` from the map's `.audit.json` (or `figures.json`)
into your caption or map-sources note.

## In this repository

| Item | Licence |
|---|---|
| Source Serif 4 (`fonts/SourceSerif4*.ttf`), © 2014–2023 Adobe | SIL Open Font License 1.1, `fonts/OFL-SourceSerif4.md` |
| Source Sans 3 (`fonts/SourceSans3*.ttf`), © 2010–2024 Adobe | SIL Open Font License 1.1, `fonts/OFL-SourceSans3.md` |
| Coordinates in `examples/` (including `examples/data/bach.gazetteer.json`), from GeoNames | CC BY 4.0 |
| Map images in `docs/gallery/`, made from the data sources below | see each source |

"Source" is a reserved font name. The font files are unmodified.

## Fetched by `tycho fetch` (not in this repository)

| Source | Licence | What it asks of a published map |
|---|---|---|
| [Natural Earth](https://www.naturalearthdata.com/about/terms-of-use/) | Public domain | Nothing; credit is welcome |
| [GSHHG 2.3.7](https://www.soest.hawaii.edu/pwessel/gshhg/), Wessel & Smith | LGPL 3.0 or later | Name the source |
| [GeoNames](https://www.geonames.org/) | [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) | Credit GeoNames |
| [Townlands.ie](https://www.townlands.ie/page/download/), from OpenStreetMap | [ODbL 1.0](https://opendatacommons.org/licenses/odbl/1-0/) | "© OpenStreetMap contributors" |
| [OpenStreetMap](https://www.openstreetmap.org/copyright) rivers and canals, through the Overpass API | [ODbL 1.0](https://opendatacommons.org/licenses/odbl/1-0/) | "© OpenStreetMap contributors" |
| [Copernicus DEM GLO-90](https://spacedata.copernicus.eu/collections/copernicus-digital-elevation-model) | Copernicus DEM licence (free of charge) | The notice below |

**OpenStreetMap and ODbL.** A printed map or image is a "produced work": it
needs the credit, and you may license the map as you like. A *database* made
from OpenStreetMap data and published must itself be offered under the ODbL.
That can include a gazetteer file from `tycho geocode` that holds Townlands.ie
places. This is a summary, not legal advice.

**Copernicus DEM.** Shaded relief is produced using Copernicus WorldDEM-90
© DLR e.V. 2010–2014 and © Airbus Defence and Space GmbH 2014–2018 provided
under COPERNICUS by the European Union and ESA; all rights reserved. The
organisations in charge of the Copernicus programme by law or by delegation do
not incur any liability for any use of the Copernicus WorldDEM-90.

## Credits for the gallery images

Natural Earth. GSHHG (Wessel & Smith). GeoNames (CC BY 4.0). Rivers
© OpenStreetMap contributors (ODbL). Relief produced using Copernicus
WorldDEM-90, with the notice above.
