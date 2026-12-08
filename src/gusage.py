"""Hard monthly budget for Google Map Tiles API requests.

Every real upstream request (createSession, viewport, 2D tile) must call reserve()
*before* it is sent. The count lives in artifacts/google_tiles_usage.json:
{"month": "YYYY-MM", "calls": N, "cap": 10000, "warn": 1000, "updated": ISO-time}
It resets when the local calendar month changes. At calls >= cap reserve() raises
CapReached and nothing more is sent to Google that month. Cache hits never count.
"""

from datetime import datetime
import json
import logging
import os
from pathlib import Path
import subprocess
import sys
import threading

from .dashboard import ROOT

CAP, WARN = 10_000, 1_000
USAGE_PATH = ROOT / "artifacts" / "google_tiles_usage.json"
CAP_NOTE = f"Google cap reached ({CAP:,} Map Tiles calls this month); showing OSM"
log = logging.getLogger("gtiles")
_lock = threading.Lock()


class CapReached(RuntimeError):
    pass


def _now(now=None):
    return now or datetime.now().astimezone()


def _load(now=None):
    month = _now(now).strftime("%Y-%m")
    try:
        data = json.loads(Path(USAGE_PATH).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    calls = int(data.get("calls", 0)) if data.get("month") == month else 0  # month rollover
    return {"month": month, "calls": calls, "cap": CAP, "warn": WARN,
            "updated": data.get("updated") if data.get("month") == month else None}


def usage(now=None):
    with _lock:
        return _load(now)


def capped(now=None):
    return usage(now)["calls"] >= CAP


def reserve(n=1, now=None):
    """Count n upstream requests before sending them; raise CapReached rather than exceed CAP."""
    with _lock:
        data = _load(now)
        if data["calls"] + n > CAP:
            raise CapReached(CAP_NOTE)
        before = data["calls"]
        data["calls"] += n
        data["updated"] = _now(now).isoformat(timespec="seconds")
        path = Path(USAGE_PATH)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    if before < WARN <= data["calls"]:
        _warn(data)
    if before < CAP <= data["calls"]:
        log.error("Google Map Tiles cap reached: %s/%s calls in %s; Google tiles off until next month",
                  data["calls"], CAP, data["month"])
    return data


def _warn(data):
    message = f"Google Map Tiles usage passed {WARN:,}: {data['calls']:,} / {CAP:,} calls in {data['month']}"
    log.warning(message)
    if sys.platform == "darwin" and not os.environ.get("GTILES_NO_NOTIFY"):
        try:  # best-effort macOS notification so the user hears about it even without the console open
            subprocess.Popen(["osascript", "-e", f'display notification "{message}" with title "CELLDBG · Google tiles"'],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            pass


def text(data=None):
    data = data or usage()
    line = f"Google tiles {data['calls']:,} / {CAP:,} this month"
    if data["calls"] >= CAP:
        return line + " · CAP REACHED, Google off until next month"
    if data["calls"] >= WARN:
        return line + f" · ⚠ over {WARN:,}"
    return line


def tone(data=None):
    data = data or usage()
    return "bad" if data["calls"] >= CAP else "warn" if data["calls"] >= WARN else "dim"
