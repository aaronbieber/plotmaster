#!/usr/bin/env python3
"""The plot-time model: it learns a machine from observed windows, and the time left closes in during a plot.

  python3 tests/timing_test.py
"""
import os, random, sys, tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'server'))
import timing  # noqa: E402

bad = []


def check(name, cond, detail=''):
    print(('ok   ' if cond else 'FAIL ') + name + ('' if cond else '  ' + str(detail)))
    cond or bad.append(name)


def job(seed, sec=1800.0):
    """A plot as a list of one-minute pieces of work, each with its own mix of long lines and dabs."""
    r = random.Random(seed)
    out = []
    for _ in range(int(sec / 60)):
        lifts = r.uniform(0, 40)
        out.append([60 - lifts, r.uniform(1, 8), lifts, r.uniform(50, 600)])
    return out


MACHINE = [1.15, 1.4, 0.8, 0.012]      # a made-up machine, unlike the prior


def total(xs):
    t = [0.0] * 4
    for x in xs:
        t = timing.plus(t, x)
    return t


def real(x):
    return timing.predict(MACHINE, x)


path = os.path.join(tempfile.mkdtemp(), 'timing.jsonl')
log = timing.Log(path)
check('with nothing observed, the commands are taken at their word', log.coef == timing.PRIOR, log.coef)

test = total(job(99))
errors = []
for plot in range(8):
    errors.append(abs(timing.predict(log.coef, test) / real(test) - 1))
    for x in job(plot):
        log.add(x, real(x) * random.Random(plot).uniform(0.97, 1.03))
errors.append(abs(timing.predict(log.coef, test) / real(test) - 1))
check('the estimate of a new drawing improves with plots', errors[-1] < 0.02 < errors[0] and errors[1] < errors[0], errors)
check('what was learned survives a restart', timing.Log(path).coef != timing.PRIOR
      and abs(timing.predict(timing.Log(path).coef, test) / real(test) - 1) < 0.03)
check('no term goes negative', min(timing.fit([([60, 0, 0, 10], 30.0), ([0, 0, 60, 900], 200.0)])) >= 0)
n = len(log.obs)
log.add([60, 0, 0, 10], 900.0)
check('a stalled window is not learned from', len(log.obs) == n)

# during one plot, from a model that knows nothing about the machine
xs, done, seconds, errs = job(5), [0.0] * 4, 0.0, []
whole = total(xs)
for x in xs[:-1]:
    done, seconds = timing.plus(done, x), seconds + real(x)
    left = real(timing.minus(whole, done))
    errs.append(abs(timing.time_left(timing.PRIOR, whole, done, seconds) - left) / real(whole))
check('the time left closes in as the plot goes on', sum(errs[-5:]) < sum(errs[:5]) and errs[-1] < 0.01, (errs[:5], errs[-5:]))

# a pause does not forget the pace so far
mid = len(xs) // 2
before = (sum(real(x) for x in xs[:mid]), total(xs[:mid]))
rest = total(xs[mid:])
left = timing.time_left(timing.PRIOR, rest, [0.0] * 4, 0.0, before)
check('the pace carries over a resume', abs(left / real(rest) - 1) < abs(timing.predict(timing.PRIOR, rest) / real(rest) - 1), left)

w = timing.Watch(timing.Log(os.path.join(tempfile.mkdtemp(), 'w.jsonl')))
w.see({'first': 1000.0, 't': 1030.0, 'x': [25, 2, 3, 100], 'fake': False})
check('a window is not closed early', not w.log.obs)
w.see({'first': 1000.0, 't': 1065.0, 'x': [55, 4, 6, 200], 'fake': False})
w.see({'first': 1000.0, 't': 1090.0, 'x': [75, 6, 8, 280], 'fake': False}, final=True)
check('windows are the differences, with a shorter last one', [s for _, s in w.log.obs] == [65.0, 25.0]
      and w.log.obs[1][0] == [20, 2, 2, 80], w.log.obs)

print('\nall checks passed' if not bad else '\nFAILED: %s' % ', '.join(bad))
sys.exit(1 if bad else 0)
