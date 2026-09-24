"""Deterministic manual-format synthetic LTE fixture; no modem/GPS access."""

import argparse
from datetime import datetime, timedelta, timezone
import json
import math
from pathlib import Path

from .parser import parse_log


def generate():
    metadata = {"synthetic": True, "generator": "cellular-plotly-dense-v1",
                "cadence_seconds": 3, "duration_seconds": 300, "measurement_ticks": 101,
                "positions": "synthetic demo_route only; no GPS AT commands, no GPS claimed",
                # Fake route over REAL BAKOM tower geography so the viewer can demo
                # proximity matching. It is not a measurement and never labelled GPS.
                "demo_route": {"synthetic": True,
                               "description": "Fake route along the Zurich HB-Schlieren rail line (about 7.5 km in 5 min)",
                               "waypoints": [[47.3779, 8.5403], [47.3853, 8.5170], [47.3913, 8.4889], [47.3990, 8.4470]]},
                "manual": "EC2x/EC9x/EG2x-G/EM05 V2.0 sections 6.1, 6.2, 6.3, 6.9, 6.17, 10.1, 10.14"}
    lines = ["# cellular-plotly-metadata: " + json.dumps(metadata, sort_keys=True) + "\n"]
    start = datetime(2026, 9, 24, 10, tzinfo=timezone.utc)
    cells = [(1850, 123, "1A2B301", 3), (1850, 11, "1A2B302", 3), (3050, 22, "1A2B303", 7)]
    for tick in range(101):
        stamp = (start + timedelta(seconds=3*tick)).strftime("%Y-%m-%d_%H:%M:%S.%f%z")

        def emit(direction, payload):
            lines.append(f"{stamp} ofono[2]: at-trce: {direction} \n{payload}\n")

        def transaction(command, responses):
            emit(">", command)
            for response in responses:
                emit("<", response)
            emit("<", "OK")

        # Correlated, smoothly changing scenarios, not measured RF propagation.
        powers = [round(-82-0.35*tick+2*math.sin(tick/5)),
                  round(-87-0.40*abs(tick-48)+2*math.sin(tick/6)),
                  round(-115+0.32*tick+2*math.cos(tick/7))]
        active = max(range(3), key=lambda index: powers[index])

        def metrics(index):
            power = powers[index]
            rsrq = round(-7-max(0, -90-power)*0.22 + math.sin(tick/9+index))
            rssi = power+24
            sinr = max(-10, min(28, round(22-max(0, -82-power)*0.8+math.cos(tick/7))))
            return power, rsrq, rssi, sinr

        earfcn, pci, cellid, band = cells[active]
        rsrp, rsrq, rssi, sinr = metrics(active)
        transaction('AT+QENG="servingcell"', [f'+QENG: "servingcell","NOCONN","LTE","FDD",228,01,{cellid},{pci},{earfcn},{band},5,5,1A2B,{rsrp},{rsrq},{rssi},{sinr},20'])
        neighbors = []
        for index, (frequency, neighbor_pci, _, _) in enumerate(cells):
            if index == active:
                continue
            p, q, r, s = metrics(index)
            if frequency == earfcn:
                neighbors.append(f'+QENG: "neighbourcell intra","LTE",{frequency},{neighbor_pci},{q},{p},{r},{s},20,7,16,6,44')
            else:
                neighbors.append(f'+QENG: "neighbourcell inter","LTE",{frequency},{neighbor_pci},{q},{p},{r},{s},20,5,10,6')
        transaction('AT+QENG="neighbourcell"', neighbors)
        transaction("AT+CSQ", [f"+CSQ: {max(0, min(31, round((rssi+113)/2)))},99"])
        if tick % 5 == 0:
            transaction("AT+QNWINFO", [f'+QNWINFO: "FDD LTE","22801","LTE BAND {band}",{earfcn}'])
            transaction("AT+CEREG?", [f'+CEREG: 2,1,"1A2B","{cellid}",7'])
        if tick % 10 == 0:
            transaction("AT+COPS?", ['+COPS: 0,2,"22801",7'])
            transaction("AT+CREG?", ['+CREG: 0,1'])
            transaction("AT+CGATT?", ['+CGATT: 1'])
    text = "".join(lines)
    return text, parse_log(text, source="samples/dense_5min.ofono.log")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=Path(__file__).resolve().parents[1]/"samples")
    args = parser.parse_args()
    args.output_dir.mkdir(parents=True, exist_ok=True)
    text, parsed = generate()
    (args.output_dir/"dense_5min.ofono.log").write_text(text, encoding="utf-8")
    (args.output_dir/"dense_5min.parsed.json").write_text(json.dumps(parsed, indent=2)+"\n", encoding="utf-8")
    print(f"101 synthetic ticks / 300 seconds / {sum(map(len, parsed['by_command'].values()))} events → {args.output_dir}")


if __name__ == "__main__":
    main()
