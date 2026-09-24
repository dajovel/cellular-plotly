# Ofono AT capture JSON — version 1.0

Pipeline: ofono AT log → command/timestamp JSON → filter → Dash/Plotly Switzerland map later.
This schema describes recorded AT parsing. The separate generator and Dash viewer
use the same contract; parsing itself never invents readings or coordinates.

## Run

From this project directory, using Python 3.10+ (standard library only):

```sh
python3 -m src samples/golden.ofono.log -o samples/golden.parsed.json
python3 -m src samples/golden.ofono.log
python3 -m unittest discover -s tests -v
```

Python interface: `src.parser.parse_log(text, source=None) -> dict`.
The CLI writes JSON to stdout unless `-o` is provided. Read/write errors exit 1;
invalid arguments exit 2. Unsupported data is preserved with warnings.

## Envelope and event contract

- `schema_version`: `"1.0"`.
- `source`: input path as supplied, or null for in-memory parsing.
- `by_command`: command name without `AT+`/`+` → event array, in capture order.
  Golden groups are `XCMIEXTI` and `QENG`. Unknown/unassociated events use
  `__unassociated__`. Arrays retain duplicate timestamps.
- `unparsed`: text before the first recognized header, or the entire input when
  no header is recognized, stored as `{raw_line, reason}`.

Each event contains:

| Property | Meaning |
| --- | --- |
| `sequence` | Zero-based global event order; use to merge command groups |
| `timestamp` | Exact captured timestamp, including offset suffix |
| `timestamp_iso` | ISO 8601 with microseconds and original numeric UTC offset, or null if invalid |
| `pid` | Ofono process identifier as a string |
| `direction` | `>` outbound or `<` inbound |
| `kind` | `request`, `response`, `result`, or `unknown` |
| `payload` | Trimmed individual AT payload; escaped CR/LF and quotes decoded |
| `raw_line` | Exact original header plus continuation block, including original line endings; shared by events from the same block |
| `fields` | Verified named fields; absent means not mapped, null means `-` or empty |
| `tokens` | CSV tokens as strings, without surrounding quotes; XCMIEXTI numeric suffix tokens only |
| `unmapped_values` | `{index, value}` entries referencing zero-based `tokens` positions |
| `warnings` | Machine-readable strings identifying unsupported or ambiguous data |
| `request_sequence` | Optional link to the latest matching request on the same PID; result codes without a request use null |

Framing adapts the `YYYY-MM-DD_HH:MM:SS.fraction±HHMM`, `ofono[pid]`,
`at-trce: <`, and `LTE SCELL` patterns in Searchinglogs `breakDown.py` and
`ACTUALSCRIPT.py`. Unlike those prototypes, it does not flatten digit matches
across records, lose offsets, or name positional XCMIEXTI values as signal metrics.
Physical multiline payloads, inline payloads, and literal `\\r\\n`/`\\n` escapes
are accepted. `raw_line` is never normalized.

Correlation is best-effort per PID, assuming at most one outstanding request
per PID. It is not a multiplexer for multiple modem ports under one process.
Only matching response prefixes inherit the pending request; result codes close
it. Unsolicited XCMIEXTI records do not become QENG responses.

## Field mapping and evidence

Source: local `~/md-skill/quectel_at_commands.pdf` (not included; Quectel manual), EC2x/EC9x/EG2x-G/EM05
AT Commands Manual V2.0, section 6.17, printed pages 104–110 (PDF pages 105–111).
The generated Markdown workspace omits QENG, so the PDF is the mapping authority.

LTE serving tokens 0–17 map, in order, to:

```text
cell_type state rat is_tdd mcc mnc cellID pcid earfcn freq_band_ind
ul_bandwidth dl_bandwidth tac rsrp rsrq rssi sinr srxlev
```

`cell_type`, `state`, `rat`, `is_tdd`, `mcc`, `mnc`, `cellID`, and `tac` remain
strings (preserving `01` and hexadecimal identifiers). Other mapped fields are
JSON numbers. Bandwidths and SINR remain reported manual values/codes; no MHz
conversion, scaling, derived metrics, or universal unit assumption is applied.
Missing numeric values become null. Invalid numeric values stop mapping at that
position and preserve the remaining tokens. Truncated records are flagged.

The golden serving response contains two extra values, `100` and `-8.5` at
indices 18 and 19. They remain unmapped with `extra_servingcell_values`.

LTE neighbor responses map only `cell_type`, `rat`, `earfcn`, and `pcid`.
The golden sample has `1A2B`/`3C4D` at index 4, where the manual expects numeric
`rsrq`, and its remaining layout is unverified. All tokens from index 4 remain
unmapped with `unverified_neighbourcell_layout`; do not label these values TAC,
RSRP, or RSRQ based on appearance. Other neighbor layouts also retain this
conservative mapping until explicitly supported.

XCMIEXTI maps only `rat` and `cell_type` from `LTE SCELL`. The five numeric
tokens remain unnamed strings with `undocumented_xcmiexti_values`. Searchinglogs
establishes the framing, not authoritative field meanings.

