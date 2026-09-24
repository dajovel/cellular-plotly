from datetime import datetime
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest import mock

from flask import Flask

from src import gusage, tiles


class Response:
    def __init__(self, body=None, status=200, content=b"", ctype="application/json"):
        self.body, self.status_code, self.content = body, status, content
        self.ok = status == 200
        self.headers = {"Content-Type": ctype}

    def json(self):
        return self.body


class FakeGoogle:
    def __init__(self):
        self.calls = []

    def post(self, url, **kw):
        self.calls.append(url)
        return Response({"session": "S1", "expiry": "9999999999"})

    def get(self, url, **kw):
        self.calls.append(url)
        if "/viewport" in url:
            return Response({"copyright": "Map data ©2026"})
        return Response(status=200, content=b"\xff\xd8JPEG", ctype="image/jpeg")


class GoogleUsageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.usage_path = root/"google_tiles_usage.json"
        self.patches = [mock.patch.object(gusage, "USAGE_PATH", self.usage_path),
                        mock.patch.object(tiles, "CACHE_DIR", root/"gtiles"),
                        mock.patch.dict(os.environ, {"GOOGLE_MAPS_API_KEY": "SECRETKEY", "GTILES_NO_NOTIFY": "1", "GOOGLE_TILES_ENABLED": "1"}, clear=True)]
        for p in self.patches:
            p.start()
        tiles._sessions.clear()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        tiles._sessions.clear()
        self.tmp.cleanup()

    def seed(self, calls, month="2026-09"):
        self.usage_path.write_text(json.dumps({"month": month, "calls": calls, "cap": 10000, "warn": 1000, "updated": None}))

    def test_counter_persists_warns_caps_and_rolls_over(self):
        sep, octo = datetime(2026, 9, 24, 12), datetime(2026, 10, 1, 0, 5)
        gusage.reserve(now=sep)
        saved = json.loads(self.usage_path.read_text())
        self.assertEqual({k: saved[k] for k in ("month", "calls", "cap", "warn")},
                         {"month": "2026-09", "calls": 1, "cap": 10000, "warn": 1000})
        self.seed(999)
        with self.assertLogs("gtiles", "WARNING") as logs:
            gusage.reserve(now=sep)
        self.assertIn("passed 1,000", logs.output[0])
        self.assertIn("⚠ over 1,000", gusage.text(gusage.usage(now=sep)))
        self.seed(9999)
        gusage.reserve(now=sep)  # the 10,000th call is still allowed
        with self.assertRaises(gusage.CapReached):
            gusage.reserve(now=sep)
        self.assertEqual(gusage.usage(now=sep)["calls"], 10000)  # refused calls are not counted
        self.assertTrue(gusage.capped(now=sep))
        # New calendar month: counter resets and calls are allowed again.
        self.assertEqual(gusage.usage(now=octo)["calls"], 0)
        self.assertEqual(gusage.reserve(now=octo)["calls"], 1)
        self.assertEqual(json.loads(self.usage_path.read_text())["month"], "2026-10")

    def test_counter_is_thread_safe(self):
        workers = [threading.Thread(target=lambda: [gusage.reserve() for _ in range(50)]) for _ in range(8)]
        for w in workers:
            w.start()
        for w in workers:
            w.join()
        self.assertEqual(gusage.usage()["calls"], 400)

    def test_proxy_counts_upstream_only_caches_and_returns_429_at_cap(self):
        google = FakeGoogle()
        status, body, mime = tiles.google_tile("terrain", 10, 535, 359, google)
        self.assertEqual((status, body, mime), (200, b"\xff\xd8JPEG", "image/jpeg"))
        self.assertEqual(gusage.usage()["calls"], 3)  # createSession + viewport + tile
        self.assertEqual(tiles.google_tile("terrain", 10, 535, 359, google)[0], 200)
        self.assertEqual(gusage.usage()["calls"], 3)  # disk cache hit is free
        self.assertEqual(tiles.google_tile("terrain", 10, 536, 359, google)[0], 200)
        self.assertEqual(gusage.usage()["calls"], 4)  # session reused, one tile call
        self.assertEqual(tiles.google_tile("nope", 1, 0, 0, google)[0], 404)
        self.assertEqual(tiles.google_tile("terrain", 2, 9, 0, google)[0], 404)

        self.seed(10000, datetime.now().astimezone().strftime("%Y-%m"))
        made = len(google.calls)
        with self.assertRaises(gusage.CapReached):
            tiles.google_tile("terrain", 10, 537, 359, google)
        self.assertEqual(len(google.calls), made)  # nothing sent to Google at the cap
        client = tiles.register(Flask(__name__)).test_client()
        self.assertEqual(client.get("/gtiles/terrain/10/537/359").status_code, 429)
        self.assertEqual(client.get("/gtiles/terrain/10/535/359").status_code, 200)  # cached tiles still served
        style, note = tiles.style("google-terrain")
        self.assertEqual(style, "open-street-map")
        self.assertIn("Google cap reached", note)
        self.assertIn("Google cap reached", tiles.note("osm"))

    def test_tile_cache_expiry_honors_max_age_and_purges(self):
        now = 1_800_000_000
        self.assertEqual(tiles.tile_lifetime({"Cache-Control": "public, max-age=3600"}, now), now + 3600)
        self.assertEqual(tiles.tile_lifetime({}, now), now + 30*24*3600)  # default 30 days
        self.assertEqual(tiles.tile_lifetime({"Cache-Control": "max-age=99999999"}, now), now + 30*24*3600)  # capped
        self.assertIsNone(tiles.tile_lifetime({"Cache-Control": "no-store"}, now))
        self.assertIsNone(tiles.tile_lifetime({"Cache-Control": "max-age=0"}, now))

        class ShortLived(FakeGoogle):
            def get(self, url, **kw):
                response = super().get(url, **kw)
                if "/2dtiles/" in url:
                    response.headers["Cache-Control"] = "private, max-age=60"
                return response

        google = ShortLived()
        self.assertEqual(tiles.google_tile("landscape", 10, 535, 359, google)[0], 200)
        tile = Path(tiles.CACHE_DIR)/"landscape"/"10"/"535"/"359.jpg"
        meta = json.loads(tile.with_name("359.jpg.meta").read_text())
        self.assertAlmostEqual(meta["expires"] - meta["fetched"], 60)
        self.assertEqual(gusage.usage()["calls"], 3)
        self.assertEqual(tiles.google_tile("landscape", 10, 535, 359, google)[0], 200)
        self.assertEqual(gusage.usage()["calls"], 3)  # still fresh: free
        with mock.patch.object(tiles.time, "time", return_value=meta["expires"] + 1):
            self.assertEqual(tiles.google_tile("landscape", 10, 535, 359, google)[0], 200)
        self.assertEqual(gusage.usage()["calls"], 4)  # expired: refetched and counted
        # Startup purge removes expired tiles + metadata, keeps fresh ones and legacy tiles < 30 days old.
        legacy = Path(tiles.CACHE_DIR)/"terrain"/"9"/"267"/"179.jpg"
        legacy.parent.mkdir(parents=True)
        legacy.write_bytes(b"old")
        self.assertEqual(tiles.purge_expired(), 0)
        self.assertEqual(tiles.purge_expired(now=time.time() + 31*24*3600), 2)
        self.assertFalse(tile.exists() or tile.with_name("359.jpg.meta").exists() or legacy.exists())

    def test_google_off_by_default_makes_no_calls(self):
        google = FakeGoogle()
        for off in ({}, {"GOOGLE_TILES_ENABLED": "0"}):
            with mock.patch.dict(os.environ, {"GOOGLE_MAPS_API_KEY": "SECRETKEY", "GTILES_NO_NOTIFY": "1", **off}, clear=True):
                self.assertFalse(tiles.google_active())
                self.assertTrue(all(o["disabled"] for o in tiles.options() if o["value"].startswith("google")))
                self.assertEqual(tiles.style("google-landscape"), ("open-street-map", tiles.OFF_NOTE))
                self.assertEqual(tiles.note("osm"), tiles.OFF_NOTE)
                self.assertEqual(tiles.google_tile("terrain", 10, 535, 359, google)[0], 403)
                with self.assertRaises(RuntimeError):
                    tiles.google_session("google-terrain", google)
                client = tiles.register(Flask(__name__)).test_client()
                self.assertEqual(client.get("/gtiles/terrain/10/535/359").status_code, 403)
        self.assertEqual(google.calls, [])  # zero upstream calls
        self.assertEqual(gusage.usage()["calls"], 0)

    def test_key_never_reaches_browser(self):
        tiles._sessions["google-landscape"] = ("S1", "©Google", 9999999999)
        style, _ = tiles.style("google-landscape", "http://127.0.0.1:8050/")
        self.assertNotIn("SECRETKEY", json.dumps(style))
        self.assertNotIn("googleapis", json.dumps(style))
        self.assertEqual(tiles.redact("GET https://x/?key=SECRETKEY failed"), "GET https://x/?key=*** failed")


if __name__ == "__main__":
    unittest.main()
