#!/usr/bin/env python3
"""Refresh the offline tower-identification data pack (intended every ~6 months).

  .venv/bin/python scripts/update_datapack.py                 # CH (228) + DE (262), only if stale
  .venv/bin/python scripts/update_datapack.py --mcc 228       # one country
  .venv/bin/python scripts/update_datapack.py --from-file 228=~/Downloads/228.csv.gz   # manual download
  .venv/bin/python scripts/update_datapack.py --rebuild       # re-import existing files, no network
  .venv/bin/python scripts/update_datapack.py --bakom         # also refresh the BAKOM cache

OpenCelliD needs an API token in OPENCELLID_API_KEY (never printed). Each file may be downloaded
at most 2×/day, so this script skips files younger than --min-age-days (default 150) and hard-refuses
a third download of a file within 24 h (log: data/opencellid/downloads.json), even with --force.
Output: data/opencellid/<mcc>.csv.gz, cells.sqlite, manifest.json (source, date, license, sha256).
Data © OpenCelliD contributors, CC BY-SA 4.0: attribution required where shown.
"""

import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from src import opencellid  # noqa: E402

URL_TEMPLATE = "https://opencellid.org/ocid/downloads?token={token}&type=mcc&file={mcc}.csv.gz"
DEFAULT_MCCS = (228, 262)
MAX_PER_DAY = 2
TOKEN_ENV = "OPENCELLID_API_KEY"


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _now(now=None):
    return now or datetime.now(timezone.utc)


def _load_json(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _write_json(path, data):
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def http_fetch(url, dest):
    request = urllib.request.Request(url, headers={"User-Agent": "cellular-plotly-datapack/1.0 (twice-yearly country export)"})
    with urllib.request.urlopen(request, timeout=120) as response, open(dest, "wb") as out:
        shutil.copyfileobj(response, out)


def redact(text, token):
    text = str(text)
    return text.replace(token, "***") if token else text


def download(mcc, token, data_dir, fetch=http_fetch, url_template=URL_TEMPLATE, now=None, log=print):
    """Download one country file with the 2/day guard; validate before replacing. Returns path."""
    data_dir = Path(data_dir)
    history_path = data_dir / "downloads.json"
    history = _load_json(history_path, {})
    name = f"{mcc}.csv.gz"
    since = _now(now) - timedelta(hours=24)
    recent = [t for t in history.get(name, []) if datetime.fromisoformat(t) > since]
    if len(recent) >= MAX_PER_DAY:
        raise RuntimeError(f"{name}: already downloaded {len(recent)}× in the last 24 h (OpenCelliD limit {MAX_PER_DAY}/day); not trying again.")
    history.setdefault(name, []).append(_now(now).isoformat(timespec="seconds"))  # count the attempt first
    data_dir.mkdir(parents=True, exist_ok=True)
    _write_json(history_path, history)
    tmp = data_dir / (name + ".part")
    try:
        fetch(url_template.format(token=token, mcc=mcc), tmp)
    except urllib.error.HTTPError as error:
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"{name}: HTTP {error.code} {redact(error.reason, token)}") from None
    except Exception as error:  # message may contain the URL → redact
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"{name}: download failed: {redact(error, token)}") from None
    if not opencellid.is_gzip(tmp):
        body = redact(tmp.read_bytes()[:200].decode("utf-8", "replace"), token).strip()
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"{name}: server did not return a gzip file: {body!r}")
    stats = {}
    count = sum(1 for _ in opencellid.read_rows(tmp, {int(mcc)}, stats))
    if count == 0:
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"{name}: no MCC {mcc} rows in the download; keeping the previous file.")
    final = data_dir / name
    os.replace(tmp, final)
    log(f"{name}: downloaded {final.stat().st_size:,} bytes, {count:,} cells ({stats['skipped']} malformed rows skipped)")
    return final


