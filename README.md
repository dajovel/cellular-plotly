# cellular-plotly · CELLDBG

RF debug console: import an ofono AT capture → time-correlate it against all
22,545 official Swiss BAKOM antenna sites → see serving-cell quality next to
proximity-ranked candidate sites.

![Connected-tower inspector: real OpenCelliD cell, synthetic signal/GPS](docs/tower-id-real-cell.png)

## Quickstart

```sh
git clone <this repo> cellular-plotly && cd cellular-plotly
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt               # dash, plotly, pyproj, requests
cp .env.example .env && chmod 600 .env                  # optional keys; .env is gitignored
.venv/bin/python scripts/update_datapack.py --rebuild   # build data/opencellid/cells.sqlite from the bundled .csv.gz (offline)
set -a; . ./.env; set +a                                # load env vars (Google tiles stay off unless enabled)
.venv/bin/python app.py --port 8050                     # http://127.0.0.1:8050/
.venv/bin/python -m unittest discover -s tests          # 37 tests
```

Optional: `.venv/bin/python -m src.generate` rebuilds the synthetic dense demo. See `TODO.md` for the
roadmap and handoff notes, and `NOTICE.md` for data licences and attribution.

Needs `data/bakom-source-2056.geojson` (cached; see below). Without it the console
still runs, with a `BAKOM MISSING` badge and no tower layer. Default input is
`samples/dense_5min.parsed.json`; `--data PATH` chooses another parsed capture.
Localhost only. Tiles need internet and a WebGL2 browser.

## Console

