#!/usr/bin/env python3
"""Verify synced audio tracks against the target audio.

Usage: verify_sync.py WORKDIR [--labels a,b,c]

For each label: compares WORKDIR/fix_<label>/synced.flac (fallback:
out_<label>/synced.flac) with WORKDIR/target_audio.mka in sliding windows
across the whole episode, skipping windows that cross plan joins. Writes
WORKDIR/verify.json and exits 1 if any track fails.

Pass: reliable windows >= 50% (at least 30), median |lag| <= 5 ms,
p95 |lag| <= 20 ms, max |lag| <= 60 ms, and the synced track must not end more
than 0.5 s before the target. Two correlators are tried: waveform
correlation when the two tracks share a master, onset-envelope correlation
when only timing matches (different mixes); abs(corr) so an inverted-polarity
source still matches. The better, more reliable mode wins.
"""
import argparse
import json
import subprocess
import sys
from pathlib import Path

import numpy as np
from scipy.ndimage import uniform_filter1d
from scipy.signal import butter, fftconvolve, sosfilt

SR = 16000
SOS = butter(4, [200, 4000], 'band', fs=SR, output='sos')
HOP = 32
ENV_RATE = SR / HOP
THRESH = dict(median_ms=5.0, p95_ms=20.0, max_ms=60.0, reliable=0.50, min_good=30)
MAX_SHORT = 0.5   # seconds a synced track may end before the target
MODES = {
    'wave': dict(rate=SR, win=2.0, step=1.0, max_shift=1.0, corr_min=0.8),
    'env': dict(rate=ENV_RATE, win=4.0, step=2.0, max_shift=2.5, corr_min=0.5),
}


def load(path):
    r = subprocess.run(
        ['ffmpeg', '-v', 'error', '-nostdin', '-i', str(path),
         '-map', '0:a:0', '-ac', '1', '-ar', str(SR), '-f', 'f32le', '-'],
        capture_output=True)
    if r.returncode:
        raise RuntimeError(f'ffmpeg decode failed: {path}\n'
                           + r.stderr.decode(errors='replace')[-800:])
    return sosfilt(SOS, np.frombuffer(r.stdout, np.float32).astype(float))


def envelope(x):
    p = uniform_filter1d(x * x, size=160)
    e = np.sqrt(np.maximum(p[::HOP], 0.0) + 1e-12)
    return np.diff(np.log(e + 2e-3))


def lag_at(a, b, t, w, rate, max_shift):
    i = int(round(t * rate))
    n = int(round(w * rate))
    m = int(round(max_shift * rate))
    lo = max(0, i - m)
    hi = min(len(a), i + n + m)
    q = b[i:i + n]
    if len(q) < n or hi - lo < n:
        return None
    x = a[lo:hi]
    q = q - q.mean()
    x = x - x.mean()
    c = fftconvolve(x, q[::-1], 'valid')
    cs = np.cumsum(np.r_[0.0, x * x])
    den = np.sqrt(np.maximum(cs[n:] - cs[:-n], 1e-12) * max(float(q @ q), 1e-12))
    r = c / den
    k = int(np.argmax(np.abs(r)))
    return (k + lo - i) / rate, float(r[k])


def detect_mode(x_wave, ref_wave, x_env, ref_env):
    total = min(len(ref_wave) / SR, len(x_wave) / SR)
    probes = [total * f for f in (0.15, 0.3, 0.45, 0.6, 0.75, 0.9)]
    probes = [t for t in probes if t + 6 < total]
    wc, ec = [], []
    for t in probes:
        r = lag_at(x_wave, ref_wave, t, 2.0, SR, 0.5)
        if r:
            wc.append(abs(r[1]))
        r = lag_at(x_env, ref_env, t, 4.0, ENV_RATE, 2.5)
        if r:
            ec.append(abs(r[1]))
    if wc and float(np.median(wc)) >= MODES['wave']['corr_min']:
        return 'wave'
    if ec and float(np.median(ec)) >= MODES['wave']['corr_min']:
        return 'env'
    return 'env'


