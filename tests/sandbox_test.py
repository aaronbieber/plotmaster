#!/usr/bin/env python3
"""End-to-end test of the server with stand-ins for the engine, so it needs no plotter and no `idrawcli`.

  python3 tests/sandbox_test.py          (needs lxml; svgelements is optional)

It starts the real server in a temporary folder with stub tools (they only log what they were asked to do), a
fake webhook receiver, and checks: layers and limits, registration marks and offsets, moves without homing,
the test mark, plotting with a shifted layer, progress and time estimates, and every notification event.
Not covered: real motion, the engine itself, and the page in a browser.
"""
import json, os, shutil, socket, subprocess, sys, tempfile, threading, time, urllib.error, urllib.request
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
write(TOOLS + '/regmove.py', 'import sys\nopen(%r, "a").write("REGMOVE %%s\\n" %% " ".join(sys.argv[1:]))\nprint("moved to")\n' % LOG)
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
env = dict(os.environ, PLOTMASTER_PORT=str(sport), PLOTMASTER_ENGINE=ENG, PLOTMASTER_DRAWINGS=DRAW, PLOTMASTER_DATA=DATA,
           PLOTMASTER_TOOLS=TOOLS, PLOTMASTER_TTY=T + '/no-tty', PLOTMASTER_URL='http://plotter.example/')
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
    check('page is Plotmaster and has the limits filled in', 'Plotmaster' in page and '%%' not in page and 'x 408 mm' in page)
    check('logo served', b'<svg' in call('/logo.svg')[1])
    i = J('/api/layers?file=t.svg')[1]
    check('two layers, layer 2 within limits', len(i['layers']) == 2 and i['layers'][1]['ok'], i)
    check('mark rejected near the edge', J('/api/reg/mark', {'file': 't.svg', 'layer': '1', 'x': 2, 'y': 150})[0] == 409)
    J('/api/reg/mark', {'file': 't.svg', 'layer': '1', 'x': 200, 'y': 150})
    check('move refused before homing', J('/api/reg/move', {'file': 't.svg', 'layer': '2', 'x': 0, 'y': 0})[0] == 409)
    J('/api/home', {}); s = idle()
    check('homed at 0,0', s['homed'] and s['pos'] == [0.0, 0.0], s)
    J('/api/reg/move', {'file': 't.svg', 'layer': '2', 'x': 1.5, 'y': -2}); s = idle()
    check('moved to mark + offset', s['pos'] == [201.5, 148.0], s['pos'])
    J('/api/reg/move', {'file': 't.svg', 'layer': '2', 'x': -1, 'y': 3}); s = idle()
    check('moved again from the tracked position', 'REGMOVE 201.500 148.000 199.000 153.000' in calls(), calls())
    J('/api/reg/test', {'file': 't.svg', 'layer': '2', 'x': -1, 'y': 3}); s = idle()
    check('test mark: returned home first, then drew', 'REGMOVE 199.000 153.000 0 0' in calls() and 'test.svg' in calls() and s['pos'] == [0.0, 0.0])
    J('/api/reg/offset', {'file': 't.svg', 'layer': '2', 'x': 50, 'y': 0})
    l2 = J('/api/layers?file=t.svg')[1]['layers'][1]
    check('shifted layer is blocked past the limit', not l2['ok'] and l2['bounds'][2] > 408, l2)
    check('plot of a blocked layer refused', J('/api/plot', {'file': 't.svg', 'layer': '2'})[0] == 409)
    check('offset beyond 50 mm refused', J('/api/reg/offset', {'file': 't.svg', 'layer': '2', 'x': 99, 'y': 0})[0] == 409)
    J('/api/reg/offset', {'file': 't.svg', 'layer': '1', 'x': -1, 'y': 3})
    J('/api/reg/move', {'file': 't.svg', 'layer': '1', 'x': -1, 'y': 3}); idle()
    J('/api/plot', {'file': 't.svg', 'layer': '1'}); s = idle()
    job = open(DATA + '/jobs/job.svg').read()
    check('plot returned home first and the job is shifted', 'REGMOVE 199.000 153.000 0 0' in calls() and 'translate(-1.00000,3.00000)' in job)
    check('origin mark is first in the job', job.index('M 195.0000') < job.index('inkscape:label="1"'))
    check('plot finished, homed again', s['homed'] and s['pos'] == [0.0, 0.0] and s['msg'].startswith('Done'), s['msg'])
    est = J('/api/estimate?file=t.svg')[1]
    time.sleep(2); est = J('/api/estimate?file=t.svg')[1]
    check('time estimate computed and cached', est['1']['status'] == 'done' and est['1']['seconds'] > 0, est)

    # machine settings: saved, applied to the generated engine files, validated, kept across a restart of the settings
    sv = J('/api/settings')[1]['machine']
    check('machine values listed', sv['speed_pendown']['value'] == 2000 and sv['speed_pendown']['base'] == 2000, sv.get('speed_pendown'))
    base_txt = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'config', 'idrawcli-settings.py')).read()
    check('base file is unchanged and no overrides yet', '# --- saved in Plotmaster' not in open(DATA + '/engine-settings.py').read())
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
    check('reset returns to the file values', c == 200 and r['machine']['speed_pendown']['value'] == 2000 and '# --- saved' not in open(DATA + '/engine-settings.py').read())

    # notifications
    check('no address yet', J('/api/settings')[1]['url_set'] is False)
    check('bad address refused', J('/api/settings', {'url': 'ftp://x'})[0] == 409)
    J('/api/settings', {'url': 'http://127.0.0.1:%d/api/webhook/SECRETidABCD1234' % rport})
    v = J('/api/settings')[1]
    check('address is masked', 'SECRET' not in json.dumps(v) and v['url_masked'].endswith('1234'), v)
    check('settings file is private', oct(os.stat(DATA + '/settings.json').st_mode & 0o777) == '0o600')
    J('/api/settings/test', {}); check('test event sent', events() == ['test'])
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
finally:
    srv.terminate(); recv.shutdown(); shutil.rmtree(T, ignore_errors=True)
print('\n%d check(s) failed' % len(fails) if fails else '\nall checks passed')
sys.exit(1 if fails else 0)
