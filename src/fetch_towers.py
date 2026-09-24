"""Cache the official national BAKOM bulk asset (no identify-grid scraping)."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import time

import requests

ROOT = Path(__file__).resolve().parents[1]
LAYER = "ch.bakom.standorte-mobilfunkanlagen"
COLLECTION = "https://data.geo.admin.ch/api/stac/v1/collections/" + LAYER
MAPSERVER = "https://api3.geo.admin.ch/rest/services/api/MapServer/" + LAYER


def download(folder, refresh=False):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    raw_path = folder / "bakom-source-2056.geojson"
    if raw_path.exists() and not refresh:
        print("Using cached source; --refresh explicitly downloads again.")
        return json.loads(raw_path.read_text())
    client = requests.Session()
    client.headers["User-Agent"] = "cellular-plotly-local/4.0 (single national bulk download)"

    def get(url):
        # Sequential, at most one request per second; honor 429 Retry-After once.
        time.sleep(1)
        response = client.get(url, timeout=(10, 60))
        if response.status_code == 429:
            try:
                delay = int(response.headers.get("Retry-After", "5"))
            except ValueError:
                delay = 5
            if delay > 60:
                raise RuntimeError(f"Rate limited; retry after {delay}s; cache unchanged")
            time.sleep(max(1, delay))
            response = client.get(url, timeout=(10, 60))
        response.raise_for_status()
        return response

    collection = get(COLLECTION).json()
    item = get(COLLECTION + "/items/standorte-mobilfunkanlagen").json()
    asset = item["assets"]["standorte-mobilfunkanlagen_2056.json"]
    response = get(asset["href"])
    raw = response.content
    document = json.loads(raw)
    if document.get("type") != "FeatureCollection" or not document.get("features"):
        raise ValueError("Invalid/empty national extract; old cache retained")
    digest = hashlib.sha256(raw).hexdigest()
    expected = asset.get("file:checksum", "")
    if expected.startswith("1220") and digest != expected[4:]:
        raise ValueError("STAC SHA-256 checksum mismatch; old cache retained")
    layer = get(MAPSERVER).json()
    metadata = {"layer": LAYER, "collection_url": COLLECTION, "asset_url": asset["href"],
                "retrieved_at": datetime.now(timezone.utc).isoformat(), "sha256": digest,
                "snapshot_datetime": item["properties"].get("datetime"), "feature_count": len(document["features"]),
                "license": collection.get("license"), "links": collection.get("links", []),
                "scope": "Full official national asset; not a sample or a map query limit",
                "source_crs": "EPSG:2056", "excluded_records": 0}
    for name, value in (("bakom-collection.json",collection),("bakom-item.json",item),
                        ("bakom-layer.json",layer),("bakom-source-metadata.json",metadata)):
        (folder/name).write_text(json.dumps(value,indent=2,ensure_ascii=False)+"\n",encoding="utf-8")
    temp = raw_path.with_suffix(".tmp")
    temp.write_bytes(raw)
    temp.replace(raw_path)
    print(json.dumps(metadata,indent=2))
    print("First feature:",json.dumps(document["features"][0],ensure_ascii=False))
    return document


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--refresh",action="store_true")
    args=parser.parse_args()
    download(ROOT/"data",args.refresh)


if __name__=="__main__":
    main()
