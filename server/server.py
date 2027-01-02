#!/usr/bin/env python3
"""Plotmaster: a web page and service that drives an iDraw (DrawCore) pen plotter through its `idrawcli` engine.

Home, pick a drawing from a folder (a Samba share, say), preview and plot one layer at a time, pause, resume,
cancel, alignment across pen swaps, time estimates and webhook notifications.
Stdlib HTTP server; geometry via lxml + svgelements. Settings come from PLOTMASTER_* environment variables
(see the README). LAN only, no login: anyone who can reach the page can move the plotter.
"""
import hashlib
import html
import shlex
import shutil
import copy
import glob
import colorsys
import json
import math
import os
import re
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from lxml import etree

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import layout  # noqa: E402
import swap  # noqa: E402
import timing  # noqa: E402

try:
    from svgelements import Path as SEPath
except Exception:  # path bounds are then skipped
    SEPath = None

def _env(name, default):
    return os.environ.get(name, default)


def home_relative(path):
    """The path with the service user's home folder written as ~, for showing on the page."""
    home = os.path.expanduser('~').rstrip('/')
    return '~' + path[len(home):] if home and (path == home or path.startswith(home + '/')) else path


def _dir(name, xdg, fallback):
    """One of Plotmaster's folders: PLOTMASTER_<name>_DIR, else the XDG base folder plus 'plotmaster'."""
    base = os.environ.get(xdg) or os.path.expanduser(fallback)
    return os.path.expanduser(os.environ.get('PLOTMASTER_%s_DIR' % name) or os.path.join(base, 'plotmaster'))


HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)                                   # the Plotmaster folder
CONFIG = _dir('CONFIG', 'XDG_CONFIG_HOME', '~/.config')       # what you set: settings files
STATE = _dir('STATE', 'XDG_STATE_HOME', '~/.local/state')     # what Plotmaster remembers: jobs, marks, layouts, logs
CACHE = _dir('CACHE', 'XDG_CACHE_HOME', '~/.cache')           # safe to delete: estimates, prepared sheets, generated files
SHARE = _dir('DATA', 'XDG_DATA_HOME', '~/.local/share')
ENGINE = os.path.expanduser(_env('PLOTMASTER_ENGINE', SHARE))  # holds venv/ with idrawcli (the maker's engine)
BASE = ENGINE
DRAW = os.path.expanduser(_env('PLOTMASTER_DRAWINGS', '~/drawings'))   # the folder the SVGs are dropped in
JOBS = os.path.join(STATE, 'jobs')
PY = ENGINE + '/venv/bin/python'
CLI = ENGINE + '/venv/bin/idrawcli'


def _base_file(name, filename):
    """An engine settings file: the variable if set, else your copy in the config folder, else the shipped default."""
    mine = os.path.join(CONFIG, filename)
    return os.path.expanduser(_env(name, mine if os.path.exists(mine) else os.path.join(ROOT, 'config', filename)))


# The engine reads generated copies in the cache folder: the base file plus the machine values saved in Settings.
BASE_SETTINGS = _base_file('PLOTMASTER_SETTINGS', 'idrawcli-settings.py')
BASE_ORIGIN_SETTINGS = _base_file('PLOTMASTER_ORIGIN_SETTINGS', 'idrawcli-origin-settings.py')
SETTINGS = os.path.join(CACHE, 'engine-settings.py')
ORIGIN_SETTINGS = os.path.join(CACHE, 'engine-origin-settings.py')
PORT = int(_env('PLOTMASTER_PORT', _env('PLOTTER_PORT', '80')))
# The models the iDraw Inkscape extension offers. travel: the engine's figure (mm). param: the engine setting that
# holds the Y travel. trim: how much short of it the engine's own homing move stops (A4 only).
MODELS = {
    1: {'name': 'iDraw A4', 'paper': 'a4', 'x': 300.0, 'y': 210.0, 'param': 'y_travel_default', 'trim': 5.0},
    2: {'name': 'iDraw A3', 'paper': 'a3', 'x': 430.0, 'y': 297.0, 'param': 'y_travel_V3A3', 'trim': 0.0},
    6: {'name': 'iDraw A2', 'paper': 'a2', 'x': 594.0, 'y': 432.0, 'param': 'y_travel_SEA2', 'trim': 0.0},
    5: {'name': 'iDraw A1', 'paper': 'a1', 'x': 864.0, 'y': 594.0, 'param': 'y_travel_SEA1', 'trim': 0.0},
    8: {'name': 'iDraw A0', 'paper': 'a0', 'x': 1189.0, 'y': 841.0, 'param': 'y_travel_SEA0', 'trim': 0.0},
}
MAX_MARGIN = 100.0
os.environ['PLOTMASTER_SETTINGS'] = SETTINGS      # the helper scripts read it too

NS_I = 'http://www.inkscape.org/namespaces/inkscape'
LAB = '{%s}label' % NS_I
GM = '{%s}groupmode' % NS_I
for _d in (CONFIG, CACHE, JOBS):
    os.makedirs(_d, exist_ok=True)
TOOLS = os.path.expanduser(_env('PLOTMASTER_TOOLS', os.path.join(ROOT, 'tools')))   # tests point this at stand-ins
PLOTRUN = TOOLS + '/plotrun.py'          # runs idrawcli and counts the X/Y moves it sends (progress)
PROG = os.path.join(JOBS, 'progress.json')
PROG_TOTAL = os.path.join(JOBS, 'progress_total.json')
STALL_S = 20                            # no moves sent for this long during a plot: warn
TTY = _env('PLOTMASTER_TTY', '/dev/ttyACM0')
PROG_EST = os.path.join(JOBS, 'progress_est.json')   # the simulated run behind an estimate
EST_FILE = os.path.join(CACHE, 'estimates.json')
# time model fitted to two real runs (2026-12-21): pen-down length, pen-up length, pen lifts
TIMING = timing.Log(os.path.join(STATE, 'timing.jsonl'))   # observed plot timing and the factors fitted to it
REGMOVE = TOOLS + '/regmove.py'          # pen-up move from the tracked head position to another, no homing
PENHELPER = TOOLS + '/penhelper.py'      # holds the port during a pen swap
REG_FILE = os.path.join(STATE, 'registration.json')
HOVER = 2.0                             # mm above the pen-down height that a pen hovers at over a mark
OFFSET_KEY = '#offset'                  # and its one x/y offset, for whatever pen is fitted
START_KEY = '#start'                      # where the start mark is, if one is placed
SPIRAL_KEY = '#spiral'                    # its turns and size (kept when the mark is removed)
SPIRAL = {'turns': 5, 'size': 10.0}       # defaults; size is the diameter in mm
MAX_SHIFT = 50.0                        # mm: largest pen offset accepted
SVGNS = '{http://www.w3.org/2000/svg}'
CFG_FILE = os.path.join(CONFIG, 'settings.json')    # webhook URL (a credential: mode 600) and which events to send
NOTIFY_LOG = os.path.join(STATE, 'notify.log')
PAGE_URL = _env('PLOTMASTER_URL', '')    # older installs: used until a page address is saved in Settings
MILESTONES = (0.25, 0.5, 0.75)
LAYOUT_FILE = os.path.join(STATE, 'layouts.json')   # tiling and vpype choice, per drawing
PREP = os.path.join(CACHE, 'prepared')              # tiled and optimized copies (a cache)
PIPELINE = 'linemerge linesimplify reloop linesort'
_IN = 25.4
PAPERS = [  # id, name, short side mm, long side mm
    ('letter', 'US Letter (8.5 x 11 in)', 8.5 * _IN, 11 * _IN), ('legal', 'US Legal (8.5 x 14 in)', 8.5 * _IN, 14 * _IN),
    ('tabloid', 'US Tabloid (11 x 17 in)', 11 * _IN, 17 * _IN), ('superb', 'Super B (13 x 19 in)', 13 * _IN, 19 * _IN),
    ('halfletter', 'US Half Letter (5.5 x 8.5 in)', 5.5 * _IN, 8.5 * _IN),
    ('archa', 'US Arch A (9 x 12 in)', 9 * _IN, 12 * _IN), ('archb', 'US Arch B (12 x 18 in)', 12 * _IN, 18 * _IN),
    ('a2', 'A2 (420 x 594 mm)', 420, 594), ('a3', 'A3 (297 x 420 mm)', 297, 420), ('a4', 'A4 (210 x 297 mm)', 210, 297),
    ('a5', 'A5 (148 x 210 mm)', 148, 210), ('a6', 'A6 (105 x 148 mm)', 105, 148), ('b4', 'B4 (250 x 353 mm)', 250, 353),
    ('b5', 'B5 (176 x 250 mm)', 176, 250), ('a1', 'A1 (594 x 841 mm)', 594, 841), ('a0', 'A0 (841 x 1189 mm)', 841, 1189), ('12x12', '12 x 12 in', 12 * _IN, 12 * _IN),
]
EDGE = 0.05      # mm: art drawn exactly on the edge is not over it

lock = threading.RLock()
state = {
    'busy': None,        # 'home' | 'plot' | 'abort' | 'penup' | 'swap' | None
    'paused': False,     # a plot was paused; the job file holds its progress
    'pausing': False,    # a pause was requested, waiting for the engine to stop
    'homed': False,
    'msg': 'Not homed yet: press Home before plotting.',
    'proc': None,
    'started': None,
    'job': None,
    'tail': '',
    'ran': 0,            # seconds spent plotting (pauses excluded)
    'ptotal': 0.0,       # mm of X/Y moves in this run (from the simulated pre-run)
    'pbase': 0.0,        # fraction already done before this run (after a pause)
    'baseline': None,    # identity of the USB device node once moves start flowing
    'last': None,        # (mm sent, time) to spot a stall
    'pause_t': None,
    'est': None,         # estimated total seconds of the running job, as predicted at its start
    'tx': None,          # what this run's commands should take (timing.py), from its simulated run
    'before': (0.0, None),  # (seconds, work done) of the same plot ahead of a pause
    'watch': None,       # cuts the running engine's progress into timing observations
    'rest': None,        # (mm, timing figures) left at a pause
    'fail_sent': False,  # a failure notification went out for this job
    'ms': set(),         # progress milestones already announced for this job
    'pos': None,         # head position (x, y) in page mm while homed; (0, 0) is the home corner
}


# ---------------------------------------------------------------- geometry
def to_mm(val, default_px=None):
    if val is None:
        return default_px
    m = re.fullmatch(r'\s*([0-9.eE+-]+)\s*([a-z%]*)\s*', val)
    if not m:
        return default_px
    n, u = float(m.group(1)), m.group(2)
    f = {'mm': 1.0, 'cm': 10.0, 'in': 25.4, 'pt': 25.4 / 72, 'pc': 25.4 / 6, 'px': 25.4 / 96, '': 25.4 / 96}
    return n * f.get(u, 25.4 / 96)


def page_info(root):
    """Return (width_mm, height_mm, scale mm per user unit)."""
    vb = root.get('viewBox')
    w = to_mm(root.get('width'))
    h = to_mm(root.get('height'))
    if vb:
        v = [float(x) for x in re.split(r'[ ,]+', vb.strip())]
        sx = (w / v[2]) if w else 25.4 / 96
        sy = (h / v[3]) if h else sx
        return (w or v[2] * sx), (h or v[3] * sy), sx
    s = 25.4 / 96
    return (w or 0), (h or 0), s


def mat_mul(a, b):
    return [a[0] * b[0] + a[2] * b[1], a[1] * b[0] + a[3] * b[1],
            a[0] * b[2] + a[2] * b[3], a[1] * b[2] + a[3] * b[3],
            a[0] * b[4] + a[2] * b[5] + a[4], a[1] * b[4] + a[3] * b[5] + a[5]]


def parse_tf(tf):
    M = [1, 0, 0, 1, 0, 0]
    for name, args in re.findall(r'(\w+)\(([^)]*)\)', tf or ''):
        v = [float(x) for x in re.split(r'[ ,]+', args.strip()) if x]
        if name == 'matrix' and len(v) == 6:
            m = v
        elif name == 'translate':
            m = [1, 0, 0, 1, v[0], v[1] if len(v) > 1 else 0]
        elif name == 'scale':
            m = [v[0], 0, 0, v[-1], 0, 0]
        elif name == 'rotate':
            a = math.radians(v[0])
            c, s = math.cos(a), math.sin(a)
            m = [c, s, -s, c, 0, 0]
            if len(v) == 3:
                m = mat_mul(mat_mul([1, 0, 0, 1, v[1], v[2]], m), [1, 0, 0, 1, -v[1], -v[2]])
        elif name == 'skewX':
            m = [1, 0, math.tan(math.radians(v[0])), 1, 0, 0]
        elif name == 'skewY':
            m = [1, math.tan(math.radians(v[0])), 0, 1, 0, 0]
        else:
            continue
        M = mat_mul(M, m)
    return M


