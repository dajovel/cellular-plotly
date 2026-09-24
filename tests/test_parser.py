import json
from pathlib import Path
import subprocess
import sys
import unittest

from src.parser import parse_log


ROOT = Path(__file__).resolve().parents[1]
HEADER = "2022-09-15_00:39:42.600000-0700 ofono[22]: at-trce: "


class ParserTests(unittest.TestCase):
    def test_golden(self):
        text = (ROOT / "samples/golden.ofono.log").read_text()
        parsed = parse_log(text, "samples/golden.ofono.log")
        self.assertEqual(parsed, json.loads((ROOT / "samples/golden.parsed.json").read_text()))
        self.assertEqual(len(parsed["by_command"]["XCMIEXTI"]), 3)
        qeng = parsed["by_command"]["QENG"]
        self.assertEqual(len(qeng), 7)
        serving = qeng[1]
        self.assertEqual(serving["fields"]["mnc"], "01")
        self.assertEqual(serving["fields"]["cellID"], "1A2B3C4")
        self.assertEqual(serving["fields"]["rsrp"], -95)
        self.assertEqual(serving["unmapped_values"], [{"index": 18, "value": "100"}, {"index": 19, "value": "-8.5"}])
        self.assertEqual(qeng[4]["fields"], {"cell_type": "neighbourcell intra", "rat": "LTE", "earfcn": 1850, "pcid": 11})
        self.assertEqual(qeng[6]["request_sequence"], qeng[3]["sequence"])
        events = sorted((e for group in parsed["by_command"].values() for e in group), key=lambda e: e["sequence"])
        self.assertEqual("".join(e["raw_line"] for e in events), text)
        self.assertTrue(events[0]["timestamp_iso"].endswith("-07:01"))

    def test_physical_and_escaped_framing(self):
        for separator in ("\n", "\r\n", r"\r\n", r"\n", ""):
            raw = HEADER + "< " + separator + '+XCMIEXTI: LTE SCELL 47,22,31,2850,349' + separator
            event = parse_log(raw)["by_command"]["XCMIEXTI"][0]
            self.assertEqual(event["raw_line"], raw)
            self.assertEqual(event["tokens"], ["47", "22", "31", "2850", "349"])

    def test_duplicate_times_and_unsolicited_correlation(self):
        text = "\n".join(HEADER + line for line in (
            '> AT+QENG="servingcell"', '< +XCMIEXTI: LTE SCELL 1,2,3,4,5',
            '< +QENG: "servingcell","SEARCH"', '< OK', '< OK'))
        parsed = parse_log(text)
        self.assertNotIn("request_sequence", parsed["by_command"]["XCMIEXTI"][0])
        self.assertEqual(parsed["by_command"]["QENG"][2]["request_sequence"], 0)
        self.assertIsNone(parsed["by_command"]["__unassociated__"][0]["request_sequence"])

    def test_missing_invalid_and_unknown(self):
        payload = '+QENG: "servingcell","NOCONN","LTE","FDD",228,01,1A2B,123,1850,3,5,5,1A2B,-,-12'
        event = parse_log(HEADER + "< " + payload)["by_command"]["QENG"][0]
        self.assertIsNone(event["fields"]["rsrp"])
        self.assertIn("truncated_servingcell", event["warnings"])
        event = parse_log(HEADER + "< " + payload.replace(",-,-12", ",bad,-12"))["by_command"]["QENG"][0]
        self.assertNotIn("rsrp", event["fields"])
        self.assertEqual(event["unmapped_values"][0], {"index": 13, "value": "bad"})
        self.assertEqual(parse_log("other log\n")["unparsed"][0]["raw_line"], "other log\n")
        event = parse_log(HEADER + '< +QENG: "unterminated')["by_command"]["QENG"][0]
        self.assertIn("invalid_csv", event["warnings"])

    def test_cli_stdout_and_error(self):
        result = subprocess.run([sys.executable, "-m", "src", "samples/golden.ofono.log"], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["schema_version"], "1.0")
        result = subprocess.run([sys.executable, "-m", "src", "missing.log"], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(result.returncode, 1)
        self.assertIn("error:", result.stderr)


if __name__ == "__main__":
    unittest.main()
