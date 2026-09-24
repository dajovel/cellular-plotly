"""Serving-tower identification: modem cell identity → physical site, with an honest confidence.

Pipeline per sample (all offline):
1. PLMN → operator; LTE ECI → eNB = ECI // 256, local cell = ECI % 256. NR NCI (36 bit) is only
   split into gNB/cell when the operator's gNB-ID length is known (NR_GNB_BITS); never guessed.
2. Learned table (data/learned_cells.json, from real captures with GPS) is preferred once a cell
   has enough observations; else the exact cell in OpenCelliD; the eNB centroid from all its cells.
3. Switzerland: snap that anchor to the nearest BAKOM site of the same operator + technology within
   SNAP_KM. Germany (no official site register): the OpenCelliD eNB cluster is the site.
4. Tie-break / consistency: PCI (OpenCelliD `unit` for LTE), EARFCN (reported only), GPS distance.
PCI alone never identifies a cell; a PCI-only proximity match is labelled LOW.
"""

from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import threading

from . import opencellid
from .dashboard import ROOT, numeric
from .towers import compatible, haversine_km

# MCC/MNC → operator. CH names equal the BAKOM station-name prefixes (used for the site snap).
OPERATORS = {
    ("228", "01"): "Swisscom", ("228", "02"): "Sunrise", ("228", "03"): "Salt", ("228", "06"): "SBB",
    ("228", "12"): "Sunrise", ("228", "60"): "Sunrise",  # 60: 8 UMTS cells in the 2026-09 export
    ("262", "01"): "Telekom", ("262", "06"): "Telekom",
    ("262", "02"): "Vodafone", ("262", "04"): "Vodafone", ("262", "09"): "Vodafone",
    ("262", "03"): "Telefónica (O2)", ("262", "05"): "Telefónica (O2)", ("262", "07"): "Telefónica (O2)",
    ("262", "08"): "Telefónica (O2)", ("262", "77"): "Telefónica (O2)",
    ("262", "23"): "1&1", ("262", "10"): "DB InfraGO (GSM-R)",
}
COUNTRY = {228: "CH", 262: "DE"}
TECH_RADIO = {"2G": "GSM", "3G": "UMTS", "4G": "LTE", "5G": "NR"}
# NR gNB-ID length (22–32 bit, operator-configured). Inferred from the 2026-09 OpenCelliD export: the
# gNB grouping of NR cells is identical over a plateau of lengths, so clustering is stable anywhere in it
# (the displayed gNB number depends on the chosen length and is NOT verified). 262-03 (O2) showed no
# clear plateau and stays unconfigured (exact NCI only).
NR_GNB_BITS = {(228, 1): 24,   # plateau 22–32, local cell IDs 1–6
               (228, 2): 24,   # plateau 24–29, local IDs ~50–64
               (228, 3): 24,   # plateau 22–24, decimal-looking local IDs 2101/3501/702 (≤ 12 bit)
               (262, 1): 28,   # plateau 28–32, local IDs 0–5
               (262, 2): 24}   # plateau 22–28, local IDs 203/211/221…
SNAP_KM = 1.5
CLUSTER_TIGHT_KM = 1.0
GPS_OK_KM = 3.0
GPS_BAD_KM = 15.0
LEARNED_MIN = 5
LEARNED_PATH = ROOT / "data" / "learned_cells.json"
LEVELS = ("none", "low", "medium", "high")
_learn_lock = threading.Lock()


# ---------------------------------------------------------------- identity

def _hex(value):
    try:
        return int(str(value), 16) if value not in (None, "", "-") else None
    except ValueError:
        return None


def identity(fields, mcc, mnc, tech):
    """Normalised cell identity from a QENG serving-cell sample (None if nothing usable)."""
    fields = fields or {}
    radio = TECH_RADIO.get(tech)
    if radio is None or mcc is None or mnc is None:
        return None
    cell = _hex(fields.get("cellID"))
    ident = {"radio": radio, "tech": tech, "mcc": int(mcc), "mnc": int(mnc), "mnc_text": str(mnc).zfill(2),
             "operator": OPERATORS.get((str(mcc), str(mnc).zfill(2))), "tac": _hex(fields.get("tac")),
             "cell": cell, "cell_hex": fields.get("cellID"), "pci": fields.get("pcid") if numeric(fields.get("pcid")) else None,
             "earfcn": fields.get("earfcn") if numeric(fields.get("earfcn")) else None,
             "rsrp": fields.get("rsrp") if numeric(fields.get("rsrp")) else None, "enb": None, "local": None, "gnb": None}
    if cell is not None and radio == "LTE":
        ident["enb"], ident["local"] = cell // 256, cell % 256
    elif cell is not None and radio == "NR" and (int(mcc), int(mnc)) in NR_GNB_BITS:
        bits = NR_GNB_BITS[(int(mcc), int(mnc))]
        ident["gnb"], ident["local"] = cell >> (36 - bits), cell & ((1 << (36 - bits)) - 1)
    if cell is None and ident["pci"] is None:
        return None
    return ident


