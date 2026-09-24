"""Upload boundary, replay frames, device positions and the BAKOM correlation map."""

import base64
import binascii
from bisect import bisect_right
from datetime import datetime, timedelta, timezone
from html import escape
import json
import math
from pathlib import Path

import plotly.graph_objects as go
from plotly.subplots import make_subplots

from .dashboard import (COLORS, events_from_document, instant,
                        metric_text, numeric, qeng_cells, quality, time_values)
from . import cellid
from .parser import parse_log
from .tiles import style as tiles_style
from .towers import (OPERATORS, POWER_SIZE, TECH_COLORS, compatible, load_towers, match,
                     plmn, serving_tech, tower_hover)

MAX_UPLOAD = 12 * 1024 * 1024
GPS_MAX_AGE_S = 30
# Fallback synthetic trail (rail line Zürich HB → Hardbrücke → Altstetten → Schlieren).
# Used ONLY when a capture has no GPS and no generator route; always labelled synthetic.
FALLBACK_ROUTE = [[47.3779, 8.5403], [47.3853, 8.5170], [47.3913, 8.4889], [47.3990, 8.4470]]
POSITION_LABEL = {"gps": "GPS (capture)", "demo": "SYNTHETIC demo route",
                  "synthetic": "SYNTHETIC trail · no GPS in capture", "cell": "position from cell (no GPS)"}
TECH_ORDER = ("5G", "4G", "3G", "2G")
TOWER_MODES = ("all", "compatible", "off")
# Fixed trace indices so Dash can patch only the per-frame layers.
T_CAND_OUT, T_CAND_IN, T_TRAIL, T_LINK, T_BEST_OUT, T_BEST, T_SEL_OUT, T_SEL_IN, T_DEVICE = range(4, 13)
DYNAMIC = range(4, 13)


# ---------------------------------------------------------------- sessions

def _gps_fixes(document):
    fixes = document.get("gps", [])
    if not isinstance(fixes, list):
        raise ValueError("gps must be an array of {timestamp_iso, lat, lon}")
    clean = []
    for fix in fixes:
        if not isinstance(fix, dict):
            raise ValueError("gps entries must be objects")
        at = instant(fix)
        lat, lon = fix.get("lat"), fix.get("lon")
        if at is None or not numeric(lat) or not numeric(lon) or not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise ValueError("gps entries need a timezone-aware timestamp_iso and numeric lat/lon")
        clean.append([at.isoformat(), float(lat), float(lon)])
    return sorted(clean)


def _demo_route(metadata):
    route = metadata.get("demo_route")
    if not isinstance(route, dict) or route.get("synthetic") is not True:
        return None
    points = route.get("waypoints")
    if (isinstance(points, list) and len(points) >= 2 and
            all(isinstance(p, list) and len(p) == 2 and all(numeric(v) for v in p) for p in points)):
        return points
    return None


def session_from_document(document, name):
    events = events_from_document(document)
    if not events or not time_values(events):
        raise ValueError("No timestamped events found. Use a recorded ofono .log or SCHEMA.md JSON.")
    metadata = document.get("metadata", {}) if "by_command" in document else {}
    if not isinstance(metadata, dict):
        raise ValueError("metadata must be an object")
    gps = _gps_fixes(document) if "by_command" in document else []
    return {"name": Path(name).name, "events": events, "synthetic": metadata.get("synthetic") is True,
            "metadata": metadata, "gps": gps, "demo_route": _demo_route(metadata)}


def read_session(path):
    path = Path(path)
    return session_from_document(json.loads(path.read_text(encoding="utf-8")), path.name)


def decode_upload(contents, filename):
    if not isinstance(contents, str) or len(contents) > MAX_UPLOAD * 4 // 3 + 1024:
        raise ValueError("Upload limit is 12 MiB.")
    try:
        header, encoded = contents.split(",", 1)
        if ";base64" not in header:
            raise ValueError("Expected a base64 file upload")
        data = base64.b64decode(encoded, validate=True)
        if len(data) > MAX_UPLOAD:
            raise ValueError("Upload limit is 12 MiB.")
        text = data.decode("utf-8-sig")
    except (UnicodeError, binascii.Error) as exc:
        raise ValueError("Upload must be valid UTF-8 text.") from exc
    suffix = Path(filename or "").suffix.lower()
    if suffix == ".log":
        document = parse_log(text, source=Path(filename).name)
    elif suffix == ".json":
        document = json.loads(text)
    else:
        raise ValueError("Choose a .log or .json file.")
    return session_from_document(document, filename)


