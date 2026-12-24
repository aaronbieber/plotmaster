#!/usr/bin/env python3
"""Prints one JSON line with the engine's preview figures for an SVG: pen-down and pen-up length (m) and pen lifts.
Preview only: the serial port is never opened (still, run it only while the plotter is idle).
usage: estimate.py FILE.svg SETTINGS.py
"""
import json, sys
from pyidraw import idraw

ad = idraw.iDraw()
ad.plot_setup(sys.argv[1])
ad.load_config(sys.argv[2])
ad.options.preview = True
ad.plot_run()
print(json.dumps({'down_m': ad.distance_pendown, 'up_m': ad.distance_total - ad.distance_pendown,
                  'lifts': ad.pen_lifts, 'engine_s': ad.time_estimate}))
