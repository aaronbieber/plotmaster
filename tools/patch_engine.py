#!/usr/bin/env python3
"""Apply the two local fixes the maker's engine (`idrawcli` / `pyidraw`, 0.1.0.dev0) needs to work with a
real DrawCore board. Safe to run twice; the originals are kept next to the files as `*.orig`.

  patch_engine.py [PYTHON]        PYTHON defaults to $PLOTMASTER_ENGINE/venv/bin/python (or ~/idraw/venv/bin/python)
  patch_engine.py --check [PYTHON]   only report whether the fixes are in place

1. bt_connect.py: PROBE_READ_TIMEOUT 5.0 -> 1.5. The board resets when the serial port is opened and misses the
   first version request; the tool then waits its whole 5 s limit before it resends, and the connect fails.
2. drawcore_serial.py: no background send queue. With the queue the process exits before the queued lines are
   sent; the fix sends one line and waits for `ok`.
"""
import os, re, shutil, subprocess, sys

args = [a for a in sys.argv[1:] if not a.startswith('--')]
check = '--check' in sys.argv
py = args[0] if args else os.path.join(os.path.expanduser(os.environ.get('PLOTMASTER_ENGINE', '~/idraw')), 'venv', 'bin', 'python')
try:
    d = subprocess.check_output([py, '-c', 'import idrawinternal,os;print(os.path.dirname(idrawinternal.__file__))'], text=True).strip()
except Exception as e:  # noqa: BLE001
    sys.exit('Cannot find the idraw engine with %s (%s). Install the idraw_api wheel into that environment first.' % (py, e))
d = os.path.join(d, 'drawcore_plotink')


def patch(name, pattern, repl, done_marker):
    path = os.path.join(d, name)
    s = open(path, encoding='utf-8', newline='').read()
    if done_marker in s:
        print('%s: already patched' % name)
        return True
    new, n = re.subn(pattern, repl, s, flags=re.M)
    if n != 1:
        print('%s: expected one place to patch, found %d: the engine version may differ; nothing changed' % (name, n))
        return False
    if check:
        print('%s: NOT patched' % name)
        return False
    if not os.path.exists(path + '.orig'):
        shutil.copy2(path, path + '.orig')
    open(path, 'w', encoding='utf-8', newline='').write(new)
    print('%s: patched' % name)
    return True


ok1 = patch('bt_connect.py', r'^PROBE_READ_TIMEOUT\s*=\s*[\d.]+', 'PROBE_READ_TIMEOUT = 1.5', 'PROBE_READ_TIMEOUT = 1.5')
ok2 = patch('drawcore_serial.py', r'^([ \t]+)q = _sq\.attach\(port_name\)(?=\s+if q is not None and q\._running and q\.submit)',
            r'\1q = None  # local fix: no background queue; send one line, wait for ok', 'local fix: no background queue')
sys.exit(0 if ok1 and ok2 else 1)