def rebuild(data_dir, mccs, bakom_metadata=ROOT / "data" / "bakom-source-metadata.json", now=None, log=print):
    """Import all present <mcc>.csv.gz into cells.sqlite and write manifest.json."""
    data_dir = Path(data_dir)
    files = [data_dir / f"{m}.csv.gz" for m in mccs if (data_dir / f"{m}.csv.gz").exists()]
    manifest = _load_json(data_dir / "manifest.json", {})
    entries = manifest.get("sources", {}).get("opencellid", {}).get("files", {})
    for path in files:
        stats = {}
        rows = sum(1 for _ in opencellid.read_rows(path, None, stats))
        mtime = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat(timespec="seconds")
        entries[path.name.split(".")[0]] = {"file": path.name, "downloaded": mtime, "bytes": path.stat().st_size,
                                            "sha256": sha256(path), "rows": rows, "skipped_rows": stats["skipped"]}
    db = data_dir / "cells.sqlite"
    result = opencellid.build_db(files, db) if files else {"rows": 0, "skipped": 0, "by_radio": {}}
    bakom = _load_json(bakom_metadata, {})
    manifest = {
        "generated": _now(now).isoformat(timespec="seconds"),
        "refresh_interval_months": 6,
        "sources": {
            "opencellid": {"name": "OpenCelliD country exports", "url_pattern": URL_TEMPLATE.replace("{token}", "<TOKEN>"),
                           "docs": "https://docs.opencellid.org/docs/downloads/database-format",
                           "license": opencellid.LICENSE, "attribution": opencellid.ATTRIBUTION,
                           "note": "Crowd-sourced; cells observed in the last 18 months; not a complete inventory.",
                           "files": entries},
            "bakom": {"name": "OFCOM/BAKOM ch.bakom.standorte-mobilfunkanlagen", "file": "data/bakom-source-2056.geojson",
                      "snapshot": bakom.get("snapshot_datetime"), "retrieved": bakom.get("retrieved_at"),
                      "sha256": bakom.get("sha256"), "refresh": ".venv/bin/python -m src.fetch_towers --refresh"},
        },
        "db": {"file": db.name if files else None, "rows": result["rows"], "by_radio": result["by_radio"]},
    }
    data_dir.mkdir(parents=True, exist_ok=True)
    _write_json(data_dir / "manifest.json", manifest)
    log(f"cells.sqlite: {result['rows']:,} cells {result['by_radio']} from {[p.name for p in files]}")
    return manifest


def run(mccs=DEFAULT_MCCS, token=None, data_dir=opencellid.DATA_DIR, force=False, min_age_days=150,
        from_files=None, fetch=http_fetch, url_template=URL_TEMPLATE, now=None, log=print, rebuild_only=False):
    data_dir = Path(data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)
    errors = []
    for mcc, source in (from_files or {}).items():
        stats = {}
        if sum(1 for _ in opencellid.read_rows(source, {int(mcc)}, stats)) == 0:
            errors.append(f"{source}: no MCC {mcc} rows")
            continue
        target = data_dir / f"{mcc}.csv.gz"
        if opencellid.is_gzip(source):
            shutil.copyfile(source, target)
        else:
            import gzip
            with open(source, "rb") as src, gzip.open(target, "wb") as dst:
                shutil.copyfileobj(src, dst)
        log(f"{target.name}: imported from {Path(source).name}")
    todo = [] if rebuild_only else [m for m in mccs if str(m) not in (from_files or {})]
    for mcc in todo:
        path = data_dir / f"{mcc}.csv.gz"
        if path.exists() and not force:
            age = (_now(now) - datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)).days
            if age < min_age_days:
                log(f"{path.name}: {age} days old (< {min_age_days}); not re-downloading (use --force).")
                continue
        if not token:
            errors.append(f"{path.name}: {TOKEN_ENV} is not set; nothing downloaded.")
            continue
        try:
            download(mcc, token, data_dir, fetch, url_template, now, log)
        except RuntimeError as error:
            errors.append(str(error))
    manifest = rebuild(data_dir, mccs, now=now, log=log)
    for error in errors:
        log("ERROR " + error)
    return manifest, errors


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--mcc", type=int, nargs="+", default=list(DEFAULT_MCCS))
    parser.add_argument("--force", action="store_true", help="download even if the file is younger than --min-age-days")
    parser.add_argument("--min-age-days", type=int, default=150)
    parser.add_argument("--from-file", action="append", default=[], metavar="MCC=PATH")
    parser.add_argument("--rebuild", action="store_true", help="only re-import existing files (no network)")
    parser.add_argument("--bakom", action="store_true", help="also refresh the BAKOM cache")
    parser.add_argument("--url-template", default=URL_TEMPLATE, help="download URL with {token} and {mcc}")
    args = parser.parse_args(argv)
    from_files = {}
    for item in args.from_file:
        mcc, _, path = item.partition("=")
        from_files[mcc] = Path(path).expanduser()
    if args.bakom:
        subprocess.run([sys.executable, "-m", "src.fetch_towers", "--refresh"], cwd=ROOT, check=False)
    _, errors = run(args.mcc, os.environ.get(TOKEN_ENV), force=args.force, min_age_days=args.min_age_days,
                    from_files=from_files, url_template=args.url_template, rebuild_only=args.rebuild)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
