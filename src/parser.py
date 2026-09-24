"""Lossless ofono framing and conservative golden-sample AT decoding."""

import csv
import json
from datetime import datetime
import re


HEADER = re.compile(
    r"^(?P<timestamp>\d{4}-\d{2}-\d{2}_\d{2}:\d{2}:\d{2}\.\d+[+-]\d{4})"
    r"\s+ofono\[(?P<pid>\d+)\]: at-trce: (?P<direction>[<>])\s?(?P<body>[^\r\n]*)",
    re.MULTILINE,
)
SERVING_FIELDS = (
    "cell_type", "state", "rat", "is_tdd", "mcc", "mnc", "cellID", "pcid",
    "earfcn", "freq_band_ind", "ul_bandwidth", "dl_bandwidth", "tac",
    "rsrp", "rsrq", "rssi", "sinr", "srxlev",
)
STRING_FIELDS = set(SERVING_FIELDS[:7]) | {"tac"}
NEIGHBOR_BASE = ("cell_type", "rat", "earfcn", "pcid", "rsrq", "rsrp", "rssi", "sinr", "srxlev")
NEIGHBOR_FIELDS = {
    "neighbourcell intra": NEIGHBOR_BASE + ("cell_resel_priority", "s_non_intra_search", "thresh_serving_low", "s_intra_search"),
    "neighbourcell inter": NEIGHBOR_BASE + ("threshX_low", "threshX_high", "cell_resel_priority"),
}
MAPPED_COMMANDS = ("QENG", "CSQ", "QNWINFO", "COPS", "CREG", "CEREG", "CGATT")


def number(value):
    if value in ("-", ""):
        return None
    if re.fullmatch(r"[+-]?\d+", value):
        return int(value)
    if re.fullmatch(r"[+-]?\d+\.\d+", value):
        return float(value)
    raise ValueError(f"not a numeric value: {value!r}")


def decode(command, payload, request_payload=None):
    """Return only fields supported by the supplied manual/sample layout."""
    fields, warnings, tokens, unmapped = {}, [], [], []
    body = payload.partition(":")[2].strip()
    if command == "XCMIEXTI":
        match = re.fullmatch(r"(\S+)\s+(\S+)\s+(.+)", body)
        if match:
            fields = {"rat": match[1], "cell_type": match[2]}
            tokens = [s.strip() for s in match[3].split(",")]
        warnings.append("undocumented_xcmiexti_values")
        unmapped = [{"index": i, "value": v} for i, v in enumerate(tokens)]
        return fields, tokens, unmapped, warnings
    try:
        tokens = next(csv.reader([body], skipinitialspace=True, strict=True))
        tokens = [token.strip() for token in tokens]
    except (csv.Error, StopIteration):
        return fields, tokens, unmapped, ["invalid_csv"]
    mapped = 0
    if command == "QENG" and len(tokens) >= 3 and tokens[0] == "servingcell" and tokens[2] == "LTE":
        # Manual section 6.17: do not name additional firmware-specific values.
        for i, name in enumerate(SERVING_FIELDS[:len(tokens)]):
            try:
                fields[name] = (None if tokens[i] in ("-", "") else tokens[i]) if name in STRING_FIELDS else number(tokens[i])
            except ValueError:
                warnings.append(f"invalid_numeric_field:{name}")
                break
            mapped = i + 1
        if len(tokens) < len(SERVING_FIELDS):
            warnings.append("truncated_servingcell")
        if len(tokens) > len(SERVING_FIELDS):
            warnings.append("extra_servingcell_values")
    elif command == "QENG" and len(tokens) >= 4 and tokens[0] in ("neighbourcell intra", "neighbourcell inter") and tokens[1] == "LTE":
        for i, name in enumerate(("cell_type", "rat", "earfcn", "pcid")):
            try:
                fields[name] = tokens[i] if i < 2 else number(tokens[i])
            except ValueError:
                warnings.append(f"invalid_numeric_field:{name}")
                break
            mapped = i + 1
        names = NEIGHBOR_FIELDS[tokens[0]]
        try:
            values = [number(v) for v in tokens[4:]]
            if len(tokens) != len(names) or mapped != 4:
                raise ValueError("layout mismatch")
            fields.update(zip(names[4:], values))
            mapped = len(tokens)
        except ValueError:
            # Golden's hex-like token at index 4 is not RSRQ. Never shift fields.
            warnings.append("unverified_neighbourcell_layout")
    elif command in MAPPED_COMMANDS and command != "QENG":
        names, strings = (), set()
        if command == "CSQ" and len(tokens) == 2:
            names = ("rssi", "ber")  # CSQ codes, NOT QENG dBm
        elif command == "CGATT" and len(tokens) == 1:
            names = ("state",)
        elif command == "QNWINFO" and len(tokens) == 4:
            names, strings = ("Act", "oper", "band", "channel"), {"Act", "oper", "band"}
        elif command == "COPS" and len(tokens) in (1, 2, 3, 4):
            names, strings = ("mode", "format", "oper", "Act")[:len(tokens)], {"oper"}
        elif command in ("CREG", "CEREG"):
            location = "LAC" if command == "CREG" else "tac"
            strings = {location, "ci"}
            if request_payload == f"AT+{command}?" and len(tokens) in (2, 4, 5):
                names = ("n", "stat", location, "ci", "AcT")[:len(tokens)]
            elif request_payload is None and len(tokens) in (1, 3, 4):
                names = ("stat", location, "ci", "AcT")[:len(tokens)]
        if request_payload and request_payload.endswith("=?"):
            names = ()  # Capability lists are not measurement responses.
        if names:
            try:
                values = [None if v in ("-", "") else v if n in strings else number(v)
                          for n, v in zip(names, tokens)]
                fields = dict(zip(names, values))
                mapped = len(tokens)
            except ValueError:
                warnings.append("invalid_numeric_response")
        else:
            warnings.append("unsupported_response_layout")
    else:
        warnings.append("unsupported_response_layout")
    unmapped = [{"index": i, "value": v} for i, v in enumerate(tokens) if i >= mapped]
    return fields, tokens, unmapped, warnings