# ---------------------------------------------------------------- frames

def replay_times(events):
    # Serving measurement instants are frame starts; else every event instant.
    serving = [e for e in qeng_cells(events) if e["fields"].get("cell_type") == "servingcell"]
    return time_values(serving) or time_values(events)


def _frame_end(events, times, index):
    return times[index+1] if index+1 < len(times) else max(time_values(events))+timedelta(microseconds=1)


def frame_events(events, times, index, commands):
    if not times:
        return []
    index = max(0, min(index, len(times)-1))
    start, end = times[index], _frame_end(events, times, index)
    return [e for e in events if e["command"] in (commands or []) and
            (at := instant(e)) is not None and start <= at < end]


def frame_of(times, at):
    return max(0, bisect_right(times, at)-1)


def physical_key(event):
    f = event["fields"]
    return str(f.get("rat", "")), str(f.get("earfcn", "")), str(f.get("pcid", ""))


def frame_cells(events):
    latest = {}
    for event in qeng_cells(events):
        latest[physical_key(event)] = event
    return list(latest.values())


def serving_by_frame(events, times):
    result = [None]*len(times)
    for event in qeng_cells(events):
        at = instant(event)
        if event["fields"].get("cell_type") == "servingcell" and at is not None and times:
            result[frame_of(times, at)] = event
    return result


def handovers(events, times):
    """Frame indices where the serving (RAT, EARFCN, PCI) differs from the previous serving frame."""
    changes, previous = [], None
    for index, event in enumerate(serving_by_frame(events, times)):
        if event is None:
            continue
        key = physical_key(event)
        if previous is not None and key != previous:
            changes.append(index)
        previous = key
    return changes


# ---------------------------------------------------------------- positions

def _along(points, progress):
    lengths = [math.dist(a, b) for a, b in zip(points, points[1:])]
    target, total = progress*sum(lengths), 0.0
    for (a, b), length in zip(zip(points, points[1:]), lengths):
        if total+length >= target and length:
            t = (target-total)/length
            return a[0]+(b[0]-a[0])*t, a[1]+(b[1]-a[1])*t
        total += length
    return tuple(points[-1])


def device_position(session, times, index):
    """(lat, lon, source) or None. source ∈ gps | demo | synthetic."""
    if session.get("gps"):
        at = times[index]
        stamps = [datetime.fromisoformat(fix[0]).astimezone(timezone.utc) for fix in session["gps"]]
        best = min(range(len(stamps)), key=lambda i: abs((stamps[i]-at).total_seconds()))
        if abs((stamps[best]-at).total_seconds()) > GPS_MAX_AGE_S:
            return None
        return session["gps"][best][1], session["gps"][best][2], "gps"
    route, source = (session.get("demo_route"), "demo") if session.get("demo_route") else (FALLBACK_ROUTE, "synthetic")
    lat, lon = _along(route, index/max(1, len(times)-1))
    return lat, lon, source


def position_source(session):
    return "gps" if session.get("gps") else "demo" if session.get("demo_route") else "synthetic"


def cell_position(session, serving, history=()):
    """(lat, lon, 'cell') from the serving cell's learned/OpenCelliD anchor for captures without GPS."""
    if serving is None or session.get("gps") or session.get("demo_route"):
        return None
    mcc, mnc = plmn(serving, history)
    ident = cellid.identity(serving["fields"], mcc, mnc, serving_tech(serving, history))
    estimate = cellid.identify(ident, None, (), synthetic=session.get("synthetic"))["estimate"] if ident else None
    return (estimate["lat"], estimate["lon"], "cell") if estimate else None


