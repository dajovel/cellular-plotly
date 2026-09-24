"""Read Pass 1 JSON and build a map without reinterpreting raw modem tokens."""

from datetime import datetime, timezone
import json
import math
from pathlib import Path



ROOT = Path(__file__).resolve().parents[1]
SWISSTOPO_URL = "https://wmts.geo.admin.ch/1.0.0/ch.swisstopo.pixelkarte-farbe/default/current/3857/{z}/{x}/{y}.jpeg"
COLORS = {"Strong": "#2fbf71", "Moderate": "#e0a526", "Weak": "#ef4f5a", "Unavailable": "#7d8a99"}


def default_data_path():
    for path in (ROOT / "samples/dense_5min.parsed.json", ROOT / "by_command.json", ROOT / "samples/by_command.json", ROOT / "samples/golden.parsed.json"):
        if path.is_file():
            return path
    raise ValueError("No input JSON found. Supply --data PATH.")


def instant(event):
    try:
        value = datetime.fromisoformat(event.get("timestamp_iso") or "")
        return value.astimezone(timezone.utc) if value.tzinfo else None
    except (TypeError, ValueError):
        return None


def load_events(path):
    document = json.loads(Path(path).read_text(encoding="utf-8"))
    return events_from_document(document)


def events_from_document(document):
    if not isinstance(document, dict):
        raise ValueError("Expected a JSON object containing by_command.")
    if "schema_version" in document and document["schema_version"] != "1.0":
        raise ValueError("Unsupported schema_version; expected 1.0.")
    groups = document.get("by_command", document)
    if not isinstance(groups, dict):
        raise ValueError("by_command must be an object of command → event arrays.")
    events = []
    for command, records in groups.items():
        if not isinstance(records, list):
            raise ValueError(f"{command}: expected an event array.")
        for record in records:
            if not isinstance(record, dict) or not isinstance(record.get("fields", {}), dict):
                raise ValueError(f"{command}: invalid event/fields object.")
            if type(record.get("sequence")) is not int:
                raise ValueError(f"{command}: event needs integer sequence from SCHEMA.md.")
            if not isinstance(record.get("timestamp_iso"), (str, type(None))):
                raise ValueError(f"{command}: timestamp_iso must be a string or null.")
            for key in ("timestamp", "payload", "raw_line", "kind"):
                if key in record and not isinstance(record[key], str):
                    raise ValueError(f"{command}: {key} must be a string.")
            if not isinstance(record.get("warnings", []), list) or any(not isinstance(w, str) for w in record.get("warnings", [])):
                raise ValueError(f"{command}: warnings must be a string array.")
            if any(isinstance(v, (list, dict)) for v in record.get("fields", {}).values()):
                raise ValueError(f"{command}: fields must contain scalar values.")
            events.append({**record, "command": command})
    return sorted(events, key=lambda e: e["sequence"])


def time_values(events):
    return sorted({value for event in events if (value := instant(event)) is not None})


def filter_events(events, commands, start, end):
    return [event for event in events if event["command"] in (commands or [])
            and (value := instant(event)) is not None and start <= value <= end]


def numeric(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def quality(rsrp):
    if not numeric(rsrp):
        return "Unavailable"
    return "Strong" if rsrp >= -90 else "Moderate" if rsrp >= -105 else "Weak"


def cell_key(event):
    fields = event["fields"]
    return tuple(fields.get(key) for key in ("rat", "cell_type", "mcc", "mnc", "cellID", "earfcn", "pcid"))


def qeng_cells(events):
    return [event for event in events if event["command"] == "QENG" and event.get("kind") == "response"
            and event.get("fields", {}).get("cell_type") in ("servingcell", "neighbourcell intra", "neighbourcell inter", "neighbourcell")]


def latest_cells(events):
    latest = {}
    for event in sorted(qeng_cells(events), key=lambda e: e["sequence"]):
        latest[cell_key(event)] = event
    return list(latest.values())


def metric_text(fields, name, suffix=""):
    value = fields.get(name)
    return f"{value:g}{suffix}" if numeric(value) else "Unavailable"

