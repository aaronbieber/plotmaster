#!/usr/bin/env python3
"""Hold one connection to the plotter for a pen swap, and take commands on stdin as they come.

  penhelper.py [--fake] X Y       where the head stands now (page mm, origin at the home corner)

One command per line; each is answered with `ok X Y` (where the head now is) or `error MESSAGE`:
  go X Y                     pen up, move
  hover X Y HEIGHT           wait HEIGHT mm above the pen-down height at X Y; repeat to nudge without lifting
  halves old|new ARM FRAME X Y ... draw half marks (old: top and left, new: right and bottom): half a square of
                              side 2*FRAME to prime the pen, then the arms of the cross; end pen up
  quit                       raise the pen and leave (so does end of file, or SIGTERM)

`ready` is printed once connected. Opening the port resets the board, which is why the connection is held: the
position and the pen height stay known from one command to the next. As in regmove.py, the engine's idea of the
position is set from X Y after connecting. --fake simulates the board (the port is never opened).
"""
import os
import signal
import sys

FAKE = sys.argv[1] == '--fake'
x, y = (float(v) for v in (sys.argv[2:] if FAKE else sys.argv[1:])[:2])

import serial  # noqa: E402
if FAKE:
    import fakeboard
    fakeboard.install(serial.Serial, lambda d: None)

from pyidraw import idraw  # noqa: E402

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
DOWN = ad.options.pen_pos_down
hovering = False


def stop(*_):
    raise SystemExit(0)


def lift():
    """Pen up, and the pen-down height back to the plotting one."""
    global hovering
    ad.penup()
    ad.block()
    if hovering:
        ad.options.pen_pos_down = DOWN
        ad.update()
        hovering = False


try:
    pen = ad._core.pen
    for o in (pen.turtle, pen.phys):           # the engine keeps two position records: set both (inches)
        o.xpos, o.ypos = x / 25.4, y / 25.4
    signal.signal(signal.SIGTERM, stop)
    print('ready', flush=True)
    for line in sys.stdin:
        word = line.split()
        if not word:
            continue
        cmd, args = word[0], word[1:]
        try:
            if cmd == 'quit':
                break
            elif cmd == 'go':
                lift()
                x, y = float(args[0]), float(args[1])
                ad.moveto(x, y)
            elif cmd == 'hover':
                x, y, height = (float(v) for v in args[:3])
                if hovering:
                    ad.lineto(x, y)            # "drawing" at hover height: moves without lifting
                else:
                    ad.moveto(x, y)
                    ad.options.pen_pos_down = max(ad.options.pen_pos_up, DOWN - height)
                    ad.update()
                    ad.pendown()
                    hovering = True
            elif cmd == 'halves':
                lift()
                sign, arm, frame = (-1 if args[0] == 'old' else 1), float(args[1]), float(args[2])
                for cx, cy in zip(map(float, args[3::2]), map(float, args[4::2])):
                    side = sign * frame
                    ad.moveto(cx - side, cy + side)
                    ad.pendown()
                    ad.lineto(cx + side, cy + side)
                    ad.lineto(cx + side, cy - side)
                    ad.penup()
                    for ex, ey in ((cx, cy + sign * arm), (cx + sign * arm, cy)):
                        ad.moveto(cx, cy)
                        ad.pendown()
                        ad.lineto(ex, ey)
                        ad.penup()
                    x, y = cx, cy
                ad.moveto(x, y)
            else:
                raise ValueError('unknown command ' + cmd)
            ad.block()
            print('ok %.3f %.3f' % (x, y), flush=True)
        except Exception as e:  # noqa: BLE001
            print('error %s' % ' '.join(str(e).split()), flush=True)
            break
finally:
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    lift()
    ad.disconnect()
