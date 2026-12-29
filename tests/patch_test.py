#!/usr/bin/env python3
"""Tests tools/patch_engine.py against stand-in engine files (the maker's engine is not needed).

  python3 tests/patch_test.py
"""
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
T = tempfile.mkdtemp(prefix='plotmaster-patch-test-')
DIR = os.path.join(T, 'idrawinternal', 'drawcore_plotink')
BT, SER = os.path.join(DIR, 'bt_connect.py'), os.path.join(DIR, 'drawcore_serial.py')
BT_SRC = 'X = 1\r\nPROBE_READ_TIMEOUT = 5.0   # seconds\r\n'
SER_SRC = ('def command():\r\n    if True:\r\n        q = _sq.attach(port_name)\r\n'
           '        if q is not None and q._running and q.submit(\r\n                cmd):\r\n            return\r\n')
fails = []


def put(path, text):
    with open(path, 'w', newline='') as f:
        f.write(text)


def get(path):
    with open(path, newline='') as f:
        return f.read()


def reset(bt=BT_SRC, ser=SER_SRC):
    shutil.rmtree(T, ignore_errors=True)
    os.makedirs(DIR)
    put(os.path.join(T, 'idrawinternal', '__init__.py'), '')
    put(BT, bt)
    put(SER, ser)


def run(*args):
    r = subprocess.run([sys.executable, os.path.join(ROOT, 'tools', 'patch_engine.py'), *args, sys.executable],
                       env=dict(os.environ, PYTHONPATH=T, PYTHONDONTWRITEBYTECODE='1'), capture_output=True, text=True)
    return r.returncode, r.stdout + r.stderr


def check(name, ok, detail=''):
    print(('ok   ' if ok else 'FAIL ') + name + ('' if ok else '\n' + detail))
    if not ok:
        fails.append(name)


try:
    reset()
    c, out = run('--check')
    check('check reports an unpatched engine', c == 1 and 'NOT patched' in out, out)
    check('check changes nothing', get(BT) == BT_SRC and get(SER) == SER_SRC)
    c, out = run()
    check('both files are patched', c == 0 and 'PROBE_READ_TIMEOUT = 1.5' in get(BT) and 'q = None  # local fix' in get(SER), out)
    check('originals are saved', get(BT + '.orig') == BT_SRC and get(SER + '.orig') == SER_SRC)
    check('line endings are kept', get(BT).count('\r\n') == 2)
    c, out = run()
    check('running again is harmless', c == 0 and out.count('already patched') == 2 and get(BT + '.orig') == BT_SRC, out)
    c, out = run('--check')
    check('check passes once patched', c == 0, out)

    put(BT, BT_SRC.replace('X = 1', 'X = 2'))      # a reinstalled engine, with the old .orig still there
    run()
    check('a stale .orig is replaced', 'X = 2' in get(BT + '.orig'))

    reset(ser=SER_SRC.replace('_sq.attach(port_name)', '_sq.start(port_name)'))
    c, out = run()
    check('unexpected code fails, naming the file and line', c == 1 and 'NOTHING WAS CHANGED' in out and 'line 3' in out, out)
    check('and neither file is changed', get(BT) == BT_SRC and not os.path.exists(BT + '.orig'), out)

    reset()
    os.remove(SER)
    c, out = run()
    check('a missing file is reported', c == 1 and 'cannot read' in out and get(BT) == BT_SRC, out)

    reset()
    # a stand-in that will not import, which also hides a real engine if this Python has one
    put(os.path.join(T, 'idrawinternal', '__init__.py'), 'raise ImportError("no engine here")\n')
    c, out = run()
    check('a missing engine is reported', c == 1 and 'cannot import the engine' in out, out)
finally:
    shutil.rmtree(T, ignore_errors=True)
print('\n%d check(s) failed' % len(fails) if fails else '\nall checks passed')
sys.exit(1 if fails else 0)
