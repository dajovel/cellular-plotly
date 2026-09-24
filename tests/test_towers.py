import copy
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from src import gusage, tiles
from src.generate import generate
from src.replay import correlate, device_position, replay_times, scene, session_from_document
from src.towers import (BAKOM_PATH, compatible, haversine_km, load_towers, match, plmn, power_class,
                        serving_tech, technologies)


def feature(station, x, y, techno="Technology 4G,5G", power="Power class : medium (up to 5'000 W)"):
    return {"type": "Feature", "geometry": {"type": "Point", "coordinates": [x, y]},
            "properties": {"station": station, "techno_en": techno, "power_en": power, "typ_en": "Outdoor > 6 Werp",
                           "adaptiv_en": "", "bewilligung_en": "Site data sheet 2020-01-01",
                           "agw_en": "Installation limit value 5.0 V/m", "koord": f"{x},{y}"}}


class TowerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        # LV95 around Bern Bundesplatz (2600000, 1200000 is the LV95 origin near Bern).
        document = {"type": "FeatureCollection", "crs": {"type": "name", "properties": {"name": "EPSG:2056"}}, "features": [
            feature("Swisscom BE_A", 2600100, 1200000),
            feature("Swisscom BE_B", 2603000, 1200000),
            feature("Salt BE_C", 2600050, 1200000),
            feature("Sunrise BE_D", 2600200, 1200000, techno="Technology 2G", power="Power class : very low (up to 6 W)"),
        ]}
        cls.path = Path(cls.tmp.name)/"towers.geojson"
        cls.path.write_text(json.dumps(document))
        cls.towers, cls.status = load_towers(cls.path, Path(cls.tmp.name)/"missing-metadata.json")
        cls.origin = cls.towers[0]["lat"], cls.towers[0]["lon"]

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_lv95_to_wgs84_and_attributes(self):
        self.assertTrue(self.status["available"])
        self.assertEqual(self.status["count"], 4)
        a = self.towers[0]
        self.assertAlmostEqual(a["lat"], 46.951, places=2)   # Bern
        self.assertAlmostEqual(a["lon"], 7.440, places=2)
        self.assertEqual((a["operator"], a["techs"], a["power"], a["top_tech"]), ("Swisscom", ("4G", "5G"), "medium", "5G"))
        self.assertEqual(self.towers[3]["power"], "very low")
        self.assertAlmostEqual(haversine_km(a["lat"], a["lon"], self.towers[1]["lat"], self.towers[1]["lon"]), 2.9, delta=.05)
        self.assertEqual(technologies("Technology 3G,4G,5G"), ("3G", "4G", "5G"))
        self.assertEqual(power_class("Power class : high (over 5'000 W)"), "high")

    def test_missing_or_corrupt_cache_does_not_crash(self):
        towers, status = load_towers(Path(self.tmp.name)/"none.geojson")
        self.assertEqual(towers, [])
        self.assertIn("fetch_towers", status["message"])
        bad = Path(self.tmp.name)/"bad.geojson"
        bad.write_text("{not json")
        self.assertFalse(load_towers(bad)[1]["available"])

    def test_match_filters_operator_and_tech_and_never_claims_high(self):
        lat, lon = self.origin
        gps = (lat, lon+.0005, "gps")
        result = match(self.towers, gps, "Swisscom", "4G")
        self.assertEqual([c["station"] for c in result["candidates"]], ["Swisscom BE_A", "Swisscom BE_B"])
        self.assertEqual(result["confidence"], "moderate")  # close, and the next site is >2× further
        self.assertTrue(any("no PCI/EARFCN/cell ID" in r for r in result["reasons"]))
        self.assertEqual(match(self.towers, gps, "Sunrise", "4G")["candidates"], [])  # BE_D is 2G only
        crowded = match(self.towers, gps, None, None)
        self.assertEqual(crowded["confidence"], "low")  # Salt/Swisscom/Sunrise sites within metres
        self.assertEqual(match(self.towers, (lat, lon, "demo"), "Swisscom", "4G")["confidence"], "none")
        self.assertEqual(match(self.towers, None, "Swisscom", "4G")["best"], None)
        for position in (gps, (lat, lon, "demo")):
            self.assertNotEqual(match(self.towers, position, None, None)["confidence"], "high")
        for candidate in result["candidates"]:
            self.assertFalse({"pcid", "earfcn", "cellID", "pci"} & set(candidate))  # no invented joins

    def test_plmn_and_tech_from_qeng_then_cops(self):
        serving = {"command": "QENG", "fields": {"mcc": "228", "mnc": "01", "rat": "LTE"}}
        self.assertEqual(plmn(serving), ("228", "01"))
        cops = {"command": "COPS", "fields": {"oper": "22803"}}
        self.assertEqual(plmn(None, [cops]), ("228", "03"))
        self.assertEqual(plmn(None, [{"command": "COPS", "fields": {"oper": "Salt"}}]), (None, None))
        self.assertEqual(serving_tech(serving), "4G")
        self.assertEqual(serving_tech(None, [{"command": "CEREG", "fields": {"AcT": 7}}]), "4G")
        self.assertTrue(compatible(self.towers[0], "Swisscom", "5G"))
        self.assertFalse(compatible(self.towers[3], None, "4G"))

    def test_gps_envelope_is_used_as_real_position(self):
        log, document = generate()
        document = copy.deepcopy(document)
        document["metadata"].pop("demo_route")
        document["gps"] = [{"timestamp_iso": "2026-09-24T10:00:00+00:00", "lat": self.origin[0], "lon": self.origin[1]}]
        session = session_from_document(document, "gps.json")
        times = replay_times(session["events"])
        self.assertEqual(device_position(session, times, 0)[2], "gps")
        self.assertIsNone(device_position(session, times, 50))  # stale fix (>30 s) → no position, no ranking
        info = correlate(session, ["QENG", "COPS"], 0, self.towers)
        self.assertEqual(info["operator"], "Swisscom")
        self.assertEqual(info["best"]["station"], "Swisscom BE_A")
        self.assertIn(info["confidence"], ("moderate", "low"))
        for bad in ([{"timestamp_iso": "2026-09-24T10:00:00", "lat": 1, "lon": 1}], [{"timestamp_iso": "2026-09-24T10:00:00+00:00", "lat": 91, "lon": 1}], {}):
            with self.assertRaises(ValueError):
                session_from_document({**document, "gps": bad}, "bad.json")

    def test_demo_route_is_labelled_synthetic(self):
        _, document = generate()
        session = session_from_document(document, "dense.json")
        self.assertTrue(document["metadata"]["demo_route"]["synthetic"])
        self.assertEqual(device_position(session, replay_times(session["events"]), 0)[2], "demo")

    @unittest.skipUnless(BAKOM_PATH.is_file(), "BAKOM cache not present")
    def test_real_bakom_cache_all_sites_and_demo_match(self):
        towers, status = load_towers()
        self.assertEqual(status["count"], 22545)
        self.assertEqual(status["checksum"], "verified")
        self.assertTrue(all(45.7 < t["lat"] < 47.9 and 5.8 < t["lon"] < 10.6 for t in towers))  # inside CH (+ border)
        _, document = generate()
        session = session_from_document(document, "dense.json")
        fig, _, _, _, info = scene(session, sorted(document["by_command"]), [0, 100], 50, 20, towers=towers)
        self.assertEqual(sum(len(t.lat) for t in fig.data[:4]), 22545)
        self.assertEqual(info["operator"], "Swisscom")
        self.assertTrue(info["best"]["station"].startswith("Swisscom"))
        self.assertIn("4G", info["best"]["techs"])
        self.assertEqual(info["confidence"], "none")  # synthetic position


