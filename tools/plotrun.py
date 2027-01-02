#!/usr/bin/env python3
"""Runs idrawcli and records how far the plot has got, as the summed length (mm) of the X/Y moves sent.

  plotrun.py [--fake] PROGRESS_FILE [idrawcli args...]

--fake replaces the serial port with a simulated board in this process only: nothing is sent to the
plotter and the port is never opened. Run first, it gives the total length of the job; run for real,
it gives the length sent so far. Same code path both times, so the two numbers are comparable.
Moves are counted when sent; the board's buffer can be a little ahead of the pen.

The real run also writes PROGRESS_FILE.trace, one `x1 y1 x2 y2` line (page mm) for every move made with the pen down.
The board's X is minus the page's Y and its Y is minus the page's X. A run starts at home, except a resumed one, which
starts where the pause left the head: the caller says where in PLOTMASTER_START (`x,y`).
"""
import atexit, json, math, os, re, sys, time
import serial

FAKE = sys.argv[1] == '--fake'
rest = sys.argv[2:] if FAKE else sys.argv[1:]
PROG, args = rest[0], rest[1:]
done = [0.0, 0, 0.0]          # mm of X/Y moves, lines, last write time
MOVE = re.compile(rb'G1G91X(-?[\d.]+)Y(-?[\d.]+)')
PEN = re.compile(rb'G1G90 Z([\d.]+)(?:F([\d.]+))?')
pos = [float(v) for v in (os.environ.get('PLOTMASTER_START') or '0,0').split(',')]
pen = {'down': False}
heights = {'pen_pos_up': 60.0, 'pen_pos_down': 30.0}      # the engine's own defaults; the settings file overrides
if '-f' in args:
    ns = {}
    try:
        exec(open(args[args.index('-f') + 1]).read(), ns)
        heights.update({k: float(ns[k]) for k in heights if k in ns})
    except Exception:  # noqa: BLE001
        pass
TRACE = None if FAKE else open(PROG + '.trace', 'w', buffering=1)      # line by line: a cancel kills us


def save(final=False):
    tmp = PROG + '.tmp'
    with open(tmp, 'w') as f:
        json.dump({'done': round(done[0], 2), 'pos': [round(v, 2) for v in pos], 'lines': done[1], 'final': final, 'fake': FAKE, 't': time.time()}, f)
    os.replace(tmp, PROG)


def count(data):
    for c in data.split(b'\r'):
        m = MOVE.match(c)
        if m:
            done[0] += math.hypot(float(m.group(1)), float(m.group(2)))
            done[1] += 1
            was = tuple(pos)
            pos[0] -= float(m.group(2))
            pos[1] -= float(m.group(1))
            if TRACE and pen['down']:
                TRACE.write('%.2f %.2f %.2f %.2f\n' % (was + tuple(pos)))
        z = PEN.match(c)
        if z:
            v = float(z.group(1))
            down = abs(v - heights['pen_pos_down']) < abs(v - heights['pen_pos_up'])
            pen['down'] = down
    if time.time() - done[2] > 0.5:
        done[2] = time.time()
        save()


R = serial.Serial
if FAKE:
    q = []

    def op(self):
        self.is_open = True

    def wr(self, d):
        count(d)
        for c in d.split(b'\r'):
            if not c:
                continue
            if c in (b'v', b'V'):
                q.append(b'DrawCore V2.09.20230318 \r\n')
                c == b'V' and q.append(b'ok\r\n')
            elif c == b'?':
                q.append(b'<Idle|WPos:0.000,0.000,0.000>\r\n')
            elif c == b'$B':
                q.extend([b'0\r\n', b'ok\r\n'])
            else:
                q.append(b'ok\r\n')
        return len(d)

    def rl(self, *a):
        return q.pop(0) if q else b''
    R.open, R.write, R.readline = op, wr, rl
    R.timeout = property(lambda self: 1, lambda self, v: None)
    R.flush = lambda self: None
    R.in_waiting = property(lambda self: 0)
    R.close = lambda self: setattr(self, 'is_open', False)
    R.reset_input_buffer = lambda self: q.clear()
    R.read_all = lambda self: b''
else:
    ow = R.write

    def wr(self, d):
        count(d)
        return ow(self, d)
    R.write = wr

save()
atexit.register(lambda: save(True))
from idrawcli.idraw_cli import main
sys.argv = ['idrawcli'] + args
sys.exit(main())
