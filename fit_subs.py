#!/usr/bin/env python3
"""Propose a subtitle retiming plan by fitting subtitle starts to speech onsets.

Run with the project environment and the whisper extra:

    ./bin/python-whisper fit_subs.py \
        --subs  /path/to/original.ass \
        --audio work/epNNN/fix_src2_dts_2ch/synced.flac \
        --styles def2 \
        --chapters work/epNNN/chapters.ffmeta \
        --whisper-cache work/epNNN/whisper.json \
        --out plan.json --overrides-out overrides.draft.json

The audio is on the target timeline, so every onset is a target time. With
--whisper-cache, the Whisper transcript (cached from verify_subs.py) gives a
coarse speech alignment first (offsets up to 120 s): cue starts are matched to
Whisper utterance starts, and each cue then looks for its VAD onset around the
place that alignment predicts. Silero VAD
onsets remain the precision source. After fitting, the whole plan is shifted
so the median (cue start - Whisper onset) equals --baseline-ms (190 ms, the
accepted ep1/ep2 baseline). Whisper timestamps are not reliable for songs:
use song_overrides.py with an accepted reference episode for lyrics.

Without --whisper-cache this is the VAD-only fit. Each sentence-initial
dialogue cue is matched to the nearest onset and the offsets are fitted with a
robust linear model

    onset ~= A + K * source_start

which is written out in the plan format retime_subs.py consumes
(speed = 1 / K).  Bigger local errors are proposed as extra segments: chapter
level (e.g. a next-episode preview) and rolling-window runs, with boundaries
placed in the largest gap between cue starts near the change.

The result is a PROPOSAL.  Signs and burned-in captions are picture-timed and
are skipped; review the plan with verify_subs.py and visual_check.py, and
review overrides.draft.json by hand before using it.
"""
import argparse
import bisect
import json
import re
import statistics
import subprocess
import sys
from pathlib import Path

EPS = 1e-6


def parse_clock(s):
    h, m, rest = s.strip().split(':')
    return int(h) * 3600 + int(m) * 60 + float(rest)


def _is_picture_timed(text):
    return '\\pos(' in text or '\\a6' in text


def parse_cues(path, styles):
    """Dialogue cues in the given styles, minus picture-timed sign cues."""
    want = {s.strip().lower() for s in styles}
    out = []
    for line in Path(path).read_text(encoding='utf-8-sig', errors='replace').splitlines():
        if not line.startswith('Dialogue:'):
            continue
        f = line.split(':', 1)[1].split(',', 9)
        if len(f) != 10:
            continue
        style = f[3].strip()
        if style.lower() not in want:
            continue
        text = f[9].strip()
        if _is_picture_timed(text):
            continue
        out.append(dict(start=parse_clock(f[1]), end=parse_clock(f[2]),
                        style=style, text=text))
    out.sort(key=lambda c: c['start'])
    return out


def all_cue_end(path):
    end = 0.0
    for line in Path(path).read_text(encoding='utf-8-sig', errors='replace').splitlines():
        if line.startswith('Dialogue:'):
            f = line.split(':', 1)[1].split(',', 9)
            if len(f) == 10:
                end = max(end, parse_clock(f[2]))
    return end


def parse_chapters(path):
    """Read a FFMETADATA chapters file (start/end in ms, title)."""
    chapters = []
    cur = None
    for line in Path(path).read_text(encoding='utf-8', errors='replace').splitlines():
        s = line.strip()
        if s == '[CHAPTER]':
            if cur:
                chapters.append(cur)
            cur = {}
            continue
        if cur is None or '=' not in s:
            continue
        k, v = s.split('=', 1)
        k = k.strip().lower()
        if k == 'start':
            cur['start'] = int(v) / 1000.0
        elif k == 'end':
            cur['end'] = int(v) / 1000.0
        elif k == 'title':
            cur['title'] = v.strip()
    if cur:
        chapters.append(cur)
    return [c for c in chapters if 'start' in c and 'end' in c]


