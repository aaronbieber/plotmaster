#!/usr/bin/env python3
"""Move the head from where it stands to another page position without homing, optionally drawing there.

  regmove.py [--fake] FROM_X FROM_Y TO_X TO_Y [--draw ARM] [--hover MM]     (page mm, origin at the home corner)

--draw ARM   draw a cross with arms of ARM mm centered on TO, then return the head to TO.
--hover MM   lower the pen to MM above the pen-down height, print `hovering`, and keep the port open until a line
             (or end of file) arrives on stdin, or SIGTERM; then raise the pen and exit.

Opening the port resets the board, which then thinks the head is at (0,0). The engine does its own
bookkeeping in `pen.turtle` and `pen.phys` (inches) and clips every move to the page, so FROM is written there after
connecting; the engine then sends the relative move TO - FROM. The caller (the web server) tracks where
the head is: FROM must be right, or the pen lands somewhere else. The reset also loses the pen height, which is why a
lowered pen is raised again by this same process, before the port closes.

--fake simulates the board in this process (the port is never opened); used to test the maths.
Prints `net X Y` (sum of the G1G91 moves sent, mm) and `moved to X Y`.
"""
import os, re, signal, sys

FAKE = sys.argv[1] == '--fake'
a = sys.argv[2:] if FAKE else sys.argv[1:]
fx, fy, tx, ty = map(float, a[:4])
opt = dict(zip(a[4::2], map(float, a[5::2])))
ARM, HOVER = opt.get('--draw'), opt.get('--hover')
net = [0.0, 0.0]
MOVE = re.compile(rb'G1G91X(-?[\d.]+)Y(-?[\d.]+)')


def count(d):
    for c in d.split(b'\r'):
        m = MOVE.match(c)
        if m:
            net[0] += float(m.group(1))
            net[1] += float(m.group(2))


import serial
R = serial.Serial
if FAKE:
    q = []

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
    R.open = lambda self: setattr(self, 'is_open', True)
    R.write = wr
    R.readline = lambda self, *x: q.pop(0) if q else b''
    R.timeout = property(lambda self: 1, lambda self, v: None)
    R.flush = lambda self: None
    R.in_waiting = property(lambda self: 0)
    R.close = lambda self: setattr(self, 'is_open', False)
    R.reset_input_buffer = lambda self: q.clear()
    R.read_all = lambda self: b''
else:
    ow = R.write

    def wr2(self, d):
        count(d)
        return ow(self, d)
    R.write = wr2

from pyidraw import idraw

ad = idraw.iDraw()
ad.interactive()
ns = {}
try:   # same speeds and pen settings as the plots
    exec(open(os.environ.get('PLOTMASTER_ENGINE_SETTINGS', os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'config', 'idrawcli-settings.py'))).read(), ns)
    for k, v in ns.items():
        if not k.startswith('_') and hasattr(ad.options, k):
            setattr(ad.options, k, v)
except Exception as e:  # noqa: BLE001
    print('settings not applied:', e)
ad.options.units = 2          # millimeters
if not ad.connect():
    raise SystemExit('Error: could not connect')
try:
    pen = ad._core.pen
    for o in (pen.turtle, pen.phys):           # the engine keeps two position records: set both (inches)
        o.xpos, o.ypos = fx / 25.4, fy / 25.4
    if ARM:
        for x0, y0, x1, y1 in ((tx - ARM, ty, tx + ARM, ty), (tx, ty - ARM, tx, ty + ARM)):
            ad.moveto(x0, y0)
            ad.pendown()
            ad.lineto(x1, y1)
            ad.penup()
    ad.moveto(tx, ty)                          # raises the pen, then moves
    ad.block()
    print('net %.3f %.3f' % tuple(net))
    print('moved to', tx, ty)
    if HOVER is not None:
        def stop(*_):
            raise SystemExit(0)                # the finally below raises the pen
        signal.signal(signal.SIGTERM, stop)
        down = ad.options.pen_pos_down
        ad.options.pen_pos_down = max(ad.options.pen_pos_up, down - HOVER)
        try:
            ad.pendown()
            print('hovering', flush=True)
            sys.stdin.readline()
        finally:
            signal.signal(signal.SIGTERM, signal.SIG_IGN)
            ad.penup()
            ad.block()
            ad.options.pen_pos_down = down
finally:
    ad.disconnect()
