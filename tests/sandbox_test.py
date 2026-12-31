#!/usr/bin/env python3
"""End-to-end test of the server with stand-ins for the engine, so it needs no plotter and no `idrawcli`.

  python3 tests/sandbox_test.py          (needs lxml; svgelements is optional)

It starts the real server in a temporary folder with stub tools (they only log what they were asked to do), a
fake webhook receiver, and checks: layers and limits, registration marks and offsets, moves without homing,
the test mark, plotting with a shifted layer, progress and time estimates, and every notification event.
Not covered: real motion, the engine itself, and the page in a browser.
"""
import json, os, shutil, site, socket, subprocess, sys, tempfile, threading, time, urllib.error, urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
T = tempfile.mkdtemp(prefix='plotmaster-test-')
ENG, DRAW, DATA, TOOLS = (os.path.join(T, d) for d in ('idraw', 'drawings', 'data', 'tools'))
for d in (ENG + '/venv/bin', DRAW, DATA, TOOLS):
    os.makedirs(d)
os.symlink(sys.executable, ENG + '/venv/bin/python')
LOG = os.path.join(T, 'calls.log')


def write(path, text, mode=None):
    open(path, 'w').write(text)
    if mode:
        os.chmod(path, mode)


write(ENG + '/venv/bin/idrawcli', '#!/bin/sh\necho "CLI $@" >> %s\n[ -e %s/failhome ] && { echo Error: nope; exit 1; }\necho ok\n' % (LOG, T), 0o755)
write(TOOLS + '/regmove.py', '''import sys
def log(t):
    open(%r, 'a').write(t + '\\n')
log('REGMOVE ' + ' '.join(sys.argv[1:]))
print('moved to')
if '--hover' in sys.argv:
    print('hovering', flush=True)
    sys.stdin.readline()
    log('RAISED')
''' % LOG)
write(TOOLS + '/estimate.py', 'import json\nprint(json.dumps({"down_m": 1.0, "up_m": 0.5, "lifts": 10, "engine_s": 5}))\n')
write(TOOLS + '/plotrun.py', '''import sys, json, os, time
a = sys.argv[1:]
fake = a[0] == '--fake'
f = a[1] if fake else a[0]
open(%r, 'a').write('PLOTRUN %%s\\n' %% ' '.join(sys.argv[1:]))
T = %r
if fake:
    json.dump({'done': 100.0, 'lines': 3, 'final': True, 'fake': True, 't': 0}, open(f, 'w')); sys.exit(0)
if os.path.exists(T + '/fail'):
    print('Error: boom'); sys.exit(1)
if os.path.exists(T + '/slow'):
    json.dump({'done': 30.0, 'lines': 1, 'final': False, 'fake': False, 't': 0}, open(f, 'w')); time.sleep(2)
    json.dump({'done': 60.0, 'lines': 2, 'final': False, 'fake': False, 't': 0}, open(f, 'w')); time.sleep(60); sys.exit(0)
json.dump({'done': 100.0, 'lines': 3, 'final': True, 'fake': False, 't': 0}, open(f, 'w'))
''' % (LOG, T))
write(DRAW + '/t.svg', '''<svg xmlns="http://www.w3.org/2000/svg" xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape" width="420mm" height="297mm" viewBox="0 0 420 297">
<g inkscape:groupmode="layer" inkscape:label="1" id="l1"><path d="M 20 20 L 100 100" style="stroke:#000"/></g>
<g inkscape:groupmode="layer" inkscape:label="2" id="l2"><path d="M 20 20 L 400 290" style="stroke:#000"/></g>
</svg>''')

got = []


class Recv(BaseHTTPRequestHandler):
    def do_POST(self):
        n = int(self.headers.get('Content-Length') or 0)
        got.append(json.loads(self.rfile.read(n)))
        self.send_response(200); self.end_headers()

    def log_message(self, *a):
        pass


def free_port():
    s = socket.socket(); s.bind(('127.0.0.1', 0)); p = s.getsockname()[1]; s.close(); return p


