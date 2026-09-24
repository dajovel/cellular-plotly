"""Cell-debug console: replay ofono AT captures against national BAKOM antenna sites."""
import argparse
from pathlib import Path

from dash import Dash, Input, Output, Patch, State, ctx, dcc, html, no_update
from src.dashboard import COLORS, ROOT, default_data_path, instant, metric_text, numeric, quality
from src.replay import (DYNAMIC, POSITION_LABEL, correlate, decode_upload, dynamic_traces, learn_from_session,
                        annotations, export_match_png, export_replay, frame_of, handovers, position_source,
                        read_session, replay_times, scene, signal_chart)
from src import cellid, gusage, opencellid, tiles
from src.towers import OPERATORS, TECH_COLORS, compatible, haversine_km, load_towers

KEYS = [('←/→', 'step'), ('⇧←/⇧→', '±10'), ('Space', 'play'), ('Home/End', 'jump'), ('[ / ]', 'handover'),
        ('1–4', 'toggle pane'), ('M', 'maximize map'), ('Esc', 'restore')]


# ------------------------------------------------------------------ small views

def chip(text, tone):
    return html.Span(text, className=f'chip {tone}')


def qchip(fields, metric='rsrp', suffix=' dBm'):
    value = metric_text(fields, metric, suffix)
    return html.Span(value, className='q', style={'color': COLORS[quality(fields.get('rsrp'))]}) if metric == 'rsrp' else value


def kv(rows):
    return html.Table([html.Tr([html.Th(k), html.Td(v)]) for k, v in rows], className='kv')


def table(head, rows, **kw):
    return html.Table([html.Thead(html.Tr([html.Th(h) for h in head])),
                       html.Tbody([html.Tr([html.Td(c) for c in r]) for r in rows])], className='grid', **kw)


def section(title, *children, right=None):
    return html.Div([html.Div([html.Span(title), right or ''], className='sec-head'), *children], className='sec')


def event_dump(event):
    fields = event.get('fields', {})
    return html.Details([
        html.Summary([html.Span(f"#{event['sequence']}", className='dim'), f" {event['command']} ",
                      html.Span(event.get('kind', ''), className='dim')]),
        kv([(k, str(v)) for k, v in fields.items()]) if fields else html.Div('no mapped fields', className='dim'),
        html.Div(' · '.join(event.get('warnings', [])), className='warn') if event.get('warnings') else '',
        html.Pre(event.get('payload', ''), className='raw'),
    ], className='dump')


def eci_split(cell_id):
    # LTE ECI (28 bit) = eNB ID (20 bit) + local cell ID (8 bit); 3GPP TS 36.413. Log-side only.
    try:
        value = int(str(cell_id), 16)
    except (TypeError, ValueError):
        return '—'
    return f'eNB {value >> 8} · cell {value & 0xFF}'


def site_rows(tower, info):
    rows = [('station', tower['station']), ('operator', tower['operator']), ('tech', ', '.join(tower['techs']) or '—'),
            ('power', tower['power']), ('type', tower['type']), ('adaptive', 'partial' if tower['adaptive'] else 'no'),
            ('permit', tower['permit'] or '—'), ('limit', tower['limit'] or '—'), ('LV95', tower['lv95'] or '—'),
            ('WGS84', f"{tower['lat']:.5f}, {tower['lon']:.5f}")]
    if info['position']:
        rows.append(('dist', f"{haversine_km(info['position'][0], info['position'][1], tower['lat'], tower['lon'])*1000:,.0f} m"))
    return rows


def not_candidate_reason(tower, info):
    rank = next((i+1 for i, c in enumerate(info['candidates']) if c['id'] == tower['id']), None)
    if rank:
        return chip(f'candidate #{rank}', 'ok')
    if info['operator'] and tower['operator'] != info['operator']:
        return chip(f"operator {tower['operator']} ≠ {info['operator']}", 'bad')
    if info['tech'] and info['tech'] not in tower['techs']:
        return chip(f"no {info['tech']} listed", 'bad')
    return chip('outside top-5 / 5 km', 'dim')


