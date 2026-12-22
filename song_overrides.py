#!/usr/bin/env python3
"""Create per-cue overrides for song / lyric subtitles from an accepted reference.

Whisper timestamps are unreliable for singing, so song cues are aligned
against another episode whose lyrics were accepted. Run with the AutoSync
Python (numpy/scipy; verify_sync.lag_at is used):

    ~/src/AutoSync/AutoSync/.venv/bin/python song_overrides.py \
        --this-audio work/ep003/fix_src2_dts_2ch/synced.flac \
        --ref-audio  work/ep002/fix_src2_dts_2ch/synced.flac \
        --this-subs  /path/to/ep003.synced.ass \
        --ref-subs   work/ep002/subtitles.ass \
        --style 'Kanji Karaoke op' \
        --out local/ep003_subs_sub2_song_overrides.json

The two audio files must contain the same song. The lag between them is
measured with verify_sync.lag_at in --samples windows across the reference
lyric span, fitted linearly lag(t) = slope * t + intercept, and reference cue
times are mapped as this_time = ref_time + lag(ref_time).

Cues are paired in order (same translation only: match by content). A count
mismatch or a text-prefix mismatch is an error. The output is a JSON list
accepted by retime_subs.py --overrides.
"""
import argparse
import json
import re
import sys
from pathlib import Path


def parse_clock(s):
    h, m, rest = s.strip().split(':')
    return int(h) * 3600 + int(m) * 60 + float(rest)


def norm(text):
    return re.sub(r'\{[^}]*\}', '', text).strip()


def load_cues(path, style):
    from verify_subs import parse_cues
    cues = parse_cues(path, [style])
    cues.sort(key=lambda c: c['start'])
    return cues


def fit_lag(points):
    """Least-squares line lag = slope * t + intercept from (t, lag) points."""
    n = len(points)
    if n < 3:
        raise ValueError(f'need at least 3 lag samples, got {n}')
    mx = sum(t for t, _ in points) / n
    my = sum(v for _, v in points) / n
    den = sum((t - mx) ** 2 for t, _ in points)
    if den <= 0:
        raise ValueError('lag sample times have no spread')
    slope = sum((t - mx) * (v - my) for t, v in points) / den
    intercept = my - slope * mx
    return slope, intercept


def map_time(t, slope, intercept):
    return t + slope * t + intercept


def build_overrides(this_cues, ref_cues, slope, intercept, prefix=20):
    if len(this_cues) != len(ref_cues):
        raise ValueError(
            f'cue count mismatch: this={len(this_cues)} ref={len(ref_cues)} '
            '(wrong reference translation or missing lines)')
    ov = []
    for c, r in zip(this_cues, ref_cues):
        k3, k2 = norm(c['text']), norm(r['text'])
        if k3[:prefix] != k2[:prefix]:
            raise ValueError(
                f'cue text mismatch at {c["start"]:.2f}: '
                f'{k3[:40]!r} != {k2[:40]!r}')
        ov.append(dict(style=c['style'], text=k3[:24],
                       old_start=round(c['start'], 2),
                       start=round(map_time(r['start'], slope, intercept), 2),
                       end=round(map_time(r['end'], slope, intercept), 2)))
    return ov


def measure_lag(this_audio, ref_audio, t0, t1, samples=10, win=2.0,
                max_shift=5.0, min_corr=0.6):
    """Sample lag across [t0, t1] (reference timeline) using verify_sync."""
    import verify_sync as vs
    if t1 - t0 <= win:
        raise ValueError(f'reference span {t0:.1f}-{t1:.1f} is shorter than win {win}')
    a = vs.load(this_audio)
    b = vs.load(ref_audio)
    pts = []
    for i in range(samples):
        center = t0 + (i + 0.5) * (t1 - t0) / samples
        res = vs.lag_at(a, b, center - win / 2.0, win, vs.SR, max_shift)
        if res and abs(res[1]) >= min_corr:
            pts.append((center, res[0]))
    return pts


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--this-audio', required=True)
    ap.add_argument('--ref-audio', required=True)
    ap.add_argument('--this-subs', required=True)
    ap.add_argument('--ref-subs', required=True)
    ap.add_argument('--style', default='Kanji Karaoke op',
                    help='lyric cue style (default: Kanji Karaoke op)')
    ap.add_argument('--out', required=True, help='write the overrides JSON here')
    ap.add_argument('--samples', type=int, default=10)
    ap.add_argument('--win', type=float, default=2.0)
    ap.add_argument('--max-shift', type=float, default=5.0)
    ap.add_argument('--min-corr', type=float, default=0.6)
    ap.add_argument('--prefix', type=int, default=20)
    a = ap.parse_args()

    this_cues = load_cues(a.this_subs, a.style)
    ref_cues = load_cues(a.ref_subs, a.style)
    if not this_cues or not ref_cues:
        sys.exit(f'no cues with style {a.style!r} in one of the subtitle files')
    if len(this_cues) != len(ref_cues):
        sys.exit(f'cue count mismatch: this={len(this_cues)} ref={len(ref_cues)}')
    pts = measure_lag(a.this_audio, a.ref_audio,
                      ref_cues[0]['start'], ref_cues[-1]['end'],
                      a.samples, a.win, a.max_shift, a.min_corr)
    slope, intercept = fit_lag(pts)
    resid = [lag - (slope * t + intercept) for t, lag in pts]
    print(f'lag: {len(pts)}/{a.samples} samples; '
          f'lag(t) = {slope:+.6f}*t {intercept:+.3f}; '
          f'max |resid| {max(abs(r) for r in resid) * 1000:.0f} ms')
    ov = build_overrides(this_cues, ref_cues, slope, intercept, a.prefix)
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps(ov, ensure_ascii=False, indent=1) + '\n')
    print(f'wrote {len(ov)} overrides -> {a.out}')


if __name__ == '__main__':
    main()