def frame_position(session, times, index, serving=None, history=()):
    """GPS / demo route as before; without GPS prefer the cell estimate over the synthetic trail."""
    position = device_position(session, times, index)
    if position is not None and position[2] == "synthetic":
        return cell_position(session, serving, history) or position
    return position


def learn_from_session(session):
    """Feed GPS-tagged serving samples of a REAL capture into data/learned_cells.json (once per capture)."""
    if session.get("synthetic") or not session.get("gps"):
        return 0
    events = session["events"]
    times = replay_times(events)
    history = [e for e in events if e.get("kind") == "response"]
    samples = []
    for event in qeng_cells(events):
        at = instant(event)
        if event["fields"].get("cell_type") != "servingcell" or at is None:
            continue
        position = device_position(session, times, frame_of(times, at))
        if not position or position[2] != "gps":
            continue
        mcc, mnc = plmn(event, history)
        ident = cellid.identity(event["fields"], mcc, mnc, serving_tech(event, history))
        if ident and ident["cell"] is not None:
            samples.append((ident, position[0], position[1], at.isoformat()))
    return cellid.learn(samples, cellid.session_fingerprint(events)) if samples else 0


def session_plmn(events):
    serving = next((e for e in qeng_cells(events) if e["fields"].get("cell_type") == "servingcell"), None)
    return plmn(serving, [e for e in events if e.get("kind") == "response"])


# ---------------------------------------------------------------- correlation

def correlate(session, commands, cursor, towers):
    """Everything the map and inspector need for one frame."""
    events = session["events"]
    times = replay_times(events)
    index = max(0, min(int(cursor or 0), len(times)-1))
    current = frame_events(events, times, index, commands)
    cells = frame_cells(current)
    serving = next((e for e in cells if e["fields"].get("cell_type") == "servingcell"), None)
    end = _frame_end(events, times, index)
    history = [e for e in events if e.get("kind") == "response" and e["command"] in (commands or [])
               and (at := instant(e)) is not None and at < end][::-1]
    mcc, mnc = plmn(serving, history)
    operator = OPERATORS.get((mcc, mnc))
    tech = serving_tech(serving, history)
    position = frame_position(session, times, index, serving, history)
    ident = cellid.identity(serving["fields"], mcc, mnc, tech) if serving else None
    tower = cellid.identify(ident, position, towers, synthetic=session.get("synthetic"))
    result = match(towers, position, operator, tech) if serving else {
        "candidates": [], "best": None, "confidence": "none",
        "reasons": ["No serving-cell observation in this frame (check the command filter)."]}
    return {"index": index, "time": times[index], "rows": current, "cells": cells, "serving": serving,
            "mcc": mcc, "mnc": mnc, "operator": operator, "tech": tech, "position": position, "tower": tower, **result}


# ---------------------------------------------------------------- map

def map_style(basemap):
    return tiles_style(basemap)[0]


def _trace(name, lat=(), lon=(), **kw):
    return {"type": "scattermap", "name": name, "lat": list(lat), "lon": list(lon), "showlegend": False, **kw}


def tower_traces(towers, mode="all", operator=None, tech=None, overview=False):
    """Four static layers (5G/4G/3G/2G by highest listed tech); empty when off."""
    groups = {t: [] for t in TECH_ORDER}
    if mode != "off":
        for tower in towers:
            if mode == "all" or compatible(tower, operator, tech):
                groups[tower["top_tech"]].append(tower)
    traces = []
    for tech_name in TECH_ORDER:
        rows = groups[tech_name]
        traces.append(_trace(f"BAKOM {tech_name}", [t["lat"] for t in rows], [t["lon"] for t in rows], mode="markers",
            marker={"size": 3 if overview else [POWER_SIZE[t["power"]]+2 for t in rows],
                    "color": TECH_COLORS[tech_name], "opacity": .75 if overview else .85},
            customdata=[["tower", t["id"]] for t in rows], text=[tower_hover(t) for t in rows],
            hovertemplate="%{text}<extra>BAKOM</extra>"))
    return traces


