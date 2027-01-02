"""Multi-pen plotting: saved pens, the calibration gauge, the marks drawn in it, and where the operator is in the
steps, per drawing. Pure data handling; server.py owns the plotter.

A mark is a half cross. The pen in the holder draws the top and left arms; after a swap the next pen draws the right
and bottom ones. Each pen first draws its half of a square around the cross, to get the ink flowing. `seat` counts the times a pen has been clamped: a mark can only be completed against the seating
that drew it.
"""
CELL = 10.0          # mm: one mark per cell
ARM = 4.0            # mm: each arm of a mark
FRAME = 4.5          # mm: half the side of the priming square around a mark
MAX_PENS = 3
BOX = (20.0, 30.0)   # default gauge, width and height in mm

# flow: place, pen, plot, plotting, stopped, done, pull, which, center, judge, ready (None: wizard not shown)
SWAPPING = ('pull', 'which', 'center', 'judge')     # the pen is out or not yet lined up: nothing may be plotted


def design(store, name):
    d = store.setdefault(name, {})
    for k, v in (('pens', []), ('box', None), ('placed', False), ('marks', []), ('seat', 0), ('loaded', None),
                 ('layers', {}), ('active', False), ('multi', False), ('flow', None), ('swap', None),
                 ('pending', None), ('undo', None), ('steps', []), ('prev', []), ('order', 'reversed')):
        d.setdefault(k, type(v)() if isinstance(v, (list, dict)) else v)
    d.pop('used', None)          # kept by earlier versions
    return d


def pen(d, name):
    return next((p for p in d['pens'] if p['name'] == name), None)


def spots(box):
    """Centers of the cells of the gauge, row by row."""
    if not box:
        return []
    cols, rows = int(box['w'] // CELL), int(box['h'] // CELL)
    return [(box['x'] + CELL * (c + 0.5), box['y'] + CELL * (r + 0.5)) for r in range(rows) for c in range(cols)]


def free_spots(d):
    """The cells where a new mark would not overlap one already there (marks stay put when the gauge is dragged)."""
    return [(x, y) for x, y in spots(d['box'])
            if not any(abs(x - m['x']) < CELL - 0.5 and abs(y - m['y']) < CELL - 0.5 for m in d['marks'])]


def add_mark(d, spot, inked):
    d['marks'].append({'x': round(spot[0], 2), 'y': round(spot[1], 2), 'seat': d['seat'], 'inked': inked, 'other': None, 'frame': FRAME})
    return len(d['marks']) - 1


def ready_marks(d):
    """Marks drawn by the pen now in the holder, not yet completed: they can check the next swap."""
    return [i for i, m in enumerate(d['marks']) if m['seat'] == d['seat'] and m['inked'] and m['other'] is None]


def sequence(d):
    """The order suggested for this sheet, from the last one."""
    return d['prev'][::-1] if d['order'] == 'reversed' else list(d['prev'])


def suggestion(d):
    """The next {layer, pen, last} to offer, or None."""
    seq, n = sequence(d), len(d['steps'])
    if n >= len(seq):
        return None
    return {'layer': seq[n][0], 'pen': seq[n][1], 'last': n == len(seq) - 1}


def record(d, layer, name):
    if not d['steps'] or d['steps'][-1] != [layer, name]:
        d['steps'].append([layer, name])
    d['layers'][layer] = name


def rename(d, old, new):
    pen(d, old)['name'] = new
    if d['loaded'] == old:
        d['loaded'] = new
    for k in ('steps', 'prev'):
        d[k] = [[la, new if p == old else p] for la, p in d[k]]
    d['layers'] = {k: new if v == old else v for k, v in d['layers'].items()}