def local_pts(e):
    n = etree.QName(e).localname
    f = lambda k, d=0.0: float(e.get(k, d) or d)  # noqa: E731
    try:
        if n in ('polygon', 'polyline'):
            v = [float(x) for x in re.split(r'[ ,]+', e.get('points', '').strip()) if x]
            return list(zip(v[0::2], v[1::2]))
        if n == 'line':
            return [(f('x1'), f('y1')), (f('x2'), f('y2'))]
        if n == 'rect':
            x, y, w, h = f('x'), f('y'), f('width'), f('height')
            return [(x, y), (x + w, y), (x + w, y + h), (x, y + h)]
        if n == 'circle':
            cx, cy, r = f('cx'), f('cy'), f('r')
            return [(cx - r, cy - r), (cx + r, cy + r)]
        if n == 'ellipse':
            cx, cy, rx, ry = f('cx'), f('cy'), f('rx'), f('ry')
            return [(cx - rx, cy - ry), (cx + rx, cy + ry)]
        if n == 'path' and SEPath is not None:
            b = SEPath(e.get('d', '')).bbox()
            if b:
                return [(b[0], b[1]), (b[2], b[3])]
    except Exception:
        return []
    return []


def hidden(e):
    st = e.get('style') or ''
    return 'display:none' in st.replace(' ', '') or e.get('display') == 'none'


def bounds(root):
    """Bounding box (mm) of the visible drawing geometry, or None."""
    _, _, s = page_info(root)
    vb = root.get('viewBox')
    minx, miny = [float(v) for v in re.split(r'[ ,]+', vb.strip())][:2] if vb else (0.0, 0.0)
    pts = []

    def walk(e, M):
        if not isinstance(e.tag, str) or hidden(e):
            return
        n = etree.QName(e).localname
        if n in ('defs', 'metadata', 'namedview', 'title', 'desc'):
            return
        M2 = mat_mul(M, parse_tf(e.get('transform')))
        for x, y in local_pts(e):
            pts.append(((M2[0] * x + M2[2] * y + M2[4] - minx) * s, (M2[1] * x + M2[3] * y + M2[5] - miny) * s))
        for c in e:
            walk(c, M2)

    walk(root, [1, 0, 0, 1, 0, 0])
    if not pts:
        return None
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return [min(xs), min(ys), max(xs), max(ys)]


# ---------------------------------------------------------------- layers
def layer_groups(root):
    """('label'|'inkscape'|'none', {key: [groups]}) in display order."""
    nums = [g for g in root.iter('{*}g') if re.fullmatch(r'\d+', g.get(LAB) or '')]
    if nums:
        d = {}
        for g in nums:
            d.setdefault(g.get(LAB), []).append(g)
        return 'label', dict(sorted(d.items(), key=lambda kv: int(kv[0])))
    ink = [g for g in root.iter('{*}g')
           if g.get(GM) == 'layer' and 'page bounds' not in (g.get(LAB) or '').lower()]
    if ink:
        return 'inkscape', {(g.get('id') or str(i)): [g] for i, g in enumerate(ink)}
    return 'none', {'all': []}


def set_hidden(g, hide):
    st = [p for p in (g.get('style') or '').split(';') if p.strip() and not p.strip().replace(' ', '').startswith('display:')]
    if hide:
        st.append('display:none')
    else:
        st.append('display:inline')
    g.set('style', ';'.join(st))


def layer_svg(path, key):
    """Parse the file and return the root with only layer `key` visible."""
    tree = etree.parse(path)
    root = tree.getroot()
    kind, layers = layer_groups(root)
    if kind != 'none':
        if key not in layers:
            raise KeyError(key)
        for k, gs in layers.items():
            for g in gs:
                set_hidden(g, k != key)
    return root


def safe_file(name):
    name = os.path.basename(name or '')
    p = os.path.join(DRAW, name)
    if not name.lower().endswith('.svg') or not os.path.isfile(p):
        raise FileNotFoundError(name)
    return p


# ---------------------------------------------------------------- preparation (tiling, vpype)
LAYOUTS = {}
prep_cv = threading.Condition(lock)
prep_queue = []          # (output path, argv) waiting for vpype
prep_running = [None]    # output path being made
prep_errors = {}         # output path -> message
_versions = {}


class NotReady(Exception):
    pass


def prep_cfg():
    d = {'vpype_path': '', 'optimize': False, 'pipeline': PIPELINE, 'gap': 3.0}
    d.update(CFG.get('prep') or {})
    return d


def vpype_path():
    p = os.path.expanduser(prep_cfg()['vpype_path'])
    if p:
        return p if os.path.isfile(p) and os.access(p, os.X_OK) else ''
    for c in (SHARE + '/vpype/bin/vpype', ENGINE + '/venv/bin/vpype'):
        if os.access(os.path.expanduser(c), os.X_OK):
            return os.path.expanduser(c)
    return shutil.which('vpype') or ''


def vpype_version(path):
    if not path:
        return ''
    if path not in _versions:
        try:
            r = subprocess.run([path, '--version'], capture_output=True, text=True, timeout=60)
        except (OSError, subprocess.TimeoutExpired):
            return ''
        if r.returncode or not r.stdout.strip():
            return ''
        _versions[path] = r.stdout.strip().splitlines()[-1]
    return _versions[path]


def vpype_argv(exe, pipeline, src, dst):
    return [exe, 'read', '--no-crop', src] + shlex.split(pipeline) + ['write', '--format', 'svg', dst]


def loaded_paper():
    """What the operator has taped down: one setting for the machine, whichever drawing is selected."""
    d = {'paper': model()['paper'], 'orient': 'landscape', 'paper_w': 297.0, 'paper_h': 210.0, 'margin': 0.0}
    d.update(CFG.get('paper') or {})
    return d


def layout_of(name):
    c = prep_cfg()
    d = {'tiling': False, 'rows': 1, 'cols': 1, 'copies': 1, 'gap': c['gap'], 'rotate': False, 'optimize': None}
    d.update(LAYOUTS.get(name) or {})
    d.update(loaded_paper())
    return d


def plotter():
    """The machine: its model, and how much of each axis the head cannot use at the far end."""
    d = {'model': file_model(), 'margin_x': 0.0, 'margin_y': 0.0}
    d.update(CFG.get('plotter') or {})
    return d


def file_model():
    ns = {}
    try:
        exec(open(BASE_SETTINGS).read(), {}, ns)
    except OSError:
        pass
    return ns.get('model') if ns.get('model') in MODELS else 2


def model():
    return MODELS[plotter()['model']]


def reach():
    """(x, y) mm the pen can get to from home. Home is the top-left corner, which has no margin."""
    p, m = plotter(), model()
    return m['x'] - p['margin_x'], m['y'] - m['trim'] - p['margin_y']


def paper_size(lay):
    if lay['paper'] == 'custom':
        return lay['paper_w'], lay['paper_h']
    short, long_ = next(((p[2], p[3]) for p in PAPERS if p[0] == lay['paper']), (297, 420))
    return (long_, short) if lay['orient'] == 'landscape' else (short, long_)


def limits_of(name):
    """(x, y) mm the art of this drawing may reach: the paper or the pen, whichever ends first."""
    w, h = paper_size(layout_of(name))
    rx, ry = reach()
    return min(rx, w), min(ry, h)


def on_bed(root):
    """Put the drawing on a page the size of the machine's travel, top-left corners together.

    The engine places art by the page: it turns portrait pages and clips to small ones. With one fixed page,
    what the preview shows is where the pen goes.
    """
    w, h, s = page_info(root)
    vb = root.get('viewBox')
    minx, miny = [float(v) for v in re.split(r'[ ,]+', vb.strip())][:2] if vb else (0.0, 0.0)
    W, H = model()['x'], model()['y']
    root.set('width', '%gmm' % W)
    root.set('height', '%gmm' % H)
    root.set('viewBox', '%.8g %.8g %.8g %.8g' % (minx, miny, W / s, H / s))
    root.attrib.pop('preserveAspectRatio', None)
    return root


def frame_of(name):
    """(x, y) mm the preview shows: on each axis the longer of the pen's reach and the paper."""
    w, h = paper_size(layout_of(name))
    rx, ry = reach()
    return max(rx, w), max(ry, h)


def preview_frame(root, name):
    """Show the pen's reach and the whole sheet, whatever the size of the art."""
    _, _, s = page_info(root)
    minx, miny = [float(v) for v in root.get('viewBox').split()][:2]
    fx, fy = frame_of(name)
    root.set('width', '%gmm' % fx)
    root.set('height', '%gmm' % fy)
    root.set('viewBox', '%.8g %.8g %.8g %.8g' % (minx, miny, fx / s, fy / s))
    return root


def is_tiled(lay):
    return bool(lay['tiling']) and (lay['rows'] * lay['cols'] > 1 or lay['rotate'])


def reg_id(name):
    """Registration belongs to the drawing and its layout: moving the copies must not reuse an old mark."""
    lay = layout_of(name)
    if not is_tiled(lay):
        return name
    return '%s#%dx%d n%d m%g g%g r%d' % (name, lay['rows'], lay['cols'], lay['copies'], lay['margin'], lay['gap'], lay['rotate'])


def digest(*parts):
    return hashlib.sha1(json.dumps(parts).encode()).hexdigest()[:16]


def prep_trim():
    files = sorted((os.path.join(PREP, f) for f in os.listdir(PREP)), key=os.path.getmtime, reverse=True)
    for f in files[24:]:
        try:
            os.remove(f)
        except OSError:
            pass


def effective(name):
    """What gets plotted for a drawing: its path, a tag that changes with the content, and layout facts."""
    src = safe_file(name)
    mtime = os.path.getmtime(src)
    lay = layout_of(name)
    tiled = is_tiled(lay)
    want = prep_cfg()['optimize'] if lay['optimize'] is None else lay['optimize']
    exe = vpype_path() if want else ''
    out = {'path': src, 'tag': str(int(mtime)), 'ready': True, 'error': '', 'warnings': [], 'tiles': [],
           'tiled': tiled, 'optimized': bool(exe), 'layout': lay}
    if want and not exe:
        out['warnings'].append('vpype was not found, so paths are not reordered. See Settings.')
    if not tiled and not exe:
        return out
    root = etree.parse(src).getroot()
    page = page_info(root)
    kind, layers = layer_groups(root)
    if kind != 'none' and layout.loose_art(root, [g for gs in layers.values() for g in gs]):
        out['warnings'].append('Some art is outside every layer: it is plotted with each pen.')
    if tiled:
        out['tiles'] = [list(r) for r in layout.tile_rects(page[0], page[1], lay)]
    geo = [name, mtime, os.path.getsize(src), tiled] + ([lay[k] for k in ('rows', 'cols', 'copies', 'margin', 'gap', 'rotate')] if tiled else [])
    sheet = (model()['x'], model()['y'])
    if tiled:
        geo += list(sheet)
    tag = digest('t1', geo)
    tiledfile = os.path.join(PREP, tag + '.svg')
    with lock:
        if not os.path.isfile(tiledfile):
            os.makedirs(PREP, exist_ok=True)
            doc = layout.build(root, layer_groups, page, lay, tiled, sheet)
            etree.ElementTree(doc).write(tiledfile + '.tmp')
            os.replace(tiledfile + '.tmp', tiledfile)
            prep_trim()
    out.update(path=tiledfile, tag=tag)
    if exe:
        pipeline = prep_cfg()['pipeline']
        tag = digest('o1', geo, pipeline, exe, vpype_version(exe))
        done = os.path.join(PREP, tag + '.svg')
        out.update(path=done, tag=tag)
        if not os.path.isfile(done):
            out['ready'] = False
            with prep_cv:
                if done in prep_errors:
                    out['error'] = prep_errors[done]
                elif prep_running[0] != done and not any(q[0] == done for q in prep_queue):
                    prep_queue.append((done, vpype_argv(exe, pipeline, tiledfile, done + '.tmp')))
                    prep_cv.notify()
    return out


def prep_worker():
    while True:
        with prep_cv:
            while not prep_queue:
                prep_cv.wait()
            item = None if state['busy'] or state['paused'] else prep_queue.pop(0)   # never next to a plot
            if item:
                prep_running[0] = item[0]
        if item is None:
            time.sleep(1)
            continue
        done, argv = item
        err = ''
        try:
            r = subprocess.run(['nice', '-n', '10'] + argv, capture_output=True, text=True, timeout=900)
            if r.returncode or not os.path.isfile(done + '.tmp'):
                err = ((r.stderr or r.stdout).strip().splitlines() or ['vpype failed'])[-1][:300]
            else:
                os.replace(done + '.tmp', done)
                prep_trim()
        except Exception as e:  # noqa: BLE001
            err = str(e)[:300]
        with prep_cv:
            if err:
                prep_errors[done] = err
            prep_running[0] = None


def source_path(name):
    e = effective(name)
    if not e['ready']:
        raise NotReady(e['error'] or 'The drawing is still being prepared: try again in a moment.')
    return e['path']


def layouts_load():
    d = read_json(LAYOUT_FILE)
    if isinstance(d, dict):
        LAYOUTS.update(d)