## Golden acceptance and limitations

Expected: 10 events: 3 XCMIEXTI responses, and 7 QENG events (2 requests,
3 responses, 2 OK results). No GSM readings, GPS, throughput, or synthetic
signal values are added. The sample's unusual `-0701`, `-0702`, and `-0704`
suffixes are interpreted literally as numeric offsets, not repaired. Capture
order is authoritative; ISO timestamps may not be monotonic in UTC.

Unknown commands/layouts retain payload, raw text and positional tokens when
available. This is a golden-sample parser, not a universal Quectel decoder.
The sample is treated as a supplied fixture; no claim is made that every field
is a verified device measurement. The Dash upload/replay layer uses these records
without repairing or reinterpreting their unmapped values.

## Pass 3 extension (backward-compatible schema 1.0)

The parser now accepts the dense fixture as well as the original golden log.
An optional `metadata` object is read from a leading
`# cellular-plotly-metadata: {JSON}` line; that original header also remains in
`unparsed`. `metadata.synthetic: true` labels generated signal data. This is a
source declaration, not a proof of authenticity. No synthetic coordinates or
synthetic metrics are inserted while parsing ordinary logs.

LTE neighbors are now fully mapped **only** for the exact verified layouts:

```text
intra (13): cell_type rat earfcn pcid rsrq rsrp rssi sinr srxlev
            cell_resel_priority s_non_intra_search thresh_serving_low s_intra_search
inter (12): cell_type rat earfcn pcid rsrq rsrp rssi sinr srxlev
            threshX_low threshX_high cell_resel_priority
```

All tokens after the first two must be numeric or missing (`-`/empty).
A wrong field count or nonnumeric suffix keeps everything from index 4 unmapped
with `unverified_neighbourcell_layout`, as before. The old golden outputs are
unchanged. This supersedes the earlier restriction to the first four neighbor
fields for all inputs; it does not retroactively repair the golden fixture.

Additional mapped response forms (names follow the local manual):

| Command | Fields |
| --- | --- |
| CSQ | `rssi`, `ber` (integer codes, including 99; not dBm) |
| QNWINFO | `Act`, `oper`, `band` (strings), `channel` (number) |
| COPS | `mode`, optional `format`, `oper` (string), `Act` |
| CREG | read: `n`, `stat`, optional `LAC`, `ci`, `AcT`; URC omits `n` |
| CEREG | read: `n`, `stat`, optional `tac`, `ci`, `AcT`; URC omits `n` |
| CGATT | `state` |

Registration read forms require a pending matching `AT+…?` request; otherwise
only unambiguous URC field counts (1, 3, 4) are mapped. Hex identifiers remain
strings. Numeric conversion is all-or-nothing for these additional response
forms. Capability responses to `AT+…=?` remain unmapped; unsupported layouts
emit `unsupported_response_layout`. Invalid numeric responses emit
`invalid_numeric_response`. Generic unknown `+NAME:` payloads retain positional
CSV tokens and raw text. Range/physical plausibility checks are not exhaustive;
this parser is a field decoder, not a modem conformance validator.

Coverage and source pages are listed in README and the 174-entry inventory in
`docs/manual-command-inventory.json`: 7 entries with a supported mapped response
form (4.02%), not seven wholly implemented AT command specifications. XCMIEXTI
is still label-only/raw numeric data. No GPS command is implemented or generated.

Dash consumes a validated envelope or a direct `by_command` mapping. Its
three-second replay uses serving measurement instants as frame starts (or every
valid event instant if serving responses are absent). Original event order,
timestamps, unmapped fields and raw lines are not rewritten by visualization.
The viewer's cell positions and device trail are always separate synthetic
illustrations, including for uploaded recordings.

## Pass 4 extension (backward-compatible schema 1.0)

The preceding paragraph is superseded for positions: cells are **no longer placed
anywhere** on the map. Only the device has a position, taken from one of these
sources (most trusted first):

1. Optional envelope `gps` array (JSON uploads only; the .log parser decodes no
   GNSS commands):

   ```json
   "gps": [{"timestamp_iso": "2026-09-24T10:00:00+00:00", "lat": 47.3779, "lon": 8.5403}]
   ```

   Every entry needs a timezone-aware `timestamp_iso` and numeric WGS84 `lat`
   (−90..90) and `lon` (−180..180); otherwise the upload is rejected. A frame uses
   the nearest fix within ±30 s, and a frame without one has no position and no
   tower ranking.
2. `metadata.demo_route = {"synthetic": true, "waypoints": [[lat, lon], …]}`
   (≥ 2 points). Written by `src.generate`, it's interpolated by frame index and
   always labelled SYNTHETIC. A route without `synthetic: true` is ignored.
3. Otherwise a fixed synthetic fallback trail, labelled
   "SYNTHETIC trail · no GPS in capture".

Tower data is not part of this schema. It comes from the cached BAKOM asset
(`data/`), which carries no radio identifiers, so no event field is ever joined to
a BAKOM record (see README “Log ↔ tower matching”).
