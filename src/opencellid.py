"""OpenCelliD offline data pack: documented CSV → SQLite import, and cell lookups.

Format (docs.opencellid.org/docs/downloads/database-format), in this order:
radio,mcc,net,area,cell,unit,lon,lat,range,samples,changeable,created,updated,averageSignal
net = MNC, area = LAC/TAC, cell = cell ID (LTE: 28-bit ECI; NR: 36-bit NCI; UMTS: RNC*65536+CID),
unit = PCI (LTE) / PSC (UMTS). Country files may come without the header line.
Real 2026 CH/DE exports carry NO LTE/NR PCI: `unit` is always -1 or 0 there, so -1 and 0 are
stored as unknown (NULL) and never used for a PCI check.
Data © OpenCelliD contributors, licensed CC BY-SA 4.0: attribution is required wherever it is shown.
Nothing here downloads anything; see scripts/update_datapack.py.
"""

import csv
import gzip
import math
import os
from pathlib import Path
import sqlite3
import threading

from .dashboard import ROOT

DATA_DIR = ROOT / "data" / "opencellid"
COLUMNS = ("radio", "mcc", "net", "area", "cell", "unit", "lon", "lat", "range", "samples",
           "changeable", "created", "updated", "averageSignal")
RADIOS = ("GSM", "UMTS", "LTE", "NR", "CDMA")
LICENSE = "CC BY-SA 4.0"
ATTRIBUTION = "Cell data © OpenCelliD contributors (opencellid.org), CC BY-SA 4.0"


def db_path():
    return Path(os.environ.get("OPENCELLID_DB") or DATA_DIR / "cells.sqlite")


def is_gzip(path):
    with open(path, "rb") as handle:
        return handle.read(2) == b"\x1f\x8b"


def _int(value):
    value = (value or "").strip()
    return int(value) if value not in ("", "-") else None


def parse_row(row):
    """Validated dict for one CSV row, or None if malformed."""
    if len(row) != len(COLUMNS):
        return None
    try:
        radio = row[0].strip().upper()
        lon, lat = float(row[6]), float(row[7])
        unit = _int(row[5])
        record = {"radio": radio, "mcc": int(row[1]), "net": int(row[2]), "area": _int(row[3]),
                  "cell": int(row[4]), "unit": unit if unit is not None and unit > 0 else None, "lon": lon, "lat": lat,
                  "range": _int(row[8]) or 0, "samples": _int(row[9]) or 0,
                  "created": _int(row[11]), "updated": _int(row[12])}
    except (ValueError, TypeError):
        return None
    if radio not in RADIOS or not (-90 <= lat <= 90 and -180 <= lon <= 180) or not math.isfinite(lat + lon):
        return None
    return record


def read_rows(path, mccs=None, stats=None):
    """Yield parsed rows from an OpenCelliD .csv or .csv.gz; raises ValueError if it isn't one."""
    stats = stats if stats is not None else {}
    stats.setdefault("rows", 0)
    stats.setdefault("skipped", 0)
    opener = gzip.open if is_gzip(path) else open
    with opener(path, "rt", encoding="utf-8", newline="") as handle:
        reader = csv.reader(handle)
        first = next(reader, None)
        if first is None:
            raise ValueError(f"{Path(path).name}: empty file")
        if [c.strip() for c in first] != list(COLUMNS):
            record = parse_row(first)
            if record is None:
                raise ValueError(f"{Path(path).name}: not an OpenCelliD cell CSV (unexpected first line)")
            reader = _chain([first], reader)
        for row in reader:
            record = parse_row(row)
            if record is None:
                stats["skipped"] += 1
                continue
            if mccs and record["mcc"] not in mccs:
                continue
            stats["rows"] += 1
            yield record


def _chain(head, tail):
    yield from head
    yield from tail


SCHEMA = """
CREATE TABLE cells (radio TEXT, mcc INTEGER, net INTEGER, area INTEGER, cell INTEGER, unit INTEGER,
                    lon REAL, lat REAL, range INTEGER, samples INTEGER, created INTEGER, updated INTEGER, enb INTEGER);
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
"""
INDEXES = """
CREATE INDEX cells_id ON cells (mcc, net, radio, cell);
CREATE INDEX cells_enb ON cells (mcc, net, radio, enb);
CREATE INDEX cells_unit ON cells (mcc, net, radio, unit);
"""