def dynamic_traces(session, info, towers, commands, bounds, trail=20, selected_tower=None):
    events = session["events"]
    times = replay_times(events)
    lo = max(0, min(int(bounds[0]), len(times)-1))
    index = info["index"]
    serving = serving_by_frame([e for e in events if e["command"] in (commands or [])], times)
    trail_rows = []
    for i in range(max(lo, index-int(trail)+1) if trail else index, index+1):
        position = frame_position(session, times, i, serving[i])
        if position and serving[i] is not None:
            trail_rows.append((i, position, serving[i]["fields"]))
    position = info["position"]
    source_label = POSITION_LABEL[position[2] if position else position_source(session)]
    candidates, best = info["candidates"], info["best"]
    # Connected tower (cell-ID identification) wins over the proximity best guess when available.
    tower = info.get("tower") or {}
    site = tower.get("site") if tower.get("confidence", "none") != "none" else None
    mark = {"lat": site["lat"], "lon": site["lon"], "id": site.get("id")} if site else best
    traces = [
        _trace("Candidates ring", [c["lat"] for c in candidates], [c["lon"] for c in candidates], mode="markers",
               marker={"size": 17, "color": "#11161c"}, hoverinfo="skip"),
        _trace("Candidates", [c["lat"] for c in candidates], [c["lon"] for c in candidates], mode="markers",
               marker={"size": 11, "color": "#f4f7fa"}, customdata=[["tower", c["id"]] for c in candidates],
               text=[f"#{r+1} candidate · {c['distance_km']*1000:.0f} m<br>{tower_hover(c)}" for r, c in enumerate(candidates)],
               hovertemplate="%{text}<extra>candidate</extra>"),
        _trace("Device trail", [p[0] for _, p, _ in trail_rows], [p[1] for _, p, _ in trail_rows], mode="lines+markers",
               line={"color": "#34414f", "width": 2},
               marker={"size": 9, "color": [COLORS[quality(f.get("rsrp"))] for _, _, f in trail_rows]},
               customdata=[["frame", i] for i, _, _ in trail_rows],
               text=[f"{times[i].strftime('%H:%M:%S')} · PCI {f.get('pcid', '—')} · RSRP {metric_text(f, 'rsrp', ' dBm')}"
                     f"<br>{source_label}" for i, _, f in trail_rows],
               hovertemplate="%{text}<extra>frame</extra>"),
        _trace("Serving link", *(([position[0], mark["lat"]], [position[1], mark["lon"]]) if mark and position else ((), ())),
               mode="lines", line={"color": "#11161c", "width": 2}, hoverinfo="skip"),
        _trace("Best ring", *(([mark["lat"]], [mark["lon"]]) if mark else ((), ())), mode="markers",
               marker={"size": 30, "color": "#11161c"}, hoverinfo="skip"),
    ]
    rsrp_color = COLORS[quality(info["serving"]["fields"].get("rsrp"))] if info["serving"] else COLORS["Unavailable"]
    if site:
        hover = [f"Connected tower · {tower['confidence'].upper()}{' (DEMO)' if tower.get('demo') else ''}<br>{escape(site['label'])}"
                 f"<br>{escape(' · '.join(tower['sources']))}"]
    else:
        hover = [f"Best-guess serving site ({info['confidence']} confidence)<br>{best['distance_km']*1000:.0f} m · "
                 + tower_hover(best)] if best else []
    traces.append(_trace("Best-guess serving site", *(([mark["lat"]], [mark["lon"]]) if mark else ((), ())),
        mode="markers", marker={"size": 22, "color": rsrp_color},
        customdata=[["tower", mark["id"]]] if mark and mark.get("id") is not None else [],
        hovertext=hover, hovertemplate="%{hovertext}<extra>serving</extra>"))
    selected = towers[selected_tower] if selected_tower is not None and 0 <= selected_tower < len(towers) else None
    sel = ([selected["lat"]], [selected["lon"]]) if selected else ((), ())
    traces.append(_trace("Selected ring", *sel, mode="markers", marker={"size": 26, "color": "#ff2d95"}, hoverinfo="skip"))
    traces.append(_trace("Selected site", *sel, mode="markers", marker={"size": 12, "color": TECH_COLORS[selected["top_tech"]] if selected else "#fff"},
        customdata=[["tower", selected["id"]]] if selected else [], text=[tower_hover(selected)] if selected else [],
        hovertemplate="%{text}<extra>selected</extra>"))
    traces.append(_trace("Device", *(([position[0]], [position[1]]) if position else ((), ())), mode="markers",
        marker={"size": 13, "color": "#0b0f14"}, customdata=[["frame", index]] if position else [],
        text=[f"Device · {source_label}"] if position else [], hovertemplate="%{text}<extra></extra>"))
    return traces