| Area | What it does |
| --- | --- |
| Top bar | **Import .log / .json** (≤12 MiB, parsed locally), status badges (signal provenance, position source, BAKOM count, serving PCI/RSRP), basemap, site layer (all / compatible / off), pane toggles |
| Transport | ⏮ −10 ◀ **PLAY 6×** ▶ +10 ⏭ · ⇤HO / HO⇥ jump to prev/next serving handover · scrubber · trail length · follow device |
| Filter ▾ | Command checklist + UTC range; the collapsed summary line shows frame/cell/session counts and handover frames |
| MAP pane | BAKOM sites by highest listed tech (5G/4G/3G/2G), size by power class; white rings = candidates; big dot = best-guess site coloured by serving RSRP class; trail dots coloured by RSRP class |
| INSPECTOR | Serving cell (PLMN→operator, RAT→tech, ECI split, TAC, PCI, EARFCN/band, RSRP/RSRQ/RSSI/SINR, CEREG ci cross-check) ↔ best-guess BAKOM site + confidence and reasons; candidate table; neighbours; selected site (all BAKOM attributes, distance, why it is/isn't a candidate); per-event AT field dump |
| SIGNAL | RSRP/RSRQ/SINR per (RAT, EARFCN, PCI); marker colour = that sample's RSRP class; threshold bands; cursor line |
| RAW AT | Original ofono lines of the frame (request/response/result marked) |

Clicks: a **trail point, device or chart point** jumps to that frame; a **BAKOM
site, candidate or best-guess dot** selects the site in the inspector (magenta ring,
stays selected while scrubbing; `clear sel` releases it). Panes: drag the splitters,
`▁` collapses, `⤢` maximizes.

Keys (ignored while typing in an input): `←/→` step · `⇧←/⇧→` ±10 · `Space` play/pause ·
`Home/End` first/last · `[` / `]` prev/next handover · `1–4` toggle map/inspector/signal/raw ·
`M` maximize map · `Esc` restore.

RSRP classes (map, charts, chips): **Strong ≥ −90 dBm**, **Moderate −105 ≤ RSRP < −90**,
**Weak < −105**, **Unavailable** (missing/unmapped; gray). SINR is shown as reported.
CSQ RSSI is a 0–31/99 code, never mixed with QENG dBm.

## BAKOM sites: source, licence, cache

- Dataset: OFCOM/BAKOM *Locations of mobile phone base stations*,
  `ch.bakom.standorte-mobilfunkanlagen`, via the geo.admin.ch STAC API
  (national bulk asset `standorte-mobilfunkanlagen_2056.json`, EPSG:2056 / LV95).
- Cache: `data/bakom-source-2056.geojson` (22,545 point features, snapshot
  2026-09-22, retrieved 2026-09-24) plus `bakom-source-metadata.json` holding the
  SHA-256. The app verifies the checksum on load and shows `checksum verified` or
  `MISMATCH`. It never downloads anything. `.venv/bin/python -m src.fetch_towers --refresh`
  re-fetches explicitly (one sequential bulk download, not tile scraping).
- Licence: the STAC collection declares `license: proprietary` and links the
  [opendata.swiss terms of use (“terms_by”)](https://opendata.swiss/en/terms-of-use/#terms_by):
  open use, the source must be credited. Credit: **Source: OFCOM/BAKOM**. That
  credit is shown in the footer and in exports. Check the terms yourself before
  redistributing the data.
- Coordinates are converted LV95 → WGS84 with pyproj (`EPSG:2056 → EPSG:4326`).
- Attributes used: station name, technology list (`techno_en`), power class,
  installation type (outdoor/indoor/tunnel), adaptive-antenna flag, site data sheet
  date, installation limit value, LV95 coordinates.
- Operator comes from the **station-name prefix** (`Swisscom …`, `Sunrise …`,
  `Salt …`, `SBB …`). That is a naming convention in the data, not a dedicated
  attribute.

## Log ↔ tower matching: what it can and cannot tell you

**BAKOM publishes no PCI, EARFCN, cell ID, eNB ID, TAC, azimuth, sector or
frequency data.** No identifier from QENG/CEREG/COPS can be joined to a BAKOM
record, and none is invented. The console only ranks nearby sites:

1. Device position for the frame (see next section). No position → no ranking.
2. Operator from PLMN: QENG `mcc/mnc`, else COPS/QNWINFO numeric `oper`
   (228-01 Swisscom, 228-02 Sunrise, 228-03 Salt; others → all operators).
3. Technology from QENG `rat` (LTE → 4G, NR5G → 5G, …), else CEREG/CREG `AcT`.
4. Candidates = up to 5 operator- and tech-compatible sites within 5 km, sorted by
   great-circle distance. **Best guess = the nearest one.** It is only computed
   when the frame has a serving-cell observation.

Confidence levels:

| Level | Condition |
| --- | --- |
| `none` | Position is synthetic (demo route / no-GPS trail), or there is no position/candidate |
| `low` | Real GPS, but the nearest compatible site isn't clearly separated from the next |
| `moderate` | Real GPS, nearest compatible site ≤ 1.5 km **and** the next one is ≥ 2× further away |
| `high` | **Never produced.** Without a shared identifier proximity can't prove the serving site |

The inspector lists the reasons for each frame. The serving site is often not the
nearest: sectorisation, terrain, load balancing, indoor and tunnel systems, and
carrier-specific coverage all matter. In dense city centres (Zürich HB has dozens
of Swisscom sites within 100 m, many of them indoor ≤ 6 W) the ranking is
especially ambiguous. Neighbour cells are listed, but **not placed on the map**:
there is no location evidence for them. The ECI split shown for the serving cell
(eNB = ECI ≫ 8, cell = ECI & 0xFF) is log-side only and is **not** joined to
BAKOM.

## Device position

| Source | When | Label |
| --- | --- | --- |
| `gps` | The JSON envelope has a `gps` array (see SCHEMA.md). The nearest fix within ±30 s of the frame is used; otherwise the frame has no position | `POS GPS (capture)` |
| `demo` | Generator metadata `demo_route` (`synthetic: true`) | `POS SYNTHETIC DEMO ROUTE` |
| `synthetic` | No GPS and no demo route (e.g. a real uploaded .log) | `POS SYNTHETIC TRAIL · NO GPS IN CAPTURE` |

The .log parser decodes **no GNSS commands**. QGPSLOC etc. are outside the
authority manual it uses, so GPS enters only through the documented `gps`
envelope array. The dense generator places a **fake route along the Zürich
HB → Hardbrücke → Altstetten → Schlieren rail line** over real BAKOM geography so
the matching can be demonstrated. Its signal values are synthetic too, so every
demo pairing reports confidence `none`. The earlier Bern-only synthetic tower
layout is gone: no cell is ever given an invented location.

## Basemaps

`BASE` switch / `--tiles`: **OSM** (default, © OpenStreetMap contributors) ·
**swisstopo** (`ch.swisstopo.pixelkarte-farbe` WMTS, © swisstopo) ·
**Google Landscape** (satellite + roads) · **Google Terrain** (terrain + roads).

**Google is OFF by default.** Set `GOOGLE_TILES_ENABLED=1` (e.g. add it to `.env`) and restart
to enable it. While off, the Google options are disabled, the header reads “Google tiles off”,
`/gtiles/…` returns 403 and no request is sent to Google.

The Google options use the official **Map Tiles API** only, and **only server-side**:
`POST https://tile.googleapis.com/v1/createSession?key=…` (satellite or terrain,
each with `layerRoadmap`), tiles from `…/v1/2dtiles/{z}/{x}/{y}?session=…&key=…`,
and the copyright string from the `…/tile/v1/viewport` endpoint. The browser only
loads `/gtiles/<landscape|terrain>/{z}/{x}/{y}` from this Dash/Flask app
(`src/tiles.py`), so the key never reaches the browser. Sessions are reused until
expiry (~2 weeks, also persisted in `cache/gtiles/sessions.json`) and tiles are
cached on disk in `cache/gtiles/` (gitignored); fresh cache hits cost nothing.
Each tile's expiry (`<tile>.meta`: fetch time + upstream `Cache-Control` max-age,
at most 30 days; 30 days if none; not stored on `no-store`/`max-age=0`) is
honoured: expired tiles are deleted and refetched (counted), and expired tiles
are purged at startup. OSM/swisstopo caching is unchanged (browser only).

The key is read from the environment (`GOOGLE_MAPS_API_KEY`, or `MAPS_API_KEY`).
Keep it in a `chmod 600` `.env` (gitignored) and start with
`set -a; . ./.env; set +a; python app.py --port 8050`. Without a key the Google
options are disabled with the note “set GOOGLE_MAPS_API_KEY for Google tiles”; a
failed session falls back to OSM with the (key-redacted) reason shown.

**Monthly budget** (`src/gusage.py`): every real upstream request (createSession,
viewport, tile) is counted in `artifacts/google_tiles_usage.json`
(`{"month", "calls", "cap": 10000, "warn": 1000, "updated"}`, resets each calendar
month). The header shows `Google tiles N / 10,000 this month`; past 1,000 it turns
amber with a warning (plus a log line and a macOS notification). At 10,000 no more
requests go to Google: the proxy returns 429, the console switches to OSM and shows
“Google cap reached”. Map Tiles usage is billed by Google, and Google's terms also
require its logo on the map; this app shows the text attribution only. No
unofficial `mt*.google.com` endpoints are used. Static exports (`--export-html/png`)
with a Google basemap point at the local proxy, so they need the app running.

## Serving-tower identification (connected tower)

The inspector's **CONNECTED TOWER** panel names the physical site the modem is on, with a
confidence level and the reasons behind it (`src/cellid.py`). Everything runs offline:

1. PLMN → operator (CH 228: 01 Swisscom, 02/12/60 Sunrise, 03 Salt, 06 SBB; DE 262: 01/06 Telekom,
   02/04/09 Vodafone, 03/05/07/08/77 Telefónica O2, 10 DB InfraGO GSM-R, 23 1&1). LTE ECI → eNB = ECI // 256,
   cell = ECI % 256. NR NCI is only split into a gNB when that operator's gNB-ID length is configured
   (`NR_GNB_BITS`: 24 bit for 228-01/02/03 and 262-02, 28 bit for 262-01). These lengths were inferred from
   the 2026-09 OpenCelliD export and are not confirmed by the operators: the gNB grouping stays the same over
   a range of lengths, but the displayed gNB number depends on the choice. 262-03 is left unset.
2. The anchor position comes from the learned table (≥ 5 GPS samples) if there is one. Otherwise it is the
   **eNB centroid** from all of that eNB's OpenCelliD cells, or the exact cell's position.
3. **CH:** snap to the nearest BAKOM site of the same operator + tech within 1.5 km. **DE:** there is no
   public register, so the OpenCelliD eNB cluster is the site.
4. Consistency checks: PCI against OpenCelliD `unit`, and GPS distance (≤ 3 km consistent, > 15 km inconsistent).
   The 2026-09 CH/DE exports carry **no LTE/NR PCI** (`unit` is always -1 or 0; only UMTS has PSCs), so
   those values are stored as unknown and in practice the PCI check and the PCI-only fallback do nothing.

**How reliable is the BAKOM snap?** On 1,000 random Swiss LTE eNBs, 92 % of centroids have a same-operator
4G BAKOM site within 1.5 km (median distance 347 m). But random points 1 km away score 90 %, because the register is
dense (lots of indoor, small-cell and tunnel sites). Only ~33 % of snaps are clearly unique. The named site is
therefore the *nearest plausible* site, and an ambiguous snap never goes above MEDIUM.

| Level | Meaning |
|---|---|
| HIGH | exact cell (or learned) + a single clearly nearest BAKOM site / tight DE cluster + GPS consistent |
| MEDIUM | exact cell but no GPS, or an ambiguous site snap |
| LOW | eNB/PCI-only evidence, PCI mismatch, or GPS inconsistent |
| NONE | no identity, no data pack, or cell unknown |

A match on PCI alone is never better than LOW. Captures whose signal is marked synthetic get a
**DEMO** chip. **Learned table:** each real (non-synthetic) capture with GPS is added once to
`data/learned_cells.json` as an RSRP-weighted observed position per cell. This helps most for 5G.
**No GPS:** the map uses the cell's anchor position, labelled “position from cell”.

**Data pack** (`data/opencellid/`, manifest with source, date, CC BY-SA 4.0, sha256): refresh every ~6 months with
`OPENCELLID_API_KEY=… .venv/bin/python scripts/update_datapack.py`. It downloads CH 228 + DE 262 country
files, skips files younger than 150 days, and refuses a third download of a file within 24 h
(OpenCelliD allows 2 per file per day). `--from-file 228=PATH` imports a manual download, and `--rebuild`
re-imports without using the network. The footer shows the OpenCelliD attribution when the pack is installed.

## Dense demo: five minutes of synthetic telemetry

`python -m src.generate` writes both `samples/dense_5min.ofono.log` and
`samples/dense_5min.parsed.json`. It deterministically generates **101 measurement
blocks, every 3 seconds, including both 0:00 and 5:00: 1,235 events total**.

Every block includes LTE serving + two neighbor QENG observations and CSQ.
QNWINFO/CEREG queries appear every 15 seconds; COPS/CREG/CGATT every 30 seconds.
The three cells' RSRP, RSRQ, RSSI and SINR evolve, with serving selection changes
as their synthetic signal strengths cross. Intra/inter neighbor fields follow
the documented order, including **RSRQ before RSRP**. All traffic in one block
shares its acquisition timestamp; this does not simulate serial query latency.

The .log has a `# cellular-plotly-metadata:` JSON header, preserved as envelope
`metadata` when parsed. Signal readings and the `demo_route` are explicitly
synthetic. No location-reporting AT command is generated, and no GPS is claimed.
Serving handovers occur at frames 37 and 68 (PCI 123 → 11 → 22).
These are plausible software-test scenarios, not a propagation model or field data.

## Frames and uploads

Frames start at each distinct serving-cell response instant and include the
records up to (excluding) the next one; the final frame includes the rest. With no
serving responses, each valid event instant becomes a frame. Comparisons use UTC
including original offsets; invalid timestamps are counted and excluded. `.log`
uploads run through the same parser as the CLI; JSON uploads use their mapped
`fields` and positional tokens are never guessed into metrics. A rejected upload
keeps the previous session. No synthetic signal is added to uploaded captures.
Play advances one frame per 500 ms, which is 6× only for a 3-second cadence.

## Actual parser coverage — not all AT commands

Authority: local `~/md-skill/quectel_at_commands.pdf` (not included), EC2x/EC9x/EG2x-G/EM05
AT Commands Manual V2.0 (2021-02-24). The generated Markdown workspace omits
network command content; the PDF supplies the field definitions. Other module
manuals/firmware may differ and have not been exhaustively reconciled.

**Seven command entries have at least one mapped response form.** This is
**7 / 174 = 4.02%** of the unique AT-prefixed table-of-contents entries extracted
from PDF pages 7–14. [The enumerated inventory and source hash](docs/manual-command-inventory.json)
make that denominator reproducible. It counts separately listed subcommand
entries, excludes non-AT entries such as `+++`, and is **not** a percentage of
all Quectel firmware commands or of fully implemented command variants.

| Command | Fully mapped response layout(s) | Manual section / PDF page |
| --- | --- | --- |
| QENG | LTE serving prefix (18 fields); exact LTE neighbor intra (13) / inter (12) | 6.17 / 105–110 |
| CSQ | Two-value measurement: RSSI code, BER code | 6.3 / 80 |
| QNWINFO | Four values: Act, oper, band, channel | 6.9 / 88–89 |
| COPS | Read response: mode, optional format/oper/Act | 6.1 / 76–78 |
| CREG | Read n/stat/[LAC/ci/AcT]; unambiguous URC stat/[LAC/ci/AcT] | 6.2 / 78–79 |
| CEREG | Read n/stat/[tac/ci/AcT]; unambiguous URC stat/[tac/ci/AcT] | 10.14 / 204–205 |
| CGATT | Read state | 10.1 / 179 |

“Fully mapped” applies to those response shapes, **not whole commands**. Test
capability lists, GSM/WCDMA QENG, operator scan tuples, extra firmware fields,
other variants, and other commands remain positional/raw with warnings. Unknown
`AT+NAME` / `+NAME:` exchanges retain generic framing, timestamps and correlation;
this is not semantic support. XCMIEXTI only names RAT/cell label; its numeric
values remain uninterpreted. Native/basic AT syntax and arbitrary multiline
binary or SMS protocols are not comprehensively decoded. No claim of “all AT
commands” is made.

## Parse, test and export

```sh
.venv/bin/python -m src samples/dense_5min.ofono.log -o samples/dense_5min.parsed.json
.venv/bin/python -m unittest discover -s tests -v
.venv/bin/python app.py --export-html artifacts/dense-5min-replay.html
# PNG export needs Kaleido + Chrome: pip install -r requirements-export.txt
.venv/bin/python app.py --export-png artifacts/bakom-match-ch.png --frame 40
```

Exports are written to `artifacts/`, which is gitignored and not part of this repository
(regenerate them with the commands above). Never commit exports or screenshots that show Google imagery.

Tests (37) cover the parser golden fixtures, the generator, uploads, frames and
handovers, LV95→WGS84, operator/tech filtering, confidence rules (never `high`,
`none` for synthetic positions), GPS envelope validation, all 22,545 cached sites
in the figure, Patch-only per-frame updates, click-to-frame and click-to-select,
transport buttons, the Google Map Tiles session flow (mocked), and the OpenCelliD/serving-tower identification.