def parse_log(text, source=None):
    """Parse text into command groups, preserving order through sequence numbers."""
    result = {"schema_version": "1.0", "source": source, "by_command": {}, "unparsed": []}
    matches = list(HEADER.finditer(text))
    prefix = text[:matches[0].start()] if matches else text
    # A local fixture header, never interpreted as an AT response.
    for line in prefix.splitlines():
        if line.startswith("# cellular-plotly-metadata: "):
            try:
                metadata = json.loads(line.partition(": ")[2])
                if isinstance(metadata, dict):
                    result["metadata"] = metadata
            except json.JSONDecodeError:
                pass
    if prefix:
        result["unparsed"].append({"raw_line": prefix, "reason": "no_ofono_header"})
    pending = {}
    for block_index, match in enumerate(matches):
        end = matches[block_index + 1].start() if block_index + 1 < len(matches) else len(text)
        raw = text[match.start():end]
        body = text[match.start("body"):end]
        # Both physical CR/LF and literal escaped CR/LF occur in ofono exports.
        body = body.replace(r"\r", "\r").replace(r"\n", "\n").replace(r'\"', '"')
        timestamp = match["timestamp"]
        try:
            iso = datetime.strptime(timestamp, "%Y-%m-%d_%H:%M:%S.%f%z").isoformat()
        except ValueError:
            iso = None
        pid = match["pid"]
        for payload in (line.strip() for line in body.splitlines()):
            if not payload:
                continue
            sequence = sum(len(events) for events in result["by_command"].values())
            event = dict(sequence=sequence, timestamp=timestamp, timestamp_iso=iso,
                         pid=pid, direction=match["direction"], payload=payload,
                         raw_line=raw, fields={}, tokens=[], unmapped_values=[], warnings=[])
            if iso is None:
                event["warnings"].append("invalid_timestamp")
            request = re.match(r"AT\+([A-Z0-9_]+)", payload)
            response = re.match(r"\+([A-Z0-9_]+):", payload)
            terminal = payload in ("OK", "ERROR") or payload.startswith(("+CME ERROR:", "+CMS ERROR:"))
            if match["direction"] == ">" and request:
                command = request[1]
                event["kind"] = "request"
                pending[pid] = (command, sequence, payload)
            elif match["direction"] == "<" and terminal:
                command, request_sequence, _ = pending.pop(pid, ("__unassociated__", None, None))
                event.update(kind="result", request_sequence=request_sequence)
            elif match["direction"] == "<" and response:
                command = response[1]
                request_payload = pending[pid][2] if pid in pending and pending[pid][0] == command else None
                fields, tokens, unmapped, warnings = decode(command, payload, request_payload)
                event.update(kind="response", fields=fields, tokens=tokens, unmapped_values=unmapped)
                event["warnings"].extend(warnings)
                if pid in pending and pending[pid][0] == command:
                    event["request_sequence"] = pending[pid][1]
            else:
                command = "__unassociated__"
                event.update(kind="unknown")
                event["warnings"].append("unsupported_payload")
            result["by_command"].setdefault(command, []).append(event)
    return result