def annotations(info, commands):
    if info["position"] is None:
        return [{"text": "No device position for this frame (no GPS fix ±30 s) — towers cannot be ranked",
                 "xref": "paper", "yref": "paper", "x": .5, "y": .97, "showarrow": False,
                 "bgcolor": "#11161c", "font": {"color": "#f4f7fa"}, "borderpad": 6}]
    if not info["cells"]:
        return [{"text": "No QENG observations in this frame", "xref": "paper", "yref": "paper", "x": .5, "y": .97,
                 "showarrow": False, "bgcolor": "#11161c", "font": {"color": "#f4f7fa"}, "borderpad": 6}]
    return []


def scene(session, commands, bounds, cursor, trail=20, basemap="osm", tower_mode="all",
          selected_tower=None, towers=None):
    """Full map figure. Returns (figure, frame rows, frame cells, frame index, correlation)."""
    towers = load_towers()[0] if towers is None else towers
    times = replay_times(session["events"])
    lo, hi = (max(0, min(int(i), len(times)-1)) for i in bounds)
    cursor = max(lo, min(int(cursor or 0), hi))
    info = correlate(session, commands, cursor, towers)
    mcc, mnc = session_plmn(session["events"])
    base = tower_traces(towers, tower_mode, OPERATORS.get((mcc, mnc)), info["tech"])
    fig = go.Figure(data=base+dynamic_traces(session, info, towers, commands, [lo, hi], trail, selected_tower))
    center = info["position"] or (46.8, 8.23)
    fig.update_layout(map={"style": map_style(basemap), "center": {"lat": center[0], "lon": center[1]},
                           "zoom": 13.2 if info["position"] else 7},
                      margin={"l": 0, "r": 0, "t": 0, "b": 0}, showlegend=False, autosize=True,
                      paper_bgcolor="rgba(0,0,0,0)", uirevision=session["name"], clickmode="event",
                      annotations=annotations(info, commands), font={"family": "Menlo, monospace", "size": 11})
    return fig, info["rows"], info["cells"], cursor, info


# ---------------------------------------------------------------- charts

def utc_text(at):
    # Plotly date axes are naive; always hand them UTC wall-clock strings.
    return at.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")