LEVEL_TONE = {'high': 'ok', 'medium': 'warn', 'low': 'bad', 'none': 'dim'}
SITE_KIND = {'bakom': 'BAKOM site', 'ocid-enb': 'OpenCelliD eNB cluster', 'ocid-cell': 'OpenCelliD cell',
             'learned': 'learned (GPS) position'}


def learn(session):
    try:
        return learn_from_session(session)
    except (OSError, ValueError):
        return 0


def tower_panel(info):
    """'Connected tower': cell-ID based identification with confidence + why."""
    tower = info.get('tower') or {}
    ident, site, level = tower.get('identity') or {}, tower.get('site'), tower.get('confidence', 'none')
    head = [html.Span(site['label'] if site else 'not identified', className='tower-name'), chip(level.upper(), LEVEL_TONE[level])]
    if tower.get('demo'):
        head.append(chip('DEMO · synthetic IDs', 'warn'))
    cell = tower.get('cell')
    if ident.get('enb') is not None:
        cell_text = f"ECI {ident['cell_hex']} = {ident['cell']} → eNB {ident['enb']} · cell {ident['local']}"
    elif ident.get('cell') is not None:
        cell_text = f"{ident['radio']} cell {ident['cell_hex']} = {ident['cell']}" + (f" → gNB {ident['gnb']}" if ident.get('gnb') is not None else '')
    else:
        cell_text = '— (no cell ID in log)'
    rows = [('operator', f"{ident.get('operator') or '(unmapped)'} · {ident.get('mcc', '—')}-{ident.get('mnc_text', '—')}"),
            ('tech', f"{ident.get('tech', '—')} ({ident.get('radio', '—')})")]
    if site:
        rows += [('site', SITE_KIND.get(site['kind'], site['kind']) + (f" · LV95 {site['lv95']}" if site.get('lv95') else '')),
                 ('WGS84', f"{site['lat']:.5f}, {site['lon']:.5f}")]
        if site.get('snap_km') is not None:
            rows.append(('snap', f"{site['snap_km']*1000:,.0f} m from {tower['estimate']['source']}"))
    rows += [('distance', f"{tower['distance_km']*1000:,.0f} m from GPS" if tower.get('distance_km') is not None else '— (no GPS)'),
             ('cell', cell_text),
             ('TAC·PCI·EARFCN', f"{ident.get('tac', '—')} · {ident.get('pci', '—')} · {ident.get('earfcn', '—')}"),
             ('OpenCelliD', (f"exact cell ✓ · PCI {cell['unit'] if cell['unit'] is not None else '—'} · range {cell['range']:,} m"
                             if cell else 'cell not found' if opencellid.get_db() else 'data pack not installed')),
             ('sources', ' · '.join(tower.get('sources') or []) or '—')]
    return section('CONNECTED TOWER', html.Div(head, className='tower-head'), kv(rows),
                   html.Details([html.Summary('why this confidence'), html.Ul([html.Li(r) for r in tower.get('reasons', [])])],
                                open=True, className='why'))


