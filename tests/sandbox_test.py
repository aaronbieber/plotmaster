#!/usr/bin/env python3
"""End-to-end test of the server with stand-ins for the engine, so it needs no plotter and no `idrawcli`.

  python3 tests/sandbox_test.py          (needs lxml; svgelements is optional)

It starts the real server in a temporary folder with stub tools (they only log what they were asked to do), a
fake webhook receiver, and checks: layers and limits, the pen offset, the start mark, multi-pen plotting, plotting with a shifted layer, progress and time estimates, and every notification event.
Not covered: real motion, the engine itself, and the page in a browser.
"""
import json, os, re, shutil, site, socket, subprocess, sys, tempfile, threading, time, urllib.error, urllib.request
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
''' % LOG)
write(TOOLS + '/penhelper.py', '''import sys
def log(t):
    open(%r, 'a').write(t + '\\n')
x, y = sys.argv[1:3]
log('HELPER ' + x + ' ' + y)
print('ready', flush=True)
for line in sys.stdin:
    w = line.split()
    log('CMD ' + line.strip())
    if w[0] == 'quit':
        break
    if w[0] in ('go', 'hover'):
        x, y = w[1], w[2]
    else:
        x, y = w[-2], w[-1]
    print('ok', x, y, flush=True)
log('GONE')
''' % LOG)
write(TOOLS + '/plotrun.py', '''import sys, json, os, time
a = sys.argv[1:]
fake = a[0] == '--fake'
f = a[1] if fake else a[0]
open(%r, 'a').write('PLOTRUN %%s\\n' %% ' '.join(sys.argv[1:]))
T = %r
if fake:
    ns = {}
    exec(open(a[a.index('-f') + 1]).read(), ns)
    json.dump({'done': 100.0, 'lines': 3, 'final': True, 'fake': True, 't': 0, 'x': [100.0 * 2000 / ns['speed_pendown'], 10, 5, 50],
               'first': 0, 'down_mm': 60.0, 'lifts': 10,
               **({'head': [20, 20], 'tail': [100, 100]} if os.path.exists(T + '/head') else {})}, open(f, 'w')); sys.exit(0)
if os.path.exists(T + '/fail'):
    print('Error: boom'); sys.exit(1)
if os.path.exists(T + '/slow'):
    json.dump({'done': 30.0, 'lines': 1, 'final': False, 'fake': False, 't': 0}, open(f, 'w')); time.sleep(2)
    now = time.time()     # 60 mm done, having taken twice as long as the commands say
    json.dump({'done': 60.0, 'lines': 2, 'final': False, 'fake': False, 't': now, 'first': now - 120, 'x': [50.0, 6, 4, 30]},
              open(f, 'w')); time.sleep(60); sys.exit(0)
