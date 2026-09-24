"""Basemap styles: OSM, swisstopo, and Google Map Tiles API (official, keyed) when configured.

Google tiles use the documented Map Tiles API 2D flow only, and only server-side:
POST https://tile.googleapis.com/v1/createSession?key=KEY  → session token
GET  https://tile.googleapis.com/v1/2dtiles/{z}/{x}/{y}?session=TOKEN&key=KEY
GET  https://tile.googleapis.com/tile/v1/viewport?...      → required copyright text
The browser only ever sees this app's proxy route /gtiles/<landscape|terrain>/{z}/{x}/{y};
the key never leaves the server. Sessions are reused until expiry and tiles are cached
on disk under cache/gtiles/. Every real upstream request is counted against a hard
monthly cap (see gusage.py). No unofficial mt*.google.com endpoints are used.
"""

import json
import os
import re
from pathlib import Path
import threading
import time

from . import gusage
from .dashboard import ROOT, SWISSTOPO_URL

GOOGLE_API = "https://tile.googleapis.com"
# Satellite + roadmap overlay = hybrid "landscape"; terrain requires the roadmap layer.
GOOGLE_TYPES = {"google-landscape": {"mapType": "satellite", "layerTypes": ["layerRoadmap"]},
                "google-terrain": {"mapType": "terrain", "layerTypes": ["layerRoadmap"]}}
PROXY_NAMES = {"landscape": "google-landscape", "terrain": "google-terrain"}
LABELS = {"osm": "OSM", "swisstopo": "swisstopo", "google-landscape": "Google Landscape", "google-terrain": "Google Terrain"}
KEY_NOTE = "set GOOGLE_MAPS_API_KEY for Google tiles"
ENABLE_ENV = "GOOGLE_TILES_ENABLED"
OFF_NOTE = "Google tiles off (enable in settings: GOOGLE_TILES_ENABLED=1)"
CACHE_DIR = ROOT / "cache" / "gtiles"
MAX_TILE_AGE = 30*24*3600  # Google tiles: upstream Cache-Control max-age, never longer than 30 days
_sessions = {}
_session_lock = threading.Lock()


def google_key():
    return os.environ.get("GOOGLE_MAPS_API_KEY") or os.environ.get("MAPS_API_KEY")


def google_enabled():
    """Master switch, default OFF: set GOOGLE_TILES_ENABLED=1 (e.g. in .env) and restart to allow Google calls."""
    return os.environ.get(ENABLE_ENV, "0").strip().lower() in ("1", "true", "yes", "on")


def google_active():
    return google_enabled() and bool(google_key())


def redact(value):
    """Error text without the API key (requests puts full URLs, incl. ?key=, into messages)."""
    text, key = str(value), google_key()
    return text.replace(key, "***") if key else text


def options():
    enabled = google_active()
    return [{"label": label, "value": value, "disabled": value.startswith("google") and not enabled}
            for value, label in LABELS.items()]


def _google_error(what, response):
    try:
        detail = response.json().get("error", {}).get("message", "")
    except (ValueError, AttributeError):
        detail = ""
    return redact(f"{what} HTTP {getattr(response, 'status_code', '?')}" + (f": {detail}" if detail else ""))


def _session_file():
    return Path(CACHE_DIR) / "sessions.json"