def layout_post(data):
    name = os.path.basename(data.get('file') or '')
    safe_file(name)
    with lock:
        if state['busy'] or state['paused']:
            return False, 'The layout can only change while the plotter is idle.'
        if data.get('reset'):
            LAYOUTS.pop(name, None)
        else:
            try:
                rows = int(num(data.get('rows'), 1, 20, 'rows'))
                cols = int(num(data.get('cols'), 1, 20, 'columns'))
                old = loaded_paper()
                paper = data.get('paper') or old['paper']
                if paper != 'custom' and paper not in [p[0] for p in PAPERS]:
                    raise ValueError('unknown paper size')
                orient = data.get('orient') or old['orient']
                if orient not in ('landscape', 'portrait'):
                    raise ValueError('unknown orientation')
                new_paper = {'paper': paper, 'orient': orient,
                             'paper_w': num(data.get('paper_w') or old['paper_w'], 20, 2000, 'paper width'),
                             'paper_h': num(data.get('paper_h') or old['paper_h'], 20, 2000, 'paper height'),
                             'margin': num(old['margin'] if data.get('margin') in (None, '') else data['margin'], 0, 200, 'margin')}
                LAYOUTS[name] = {'tiling': bool(data.get('tiling')), 'rows': rows, 'cols': cols,
                                 'copies': int(num(data.get('copies') or rows * cols, 1, rows * cols, 'copies')),
                                 'gap': num(data.get('gap'), 0, 100, 'gap'),
                                 'rotate': bool(data.get('rotate')), 'optimize': bool(data.get('optimize'))}
            except ValueError as e:
                return False, str(e)
            CFG['paper'] = new_paper
            cfg_save()
        prep_errors.clear()
        tmp = LAYOUT_FILE + '.tmp'
        with open(tmp, 'w') as f:
            json.dump(LAYOUTS, f)
        os.replace(tmp, LAYOUT_FILE)
    return True, 'saved'


def vpype_test(data):
    if state['busy'] or state['paused']:
        return False, 'Test vpype while the plotter is idle.'
    c = prep_cfg()
    exe = os.path.expanduser((data.get('vpype_path') or '').strip()) or vpype_path()
    if not exe or not vpype_version(exe):
        return False, 'vpype did not run from %s' % (exe or 'any known place')
    src, dst = os.path.join(JOBS, 'vpype_test.svg'), os.path.join(JOBS, 'vpype_test_out.svg')
    with open(src, 'w') as f:
        f.write('<svg xmlns="http://www.w3.org/2000/svg" width="20mm" height="20mm" viewBox="0 0 20 20">'
                '<path d="M1 1L10 10" stroke="#000" fill="none"/></svg>')
    try:
        r = subprocess.run(vpype_argv(exe, data.get('pipeline') or c['pipeline'], src, dst), capture_output=True, text=True, timeout=120)
    except (OSError, ValueError, subprocess.TimeoutExpired) as e:
        return False, str(e)
    if r.returncode:
        return False, ((r.stderr or r.stdout).strip().splitlines() or ['vpype failed'])[-1][:300]
    return True, 'Works: %s with this pipeline.' % vpype_version(exe)


_layer_cache = {}


def layer_count(path, mtime):
    k = (path, mtime)
    if k not in _layer_cache:
        try:
            kind, layers = layer_groups(etree.parse(path).getroot())
            _layer_cache[k] = len(layers) if kind != 'none' else 1
        except Exception:  # noqa: BLE001
            _layer_cache[k] = None
    return _layer_cache[k]


_bounds_cache = {}


def info_for(name):
    eff = effective(name)
    lx, ly = limits_of(name)
    rx, ry = reach()
    pw, ph = paper_size(eff['layout'])
    fx, fy = frame_of(name)
    base = {'file': name, 'limits': {'x': lx, 'y': ly}, 'area': {'x': rx, 'y': ry}, 'paper': {'w': pw, 'h': ph},
            'frame': {'x': fx, 'y': fy},
            'papers': [[p[0], p[1]] for p in PAPERS], 'start': start_mark(), 'spiral': spiral_shape(), 'offset': shown_offset(), 'shift': list(reg_offset()), 'layout': eff['layout'],
            'tiles': eff['tiles'], 'tiled': eff['tiled'], 'optimized': eff['optimized'], 'warnings': eff['warnings'],
            'tag': eff['tag']}
    if not eff['ready']:
        return dict(base, preparing=not eff['error'], error=eff['error'], layers=[], kind='label', page_w=420, page_h=297)
    root = etree.parse(eff['path']).getroot()
    w, h, _ = page_info(root)
    kind, layers = layer_groups(root)
    out = []
    for key, gs in layers.items():
        ck = (eff['tag'], loaded_paper()['margin'], key, reg_offset(), room_shift(name))
        if ck not in _bounds_cache:
            if len(_bounds_cache) > 500:
                _bounds_cache.clear()
            _bounds_cache[ck] = bounds(job_root(name, key))
        b = _bounds_cache[ck]
        ok = True
        why = []
        if b is None:
            ok = False
            why.append('no visible geometry')
        else:
            # the reach limits where the carriage goes; the paper limits where the ink lands (the offset undone)
            ox, oy = reg_offset()
            for axis, far, off, most, sheet in (('x', b[2], ox, rx, pw), ('y', b[3], oy, ry, ph)):
                if far > most + EDGE:
                    ok = False
                    why.append("reaches %s=%.1f mm (the pen's reach ends at %.1f)" % (axis, far, most))
                elif far - off > sheet + EDGE:
                    ok = False
                    why.append('reaches %s=%.1f mm (the paper ends at %.1f)' % (axis, far - off, sheet))
            if b[0] < -EDGE or b[1] < -EDGE:
                ok = False
                why.append('needs the pen past home: reduce the margin or the offset' if ox < 0 or oy < 0
                           else 'goes above or left of the page origin')
        out.append({'key': key, 'visible_in_file': any(not hidden(g) for g in gs) if gs else True,
                    'bounds': b, 'ok': ok, 'why': why})
    return dict(base, page_w=w, page_h=h, kind=kind, layers=out, room=room_view(name))


INK_COLOR = '#e66100'      # the page draws ink on the paper in this; the preview of the art must not use it
NOT_INK = '#7b2d8e'        # what art in or near that color is shown as instead (the file is never changed)
PAINT = re.compile(rb'((?:stroke|fill)\s*(?::|=\s*["\'])\s*)(#[0-9a-fA-F]{6}\b|#[0-9a-fA-F]{3}\b|rgb\([^)]*\)|[a-zA-Z]+)')


def near_ink(color):
    """Whether a CSS color would pass for the ink color: a strong, bright orange."""
    c = color.decode().lower()
    c = {'orange': '#ffa500', 'darkorange': '#ff8c00', 'orangered': '#ff4500'}.get(c, c)
    try:
        if c.startswith('#'):
            h = c[1:] if len(c) == 7 else ''.join(x * 2 for x in c[1:])
            rgb = [int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)]
        elif c.startswith('rgb('):
            rgb = [float(v.strip().rstrip('%')) / (100 if '%' in v else 255) for v in c[4:-1].split(',')[:3]]
        else:
            return False
        hue, sat, val = colorsys.rgb_to_hsv(*rgb)
    except (ValueError, TypeError):
        return False
    return 12 <= hue * 360 <= 45 and sat > 0.6 and val > 0.6


def keep_ink_color(svg):
    return PAINT.sub(lambda m: m.group(1) + NOT_INK.encode() if near_ink(m.group(2)) else m.group(0), svg)


def ends_for(name, key):
    """Where the first stroke starts and the last one ends, in preview mm. The start mark is not counted."""
    root = job_root(name, key) if key else all_layers_root(name)
    s = page_info(root)[2]
    vb = root.get('viewBox')
    minx, miny = [float(v) for v in re.split(r'[ ,]+', vb.strip())][:2] if vb else (0.0, 0.0)
    found = layout.stroke_ends(root, parse_tf, mat_mul)
    if not found:
        return {}
    a, b = [[round((x - minx) * s, 2), round((y - miny) * s, 2)] for x, y in found]
    return {'start': a, 'end': b}


def all_layers_root(name):
    """The whole prepared sheet, for the preview."""
    return shift(add_margin(name, on_bed(etree.parse(source_path(name)).getroot())), *reg_offset())


# ---------------------------------------------------------------- notifications
# A webhook the page posts JSON to (Home Assistant, in our setup). The page does not know what receives it.
# Events: complete (layer or plot done), failed (plot failed or stalled), homing (homing or a move failed),
# milestone (25, 50, 75 %), test (always sent). Sent from a thread with a short timeout, never blocking a plot.
CFG = {'url': '', 'events': {'complete': True, 'failed': True, 'homing': False, 'milestone': False}, 'machine': {}}
NOTE_LAST = {}
_test_t = [0.0]


# ---------------------------------------------------------------- machine settings (speeds, pen lift)
# key: (lowest, highest) accepted. The limits are sanity checks chosen here, not the engine's own limits.
MACHINE = {'speed_pendown': (50, 20000), 'speed_penup': (50, 20000), 'accel': (1, 500),
           'pen_pos_up': (0, 100), 'pen_pos_down': (0, 100),
           'pen_rate_raise': (50, 20000), 'pen_rate_lower': (50, 20000),
           'pen_delay_down': (0, 5000), 'pen_delay_up': (0, 5000)}
MEFF = {}          # effective values (base file plus saved overrides); the time estimate reads it


def machine_base():
    ns = {}
    exec(open(BASE_SETTINGS).read(), {}, ns)
    return {k: ns[k] for k in MACHINE if isinstance(ns.get(k), (int, float))}


def _num(v):
    return repr(int(v)) if float(v) == int(v) else repr(float(v))


def machine_apply():
    """Write the two engine settings files: the base file plus one line per saved override, and refresh MEFF."""
    base = machine_base()
    MEFF.clear()
    MEFF.update(base)
    MEFF.update(CFG['machine'])
    over = dict(CFG['machine'])
    if CFG.get('plotter'):
        p = plotter()
        over['model'] = p['model']
        over[model()['param']] = round((model()['y'] - p['margin_y']) / 25.4, 4)   # the engine wants inches; homing uses it
    extra = '\n# --- saved in Plotmaster Settings (overrides the lines above) ---\n' + ''.join(
        '%s = %s\n' % (k, _num(v)) for k, v in over.items())
    os.makedirs(CACHE, exist_ok=True)
    for src, dst in ((BASE_SETTINGS, SETTINGS), (BASE_ORIGIN_SETTINGS, ORIGIN_SETTINGS)):
        tmp = dst + '.tmp'
        with open(tmp, 'w') as f:
            f.write(open(src).read().rstrip('\n') + '\n' + (extra if over else ''))
        os.replace(tmp, dst)


def cfg_load():
    d = read_json(CFG_FILE)
    if isinstance(d, dict):
        CFG['url'] = d.get('url') or ''
        if isinstance(d.get('page_url'), str):
            CFG['page_url'] = d['page_url']
        CFG['events'].update({k: bool(v) for k, v in (d.get('events') or {}).items() if k in CFG['events']})
        CFG['prep'] = d.get('prep') or {}
        CFG['paper'] = d.get('paper') or {}
        CFG['swap'] = d.get('swap') or {}
        if isinstance(d.get('pen_room'), (int, float)):
            CFG['pen_room'] = d['pen_room']
        p = d.get('plotter') or {}
        if p.get('model') in MODELS:
            CFG['plotter'] = p
        for k, v in (d.get('machine') or {}).items():
            if k in MACHINE and isinstance(v, (int, float)) and not isinstance(v, bool) and MACHINE[k][0] <= v <= MACHINE[k][1]:
                CFG['machine'][k] = v


def cfg_save():
    tmp = CFG_FILE + '.tmp'
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w') as f:
        json.dump(CFG, f)
    os.replace(tmp, CFG_FILE)


def page_url():
    """The link sent with notifications: the one saved in Settings (even if emptied), else PLOTMASTER_URL."""
    return CFG.get('page_url', PAGE_URL)


def mask_url(u):
    """scheme://host/path with the last path segment (the webhook id) hidden except its last 4 characters."""
    try:
        pu = urlparse(u)
        parts = pu.path.split('/')
        if parts and parts[-1]:
            parts[-1] = '••••' + parts[-1][-4:]
        return '%s://%s%s' % (pu.scheme, pu.netloc, '/'.join(parts))
    except Exception:  # noqa: BLE001
        return '••••'


def note_send(event, title, message, extra, url):
    body = {'event': event, 'title': title, 'message': message, 'source': 'plotmaster'}
    link = page_url()
    if link:
        body['link'] = link
    body.update(extra)
    try:
        req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={'Content-Type': 'application/json'}, method='POST')
        with urllib.request.urlopen(req, timeout=5) as r:
            ok, detail = 200 <= r.status < 300, 'HTTP %d' % r.status
    except urllib.error.HTTPError as e:
        ok, detail = False, 'HTTP %d' % e.code
    except urllib.error.URLError as e:
        ok, detail = False, str(e.reason)[:80]
    except Exception as e:  # noqa: BLE001
        ok, detail = False, type(e).__name__
    with lock:
        NOTE_LAST.update(t=time.time(), event=event, ok=ok, detail=detail)
    try:
        with open(NOTIFY_LOG, 'a') as f:    # the URL is never written here
            f.write('%s\t%s\t%s\t%s\n' % (time.strftime('%Y-%m-%d %H:%M:%S'), event, 'ok' if ok else 'FAILED', detail))
    except OSError:
        pass
    return ok, detail


def notify(event, title, message, **extra):
    with lock:
        url = CFG['url']
        on = CFG['events'].get(event, False)
    if not url or not on:
        return
    threading.Thread(target=note_send, args=(event, title, message, extra, url), daemon=True).start()


def observed(text):
    """A page message without its advice: notifications report what happened, not what to do."""
    text = text.replace(': press Cancel.', '.')
    return re.sub(r' (Re-home before plotting|Press Cancel to stop)\.', '', text)