if os.path.exists(T + '/trace'):
    open(f + '.trace', 'w').write(open(T + '/trace').read())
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
    J('/api/settings', {'pen_room': 0})      # most checks below place art by the margin alone; see 'room for pen offsets'
    J('/api/home', {}); s = idle()
    check('homed at 0,0', s['homed'] and s['pos'] == [0.0, 0.0], s)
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
    J('/api/plot', {'file': 't.svg', 'layer': '1'}); s = idle()
    job = open(DATA + '/jobs/job.svg').read()
    check('the job is shifted', 'translate(-1.00000,3.00000)' in job)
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
    J('/api/estimate?file=t.svg'); time.sleep(2)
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
    time.sleep(3); live = J('/api/status')[1]
    # a little over half the work done in about twice the model's time: 55 s of model work left, at about 1.5 times that
    check('time left follows the pace of this plot', live['eta_basis'] == 'pace' and 70 <= live['eta'] <= 100, (live['eta'], live['eta_basis']))
    time.sleep(29); ev = events()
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
    # room for pen offsets: every layer moves in together when the drawing is loaded, as far as it still fits
    J('/api/settings', {'pen_room': 5})
    i = J('/api/layers?file=c.svg')[1]
    b = i['layers'][0]['bounds']
    check('room for pen offsets moves the drawing in', [round(v) for v in b] == [5, 5, 105, 65] and (i['room']['dx'], i['room']['dy']) == (1, 1), (b, i['room']))
    check('all layers move together', [round(v) for v in i['layers'][1]['bounds'][:2]] == [15, 15], i['layers'][1])
    check('the preview shows it moved', 'translate(2.00000,2.00000)' in call('/api/preview?file=c.svg')[1].decode(),
          re.findall(r'translate\([^)]*\)', call('/api/preview?file=c.svg')[1].decode()))
    write(DRAW + '/wide.svg', open(DRAW + '/c.svg').read().replace('width="100mm"', 'width="406mm"').replace('viewBox="0 0 200 120"', 'viewBox="0 0 812 120"')
          .replace('M 0 0 L 200 120', 'M 0 0 L 812 120'))
    J('/api/layout', {'file': 'wide.svg', 'rows': 1, 'cols': 1, 'margin': 0, 'gap': 3})
    w = J('/api/layers?file=wide.svg')[1]
    check('never moved past the reach, and the short sides are named', w['layers'][0]['ok'] and w['room']['dx'] == 2
          and [v[0] for v in w['room']['short']] == ['left', 'right'], w['room'])
    check('negative room refused', J('/api/settings', {'pen_room': -1})[0] == 409)
    J('/api/settings', {'pen_room': 0}); J('/api/layout', {'file': 'c.svg', 'rows': 1, 'cols': 1, 'margin': 4, 'gap': 3})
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

    # multi-pen plot: the gauge, marks drawn with the plot, the swap, the next sheet
    J('/api/reg/offset', {'file': 't.svg', 'layer': '1', 'x': 0, 'y': 0})
    J('/api/home', {}); idle()

    def S(action, **kw):
        r = J('/api/swap', dict(kw, file='t.svg', action=action))
        idle()
        return r

    V = lambda: J('/api/swap?file=t.svg')[1]

    def P(mark=True, layer='1'):
        r = J('/api/plot', {'file': 't.svg', 'layer': layer, 'multi': True, 'mark': mark})
        idle()
        return r

    job = lambda: open(DATA + '/jobs/job.svg').read()
    check('plain until chosen', not V()['active'] and V()['flow'] is None and P()[0] == 409, V())
    S('choose_multi')
    check('choosing multi-pen changes the button, and starts nothing', V()['multi'] and not V()['active'] and V()['flow'] is None, V())
    S('choose_plain')
    check('and back', not V()['multi'])
    S('enter')
    v = V()
    check('entering asks for the gauge, in the middle of the paper', v['flow'] == 'place' and v['box'] == {'x': 194, 'y': 132.5, 'w': 20, 'h': 30}, v)
    S('box', x=300, y=100, w=20, h=30); S('accept_gauge')
    check('then for the pen', V()['flow'] == 'pen' and V()['room'] == 6, V())
    S('holder', pen='black')
    v = V()
    check('the first pen takes the offset in effect', v['flow'] == 'plot' and v['loaded'] == 'black' and v['pens'][0]['offset'] == [0.0, 0.0], v)
    J('/api/reg/start', {'x': 300, 'y': 250, 'turns': 3, 'size': 10})
    P()
    t = job()
    half = ('M 309.50000 100.50000 L 300.50000 100.50000 L 300.50000 109.50000 '
            'M 305.00000 101.00000 L 305.00000 105.00000 L 301.00000 105.00000')
    check('the job is start mark, then gauge mark, then layer', half in t and t.index('M 30') < t.index(half) < t.index('id="l1"'), t[:600])
    v = V()
    check('the plot leaves a mark and asks what next', v['flow'] == 'done' and v['ready'] == 1 and v['marks'] == [{'x': 305, 'y': 105, 'other': None, 'framed': True}]
          and v['layers'] == {'1': 'black'}, v)
    J('/api/reg/start', {'remove': True})
    S('another'); P()
    check('one mark per seating', half not in job() and len(V()['marks']) == 1, V())
    S('spare')
    check('a spare is drawn by the held pen', 'CMD halves old 4 4.5 315.000 105.000' in calls() and V()['ready'] == 2, V())
    S('swap')
    check('with a mark down, swap goes straight to the pen change', V()['flow'] == 'pull' and J('/api/plot', {'file': 't.svg', 'layer': '1'})[0] == 409, V())
    S('kept')
    check('not taken out after all', V()['flow'] == 'done')
    S('swap'); S('pulled')
    n = calls().count('HELPER ')
    S('picked', pen='red')
    v = V()
    check('naming the new pen moves over the mark', v['flow'] == 'center' and v['swap']['hovering'] and v['swap']['new'] and 'CMD hover 305.000 105.000 2' in calls(), v)
    J('/api/penup', {}); idle()
    check('pen up lets go, and a new pen must be centered again', not V()['swap']['hovering'] and S('draw_new')[0] == 409 and S('accept')[0] == 409)
    S('hover'); S('nudge', dx=1, dy=-0.25); S('nudge', dx=1, dy=0)
    check('nudges move over one connection', 'CMD hover 307.000 104.750 2' in calls() and calls().count('HELPER ') == n + 1, calls()[-300:])
    S('draw_new')
    check('second half inked at the guess', 'CMD halves new 4 4.5 307.000 104.750' in calls() and V()['flow'] == 'judge', V())
    S('correct', dx=0.5, dy=0)
    check('a correction goes the other way, into the spare', 'CMD halves new 4 4.5 316.500 104.750' in calls(), calls()[-200:])
    check('the preview shows the miss and the new try', [m['other'] for m in V()['marks']] == [[0.5, 0.0], [0.0, 0.0]], V()['marks'])
    S('accept'); time.sleep(0.5)
    v = V()
    check('accepting saves the pen and applies its offset', v['flow'] == 'ready' and v['loaded'] == 'red' and v['pens'][1]['offset'] == [1.5, -0.25]
          and v['undo'] and J('/api/layers?file=t.svg')[1]['offset'] == [1.5, -0.25], v)
    check('and lets go of the port', calls().rstrip().endswith('GONE'), calls()[-200:])
    S('undo')
    v = V()
    check('undo restores the offset', not v['undo'] and v['pens'][1]['offset'] is None and J('/api/layers?file=t.svg')[1]['offset'] == [0.0, 0.0], v)
    P()
    check('the new pen marks a fresh cell, clear of old ink', 'M 305.00000 111.00000' in job() and V()['ready'] == 1, V()['marks'])

    I = lambda a: J('/api/ink', {'file': 't.svg', 'action': a})
    I('new_sheet')
    v = V()
    check('a new sheet drops marks on the paper and expects no order', v['flow'] == 'plot' and v['marks'] == []
          and v['drawn'] == [] and 'suggest' not in v, v)
    S('swap')
    v = V()
    check('with no mark down, swap draws one first', v['flow'] == 'pull' and len(v['marks']) == 1, v)
    S('leave', pen='black')
    check('leaving after the pen came out asks which is in', not V()['active'] and V()['loaded'] == 'black' and V()['multi'], V())
    S('enter')
    check('coming back confirms the pen; old marks are not trusted', V()['flow'] == 'pen' and V()['ready'] == 0, V())
    S('holder', pen='black')
    open(T + '/slow', 'w').close()
    J('/api/plot', {'file': 't.svg', 'layer': '1', 'multi': True, 'mark': True}); time.sleep(1.5)
    check('the start mark can be moved during a plot, not removed', J('/api/reg/start', {'x': 300, 'y': 250})[0] == 200
          and J('/api/reg/start', {'remove': True})[0] == 409)
    check('plotting is a step of its own', V()['flow'] == 'plotting' and V()['pending']['pen'] == 'black', V())
    J('/api/abort', {}); idle(); os.remove(T + '/slow')
    J('/api/reg/start', {'remove': True})
    check('a cancelled plot asks about the mark', V()['flow'] == 'stopped', V())
    was = J('/api/layers?file=t.svg')[1]['room']
    J('/api/settings', {'pen_room': 12})
    now = J('/api/layers?file=t.svg')[1]['room']
    check('with a layer on the sheet, the drawing stays where it was', (now['dx'], now['dy']) == (was['dx'], was['dy']), (was, now))
    J('/api/settings', {'pen_room': 0})
    S('mark_drawn', yes=False)
    v = V()
    check('no mark: back to plot, the spot stays taken', v['flow'] == 'plot' and v['ready'] == 0 and v['room'] == 4, v)
    J('/api/home', {}); idle(); P()
    S('swap'); S('pulled'); S('picked', pen='red'); S('nudge', dx=1, dy=0)

    srv.terminate(); srv.wait(10)
    srv = subprocess.Popen([sys.executable, ROOT + '/server/server.py'], env=env, cwd=T)
    time.sleep(0.5)
    v = V()
    check('the step survives a restart', v['flow'] == 'center' and v['loaded'] == 'red' and not v['swap']['hovering'], v)
    J('/api/home', {}); idle(); S('hover')
    check('and goes on after Home', V()['swap']['hovering'], V())
    S('accept'); time.sleep(0.5)
    check('a nudged pen may be accepted without drawing', V()['flow'] == 'ready' and V()['pens'][1]['offset'] == [1.0, 0.0], V())
    S('rename', pen='red', to='marker')
    v = V()
    check('a pen can be renamed', v['loaded'] == 'marker' and 'red' not in json.dumps(v['layers']) and v['pens'][1]['name'] == 'marker', v)
    S('spare'); S('spare'); S('spare'); S('spare'); S('spare'); S('spare')
    check('a full gauge is refused', V()['room'] == 0 and S('spare')[0] == 409, V())
    I('new_sheet')
    check('a new sheet frees it', V()['room'] == 6 and V()['marks'] == [])
    S('forget', pen='marker')
    check('forgetting the held pen asks for another', V()['flow'] == 'pen' and V()['loaded'] is None and len(V()['pens']) == 1, V())
    S('leave')
    J('/api/plot', {'file': 't.svg', 'layer': '1'}); idle()
    check('a plain plot draws no mark', 'L 305.00000 105.00000' not in job() and not V()['multi'], V())

    J('/api/reg/offset', {'file': 't.svg', 'layer': '1', 'x': 0, 'y': 0})

    ink = lambda: J('/api/status')[1]['ink']
    segs = lambda: J('/api/ink')[1]['segs']
    I('new_sheet'); I('new_scrap')
    check('both together forget everything', segs() == [] and ink()['crosses'] == [] and not ink()['layers'], ink())
    A3 = {'file': 't.svg', 'rows': 1, 'cols': 1, 'gap': 0, 'paper': 'a3', 'orient': 'landscape'}
    J('/api/reg/offset', {'file': 't.svg', 'layer': '1', 'x': 1, 'y': 2})
    open(T + '/trace', 'w').write('11 12 21 22\n391 102 395 102\n399 9')
    gen = ink()['gen']
    J('/api/plot', {'file': 't.svg', 'layer': '1'}); idle()
    check('what a plot draws is recorded, less its pen offset; a half line is not', segs() == [[10, 10, 20, 20], [390, 100, 394, 100]], segs())
    check('and only the new segments are sent', J('/api/ink?gen=%d&since=1' % gen)[1]['segs'] == [[390, 100, 394, 100]]
          and len(J('/api/ink?gen=stale&since=1')[1]['segs']) == 2)
    os.remove(T + '/trace')
    J('/api/reg/offset', {'file': 't.svg', 'layer': '1', 'x': 0, 'y': 0})
    check('smaller paper', J('/api/layout', dict(A3, paper='custom', paper_w=300, paper_h=200))[0] == 200)
    I('new_sheet')
    check('a new sheet keeps ink off the paper', segs() == [[390, 100, 394, 100]] and ink()['gen'] != gen, segs())
    open(T + '/trace', 'w').write('10 10 20 20\n')
    J('/api/plot', {'file': 't.svg', 'layer': '1'}); idle()
    I('new_scrap')
    check('new scrap keeps ink on the paper', segs() == [[10, 10, 20, 20]], segs())
    os.remove(T + '/trace')
    I('new_sheet')
    J('/api/layout', A3)
    open(DRAW + '/o.svg', 'w').write('<svg xmlns="http://www.w3.org/2000/svg" width="100mm" height="100mm" viewBox="0 0 100 100">'
                                     '<path d="M1 1L9 9" stroke="#ff7800"/><path d="M1 2L9 9" style="stroke:orange"/>'
                                     '<path d="M1 3L9 9" stroke="#ff0000"/><path d="M1 4L9 9" stroke="#008800"/></svg>')
    p = call('/api/preview?file=o.svg')[1]
    check('art near the ink color is shown in another', b'#ff7800' not in p and b'orange' not in p and p.count(b'#7b2d8e') == 2
          and b'#ff0000' in p and b'#008800' in p, p)
    os.remove(DRAW + '/o.svg')

    # a job is worked out from the drawing's own simulation: Plot and Resume do not simulate it again
    open(T + '/head', 'w').close()
    shutil.copy(DRAW + '/t.svg', DRAW + '/k.svg')
    J('/api/layers?file=k.svg')          # loading the drawing is enough to start it
    for _ in range(100):
        if all(e['status'] == 'done' for e in J('/api/estimate?file=k.svg')[1].values()):
            break
        time.sleep(0.2)
    sims = lambda since: [l for l in calls()[since:].splitlines() if 'PLOTRUN --fake' in l and 'jobs/job.svg' in l]
    J('/api/home', {}); idle()
    at = len(calls())
    open(T + '/slow', 'w').close()
    c, r = J('/api/plot', {'file': 'k.svg', 'layer': '1'})
    time.sleep(3)      # the stand-in reports 60 mm after 2 s
    total = J('/api/status')[1]['progress']['total_mm']
    check('plot starts on the known length, without simulating', c == 200 and not sims(at) and total == 100, (r, total, sims(at)))
    check('pause', J('/api/pause', {})[0] == 200)
    idle()
    os.remove(T + '/slow')
    at = len(calls())
    J('/api/resume', {})
    s = idle()
    check('resume takes what was left, without simulating', s['homed'] and not sims(at) and 'res_plot' in calls()[at:]
          and abs(s['progress']['total_mm'] - (total - 60)) < 0.2, (s, total, sims(at)))
    os.remove(T + '/head')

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