def scan(x, ref, joins, dur_limit, params):
    rate, win = params['rate'], params['win']
    step, max_shift, corr_min = params['step'], params['max_shift'], params['corr_min']
    end = min(dur_limit, len(x) / rate) - win
    sampled = 0
    lags = []
    outliers = []
    t = 0.0
    while t <= end:
        if not any(t - 0.3 < j < t + win + 0.3 for j in joins):
            sampled += 1
            res = lag_at(x, ref, t, win, rate, max_shift)
            if res and abs(res[1]) >= corr_min:
                lags.append(res[0] * 1000.0)
                if abs(res[0] * 1000.0) > THRESH['max_ms']:
                    outliers.append((round(t, 1), round(res[0] * 1000.0, 1),
                                     round(res[1], 2)))
        t += step
    if not lags:
        return dict(sampled=sampled, good=0, reliable=0.0, metrics=None, outliers=[])
    a = np.abs(np.array(lags))
    m = dict(median_ms=round(float(np.median(a)), 2),
             p95_ms=round(float(np.percentile(a, 95)), 2),
             max_ms=round(float(a.max()), 2))
    return dict(sampled=sampled, good=len(lags),
                reliable=round(len(lags) / max(sampled, 1), 3),
                metrics=m, outliers=outliers[:10])


def passes(r):
    return bool(r['metrics']) and (
        r['good'] >= THRESH['min_good']
        and r['reliable'] >= THRESH['reliable']
        and r['metrics']['median_ms'] <= THRESH['median_ms']
        and r['metrics']['p95_ms'] <= THRESH['p95_ms']
        and r['metrics']['max_ms'] <= THRESH['max_ms'])


def verify_label(label, synced, plan, ref_wave, ref_env, dur_limit):
    x_wave = load(synced)
    x_env = envelope(x_wave)
    joins = sorted({float(s['target_start']) for s in plan['segments']}
                   | {float(s['target_end']) for s in plan['segments']})
    first = detect_mode(x_wave, ref_wave, x_env, ref_env)
    order = [first] + [m for m in ('wave', 'env') if m != first]
    best = None
    for mode in order:
        x, ref = (x_wave, ref_wave) if mode == 'wave' else (x_env, ref_env)
        r = scan(x, ref, joins, dur_limit, MODES[mode])
        r['mode'] = mode
        r['ok'] = passes(r)
        if best is None or (r['ok'], r['reliable']) > (best['ok'], best['reliable']):
            best = r
        if r['ok']:
            break
    short = dur_limit - len(x_wave) / SR
    if short > MAX_SHORT:
        best['ok'] = False
        best['reason'] = f'synced track ends {short:.2f}s before the target'
    best.update(label=label, synced=str(synced), short_s=round(short, 3),
                warnings=plan.get('warnings', []),
                review_count=len(plan.get('review', [])))
    return best


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('workdir')
    ap.add_argument('--labels', default='')
    args = ap.parse_args()
    W = Path(args.workdir)
    labels = [x for x in args.labels.split(',') if x]
    if not labels:
        labels = sorted(p.name[4:] for p in W.glob('fix_*') if (p / 'plan.json').is_file())
    if not labels:
        sys.exit(f'no fix_*/plan.json under {W}')
    ref_wave = load(W / 'target_audio.mka')
    ref_env = envelope(ref_wave)
    dur_limit = len(ref_wave) / SR
    results = []
    for label in labels:
        fix = W / f'fix_{label}'
        out = W / f'out_{label}'
        synced = (fix / 'synced.flac') if (fix / 'synced.flac').is_file() else (out / 'synced.flac')
        plan_path = (fix / 'plan.json') if (fix / 'plan.json').is_file() else (out / 'plan.json')
        if not synced.is_file() or not plan_path.is_file():
            results.append(dict(label=label, ok=False, reason='missing synced.flac or plan.json'))
            continue
        plan = json.loads(plan_path.read_text())
        wave, env = ref_wave, ref_env
        if plan.get('timed_from'):      # another mix: compare with the synced track that gave the timing
            wave = load(W / f"fix_{plan['timed_from']}" / 'synced.flac')
            env = envelope(wave)
        r = verify_label(label, synced, plan, wave, env, dur_limit)
        results.append(r)
        if r.get('metrics'):
            print(f"{label}: {'OK' if r['ok'] else 'FAIL'} mode={r['mode']} "
                  f"windows {r['good']}/{r['sampled']} reliable={r['reliable']} "
                  f"median={r['metrics']['median_ms']}ms p95={r['metrics']['p95_ms']}ms "
                  f"max={r['metrics']['max_ms']}ms"
                  + (f" outliers={r['outliers']}" if r.get('outliers') else '')
                  + (f" ({r['reason']})" if r.get('reason') else ''))
        else:
            print(f"{label}: FAIL ({r.get('reason', 'no reliable windows')}; "
                  f"{r.get('good')}/{r.get('sampled')} windows)")
        if r.get('warnings'):
            print(f"  plan warnings: {r['warnings']}")
    overall = all(r.get('ok') for r in results)
    (W / 'verify.json').write_text(json.dumps(
        dict(ok=overall, thresholds=THRESH, modes=MODES, tracks=results), indent=2))
    sys.exit(0 if overall else 1)


if __name__ == '__main__':
    main()
