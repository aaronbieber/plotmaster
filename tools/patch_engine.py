#!/usr/bin/env python3
"""Apply the two fixes the maker's engine (`idrawcli` / `pyidraw`, 0.1.0.dev0) needs with a real DrawCore board.
See "The engine patches" in the README for what they do and why.

  patch_engine.py [PYTHON]           PYTHON is the engine environment's Python; defaults to
                                     $PLOTMASTER_ENGINE/venv/bin/python or ~/.local/share/plotmaster/venv/bin/python
  patch_engine.py --check [PYTHON]   change nothing; only report

Safe to run again and again. All or nothing: unless both files can be patched, neither is changed. Before a file is
changed, the maker's version is saved beside it as `*.orig`.
Exit status: 0 both fixes are in place; 1 they are not (the reason is printed).
"""
import os
import re
import shutil
import subprocess
import sys

TESTED = '0.1.0.dev0'
FIXES = [
    {'file': 'bt_connect.py',
     'what': 'retry the connection after 1.5 s instead of 5 s (PROBE_READ_TIMEOUT)',
     'pattern': r'^PROBE_READ_TIMEOUT[ \t]*=[ \t]*[\d.]+',
     'repl': 'PROBE_READ_TIMEOUT = 1.5',
     'done': r'^PROBE_READ_TIMEOUT[ \t]*=[ \t]*1\.5(?![\d.])',
     'look': 'PROBE_READ_TIMEOUT'},
    {'file': 'drawcore_serial.py',
     'what': 'send one line and wait for "ok" (no background send queue)',
     'pattern': r'^([ \t]+)q = _sq\.attach\(port_name\)(?=\s+if q is not None and q\._running and q\.submit)',
     'repl': r'\1q = None  # local fix: no background queue; send one line, wait for ok',
     'done': r'^[ \t]+q = None[ \t]+# local fix: no background queue',
     'look': '_sq.'},
]
ASK = ('What to do: install engine %s if you can. Otherwise do not plot with this engine: compare the lines above with\n'
       'the patterns in %s (see "The engine patches" in the README) and report it to this project.'
       % (TESTED, os.path.abspath(__file__)))


def say(*lines):
    print('patch_engine:', *lines, flush=True)


def fail(message):
    print('patch_engine: ERROR: %s' % message, file=sys.stderr, flush=True)
    sys.exit(1)


def engine(py):
    """Where the engine's serial code is, and which version it says it is."""
    code = ('import idrawinternal, os\n'
            'print(os.path.dirname(os.path.abspath(idrawinternal.__file__)))\n'
            'try:\n'
            '    from importlib.metadata import version\n'
            '    print(version("idraw-api"))\n'
            'except Exception:\n'
            '    print("unknown")\n')
    try:
        r = subprocess.run([py, '-c', code], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as e:
        fail('could not run the engine\'s Python, %s: %s\nIs the engine environment there? Run install.sh.' % (py, e))
    if r.returncode != 0:
        fail('%s cannot import the engine (idrawinternal). Python said:\n%s\nInstall it first: ./install.sh --engine '
             '<the maker\'s zip>' % (py, r.stderr.strip()))
    folder, version = r.stdout.strip().splitlines()[-2:]
    return os.path.join(folder, 'drawcore_plotink'), version


def read(path):
    try:
        with open(path, encoding='utf-8', newline='') as f:
            return f.read()
    except (OSError, UnicodeDecodeError) as e:
        fail('cannot read %s: %s\nThis engine may be laid out differently from %s. Nothing was changed.' % (path, e, TESTED))


def write(path, text):
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8', newline='') as f:
        f.write(text)
    shutil.copymode(path, tmp)
    os.replace(tmp, path)


def related(text, needle):
    found = ['    line %d: %s' % (i, l.strip()) for i, l in enumerate(text.splitlines(), 1) if needle in l]
    return '\n'.join(found[:12]) or '    (no line mentions %s)' % needle


def main():
    args = [a for a in sys.argv[1:] if not a.startswith('--')]
    flags = [a for a in sys.argv[1:] if a.startswith('--')]
    if [f for f in flags if f != '--check'] or len(args) > 1:
        fail('usage: patch_engine.py [--check] [PYTHON]')
    check = '--check' in flags
    home = os.environ.get('PLOTMASTER_ENGINE') or '~/.local/share/plotmaster'
    py = args[0] if args else os.path.join(os.path.expanduser(home), 'venv', 'bin', 'python')
    folder, version = engine(py)
    say('engine version %s in %s' % (version, folder))
    if version != TESTED:
        say('WARNING: only %s has been tested; the patches go in only if the code still matches' % TESTED)

    # look at both files before changing either
    todo, problems = [], []
    for fix in FIXES:
        path = os.path.join(folder, fix['file'])
        text = read(path)
        if re.search(fix['done'], text, re.M):
            say('%s: already patched (%s)' % (fix['file'], fix['what']))
            continue
        new, n = re.subn(fix['pattern'], fix['repl'], text, flags=re.M)
        if n != 1:
            problems.append('%s: expected exactly one place to patch, found %d.\n  Fix: %s\n  File: %s\n  Related lines:\n%s'
                            % (fix['file'], n, fix['what'], path, related(text, fix['look'])))
            continue
        todo.append((fix, path, new))

    if problems:
        fail('the engine\'s code is not what this script expects. NOTHING WAS CHANGED.\n\n%s\n\n%s'
             % ('\n\n'.join(problems), ASK))
    if check:
        for fix, path, _ in todo:
            say('%s: NOT patched (%s)' % (fix['file'], fix['what']))
        if todo:
            fail('the engine is not fully patched. Run: %s %s %s' % (sys.executable, os.path.abspath(__file__), py))
        say('OK: both fixes are in place')
        return

    for fix, path, new in todo:
        try:
            shutil.copy2(path, path + '.orig')     # the file is the maker's here, so an older .orig is replaced
            write(path, new)
        except OSError as e:
            fail('could not write %s: %s\nThe engine may be only partly patched. Check who owns that folder, then run '
                 'this again.' % (path, e))
        say('%s: patched (%s); original saved as %s.orig' % (fix['file'], fix['what'], fix['file']))

    for fix in FIXES:                              # read back what is on disk
        path = os.path.join(folder, fix['file'])
        if not re.search(fix['done'], read(path), re.M):
            fail('%s was written but the fix is not in it. Do not plot; look at %s' % (fix['file'], path))
    say('OK: both fixes are in place')


if __name__ == '__main__':
    main()
