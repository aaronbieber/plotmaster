#!/usr/bin/env python3
"""Move the pen-up head from where it stands to another page position, without homing.

  regmove.py [--fake] FROM_X FROM_Y TO_X TO_Y        (page mm, origin at the top-left home corner)

Opening the port resets the board, which then thinks the head is at (0,0). The engine does its own
bookkeeping in `pen.turtle` and `pen.phys` (inches) and clips every move to the page, so FROM is written there after
connecting; the engine then sends the relative move TO - FROM. The caller (the web server) tracks where
the head is: FROM must be right, or the pen lands somewhere else.

--fake simulates the board in this process (the port is never opened); used to test the maths.
Prints `net X Y` (sum of the G1G91 moves sent, mm) and `moved to X Y`.
"""
import os, re, sys

FAKE = sys.argv[1] == '--fake'
a = sys.argv[2:] if FAKE else sys.argv[1:]
fx, fy, tx, ty = map(float, a[:4])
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
    exec(open(os.environ.get('PLOTMASTER_SETTINGS', os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'config', 'idrawcli-settings.py'))).read(), ns)
    for k, v in ns.items():
        if not k.startswith('_') and hasattr(ad.options, k):
            setattr(ad.options, k, v)
except Exception as e:  # noqa: BLE001
    print('settings not applied:', e)
ad.options.units = 2          # millimetres
ad.options.model = 2          # A3
if not ad.connect():
    raise SystemExit('Error: could not connect')
try:
    pen = ad._core.pen
    for o in (pen.turtle, pen.phys):           # the engine keeps two position records: set both (inches)
        o.xpos, o.ypos = fx / 25.4, fy / 25.4
    ad.moveto(tx, ty)                          # raises the pen, then moves
    ad.block()
    print('net %.3f %.3f' % tuple(net))
    print('moved to', tx, ty)
finally:
    ad.disconnect()
