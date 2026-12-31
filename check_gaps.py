#!/usr/bin/env python3
"""Find stretches where a synced track clearly fits better at another time.

check_lags.py looks 0.3 s each way and drops windows it cannot match, so a
missed source cut (audio 0.3-6 s off for some seconds) does not show there.
This check compares the match near zero with the best match within SEARCH.
A weak match that is still best near zero is only a different mix: not reported.
A weak match that is steadily better at one other time is reported too; for this
the track is compared with another source track, which has no capture noise.

It also stops on the target's own sound copied into a synced track. A gap must
be silent (user, 2026-12-30): the capture's hiss is louder than a disc's silence.

Usage: python local/check_gaps.py work/epNNN
"""
import json
import subprocess
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import refine_plan as rp
from check_lags import reference

WIN, STEP, SEARCH = 3.0, 1.0, 6.0
NEAR = 0.1            # s; closer than this is check_lags.py's job
CORR, BETTER = 0.45, 0.15
SAME = 0.04           # neighbouring windows must agree on the lag
WEAK = dict(near=0.06, search=1.5, corr=0.28, better=0.15)      # and WEAK_RUN neighbours that agree:
WEAK_RUN = 4          # no false alarm on 26 episodes, and it found two real errors
LOST_LEVEL, LOST_DROP, LOST_RUN = -45.0, 20.0, 0.25      # dB, dB, s: see lost_at_cuts


def far_windows(x, ref, dur, near=NEAR, search=SEARCH, corr=CORR, better=BETTER):
    out = []
    for t in np.arange(0, dur - WIN - 0.5, STEP):
        here = rp.lag_at(x, ref, t, WIN, rp.ENV_RATE, near)
        wide = rp.lag_at(x, ref, t, WIN, rp.ENV_RATE, search)
        if here and wide and abs(wide[0]) > near and wide[1] >= corr and wide[1] - here[1] >= better:
            out.append((float(t), *wide))
    return out


def stretches(rows, least=2):
    """[(start, end, lag, corr)] where LEAST or more neighbours agree."""
    runs, cur = [], []
    for r in [*rows, (np.inf, 0.0, 0.0)]:
        if cur and (r[0] - cur[-1][0] > STEP * 2 or abs(r[1] - cur[-1][1]) > SAME):
            if len(cur) >= least:
                runs.append((cur[0][0], cur[-1][0] + WIN, float(np.median([c[1] for c in cur])), max(c[2] for c in cur)))
            cur = []
        cur.append(r)
    return runs


def far_off(x, ref, dur, disc=None):
    """All stretches of X that belong at another time. DISC: another source track's envelope, for a weak match."""
    out = stretches(far_windows(x, ref, dur))
    for weak in stretches(far_windows(x, ref if disc is None else disc, dur, **WEAK), WEAK_RUN):
        if not any(a < weak[1] and weak[0] < b for a, b, *_ in out):
            out.append(weak)
    return sorted(out)


def lost_at_cuts(x, others, segments):
    """[(start, seconds)] near a cut where X is silent but all OTHERS have sound: the cut sits in the wrong place."""
    n = rp.SR // 20                                          # levels in 0.05 s steps
    size = min(map(len, (x, *others))) // n
    db = [10 * np.log10((w[:size * n].reshape(size, n).astype(np.float64) ** 2).mean(1) + 1e-12) for w in (x, *others)]
    heard = np.min(db[1:], axis=0)
    gone = (heard > LOST_LEVEL) & (db[0] < heard - LOST_DROP)
    cuts = [b['target_start'] for a, b in zip(segments, segments[1:]) if a['kind'] == b['kind'] == 'audio' and
            b['source_start'] - a['source_start'] - a['speed'] * (a['target_end'] - a['target_start']) > 0.06]
    edges = np.flatnonzero(np.diff(np.r_[0, gone.astype(int), 0])) / 20
    return [(float(a), float(b - a)) for a, b in zip(edges[::2], edges[1::2])
            if b - a >= LOST_RUN and any(a - 2 < t < b + 2 for t in cuts)]


def first_channel(path):
    raw = subprocess.run(['ffmpeg', '-v', 'error', '-i', str(path), '-af', 'pan=mono|c0=c0', '-ar', '48000', '-f', 'f32le', '-'],
                         check=True, capture_output=True).stdout
    return np.frombuffer(raw, np.float32)


def copied(x, ref, hop=960):
    """[(start, end)] of 0.06 s or more where x is the target's own sound, sample for sample."""
    n = min(len(x), len(ref)) // hop
    a, b = (v[:n * hop].reshape(n, hop).astype(np.float64) for v in (ref, x))
    power = (a ** 2).mean(1)
    gain = (a * b).sum(1) / np.maximum((a ** 2).sum(1), 1e-15)
    rest = ((b - gain[:, None] * a) ** 2).mean(1)
    same = (power > 1e-9) & (abs(gain - 1) < 0.03) & (rest < np.maximum(0.003 * power, 4e-9))
    edges = np.flatnonzero(np.diff(np.r_[0, same.astype(int), 0]))
    return [(p * hop / 48000, q * hop / 48000) for p, q in zip(edges[::2], edges[1::2]) if q - p >= 3]


def main():
    work = Path(sys.argv[1])
    failed = False
    clock = lambda s: f'{int(s // 60)}:{s % 60:04.1f}'
    target = first_channel(work / 'target_audio.mka')
    for d in sorted(p.parent for p in work.glob('fix_*/synced.flac')):
        ref_w = rp.load(reference(d))
        ref, dur = rp.envelope(ref_w), len(ref_w) / rp.SR
        others = [p for p in sorted(work.glob('fix_*/synced.flac')) if p.parent != d]
        first = others[0] if others else None
        disc = rp.envelope(rp.load(first)) if first else None
        runs = far_off(rp.envelope(rp.load(d / 'synced.flac')), ref, dur, disc)
        failed |= bool(runs)
        print(f"{d.name[4:]}: {'FAR OFF' if runs else 'OK'} " +
              ' '.join(f'[{clock(a)}-{clock(b)} {l:+.2f}s corr {c:.2f}]' for a, b, l, c in runs))
        fills = copied(first_channel(d / 'synced.flac'), target)
        failed |= bool(fills)
        if fills:
            print(f"{d.name[4:]}: TARGET SOUND IN GAP " + ' '.join(f'[{clock(a)} {b - a:.2f}s]' for a, b in fills))
        if first is not None:
            lost = lost_at_cuts(rp.load(d / 'synced.flac'), [rp.load(first), rp.load(work / 'target_audio.mka')],
                                json.loads((d / 'plan.json').read_text())['segments'])
            failed |= bool(lost)
            if lost:
                print(f"{d.name[4:]}: SOUND CUT AWAY " + ' '.join(f'[{clock(a)} {s:.2f}s]' for a, s in lost))
    sys.exit(1 if failed else 0)


if __name__ == '__main__':
    main()