def inspector(session, info, towers, selected):
    serving = info['serving']
    f = serving['fields'] if serving else {}
    frame_rows = info['rows']
    cereg = next((e for e in frame_rows if e['command'] == 'CEREG' and e.get('kind') == 'response'), None)
    ci = cereg['fields'].get('ci') if cereg else None
    log_rows = [('PLMN', f"{info['mcc'] or '—'}-{info['mnc'] or '—'} {info['operator'] or '(unmapped)'}"),
                ('RAT', f"{f.get('rat', '—')} {f.get('is_tdd', '')} → {info['tech'] or '—'}"), ('state', f.get('state', '—')),
                ('cellID', f"{f.get('cellID', '—')} ({eci_split(f.get('cellID'))})"), ('TAC', f.get('tac', '—')),
                ('PCI', f.get('pcid', '—')), ('EARFCN', f"{f.get('earfcn', '—')} · B{f.get('freq_band_ind', '—')}"),
                ('RSRP', qchip(f)), ('RSRQ', metric_text(f, 'rsrq', ' dB')), ('RSSI', metric_text(f, 'rssi', ' dBm')),
                ('SINR', metric_text(f, 'sinr')), ('CEREG ci', (ci + (' ✓' if ci == f.get('cellID') else ' ≠ QENG')) if ci else '—')]
    best = info['best']
    tone = {'moderate': 'warn', 'low': 'bad', 'none': 'dim'}[info['confidence']]
    site = (kv([(k, v) for k, v in site_rows(best, info) if k in ('station', 'operator', 'tech', 'power', 'type', 'dist')])
            if best else html.Div('no candidate', className='dim'))
    blocks = [tower_panel(info), section('SERVING ↔ BAKOM SITE',
        html.Div([html.Div([html.Div('LOG · QENG servingcell', className='col-head'), kv(log_rows) if serving else html.Div('no serving cell in frame', className='dim')]),
                  html.Div([html.Div(['BAKOM · best guess ', chip(info['confidence'].upper(), tone)], className='col-head'), site])], className='cols'),
        html.Details([html.Summary('why this confidence'), html.Ul([html.Li(r) for r in info['reasons']])], className='why'))]
    if info['candidates']:
        blocks.append(section(f"CANDIDATES · {info['operator'] or 'any op'} · {info['tech'] or 'any tech'} · ≤5 km",
            table(['#', 'station', 'm', 'tech', 'pwr', 'type'],
                  [[i+1, c['station'], f"{c['distance_km']*1000:,.0f}", ','.join(c['techs']), c['power'], c['type']]
                   for i, c in enumerate(info['candidates'])])))
    neighbours = [e['fields'] for e in info['cells'] if e['fields'].get('cell_type', '').startswith('neighbour')]
    if neighbours:
        blocks.append(section('NEIGHBOURS · site not assignable (no location evidence)',
            table(['type', 'EARFCN', 'PCI', 'RSRP', 'RSRQ', 'RSSI', 'SINR'],
                  [[n['cell_type'].replace('neighbourcell ', ''), n.get('earfcn', '—'), n.get('pcid', '—'), qchip(n),
                    metric_text(n, 'rsrq'), metric_text(n, 'rssi'), metric_text(n, 'sinr')] for n in neighbours])))
    if selected is not None and 0 <= selected < len(towers):
        tower = towers[selected]
        blocks.insert(0, section('SELECTED BAKOM SITE', kv(site_rows(tower, info)),
                                 html.Div(not_candidate_reason(tower, info), className='sel-reason')))
    blocks.append(section(f'AT DUMP · {len(frame_rows)} events', *[event_dump(e) for e in frame_rows]))
    return blocks


def raw_view(rows):
    seen, lines = set(), []
    for event in rows:
        if event.get('raw_line') and event['raw_line'] not in seen:
            seen.add(event['raw_line'])
            lines.append(html.Div([html.Span(f"{event['sequence']:>6} ", className='dim'), event['raw_line'].rstrip('\n')],
                                  className=f"raw-line {event.get('kind', '')}"))
    return lines or html.Div('No events in this frame for the selected commands.', className='dim')


# ------------------------------------------------------------------ app