def signal_chart(session, commands, bounds, cursor):
    """RSRP/RSRQ/SINR per physical cell; markers coloured by that sample's RSRP class."""
    events = session["events"]
    times = replay_times(events)
    lo, hi = (max(0, min(int(v), len(times)-1)) for v in bounds)
    chart = make_subplots(rows=1, cols=3, subplot_titles=("RSRP dBm", "RSRQ dB", "SINR (reported)"), horizontal_spacing=.06)
    if "QENG" in (commands or []):
        groups = {}
        end = _frame_end(events, times, hi)
        for event in qeng_cells(events):
            at = instant(event)
            if at is not None and times[lo] <= at < end:
                groups.setdefault(physical_key(event), []).append(event)
        dashes = ["solid", "dot", "dash", "dashdot", "longdash"]
        for i, (key, rows) in enumerate(sorted(groups.items())):
            rows.sort(key=instant)
            for col, metric in enumerate(("rsrp", "rsrq", "sinr"), 1):
                chart.add_trace(go.Scatter(
                    x=[utc_text(instant(e)) for e in rows],
                    y=[e["fields"].get(metric) if numeric(e["fields"].get(metric)) else None for e in rows],
                    mode="lines+markers", connectgaps=False, name=f"{key[0]} {key[1]}/{key[2]}",
                    line={"color": "#5b6b7c", "width": 1, "dash": dashes[i % len(dashes)]},
                    marker={"size": 5, "color": [COLORS[quality(e["fields"].get("rsrp"))] for e in rows]},
                    customdata=[["frame", frame_of(times, instant(e)), e["sequence"]] for e in rows],
                    legendgroup=str(key), showlegend=col == 1,
                    hovertemplate=f"EARFCN {escape(key[1])} PCI {escape(key[2])}<br>%{{x|%H:%M:%S}} · %{{y}}<extra></extra>"),
                    row=1, col=col)
    for low, high, name in ((-90, -44, "Strong"), (-105, -90, "Moderate"), (-140, -105, "Weak")):
        chart.add_hrect(y0=low, y1=high, fillcolor=COLORS[name], opacity=.07, line_width=0, row=1, col=1)
    chart.update_xaxes(tickformat="%H:%M:%S", nticks=4, showgrid=False, color="#8a97a6")
    chart.update_yaxes(gridcolor="#26303b", zeroline=False, color="#8a97a6")
    chart.update_yaxes(range=[-130, -60], row=1, col=1)
    at = utc_text(times[max(lo, min(cursor, hi))])
    for col in range(1, 4):
        chart.add_vline(x=at, line_width=1, line_color="#ff2d95", row=1, col=col)
    chart.update_layout(margin={"l": 40, "r": 10, "t": 22, "b": 26}, autosize=True, paper_bgcolor="rgba(0,0,0,0)",
                        plot_bgcolor="rgba(0,0,0,0)", legend={"orientation": "h", "y": -.18, "font": {"size": 10}},
                        font={"family": "Menlo, monospace", "size": 10, "color": "#c9d3dd"}, uirevision=session["name"],
                        clickmode="event", hovermode="closest")
    chart.update_annotations(font={"size": 11, "color": "#c9d3dd"})
    return chart


# ---------------------------------------------------------------- exports

def export_replay(session, path, basemap="osm"):
    """Standalone Plotly animation: BAKOM layers static, per-frame layers animated."""
    towers, status = load_towers()
    times = replay_times(session["events"])
    commands = sorted({e["command"] for e in session["events"]})
    bounds = [0, len(times)-1]
    figure, *_ = scene(session, commands, bounds, 0, 20, basemap, towers=towers)
    frames = []
    for i in range(len(times)):
        info = correlate(session, commands, i, towers)
        frames.append(go.Frame(name=str(i), data=dynamic_traces(session, info, towers, commands, bounds, 20), traces=list(DYNAMIC)))
    figure.frames = frames
    figure.update_layout(height=680, margin={"b": 100}, sliders=[{"active": 0, "currentvalue": {"prefix": "UTC "}, "pad": {"t": 20},
        "steps": [{"label": at.strftime("%H:%M:%S"), "method": "animate",
                   "args": [[str(i)], {"mode": "immediate", "frame": {"duration": 0, "redraw": True}, "transition": {"duration": 0}}]}
                  for i, at in enumerate(times)]}],
        updatemenus=[{"type": "buttons", "direction": "left", "x": 0, "y": -.12, "buttons": [
            {"label": "Play 6×", "method": "animate", "args": [None, {"fromcurrent": True, "frame": {"duration": 500, "redraw": True}, "transition": {"duration": 0}}]},
            {"label": "Pause", "method": "animate", "args": [[None], {"mode": "immediate", "frame": {"duration": 0, "redraw": False}}]}]}])
    plot = figure.to_html(full_html=False, include_plotlyjs=True, auto_play=False, config={"responsive": True, "displaylogo": False})
    chart = signal_chart(session, commands, bounds, 0)
    chart.update_layout(height=300, font={"color": "#253445"})
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("<!doctype html><html lang='en'><meta charset='utf-8'><meta name='viewport' content='width=device-width, initial-scale=1'>"
        "<title>Cellular replay vs BAKOM</title><body style='font:14px Menlo,monospace;background:#f7f9fb;color:#253445;max-width:1200px;margin:24px auto;padding:0 20px'>"
        f"<h1>Cellular replay · BAKOM correlation</h1><p>{len(times)} frames · {len(session['events'])} events · {escape(session['name'])} · "
        f"{escape(status['message'])}</p><p>Signal: {'SYNTHETIC' if session['synthetic'] else 'capture'} · Position: "
        f"{escape(POSITION_LABEL[position_source(session)])} · Best guess = nearest operator+tech-compatible BAKOM site "
        "(BAKOM has no PCI/EARFCN/cell ID). Source: OFCOM/BAKOM.</p>"
        + plot + chart.to_html(full_html=False, include_plotlyjs=False, config={"displaylogo": False})
        + "</body></html>", encoding="utf-8")


