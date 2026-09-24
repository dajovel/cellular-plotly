"""Official BAKOM antenna sites (cached) and honest proximity-only matching.

BAKOM publishes site location, operator-labelled station name, technology list,
power class and installation type. It publishes NO PCI, EARFCN, cell ID, TAC,
azimuth or sector data, so no radio identifier from a modem log can be joined to
a BAKOM record. Matching here only ranks nearby compatible sites.
"""

from functools import lru_cache
import hashlib
from html import escape
import json
import math
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BAKOM_PATH = ROOT / "data/bakom-source-2056.geojson"
METADATA_PATH = ROOT / "data/bakom-source-metadata.json"

# Swiss PLMN codes (MCC 228). Operator is inferred from the BAKOM station-name
# prefix ("Swisscom …", "Sunrise …", "Salt …"), which is a naming convention in
# the published data, not a dedicated operator attribute.
OPERATORS = {("228", "01"): "Swisscom", ("228", "02"): "Sunrise", ("228", "03"): "Salt"}
RAT_TECH = {"GSM": "2G", "WCDMA": "3G", "LTE": "4G", "CAT-M": "4G", "CAT-NB": "4G", "NR5G": "5G",
            "NR5G-NSA": "5G", "NR5G-SA": "5G"}
ACT_TECH = {0: "2G", 2: "3G", 7: "4G", 9: "4G", 10: "5G", 11: "5G", 12: "5G", 13: "5G"}
POWER_CLASSES = ("very low", "low", "medium", "high")
TECH_COLORS = {"5G": "#9b7bff", "4G": "#4c9aff", "3G": "#8aa0b6", "2G": "#b48a5a"}
POWER_SIZE = {"very low": 4, "low": 5, "medium": 6, "high": 8, "unknown": 5}
CANDIDATE_RADIUS_KM = 5.0
CANDIDATE_LIMIT = 5


def power_class(text):
    # "Power class : medium (up to 5'000 W)" → "medium"
    value = (text or "").partition(":")[2].split("(")[0].strip().lower()
    return value if value in POWER_CLASSES else "unknown"


def technologies(text):
    # "Technology 3G,4G,5G" → ("3G", "4G", "5G")
    body = (text or "").replace("Technology", "").strip()
    return tuple(t.strip() for t in body.split(",") if t.strip())


def operator_of(station):
    first = (station or "").split(" ", 1)[0]
    return first if first in ("Swisscom", "Sunrise", "Salt", "SBB") else "Other"


def top_tech(techs):
    return next((t for t in ("5G", "4G", "3G", "2G") if t in techs), "2G")


def load_towers(path=BAKOM_PATH, metadata_path=METADATA_PATH):
    """Return (towers, status). Never raises for a missing/corrupt cache."""
    return _load(str(path), str(metadata_path))


@lru_cache(maxsize=4)
def _load(path, metadata_path):
    path = Path(path)
    status = {"available": False, "count": 0, "path": path.name, "checksum": "not checked",
              "snapshot": None, "retrieved_at": None, "message": ""}
    if not path.is_file():
        status["message"] = f"{path.name} missing. Run: .venv/bin/python -m src.fetch_towers"
        return [], status
    raw = path.read_bytes()
    try:
        metadata = json.loads(Path(metadata_path).read_text(encoding="utf-8"))
        status.update(snapshot=metadata.get("snapshot_datetime"), retrieved_at=metadata.get("retrieved_at"))
        status["checksum"] = "verified" if hashlib.sha256(raw).hexdigest() == metadata.get("sha256") else "MISMATCH"
    except (OSError, ValueError):
        metadata = {}
    try:
        document = json.loads(raw)
        features = document["features"]
        crs = document.get("crs", {}).get("properties", {}).get("name", "EPSG:2056")
        if "2056" not in str(crs):
            raise ValueError(f"unexpected CRS {crs}")
        xs = [f["geometry"]["coordinates"][0] for f in features]
        ys = [f["geometry"]["coordinates"][1] for f in features]
    except (ValueError, KeyError, TypeError, IndexError) as error:
        status["message"] = f"{path.name} unreadable ({error}). Re-fetch with --refresh."
        return [], status
    from pyproj import Transformer
    lons, lats = Transformer.from_crs("EPSG:2056", "EPSG:4326", always_xy=True).transform(xs, ys)
    towers = []
    for feature, lat, lon in zip(features, lats, lons):
        p = feature.get("properties") or {}
        techs = technologies(p.get("techno_en"))
        towers.append({"station": p.get("station", ""), "operator": operator_of(p.get("station")),
                       "techs": techs, "top_tech": top_tech(techs), "power": power_class(p.get("power_en")),
                       "type": p.get("typ_en") or "unspecified", "adaptive": bool(p.get("adaptiv_en")),
                       "permit": p.get("bewilligung_en", ""), "limit": p.get("agw_en", ""),
                       "lv95": p.get("koord", ""), "id": len(towers), "lat": lat, "lon": lon})
    status.update(available=True, count=len(towers),
                  message=f"{len(towers):,} BAKOM sites · snapshot {status['snapshot'] or 'unknown'} · checksum {status['checksum']}")
    return towers, status


