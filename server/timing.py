"""How long a plot takes: a model that learns from real plots, and the time left during one.

A job is described by four numbers read from the commands sent to the board (tools/plotrun.py): seconds of pen-down
travel and of pen-up travel at the set feed rates, seconds of pen lifting and dwelling, and the number of moves. The
first three are what the commands would take with instant acceleration, so speeds and pen settings are already in
them. The model multiplies each by a factor (seconds per move for the last) that is fitted to timing observed on this
machine: windows of about a minute, recorded while plotting.
"""
import json, os, time

PRIOR = [1.0, 1.0, 1.0, 0.0]      # before anything is observed: the commands take what they say
WEIGHT = [11.0, 11.0, 11.0, 55.0]  # pull towards PRIOR, worth about two minutes of observation per term
WINDOW = 60.0                      # s per observation
MIN_LAST = 10.0                    # s: the shortest closing window kept
KEEP = 3000                        # observations used (about 50 hours of plotting): older ones drop out
SETTLE = 60.0                      # s: how much the model counts against this plot's own pace


def predict(coef, x):
    return sum(c * v for c, v in zip(coef, x))


def minus(a, b):
    return [max(0.0, p - q) for p, q in zip(a, b)]


def plus(a, b):
    return [p + q for p, q in zip(a, b)]


def _solve(a, b):
    n = len(b)
    m = [row[:] + [v] for row, v in zip(a, b)]
    for i in range(n):
        p = max(range(i, n), key=lambda r: abs(m[r][i]))
        m[i], m[p] = m[p], m[i]
        for r in range(n):
            if r != i:
                f = m[r][i] / m[i][i]
                m[r] = [u - f * v for u, v in zip(m[r], m[i])]
    return [m[i][n] / m[i][i] for i in range(n)]


def fit(obs):
    """Least squares over [(x, seconds)], longer windows counting for more, no term negative."""
    n = len(PRIOR)
    a = [[WEIGHT[i] ** 2 if i == j else 0.0 for j in range(n)] for i in range(n)]
    b = [WEIGHT[i] ** 2 * PRIOR[i] for i in range(n)]
    for x, sec in obs:
        w = 1.0 / max(sec, 1.0)
        for i in range(n):
            b[i] += w * x[i] * sec
            for j in range(n):
                a[i][j] += w * x[i] * x[j]
    free = list(range(n))
    while True:
        got = _solve([[a[i][j] for j in free] for i in free], [b[i] for i in free])
        if all(c >= 0 for c in got):
            break
        free.pop(min(range(len(got)), key=lambda i: got[i]))
    coef = [0.0] * n
    for i, c in zip(free, got):
        coef[i] = c
    return coef


def usable(x, sec):
    """False for a window that timed something else: a stall, a sleeping machine, a clock jump."""
    nominal = predict(PRIOR, x)
    return nominal > 0 and 0.3 < sec / nominal < 8


class Log:
    """The observations, one JSON line each, and the factors fitted to them."""
    def __init__(self, path):
        self.path, self.obs = path, []
        try:
            with open(path) as f:
                for line in f:
                    try:
                        d = json.loads(line)
                        self.obs.append(([float(v) for v in d['x']], float(d['s'])))
                    except (ValueError, KeyError, TypeError):
                        pass
        except OSError:
            pass
        self.obs = self.obs[-KEEP:]
        self.coef = fit(self.obs)

    def add(self, x, sec):
        if not usable(x, sec):
            return
        self.obs = (self.obs + [(x, sec)])[-KEEP:]
        self.coef = fit(self.obs)
        try:
            with open(self.path, 'a') as f:
                f.write(json.dumps({'t': int(time.time()), 's': round(sec, 2), 'x': [round(v, 2) for v in x]}) + '\n')
        except OSError:
            pass


class Watch:
    """Cuts one run of the engine into observation windows."""
    def __init__(self, log):
        self.log, self.last = log, None

    def see(self, prog, final=False):
        if not prog or prog.get('fake') or not prog.get('first') or 'x' not in prog:
            return
        if self.last is None:
            self.last = (prog['first'], [0.0] * len(PRIOR))
        sec = prog['t'] - self.last[0]
        if sec >= (MIN_LAST if final else WINDOW):
            self.log.add(minus(prog['x'], self.last[1]), sec)
            self.last = (prog['t'], prog['x'])


def time_left(coef, total, done, seconds, before=(0.0, None)):
    """Seconds still to go: the model's figure for the rest, times how this plot is running compared with the model.
    `done` was reached in `seconds`; `before` is (seconds, done) of the same plot ahead of a pause."""
    past = predict(coef, done) + (predict(coef, before[1]) if before[1] else 0.0)
    pace = (seconds + before[0] + SETTLE) / (past + SETTLE)
    return pace * predict(coef, minus(total, done))
