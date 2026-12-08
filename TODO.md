# TODO: handoff for the next AI coding assistant

Plotly/Dash RF debug console for cellular modems (Quectel EC2x/EG2x-class, driven by ofono). It parses ofono
AT traces, replays them frame by frame, and identifies the serving tower. It uses OFCOM/BAKOM antenna sites
for CH and OpenCelliD cell clusters for CH and DE. Read `README.md` (features, matching rules),
`SCHEMA.md` (parsed JSON format, GPS envelope) and `NOTICE.md` (data licences) first.

## Current state (2026-09-25)

- `python -m unittest discover -s tests`: **37 tests, all pass** (Python 3.13, fresh venv, rebuilt `cells.sqlite`).
- Input is **file-based only**: `.log` (ofono `at-trce` trace) or `.json` (SCHEMA.md) uploads, or `--data PATH`.
- The bundled samples are synthetic (`samples/dense_5min.*` is a fake Zürich HB → Schlieren route;
  `samples/golden.ofono.log` is a hand-made fixture). There is no real field capture with GPS in the repo yet.
- Recent fix: `src/cellid.py` learned-table cache compared only the file mtime, so it went stale on
  coarse-timestamp filesystems (Linux overlayfs) and one test failed there. It now keys on
  (mtime_ns, size, inode) and is cleared on every write.