rport, sport = free_port(), free_port()
recv = HTTPServer(('127.0.0.1', rport), Recv)
threading.Thread(target=recv.serve_forever, daemon=True).start()
env = dict(os.environ, PLOTMASTER_PORT=str(sport), PLOTMASTER_ENGINE=ENG, PLOTMASTER_DRAWINGS=DRAW,
           PLOTMASTER_CONFIG_DIR=DATA, PLOTMASTER_STATE_DIR=DATA, PLOTMASTER_CACHE_DIR=DATA,
           PLOTMASTER_TOOLS=TOOLS, PLOTMASTER_TTY=T + '/no-tty', PLOTMASTER_URL='http://plotter.example/',
           HOME=T, PYTHONUSERBASE=site.USER_BASE)
srv = subprocess.Popen([sys.executable, ROOT + '/server/server.py'], env=env, cwd=T)
fails = []


def call(path, body=None):
    for _ in range(60):
        try:
            r = urllib.request.Request('http://127.0.0.1:%d%s' % (sport, path), data=None if body is None else json.dumps(body).encode(),
                                       headers={'Content-Type': 'application/json'})
            try:
                with urllib.request.urlopen(r, timeout=20) as f:
                    return f.status, f.read()
            except urllib.error.HTTPError as e:
                return e.code, e.read()
        except urllib.error.URLError:
            time.sleep(0.2)
    raise SystemExit('server did not start')


def J(path, body=None):
    c, b = call(path, body)
    try:
        return c, json.loads(b)
    except ValueError:
        return c, b


def idle():
    time.sleep(0.4)
    for _ in range(100):
        s = J('/api/status')[1]
        if s['busy'] is None:
            return s
        time.sleep(0.2)


from lxml import etree


def check(name, cond, detail=''):
    print(('ok   ' if cond else 'FAIL ') + name + ('' if cond else '  ' + str(detail)))
    if not cond:
        fails.append(name)


def events():
    time.sleep(0.7)
    e = [g['event'] for g in got]; got.clear(); return e


def calls():
    return open(LOG).read() if os.path.exists(LOG) else ''


