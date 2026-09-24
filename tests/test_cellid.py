"""Serving-tower identification: OpenCelliD pack, ECI/NCI handling, confidence, learned table, data pack script."""
import gzip
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from src import cellid, opencellid
from src.parser import parse_log
from src.replay import correlate, learn_from_session, session_from_document

FIXTURE = Path(__file__).parent/"fixtures"/"opencellid_fixture.csv"
ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("update_datapack", ROOT/"scripts"/"update_datapack.py")
update_datapack = importlib.util.module_from_spec(spec)
spec.loader.exec_module(update_datapack)


def tower(tid, station, lat, lon, techs=("4G", "5G")):
    return {"id": tid, "station": station, "operator": station.split(" ")[0], "techs": techs, "top_tech": techs[-1],
            "power": "medium", "type": "Outdoor", "adaptive": False, "permit": "", "limit": "", "lv95": f"LV{tid}",
            "lat": lat, "lon": lon}


TOWERS = [tower(0, "Swisscom ZH_A", 47.37810, 8.54015), tower(1, "Sunrise ZH_B", 47.37812, 8.54020),
          tower(2, "Swisscom ZH_C", 47.39500, 8.56000)]
LOG = """2026-09-24_10:00:00.000000+0000 ofono[2]: at-trce: > 
AT+QENG="servingcell"
2026-09-24_10:00:00.100000+0000 ofono[2]: at-trce: < 
+QENG: "servingcell","NOCONN","LTE","FDD",228,01,1A2B302,124,1850,3,5,5,1A2B,-82,-7,-58,23,20
2026-09-24_10:00:03.000000+0000 ofono[2]: at-trce: > 
AT+QENG="servingcell"
2026-09-24_10:00:03.100000+0000 ofono[2]: at-trce: < 
+QENG: "servingcell","NOCONN","LTE","FDD",228,01,1A2B302,124,1850,3,5,5,1A2B,-80,-7,-58,23,20
"""


def lte(mcc, mnc, eci_hex, pci=None, tac_hex=None, tech="4G"):
    return cellid.identity({"cellID": eci_hex, "pcid": pci, "tac": tac_hex, "earfcn": 1850, "rsrp": -85}, mcc, mnc, tech)


class CellIdTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.dbfile = Path(cls.tmp.name)/"cells.sqlite"
        cls.stats = opencellid.build_db([FIXTURE], cls.dbfile)
        cls.db = opencellid.CellDB(cls.dbfile)

    @classmethod
    def tearDownClass(cls):
        cls.db.close()
        for db in list(opencellid._cache.values()):
            db[1].close()
        opencellid._cache.clear()
        cls.tmp.cleanup()

    def setUp(self):
        self.learned = Path(self.tmp.name)/f"learned-{self._testMethodName}.json"
        self.env = mock.patch.dict(os.environ, {"CELLID_LEARNED_PATH": str(self.learned), "OPENCELLID_DB": str(self.dbfile)})
        self.env.start()

    def tearDown(self):
        self.env.stop()

    def test_import_formats_and_lookups(self):
        self.assertEqual(self.stats["rows"], 11)
        self.assertEqual(self.stats["skipped"], 1)  # malformed area
        self.assertEqual(self.stats["by_radio"], {"LTE": 8, "NR": 1, "UMTS": 1, "GSM": 1})
        self.assertEqual(len(self.db.enb_cells(228, 1, 107187)), 3)
        self.assertEqual(self.db.cells("LTE", 228, 1, 27439874)[0]["unit"], 124)
        self.assertEqual(self.db.cells("LTE", 228, 2, 27439874)[0]["area"], 1111)  # same ECI, other PLMN: separate
        headerless = Path(self.tmp.name)/"262.csv.gz"
        with gzip.open(headerless, "wt") as out:
            out.write("".join(FIXTURE.read_text().splitlines(True)[8:10]))
        self.assertEqual(len(list(opencellid.read_rows(headerless, {262}))), 2)
        real_style = Path(self.tmp.name)/"units.csv"  # real exports: unit -1/0 means "no PCI"
        real_style.write_text("LTE,228,1,1,256,-1,8.5,47.3,1,1,1,1,1,0\nLTE,228,1,1,257,0,8.5,47.3,1,1,1,1,1,0\n"
                              "UMTS,228,1,1,258,88,8.5,47.3,1,1,1,1,1,0\n")
        self.assertEqual([r["unit"] for r in opencellid.read_rows(real_style)], [None, None, 88])
        bad = Path(self.tmp.name)/"bad.csv"
        bad.write_text("<html>invalid token</html>\n")
        with self.assertRaises(ValueError):
            list(opencellid.read_rows(bad))

    def test_identity_eci_split_operators_and_nr(self):
        ident = lte("228", "01", "1A2B301", 123, "1A2B")
        self.assertEqual((ident["cell"], ident["enb"], ident["local"], ident["tac"]), (27439873, 107187, 1, 6699))
        self.assertEqual(ident["operator"], "Swisscom")
        self.assertEqual(lte("262", "03", "C35001")["operator"], "Telefónica (O2)")
        nr = lte("262", "03", "75BCD15", tech="5G")
        self.assertEqual((nr["radio"], nr["cell"], nr["gnb"], nr["enb"]), ("NR", 123456789, None, None))  # O2: length unknown
        self.assertEqual(lte("228", "01", "75BCD15", tech="5G")["gnb"], 123456789 >> 12)  # Swisscom: 24-bit (inferred)
        self.assertEqual(lte("262", "01", "75BCD15", tech="5G")["gnb"], 123456789 >> 8)   # Telekom: 28-bit (inferred)
        self.assertIsNone(cellid.identity({}, "228", "01", "4G"))  # no cell ID and no PCI
        self.assertIsNone(cellid.identity({"cellID": "1"}, None, None, "4G"))

    def test_switzerland_confidence_levels(self):
        ident = lte("228", "01", "1A2B302", 124, "1A2B")
        gps = (47.3790, 8.5410, "gps")
        high = cellid.identify(ident, gps, TOWERS, self.db)
        self.assertEqual(high["confidence"], "high")
        self.assertEqual((high["site"]["kind"], high["site"]["label"]), ("bakom", "Swisscom ZH_A"))  # Sunrise B ignored
        self.assertEqual(high["pci_state"], "match")
        self.assertTrue(any("BAKOM" in s for s in high["sources"]) and any("eNB 107187" in s for s in high["sources"]))
        self.assertLess(high["distance_km"], 0.2)
        self.assertEqual(cellid.identify(ident, None, TOWERS, self.db)["confidence"], "medium")  # no GPS
        self.assertEqual(cellid.identify(ident, (47.10, 8.54, "gps"), TOWERS, self.db)["confidence"], "low")  # 30 km off
        wrong_pci = cellid.identify(lte("228", "01", "1A2B302", 200, "1A2B"), gps, TOWERS, self.db)
        self.assertEqual((wrong_pci["confidence"], wrong_pci["pci_state"]), ("low", "mismatch"))
        crowded = TOWERS + [tower(3, "Swisscom ZH_D", 47.37830, 8.54000)]
        self.assertEqual(cellid.identify(ident, gps, crowded, self.db)["confidence"], "medium")  # ambiguous snap
        demo = cellid.identify(ident, gps, TOWERS, self.db, synthetic=True)
        self.assertTrue(demo["demo"] and "SYNTHETIC" in demo["reasons"][0])

    def test_nr_gnb_cluster_when_length_configured(self):
        # NR cell 123456789 in the fixture (228-01): 24-bit gNB → cluster of NR cells sharing NCI >> 12
        result = cellid.identify(lte("228", "01", "75BCD15", tech="5G"), (47.3790, 8.5410, "gps"), TOWERS, self.db)
        self.assertEqual(result["cluster"]["name"], f"gNB {123456789 >> 12}")
        self.assertTrue(any("24-bit gNB assumed" in s for s in result["sources"]))
        self.assertEqual(result["site"]["label"], "Swisscom ZH_A")

    def test_germany_uses_enb_cluster_as_site(self):
        result = cellid.identify(lte("262", "01", "C35002", 11, "4D2"), (52.5205, 13.4060, "gps"), [], self.db)
        self.assertEqual(result["confidence"], "high")
        self.assertEqual(result["site"]["kind"], "ocid-enb")
        self.assertIn("eNB 50000", result["site"]["label"])
        self.assertTrue(any("Germany" in r for r in result["reasons"]))

    def test_none_and_pci_only_fallback(self):
        missing = cellid.identify(lte("228", "01", "FFFFF01", 1), (47.37, 8.54, "gps"), TOWERS, self.db)
        self.assertEqual((missing["confidence"], missing["site"]), ("none", None))
        with mock.patch.dict(os.environ, {"OPENCELLID_DB": str(Path(self.tmp.name)/"absent.sqlite")}):
            nopack = cellid.identify(lte("228", "01", "1A2B302", 124), None, TOWERS)
        self.assertEqual(nopack["confidence"], "none")
        self.assertTrue(any("not installed" in r for r in nopack["reasons"]))
        pci_only = cellid.identify(cellid.identity({"pcid": 77}, "262", "01", "4G"), (52.531, 13.411, "gps"), [], self.db)
        self.assertEqual(pci_only["confidence"], "low")  # PCI is not unique: never better than LOW
        self.assertIn("OpenCelliD PCI-near-GPS (weak)", pci_only["sources"])

    def test_learned_table_rsrp_weighting_dedupe_and_preference(self):
        nr = lte("228", "01", "ABCDEF1", tech="5G")  # not in OpenCelliD
        strong, weak = dict(nr, rsrp=-70), dict(nr, rsrp=-110)
        samples = [(strong, 47.3780, 8.5400, "2026-09-24T10:00:00+00:00")] * 3 + [(weak, 47.3880, 8.5500, "2026-09-24T10:01:00+00:00")] * 3
        self.assertEqual(cellid.learn(samples[:4], "capture-1"), 4)
        self.assertIsNone(cellid.learned_estimate(nr))  # 4 < LEARNED_MIN
        self.assertEqual(cellid.learn(samples[:4], "capture-1"), 0)  # same capture never counted twice
        self.assertEqual(cellid.learn(samples[4:], "capture-2"), 2)
        estimate = cellid.learned_estimate(nr)
        self.assertEqual(estimate["n"], 6)
        self.assertLess(abs(estimate["lat"] - 47.3780), 0.001)  # pulled towards the strong samples
        result = cellid.identify(nr, (47.3785, 8.5405, "gps"), TOWERS, self.db)
        self.assertEqual(result["sources"][0], "learned table (6 GPS samples)")
        self.assertEqual(result["site"]["label"], "Swisscom ZH_A")
        self.assertEqual(result["confidence"], "high")

    def test_session_correlate_learns_and_positions_from_cell(self):
        document = parse_log(LOG, "real.log")
        document["gps"] = [{"timestamp_iso": "2026-09-24T10:00:00+00:00", "lat": 47.3790, "lon": 8.5410},
                           {"timestamp_iso": "2026-09-24T10:00:03+00:00", "lat": 47.3791, "lon": 8.5411}]
        session = session_from_document(document, "real.json")
        info = correlate(session, ["QENG"], 0, TOWERS)
        self.assertEqual(info["tower"]["confidence"], "high")
        self.assertEqual(info["tower"]["site"]["label"], "Swisscom ZH_A")
        self.assertEqual(learn_from_session(session), 2)
        self.assertEqual(learn_from_session(session), 0)
        self.assertEqual(len(json.loads(self.learned.read_text())["cells"]), 1)
        no_gps = session_from_document(parse_log(LOG, "nogps.log"), "nogps.log")
        info = correlate(no_gps, ["QENG"], 0, TOWERS)
        self.assertEqual(info["position"][2], "cell")  # estimated from the eNB centroid, labelled
        self.assertEqual(info["tower"]["confidence"], "medium")
        self.assertEqual(info["confidence"], "none")  # proximity ranking from a cell position is circular
        self.assertEqual(learn_from_session(no_gps), 0)


class DataPackTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)/"opencellid"
        self.logs = []

    def tearDown(self):
        self.tmp.cleanup()

    def fake_fetch(self, payload):
        calls = []

        def fetch(url, dest):
            calls.append(url)
            Path(dest).write_bytes(payload)
        return fetch, calls

    def test_no_token_no_download_and_manual_import(self):
        fetch, calls = self.fake_fetch(b"")
        manifest, errors = update_datapack.run([228], None, self.dir, fetch=fetch, log=self.logs.append)
        self.assertEqual(calls, [])
        self.assertIn("OPENCELLID_API_KEY is not set", errors[0])
        manifest, errors = update_datapack.run([228, 262], None, self.dir, from_files={"228": FIXTURE, "262": FIXTURE},
                                               fetch=fetch, log=self.logs.append)
        self.assertEqual((errors, calls), ([], []))
        source = manifest["sources"]["opencellid"]
        self.assertEqual(source["license"], "CC BY-SA 4.0")
        self.assertIn("<TOKEN>", source["url_pattern"])
        self.assertEqual(len(source["files"]["228"]["sha256"]), 64)
        self.assertEqual(manifest["db"]["rows"], 22)  # both files hold the full 11-row fixture
        self.assertIn("bakom", manifest["sources"])

    def test_download_guard_freshness_and_redaction(self):
        rows = FIXTURE.read_text().splitlines(True)
        good = gzip.compress("".join(rows[1:8]).encode())
        fetch, calls = self.fake_fetch(good)
        _, errors = update_datapack.run([228], "SECRET-TOKEN", self.dir, fetch=fetch, log=self.logs.append)
        self.assertEqual((errors, len(calls)), ([], 1))
        self.assertIn("token=SECRET-TOKEN&type=mcc&file=228.csv.gz", calls[0])
        update_datapack.run([228], "SECRET-TOKEN", self.dir, fetch=fetch, log=self.logs.append)
        self.assertEqual(len(calls), 1)  # fresh file: not downloaded again
        update_datapack.run([228], "SECRET-TOKEN", self.dir, force=True, fetch=fetch, log=self.logs.append)
        _, errors = update_datapack.run([228], "SECRET-TOKEN", self.dir, force=True, fetch=fetch, log=self.logs.append)
        self.assertEqual(len(calls), 2)  # third download within 24 h refused, even with --force
        self.assertIn("limit 2/day", errors[0])
        html_fetch, _ = self.fake_fetch(b"Error: token SECRET-TOKEN is invalid")
        with self.assertRaises(RuntimeError) as caught:
            update_datapack.download(262, "SECRET-TOKEN", self.dir, html_fetch, log=self.logs.append)
        self.assertNotIn("SECRET-TOKEN", str(caught.exception))
        self.assertNotIn("SECRET-TOKEN", "".join(self.logs))
        self.assertTrue((self.dir/"228.csv.gz").exists() and not (self.dir/"262.csv.gz").exists())


if __name__ == "__main__":
    unittest.main()