## How to run

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt            # dash, plotly, pyproj, requests
cp .env.example .env && chmod 600 .env               # fill in keys only if you need them
.venv/bin/python scripts/update_datapack.py --rebuild  # builds data/opencellid/cells.sqlite from the .csv.gz (no network)
set -a; . ./.env; set +a
.venv/bin/python app.py --port 8050                  # http://127.0.0.1:8050/
.venv/bin/python -m unittest discover -s tests -v
```

## Where things are

| Path | What |
| --- | --- |
| `app.py` | Dash app: layout, callbacks (upload, transport/play, map/inspector/signal/raw panes), CLI (`--data`, `--tiles`, `--port`, `--export-html/png`) |
| `src/parser.py` | ofono `at-trce` framing + conservative AT decoding (QENG, CSQ, QNWINFO, COPS, CREG, CEREG, CGATT). `parse_log(text, source)` → SCHEMA.md document |
| `src/replay.py` | Upload boundary (`decode_upload`, `session_from_document`), frames, handovers, device position (GPS / demo / synthetic), `correlate()`, `learn_from_session()`, map traces |
| `src/cellid.py` | Serving-tower identification: `identity()` (PLMN, ECI/NCI → eNB/gNB), `identify()` (OpenCelliD + learned table + BAKOM snap, confidence and reasons), learned table (`learn`, `learned_estimate`) |
| `src/opencellid.py` | OpenCelliD CSV → SQLite import (`build_db`) and `CellDB` lookups |
| `src/towers.py` | BAKOM site loading (LV95 → WGS84), operator/tech compatibility, proximity `match()` |
| `src/tiles.py`, `src/gusage.py` | Basemaps (OSM, swisstopo, optional Google Map Tiles via server-side proxy) + hard monthly Google budget |
| `src/fetch_towers.py` | Explicit BAKOM bulk refresh (`--refresh`) |
| `src/generate.py` | Deterministic synthetic 5-minute demo capture |
| `scripts/update_datapack.py` | OpenCelliD download/refresh (`--rebuild`, `--from-file`, `--mcc`, `--bakom`) |
| `tests/` | unittest suites: parser, dashboard/replay, towers, cellid, Google usage; `tests/fixtures/opencellid_fixture.csv` |
| `data/` | BAKOM snapshot + metadata; `data/opencellid/` country exports + manifest (`cells.sqlite` and `learned_cells.json` are gitignored) |

## Priorities

### 1. Integrate LIVE log data (top priority)

Right now the console only replays uploaded or recorded files. The goal is to stream modem/ofono AT output
in real time and have the map, inspector and signal charts follow the live cell.

- **Possible sources**, each as a pluggable ingest adapter that yields raw ofono-style lines or
  (timestamp, direction, payload) tuples:
  - **Tail a log file** (`ofonod -d` / `at-trce` output, journald). Simplest first step, and it matches the
    current `.log` format exactly.
  - **Serial port** (pyserial on `/dev/ttyUSB2` or similar), polling `AT+QENG="servingcell"`, `"neighbourcell"`,
    `AT+CSQ`, `AT+QNWINFO`, `AT+CEREG?`, plus `AT+QGPSLOC=2` for GPS. Be careful not to fight ofono for the port;
    use a dedicated AT port or ofono's own trace instead.
  - **ofono D-Bus** (`org.ofono.NetworkMonitor.GetServingCellInformation`, NetworkRegistration signals), with
    no raw AT parsing.
  - **MQTT from field nodes.** The devices may publish to an MQTT broker, reachable over a private VPN. Define a small
    topic scheme (e.g. `cell/<node-id>/at` for raw lines, `cell/<node-id>/gps` for fixes) and a JSON payload
    carrying the node id, timestamps with offset, and the raw line. Subscribe with paho-mqtt in a background thread.
    Support several nodes (node selector in the UI).
- **Design the ingest to be incremental.** `parse_log()` currently takes a whole text and `session_from_document()`
  builds the session in one go. Refactor so that:
  - the parser keeps framing state (open request, pending multi-line response) and accepts line chunks,
    appending events with stable `sequence` numbers;
  - `replay` frames and handovers are recomputed only for the new tail;
  - `cellid.identify()` runs per new serving-cell sample (it is already per-sample) and caches by `cell_key`;
  - the learned table gets live GPS-tagged samples under a per-stream `source_id`, deduplicated like captures.
- **Dash side:** keep a thread-safe ring buffer per stream in the server process and push updates with
  `dcc.Interval` (simple) or a websocket/SSE extension. Add a "LIVE / follow" mode to the transport bar
  (auto-advance cursor to newest frame, pause keeps buffering). Keep using Patch-only figure updates.
- Save every live stream to disk in the existing `.log` format (plus a GPS envelope) so sessions can be replayed and
  used as test fixtures.
- Tests: feed a recorded log through the incremental path in random chunk sizes. The result must be identical to
  `parse_log()` on the whole file.

### 2. Validate against a real capture

Get a real `AT+QENG="servingcell"` capture **with GPS** (e.g. a drive or walk in CH, GPS via `AT+QGPSLOC` or
a phone track merged into the SCHEMA.md `gps` envelope). Check the identified site and confidence against ground
truth, and keep a trimmed, anonymised copy as a regression fixture. Strip IMEI/IMSI/ICCID/MSISDN and any
home-location fixes.

### 3. Grow the learned cell table

`data/learned_cells.json` (gitignored, personal) stores an RSRP-weighted observed position per cell. It is
preferred over OpenCelliD once a cell has **≥ 5 samples** (`LEARNED_MIN`). More real captures, especially live
streams, will make it most useful for 5G, where OpenCelliD is thin.

### 4. Tune the BAKOM snap

On 1,000 random Swiss LTE eNBs, only **32.7 %** of snaps are unique. Restricting candidates to **outdoor sites
> 6 W** raises that to about **39.9 %**. The snap radius is **1.5 km**. Try the outdoor/power filter, a radius
tuned per operator, and tie-breaking by learned positions. Re-run the evaluation and keep the numbers in a test or
script.

### 5. Known assumptions and data limits

- **NR gNB ID bit lengths are assumptions** (`NR_GNB_BITS` in `src/cellid.py`): 24 bits for 228-01/02/03 and
  262-02, 28 bits for 262-01. 262-03 is unknown (left unset). They were inferred from the 2026-09 OpenCelliD export
  and are not confirmed by operators.
- **OpenCelliD LTE/NR PCI is unusable**: `unit` is always -1 or 0 in the CH/DE exports, so the PCI checks and the
  PCI-only fallback effectively do nothing for LTE/NR.
- **Germany has no regulator site list** usable here (BNetzA offers no bulk download or API, and positions are
  blurred by up to 80 m), so DE uses OpenCelliD eNB clusters as the site.
- **Offline map tiles are not built**: no swisstopo/OSM tile pack for CH+DE yet. Basemaps need internet. If you
  build one, respect OSM's tile usage policy (render from OSM data yourself or use an allowed source) and swisstopo terms.
  Never cache Google tiles for redistribution.

### 6. Data refresh (every ~6 months)

`OPENCELLID_API_KEY=… .venv/bin/python scripts/update_datapack.py` (needs **your own** OpenCelliD token).
OpenCelliD allows **2 downloads per file per day**. The script skips files younger than 150 days and refuses a
third download within 24 h. `--bakom` also refreshes the BAKOM snapshot, and `--rebuild` re-imports offline.
Update `NOTICE.md` dates after a refresh.

## Rules of the road

- Never commit `.env`, API keys/tokens, `cache/` (Google tiles), `artifacts/` screenshots with Google imagery,
  `cells.sqlite`, or `learned_cells.json`.
- Modem logs can contain IMEI/IMSI/ICCID/phone numbers and home GPS. Anonymise them before adding to `samples/` or `tests/`.
- Keep the honest-confidence rules: proximity alone never yields HIGH in the BAKOM-only matcher, PCI alone is never
  better than LOW, and synthetic positions are always labelled.
