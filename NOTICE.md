# NOTICE: third-party data and attribution

This repository bundles third-party **data** and uses third-party **map tiles**. Each has its own terms,
listed below. They apply regardless of the licence of the code in this repository.

**Code licence:** none chosen yet. Until a `LICENSE` file is added, all rights to the code are
reserved by the author (David Jovel).

## OpenCelliD cell data (`data/opencellid/228.csv.gz`, `data/opencellid/262.csv.gz`)

- Cell data © [OpenCelliD](https://opencellid.org) contributors, licensed under
  [Creative Commons Attribution-ShareAlike 4.0 International (CC BY-SA 4.0)](https://creativecommons.org/licenses/by-sa/4.0/).
- Country exports for MCC 228 (Switzerland) and 262 (Germany), downloaded 2026-09-24/25
  (see `data/opencellid/manifest.json` for dates, row counts and SHA-256).
- **Share-alike applies to the data:** if you redistribute these files, or a database derived from them
  (for example the rebuilt `data/opencellid/cells.sqlite`), you must do so under CC BY-SA 4.0 with
  attribution. That obligation covers the data and adapted databases, not the application code.
- The data is crowd-sourced and incomplete, and its positions are estimates.
- Fresh downloads need your own OpenCelliD API token (`OPENCELLID_API_KEY`). OpenCelliD allows
  2 downloads per file per day.

## OFCOM/BAKOM mobile antenna sites (`data/bakom-*.json`, `data/bakom-source-2056.geojson`)

- Dataset: *Locations of mobile phone base stations* (Standorte Mobilfunkanlagen),
  `ch.bakom.standorte-mobilfunkanlagen`, Federal Office of Communications OFCOM/BAKOM,
  via the geo.admin.ch STAC API:
  <https://data.geo.admin.ch/browser/index.html#/collections/ch.bakom.standorte-mobilfunkanlagen>
- Snapshot 2026-09-22, retrieved 2026-09-24 (22,545 features; see `data/bakom-source-metadata.json`).
- Terms: the STAC collection says `license: proprietary` and links the
  [opendata.swiss terms of use, "terms_by"](https://opendata.swiss/en/terms-of-use/#terms_by):
  **Open use. Must provide the source.** Non-commercial and commercial use are allowed, and you must
  give the source (author, title and link to the dataset).
- Required credit: **Source: OFCOM/BAKOM, "Locations of mobile phone base stations"
  (ch.bakom.standorte-mobilfunkanlagen)**. The app shows this credit in its footer and in exports.

## Map tiles (fetched at runtime, never bundled)

- **OpenStreetMap** (default basemap): © [OpenStreetMap contributors](https://www.openstreetmap.org/copyright),
  data under ODbL. Follow the OSM tile usage policy; don't bulk-download or pre-seed tiles from
  tile.openstreetmap.org.
- **swisstopo** (`ch.swisstopo.pixelkarte-farbe` WMTS): © swisstopo.
- **Google Map Tiles** (optional, off by default): you need your **own** Google Maps Platform API key
  (`GOOGLE_MAPS_API_KEY`) and must follow Google's Maps Platform terms. Usage is billed to your key.
  Google tiles, tile caches (`cache/`) and screenshots with Google imagery are **never** included in this
  repository; Google's terms forbid redistributing them.

## Quectel AT command manual

Field mappings come from the Quectel EC2x/EC9x/EG2x-G/EM05 AT Commands Manual V2.0. The manual itself is
not included. `docs/manual-command-inventory.json` lists only command names and a source hash.