def vad_onsets(audio, threshold=0.5):
    """Speech segment starts from Silero VAD (seconds)."""
    import numpy as np
    from faster_whisper.vad import get_speech_timestamps, VadOptions
    r = subprocess.run(
        ['ffmpeg', '-v', 'error', '-nostdin', '-i', str(audio), '-map', '0:a:0',
         '-ac', '1', '-ar', '16000', '-f', 'f32le', '-'], capture_output=True)
    if r.returncode:
        raise RuntimeError(r.stderr.decode(errors='replace')[-500:])
    x = np.frombuffer(r.stdout, np.float32)
    segs = get_speech_timestamps(x, VadOptions(
        threshold=threshold, min_speech_duration_ms=200,
        min_silence_duration_ms=200, speech_pad_ms=0))
    return sorted(float(s['start']) / 16000.0 for s in segs)


def match_cues(cues, onsets, max_match=1.5, coarse=None):
    """Pair each cue start with its nearest onset; drop pairs over max_match.

    ``coarse`` (A, K) predicts where a cue lands in the target and is used only
    to look up its onset.  Rows keep the source start, so a fit on them is
    still source -> target.
    """
    A, K = coarse or (0.0, 1.0)
    rows = []
    for c in cues:
        at = A + K * c['start']
        k = bisect.bisect_left(onsets, at)
        cands = [j for j in (k - 1, k) if 0 <= j < len(onsets)]
        if not cands:
            continue
        j = min(cands, key=lambda j: abs(onsets[j] - at))
        if abs(onsets[j] - at) <= max_match:
            rows.append(dict(start=c['start'], end=c['end'], style=c['style'],
                             text=c['text'], onset=onsets[j]))
    return rows


def whisper_onsets(segments, gap=0.3, max_no_speech=0.6, exclude=()):
    """Utterance onsets from Whisper segments, skipping low-confidence segments."""
    import verify_subs
    kept = []
    for seg in segments:
        s = float(seg.get('start', 0.0))
        if any(lo <= s < hi for lo, hi in exclude):
            continue
        if float(seg.get('no_speech_prob') or 0.0) > max_no_speech:
            continue
        if not (seg.get('text') or '').strip():
            continue
        kept.append(seg)
    return verify_subs.utterance_onsets(kept, gap=gap)


def coarse_offset(cues, onsets, max_offset=120.0, step=0.1, tol=0.5, margin=0.15):
    """Constant shift that puts the most cue starts within tol of an onset.

    The nearest onset is the wrong one when the source is off by more than the
    usual gap between lines, so try every shift.  The range covers a target
    without the ~90 s opening.  Speech is dense enough that any shift matches
    some cues: return None unless the best one beats the typical (median) shift
    by ``margin`` of all cues.
    """
    n = int(round(max_offset / step))
    shifts = sorted((i * step for i in range(-n, n + 1)), key=abs)
    score = {d: len(match_cues(cues, onsets, tol, (d, 1.0))) for d in shifts}
    best = max(shifts, key=score.get)
    if score[best] - statistics.median(score.values()) < margin * len(cues):
        return None
    return best


def coarse_fit(cues, onsets, max_match=1.5):
    """Robust linear fit of cue starts to Whisper onsets, or None."""
    try:
        shift = coarse_offset(cues, onsets)
        if shift is None:
            return None
        rowsw = match_cues(cues, onsets, max_match, (shift, 1.0))
        if len(rowsw) < 10:
            return None
        return robust_linear(rowsw)
    except (ValueError, ZeroDivisionError):
        return None


def baseline_shift(rows, A, K, onsets, blocks=(), baseline=0.19, max_match=1.5):
    """Global shift so median (planned cue start - nearest Whisper onset) = baseline."""
    offs = []
    for r in rows:
        planned = A + K * r['start'] + offset_at(blocks, r['start'])
        k = bisect.bisect_left(onsets, planned)
        cands = [j for j in (k - 1, k) if 0 <= j < len(onsets)]
        if not cands:
            continue
        j = min(cands, key=lambda j: abs(onsets[j] - planned))
        if abs(onsets[j] - planned) <= max_match:
            offs.append(planned - onsets[j])
    if len(offs) < 10:
        return None, None, len(offs)
    med = statistics.median(offs)
    return baseline - med, med, len(offs)