def haversine_km(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2-p1)/2)**2 + math.cos(p1)*math.cos(p2)*math.sin(math.radians(lon2-lon1)/2)**2
    return 12742.0 * math.asin(math.sqrt(min(1.0, a)))


def plmn(serving, others=()):
    """(mcc, mnc) from QENG serving, else COPS/QNWINFO numeric operator "22801"."""
    f = (serving or {}).get("fields", {})
    if f.get("mcc") and f.get("mnc"):
        return str(f["mcc"]), str(f["mnc"]).zfill(2)
    for event in others:
        oper = str(event.get("fields", {}).get("oper") or "")
        if event["command"] in ("COPS", "QNWINFO") and oper.isdigit() and len(oper) in (5, 6):
            return oper[:3], oper[3:]
    return None, None


def serving_tech(serving, others=()):
    rat = str((serving or {}).get("fields", {}).get("rat") or "")
    if rat in RAT_TECH:
        return RAT_TECH[rat]
    for event in others:
        act = event.get("fields", {}).get("AcT")
        if event["command"] in ("CEREG", "CREG") and act in ACT_TECH:
            return ACT_TECH[act]
    return None


def compatible(tower, operator, tech):
    return (operator is None or tower["operator"] == operator) and (tech is None or tech in tower["techs"])


def match(towers, position, operator=None, tech=None, radius_km=CANDIDATE_RADIUS_KM, limit=CANDIDATE_LIMIT):
    """Rank compatible sites by distance from a device position.

    Returns {candidates, best, confidence, reasons}. Confidence is never "high":
    the log carries no identifier that BAKOM publishes.
    """
    reasons = ["BAKOM has no PCI/EARFCN/cell ID: ranked by distance + operator + technology only."]
    if not position:
        return {"candidates": [], "best": None, "confidence": "none",
                "reasons": ["No device position for this frame; towers cannot be ranked."]}
    lat, lon, source = position
    # Cheap bounding box before the exact great-circle distance.
    dlat = radius_km/111.0
    dlon = radius_km/(111.0*max(0.2, math.cos(math.radians(lat))))
    near = []
    for tower in towers:
        if abs(tower["lat"]-lat) <= dlat and abs(tower["lon"]-lon) <= dlon and compatible(tower, operator, tech):
            distance = haversine_km(lat, lon, tower["lat"], tower["lon"])
            if distance <= radius_km:
                near.append({**tower, "distance_km": distance})
    near.sort(key=lambda t: t["distance_km"])
    candidates = near[:limit]
    if operator is None:
        reasons.append("Operator unknown (no MCC/MNC or unrecognised PLMN): all operators considered.")
    if tech is None:
        reasons.append("Radio technology unknown: all technologies considered.")
    if not candidates:
        return {"candidates": [], "best": None, "confidence": "none",
                "reasons": reasons + [f"No compatible BAKOM site within {radius_km:g} km."]}
    best = candidates[0]
    if source == "cell":
        confidence = "none"
        reasons.append("Device position is estimated FROM the serving cell (no GPS); ranking by it is circular.")
    elif source != "gps":
        confidence = "none"
        reasons.append("Device position is SYNTHETIC; this pairing only demonstrates the method.")
    elif (best["distance_km"] <= 1.5 and
          (len(near) == 1 or near[1]["distance_km"] >= 2*max(best["distance_km"], 0.05))):
        confidence = "moderate"
        reasons.append("Nearest compatible site is close and clearly nearer than the next one.")
    else:
        confidence = "low"
        reasons.append(f"{len(near)} compatible sites within {radius_km:g} km; nearest is not clearly separated.")
    reasons.append("The serving site is often not the nearest (sectors, terrain, load, indoor/tunnel sites).")
    return {"candidates": candidates, "best": best, "confidence": confidence, "reasons": reasons}


def tower_hover(tower):
    return (f"<b>{escape(tower['station'])}</b><br>{', '.join(tower['techs']) or 'tech n/a'} · "
            f"{tower['power']} power · {escape(tower['type'])}")