class TileTests(unittest.TestCase):
    def test_google_disabled_without_key_and_osm_default(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            options = {o["value"]: o["disabled"] for o in tiles.options()}
            self.assertEqual(options, {"osm": False, "swisstopo": False, "google-landscape": True, "google-terrain": True})
            style, note = tiles.style("google-terrain")
            self.assertEqual(style, "open-street-map")
            self.assertIn("Google tiles off", note)  # switched off by default
        with mock.patch.dict(os.environ, {"GOOGLE_TILES_ENABLED": "1"}, clear=True):
            style, note = tiles.style("google-terrain")
            self.assertEqual(style, "open-street-map")
            self.assertIn("GOOGLE_MAPS_API_KEY", note)
        self.assertEqual(tiles.style("osm"), ("open-street-map", ""))
        self.assertIn("wmts.geo.admin.ch", tiles.style("swisstopo")[0]["sources"]["swisstopo"]["tiles"][0])

    def test_google_uses_official_map_tiles_session(self):
        calls = []

        class Response:
            ok = True
            def __init__(self, body): self.body = body
            def raise_for_status(self): pass
            def json(self): return self.body

        class Http:
            def post(self, url, **kw):
                calls.append((url, kw))
                return Response({"session": "S1", "expiry": "9999999999"})
            def get(self, url, **kw):
                calls.append((url, kw))
                return Response({"copyright": "Imagery ©2026 Airbus"})

        tiles._sessions.clear()
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(tiles, "CACHE_DIR", Path(tmp)/"gtiles"), \
                mock.patch.object(gusage, "USAGE_PATH", Path(tmp)/"usage.json"), \
                mock.patch.dict(os.environ, {"MAPS_API_KEY": "K", "GOOGLE_TILES_ENABLED": "1"}, clear=True):
            self.assertFalse(any(o["disabled"] for o in tiles.options()))
            self.assertEqual(tiles.google_session("google-landscape", Http()), ("S1", "©Google · Imagery ©2026 Airbus"))
            style, note = tiles.style("google-landscape", "http://127.0.0.1:8050")
            self.assertEqual(gusage.usage()["calls"], 2)  # createSession + viewport, counted
        url = style["sources"]["google"]["tiles"][0]
        # Browser only sees the server-side proxy; the key never appears in the style.
        self.assertEqual(url, "http://127.0.0.1:8050/gtiles/landscape/{z}/{x}/{y}")
        self.assertNotIn("key=", url)
        self.assertEqual(calls[0][0], "https://tile.googleapis.com/v1/createSession")
        self.assertEqual(calls[0][1]["json"]["mapType"], "satellite")
        self.assertNotIn("mt1.google", url)
        tiles._sessions.clear()


if __name__ == "__main__":
    unittest.main()