def parse_ranges(items):
    out = []
    for it in items or []:
        lo, hi = it.split('-', 1)
        out.append((float(lo), float(hi)))
    return out


def robust_linear(rows, dx_min=30.0, reject=0.5, rounds=3):
    """Theil-Sen slope + median intercept with outlier rejection."""
    pts = [(r['start'], r['onset']) for r in rows]
    A = K = None
    for _ in range(rounds):
        slopes = []
        for i in range(len(pts)):
            xi, yi = pts[i]
            for j in range(i + 1, len(pts)):
                dx = pts[j][0] - xi
                if dx >= dx_min:
                    slopes.append((pts[j][1] - yi) / dx)
        if not slopes:
            raise ValueError('not enough cue spread to fit a slope')
        slopes.sort()
        K = slopes[len(slopes) // 2]
        A = statistics.median(y - K * x for x, y in pts)
        keep = [(x, y) for x, y in pts if abs(y - (A + K * x)) <= reject]
        if len(keep) == len(pts) or len(keep) < 10:
            break
        pts = keep
    return A, K


def rolling_medians(res, k):
    """Centered rolling median of the residual list (window k)."""
    out = []
    n = len(res)
    for i in range(n):
        lo = max(0, min(i - k // 2, n - k))
        hi = min(n, lo + k)
        out.append(statistics.median(res[lo:hi]))
    return out


def largest_gap_mid(rows, lo_t, hi_t):
    """Midpoint of the largest gap between consecutive cue starts in [lo, hi]."""
    xs = [r['start'] for r in rows if lo_t <= r['start'] <= hi_t]
    if len(xs) < 2:
        return lo_t
    gaps = [(xs[i + 1] - xs[i], xs[i], xs[i + 1]) for i in range(len(xs) - 1)]
    g, a, b = max(gaps)
    return (a + b) / 2.0


def detect_blocks(rows, A, K, chapters, chapter_thresh=0.15, block_thresh=0.15,
                  win=7, min_run=5, gap=30.0):
    """Propose extra constant offsets on top of the linear fit."""
    res = [r['onset'] - (A + K * r['start']) for r in rows]
    for r, v in zip(rows, res):
        r['res'] = v
    blocks = []

    for ch in chapters:
        sel = [r for r in rows if ch['start'] - EPS <= r['start'] < ch['end']]
        if len(sel) >= 3:
            med = statistics.median(r['res'] for r in sel)
            if abs(med) >= chapter_thresh:
                blocks.append(dict(lo=ch['start'], hi=ch['end'], d=med,
                                   label=ch.get('title', 'chapter')))

    def in_block(r):
        return any(b['lo'] - EPS <= r['start'] < b['hi'] for b in blocks)

    rest = [r for r in rows if not in_block(r)]
    if len(rest) >= win:
        meds = rolling_medians([r['res'] for r in rest], win)
        flagged = [abs(m) >= block_thresh for m in meds]
        i = 0
        while i < len(rest):
            if not flagged[i]:
                i += 1
                continue
            j = i
            while j + 1 < len(rest) and flagged[j + 1]:
                j += 1
            run = rest[i:j + 1]
            i = j + 1
            if len(run) < min_run:
                continue
            d = statistics.median(r['res'] for r in run)
            lo = largest_gap_mid(rest, run[0]['start'] - gap, run[0]['start'])
            hi = largest_gap_mid(rest, run[-1]['start'], run[-1]['start'] + gap)
            blocks.append(dict(lo=lo, hi=hi, d=d, label='window'))

    blocks.sort(key=lambda b: b['lo'])
    return blocks


def build_plan(A, K, source_end, blocks):
    pts = sorted({0.0, round(source_end, 4)} |
                 {round(b['lo'], 4) for b in blocks} |
                 {round(b['hi'], 4) for b in blocks})
    pts = [p for p in pts if 0.0 <= p <= source_end]
    speed = 1.0 / K
    segs = []
    for a, b in zip(pts, pts[1:]):
        if b - a <= EPS:
            continue
        mid = (a + b) / 2.0
        d = 0.0
        for blk in blocks:
            if blk['lo'] - EPS <= mid < blk['hi']:
                d = blk['d']
                break
        t0 = A + K * a + d
        segs.append(dict(kind='audio', target_start=round(t0, 4),
                         target_end=round(t0 + (b - a) * K, 4),
                         source_start=round(a, 4), speed=round(speed, 8)))
    return dict(note='proposed by fit_subs.py', segments=segs)


def trim_to_target(plan):
    """Drop the part of a plan that lands before target time 0.

    A source with an opening the target lacks maps it to negative times; without
    this its cues would all be written at 0:00 instead of being dropped.
    """
    segs = []
    for seg in plan['segments']:
        if seg['target_end'] <= 0:
            continue
        if seg['target_start'] < 0:
            seg = dict(seg, target_start=0.0, source_start=round(
                seg['source_start'] - seg['target_start'] * seg['speed'], 4))
        segs.append(seg)
    return dict(plan, segments=segs)


def offset_at(blocks, s):
    """Extra offset (seconds) the proposed blocks apply to a cue at s."""
    for b in blocks:
        if b['lo'] - EPS <= s < b['hi']:
            return b['d']
    return 0.0


def snippet(text, n=60):
    s = re.sub(r'\{[^}]*\}', '', text)
    s = s.split('\\N')[0].split('\\n')[0].strip()
    return s[:n]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--subs', required=True, help='original (source-timed) ASS/SSA')
    ap.add_argument('--audio', required=True, help='target-timeline audio (e.g. synced.flac)')
    ap.add_argument('--styles', default='def2', help='dialogue style name(s), comma list')
    ap.add_argument('--chapters', default=None, help='FFMETADATA chapters file')
    ap.add_argument('--out', required=True, help='write the proposed plan JSON here')
    ap.add_argument('--overrides-out', default=None,
                    help='write a DRAFT overrides JSON for cues still off')
    ap.add_argument('--vad-threshold', type=float, default=0.5)
    ap.add_argument('--max-match', type=float, default=1.5)
    ap.add_argument('--chapter-thresh', type=float, default=0.15)
    ap.add_argument('--block-thresh', type=float, default=0.15)
    ap.add_argument('--override-thresh', type=float, default=0.35)
    ap.add_argument('--win', type=int, default=7)
    ap.add_argument('--min-run', type=int, default=5)
    ap.add_argument('--whisper-cache', default=None,
                    help='Whisper transcript cache (work/epNNN/whisper.json); '
                         'enables the Whisper speech pre-pass and baseline shift')
    ap.add_argument('--whisper-model', default='large-v3')
    ap.add_argument('--whisper-device', default='cuda')
    ap.add_argument('--whisper-compute-type', default='float16')
    ap.add_argument('--whisper-gap', type=float, default=0.3)
    ap.add_argument('--whisper-max-no-speech', type=float, default=0.6)
    ap.add_argument('--baseline-ms', type=float, default=190.0,
                    help='target median cue start minus Whisper onset (default 190)')
    ap.add_argument('--exclude', action='append', default=[],
                    help='drop Whisper segments starting in START-END (repeatable, '
                         'e.g. music chapters)')
    a = ap.parse_args()

    styles = [s for s in a.styles.split(',') if s.strip()]
    cues = parse_cues(a.subs, styles)
    onsets = vad_onsets(a.audio, a.vad_threshold)

    wonsets = wfit = None
    if a.whisper_cache:
        import verify_subs
        cache, _digest = verify_subs.load_or_transcribe(
            a.audio, a.whisper_cache, a.whisper_model,
            device=a.whisper_device, compute_type=a.whisper_compute_type)
        wonsets = whisper_onsets(cache.get('segments', []), gap=a.whisper_gap,
                                 max_no_speech=a.whisper_max_no_speech,
                                 exclude=parse_ranges(a.exclude))
        wfit = coarse_fit(cues, wonsets, a.max_match)
        if wfit:
            print(f'whisper pre-pass: {len(wonsets)} onsets, '
                  f'coarse A={wfit[0]:.3f}s K={wfit[1]:.5f}')
        else:
            print(f'whisper pre-pass: {len(wonsets)} onsets, coarse fit unavailable')

    rows = match_cues(cues, onsets, a.max_match, wfit)
    if len(rows) < 10:
        raise SystemExit('too few matched cues to fit')
    A, K = robust_linear(rows)
    chapters = parse_chapters(a.chapters) if a.chapters else []
    blocks = detect_blocks(rows, A, K, chapters, a.chapter_thresh,
                           a.block_thresh, a.win, a.min_run)
    source_end = max(all_cue_end(a.subs), 0.0)
    plan = build_plan(A, K, source_end, blocks)

    if wonsets:
        shift, wmed, wn = baseline_shift(rows, A, K, wonsets, blocks,
                                         a.baseline_ms / 1000.0, a.max_match)
        if shift is not None:
            for seg in plan['segments']:
                seg['target_start'] = round(seg['target_start'] + shift, 4)
                seg['target_end'] = round(seg['target_end'] + shift, 4)
            A += shift
            plan['note'] = (
                'proposed by fit_subs.py; whisper pre-pass; '
                f'baseline shift {shift:+.3f}s '
                f'(median cue-whisper onset {wmed * 1000:+.0f} -> '
                f'{(wmed + shift) * 1000:+.0f} ms)')
            print(f'baseline shift: {shift:+.3f}s '
                  f'(median cue-whisper offset {wmed * 1000:+.0f} -> '
                  f'{(wmed + shift) * 1000:+.0f} ms, n={wn})')
        else:
            print(f'baseline shift skipped (only {wn} whisper-matched cues)')

    plan = trim_to_target(plan)
    for r in rows:
        planned = A + K * r['start'] + offset_at(blocks, r['start'])
        r['after'] = r['onset'] - planned

    print(f'cues {len(cues)} ({",".join(styles)}), matched {len(rows)}, '
          f'onsets {len(onsets)}')
    print(f'fit: A={A:.3f}s  K={K:.5f}  (speed {1.0 / K:.8f})')
    print('segments:')
    for s in plan['segments']:
        print(f"  source {s['source_start']:8.2f}  target_start {s['target_start']:9.3f}"
              f"  speed {s['speed']:.6f}")
    if blocks:
        print('proposed blocks:')
        for b in blocks:
            print(f"  [{b['lo']:8.2f}, {b['hi']:8.2f})  offset {b['d']:+.3f}s  ({b['label']})")
    before = [r['onset'] - r['start'] for r in rows]
    after = [r['after'] for r in rows]
    for label, vals in (('before', before), ('after', after)):
        av = sorted(abs(v) for v in vals)
        print(f'  {label}: median {statistics.median(vals) * 1000:+.0f} ms, '
              f'p90|.| {av[int(0.9 * (len(av) - 1))] * 1000:.0f} ms')
    if chapters:
        print('per chapter (after):')
        for ch in chapters:
            sel = [r['after'] for r in rows
                   if ch['start'] - EPS <= r['start'] < ch['end']]
            if sel:
                print(f"  {ch.get('title', '?'):10s} n={len(sel):3d} "
                      f"median {statistics.median(sel) * 1000:+.0f} ms")

    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps(plan, indent=2) + '\n')

    flagged = [r for r in rows if abs(r['after']) >= a.override_thresh]
    if a.overrides_out:
        ovs = []
        for r in flagged:
            planned = A + K * r['start'] + offset_at(blocks, r['start'])
            ovs.append(dict(style=r['style'], text=snippet(r['text']),
                            old_start=round(planned, 2), start=round(r['onset'], 2)))
        Path(a.overrides_out).parent.mkdir(parents=True, exist_ok=True)
        Path(a.overrides_out).write_text(json.dumps(
            {'note': 'DRAFT proposed by fit_subs.py: review before use',
             'overrides': ovs}, indent=2) + '\n')
        print(f'draft overrides: {len(ovs)} cues (|residual| >= {a.override_thresh}s)')
        for o in ovs:
            print(f"  start {o['start']:9.2f} (plan {o['old_start']:9.2f})  "
                  f"{o['text'][:50]}")


if __name__ == '__main__':
    main()