try:
    page = call('/')[1].decode()
    check('page is Plotmaster and has the limits filled in', 'Plotmaster' in page and '%%' not in page and 'id="p_model"' in page)
    sv = J('/api/settings')[1]['plotter']
    check('model from the settings file, no margins yet', sv['model'] == 2 and sv['reach'] == [430, 297], sv)
    sv = J('/api/settings', {'plotter': {'model': 2, 'margin_x': 22, 'margin_y': 2}})[1]['plotter']
    check('margins set the reach', sv['reach'] == [408, 295], sv)
    check('logo served', b'<svg' in call('/logo.svg')[1])
    i = J('/api/layers?file=t.svg')[1]
    check('two layers, layer 2 within limits', len(i['layers']) == 2 and i['layers'][1]['ok'], i)
    check('mark rejected near the edge', J('/api/reg/mark', {'x': 2, 'y': 150})[0] == 409)
    J('/api/reg/mark', {'x': 200, 'y': 150})
    check('move refused before homing', J('/api/reg/move', {'file': 't.svg', 'layer': '2', 'x': 0, 'y': 0})[0] == 409)
    J('/api/home', {}); s = idle()
    check('homed at 0,0', s['homed'] and s['pos'] == [0.0, 0.0], s)
    J('/api/reg/move', {'file': 't.svg', 'layer': '2', 'x': 1.5, 'y': -2}); s = idle()
    check('moved to mark + offset', s['pos'] == [201.5, 148.0], s['pos'])
    J('/api/reg/move', {'file': 't.svg', 'layer': '2', 'x': -1, 'y': 3}); s = idle()
    check('moved again from the tracked position', 'REGMOVE 201.500 148.000 199.000 153.000' in calls(), calls())
    check('pen left waiting, lowered in a live session', calls().count('RAISED') == 1, calls())
    J('/api/reg/draw', {'file': 't.svg', 'layer': '2', 'x': -1, 'y': 3}); s = idle()
    check('draw: from where it is, ends over the center with the pen up', 'REGMOVE 199.000 153.000 199.000 153.000 --draw 5\n' in calls()
          and s['pos'] == [199.0, 153.0] and s['homed'] and s['msg'].startswith('Mark drawn'), s)
    check('previous hover was raised first, and drawing leaves none', calls().count('RAISED') == 2, calls())
    J('/api/reg/move', {'file': 't.svg', 'layer': '2', 'x': -1, 'y': 3}); idle()
    J('/api/penup', {}); s = idle()
    check('pen up lets go of the hover', calls().count('RAISED') == 3 and s['homed'] and s['msg'] == 'Pen raised.', s)
    J('/api/reg/move', {'file': 't.svg', 'layer': '2', 'x': -1, 'y': 3}); idle()
    J('/api/reg/offset', {'file': 't.svg', 'layer': '1', 'x': 0, 'y': 0})
    J('/api/plot', {'file': 't.svg', 'layer': '1'}); idle()
    plain = open(DATA + '/jobs/job.svg').read()
    J('/api/reg/offset', {'file': 't.svg', 'layer': '2', 'x': 1, 'y': 1})   # entered with layer 2 selected
    J('/api/plot', {'file': 't.svg', 'layer': '1'}); idle()
    check('a new offset applies to a layer already plotted without one', 'translate(1.00000,1.00000)' not in plain
          and 'translate(1.00000,1.00000)' in open(DATA + '/jobs/job.svg').read())
    sv = J('/api/settings', {'swap': {'invert_x': True}})[1]
    check('inverting x rewrites the number shown, not the plot', sv['swap'] == {'invert_x': True, 'invert_y': False}
          and J('/api/layers?file=t.svg')[1]['offset'] == [-1.0, 1.0], sv)
    J('/api/reg/offset', {'file': 't.svg', 'layer': '1', 'x': 3, 'y': 2})
    J('/api/plot', {'file': 't.svg', 'layer': '1'}); idle()
    check('entered +3 with x inverted plots 3 to the page left', 'translate(-3.00000,2.00000)' in open(DATA + '/jobs/job.svg').read())
    J('/api/settings', {'swap': {'invert_x': False, 'invert_y': False}})
    J('/api/reg/offset', {'file': 't.svg', 'layer': '2', 'x': 50, 'y': 0})
    l2 = J('/api/layers?file=t.svg')[1]['layers'][1]
    check('shifted layer is blocked past the limit', not l2['ok'] and l2['bounds'][2] > 408, l2)
    check('plot of a blocked layer refused', J('/api/plot', {'file': 't.svg', 'layer': '2'})[0] == 409)
    check('offset beyond 50 mm refused', J('/api/reg/offset', {'file': 't.svg', 'layer': '2', 'x': 99, 'y': 0})[0] == 409)
    J('/api/reg/offset', {'file': 't.svg', 'layer': '1', 'x': -1, 'y': 3})
    J('/api/reg/move', {'file': 't.svg', 'layer': '1', 'x': -1, 'y': 3}); idle()
    before = calls().count('RAISED')
    J('/api/plot', {'file': 't.svg', 'layer': '1'}); s = idle()
    check('plotting raises a waiting pen first', calls().count('RAISED') == before + 1, calls())
    job = open(DATA + '/jobs/job.svg').read()
    check('plot returned home first and the job is shifted', 'REGMOVE 199.000 153.000 0 0' in calls() and 'translate(-1.00000,3.00000)' in job)
    check('the mark is never added to a layer', 'M 195.0000' not in job and J('/api/layers?file=t.svg')[1]['mark'] == {'x': 200, 'y': 150})
    check('plot finished, homed again', s['homed'] and s['pos'] == [0.0, 0.0] and s['msg'].startswith('Done'), s['msg'])
    check('no start mark: nothing is added to the job', J('/api/layers?file=t.svg')[1]['start'] is None and 'style="fill:none;stroke:#000000' not in job)
    check('start mark rejected past the edge', J('/api/reg/start', {'x': 2, 'y': 100})[0] == 409)
    J('/api/reg/start', {'x': 300, 'y': 250, 'turns': 3, 'size': 10})
    sm = J('/api/layers?file=t.svg')[1]['start']
    check('start mark saved with its shape', sm == {'x': 300, 'y': 250, 'turns': 3, 'size': 10, 'ok': True}, sm)
    J('/api/plot', {'file': 't.svg', 'layer': '1'}); idle()
    withs = etree.parse(DATA + '/jobs/job.svg').getroot()
    pts = [float(v) for v in withs[0].get('d').replace('M', '').replace('L', ' ').split()]
    k = float(withs.get('width')[:-2]) / float(withs.get('viewBox').split()[2])
    xs, ys = [v * k for v in pts[0::2]], [v * k for v in pts[1::2]]
    off = J('/api/layers?file=t.svg')[1]['offset']       # not inverted here, so the same as page directions
    check('spiral is first in the job, moved by the pen offset', any(off) and withs[0].tag.endswith('path')
          and abs(xs[0] - 300 - off[0]) < 0.01 and abs(ys[0] - 250 - off[1]) < 0.01 and max(xs) - min(xs) <= 10.01, (xs[0], ys[0], off))
    J('/api/reg/start', {'x': 403, 'y': 290}); J('/api/reg/start', {'size': 20})
    sm = J('/api/layers?file=t.svg')[1]['start']
    check('a bigger spiral near the edge moves in', (sm['x'], sm['y']) == (398, 285), sm)
    check('and is flagged if the pen offset carries it past the reach', sm['ok'] == (off[0] <= 0 and off[1] <= 0), (sm, off))
    J('/api/reg/start', {'remove': True})
    after = J('/api/layers?file=t.svg')[1]
    check('removed: off, shape remembered', after['start'] is None and after['spiral'] == {'turns': 3, 'size': 20}, after['spiral'])
    est = J('/api/estimate?file=t.svg')[1]
    time.sleep(2); est = J('/api/estimate?file=t.svg')[1]
    check('time estimate computed and cached', est['1']['status'] == 'done' and est['1']['seconds'] > 0, est)

    # machine settings: saved, applied to the generated engine files, validated, kept across a restart of the settings
    sv = J('/api/settings')[1]['machine']
    check('machine values listed', sv['speed_pendown']['value'] == 2000 and sv['speed_pendown']['base'] == 2000, sv.get('speed_pendown'))
    base_txt = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'config', 'idrawcli-settings.py')).read()
    check('no speed overrides yet', 'speed_pendown = 2000' not in open(DATA + '/engine-settings.py').read().split('# --- saved')[-1])
    est0 = J('/api/estimate?file=t.svg')[1]['1']['seconds']
    c, r = J('/api/settings', {'machine': {'speed_pendown': 1500, 'pen_pos_down': 6.5, 'speed_penup': 8000}})
    gen = open(DATA + '/engine-settings.py').read(); gen_o = open(DATA + '/engine-origin-settings.py').read()
    check('saved override reaches both engine files', c == 200 and 'speed_pendown = 1500' in gen and 'pen_pos_down = 6.5' in gen_o and 'y_travel_V3A3' in gen_o, (c, gen[-120:]))
    check('value equal to the file is not stored as an override', 'speed_penup' not in json.load(open(DATA + '/settings.json'))['machine'])
    est1 = J('/api/estimate?file=t.svg')[1]['1']['seconds']
    check('estimate grows when the pen-down speed drops', est1 > est0, (est0, est1))
    check('out-of-range value refused', J('/api/settings', {'machine': {'speed_pendown': 5}})[0] == 409)
    check('unknown key refused', J('/api/settings', {'machine': {'model': 1}})[0] == 409)
    check('refusal left the saved value', J('/api/settings')[1]['machine']['speed_pendown']['value'] == 1500)
    open(T + '/slow', 'w').close(); J('/api/plot', {'file': 't.svg', 'layer': '1'}); time.sleep(2)
    check('machine change refused while a plot runs', J('/api/settings', {'machine': {'speed_pendown': 1000}})[0] == 409)
    J('/api/abort', {}); idle(); os.remove(T + '/slow')
    c, r = J('/api/settings', {'machine_reset': True})
    J('/api/home', {}); idle()
    check('reset returns to the file values', c == 200 and r['machine']['speed_pendown']['value'] == 2000 and 'speed_pendown = 1500' not in open(DATA + '/engine-settings.py').read())

    # plotter model and margins
    J('/api/home', {}); idle()
    J('/api/settings', {'plotter': {'margin_x': 30}})
    check('an X margin change keeps the home position', J('/api/status')[1]['homed'])
    J('/api/settings', {'plotter': {'model': 1, 'margin_x': 0, 'margin_y': 3}})
    s = J('/api/status')[1]; sv = J('/api/settings')[1]['plotter']
    check('a model change needs homing again', not s['homed'] and sv['reach'] == [300, 202], (s['homed'], sv['reach']))
    gen = open(DATA + '/engine-origin-settings.py').read()
    check('model and Y travel reach the engine', '\nmodel = 1\n' in gen and 'y_travel_default = %g' % round(207 / 25.4, 4) in gen, gen[-150:])
    check('unknown model refused', J('/api/settings', {'plotter': {'model': 3}})[0] == 409)
    J('/api/settings', {'plotter': {'model': 2, 'margin_x': 22, 'margin_y': 2}})
    check('A3 with 2 mm gives the known homing distance', 'y_travel_V3A3 = 11.6142' in open(DATA + '/engine-origin-settings.py').read())

    J('/api/home', {}); idle(); got.clear()

    # notifications
    check('no address yet', J('/api/settings')[1]['url_set'] is False)
    check('bad address refused', J('/api/settings', {'url': 'ftp://x'})[0] == 409)
    J('/api/settings', {'url': 'http://127.0.0.1:%d/api/webhook/SECRETidABCD1234' % rport})
    v = J('/api/settings')[1]
    check('address is masked', 'SECRET' not in json.dumps(v) and v['url_masked'].endswith('1234'), v)
    check('settings file is private', oct(os.stat(DATA + '/settings.json').st_mode & 0o777) == '0o600')
    J('/api/settings/test', {}); time.sleep(0.5)
    check('the link falls back to PLOTMASTER_URL', got and got[-1].get('link') == 'http://plotter.example/', got)
    check('test event sent', events() == ['test'])
    sv = J('/api/settings')
    check('settings load with no plotter connected', not J('/api/status')[1]['port'] and sv[0] == 200 and sv[1]['machine']['accel']['value'], sv)
    check('a page address must be a web address', J('/api/settings', {'page_url': 'plotter'})[0] == 409)
    sv = J('/api/settings', {'page_url': ' http://saved.example/ '})[1]
    check('the page address is saved', sv['page_url'] == 'http://saved.example/', sv)
    time.sleep(3.1); J('/api/settings/test', {}); time.sleep(0.5)
    check('and sent as the link', got and got[-1].get('link') == 'http://saved.example/', got)
    got.clear()
    J('/api/settings', {'page_url': ''}); time.sleep(3.1); J('/api/settings/test', {}); time.sleep(0.5)
    check('an emptied address sends no link', got and 'link' not in got[-1], got)
    got.clear()
    J('/api/plot', {'file': 't.svg', 'layer': '1'}); idle(); ev = events()
    check('layer 1 complete event', ev == ['complete'], ev)
    open(T + '/fail', 'w').close()
    J('/api/plot', {'file': 't.svg', 'layer': '1'}); idle(); ev = events()
    check('plot failure event', ev == ['failed'], ev); os.remove(T + '/fail')
    open(T + '/failhome', 'w').close(); J('/api/home', {}); idle()
    check('homing failure silent while toggled off', events() == [])
    J('/api/settings', {'events': {'homing': True, 'milestone': True}}); J('/api/home', {}); idle()
    check('homing failure event when on', events() == ['homing']); os.remove(T + '/failhome')
    J('/api/home', {}); idle(); got.clear()
    open(T + '/slow', 'w').close()
    J('/api/plot', {'file': 't.svg', 'layer': '1'})
    time.sleep(32); ev = events()
    check('milestones and an unattended stall alert', ev.count('milestone') == 2 and ev.count('failed') == 1, ev)
    J('/api/abort', {}); idle(); os.remove(T + '/slow')
    check('cancel by the user sends nothing', events() == [])

    # tiling: copies on an A3 sheet, one layer per pen, its own registration
    write(DRAW + '/c.svg', '''<svg xmlns="http://www.w3.org/2000/svg" xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape" width="100mm" height="60mm" viewBox="0 0 200 120">
<g inkscape:groupmode="layer" inkscape:label="1" id="a"><path d="M 0 0 L 200 120" style="stroke:#000"/></g>
<g inkscape:groupmode="layer" inkscape:label="2" id="b"><path d="M 20 20 L 40 40" style="stroke:#000"/></g>
</svg>''')
    J('/api/home', {}); idle()
    i = J('/api/layers?file=c.svg')[1]
    check('untiled drawing keeps its page', i['page_w'] == 100 and not i['tiled'], i)
    J('/api/reg/offset', {'file': 'c.svg', 'layer': '1', 'x': 0, 'y': 0})
    lay = {'file': 'c.svg', 'tiling': True, 'rows': 2, 'cols': 3, 'copies': 5, 'margin': 5, 'gap': 3, 'rotate': False, 'optimize': False}
    check('layout saved', J('/api/layout', lay)[0] == 200)
    i = J('/api/layers?file=c.svg')[1]
    check('the sheet is the size of the A3 travel, with 5 copies', i['page_w'] == 430 and len(i['tiles']) == 5 and len(i['layers']) == 2, i)
    b = i['layers'][0]['bounds']
    check('layer 1 spans every copy', [round(v) for v in b] == [5, 5, 311, 128], b)
    check('the offset is the pen\'s: the same for every drawing and layout', i['offset'] == J('/api/layers?file=t.svg')[1]['offset'], i['offset'])
    pv = call('/api/preview?file=c.svg&layer=1')[1].decode()
    check('one group per layer, a tile per copy', pv.count('inkscape:label="1"') == 1 and pv.count('scale(0.5') == 10, pv[:400])
    J('/api/layout', dict(lay, tiling=False))
    off = J('/api/layers?file=c.svg')[1]
    check('tiling off keeps the values but not the sheet', off['page_w'] == 100 and not off['tiled'] and off['layout']['cols'] == 3, off)
    J('/api/layout', lay)
    check('source file unchanged', 'translate' not in open(DRAW + '/c.svg').read())
    J('/api/layout', dict(lay, rotate=True, cols=4, rows=1, copies=4))
    b = J('/api/layers?file=c.svg')[1]['layers'][0]['bounds']
    check('rotated copies', [round(v) for v in b] == [5, 5, 254, 105], b)
    J('/api/layout', dict(lay, cols=5, copies=10))
    l1 = J('/api/layers?file=c.svg')[1]['layers'][0]
    check('copies past the reach block the layer', not l1['ok'], l1)
    check('more copies than places refused', J('/api/layout', dict(lay, copies=7))[0] == 409)
    J('/api/layout', lay)
    J('/api/home', {}); idle(); got.clear()
    J('/api/plot', {'file': 'c.svg', 'layer': '2'}); s = idle()
    check('tiled layer plots', s['msg'].startswith('Done') and open(DATA + '/jobs/job.svg').read().count('scale(0.5') == 10, s['msg'])

    # the home margin moves untiled drawings too, and belongs to the plotter
    J('/api/layout', {'file': 'c.svg', 'rows': 1, 'cols': 1, 'margin': 4, 'gap': 3})
    b = J('/api/layers?file=c.svg')[1]['layers'][0]['bounds']
    check('margin moves an untiled drawing', [round(v) for v in b] == [4, 4, 104, 64], b)
    check('margin applies to other drawings', J('/api/layers?file=t.svg')[1]['layers'][0]['bounds'][0] == 24)
    check('margin shows in the preview', 'translate(8.00000,8.00000)' in call('/api/preview?file=c.svg')[1].decode())
    J('/api/layout', {'file': 'c.svg', 'reset': True})
    check('reset keeps the margin', J('/api/layers?file=c.svg')[1]['layout']['margin'] == 4)
    J('/api/layout', {'file': 'c.svg', 'rows': 1, 'cols': 1, 'margin': 0, 'gap': 3})

    # paper: the smaller of the sheet and the reach is what counts
    i = J('/api/layers?file=c.svg')[1]
    check('default paper is A3 landscape, reach is the limit', i['limits'] == {'x': 408, 'y': 295}, i['limits'])
    J('/api/layout', {'file': 'c.svg', 'rows': 1, 'cols': 1, 'margin': 0, 'gap': 3, 'paper': 'custom', 'paper_w': 90, 'paper_h': 200})
    i = J('/api/layers?file=c.svg')[1]
    check('art past the paper is blocked and said so', i['limits'] == {'x': 90, 'y': 200} and not i['layers'][0]['ok'] and 'the paper ends at 90.0' in i['layers'][0]['why'][0], i['layers'][0])
    J('/api/layout', {'file': 'c.svg', 'rows': 1, 'cols': 1, 'margin': 0, 'gap': 3, 'paper': 'custom', 'paper_w': 104, 'paper_h': 200})
    J('/api/reg/offset', {'file': 'c.svg', 'layer': '1', 'x': 10, 'y': 0})
    l1 = J('/api/layers?file=c.svg')[1]['layers'][0]
    check('the page gets the offset to shift the marks by', J('/api/layers?file=c.svg')[1]['shift'] == [10.0, 0.0])
    check('the paper is checked where the ink lands, not where the carriage goes', l1['ok'] and l1['bounds'][2] > 104, l1)
    J('/api/reg/offset', {'file': 'c.svg', 'layer': '1', 'x': 0, 'y': 0})
    J('/api/layout', {'file': 'c.svg', 'rows': 1, 'cols': 1, 'margin': 0, 'gap': 3, 'paper': 'custom', 'paper_w': 90, 'paper_h': 200})
    check('mark may sit off the paper', J('/api/reg/mark', {'x': 100, 'y': 50})[0] == 200)
    check('mark may not sit past the reach', J('/api/reg/mark', {'x': 406, 'y': 50})[0] == 409)
    J('/api/home', {}); idle()
    J('/api/reg/draw', {'file': 'c.svg', 'layer': '1', 'x': 0, 'y': 0}); s = idle()
    check('mark draws off the paper', s['pos'] == [100.0, 50.0], s)
    J('/api/layout', {'file': 'c.svg', 'rows': 1, 'cols': 1, 'margin': 0, 'gap': 3, 'paper': 'a6', 'orient': 'portrait'})
    i = J('/api/layers?file=c.svg')[1]
    check('portrait paper', i['limits'] == {'x': 105, 'y': 148} and i['layers'][0]['ok'], i['limits'])
    pv = call('/api/preview?file=c.svg&layer=1')[1].decode()
    check('preview frames the whole reach', 'width="408mm"' in pv and 'height="295mm"' in pv and 'viewBox="0 0 816 590"' in pv, pv[:300])
    J('/api/layout', {'file': 'c.svg', 'rows': 1, 'cols': 1, 'margin': 0, 'gap': 3, 'paper': 'superb', 'orient': 'portrait'})
    i = J('/api/layers?file=c.svg')[1]
    pv = call('/api/preview?file=c.svg')[1].decode()
    check('a sheet longer than the reach stretches the preview', i['frame'] == {'x': 408, 'y': 19 * 25.4} and i['limits'] == {'x': 13 * 25.4, 'y': 295}
          and 'width="408mm"' in pv and 'height="482.6mm"' in pv, (i['frame'], i['limits'], pv[:300]))
    J('/api/layout', {'file': 'c.svg', 'rows': 1, 'cols': 1, 'margin': 0, 'gap': 3, 'paper': 'a6', 'orient': 'portrait'})
    write(DRAW + '/p.svg', '<svg xmlns="http://www.w3.org/2000/svg" width="200mm" height="280mm" viewBox="10 10 200 280"><path d="M 20 20 L 50 60" style="stroke:#000"/></svg>')
    i = J('/api/layers?file=p.svg')[1]
    check('bounds are from the page corner', [round(v) for v in i['layers'][0]['bounds']] == [10, 10, 40, 50], i['layers'][0])
    e = J('/api/ends?file=p.svg&layer=all')[1]
    check('start and end of the strokes', e == {'start': [10, 10], 'end': [40, 50]}, e)
    write(DRAW + '/e.svg', '<svg xmlns="http://www.w3.org/2000/svg" width="100mm" height="100mm" viewBox="0 0 100 100"><g transform="translate(5,0)"><path d="m10 10 h10 v10 a1 1 0 012 2 m5 5"/><circle cx="50" cy="50" r="5"/></g><path style="display:none" d="M0 0L1 1"/></svg>')
    e = J('/api/ends?file=e.svg&layer=all')[1]
    check('relative paths, transforms, circles; hidden skipped', e == {'start': [15, 10], 'end': [50, 50]}, e)
    J('/api/home', {}); idle(); J('/api/plot', {'file': 'p.svg', 'layer': 'all'}); idle()
    check('portrait drawing is plotted on the landscape bed', 'width="430mm" height="297mm" viewBox="10 10 430 297"' in open(DATA + '/jobs/job.svg').read())
    check('the loaded paper applies to every drawing', J('/api/layers?file=t.svg')[1]['limits'] == {'x': 105, 'y': 148})
    J('/api/layout', {'file': 'c.svg', 'reset': True})
    check('resetting a layout leaves the paper', J('/api/layers?file=c.svg')[1]['limits'] == {'x': 105, 'y': 148})
    J('/api/layout', {'file': 'c.svg', 'rows': 1, 'cols': 1, 'margin': 0, 'gap': 3, 'paper': 'a3', 'orient': 'landscape'})
    J('/api/layout', {'file': 'c.svg', 'reset': True})

    # vpype, with a stand-in that copies its input
    stub = os.path.join(T, 'vpype')
    write(stub, '''#!/bin/sh
[ "$1" = --version ] && { echo "vpype 9.9"; exit 0; }
echo "VPYPE $@" >> %s
[ -e %s/failvp ] && { echo "bad pipeline" >&2; exit 1; }
src=$3; for a in "$@"; do dst=$a; done; cp "$src" "$dst"
''' % (LOG, T), 0o755)
    c, r = J('/api/settings', {'prep': {'vpype_path': stub}})
    check('vpype path set and detected', c == 200 and r['prep']['version'] == 'vpype 9.9', r.get('prep'))
    check('vpype test button', J('/api/settings/vpype', {})[1]['ok'])
    J('/api/layout', dict(lay, optimize=True))
    i = J('/api/layers?file=c.svg')[1]
    time.sleep(2); i = J('/api/layers?file=c.svg')[1]
    check('optimized sheet becomes ready', i['optimized'] and len(i['layers']) == 2, i)
    check('pipeline passed to vpype', 'linemerge linesimplify reloop linesort write' in calls())
    open(T + '/failvp', 'w').close()
    J('/api/settings', {'prep': {'pipeline': 'linesort'}})
    J('/api/layers?file=c.svg'); time.sleep(2); i = J('/api/layers?file=c.svg')[1]
    check('vpype failure is reported', i.get('error') == 'bad pipeline', i)
    check('plot refused without a prepared sheet', J('/api/plot', {'file': 'c.svg', 'layer': '1'})[0] == 409)
    os.remove(T + '/failvp')
    J('/api/settings', {'prep': {'vpype_path': '/nonexistent', 'pipeline': 'linemerge linesort'}})
    i = J('/api/layers?file=c.svg')[1]
    check('without vpype the sheet still tiles, with a warning', len(i['layers']) == 2 and not i['optimized'] and i['warnings'], i)
    J('/api/layout', {'file': 'c.svg', 'reset': True})
    i = J('/api/layers?file=c.svg')[1]
    check('reset restores the drawing, not the pen offset', i['page_w'] == 100 and i['offset'] == [0.0, 0.0], i)
    check('the page names the drawings folder, with ~ for home', b'saving them to <code>~/drawings</code>' in call('/')[1])
finally:
    srv.terminate(); recv.shutdown(); shutil.rmtree(T, ignore_errors=True)
print('\n%d check(s) failed' % len(fails) if fails else '\nall checks passed')
sys.exit(1 if fails else 0)