def export_match_png(session, path, basemap="osm", cursor=None):
    """Two maps: national BAKOM overview + zoomed frame with the best-guess serving highlight."""
    towers, status = load_towers()
    if not towers:
        raise ValueError(status["message"])
    times = replay_times(session["events"])
    commands = sorted({e["command"] for e in session["events"]})
    index = len(times)//2 if cursor is None else cursor
    detail, _, _, _, info = scene(session, commands, [0, len(times)-1], index, 30, basemap, "all", towers=towers)
    fig = go.Figure()
    for trace in tower_traces(towers, "all", overview=True):
        fig.add_trace(go.Scattermap(**{k: v for k, v in trace.items() if k != "type"}, subplot="map"))
    best, position = info["best"], info["position"]
    if best:
        fig.add_trace(go.Scattermap(lat=[best["lat"]], lon=[best["lon"]], mode="markers", subplot="map",
                                    marker={"size": 22, "color": "#ff2d95"}, showlegend=False))
    for trace in detail.data:
        trace.update(subplot="map2")
        fig.add_trace(trace)
    style = map_style(basemap)
    fig.update_layout(
        map={"style": style, "center": {"lat": 46.82, "lon": 8.23}, "zoom": 6.35, "domain": {"x": [0, .5], "y": [0, 1]}},
        map2={"style": style, "center": {"lat": position[0], "lon": position[1]} if position else {"lat": 46.8, "lon": 8.2},
              "zoom": 14, "domain": {"x": [.51, 1], "y": [0, 1]}},
        margin={"l": 10, "r": 10, "t": 88, "b": 70}, paper_bgcolor="#0f1419", font={"family": "Menlo, monospace", "color": "#d6dee6"},
        title={"x": .01, "text": f"All {status['count']:,} BAKOM mobile sites (snapshot {status['snapshot'][:10] if status['snapshot'] else 'n/a'}) · "
               f"frame {times[info['index']].strftime('%H:%M:%S')} UTC<br><sup>Best guess: {escape(best['station']) if best else 'none'}"
               + (f" · {best['distance_km']*1000:.0f} m · confidence {info['confidence'].upper()}" if best else "")
               + f" · position: {POSITION_LABEL[position_source(session)]} · signal: {'SYNTHETIC' if session['synthetic'] else 'capture'}</sup>"})
    serving = info["serving"]["fields"] if info["serving"] else {}
    fig.add_annotation(xref="paper", yref="paper", x=0, y=-.07, showarrow=False, align="left", font={"size": 11},
        text=(f"Towers by highest listed tech: <span style='color:{TECH_COLORS['5G']}'>● 5G</span> "
              f"<span style='color:{TECH_COLORS['4G']}'>● 4G</span> <span style='color:{TECH_COLORS['3G']}'>● 3G</span> "
              f"<span style='color:{TECH_COLORS['2G']}'>● 2G</span> · white = candidates · "
              f"serving PCI {serving.get('pcid', '—')} EARFCN {serving.get('earfcn', '—')} RSRP {metric_text(serving, 'rsrp', ' dBm')} "
              f"(<span style='color:{COLORS[quality(serving.get('rsrp'))]}'>{quality(serving.get('rsrp'))}</span>)"
              " · BAKOM has no PCI/EARFCN/cell ID: proximity + operator + tech only · Source: OFCOM/BAKOM · © OSM contributors"))
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fig.write_image(str(path), width=1600, height=820, scale=1.25)
    return info