def controls(session):
    times = replay_times(session['events'])
    last = max(0, len(times)-1)
    marks = {i: times[i].strftime('%H:%M:%S') for i in sorted({0, last//2, last})} if times else {0: 'No data'}
    commands = sorted({e['command'] for e in session['events']})
    return commands, commands, max(1, last), [0, last], marks, max(1, last), marks


def pane(pid, title, body, key, extra=None):
    return html.Section([
        html.Div([html.Span(title, className='pane-title'), html.Span(key, className='kbd'), extra or '',
                  html.Span([html.Button('▁', title='Collapse', **{'data-act': 'collapse'}),
                             html.Button('⤢', title='Maximize', **{'data-act': 'max'})], className='pane-tools')],
                 className='pane-head'),
        html.Div(body, className='pane-body')], id=pid, className='pane')


def create_app(data_path=None, basemap='osm'):
    path = Path(data_path) if data_path else default_data_path()
    session = read_session(path)
    learn(session)  # real captures with GPS feed data/learned_cells.json (once per capture)
    commands, _, maximum, bounds, marks, _, _ = controls(session)
    _, tower_status = load_towers()
    app = Dash(__name__, assets_folder=str(ROOT/'assets'), title='CELLDBG · BAKOM correlate')
    tiles.register(app.server)  # /gtiles/... server-side Google proxy; the key never reaches the browser
    button = lambda bid, label, tip: html.Button(label, id=bid, n_clicks=0, title=tip, className='tbtn')
    app.layout = html.Div([
        dcc.Store(id='session', data=session), dcc.Store(id='selection', data=None), dcc.Store(id='map-base', data=None),
        dcc.Interval(id='clock', interval=500, disabled=True), dcc.Interval(id='usage-clock', interval=15000),
        html.Header([
            html.Div([html.B('CELLDBG'), html.Span(' / BAKOM correlate', className='dim')], className='brand'),
            dcc.Upload(id='upload', accept='.log,.json', multiple=False,
                       children=html.Button('⇪ Import .log / .json', className='import')),
            html.Div(id='upload-status', children=f'{path.name}', className='file', role='status'),
            html.Div(id='badges', className='badges'),
            html.Div([html.Span('BASE', className='lbl'), dcc.RadioItems(id='basemap', options=tiles.options(),
                      value=basemap if tiles.google_active() or not basemap.startswith('google') else 'osm', inline=True, className='seg'),
                      html.Span(id='tile-note', children=tiles.note(basemap), className='dim note'),
                      html.Span(id='gusage', children=gusage.text() if tiles.google_active() else 'Google tiles off' if not tiles.google_enabled() else '',
                                className=f'note gusage {gusage.tone()}')], className='ctl'),
            html.Div([html.Span('SITES', className='lbl'), dcc.RadioItems(id='tower-mode', options=[{'label': 'all', 'value': 'all'},
                      {'label': 'compatible', 'value': 'compatible'}, {'label': 'off', 'value': 'off'}], value='all', inline=True, className='seg')], className='ctl'),
            html.Div([html.Span('PANES', className='lbl')] + [html.Button(n, className='pane-toggle on', **{'data-pane': p})
                      for n, p in (('MAP', 'pane-map'), ('INSP', 'pane-insp'), ('SIG', 'pane-sig'), ('RAW', 'pane-raw'))], className='ctl'),
            html.Details([html.Summary('⌨'), html.Table([html.Tr([html.Td(k, className='kbd'), html.Td(v)]) for k, v in KEYS])], className='keys'),
        ], className='topbar'),
        html.Div([
            html.Div([button('first', '⏮', 'First frame (Home)'), button('back10', '−10', 'Back 10 (Shift+←)'),
                      button('prev', '◀', 'Previous frame (←)'), html.Button('▶ PLAY', id='play', n_clicks=0, className='tbtn play', title='Play/pause 6× (Space)'),
                      button('next', '▶', 'Next frame (→)'), button('fwd10', '+10', 'Forward 10 (Shift+→)'), button('last', '⏭', 'Last frame (End)'),
                      button('prev-ho', '⇤HO', 'Previous handover ([)'), button('next-ho', 'HO⇥', 'Next handover (])')], className='transport'),
            html.Div(id='time-label', className='clock', **{'aria-live': 'polite'}),
            html.Div(dcc.Slider(id='cursor', min=0, max=maximum, step=1, value=0, marks=marks, updatemode='drag', allow_direct_input=False), className='scrub'),
            html.Div([html.Span('TRAIL', className='lbl'), dcc.Dropdown(id='trail', options=[{'label': 'off', 'value': 0}, {'label': '20', 'value': 20},
                      {'label': 'all', 'value': 100000}], value=20, clearable=False, searchable=False)], className='ctl trail'),
            dcc.Checklist(id='follow', options=[{'label': 'follow', 'value': 'on'}], value=['on'], className='follow'),
        ], className='transport-bar'),
        html.Details([html.Summary(html.Span(id='status')),
            html.Div([html.Div([html.Span('CMD', className='lbl'), dcc.Checklist(id='commands', options=commands, value=commands, inline=True)], className='ctl'),
                      html.Div([html.Span('RANGE UTC', className='lbl'), dcc.RangeSlider(id='time-range', min=0, max=maximum, step=1, value=bounds,
                                marks=marks, allowCross=False, allow_direct_input=False)], className='ctl range')], className='filters')], className='filter-bar'),
        html.Div([
            pane('pane-map', 'MAP · device ↔ BAKOM', dcc.Graph(id='cell-map', config={'displaylogo': False, 'scrollZoom': True, 'responsive': True}), '1',
                 html.Span([html.Span('● 5G', style={'color': TECH_COLORS['5G']}), html.Span('● 4G', style={'color': TECH_COLORS['4G']}),
                            html.Span('● 3G', style={'color': TECH_COLORS['3G']}), html.Span('● 2G', style={'color': TECH_COLORS['2G']}),
                            html.Span('○ cand', className='dim'), html.Span('◉ sel', style={'color': '#ff2d95'}), html.Span('|', className='dim'),
                            *[html.Span(f'● {n}', style={'color': COLORS[n]}) for n in COLORS]], className='legend')),
            html.Div(className='splitter v', **{'data-split': 'insp'}),
            pane('pane-insp', 'INSPECTOR', html.Div(id='inspector'), '2',
                 html.Button('clear sel', id='clear-sel', n_clicks=0, className='mini')),
            html.Div(className='splitter h', **{'data-split': 'top'}),
            html.Div([
                pane('pane-sig', 'SIGNAL · RSRP/RSRQ/SINR · click point → frame', dcc.Graph(id='signals', config={'displaylogo': False, 'responsive': True}), '3'),
                html.Div(className='splitter v', **{'data-split': 'raw'}),
                pane('pane-raw', 'RAW AT · frame', html.Div(id='rawlog', className='rawlog'), '4'),
            ], className='bottom'),
        ], id='workspace', className='workspace'),
        html.Footer([f'Sites: OFCOM/BAKOM ch.bakom.standorte-mobilfunkanlagen · {tower_status["message"]} · ',
                     'BAKOM publishes no PCI/EARFCN/cell ID → best guess = nearest operator+tech-compatible site. ',
                     'Tiles © OpenStreetMap contributors / © swisstopo / ©Google (Map Tiles API, if enabled).',
                     html.Span([' · ', html.A(opencellid.ATTRIBUTION, href='https://opencellid.org', target='_blank')], id='ocid-attrib')
                     if opencellid.get_db() else ''], className='footer'),
    ], className='console')

    @app.callback(Output('session', 'data'), Output('upload-status', 'children'), Output('selection', 'data', allow_duplicate=True),
                  Input('upload', 'contents'), State('upload', 'filename'), prevent_initial_call=True)
    def upload(contents, filename):
        if not contents:
            return no_update, no_update, no_update
        try:
            loaded = decode_upload(contents, filename)
            learn(loaded)
            return loaded, f"{loaded['name']} · {len(loaded['events'])} ev", None
        except (ValueError, TypeError) as error:
            return no_update, f'REJECTED {filename}: {error} (previous session kept)', no_update

    @app.callback(Output('commands', 'options'), Output('commands', 'value'), Output('time-range', 'max'),
                  Output('time-range', 'value'), Output('time-range', 'marks'), Output('cursor', 'max'), Output('cursor', 'marks'),
                  Input('session', 'data'))
    def configure(data):
        return controls(data)

    steps = {'first': None, 'back10': -10, 'prev': -1, 'next': 1, 'fwd10': 10, 'last': None}

    @app.callback(Output('cursor', 'value'), Output('clock', 'disabled'), Output('play', 'children'),
                  Input('session', 'data'), Input('time-range', 'value'), Input('play', 'n_clicks'), Input('clock', 'n_intervals'),
                  *[Input(b, 'n_clicks') for b in steps], Input('prev-ho', 'n_clicks'), Input('next-ho', 'n_clicks'),
                  Input('cell-map', 'clickData'), Input('signals', 'clickData'),
                  State('cursor', 'value'), State('clock', 'disabled'))
    def playback(data, range_, *args):
        map_click, chart_click, cursor, disabled = args[-4:]
        times = replay_times(data['events'])
        last = len(times)-1
        lo, hi = (min(max(int(i), 0), last) for i in range_)
        value = max(lo, min(int(cursor or 0), hi))
        trigger = ctx.triggered_id
        paused = (True, '▶ PLAY')
        if trigger in (None, 'session', 'time-range'):
            return (lo, *paused)
        if trigger == 'play':
            if disabled:
                return lo if value >= hi else value, lo == hi, '⏸ PAUSE' if lo != hi else '▶ PLAY'
            return (value, *paused)
        if trigger == 'clock':
            if disabled:
                return (value, *paused)
            value = min(value+1, hi)
            return value, value >= hi, '▶ PLAY' if value >= hi else '⏸ PAUSE'
        if trigger in steps:
            target = lo if trigger == 'first' else hi if trigger == 'last' else value+steps[trigger]
            return (max(lo, min(target, hi)), *paused)
        if trigger in ('prev-ho', 'next-ho'):
            changes = [i for i in handovers(data['events'], times) if lo <= i <= hi]
            target = (next((i for i in changes if i > value), value) if trigger == 'next-ho'
                      else next((i for i in reversed(changes) if i < value), value))
            return (target, *paused)
        click = map_click if trigger == 'cell-map' else chart_click
        point = (click or {}).get('points', [{}])[0]
        custom = point.get('customdata') or []
        if len(custom) >= 2 and custom[0] == 'frame':
            return (max(lo, min(int(custom[1]), hi)), *paused)
        return no_update, no_update, no_update

    @app.callback(Output('selection', 'data'), Input('cell-map', 'clickData'), Input('clear-sel', 'n_clicks'), prevent_initial_call=True)
    def select(click, _clear):
        if ctx.triggered_id == 'clear-sel':
            return None
        custom = ((click or {}).get('points', [{}])[0].get('customdata')) or []
        return int(custom[1]) if len(custom) >= 2 and custom[0] == 'tower' else no_update

    @app.callback(Output('cell-map', 'figure'), Output('signals', 'figure'), Output('inspector', 'children'),
                  Output('rawlog', 'children'), Output('time-label', 'children'), Output('status', 'children'), Output('badges', 'children'), Output('tile-note', 'children'),
                  Output('map-base', 'data'), Input('session', 'data'), Input('commands', 'value'), Input('time-range', 'value'), Input('cursor', 'value'),
                  Input('trail', 'value'), Input('basemap', 'value'), Input('tower-mode', 'value'), Input('selection', 'data'),
                  Input('follow', 'value'), State('map-base', 'data'))
    def update(data, selected, range_, cursor, trail, base, tower_mode, selection, follow, rendered):
        towers, status = load_towers()
        times = replay_times(data['events'])
        lo, hi = (max(0, min(int(i), len(times)-1)) for i in range_)
        cursor = max(lo, min(int(cursor or 0), hi))
        # Patch only the per-frame layers when the browser already holds this base figure
        # (session + basemap + tower layer); otherwise send the full ~3 MB figure once.
        signature = [data['name'], len(data['events']), base, tower_mode]
        patchable = {'cursor.value', 'trail.value', 'commands.value', 'time-range.value', 'selection.data', 'follow.value'}
        if rendered == signature and ctx.triggered_prop_ids and set(ctx.triggered_prop_ids) <= patchable:
            info = correlate(data, selected, cursor, towers)
            figure = Patch()
            for offset, trace in zip(DYNAMIC, dynamic_traces(data, info, towers, selected, [lo, hi], trail, selection)):
                figure['data'][offset] = trace
            figure['layout']['annotations'] = annotations(info, selected)
            if follow and info['position']:
                figure['layout']['map']['center'] = {'lat': info['position'][0], 'lon': info['position'][1]}
                figure['layout']['map']['uirevision'] = f'follow-{cursor}'
        else:
            figure, _, _, _, info = scene(data, selected, [lo, hi], cursor, trail, base, tower_mode, selection, towers)
            if not follow:
                figure.update_layout(map_uirevision=data['name'])
        at = times[info['index']]
        elapsed = (at-times[0]).total_seconds()
        serving = info['serving']['fields'] if info['serving'] else {}
        label = [html.B(at.strftime('%H:%M:%S')), ' UTC ', html.Span(f"+{int(elapsed)//60}:{int(elapsed)%60:02d}", className='dim'),
                 html.Span(f"  F{info['index']+1}/{len(times)}", className='dim')]
        invalid = sum(instant(e) is None for e in data['events'])
        ho = handovers(data['events'], times)
        stat = (f"FILTER ▾  {len(info['rows'])} frame ev · {len(info['cells'])} cells · {len(data['events'])} session ev · "
                f"{len(ho)} HO @ {', '.join('F'+str(i+1) for i in ho[:8]) or '—'}" + (f' · {invalid} bad timestamps' if invalid else ''))
        src = info['position'][2] if info['position'] else position_source(data)
        badges = [chip('SIGNAL SYNTHETIC' if data.get('synthetic') else 'SIGNAL CAPTURE', 'warn' if data.get('synthetic') else 'ok'),
                  chip('POS ' + POSITION_LABEL[src].upper(), 'ok' if src == 'gps' else 'warn'),
                  chip(f"BAKOM {status['count']:,}" if status['available'] else 'BAKOM MISSING', 'ok' if status['available'] else 'bad'),
                  chip(f"PCI {serving.get('pcid', '—')} · {metric_text(serving, 'rsrp', ' dBm')}", quality(serving.get('rsrp')).lower())]
        return (figure, signal_chart(data, selected, [lo, hi], info['index']), inspector(data, info, towers, selection),
                raw_view(info['rows']), label, stat, badges,
                tiles.note(base), signature)

    @app.callback(Output('gusage', 'children'), Output('gusage', 'className'), Output('basemap', 'value'),
                  Input('usage-clock', 'n_intervals'), State('basemap', 'value'))
    def google_usage(_tick, base):
        if not tiles.google_enabled():
            return 'Google tiles off', 'note gusage dim', 'osm' if str(base).startswith('google') else no_update
        if not tiles.google_key():
            return '', 'note gusage dim', no_update
        data = gusage.usage()
        # Monthly cap hit while a Google basemap is shown: switch to OSM (tile-note then shows the cap note).
        switch = 'osm' if data['calls'] >= data['cap'] and str(base).startswith('google') else no_update
        return gusage.text(data), f'note gusage {gusage.tone(data)}', switch
    return app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data', type=Path)
    parser.add_argument('--tiles', choices=tuple(tiles.LABELS), default='osm',
                        help='Basemap; google-* need GOOGLE_TILES_ENABLED=1 and GOOGLE_MAPS_API_KEY (Map Tiles API)')
    parser.add_argument('--port', type=int, default=8050)
    parser.add_argument('--export-html', type=Path)
    parser.add_argument('--export-png', type=Path, help='BAKOM overview + matched frame PNG (needs kaleido + Chrome)')
    parser.add_argument('--frame', type=int, help='Frame index for --export-png (default: midpoint)')
    args = parser.parse_args()
    try:
        path = args.data or default_data_path()
        if args.export_html or args.export_png:
            for output in (args.export_html, args.export_png):
                if output and path.resolve() == output.resolve():
                    parser.error('Export must not overwrite source JSON')
            data = read_session(path)
            if args.export_html:
                export_replay(data, args.export_html, args.tiles)
            if args.export_png:
                info = export_match_png(data, args.export_png, args.tiles, args.frame)
                best = info['best']
                print(f"frame {info['index']}: best guess {best['station'] if best else 'none'} ({info['confidence']})")
        else:
            create_app(path, args.tiles).run(host='127.0.0.1', port=args.port, debug=False)
    except (OSError, ValueError) as error:
        parser.exit(1, f'error: {error}\n')


if __name__ == '__main__':
    main()
