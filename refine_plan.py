#!/usr/bin/env python3
"""Refine AutoSync audio-only sync plans against the target audio.

Usage: refine_plan.py WORKDIR [--labels a,b,c]

For each label with WORKDIR/out_<label>/{plan.json,synced.flac}:
  measures the residual lag of the synced audio against
  WORKDIR/target_audio.mka in short windows, refits each audio segment's
  source_start and speed, splits a segment where the residual jumps (a small
  edit AutoSync missed), and writes WORKDIR/fix_<label>/plan.json for
  `autosync --render-plan`.

This is the generic version of a one-off hand fix. No episode-specific
numbers here: every correction is measured from the audio itself.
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
HOP = 32                      # 2 ms at 16 kHz -> envelope rate 500 Hz
ENV_RATE = SR / HOP
SPLIT_STEP = 0.03             # split when residual lag jumps by > 30 ms
MAX_SPLITS = 6
TAIL_MARGIN = 0.02            # keep this far from the end of the source audio
MIN_LEAD_GAP = 0.005         # below this, clamp instead of adding a sliver segment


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
    """Onset-strength envelope: log-power derivative at 500 Hz."""
    p = uniform_filter1d(x * x, size=160)
    e = np.sqrt(np.maximum(p[::HOP], 0.0) + 1e-12)
    return np.diff(np.log(e + 2e-3))


def lag_at(a, b, t, w, rate, max_shift):
    """Correlate a against b at time t. Returns (lag_s, corr) or None.

    lag_s > 0 means a plays later than b at that point (a(t+lag) ~ b(t)).
    """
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
    """Waveform correlation where the sources share the same master,
    onset-envelope correlation where only timing matches (different mixes).
    Wave wins only when its median probe correlation reaches its own
    acceptance threshold."""
    total = min(len(ref_wave) / SR, len(x_wave) / SR)
    probes = [total * f for f in (0.15, 0.3, 0.45, 0.6, 0.75, 0.9)]
    probes = [t for t in probes if t + 6 < total]
    wc = []
    for t in probes:
        res = lag_at(x_wave, ref_wave, t, 2.0, SR, 0.5)
        if res:
            wc.append(abs(res[1]))
    if wc and float(np.median(wc)) >= 0.8:
        return 'wave'
    return 'env'


def sample_points(seg, x, ref, mode, dur_limit):
    a, b = float(seg['target_start']), float(seg['target_end'])
    if mode == 'wave':
        win, step, max_shift, corr_min, rate = 2.0, 1.0, 0.5, 0.8, SR
    else:
        win, step, max_shift, corr_min, rate = 4.0, 2.0, 2.5, 0.5, ENV_RATE
    pts = []
    lo = max(a, 0.0) + 0.15
    hi = min(b, dur_limit) - win - 0.15
    t = lo
    while t <= hi:
        res = lag_at(x, ref, t, win, rate, max_shift)
        if res and abs(res[1]) >= corr_min:
            pts.append((t + win / 2, res[0]))
        t += step
    return pts


def fit_line(t, l):
    """Robust line lag = k*t + m. Speed slope only when enough span."""
    t = np.asarray(t, float)
    l = np.asarray(l, float)
    use_k = len(t) >= 5 and np.ptp(t) >= 15.0
    mask = np.ones(len(t), bool)
    k, m = 0.0, float(np.median(l))
    for _ in range(4):
        tt, ll = t[mask], l[mask]
        if len(tt) < 2:
            break
        if use_k:
            k, m = (float(v) for v in np.polyfit(tt, ll, 1))
        else:
            k, m = 0.0, float(np.median(ll))
        res = l - (k * t + m)
        med = np.median(res[mask])
        spread = max(1.4826 * np.median(np.abs(res[mask] - med)), 0.002)
        new = np.abs(res - med) <= max(4 * spread, 0.01)
        if new.sum() < 2 or (new == mask).all():
            break
        mask = new
    tt, ll = t[mask], l[mask]
    if use_k and len(tt) >= 2 and np.ptp(tt) >= 15.0:
        k, m = (float(v) for v in np.polyfit(tt, ll, 1))
    else:
        k, m = 0.0, float(np.median(ll))
    return k, m, int(mask.sum())


def find_split(t, l):
    """Time of a step discontinuity inside a segment, or None.

    Fits a line on each side of every candidate boundary (prefix sums, O(n))
    and compares the two predictions at the boundary. A split is accepted
    only when it also reduces the robust residual spread clearly.
    """
    t = np.asarray(t, float)
    l = np.asarray(l, float)
    n = len(t)
    if n < 7:
        return None
    ct = np.r_[0.0, np.cumsum(t)]
    cl = np.r_[0.0, np.cumsum(l)]
    ctt = np.r_[0.0, np.cumsum(t * t)]
    ctl = np.r_[0.0, np.cumsum(t * l)]

    def line(i, j):
        cnt = j - i
        st = ct[j] - ct[i]
        sl = cl[j] - cl[i]
        stt = ctt[j] - ctt[i]
        stl = ctl[j] - ctl[i]
        den = cnt * stt - st * st
        if abs(den) < 1e-12:
            return 0.0, sl / cnt
        k = (cnt * stl - st * sl) / den
        return k, (sl - k * st) / cnt

    def spread(i, j, k, m):
        r = l[i:j] - (k * t[i:j] + m)
        med = np.median(r)
        return float(np.median(np.abs(r - med)))

    kw, mw = line(0, n)
    w_spread = spread(0, n, kw, mw)
    best = None
    for i in range(3, n - 2):
        x = (t[i - 1] + t[i]) / 2
        kl, ml = line(0, i)
        kr, mr = line(i, n)
        jump = abs((kr * x + mr) - (kl * x + ml))
        if jump < SPLIT_STEP:
            continue
        if max(spread(0, i, kl, ml), spread(i, n, kr, mr)) > 0.75 * w_spread + 0.002:
            continue
        if best is None or jump > best[0]:
            best = (jump, i)
    if best is None:
        return None
    i = best[1]
    return (t[i - 1] + t[i]) / 2


def apply_fit(seg, k, m):
    q = dict(seg)
    s, sp = float(seg['source_start']), float(seg['speed'])
    a = float(seg['target_start'])
    q['source_start'] = s + sp * (k * a + m)
    q['speed'] = sp * (1.0 + k)
    if 'source_end' in seg:
        q['source_end'] = q['source_start'] + q['speed'] * (
            float(seg['target_end']) - a)
    return q


def refine_segment(seg, pts, notes, depth=0):
    if len(pts) < 2:
        notes.append(f"seg {seg['target_start']:.2f}-{seg['target_end']:.2f}: "
                     f"{len(pts)} anchor(s), left unchanged")
        return [seg]
    t = [p[0] for p in pts]
    l = [p[1] for p in pts]
    k, m, used = fit_line(t, l)
    if depth < MAX_SPLITS:
        split = find_split(t, l)
        if split is not None and seg['target_start'] + 0.1 < split < seg['target_end'] - 0.1:
            left_pts = [p for p in pts if p[0] < split]
            right_pts = [p for p in pts if p[0] >= split]
            if len(left_pts) >= 2 and len(right_pts) >= 2:
                a, b = float(seg['target_start']), float(seg['target_end'])
                s0, sp0 = float(seg['source_start']), float(seg['speed'])
                notes.append(f"seg {a:.2f}-{b:.2f}: split at {split:.3f} "
                             f"(residual step)")
                out = []
                out += refine_segment(dict(seg, target_start=a, target_end=split),
                                      left_pts, notes, depth + 1)
                # The right child starts at split; the parent source mapping has
                # advanced by sp0 * (split - a) by then.
                out += refine_segment(dict(seg, target_start=split, target_end=b,
                                           source_start=s0 + sp0 * (split - a)),
                                      right_pts, notes, depth + 1)
                return out
    q = apply_fit(seg, k, m)
    if not 0.5 <= q['speed'] <= 2.0:
        notes.append(f"WARNING seg {q['target_start']:.2f}: speed {q['speed']:.6f} "
                     f"outside [0.5, 2], keeping {seg['speed']}")
        q['speed'] = seg['speed']
        q['source_start'] = seg['source_start']
    notes.append(f"seg {q['target_start']:.3f}-{q['target_end']:.3f}: k={k:+.6f} "
                 f"offset_at_start={k * q['target_start'] + m:+.4f}s "
                 f"speed={q['speed']:.6f} anchors={used}/{len(pts)}")
    return start_late(q, notes)


def start_late(seg, notes):
    """Handle a segment that would need source audio from before 0.

    The source starts later than the segment does.  Moving only source_start
    to 0 would undo the measured correction for the whole segment, so the
    segment starts later instead, after a short gap.
    """
    if seg['source_start'] >= 0:
        return [seg]
    a, b = float(seg['target_start']), float(seg['target_end'])
    late = -seg['source_start'] / seg['speed']
    q = dict(seg, source_start=0.0)
    if late < MIN_LEAD_GAP:
        notes.append(f"seg {a:.2f}: clamped source_start "
                     f"{seg['source_start']:.4f} -> 0")
        return [q]
    q['target_start'] = min(a + late, b)
    notes.append(f"seg {a:.2f}: source starts {late:.3f}s late; gap "
                 f"at {a:.3f}-{q['target_start']:.3f}")
    gap = dict(kind='reference', target_start=a, target_end=q['target_start'],
               reason='source starts late')
    return [gap, q] if q['target_start'] < b else [gap]


def end_early(segments, source_len, notes):
    """End with a gap when the source runs out before the target does."""
    i = max((n for n, s in enumerate(segments) if s['kind'] == 'audio'), default=None)
    if i is None:
        return segments
    last = segments[i]
    a, b = float(last['target_start']), float(last['target_end'])
    stop = a + (source_len - TAIL_MARGIN - last['source_start']) / last['speed']
    if stop >= b:
        return segments
    notes.append(f'seg {a:.2f}: source ends {b - stop:.3f}s early; gap '
                 f'at {stop:.3f}-{b:.3f}')
    gap = dict(kind='reference', target_start=stop, target_end=b,
               reason='source ends early')
    return [*segments[:i], dict(last, target_end=stop), gap, *segments[i + 1:]]


def join_references(segments):
    """Merge touching reference segments (never picture-verified inserts)."""
    out = []
    for seg in segments:
        prev = out[-1] if out else None
        if (prev and prev['kind'] == seg['kind'] == 'reference'
                and not prev.get('verified_insert') and not seg.get('verified_insert')
                and prev['target_end'] == seg['target_start']):
            out[-1] = dict(prev, target_end=seg['target_end'])
        else:
            out.append(seg)
    return out


def derive_source_cuts(segments):
    cuts = []
    idx = [i for i, s in enumerate(segments) if s['kind'] == 'audio']
    for li, ri in zip(idx[:-1], idx[1:]):
        if any(s['kind'] != 'verified_gap' for s in segments[li + 1:ri]):
            continue
        left, right = segments[li], segments[ri]
        end = left['source_start'] + (left['target_end'] - left['target_start']) * left['speed']
        start = right['source_start']
        if start - end > 0.25:
            cuts.append(dict(target_time=left['target_end'], source_start=end,
                             source_end=start, removed_seconds=start - end))
    return cuts


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('workdir')
    ap.add_argument('--labels', default='')
    args = ap.parse_args()
    W = Path(args.workdir)
    labels = [x for x in args.labels.split(',') if x]
    if not labels:
        labels = sorted(p.name[4:] for p in W.glob('out_*') if (p / 'plan.json').is_file())
    if not labels:
        sys.exit(f'no out_*/plan.json under {W}')
    ref_wave = load(W / 'target_audio.mka')
    ref_env = envelope(ref_wave)
    dur_limit = len(ref_wave) / SR
    failed = False
    for label in labels:
        src_dir = W / f'out_{label}'
        plan_path = src_dir / 'plan.json'
        synced = src_dir / 'synced.flac'
        if not plan_path.is_file() or not synced.is_file():
            print(f'{label}: missing {src_dir}/plan.json or synced.flac', file=sys.stderr)
            failed = True
            continue
        x_wave = load(synced)
        x_env = envelope(x_wave)
        mode = detect_mode(x_wave, ref_wave, x_env, ref_env)
        if mode == 'wave':
            x, ref = x_wave, ref_wave
        else:
            x, ref = x_env, ref_env
        print(f'== {label}: {mode} mode, {len(x_wave) / SR:.2f}s vs target {dur_limit:.2f}s')
        plan = json.loads(plan_path.read_text())
        notes = []
        new_segments = []
        for seg in plan['segments']:
            if seg['kind'] != 'audio':
                new_segments.append(seg)
                continue
            pts = sample_points(seg, x, ref, mode, dur_limit)
            new_segments.extend(refine_segment(seg, pts, notes))
        source = load(plan['audio'])
        new_segments = end_early(new_segments, len(source) / SR, notes)
        new_segments = join_references(new_segments)
        plan['segments'] = new_segments
        plan['source_cuts'] = derive_source_cuts(new_segments)
        plan['method'] = plan.get('method', '') + ', refined'
        out = W / f'fix_{label}'
        out.mkdir(parents=True, exist_ok=True)
        (out / 'plan.json').write_text(json.dumps(plan, indent=2))
        (out / 'refine.txt').write_text('\n'.join(notes) + '\n')
        for n in notes:
            print('  ' + n)
    sys.exit(1 if failed else 0)


if __name__ == '__main__':
    main()
