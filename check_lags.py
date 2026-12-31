#!/usr/bin/env python3
"""Check synced tracks across every join, with short windows.

verify_sync.py skips windows that touch a plan join, and a fine-split plan has a
join every few seconds, so a stretch that is off by tens of ms can hide between
them. This check skips nothing. It fails when a track stays more than LIMIT off
for RUN seconds or longer.

Usage: python check_lags.py WORK
"""
import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import refine_plan as rp

WIN, STEP, CORR = 2.0, 0.5, 0.55
LIMIT, RUN = 0.025, 2.0
NEAR, CLEAR = 0.003, 0.15            # s, correlation: see lags


def lags(x, ref, dur, rate=rp.ENV_RATE):
    """[(time, lag)]. X and REF are envelopes, or waveforms at RATE."""
    out = []
    for t in np.arange(0, dur - WIN - 0.3, STEP):
        r = rp.lag_at(x, ref, t, WIN, rate, 0.3)
        if r and rate != rp.ENV_RATE:        # a hum matches one wave later too: a lag must be clearly better than none
            near = rp.lag_at(x, ref, t, WIN, rate, NEAR)
            if abs(near[1]) > abs(r[1]) - CLEAR:
                r = near
        if r and abs(r[1]) >= CORR:
            out.append((t + WIN / 2, r[0]))
    return out


def bad_runs(points, limit=LIMIT, least=RUN):
    """[(start, end, median lag)] for stretches that stay off in one direction."""
    runs, cur = [], []
    for t, l in [*points, (np.inf, 0.0)]:
        if cur and (abs(l) <= limit or np.sign(l) != np.sign(cur[-1][1]) or t - cur[-1][0] > 3):
            if cur[-1][0] - cur[0][0] >= least - STEP:
                runs.append((cur[0][0], cur[-1][0], float(np.median([c[1] for c in cur]))))
            cur = []
        if abs(l) > limit:
            cur.append((t, l))
    return runs


def reference(d):
    """The audio a synced track must match: the target, or the track it is timed from."""
    plan = d / 'plan.json'
    other = json.loads(plan.read_text()).get('timed_from') if plan.is_file() else None
    return d.parent / f'fix_{other}' / 'synced.flac' if other else d.parent / 'target_audio.mka'


def measure(d):
    """lags() of the synced track in fix_LABEL directory D.

    A track timed from another track of the same disc has the same sound, so the
    waveforms are compared: envelopes can match a rhythm at the wrong beat.
    """
    ref = reference(d)
    x, y = rp.load(d / 'synced.flac'), rp.load(ref)
    if ref.name == 'synced.flac':
        return lags(x, y, len(y) / rp.SR, rp.SR)
    return lags(rp.envelope(x), rp.envelope(y), len(y) / rp.SR)


def main():
    work = Path(sys.argv[1])
    failed = False
    for d in sorted(p.parent for p in work.glob('fix_*/synced.flac')):
        pts = measure(d)
        runs = bad_runs(pts)
        a = np.abs([p[1] for p in pts]) * 1000
        failed |= bool(runs)
        print(f"{d.name[4:]}: {'FAIL' if runs else 'OK'} windows={len(pts)} median={np.median(a):.0f}ms "
              f"p95={np.percentile(a, 95):.0f}ms " + ' '.join(
                  f'[{int(s // 60)}:{s % 60:04.1f}-{int(e // 60)}:{e % 60:04.1f} {l * 1000:+.0f}ms]' for s, e, l in runs))
    sys.exit(1 if failed else 0)


if __name__ == '__main__':
    main()