def _stored_sessions():
    try:
        return json.loads(_session_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _store_session(kind, value):
    stored = _stored_sessions()
    if value is None:
        stored.pop(kind, None)
    else:
        stored[kind] = {"session": value[0], "attribution": value[1], "expiry": value[2]}
    path = _session_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(stored, indent=2), encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def drop_session(kind):
    with _session_lock:
        _sessions.pop(kind, None)
        _store_session(kind, None)


def google_session(kind, http=None):
    """(session, attribution) reused (memory + disk) until shortly before expiry; raises on failure."""
    if not google_enabled():
        raise RuntimeError(OFF_NOTE)  # switched off: never call Google
    key = google_key()
    if not key:
        raise RuntimeError(KEY_NOTE)
    with _session_lock:
        cached = _sessions.get(kind)
        if not cached and kind in (stored := _stored_sessions()):
            s = stored[kind]
            cached = (s["session"], s["attribution"], float(s["expiry"]))
        if cached and cached[2] > time.time()+300:
            _sessions[kind] = cached
            return cached[0], cached[1]
        if http is None:
            import requests as http
        body = {**GOOGLE_TYPES[kind], "language": "en-US", "region": "CH", "scale": "scaleFactor1x"}
        gusage.reserve()
        try:
            response = http.post(f"{GOOGLE_API}/v1/createSession", params={"key": key}, json=body, timeout=10)
        except Exception as error:
            raise RuntimeError(redact(f"createSession failed: {error}")) from None
        if not getattr(response, "ok", True):
            raise RuntimeError(_google_error("createSession", response))
        token = response.json()
        session, expiry = token["session"], float(token.get("expiry", time.time()+3600))
        attribution = "Map data ©Google"
        try:
            gusage.reserve()
            # Swiss bounding box; the API returns the copyright string for that view.
            view = http.get(f"{GOOGLE_API}/tile/v1/viewport", timeout=10, params={
                "session": session, "key": key, "zoom": 8, "north": 47.9, "south": 45.8, "east": 10.6, "west": 5.9})
            if view.ok and view.json().get("copyright"):
                attribution = "©Google · " + view.json()["copyright"]
        except (ValueError, OSError, gusage.CapReached):
            pass
        _sessions[kind] = (session, attribution, expiry)
        _store_session(kind, _sessions[kind])
        return session, attribution


def tile_lifetime(headers, now=None):
    """Expiry timestamp for a fetched tile: now + Cache-Control max-age (capped at 30 days),
    now + 30 days without max-age, or None when upstream forbids storing (no-store / max-age=0)."""
    now = time.time() if now is None else now
    control = str((headers or {}).get("Cache-Control", "")).lower()
    if "no-store" in control:
        return None
    match = re.search(r"max-age\s*=\s*(\d+)", control)
    age = min(int(match.group(1)), MAX_TILE_AGE) if match else MAX_TILE_AGE
    return now + age if age > 0 else None


def _meta_path(tile):
    return tile.with_name(tile.name + ".meta")


def tile_expiry(tile):
    """Stored expiry of a cached tile; legacy tiles without metadata expire 30 days after mtime."""
    try:
        return float(json.loads(_meta_path(tile).read_text(encoding="utf-8"))["expires"])
    except (OSError, ValueError, KeyError, TypeError):
        try:
            return tile.stat().st_mtime + MAX_TILE_AGE
        except OSError:
            return 0.0


def _remove_tile(tile):
    for path in (tile, _meta_path(tile)):
        try:
            path.unlink()
        except FileNotFoundError:
            pass


def purge_expired(now=None):
    """Delete expired Google tiles (and orphaned metadata / temp files) from the disk cache."""
    now = time.time() if now is None else now
    removed = 0
    root = Path(CACHE_DIR)
    if not root.exists():
        return 0
    for name in PROXY_NAMES:
        for path in list((root / name).rglob("*")):
            if not path.is_file():
                continue
            if path.suffix in (".jpg", ".png"):
                if tile_expiry(path) <= now:
                    _remove_tile(path)
                    removed += 1
            elif path.suffix == ".tmp" or (path.suffix == ".meta" and not path.with_suffix("").exists()):
                path.unlink(missing_ok=True)
    return removed


def _cached_tile(folder, y, now=None):
    """(path, mime) of a fresh cached tile, deleting it if expired; None on miss."""
    now = time.time() if now is None else now
    for ext, mime in (("jpg", "image/jpeg"), ("png", "image/png")):
        tile = folder / f"{y}.{ext}"
        if tile.exists():
            if tile_expiry(tile) > now:
                return tile, mime
            _remove_tile(tile)  # expired: refetch (counted) below
    return None


def google_tile(name, z, x, y, http=None):
    """(status, body, mimetype) for the proxy; disk cache first, otherwise one counted upstream request.
    Raises gusage.CapReached when the monthly cap is exhausted."""
    if not google_enabled():
        return 403, b"Google tiles disabled (GOOGLE_TILES_ENABLED is off)", "text/plain"
    kind = PROXY_NAMES.get(name)
    if kind is None or not (0 <= z <= 22 and 0 <= x < 2**z and 0 <= y < 2**z):
        return 404, b"not found", "text/plain"
    folder = Path(CACHE_DIR) / name / str(z) / str(x)
    hit = _cached_tile(folder, y)
    if hit:
        return 200, hit[0].read_bytes(), hit[1]  # fresh cache hit: free
    if not google_key():
        return 503, KEY_NOTE.encode(), "text/plain"
    session, _ = google_session(kind, http)
    if http is None:
        import requests as http
    gusage.reserve()
    try:
        response = http.get(f"{GOOGLE_API}/v1/2dtiles/{z}/{x}/{y}", params={"session": session, "key": google_key()}, timeout=10)
    except Exception as error:
        return 502, redact(f"tile fetch failed: {error}").encode(), "text/plain"
    if response.status_code != 200:
        error = _google_error("tile", response)
        if response.status_code in (400, 401, 403) and "session" in error.lower():
            drop_session(kind)  # expired/invalid session: next request creates a fresh one
        return response.status_code, error.encode(), "text/plain"
    mime = response.headers.get("Content-Type", "image/jpeg").split(";")[0]
    now = time.time()
    expires = tile_lifetime(response.headers, now)
    if expires is not None:
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / f"{y}.{'png' if mime == 'image/png' else 'jpg'}"
        suffix = f".{threading.get_ident()}.tmp"
        meta, tmp = _meta_path(target), target.with_name(target.name + suffix)
        meta_tmp = meta.with_name(meta.name + suffix)
        meta_tmp.write_text(json.dumps({"fetched": now, "expires": expires}), encoding="utf-8")
        tmp.write_bytes(response.content)
        os.replace(meta_tmp, meta)
        os.replace(tmp, target)
    return 200, response.content, mime


def register(server):
    """Mount GET /gtiles/<landscape|terrain>/<z>/<x>/<y> on the Flask server."""
    from flask import Response

    purge_expired()  # startup cleanup of expired Google tiles

    @server.route("/gtiles/<name>/<int:z>/<int:x>/<int:y>")
    def gtiles(name, z, x, y):
        try:
            status, body, mime = google_tile(name, z, x, y)
        except gusage.CapReached as error:
            return Response(str(error), 429, mimetype="text/plain")
        except Exception as error:  # never leak the key or a traceback to the browser
            return Response(redact(error), 502, mimetype="text/plain")
        headers = {"Cache-Control": "no-store"}
        if status == 200:
            hit = _cached_tile(Path(CACHE_DIR) / name / str(z) / str(x), y)
            left = int(tile_expiry(hit[0]) - time.time()) if hit else 0
            headers = {"Cache-Control": f"private, max-age={min(86400, max(left, 0))}"}
        return Response(body, status, mimetype=mime, headers=headers)
    return server


def proxy_base(base_url=None):
    if base_url:
        return base_url.rstrip("/") + "/"
    try:
        from flask import has_request_context, request
        if has_request_context():
            return request.host_url  # absolute: MapLibre loads tiles from a web worker
    except ImportError:
        pass
    return os.environ.get("GTILES_BASE_URL", "http://127.0.0.1:8050/").rstrip("/") + "/"


def raster(source, url, attribution):
    return {"version": 8, "sources": {source: {"type": "raster", "tileSize": 256, "tiles": [url], "attribution": attribution}},
            "layers": [{"id": "base", "type": "raster", "source": source}]}


def style(basemap, base_url=None):
    """(map style, note). Falls back to OSM with a note if Google is unavailable or capped."""
    if basemap == "swisstopo":
        return raster("swisstopo", SWISSTOPO_URL, '© <a href="https://www.swisstopo.admin.ch/">swisstopo</a>'), ""
    if basemap in GOOGLE_TYPES:
        if not google_enabled():
            return "open-street-map", OFF_NOTE
        if google_key() and gusage.capped():
            return "open-street-map", gusage.CAP_NOTE
        try:
            session, attribution = google_session(basemap)
        except gusage.CapReached:
            return "open-street-map", gusage.CAP_NOTE
        except Exception as error:  # network/key/quota problems must not break the console
            return "open-street-map", f"{LABELS[basemap]} unavailable ({redact(error)}); showing OSM"
        name = next(n for n, k in PROXY_NAMES.items() if k == basemap)
        return raster("google", f"{proxy_base(base_url)}gtiles/{name}/{{z}}/{{x}}/{{y}}", attribution), ""
    return "open-street-map", ""


def note(basemap):
    """Header note for the current basemap (off / cap reached win over everything else)."""
    if not google_enabled():
        return OFF_NOTE
    if google_key() and gusage.capped():
        return gusage.CAP_NOTE
    if str(basemap).startswith("google"):
        return style(basemap)[1]
    return "" if google_key() else KEY_NOTE