def cell_key(ident):
    return f"{ident['radio']}:{ident['mcc']}:{ident['mnc_text']}:{ident['cell']}"


# ---------------------------------------------------------------- learned table

def learned_path():
    return Path(os.environ.get("CELLID_LEARNED_PATH") or LEARNED_PATH)


def load_learned(path=None):
    try:
        data = json.loads(Path(path or learned_path()).read_text(encoding="utf-8"))
        return data if isinstance(data.get("cells"), dict) else {"version": 1, "sessions": [], "cells": {}}
    except (OSError, ValueError, AttributeError):
        return {"version": 1, "sessions": [], "cells": {}}


def rsrp_weight(rsrp):
    # Stronger samples are (on average) closer to the site: +20 dB → ×10 weight, clipped.
    return min(100.0, max(0.1, 10 ** ((rsrp + 120) / 20))) if numeric(rsrp) else 1.0


def learn(samples, source_id, path=None):
    """Merge [(ident, lat, lon, iso_time)] GPS-tagged samples; each source (capture) counts once."""
    path = Path(path or learned_path())
    with _learn_lock:
        data = load_learned(path)
        if source_id in data.setdefault("sessions", []):
            return 0
        added = 0
        for ident, lat, lon, at in samples:
            if ident is None or ident["cell"] is None:
                continue
            entry = data["cells"].setdefault(cell_key(ident), {"n": 0, "w": 0.0, "wlat": 0.0, "wlon": 0.0,
                                                               "first": at, "last": at, "tac": ident["tac"]})
            w = rsrp_weight(ident["rsrp"])
            entry["n"] += 1
            entry["w"] += w
            entry["wlat"] += w * lat
            entry["wlon"] += w * lon
            entry["first"], entry["last"] = min(entry["first"], at), max(entry["last"], at)
            entry["lat"], entry["lon"] = entry["wlat"] / entry["w"], entry["wlon"] / entry["w"]
            added += 1
        data["sessions"].append(source_id)
        data["updated"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8")
        os.replace(tmp, path)
        _snapshot.clear()  # mtime alone can miss a rewrite on coarse-timestamp filesystems (e.g. Linux overlayfs)
        return added


_snapshot = {}


def learned_snapshot():
    """Learned table, re-read only when the file changes."""
    path = learned_path()
    try:
        st = path.stat()
        stamp = (st.st_mtime_ns, st.st_size, st.st_ino)
    except OSError:
        return {"version": 1, "sessions": [], "cells": {}}
    if _snapshot.get("key") != (str(path), stamp):
        _snapshot.update(key=(str(path), stamp), data=load_learned(path))
    return _snapshot["data"]


def learned_estimate(ident, data=None):
    entry = (data if data is not None else learned_snapshot())["cells"].get(cell_key(ident)) if ident and ident["cell"] is not None else None
    if entry and entry.get("n", 0) >= LEARNED_MIN:
        return {"lat": entry["lat"], "lon": entry["lon"], "n": entry["n"]}
    return None


def session_fingerprint(events):
    digest = hashlib.sha256()
    for e in events:
        digest.update(f"{e.get('sequence')}|{e.get('timestamp_iso')}|{e.get('payload')}\n".encode())
    return digest.hexdigest()[:24]


# ---------------------------------------------------------------- matching

def _centroid(rows):
    weights = [max(1, r["samples"] or 1) for r in rows]
    total = sum(weights)
    lat = sum(w * r["lat"] for w, r in zip(weights, rows)) / total
    lon = sum(w * r["lon"] for w, r in zip(weights, rows)) / total
    spread = max(haversine_km(lat, lon, r["lat"], r["lon"]) for r in rows)
    return lat, lon, spread


def _date(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d") if ts else "?"


def identify(ident, position, towers, db=None, learned=None, synthetic=False):
    """Connected-tower result for one sample. Keys: confidence, reasons, sources, site, cell, cluster,
    estimate (anchor lat/lon/source for 'position from cell'), distance_km, identity, demo."""
    out = {"confidence": "none", "reasons": [], "sources": [], "site": None, "cell": None, "cluster": None,
           "estimate": None, "distance_km": None, "identity": ident, "demo": bool(synthetic), "pci_state": "unknown"}
    why = out["reasons"]
    if synthetic:
        why.append("Signal IDs in this capture are SYNTHETIC: the result only demonstrates the method.")
    if ident is None:
        why.append("No usable serving-cell identity (PLMN/RAT/cell ID) in this frame.")
        return out
    if ident["operator"] is None:
        why.append(f"PLMN {ident['mcc']}-{ident['mnc_text']} not in the operator table.")
    if ident["mcc"] not in COUNTRY:
        why.append(f"MCC {ident['mcc']} is outside the data pack (CH 228, DE 262).")
    db = opencellid.get_db() if db is None else db
    if db is None:
        why.append("OpenCelliD data pack not installed (scripts/update_datapack.py needs OPENCELLID_API_KEY).")
    learned_hit = learned_estimate(ident, learned)

    exact, cluster, pci_hits = None, None, []
    if db is not None and ident["cell"] is not None:
        rows = db.cells(ident["radio"], ident["mcc"], ident["mnc"], ident["cell"])
        same_area = [r for r in rows if ident["tac"] is not None and r["area"] == ident["tac"]]
        exact = (same_area or rows or [None])[0]
        if exact:
            out["cell"] = exact
            out["sources"].append(f"OpenCelliD cell ({exact['samples']} samples, updated {_date(exact['updated'])})")
            why.append(f"Exact cell {ident['radio']} {ident['mcc']}-{ident['mnc_text']} "
                       f"{'TAC ' + str(ident['tac']) + ' ' if ident['tac'] is not None else ''}cell {ident['cell']} found in OpenCelliD.")
            if not same_area and ident["tac"] is not None:
                why.append(f"…but OpenCelliD lists TAC {exact['area']} (log: {ident['tac']}); treated as weaker evidence.")
        else:
            why.append("Exact cell not in OpenCelliD (coverage is crowd-sourced and incomplete).")
        if ident["enb"] is not None:
            members = db.enb_cells(ident["mcc"], ident["mnc"], ident["enb"])
            if members:
                lat, lon, spread = _centroid(members)
                cluster = {"enb": ident["enb"], "name": f"eNB {ident['enb']}", "n": len(members), "lat": lat, "lon": lon, "spread_km": spread}
                out["cluster"] = cluster
                out["sources"].append(f"OpenCelliD eNB {ident['enb']} cluster ({len(members)} cells)")
                why.append(f"eNB {ident['enb']} (ECI // 256): {len(members)} OpenCelliD cells, centroid spread {spread*1000:.0f} m.")
        elif ident["gnb"] is not None:
            bits = NR_GNB_BITS[(ident["mcc"], ident["mnc"])]
            shift = 36 - bits
            members = db.nr_cells(ident["mcc"], ident["mnc"], ident["gnb"] << shift, ((ident["gnb"] + 1) << shift) - 1)
            if members:
                lat, lon, spread = _centroid(members)
                cluster = {"enb": ident["gnb"], "name": f"gNB {ident['gnb']}", "n": len(members), "lat": lat, "lon": lon, "spread_km": spread}
                out["cluster"] = cluster
                out["sources"].append(f"OpenCelliD gNB {ident['gnb']} cluster ({len(members)} cells, {bits}-bit gNB assumed)")
                why.append(f"gNB {ident['gnb']} (NCI >> {shift}, gNB length inferred from OpenCelliD, unverified): "
                           f"{len(members)} cells, centroid spread {spread*1000:.0f} m.")
        elif ident["radio"] == "NR" and ident["cell"] is not None:
            why.append("NR: gNB-ID length for this operator is not configured, so no gNB cluster (exact NCI only).")
    if exact and ident["pci"] is not None and exact["unit"] is not None and ident["radio"] == "LTE":
        out["pci_state"] = "match" if exact["unit"] == ident["pci"] else "mismatch"
        why.append(f"PCI {ident['pci']} {'matches' if out['pci_state'] == 'match' else 'DIFFERS from'} OpenCelliD PCI {exact['unit']}.")
    if (db is not None and exact is None and cluster is None and ident["pci"] is not None
            and ident["radio"] == "LTE" and position and position[2] == "gps"):
        pci_hits = db.pci_near("LTE", ident["mcc"], ident["mnc"], ident["pci"], position[0], position[1], 3.0)
        if len(pci_hits) == 1:
            why.append(f"No cell-ID match; one OpenCelliD cell with PCI {ident['pci']} within 3 km of GPS (PCI is not unique).")
            out["sources"].append("OpenCelliD PCI-near-GPS (weak)")
        elif pci_hits:
            why.append(f"{len(pci_hits)} OpenCelliD cells share PCI {ident['pci']} within 3 km: ambiguous.")
            pci_hits = []

    # Anchor: learned > eNB centroid > exact cell > PCI-only.
    if learned_hit:
        anchor = (learned_hit["lat"], learned_hit["lon"], f"learned table ({learned_hit['n']} GPS samples)")
        out["sources"].insert(0, f"learned table ({learned_hit['n']} GPS samples)")
        why.append(f"Learned position from {learned_hit['n']} GPS-tagged samples of this cell is preferred.")
    elif cluster:
        anchor = (cluster["lat"], cluster["lon"], f"OpenCelliD {cluster['name']} centroid")
    elif exact:
        anchor = (exact["lat"], exact["lon"], "OpenCelliD cell position")
    elif pci_hits:
        anchor = (pci_hits[0]["lat"], pci_hits[0]["lon"], "OpenCelliD PCI match (weak)")
    else:
        anchor = None
    if anchor is None:
        if db is not None:
            why.append("No anchor position: cannot name a tower.")
        return out
    out["estimate"] = {"lat": anchor[0], "lon": anchor[1], "source": anchor[2]}

    site, snap_unique = None, False
    if ident["mcc"] == 228:
        near = sorted(({**t, "snap_km": haversine_km(anchor[0], anchor[1], t["lat"], t["lon"])} for t in towers
                       if abs(t["lat"] - anchor[0]) < 0.03 and abs(t["lon"] - anchor[1]) < 0.045
                       and compatible(t, ident["operator"], ident["tech"])), key=lambda t: t["snap_km"])
        near = [t for t in near if t["snap_km"] <= SNAP_KM]
        if near:
            best = near[0]
            snap_unique = len(near) == 1 or near[1]["snap_km"] >= 2 * max(best["snap_km"], 0.05)
            site = {"kind": "bakom", "label": best["station"], "id": best["id"], "operator": best["operator"],
                    "techs": best["techs"], "lat": best["lat"], "lon": best["lon"], "lv95": best.get("lv95"),
                    "power": best.get("power"), "type": best.get("type"), "snap_km": best["snap_km"], "alternatives": len(near) - 1}
            out["sources"].append("BAKOM site register")
            why.append(f"Nearest BAKOM {ident['operator'] or ''} {ident['tech']} site to the anchor: {best['station']} "
                       f"({best['snap_km']*1000:.0f} m)" + ("; no other within 1.5 km." if len(near) == 1 else
                       f"; {len(near)-1} other(s) within 1.5 km" + (" but clearly farther." if snap_unique else ", ambiguous.")))
        else:
            why.append(f"No BAKOM {ident['operator'] or ''} {ident['tech']} site within {SNAP_KM:g} km of the anchor: showing the OpenCelliD position.")
    if site is None:
        label = (f"{cluster['name']} cluster ({cluster['n']} cells)" if cluster and not learned_hit
                 else "learned cell position" if learned_hit else f"cell {ident['cell']} (OpenCelliD)" if exact
                 else f"PCI {ident['pci']} cell (OpenCelliD)")
        site = {"kind": "learned" if learned_hit else "ocid-enb" if cluster else "ocid-cell", "label": label, "id": None,
                "operator": ident["operator"], "techs": (ident["tech"],), "lat": anchor[0], "lon": anchor[1]}
        if ident["mcc"] == 262:
            why.append("Germany has no public site register: the OpenCelliD eNB cluster stands in for the site.")
    out["site"] = site

    gps_state = "none"
    if position and position[2] == "gps":
        out["distance_km"] = haversine_km(position[0], position[1], site["lat"], site["lon"])
        gps_state = ("consistent" if out["distance_km"] <= GPS_OK_KM else
                     "inconsistent" if out["distance_km"] > GPS_BAD_KM else "far")
        why.append(f"GPS is {out['distance_km']*1000:,.0f} m from the site: "
                   + {"consistent": "consistent.", "far": "plausible but far.", "inconsistent": "INCONSISTENT."}[gps_state])
        out["sources"].append("GPS (capture)")
    else:
        why.append("No GPS for this frame: cannot cross-check the distance.")

    strong_id = (exact is not None and out["pci_state"] != "mismatch") or learned_hit is not None
    if ident["mcc"] == 228:
        site_ok = site["kind"] == "bakom" and snap_unique
    else:
        site_ok = learned_hit is not None or bool(cluster and cluster["n"] >= 2 and cluster["spread_km"] <= CLUSTER_TIGHT_KM)
    if strong_id and site_ok and gps_state == "consistent":
        level = "high"
    elif strong_id and gps_state != "inconsistent":
        level = "medium"
    elif cluster and site_ok and gps_state == "consistent":
        level = "medium"
    else:
        level = "low"
    if out["pci_state"] == "mismatch" or pci_hits or gps_state == "inconsistent":
        level = "low"
    out["confidence"] = level
    return out