def build_db(csv_paths, out_path, mccs=None):
    """Import CSV files into a fresh SQLite file (atomic replace). Returns {rows, skipped, by_radio}."""
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_name(out_path.name + ".tmp")
    tmp.unlink(missing_ok=True)
    stats, by_radio = {}, {}
    conn = sqlite3.connect(tmp)
    try:
        conn.executescript(SCHEMA)
        batch = []
        for path in csv_paths:
            for r in read_rows(path, mccs, stats):
                # LTE ECI = eNB ID (20 bit) << 8 | local cell ID (8 bit). NR gNB length varies: not split here.
                enb = r["cell"] >> 8 if r["radio"] == "LTE" else None
                batch.append((r["radio"], r["mcc"], r["net"], r["area"], r["cell"], r["unit"], r["lon"], r["lat"],
                              r["range"], r["samples"], r["created"], r["updated"], enb))
                by_radio[r["radio"]] = by_radio.get(r["radio"], 0) + 1
                if len(batch) >= 20000:
                    conn.executemany("INSERT INTO cells VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", batch)
                    batch.clear()
        conn.executemany("INSERT INTO cells VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", batch)
        conn.executescript(INDEXES)
        conn.executemany("INSERT INTO meta VALUES (?, ?)", [("license", LICENSE), ("attribution", ATTRIBUTION)])
        conn.commit()
    finally:
        conn.close()
    os.replace(tmp, out_path)
    return {"rows": stats.get("rows", 0), "skipped": stats.get("skipped", 0), "by_radio": by_radio}


class CellDB:
    """Read-only lookups; safe to share between Dash worker threads."""

    FIELDS = ("radio", "mcc", "net", "area", "cell", "unit", "lon", "lat", "range", "samples", "created", "updated", "enb")

    def __init__(self, path):
        self.path = Path(path)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(f"file:{self.path}?mode=ro", uri=True, check_same_thread=False)

    def _query(self, sql, args):
        with self._lock:
            return [dict(zip(self.FIELDS, row)) for row in self._conn.execute(sql, args)]

    def cells(self, radio, mcc, net, cell):
        return self._query("SELECT * FROM cells WHERE mcc=? AND net=? AND radio=? AND cell=?", (mcc, net, radio, cell))

    def enb_cells(self, mcc, net, enb):
        return self._query("SELECT * FROM cells WHERE mcc=? AND net=? AND radio='LTE' AND enb=?", (mcc, net, enb))

    def nr_cells(self, mcc, net, lo, hi):
        return self._query("SELECT * FROM cells WHERE mcc=? AND net=? AND radio='NR' AND cell BETWEEN ? AND ?", (mcc, net, lo, hi))

    def pci_near(self, radio, mcc, net, unit, lat, lon, km):
        dlat, dlon = km/111.0, km/(111.0*max(0.2, math.cos(math.radians(lat))))
        return self._query("SELECT * FROM cells WHERE mcc=? AND net=? AND radio=? AND unit=? "
                           "AND lat BETWEEN ? AND ? AND lon BETWEEN ? AND ?",
                           (mcc, net, radio, unit, lat-dlat, lat+dlat, lon-dlon, lon+dlon))

    def close(self):
        with self._lock:
            self._conn.close()

    def summary(self):
        with self._lock:
            rows = self._conn.execute("SELECT mcc, radio, COUNT(*) FROM cells GROUP BY mcc, radio").fetchall()
        return {f"{mcc}/{radio}": n for mcc, radio, n in rows}


_cache = {}
_cache_lock = threading.Lock()


def get_db(path=None):
    """Shared CellDB for the pack, or None when it isn't installed (reopened if the file changes)."""
    path = Path(path) if path else db_path()
    try:
        stamp = path.stat().st_mtime
    except OSError:
        return None
    with _cache_lock:
        cached = _cache.get(str(path))
        if cached and cached[0] == stamp:
            return cached[1]
        try:
            db = CellDB(path)
            db.summary()
        except sqlite3.Error:
            return None
        _cache[str(path)] = (stamp, db)
        return db