def notify_fail(kind, text):
    """A plot failure is announced once per job; a homing or move failure each time."""
    with lock:
        if kind == 'plot':
            if state['fail_sent']:
                return
            state['fail_sent'] = True
        j = state.get('job') or {}
    text = observed(text)
    if kind == 'plot':
        notify('failed', 'Plotmaster: plot failed', text, file=j.get('file'), layer=j.get('layer'))
    else:
        notify('homing', 'Plotmaster: %s failed' % ('homing' if kind == 'home' else 'move'), text)


def notify_complete(name, key):
    try:
        kind, _ = layer_groups(etree.parse(safe_file(name)).getroot())
    except Exception:  # noqa: BLE001
        kind = 'none'
    secs = int(state.get('ran', 0))
    t = ('%d:%02d:%02d' % (secs // 3600, secs % 3600 // 60, secs % 60)) if secs >= 3600 else '%d:%02d' % (secs // 60, secs % 60)
    if kind == 'none':
        title, msg = 'Plotmaster: plot complete', '%s is done. Plot time %s.' % (name, t)
    else:
        title, msg = 'Plotmaster: layer %s done' % key, '%s, layer %s is done (plot time %s).' % (name, key, t)
    notify('complete', title, msg, file=name, layer=key, plot_seconds=secs, estimate_seconds=state.get('est'))


LOOKING = [None, None]     # the drawing on the page, and what it was last queued for measuring as


def measure_ahead():
    name = LOOKING[0]
    if not name or state['busy']:
        return
    sig = (name, effective(name)['tag'], json.dumps(MEFF, sort_keys=True))
    if sig != LOOKING[1] and est_request(name):
        LOOKING[1] = sig


def monitor():
    """Watches a running plot even when nobody has the page open: stalls and resets, and milestones."""
    while True:
        time.sleep(5)
        try:
            if SWAPH[0] is not None and not state['busy'] and time.time() - SWAP_USED[0] > SWAP_IDLE_S:
                release_helper()
            measure_ahead()
            s = status()
            with lock:
                if INK_DIRTY[0]:
                    ink_save()
            with lock:
                if state['busy'] == 'plot' and state['watch'] and not s['alert']:
                    state['watch'].see(read_json(PROG))
            if state['busy'] == 'plot':
                if s['alert']:
                    notify_fail('plot', s['alert'])
                pr = s.get('progress')
                if pr:
                    for m in MILESTONES:
                        if pr['frac'] >= m and m not in state['ms']:
                            state['ms'].add(m)
                            j = s.get('job') or {}
                            left = (' About %s left.' % ('%d:%02d' % (s['eta'] // 60, s['eta'] % 60))) if s.get('eta') is not None else ''
                            notify('milestone', 'Plotmaster: %d%%' % round(m * 100), '%s, layer %s is %d%% plotted.%s' % (j.get('file'), j.get('layer'), round(m * 100), left),
                                   file=j.get('file'), layer=j.get('layer'), percent=round(m * 100))
        except Exception:  # noqa: BLE001
            pass


def swap_signs():
    """(x, y) signs between an offset as entered and as applied to the page, per the Pen swap settings."""
    s = CFG.get('swap') or {}
    return (-1 if s.get('invert_x') else 1), (-1 if s.get('invert_y') else 1)


def shown_offset():
    """The offset the way the operator enters it. It is stored in page directions, so changing a setting
    changes how it reads, not what gets plotted."""
    return [v * s or 0.0 for v, s in zip(reg_offset(), swap_signs())]


def settings_view():
    base = machine_base()
    exe = vpype_path()                # asking vpype its version can take seconds, so never inside the lock
    version = vpype_version(exe)
    with lock:
        return {'url_set': bool(CFG['url']), 'url_masked': mask_url(CFG['url']) if CFG['url'] else '',
                'events': dict(CFG['events']), 'page_url': page_url(),
                'swap': {k: bool((CFG.get('swap') or {}).get(k)) for k in ('invert_x', 'invert_y')}, 'last': dict(NOTE_LAST) or None,
                'plotter': dict(plotter(), models=[[k, m['name']] for k, m in MODELS.items()], reach=list(reach())),
                'pen_room': pen_room(),
                'prep': dict(prep_cfg(), found=exe, version=version),
                'machine': {k: {'value': MEFF.get(k), 'base': base.get(k), 'min': MACHINE[k][0], 'max': MACHINE[k][1]}
                            for k in MACHINE}}


def settings_post(data):
    if 'plotter' in data or 'machine' in data or data.get('machine_reset'):
        release_helper()
    with lock:
        if 'pen_room' in data:
            if state['busy'] or state['paused']:
                return False, 'This can only change while the plotter is idle (nothing running or paused).'
            try:
                CFG['pen_room'] = num(data['pen_room'], 0, 50, 'Room for pen offsets')
            except ValueError as e:
                return False, str(e)
        if data.get('clear_url'):
            CFG['url'] = ''
        u = (data.get('url') or '').strip()
        if u:
            pu = urlparse(u)
            if pu.scheme not in ('http', 'https') or not pu.netloc:
                return False, 'The webhook address must start with http:// or https://'
            CFG['url'] = u
        if 'page_url' in data:
            u = str(data['page_url'] or '').strip()
            pu = urlparse(u)
            if u and (pu.scheme not in ('http', 'https') or not pu.netloc):
                return False, 'The page address must start with http:// or https://'
            CFG['page_url'] = u
        for k, v in (data.get('events') or {}).items():
            if k in CFG['events']:
                CFG['events'][k] = bool(v)
        if 'swap' in data:
            CFG['swap'] = {k: bool((data['swap'] or {}).get(k, (CFG.get('swap') or {}).get(k))) for k in ('invert_x', 'invert_y')}
        prep = data.get('prep')
        if prep:
            new = prep_cfg()
            try:
                for k in ('vpype_path', 'pipeline'):
                    if k in prep:
                        new[k] = str(prep[k]).strip()
                shlex.split(new['pipeline'])
                if 'optimize' in prep:
                    new['optimize'] = bool(prep['optimize'])
                if 'gap' in prep:
                    new['gap'] = num(prep['gap'], 0, 100, 'gap')
            except ValueError as e:
                return False, str(e)
            CFG['prep'] = new
            _versions.clear()
            prep_errors.clear()
        mach, reset = data.get('machine'), data.get('machine_reset')
        plot = data.get('plotter')
        new_plot = None
        if plot:
            if state['busy'] or state['paused']:
                return False, 'Machine settings can only change while the plotter is idle (nothing running or paused).'
            old = plotter()
            try:
                mid = int(num(plot.get('model', old['model']), 1, 8, 'model'))
                if mid not in MODELS:
                    return False, 'Unknown plotter model'
                new_plot = {'model': mid, 'margin_x': num(plot.get('margin_x', old['margin_x']), 0, MAX_MARGIN, 'X margin'),
                            'margin_y': num(plot.get('margin_y', old['margin_y']), 0, MAX_MARGIN, 'Y margin')}
            except ValueError as e:
                return False, str(e)
        if mach or reset:
            if state['busy'] or state['paused']:
                return False, 'Machine settings can only change while the plotter is idle (nothing running or paused).'
            new = {}
            if not reset:
                base = machine_base()
                for k, v in (mach or {}).items():
                    if k not in MACHINE:
                        return False, 'Unknown setting: %s' % k
                    try:
                        v = float(v)
                    except (TypeError, ValueError):
                        return False, '%s must be a number' % k
                    if not (MACHINE[k][0] <= v <= MACHINE[k][1]):
                        return False, '%s must be between %g and %g' % (k, MACHINE[k][0], MACHINE[k][1])
                    if v != base.get(k):
                        new[k] = int(v) if v == int(v) else v
            CFG['machine'] = new
        if new_plot:
            old = plotter()
            CFG['plotter'] = new_plot
            if (old['model'], old['margin_y']) != (new_plot['model'], new_plot['margin_y']):
                # the home corner is measured from the far switch, so the old position no longer means anything
                state.update(homed=False, pos=None, msg='The plotter settings changed: press Home before plotting.')
        if new_plot or mach or reset:
            machine_apply()
        cfg_save()
    return True, 'saved'


def settings_test():
    with lock:
        url = CFG['url']
        if not url:
            return False, 'No webhook address saved yet.'
        if time.time() - _test_t[0] < 3:
            return False, 'Wait a few seconds between tests.'
        _test_t[0] = time.time()
    ok, detail = note_send('test', 'Plotmaster: test', 'This is a test message from the plotter page.', {}, url)
    return ok, ('Sent (%s). Home Assistant answers 200 even for an unknown webhook, so check your phone.' % detail) if ok else 'Failed: %s' % detail


# ---------------------------------------------------------------- registration
# Both belong to the plotter and its pen, never to a drawing or a layer:
#   the start mark, a spiral drawn before every plot;
#   the offset (mm), which moves whatever is plotted next, to line up a pen with the one before it.
REG = {}


def reg_load():
    d = read_json(REG_FILE)
    if isinstance(d, dict):
        REG.update(d)


def reg_save():
    tmp = REG_FILE + '.tmp'
    with open(tmp, 'w') as f:
        json.dump(REG, f)
    os.replace(tmp, REG_FILE)


def reg_offset():
    o = REG.get(OFFSET_KEY)
    return (float(o[0]), float(o[1])) if o else (0.0, 0.0)


def spiral_shape():
    return dict(SPIRAL, **REG.get(SPIRAL_KEY, {}))


def start_mark():
    """The start mark with its shape, or None. 'ok' is false if the pen can no longer reach all of it."""
    m = REG.get(START_KEY)
    if not m:
        return None
    shape = spiral_shape()
    r, (rx, ry), (ox, oy) = shape['size'] / 2, reach(), reg_offset()
    x, y = m['x'] + ox, m['y'] + oy       # where the carriage goes
    ok = r - EDGE <= x <= rx - r + EDGE and r - EDGE <= y <= ry - r + EDGE
    return dict(m, ok=ok, **shape)


def start_points(mark):
    """The start mark's spiral, in carriage mm: the pen offset moves it, the margin does not."""
    ox, oy = reg_offset()
    r, steps = mark['size'] / 2, int(mark['turns'] * 36) or 1
    pts = []
    for i in range(steps + 1):
        f = i / steps
        a = f * mark['turns'] * 2 * math.pi
        pts.append((mark['x'] + ox + r * f * math.cos(a), mark['y'] + oy + r * f * math.sin(a)))
    return pts


def add_start(root, mark):
    """Draw a spiral before anything else in the job, to get a dry pen flowing. It is a fixed spot (scrap, usually):
    the margin does not move it, but the pen offset does, so every pen inks the same place."""
    s = page_info(root)[2]
    vb = root.get('viewBox')
    minx, miny = [float(v) for v in re.split(r'[ ,]+', vb.strip())][:2] if vb else (0.0, 0.0)
    pts = ['%.5f %.5f' % (minx + x / s, miny + y / s) for x, y in start_points(mark)]
    path = etree.Element(SVGNS + 'path')
    path.set('d', 'M ' + ' L '.join(pts))
    path.set('style', 'fill:none;stroke:#000000;stroke-width:%.5f' % (0.3 / s))
    root.insert(0, path)           # the engine plots in document order
    return root


def num(v, lo, hi, what):
    try:
        v = float(v)
    except (TypeError, ValueError):
        raise ValueError('%s is not a number' % what)
    if not math.isfinite(v) or v < lo or v > hi:
        raise ValueError('%s must be between %g and %g' % (what, lo, hi))
    return round(v, 2)


def shift(root, dx, dy):
    """Translate everything drawn by (dx, dy) mm."""
    if not (dx or dy):
        return root
    s = page_info(root)[2]
    g = etree.Element(SVGNS + 'g')
    g.set('transform', 'translate(%.5f,%.5f)' % (dx / s, dy / s))
    for c in list(root):
        if isinstance(c.tag, str) and etree.QName(c).localname not in ('defs', 'style', 'metadata', 'namedview', 'title', 'desc'):
            g.append(c)
    for a in ('fill', 'stroke', 'stroke-width'):
        if root.get(a):
            g.set(a, root.get(a))
    root.append(g)
    return root


def placed(name, root):
    """Move an untiled drawing in from the home edges. (A tiled sheet has the margin built into it.)"""
    m = 0 if is_tiled(layout_of(name)) else loaded_paper()['margin']
    return shift(root, m, m)


# A pen held further from home than the one before it needs the carriage nearer home by that much, which it cannot go
# if the art starts at the edge. So every drawing is moved in, once for all its layers, until it is clear of home.
PEN_ROOM = 5.0       # mm, unless set otherwise in Settings
_extent_cache = {}


def pen_room():
    return CFG.get('pen_room', PEN_ROOM)


def art_extent(name):
    """(bounds of all layers together, number of layers) of a drawing as laid out, before any shift."""
    ck = (effective(name)['tag'], loaded_paper()['margin'], model()['x'], model()['y'])
    if ck not in _extent_cache:
        if len(_extent_cache) > 100:
            _extent_cache.clear()
        _, layers = layer_groups(etree.parse(source_path(name)).getroot())
        found = [b for b in (bounds(placed(name, on_bed(layer_svg(source_path(name), k)))) for k in layers) if b]
        box = [f(b[i] for b in found) for i, f in enumerate((min, min, max, max))] if found else None
        _extent_cache[ck] = (box, len(layers))
    return _extent_cache[ck]


def room_shift(name):
    """(x, y) mm this drawing is moved to leave room for pen offsets. Never so far that it stops fitting."""
    d = SWAP.get(name) or {}
    if d.get('shift') is not None:             # a layer was started on this sheet: the rest have to land on it
        return tuple(d['shift'])
    if d.get('steps'):                         # plotted before drawings were moved
        return (0.0, 0.0)
    box, _ = art_extent(name)
    if not box:
        return (0.0, 0.0)
    return tuple(round(min(max(0.0, pen_room() - lo), max(0.0, far - hi)), 2) for lo, hi, far in
                 zip(box[:2], box[2:], limits_of(name)))


def room_view(name):
    """The shift, and the sides on which a drawing of several layers still has less than the room asked for."""
    dx, dy = room_shift(name)
    box, n = art_extent(name)
    short = []
    if box and n > 1:
        rx, ry = reach()      # a pen offset moves the carriage, so the far sides are up to the reach, not the paper
        free = (('left', box[0] + dx), ('top', box[1] + dy), ('right', rx - box[2] - dx), ('bottom', ry - box[3] - dy))
        short = [[side, max(0.0, round(v, 1))] for side, v in free if v < pen_room() - EDGE]
    return {'dx': dx, 'dy': dy, 'mm': pen_room(), 'short': short}


def add_margin(name, root):
    """Where the drawing goes on the sheet: the margin, then the room left for pen offsets."""
    return shift(placed(name, root), *room_shift(name))


def job_root(name, key):
    """The layer as it will be plotted: in from the home edges, then moved by the pen offset."""
    return shift(add_margin(name, on_bed(layer_svg(source_path(name), key))), *reg_offset())


# ---------------------------------------------------------------- time estimate
# Per file+layer a simulated run of the engine (no port) gives what its commands should take (see timing.py). That
# takes seconds (longer for big layers), so it runs in a background thread, only while the plotter is idle, and is
# cached. The seconds shown are worked out from it when asked, so they improve as plots are observed.
est_cv = threading.Condition(lock)
est_queue = []        # keys waiting: (name, mtime, layer)
est_running = [None]
EST = {}


def est_key(name, mtime, layer):
    cfg = hashlib.sha1(json.dumps(MEFF, sort_keys=True).encode()).hexdigest()[:8]     # speeds change the figures
    return '%s|%s|%s|%s' % (name, mtime, layer, cfg)


def est_seconds(e):
    return timing.predict(TIMING.coef, e['x'])


def est_load():
    try:
        with open(EST_FILE) as f:
            EST.update({k: v for k, v in json.load(f).items() if 'head' in v})    # older entries lack it
    except (OSError, ValueError):
        pass


def est_save():
    tmp = EST_FILE + '.tmp'
    with open(tmp, 'w') as f:
        json.dump({k: v for k, v in EST.items() if 'error' not in v}, f)   # failures are not kept
    os.replace(tmp, EST_FILE)


def est_worker():
    while True:
        with est_cv:
            while not est_queue:
                est_cv.wait()
            if state['busy']:            # never run next to a plot, a homing or an abort
                item = None
            else:
                item = est_queue[0]
                est_running[0] = item
        if item is None:
            time.sleep(2)
            continue
        name, tag, layer = item
        k = est_key(*item)
        try:
            eff = effective(name)
            if eff['tag'] != tag:
                raise ValueError('the drawing or its layout changed')
            root = add_margin(name, on_bed(layer_svg(source_path(name), layer)))
            tmp = os.path.join(JOBS, 'estimate_tmp.svg')
            etree.ElementTree(root).write(tmp)
            try:
                os.remove(PROG_EST)
            except OSError:
                pass
            run = subprocess.run(['nice', '-n', '19', PY, PLOTRUN, '--fake', PROG_EST, tmp, '--quiet', '-f', SETTINGS],
                                 cwd=BASE, capture_output=True, text=True, timeout=900)
            got = read_json(PROG_EST)
            if run.returncode != 0 or not got or not got.get('final'):
                raise ValueError('the simulated run failed')
            res = {'x': got['x'], 'down_mm': got['down_mm'], 'up_mm': got['done'] - got['down_mm'], 'lifts': got['lifts']}
            if got.get('head'):      # enough to work out a whole job from, without simulating it again
                res.update(head=got['head'], tail=got['tail'], shift=list(room_shift(name)))
        except Exception as e:  # noqa: BLE001
            res = {'error': str(e)[:200], 't': time.time()}
        with est_cv:
            EST[k] = res
            if est_queue and est_queue[0] == item:
                est_queue.pop(0)
            est_running[0] = None
        try:
            est_save()
        except OSError:
            pass


def known_job(name, layer, bounds_now, strokes):
    """(length in mm, timing figures) of a job, from the layer's own simulation plus the marks drawn ahead of it;
    None if that simulation cannot stand in. The engine draws in document order: marks, then art, then home."""
    e = EST.get(est_key(name, effective(name)['tag'], layer))
    if not e or not e.get('head') or not e.get('down_mm') or not e.get('up_mm'):
        return None
    off, room = reg_offset(), room_shift(name)
    dx, dy = off[0] + room[0] - e['shift'][0], off[1] + room[1] - e['shift'][1]    # the art has moved this far since
    (x0, y0, x1, y1), (rx, ry) = bounds_now, reach()
    if min(x0 - dx, y0 - dy) < -EDGE or x1 - dx > rx + EDGE or y1 - dy > ry + EDGE:
        return None          # it was clipped when simulated
    home = (0.0, 0.0)
    head, tail = (e['head'][0] + dx, e['head'][1] + dy), (e['tail'][0] + dx, e['tail'][1] + dy)
    at, draw, travel = home, 0.0, 0.0
    for pts in strokes:
        travel += math.dist(at, pts[0])
        draw += sum(math.dist(a, b) for a, b in zip(pts, pts[1:]))
        at = pts[-1]
    travel += math.dist(at, head) + math.dist(tail, home)
    up = max(0.0, e['up_mm'] - math.dist(home, e['head']) - math.dist(e['tail'], home) + travel)
    down = e['down_mm'] + draw
    total, x = down + up, e['x']
    return total, [x[0] * down / e['down_mm'], x[1] * up / e['up_mm'],
                   x[2] * (e['lifts'] + len(strokes)) / max(e['lifts'], 1), x[3] * total / (e['down_mm'] + e['up_mm'])]


def est_request(name):
    """Queue every layer of a file that has no cached figure; return the status of each layer."""
    eff = effective(name)
    if not eff['ready']:
        return {}
    mtime = eff['tag']
    kind, layers = layer_groups(etree.parse(eff['path']).getroot())
    out = {}
    with est_cv:
        for key in layers:
            item = (name, mtime, key)
            e = EST.get(est_key(*item))
            if e and 'error' in e and time.time() - e.get('t', 0) > 60:   # a failure is retried after a minute
                del EST[est_key(*item)]
                e = None
            if e and 'error' not in e:
                out[key] = {'status': 'done', 'seconds': int(est_seconds(e)), 'down_m': round(e['down_mm'] / 1000, 3),
                            'up_m': round(e['up_mm'] / 1000, 3), 'lifts': e['lifts']}
            elif e:
                out[key] = {'status': 'error', 'error': e['error']}
            else:
                if item not in est_queue:
                    est_queue.append(item)
                    est_cv.notify()
                out[key] = {'status': 'calculating' if est_running[0] == item else 'queued'}
    return out


# ---------------------------------------------------------------- pen swap
# Saved pens, the calibration gauge and the step reached, per drawing (swap.json). During a swap one helper keeps the port open, so that
# nudges answer at once; release_helper() lets it go before anything else opens the port.
SWAP_FILE = os.path.join(STATE, 'swap.json')
SWAP = {}
SWAPH = [None]           # the helper holding the port, if any
SWAP_USED = [0.0]        # when it last did something
SWAP_IDLE_S = 300


def swap_load():
    d = read_json(SWAP_FILE)
    if isinstance(d, dict):
        SWAP.update(d)
    grounded()                 # whatever was held over a mark was let go when the server stopped


def swap_save():
    tmp = SWAP_FILE + '.tmp'
    with open(tmp, 'w') as f:
        json.dump(SWAP, f)
    os.replace(tmp, SWAP_FILE)


def swap_log(text):
    try:
        with open(os.path.join(STATE, 'swap.log'), 'a') as f:
            f.write('%s\t%s\n' % (time.strftime('%Y-%m-%d %H:%M:%S'), text))
    except OSError:
        pass


def release_helper():
    with lock:
        if state['busy'] == 'swap':       # in the middle of a command: abort is the way to stop that
            return False
        p, SWAPH[0] = SWAPH[0], None
        grounded()
    if p is None:
        return False
    try:
        p.stdin.write('quit\n')
        p.stdin.close()
        p.wait(20)
    except Exception:  # noqa: BLE001
        p.kill()
    if p.returncode != 0:
        set_state(homed=False, msg='Letting go of the plotter after the pen swap failed: check the pen, then press Home.')
    return True


def grounded():
    """No pen is waiting over a mark any more. Called with the lock held."""
    for d in SWAP.values():
        if d.get('swap'):
            d['swap']['hovering'] = False


def swap_run(command, message, then):
    """Send one command to the helper (starting it if needed) in the background; then() runs once it is done."""
    with lock:
        if state['busy'] or state['paused'] or not state['homed'] or state['pos'] is None:
            return False, reg_check()
        state.update(busy='swap', started=time.time(), tail='', job=None, msg=message)
        pos, p = state['pos'], SWAPH[0]

    def worker():
        nonlocal p
        out, t0 = [], time.time()

        def answer():
            for line in p.stdout:
                out.append(line)
                if line.split()[:1] in (['ready'], ['ok'], ['error']):
                    return line.split()
            return ['error']

        try:
            if p is None or p.poll() is not None:
                p = subprocess.Popen([PY, PENHELPER, '%.3f' % pos[0], '%.3f' % pos[1]], stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, cwd=BASE)
                set_state(proc=p)
                if answer()[0] != 'ready':
                    raise RuntimeError('could not connect')
                swap_log('connect %.2f s' % (time.time() - t0))
                SWAPH[0] = p
            set_state(proc=p)
            t1 = time.time()
            p.stdin.write(command + '\n')
            p.stdin.flush()
            r = answer()
            if r[0] != 'ok':
                raise RuntimeError(' '.join(r[1:]) or 'the helper stopped')
            swap_log('%s %.2f s' % (command.split()[0], time.time() - t1))
            with lock:
                if state['busy'] != 'swap':       # aborted meanwhile
                    return
                state.update(busy=None, proc=None, pos=(float(r[1]), float(r[2])))
                SWAP_USED[0] = time.time()
                then()
        except Exception as e:  # noqa: BLE001
            if p is not None:
                p.kill()
            with lock:
                SWAPH[0] = None
                grounded()
                if state['busy'] != 'swap':
                    return
                state.update(busy=None, proc=None, homed=False, tail=''.join(out)[-600:],
                             msg='The pen swap stopped (%s). Press Home before going on.' % e)

    threading.Thread(target=worker, daemon=True).start()
    return True, 'ok'


def carriage(spot, offset):
    """Where the carriage goes for a mark at `spot` with this offset; ValueError if the pen cannot."""
    (cx, cy), (rx, ry) = spot, reach()
    x, y = cx + offset[0], cy + offset[1]
    if not (swap.FRAME <= x <= rx - swap.FRAME and swap.FRAME <= y <= ry - swap.FRAME):
        raise ValueError('That mark is past the reach of the pen: move the gauge further in.')
    return x, y


def half_mark(x, y):
    """A mark's top and left halves (square, then arms), in carriage mm around (x, y)."""
    a, f = swap.ARM, swap.FRAME
    return [[(x + f, y - f), (x - f, y - f), (x - f, y + f)],      # the priming stroke comes first
            [(x, y - a), (x, y), (x - a, y)]]


def add_old_half(root, x, y):
    """Draw a mark's top and left halves (square, then arms), centered on carriage position (x, y), before the layer."""
    s = page_info(root)[2]
    vb = root.get('viewBox')
    minx, miny = [float(v) for v in re.split(r'[ ,]+', vb.strip())][:2] if vb else (0.0, 0.0)
    path = etree.Element(SVGNS + 'path')
    path.set('d', ' '.join('M ' + ' L '.join('%.5f %.5f' % (minx + px / s, miny + py / s) for px, py in pts) for pts in half_mark(x, y)))
    path.set('style', 'fill:none;stroke:#000000;stroke-width:%.5f' % (0.3 / s))
    root.insert(0, path)


def swapping():
    """The drawing whose pen swap is under way, or None."""
    return next((n for n, d in SWAP.items() if d.get('flow') in swap.SWAPPING), None)


def settle(name, d):
    """A plot that is no longer running (cancelled, failed, restarted) leaves the step it was started from."""
    if d['flow'] != 'plotting':
        return
    if (state['busy'] == 'plot' or state['paused']) and (state['job'] or {}).get('file') == name:
        return
    pend = d['pending'] or {}
    d['flow'] = 'stopped' if pend.get('mark') is not None else 'plot'
    swap_save()


def wizard_plot_ok(name, key):
    d = SWAP.get(name)
    if not d or d.get('flow') != 'plotting' or not d.get('pending') or d['pending']['layer'] != key:
        return
    if d['pending']['mark'] is not None:
        d['marks'][d['pending']['mark']]['inked'] = True
    swap.record(d, key, d['pending']['pen'])
    d.update(flow='done', pending=None)
    swap_save()


def default_box(name):
    """A new gauge in the middle of the part of the paper the pen can reach."""
    (rx, ry), (pw, ph), (w, h) = reach(), paper_size(layout_of(name)), swap.BOX
    return {'x': round(max(min(pw, rx) / 2 - w / 2, 0), 1), 'y': round(max(min(ph, ry) / 2 - h / 2, 0), 1), 'w': w, 'h': h}


def swap_view(name):
    source_path(name)
    with lock:
        d = swap.design(SWAP, name)
        settle(name, d)
        sx, sy = swap_signs()
        pw, ph = paper_size(layout_of(name))
        other = swapping()
        ses = d['swap']
        return {'active': d['active'], 'multi': d['multi'], 'flow': d['flow'], 'loaded': d['loaded'], 'box': d['box'],
                'pens': [{'name': p['name'], 't': p.get('t'),
                          'offset': [p['offset'][0] * sx or 0.0, p['offset'][1] * sy or 0.0] if p['offset'] else None}
                         for p in d['pens']],
                'marks': [{'x': m['x'], 'y': m['y'], 'other': m['other'],
                           'framed': bool(m.get('frame'))} for m in d['marks'] if m['inked']],
                'ready': len(swap.ready_marks(d)), 'room': len(swap.free_spots(d)), 'arm': swap.ARM, 'frame': swap.FRAME, 'max': swap.MAX_PENS,
                'layers': d['layers'], 'drawn': [s[0] for s in d['steps']],
                'pending': d['pending'], 'undo': bool(d['undo']),
                'swap': {k: ses[k] for k in ('pen', 'out', 'hovering', 'new')} if ses else None,
                'elsewhere': other if other != name else None,
                'paper': [pw, ph]}


def swap_post(data):
    name, action = data.get('file'), data.get('action')
    source_path(name)
    try:
        with lock:
            if state['busy']:
                return False, 'busy: %s' % state['busy']
            d = swap.design(SWAP, name)
            settle(name, d)
            other = None if action in ('choose_plain', 'choose_multi') else swapping()
            if other and other != name:
                if action != 'leave':
                    return False, 'A pen swap is under way for %s: finish it, or leave multi-pen there.' % other
                d = SWAP[other]
            ok, m = wizard_step(name if not other else other, d, action, data)
            if ok:
                swap_save()
        if ok and action in ('accept', 'correct', 'undo', 'leave') and not (d['swap'] and d['flow'] in swap.SWAPPING):
            release_helper()
        return ok, m
    except ValueError as e:
        return False, str(e)


def pen_named(d, data):
    """The saved pen of this name, made if new."""
    name = str(data.get('pen') or '').strip()[:30]
    if not name:
        raise ValueError('Give the pen a name.')
    p = swap.pen(d, name)
    if not p:
        if len(d['pens']) >= swap.MAX_PENS:
            raise ValueError('Three pens at most: forget one under "Pens and gauge".')
        p = {'name': name, 'offset': None, 't': None}
        d['pens'].append(p)
    return p


def use_offset(offset):
    REG[OFFSET_KEY] = list(offset)
    reg_save()


def draw_mark(d, then):
    """Have the pen in the holder draw one more mark (through the helper), then call then()."""
    free = swap.free_spots(d)
    if not free:
        return False, 'The gauge is full: move it, or change the paper under it and press New sheet or New scrap.'
    p = swap.pen(d, d['loaded'])
    if p and p['offset']:
        use_offset(p['offset'])
    x, y = carriage(free[0], reg_offset())

    def done():
        swap.add_mark(d, free[0], True)
        then()
        swap_save()
    return swap_run('halves old %g %g %.3f %.3f' % (swap.ARM, swap.FRAME, x, y), 'Drawing a mark…', done)


def finish_swap(d):
    """The new pen is lined up: keep its offset, remembering what to restore on Undo."""
    ses = d['swap']
    p = swap.pen(d, ses['pen'])
    d['undo'] = {'pen': p['name'], 'offset': p['offset'], 't': p.get('t'), 'reg': list(reg_offset())}
    p.update(offset=list(ses['guess']), t=time.time())
    use_offset(ses['guess'])
    d.update(flow='ready', swap=None)
    state['msg'] = '%s is lined up.' % p['name']


def wizard_step(name, d, action, data):
    """One action of the multi-pen steps. Called with the lock held."""
    flow, ses, sx_sy = d['flow'], d['swap'], swap_signs()
    resting = flow in ('plot', 'done', 'ready', 'stopped')

    def moved(sign):
        """The guess moved by the operator's (dx, dy), given their way round."""
        return [round(min(max(g + sign * s * num(data.get(k) or 0, -5, 5, k), -MAX_SHIFT), MAX_SHIFT), 2)
                for g, s, k in zip(ses['guess'], sx_sy, ('dx', 'dy'))]

    def hover(guess, message):
        m = d['marks'][ses['mark']]
        x, y = carriage((m['x'], m['y']), guess)

        def done():
            ses.update(guess=guess, hovering=True)
            state['msg'] = 'Hovering over the mark: nudge until the tip is over its center.'
            swap_save()
        return swap_run('hover %.3f %.3f %g' % (x, y, HOVER), message, done)

    def draw_other(i, guess, then):
        m = d['marks'][i]
        x, y = carriage((m['x'], m['y']), guess)

        def done():
            m['other'] = [0.0, 0.0]
            then()
            swap_save()
        return swap_run('halves new %g %g %.3f %.3f' % (swap.ARM, swap.FRAME, x, y), 'Drawing the other half…', done)

    if action == 'enter':
        if flow not in swap.SWAPPING and flow != 'plotting':
            d['seat'] += 1               # the pen may have been moved since: earlier marks are not trusted
            if not d['box']:
                d['box'] = default_box(name)
            d.update(flow='pen' if d['placed'] else 'place', undo=None)
        d.update(active=True, multi=True)
    elif action == 'leave':
        if flow in ('pull', 'which') and data.get('pen'):      # the pen was taken out: which is in now?
            p = pen_named(d, data)
            d['seat'] += 1
            d['loaded'] = p['name']
            if p['offset']:
                use_offset(p['offset'])
        elif flow == 'which':
            d['loaded'] = None
        elif flow in ('center', 'judge'):
            p = swap.pen(d, ses['pen'])
            if p['offset']:
                use_offset(p['offset'])
        d.update(active=False, flow=None, swap=None, undo=None, pending=None)
    elif action in ('choose_plain', 'choose_multi'):      # which of the two the Plot button does
        d['multi'] = action == 'choose_multi'
    elif action == 'box':
        rx, ry = reach()
        w, h = num(data.get('w'), swap.CELL, min(200, rx), 'gauge width'), num(data.get('h'), swap.CELL, min(200, ry), 'gauge height')
        d['box'] = {'x': round(min(max(num(data.get('x'), -2000, 2000, 'x'), 0), rx - w), 1),
                    'y': round(min(max(num(data.get('y'), -2000, 2000, 'y'), 0), ry - h), 1), 'w': w, 'h': h}
    elif action == 'accept_gauge' and flow == 'place':
        d.update(placed=True, flow='pen')
    elif action == 'change' and resting:
        d.update(flow='pen', undo=None)
    elif action == 'holder' and flow == 'pen':
        if state['paused']:
            return False, 'A plot is paused: Resume it, or Cancel first.'
        p = pen_named(d, data)
        if p['name'] != d['loaded']:
            d['seat'] += 1
        d['loaded'] = p['name']
        if p['offset']:
            use_offset(p['offset'])
        else:                          # first time seen: it is lined up with whatever offset is in effect
            p.update(offset=list(reg_offset()), t=time.time())
        d['flow'] = 'plot'
    elif action == 'rename' and flow not in swap.SWAPPING and flow != 'plotting':
        new = str(data.get('to') or '').strip()[:30]
        if not swap.pen(d, data.get('pen')) or not new or swap.pen(d, new):
            return False, 'Give the pen a name of its own.'
        swap.rename(d, data['pen'], new)
    elif action == 'forget' and flow not in swap.SWAPPING and flow != 'plotting':
        names = [p['name'] for p in d['pens']] if data.get('all') else [data.get('pen')]
        d['pens'] = [p for p in d['pens'] if p['name'] not in names]
        d['steps'] = [s for s in d['steps'] if s[1] not in names]
        d['layers'] = {k: v for k, v in d['layers'].items() if v not in names}
        d['undo'] = None
        if d['loaded'] in names:
            d.update(loaded=None, seat=d['seat'] + 1)
            if resting:
                d['flow'] = 'pen'
    elif action == 'mark_drawn' and flow == 'stopped':
        pend = d['pending'] or {}
        i = pend.get('mark')
        if i is not None and i < len(d['marks']):
            if data.get('yes'):
                d['marks'][i]['inked'] = True
            else:
                d['marks'][i]['seat'] = -1     # its spot stays taken: something may be there
        d.update(flow='done' if data.get('yes') else 'plot', pending=None)
    elif action == 'another' and flow == 'done':
        d['flow'] = 'plot'
    elif action == 'spare' and flow in ('plot', 'done', 'ready'):
        err = reg_check()
        if err:
            return False, err
        return draw_mark(d, lambda: d.update(undo=None))
    elif action == 'swap' and flow in ('plot', 'done', 'ready'):
        if not swap.pen(d, d['loaded']):
            return False, 'Say which pen is in the holder first.'
        if swap.ready_marks(d):
            d.update(flow='pull', undo=None)
        else:
            err = reg_check()
            if err:
                return False, err
            return draw_mark(d, lambda: d.update(flow='pull', undo=None))
    elif action == 'kept' and flow == 'pull':
        d['flow'] = 'done'
    elif action == 'pulled' and flow == 'pull':
        d['flow'] = 'which'
    elif action == 'picked' and flow == 'which':
        marks = swap.ready_marks(d)
        if not marks:
            return False, 'There is no mark to check against: leave multi-pen and start again.'
        out = swap.pen(d, d['loaded'])
        p = pen_named(d, data)
        d['seat'] += 1
        d['loaded'] = p['name']
        d.update(flow='center', swap={'out': out['name'], 'pen': p['name'], 'mark': marks[0], 'hovering': False,
                                      'spare': marks[1] if len(marks) > 1 else None, 'new': not p['offset'],
                                      'guess': list(p['offset'] or out['offset'])})
        ses = d['swap']
        if not reg_check():               # homed: go straight over the mark
            hover(ses['guess'], 'Moving over the mark…')
    elif action == 'hover' and flow == 'center':
        return hover(ses['guess'], 'Moving over the mark…')
    elif action == 'nudge' and flow == 'center' and ses['hovering']:
        return hover(moved(1), 'Nudging…')
    elif action == 'draw_new' and flow == 'center':
        if not ses['hovering']:
            return False, 'Move over the mark first.'
        return draw_other(ses['mark'], ses['guess'], lambda: d.update(flow='judge'))
    elif action == 'accept' and flow == 'judge':
        finish_swap(d)
    elif action == 'accept' and flow == 'center' and (ses['hovering'] or not ses['new']):
        finish_swap(d)
    elif action == 'correct' and flow == 'judge':
        guess = moved(-1)          # the new half landed (dx, dy) off: go the other way
        miss = [round(s * num(data.get(k) or 0, -5, 5, k), 2) for s, k in zip(sx_sy, ('dx', 'dy'))]
        first = d['marks'][ses['mark']]
        if ses['spare'] is None:
            first['other'] = miss
            ses['guess'] = guess
            finish_swap(d)
            state['msg'] += ' The correction was not checked on paper.'
        else:
            i = ses['spare']

            def then():
                first['other'] = miss
                ses.update(guess=guess, mark=i, spare=None)
            return draw_other(i, guess, then)
    elif action == 'undo' and d['undo'] and flow == 'ready':
        u = d['undo']
        swap.pen(d, u['pen']).update(offset=u['offset'], t=u['t'])
        use_offset(u['reg'])
        d['undo'] = None
        state['msg'] = 'The offset of %s is back to what it was.' % u['pen']
    else:
        return False, 'That step is not available now.'
    return True, 'ok'


# ---------------------------------------------------------------- ink on the bed
# What has been drawn and is still there, whatever drawing is selected: every pen-down move of every plot (ink.json,
# from the trace plotrun.py writes) and the multi-pen marks (swap.json). It is forgotten only when the operator says the
# paper under it has changed. Positions are where the carriage went minus the pen offset of that plot, so that, shifted
# by the offset in effect, they line up with what is about to be plotted, as the start and multi-pen marks do.
INK_FILE = os.path.join(STATE, 'ink.json')
TRACE = PROG + '.trace'
INK = {'gen': 0, 'segs': []}      # [x1, y1, x2, y2]; gen changes whenever segments are taken away
INK_MAX = 200000
TRACE_AT = [0, (0.0, 0.0)]        # bytes of the trace already taken, and the offset of the running job
INK_DIRTY = [False]


def ink_load():
    d = read_json(INK_FILE)
    if isinstance(d, dict):
        INK.update({k: d[k] for k in INK if k in d})
    try:
        os.remove(TRACE)          # from before a restart: its offset is not known any more
    except OSError:
        pass


def ink_save():
    tmp = INK_FILE + '.tmp'
    with open(tmp, 'w') as f:
        json.dump(INK, f, separators=(',', ':'))
    os.replace(tmp, INK_FILE)
    INK_DIRTY[0] = False


def ink_take():
    """Move what the running plot has drawn since last time into the record."""
    with lock:
        try:
            with open(TRACE, 'rb') as f:
                f.seek(TRACE_AT[0])
                data = f.read()
        except OSError:
            return
        data = data[:data.rfind(b'\n') + 1]          # a line still being written waits
        if not data:
            return
        TRACE_AT[0] += len(data)
        ox, oy = TRACE_AT[1]
        for line in data.split(b'\n')[:-1]:
            x1, y1, x2, y2 = (float(v) for v in line.split())
            INK['segs'].append([round(x1 - ox, 2), round(y1 - oy, 2), round(x2 - ox, 2), round(y2 - oy, 2)])
        if len(INK['segs']) > INK_MAX:
            del INK['segs'][:-INK_MAX]
            INK['gen'] += 1
        INK_DIRTY[0] = True


def ink_new_trace(offset):
    """Before a run: keep what the last one drew, and start a clean trace for a job shifted by `offset`."""
    with lock:
        ink_take()
        try:
            os.remove(TRACE)
        except OSError:
            pass
        TRACE_AT[:] = [0, offset]


def ink_view():
    """What /api/status says about the ink; the segments themselves come from /api/ink. Called with the lock held."""
    ink_take()
    return {'gen': INK['gen'], 'n': len(INK['segs']),
            'crosses': [{'file': n, 'x': m['x'], 'y': m['y'], 'other': m['other']}
                        for n, d in SWAP.items() for m in d.get('marks', []) if m['inked']],
            'layers': any(d.get('steps') for d in SWAP.values())}      # layers of a multi-pen sheet


def ink_segs(q):
    """The segments after the first `since` of them, or all if `gen` is no longer current."""
    with lock:
        since = int(q.get('since') or 0) if q.get('gen') == str(INK['gen']) else 0
        return {'gen': INK['gen'], 'since': since, 'segs': INK['segs'][since:]}


def ink_post(data):
    """The paper was changed (`new_sheet`), or what lies around it (`new_scrap`): forget the ink that went with it.
    Something is on the sheet if it lies wholly within the paper, which has its top-left corner at home."""
    name, action = data.get('file'), data.get('action')
    source_path(name)
    if action not in ('new_sheet', 'new_scrap'):
        return False, 'unknown action'
    pw, ph = paper_size(layout_of(name))
    sheet = action == 'new_sheet'

    def gone(x, y):
        return (x <= pw and y <= ph) == sheet

    with lock:
        if state['busy'] or state['paused']:
            return False, 'Not while the plotter is busy or paused.'
        if swapping():
            return False, 'A pen swap is under way: finish it, or leave multi-pen.'
        ink_take()
        INK['segs'] = [s for s in INK['segs'] if not gone(max(s[0], s[2]), max(s[1], s[3]))]
        INK['gen'] += 1
        for n in list(SWAP):
            d = swap.design(SWAP, n)
            settle(n, d)
            d['marks'] = [m for m in d['marks'] if not gone(m['x'], m['y'])]
            if sheet:
                d.pop('shift', None)
                d['steps'] = []
                if d['flow'] in ('plot', 'done', 'ready', 'stopped'):
                    d.update(flow='plot', undo=None, pending=None)
        ink_save()
        swap_save()
    return True, 'ok'


# ---------------------------------------------------------------- machine
def set_state(**kw):
    with lock:
        state.update(kw)


def done_msg(name, key):
    secs = int(state.get('ran', 0))
    t = ('%d:%02d:%02d' % (secs // 3600, secs % 3600 // 60, secs % 60)) if secs >= 3600 else '%d:%02d' % (secs // 60, secs % 60)
    try:
        with open(os.path.join(STATE, 'plots.log'), 'a') as f:
            f.write('%s\t%s\t%s\t%d s\test %s\n' % (time.strftime('%Y-%m-%d %H:%M:%S'), name, key, secs,
                                                    ('%d s' % state['est']) if state.get('est') else '-'))
    except OSError:
        pass
    return 'Done: %s, layer %s, plot time %s. The head is back at home.' % (name, key, t)


def read_json(path):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def sent_mm():
    d = read_json(PROG)
    return d['done'] if d else 0.0


def overall():
    """Fraction of the whole job sent so far (0..1): path completion by length."""
    tot = state['ptotal']
    part = min(1.0, sent_mm() / tot) if tot > 0 else 0.0
    return state['pbase'] + (1 - state['pbase']) * part


def run_machine(kind, argv, on_ok=None, fail_msg='failed', prep=None, run_msg=None, pre=None, pre_msg=None, env=None,
                known=None):
    def worker():
        try:
            if pre:    # first bring the head back to the home corner (pen up, relative move, no homing)
                set_state(msg=pre_msg or 'Returning the head to the home corner…')
                p00 = subprocess.Popen(pre, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, cwd=BASE)
                set_state(proc=p00)
                out00, _ = p00.communicate()
                with lock:
                    if state['busy'] != kind:   # aborted meanwhile
                        return
                    if p00.returncode != 0 or 'rror' in (out00 or ''):
                        state.update(busy=None, homed=False, proc=None, tail=(out00 or '')[-600:],
                                     msg='%s: could not return the head to the home corner. Re-home before plotting.' % fail_msg)
                        notify_fail(kind, state['msg'])
                        return
                    state['pos'] = (0.0, 0.0)
            if prep:   # the job's total length: known already, or from a simulated run with no port
                while est_running[0] and state['busy'] == kind:     # a measurement under way finishes first
                    set_state(msg='Finishing the measurement of the drawing…')
                    time.sleep(0.25)
                with lock:
                    if state['busy'] != kind:
                        return
                    got = known() if known else None
                if not got:
                    set_state(msg='Preparing the plot (measuring its length)…')
                    p0 = subprocess.Popen(prep, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, cwd=BASE)
                    set_state(proc=p0)
                    out0, _ = p0.communicate()
                    tot = read_json(PROG_TOTAL)
                    with lock:
                        if state['busy'] != kind:   # aborted meanwhile
                            return
                        if p0.returncode != 0 or not tot or not tot.get('final'):
                            state.update(busy=None, homed=False, proc=None, tail=(out0 or '')[-600:],
                                         msg='%s: could not prepare the plot. Re-home before plotting.' % fail_msg)
                            notify_fail(kind, state['msg'])
                            return
                    got = float(tot['done']), tot.get('x')
                with lock:
                    if state['busy'] != kind:
                        return
                    state.update(ptotal=got[0], started=time.time(), baseline=None, last=None,
                                 msg=run_msg or state['msg'], tx=got[1], watch=timing.Watch(TIMING))
                    if state['tx'] and not state['pbase']:
                        state['est'] = int(timing.predict(TIMING.coef, state['tx']))
                try:
                    os.remove(PROG)
                except OSError:
                    pass
            p = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, cwd=BASE, env=env)
            set_state(proc=p)
            out, _ = p.communicate()
            if kind == 'plot':
                with lock:
                    ink_take()
                    ink_save()
                    if state['watch']:
                        state['watch'].see(read_json(PROG), final=True)
                        state['watch'] = None
                    state['ran'] = state.get('ran', 0) + (time.time() - (state['started'] or time.time()))
            tail = (out or '')[-600:]
            with lock:
                if state['busy'] != kind:   # aborted meanwhile
                    return
                if kind == 'plot' and state['pausing']:
                    d = read_json(PROG) or {}
                    state['paused_at'] = d.get('pos') or [0, 0]
                    if d.get('first'):
                        secs, work = state['before']
                        state['before'] = (secs + d['t'] - d['first'], timing.plus(work, d['x']) if work else d['x'])
                    if state['ptotal'] > 0:      # what is left is the whole less what was sent: no need to simulate it
                        state['rest'] = (max(0.0, state['ptotal'] - d.get('done', 0.0)),
                                         timing.minus(state['tx'], d.get('x') or [0] * 4) if state['tx'] else None)
                    state.update(pbase=overall(), busy=None, pausing=False, paused=True, proc=None, homed=False, tail=tail,
                                 msg='Paused. Press Resume to continue (do not move the head by hand), or Abort to give up.')
                    return
                if p.returncode == 0 and 'rror' not in tail:
                    if on_ok:
                        on_ok()
                else:
                    state.update(busy=None, homed=False, proc=None, tail=tail,
                                 msg='%s (exit %s). Re-home before plotting.' % (fail_msg, p.returncode))
                    notify_fail(kind, state['msg'])
        except Exception as e:  # noqa: BLE001
            set_state(busy=None, homed=False, proc=None, msg='%s: %s' % (fail_msg, e))
            notify_fail(kind, state['msg'])

    threading.Thread(target=worker, daemon=True).start()


def plot_ok(name, key):
    state.update(busy=None, homed=True, proc=None, pos=(0.0, 0.0), msg=done_msg(name, key))
    wizard_plot_ok(name, key)
    notify_complete(name, key)


def do_home():
    with lock:
        if state['busy']:
            return False, 'busy: %s' % state['busy']
        if state['paused']:
            return False, 'A plot is paused: Resume it, or Abort first.'
        state.update(busy='home', started=time.time(), msg='Homing…', homed=False, tail='', job=None)
        holding = SWAPH[0] is not None
    if holding:
        release_helper()
    run_machine('home', [CLI, '-m', 'manual', '-M', 'machine_origin', '-f', ORIGIN_SETTINGS],
                on_ok=lambda: state.update(busy=None, homed=True, proc=None, pos=(0.0, 0.0), msg='Homed. Ready to plot.'),
                fail_msg='Homing failed')
    return True, 'homing'


def do_plot(name, key, multi=False, mark=False):
    with lock:
        if state['busy']:
            return False, 'busy: %s' % state['busy']
        if state['paused']:
            return False, 'A plot is paused: Resume it, or Abort first.'
        if swapping():
            return False, 'A pen swap is under way: finish it, or leave multi-pen.'
        if not state['homed']:
            return False, 'Home the head first.'
        d = swap.design(SWAP, name) if name in SWAP else None
        if d:
            settle(name, d)
        if multi:
            if not d or d['flow'] not in ('plot', 'ready') or not swap.pen(d, d['loaded']):
                return False, 'Multi-pen is not at the plot step.'
            p = swap.pen(d, d['loaded'])
            if p['offset']:
                use_offset(p['offset'])
        elif d and d['active']:
            return False, 'Leave multi-pen first.'
    info = info_for(name)
    lay = next((l for l in info['layers'] if l['key'] == key), None)
    if lay is None:
        return False, 'unknown layer'
    if not lay['ok']:
        return False, 'Blocked: ' + '; '.join(lay['why'])
    room = room_view(name)
    root = job_root(name, key)
    spot, strokes = None, []
    if multi and mark and not swap.ready_marks(d):       # one per seating, drawn before the layer
        free = swap.free_spots(d)
        if not free:
            return False, 'The gauge is full: move it, or change the paper under it and press New sheet or New scrap.'
        spot = free[0]
        try:
            at = carriage(spot, reg_offset())
            add_old_half(root, *at)
            strokes = half_mark(*at)
        except ValueError as e:
            return False, str(e)
    start = start_mark()
    if start:
        if not start['ok']:
            return False, "The start mark is past the pen's reach: move or remove it."
        add_start(root, start)
        strokes = [start_points(start)] + strokes
    job = os.path.join(JOBS, 'job.svg')
    etree.ElementTree(root).write(job)
    with lock:
        if state['busy']:
            return False, 'busy: %s' % state['busy']
        if prep_running[0]:
            return False, 'Still preparing a drawing with vpype: try again in a moment.'
        e = EST.get(est_key(name, effective(name)['tag'], key))
        state['est'] = int(est_seconds(e)) if e and 'error' not in e else None
        state.update(busy='plot', started=time.time(), ran=0, homed=False, tail='', ptotal=0.0, pbase=0.0,
                     baseline=None, last=None, pause_t=None, fail_sent=False, ms=set(), job={'file': name, 'layer': key},
                     tx=None, before=(0.0, None), watch=None, rest=None,
                     msg='Preparing the plot…')
    for f in (PROG, PROG_TOTAL):
        try:
            os.remove(f)
        except OSError:
            pass
    release_helper()
    with lock:
        if multi:
            i = swap.add_mark(d, spot, False) if spot else None
            if d.get('shift') is None:
                d['shift'] = [room['dx'], room['dy']]
            d.update(flow='plotting', undo=None, pending={'layer': key, 'pen': d['loaded'], 'mark': i})
        elif d:
            d['multi'] = False
        swap_save()
    ink_new_trace(reg_offset())
    run_machine('plot', [PY, PLOTRUN, PROG, job, '-o', job, '--quiet', '-f', SETTINGS],
                pre=back_to_origin(),
                prep=[PY, PLOTRUN, '--fake', PROG_TOTAL, job, '--quiet', '-f', SETTINGS],
                run_msg='Plotting %s, layer %s…' % (name, key),
                known=lambda: known_job(name, key, lay['bounds'], strokes),
                on_ok=lambda: plot_ok(name, key),
                fail_msg='Plot failed')
    return True, 'plotting'


def back_to_origin():
    """argv that moves the head from its tracked position to the home corner, or None if it is already there."""
    pos = state['pos']
    if pos is None or (abs(pos[0]) < 0.01 and abs(pos[1]) < 0.01):
        return None
    return [PY, REGMOVE, '%.3f' % pos[0], '%.3f' % pos[1], '0', '0']


def reg_check():
    with lock:
        if state['busy']:
            return 'busy: %s' % state['busy']
        if state['paused']:
            return 'A plot is paused: Resume it, or Abort first.'
        if not state['homed'] or state['pos'] is None:
            return 'Home the head first.'
    return None


def do_pause():
    with lock:
        p = state['proc']
        if state['busy'] != 'plot' or p is None or p.poll() is not None:
            return False, 'Nothing is plotting.'
        state.update(pausing=True, pause_t=time.time(), msg='Pausing… (the head stops after the current move)')
    p.send_signal(signal.SIGINT)   # the engine turns Ctrl-C into a pause and saves its progress in the job file
    return True, 'pausing'


def do_resume():
    with lock:
        if state['busy']:
            return False, 'busy: %s' % state['busy']
        if not state['paused']:
            return False, 'No paused plot.'
        job = os.path.join(JOBS, 'job.svg')
        j = state['job'] or {}
        state.update(busy='plot', started=time.time(), paused=False, pausing=False, homed=False, tail='',
                     ptotal=0.0, baseline=None, last=None, pause_t=None, fail_sent=False, tx=None, watch=None,
                     ms={m for m in MILESTONES if m <= state['pbase']}, msg='Preparing to resume…')
    for f in (PROG, PROG_TOTAL):
        try:
            os.remove(f)
        except OSError:
            pass
    release_helper()
    ink_new_trace(TRACE_AT[1])
    at = state.get('paused_at') or [0, 0]
    run_machine('plot', [PY, PLOTRUN, PROG, job, '-m', 'res_plot', '-o', job, '--quiet', '-f', SETTINGS],
                prep=[PY, PLOTRUN, '--fake', PROG_TOTAL, job, '-m', 'res_plot', '--quiet', '-f', SETTINGS],
                run_msg='Resuming %s, layer %s…' % (j.get('file'), j.get('layer')),
                known=lambda: state.get('rest'),
                env=dict(os.environ, PLOTMASTER_START='%s,%s' % tuple(at)),
                on_ok=lambda: plot_ok(j.get('file'), j.get('layer')),
                fail_msg='Resume failed')
    return True, 'resuming'


def do_abort():
    release_helper()
    with lock:
        SWAPH[0] = None                    # a helper mid-command is state['proc'], stopped below
        grounded()
        p = state['proc']
        was = state['busy'] or ('paused' if state['paused'] else None)
        state.update(busy='abort', msg='Aborting…', homed=False, paused=False, pausing=False, pos=None)
    if p and p.poll() is None:
        p.terminate()
        try:
            p.wait(5)
        except Exception:
            p.kill()
    # re-opening the port resets the board, which clears its queued moves; then lift the pen
    try:
        subprocess.run([CLI, '-m', 'manual', '-M', 'raise_pen', '-f', SETTINGS], cwd=BASE, timeout=40,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        pass
    set_state(busy=None, proc=None, homed=False,
              msg='Aborted%s. The head position is unknown: press Home before plotting.' % (' (was %s)' % was if was else ''))
    return True, 'aborted'


def do_penup():
    with lock:
        if state['busy']:
            return False, 'busy: %s' % state['busy']
        if state['paused']:
            return False, 'A plot is paused: Resume it, or Abort first.'
        holding = SWAPH[0] is not None
        state.update(busy='penup', started=time.time(), msg='Raising pen…')
    if holding:
        release_helper()
        with lock:
            state.update(busy=None, msg=state['msg'] if not state['homed'] else 'Pen raised.')
        return True, 'pen up'
    run_machine('penup', [CLI, '-m', 'manual', '-M', 'raise_pen', '-f', SETTINGS],
                on_ok=lambda: state.update(busy=None, proc=None, msg='Pen raised.'),
                fail_msg='Raise pen failed')
    return True, 'pen up'


def reg_post(action, data):
    try:
        if action == 'start':
            with lock:
                if (state['busy'] or state['paused']) and set(data) - {'x', 'y'}:     # moving it is always allowed
                    return False, 'busy: the start mark can only be reshaped or removed while the plotter is idle.'
                if data.get('remove'):
                    REG.pop(START_KEY, None)
                else:
                    shape = spiral_shape()
                    if 'turns' in data:
                        shape['turns'] = int(num(data['turns'], 1, 30, 'turns'))
                    if 'size' in data:
                        shape['size'] = num(data['size'], 2, 30, 'size')
                    r, (rx, ry) = shape['size'] / 2, reach()
                    if 'x' in data or 'y' in data:
                        REG[START_KEY] = {'x': num(data.get('x'), r, rx - r, 'x'), 'y': num(data.get('y'), r, ry - r, 'y')}
                    elif START_KEY in REG:      # a bigger spiral near an edge moves in to fit
                        m = REG[START_KEY]
                        REG[START_KEY] = {'x': min(max(m['x'], r), rx - r), 'y': min(max(m['y'], r), ry - r)}
                    REG[SPIRAL_KEY] = shape
                reg_save()
            return True, 'ok'
        name, key = data.get('file'), str(data.get('layer'))
        kind, layers = layer_groups(etree.parse(source_path(name)).getroot())
        if key not in layers:
            return False, 'unknown layer'
        sx, sy = swap_signs()      # entered the operator's way; kept and applied in page directions
        ox = num(data.get('x'), -MAX_SHIFT, MAX_SHIFT, 'x offset') * sx or 0.0
        oy = num(data.get('y'), -MAX_SHIFT, MAX_SHIFT, 'y offset') * sy or 0.0
        if action == 'offset':
            with lock:
                if swapping():
                    return False, 'A pen swap is under way: finish it, or leave multi-pen.'
                if state['busy'] or state['paused']:
                    return False, 'busy: offsets can only be changed while the plotter is idle.'
                REG[OFFSET_KEY] = [ox, oy]
                reg_save()
            return True, 'ok'
    except ValueError as e:
        return False, str(e)
    return False, 'unknown action'


def status():
    now = time.time()
    with lock:
        s = {k: state[k] for k in ('busy', 'homed', 'paused', 'pausing', 'msg', 'job', 'tail')}
        busy_plot = state['busy'] == 'plot'
        s['elapsed'] = int(now - state['started']) if state['busy'] and state['started'] else 0
        s['plot_time'] = int(state['ran'] + (now - state['started'] if busy_plot and state['started'] else 0))
        s['progress'] = None
        s['est_total'] = state['est']
        if state['job'] and state['ptotal'] > 0:
            f = overall()
            s['progress'] = {'frac': round(f, 4), 'sent_mm': round(sent_mm(), 1), 'total_mm': round(state['ptotal'], 1),
                             'base': state['pbase']}
            if busy_plot and state['tx']:
                d = read_json(PROG) or {}
                moving = d.get('first') and not d.get('fake')
                secs = d['t'] - d['first'] if moving else 0.0
                done = d['x'] if moving else [0.0] * len(state['tx'])
                s['eta'] = int(timing.time_left(TIMING.coef, state['tx'], done, secs, state['before']))
                s['eta_basis'] = 'pace' if secs + state['before'][0] >= timing.SETTLE else 'model'
        alert = ''
        if busy_plot:
            done = sent_mm()
            try:
                st = os.stat(TTY)
                key = (st.st_ino, st.st_ctime_ns)
            except OSError:
                key = None
                alert = 'The plotter\'s USB device has disappeared.'
            if done > 0 and state['baseline'] is None and key:
                state['baseline'] = key
            elif state['baseline'] and key and key != state['baseline']:
                alert = 'The USB connection to the plotter was reset during the plot (the board restarted). The plot has stopped: press Cancel.'
            if done > 0:
                if state['last'] is None or done != state['last'][0]:
                    state['last'] = (done, now)
                elif now - state['last'][1] > STALL_S and not alert:
                    alert = 'No moves have been sent for %d s: the plotter may have stalled or lost its connection. Press Cancel to stop.' % int(now - state['last'][1])
            if state['pausing'] and state['pause_t'] and now - state['pause_t'] > STALL_S and not alert:
                alert = 'The pause has not completed after %d s: the plotter may have lost its connection. Press Cancel to stop.' % int(now - state['pause_t'])
        s['alert'] = alert
    with lock:
        s['ink'] = ink_view()
    s['pos'] = list(state['pos']) if state['pos'] and state['homed'] else None
    s['port'] = os.path.exists(TTY)
    s['port_path'] = TTY
    try:
        s['port_name'] = os.path.basename(sorted(glob.glob('/dev/serial/by-id/*'))[0])
    except IndexError:
        s['port_name'] = ''
    return s


# ---------------------------------------------------------------- http
class H(BaseHTTPRequestHandler):
    def log_message(self, fmt, *a):
        pass

    def send(self, code, body, ctype='application/json'):
        if isinstance(body, (dict, list)):
            body = json.dumps(body)
        if isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        try:
            if u.path == '/':
                self.send(200, PAGE, 'text/html; charset=utf-8')
            elif u.path in ('/logo.svg', '/favicon.svg', '/favicon.ico'):
                self.send(200, LOGO, 'image/svg+xml')
            elif u.path == '/api/status':
                self.send(200, status())
            elif u.path == '/api/files':
                fs = [{'name': f, 'mtime': int(os.path.getmtime(os.path.join(DRAW, f))),
                       'size': os.path.getsize(os.path.join(DRAW, f)),
                       'layers': layer_count(os.path.join(DRAW, f), int(os.path.getmtime(os.path.join(DRAW, f))))}
                      for f in os.listdir(DRAW) if f.lower().endswith('.svg')]
                fs.sort(key=lambda x: (-x['mtime'], x['name'].lower()))   # newest first
                self.send(200, fs)
            elif u.path == '/api/layers':
                self.send(200, info_for(q.get('file')))
                LOOKING[0] = q.get('file')
                measure_ahead()
            elif u.path == '/api/swap':
                self.send(200, swap_view(q.get('file')))
            elif u.path == '/api/ink':
                self.send(200, ink_segs(q))
            elif u.path == '/api/settings':
                self.send(200, settings_view())
            elif u.path == '/api/estimate':
                self.send(200, est_request(q.get('file')))
            elif u.path == '/api/ends':
                self.send(200, ends_for(q.get('file'), q.get('layer')))
            elif u.path == '/api/preview':
                root = job_root(q.get('file'), q.get('layer')) if q.get('layer') else all_layers_root(q.get('file'))
                self.send(200, keep_ink_color(etree.tostring(preview_frame(root, q.get('file')))), 'image/svg+xml')
            else:
                self.send(404, {'error': 'not found'})
        except NotReady as e:
            self.send(409, {'error': str(e)})
        except (FileNotFoundError, KeyError) as e:
            self.send(404, {'error': 'not found: %s' % e})
        except Exception as e:  # noqa: BLE001
            self.send(500, {'error': str(e)})

    def do_POST(self):
        u = urlparse(self.path)
        n = int(self.headers.get('Content-Length') or 0)
        try:
            data = json.loads(self.rfile.read(n) or b'{}')
        except Exception:
            data = {}
        try:
            if u.path == '/api/home':
                ok, m = do_home()
            elif u.path == '/api/plot':
                ok, m = do_plot(data.get('file'), data.get('layer'), bool(data.get('multi')), bool(data.get('mark')))
            elif u.path == '/api/abort':
                ok, m = do_abort()
            elif u.path == '/api/pause':
                ok, m = do_pause()
            elif u.path == '/api/resume':
                ok, m = do_resume()
            elif u.path == '/api/penup':
                ok, m = do_penup()
            elif u.path == '/api/settings':
                ok, m = settings_post(data)
                if ok:
                    return self.send(200, settings_view())
            elif u.path == '/api/settings/test':
                ok, m = settings_test()
                return self.send(200, {'ok': ok, 'message': m, 'last': settings_view()['last']})
            elif u.path == '/api/layout':
                ok, m = layout_post(data)
            elif u.path == '/api/settings/vpype':
                ok, m = vpype_test(data)
                return self.send(200, {'ok': ok, 'message': m})
            elif u.path == '/api/swap':
                ok, m = swap_post(data)
            elif u.path == '/api/ink':
                ok, m = ink_post(data)
            elif u.path.startswith('/api/reg/'):
                ok, m = reg_post(u.path[len('/api/reg/'):], data)
            else:
                return self.send(404, {'error': 'not found'})
            self.send(200 if ok else 409, {'ok': ok, 'message': m})
        except NotReady as e:
            self.send(409, {'ok': False, 'message': str(e)})
        except Exception as e:  # noqa: BLE001
            self.send(500, {'error': str(e)})


PAGE = (open(os.path.join(ROOT, 'web', 'index.html'), encoding='utf-8').read()
        .replace('%%DRAWINGS%%', html.escape(home_relative(DRAW))))
LOGO = open(os.path.join(ROOT, 'web', 'plotmaster.svg'), encoding='utf-8').read()

if __name__ == '__main__':
    est_load()
    reg_load()
    swap_load()
    ink_load()
    cfg_load()
    machine_apply()
    os.environ['PLOTMASTER_ENGINE_SETTINGS'] = SETTINGS     # what regmove.py reads
    layouts_load()
    threading.Thread(target=lambda: vpype_version(vpype_path()), daemon=True).start()   # so Settings opens at once
    threading.Thread(target=prep_worker, daemon=True).start()
    threading.Thread(target=monitor, daemon=True).start()
    threading.Thread(target=est_worker, daemon=True).start()
    ThreadingHTTPServer(('0.0.0.0', PORT), H).serve_forever()
