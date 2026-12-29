#!/usr/bin/env python3
"""Generate sign (mactitle) timing overrides from the burned-in captions.

Signs are burnt into the video picture, so the audio sync plan cannot place
them: after retiming, a sign cue can be early or late by a second or two.
This script detects sign windows in the picture and matches the mactitle cues
to them, writing a JSON override file for ``retime_subs.py --overrides``.

    uv run python sign_overrides.py \\
        VIDEO.mkv ASS --out local/ep001_signs_sub2_overrides.draft.json \\
        --cache work/ep001/signs_detect.json

VIDEO must be on the same timeline as the ASS (the muxed multi.mkv, or the
target mkv; their start_time differs by ~33 ms).  The first run detects sign
events and caches them in --cache; later tracks reuse the same cache.

The ASS must be the post-plan, pre-override file (its `old_start` values are
what retime_subs.apply_overrides matches on).  Detection needs numpy and
scipy.ndimage (the project Python); cue parsing and matching are pure Python.
"""
import argparse
import json
import re
import sys
from pathlib import Path

from retime_subs import ass_time, parse_clock

STYLE = 'mactitle'
BAND_FRAC = 0.60          # look for captions in the bottom 40% of the frame
SAMPLE_FPS = 10           # detection sampling rate
MIN_DUR = 0.6             # a caption pixel must live this long (seconds)
MIN_PIX = 300             # cluster must be at least this big (low-res pixels)
MAX_BB_HEIGHT = 0.32      # caption block height limit, fraction of frame height
MAX_SHIFT = 4.0           # cue->event start shift limit (seconds)
EDGE_TOL = 0.35           # event this close to a window edge = cut by the window
# caption_centre, in pixels of the 720x540 detector picture
TEXT_DENSITY = (0.10, 0.08, 0.06)   # share of lit mask pixels around a text pixel
WORD_GAP = 26             # columns joined into one piece of a text row
ROW_GAP = 75              # pieces of one row this close belong together
ROW_HEIGHT = (14, 60)     # height of a text row
LINE_GAP = 34             # largest gap between the two rows of a caption
ROWS_AGREE = 6            # the centres of the two rows must be this close


# ---------------------------------------------------------------- pure Python

def parse_ass_cues(text, style=STYLE):
    """Return mactitle cues from ASS text as dicts with start/end/raw/text."""
    cues = []
    section = ''
    fields = None
    for line in text.splitlines():
        st = line.strip()
        if st.startswith('['):
            section = st.lower()
            fields = None
            continue
        if section == '[events]' and st.lower().startswith('format:'):
            fields = [x.strip().lower() for x in st.split(':', 1)[1].split(',')]
            continue
        if section == '[events]' and fields and st.lower().startswith('dialogue:'):
            parts = line.split(':', 1)[1].split(',', len(fields) - 1)
            if len(parts) != len(fields):
                continue
            d = dict(zip(fields, parts))
            if d['style'].strip() != style:
                continue
            raw = d['text']
            clean = re.sub(r'\{[^}]*\}', '', raw).replace('\\N', ' / ').strip()
            # substring that is literally in raw (tags before the text stripped)
            match_text = re.sub(r'^(?:\{[^}]*\})+', '', raw).strip() or raw.strip()
            cues.append(dict(start=parse_clock(d['start']), end=parse_clock(d['end']),
                             style=style, raw=raw, text=clean, match_text=match_text))
    cues.sort(key=lambda c: c['start'])
    return cues


def merge_intervals(intervals, gap=0.0):
    out = []
    for a, b in sorted((float(x[0]), float(x[1])) for x in intervals):
        if out and a <= out[-1][1] + gap:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return [tuple(x) for x in out]


def cue_windows(cues, before=4.0, after=4.0):
    """Merged detection windows around the cues."""
    return merge_intervals([(max(0.0, c['start'] - before), c['end'] + after)
                            for c in cues])


def mark_window_edges(events, windows, tol=EDGE_TOL):
    """Flag events that touch the edge of the window they were detected in.

    Such a caption was already visible when the scan started, or still visible
    when it stopped, so that time is the scan limit and not a measurement.
    ``tol`` covers the ~0.25 s that find_events trims at a window edge.  A
    window that opens at 0 has nothing before it, so its start is real.
    Caches written before this flag existed are marked from their windows.
    """
    for e in events:
        for t0, t1 in windows:
            if e['start'] < t0 - 0.05 or e['end'] > t1 + 0.05:
                continue
            if (t0 > 0 and e['start'] <= t0 + tol) or e['end'] >= t1 - tol:
                e['window_edge'] = True
    return events


def match_cues(cues, events, max_shift=MAX_SHIFT, skip_cue=2.5, skip_event=3.0,
               w_start=1.0, w_end=0.35, w_dur=1.0, w_n=0.6):
    """Order-preserving DP: map each cue to at most one event.

    Cost = start shift + weaker end shift + duration mismatch, minus a
    log-size reward for the caption cluster (noisy small clusters lose to
    the main caption cluster).

    Returns (matches, cost) where matches is {cue_index: event_index}.
    """
    import math
    n, m = len(cues), len(events)
    INF = 1e12
    match_cost = [[None] * m for _ in range(n)]
    for i, c in enumerate(cues):
        cdur = c['end'] - c['start']
        for j, e in enumerate(events):
            ds = e['start'] - c['start']
            de = e['end'] - c['end']
            if abs(ds) <= max_shift and abs(de) <= max_shift:
                ddur = abs((e['end'] - e['start']) - cdur)
                cst = (w_start * abs(ds) + w_end * abs(de) + w_dur * ddur
                       - w_n * math.log(max(1, e.get('n', 1))))
                match_cost[i][j] = cst
    dp = [[INF] * (m + 1) for _ in range(n + 1)]
    how = [[None] * (m + 1) for _ in range(n + 1)]
    dp[0][0] = 0.0
    for i in range(n + 1):
        for j in range(m + 1):
            if i == 0 and j == 0:
                continue
            best, prev = INF, None
            if i > 0 and dp[i - 1][j] + skip_cue < best:
                best, prev = dp[i - 1][j] + skip_cue, ('skip_cue', i - 1, j)
            if j > 0 and dp[i][j - 1] + skip_event < best:
                best, prev = dp[i][j - 1] + skip_event, ('skip_event', i, j - 1)
            if i > 0 and j > 0 and match_cost[i - 1][j - 1] is not None:
                v = dp[i - 1][j - 1] + match_cost[i - 1][j - 1]
                if v < best:
                    best, prev = v, ('match', i - 1, j - 1)
            dp[i][j] = best
            how[i][j] = prev
    matches = {}
    i, j = n, m
    while i > 0 or j > 0:
        action, pi, pj = how[i][j]
        if action == 'match':
            matches[pi] = pj
        i, j = pi, pj
    return matches, dp[n][m]


def cue_status(cues, events, matches, max_shift=MAX_SHIFT):
    """Per-cue verdict: dict(cue, event, start, end, delta_start, delta_end,
    status, reason).  status is 'accept' or 'review'."""
    out = []
    used = {}
    for j in matches.values():
        used[j] = used.get(j, 0) + 1
    for i, c in enumerate(cues):
        j = matches.get(i)
        if j is None:
            out.append(dict(cue=i, event=None, text=c['text'], cur_start=c['start'],
                            cur_end=c['end'], start=None, end=None,
                            delta_start=None, delta_end=None,
                            status='review', reason='no caption event'))
            continue
        e = events[j]
        shared = sum(1 for k, v in matches.items()
                     if v == j and not (cues[k]['end'] <= c['start'] or cues[k]['start'] >= c['end']))
        rec = dict(cue=i, event=j, text=c['text'], cur_start=c['start'],
                   cur_end=c['end'], start=e['start'], end=e['end'],
                   delta_start=e['start'] - c['start'],
                   delta_end=e['end'] - c['end'], status='accept', reason='')
        reasons = []
        if shared > 1 or used[j] > 1:
            reasons.append('shared event')
        if abs(rec['delta_start']) > max_shift or abs(rec['delta_end']) > max_shift:
            reasons.append('shift out of range')
        if e.get('fade'):
            reasons.append('fade')
        if e.get('window_edge'):
            reasons.append('window edge')
        if e.get('confidence', 1.0) < 0.5:
            reasons.append('weak')
        if reasons:
            rec['status'] = 'review'
            rec['reason'] = '; '.join(reasons)
        out.append(rec)
    return out


POS_XY_TAG = re.compile(r'\\pos\(\s*[-\d.]+\s*,\s*([-\d.]+)\s*\)')


def _cue_y(cue, style_y=None):
    """Current y anchor of a cue: its own \\pos, else the style's anchor."""
    m = POS_XY_TAG.search(cue.get('raw', ''))
    if m:
        return float(m.group(1))
    if style_y:
        return style_y.get(cue['style'])
    return None


def style_anchor_y(text):
    """Bottom-centre anchor y for each style that has no \\pos (alignment 1-3).

    Only the bottom-centre alignment (2) is meaningful here.  Returns
    {style: PlayResY - MarginV}."""
    out = {}
    res_y = None
    fields = None
    for line in text.splitlines():
        low = line.strip().lower()
        if low.startswith('playresy:'):
            try:
                res_y = float(line.split(':', 1)[1])
            except ValueError:
                pass
        elif low.startswith('format:') and 'alignment' in low:
            fields = [x.strip().lower() for x in line.split(':', 1)[1].split(',')]
        elif low.startswith('style:') and fields:
            parts = line.split(':', 1)[1].split(',')
            if len(parts) < len(fields):
                continue
            d = dict(zip(fields, [p.strip() for p in parts]))
            try:
                align = int(d.get('alignment', 2))
                mv = float(d.get('marginv', 0))
            except ValueError:
                continue
            if align == 2 and res_y is not None:
                out[d.get('name', '').lower()] = res_y - mv
    return out


def build_overrides(cues, verdicts, min_shift=0.05, events=None, playres_x=1440.0,
                    deadband=4.0, style_y=None):
    """Build override entries from accepted verdicts.

    When ``events`` is given, a pos override centres the cue on the matched
    event's Japanese text (centre-to-centre rule 2026-12-27): ``cx`` of the
    event, in the 720-wide detector scale.  An event without a measured ``cx``
    gives no pos.  y is the cue's current anchor.
    """
    ov = []
    for v in verdicts:
        if v['status'] != 'accept' or v.get('start') is None:
            continue
        c = cues[v['cue']]
        rec = None
        if max(abs(v['delta_start']), abs(v['delta_end'])) > min_shift:
            rec = dict(style=c['style'], text=c['match_text'],
                       old_start=round(c['start'], 2),
                       start=round(v['start'], 2), end=round(v['end'], 2))
        cx = events[v['event']].get('cx') if events is not None else None
        if cx is not None:
            x = cx * (playres_x / 720.0)
            y = _cue_y(c, style_y)
            if y is not None and abs(x - playres_x / 2.0) > deadband:
                if rec is None:
                    rec = dict(style=c['style'], text=c['match_text'],
                               old_start=round(c['start'], 2))
                rec['pos'] = [round(x, 1), y]
        if rec:
            ov.append(rec)
    return ov


def fmt_time(t):
    cs = int(round(t * 100))
    h, cs = divmod(cs, 360000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f'{h}:{m:02d}:{s:02d}.{cs:02d}'


# ----------------------------------------------------------------- detection

def _decode(video, t0, t1, width=720, height=540, fps=SAMPLE_FPS):
    """Decode [t0, t1] at low res, returning (frames, times) with real PTS."""
    import subprocess
    import tempfile
    import numpy as np
    W, H = width, height
    vf = f'fps={fps},scale={W}:{H},format=gray,showinfo'
    err = tempfile.NamedTemporaryFile('w+', suffix='.log', delete=False)
    cmd = ['ffmpeg', '-v', 'info', '-copyts', '-ss', f'{t0:.3f}',
           '-t', f'{t1 - t0:.3f}', '-i', video, '-vf', vf,
           '-f', 'rawvideo', '-pix_fmt', 'gray', '-']
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=err)
    frames = []
    n = W * H
    while True:
        b = p.stdout.read(n)
        if len(b) < n:
            break
        frames.append(np.frombuffer(b, dtype=np.uint8).reshape(H, W))
    p.wait()
    err.seek(0)
    txt = err.read()
    times = [float(m.group(1)) for m in re.finditer(r'pts_time:([0-9.]+)', txt)]
    if len(times) != len(frames):
        # showinfo line count mismatch: fall back to a regular grid
        times = times[:len(frames)] + [t0 + i / fps
                                       for i in range(len(times), len(frames))]
    if not frames:
        return np.zeros((0, H, W), np.uint8), np.zeros(0)
    return np.stack(frames), np.array(times)


def mask_frames(frames, band_frac=BAND_FRAC):
    """Per-frame text mask: white top-hat over a dark outline, bottom band."""
    import numpy as np
    from scipy import ndimage as ndi
    T, H, W = frames.shape
    out = np.zeros((T, H, W), bool)
    y0 = int(round(H * band_frac))
    for t, f in enumerate(frames):
        th = ndi.white_tophat(f, size=9)
        dark = ndi.binary_dilation(f <= 70, iterations=1)
        out[t] = (th > 40) & dark
        out[t, :y0, :] = False
    return out


def find_events(masks, times, fps=SAMPLE_FPS, min_dur=MIN_DUR,
                min_pix=MIN_PIX, band_frac=BAND_FRAC):
    """Cluster per-pixel caption lifetimes into sign events.

    Returns list of dicts: start, end, n, y0, y1, x0, x1, fade, confidence.
    """
    import numpy as np
    from scipy import ndimage as ndi
    T, H, W = masks.shape
    y0band = int(round(H * band_frac))
    m = masks.copy()
    m[:, :y0band, :] = False
    if not m.any():
        return []
    # bridge short drop-outs along time (up to 2 samples)
    mc = ndi.binary_closing(m, structure=np.ones((5, 1, 1), bool))

    start = np.full((H, W), -1, np.int32)
    births, deaths, pixels = [], [], []
    for t in range(T):
        cur = mc[t]
        new = cur & (start < 0)
        start[new] = t
        ended = (~cur) & (start >= 0)
        ey, ex = np.nonzero(ended)
        if len(ey):
            births.append(start[ey, ex])
            deaths.append(np.full(len(ey), t - 1, np.int32))
            pixels.append(ey * W + ex)
            start[ey, ex] = -1
    ey, ex = np.nonzero(start >= 0)
    if len(ey):
        births.append(start[ey, ex])
        deaths.append(np.full(len(ey), T - 1, np.int32))
        pixels.append(ey * W + ex)
    if not births:
        return []
    births = np.concatenate(births)
    deaths = np.concatenate(deaths)
    pixels = np.concatenate(pixels)
    keep = (deaths - births) / fps >= min_dur
    births, deaths, pixels = births[keep], deaths[keep], pixels[keep]
    if len(births) == 0:
        return []

    bb, dd = births // 2, deaths // 2
    nb = T // 2 + 2
    hist = np.zeros((nb, nb), np.int64)
    np.add.at(hist, (bb, dd), 1)
    peak_mask = hist >= ndi.maximum_filter(hist, size=3)
    peaks = np.argwhere(peak_mask & (hist >= max(50, min_pix // 4)))
    events = []
    for b, dn in peaks:
        sel = (np.abs(bb - b) <= 1) & (np.abs(dd - dn) <= 1)
        pix = pixels[sel]
        if len(pix) < min_pix:
            continue
        ys, xs = np.divmod(pix, W)
        y_lo, y_hi = np.percentile(ys, [5, 95])
        x_lo, x_hi = np.percentile(xs, [5, 95])
        bh = y_hi - y_lo + 1
        bw = x_hi - x_lo + 1
        if bh > H * MAX_BB_HEIGHT or bw < W * 0.02 or bw < bh * 0.8:
            continue
        bi = int(np.percentile(births[sel], 10))
        di = int(np.percentile(deaths[sel], 90))
        # presence curve of this template across the window
        prof = m[:, (pix // W), (pix % W)].mean(axis=1)
        plateau = float(np.median(prof[bi:di + 1])) if di >= bi else float(prof.mean())
        thr = plateau * 0.5
        if prof[bi] < thr and bi > 0:
            pass
        # sharp edge = transition from <20% to >80% of plateau in <= 3 samples
        def edge_width(idx, step):
            a = idx
            while 0 <= a < T and prof[a] > 0.2 * plateau:
                a -= step
                if (idx - a) > 10:
                    break
            b2 = idx
            while 0 <= b2 < T and prof[b2] < 0.8 * plateau:
                b2 += step
                if abs(b2 - idx) > 10:
                    break
            return abs(b2 - a)
        fade = (edge_width(bi, +1) > 3) or (edge_width(di, -1) > 3)
        onset = (times[bi - 1] + times[bi]) / 2 if bi > 0 else times[0]
        offset = (times[di] + times[min(di + 1, T - 1)]) / 2 if di < T - 1 else times[-1]
        events.append(dict(start=round(float(onset), 3),
                           end=round(float(offset), 3),
                           n=int(len(pix)),
                           y0=int(y_lo), y1=int(y_hi),
                           x0=int(x_lo), x1=int(x_hi),
                           fade=bool(fade),
                           confidence=1.0 if not fade else 0.4))
    # dedupe: keep the bigger cluster when two events nearly coincide
    events.sort(key=lambda e: (e['start'], -e['n']))
    out = []
    for e in events:
        if out and abs(e['start'] - out[-1]['start']) < 0.5 and \
                abs(e['end'] - out[-1]['end']) < 0.5:
            if e['n'] > out[-1]['n']:
                out[-1] = e
            continue
        out.append(e)
    # absorb a small cluster that sits inside a bigger one (same caption,
    # e.g. the second-language line fragment nested in the main event)
    out.sort(key=lambda e: -e['n'])
    keep = []
    for e in out:
        if any(k['start'] <= e['start'] + 0.05 and e['end'] <= k['end'] + 0.05
               and k['n'] >= 2 * e['n'] for k in keep):
            continue
        keep.append(e)
    # any event that is contained in a kept bigger event is dropped as well
    final = [e for e in keep
             if not any(k is not e and k['start'] <= e['start'] + 0.05
                        and e['end'] <= k['end'] + 0.05 and k['n'] > e['n']
                        for k in keep)]
    final.sort(key=lambda e: e['start'])
    return final


def _runs(flags, gap=0):
    """(first, last) of each run of true values; gaps up to ``gap`` are joined."""
    import numpy as np
    i = np.flatnonzero(flags)
    if not len(i):
        return []
    return [(int(q[0]), int(q[-1]))
            for q in np.split(i, np.flatnonzero(np.diff(i) > gap + 1) + 1)]


def _text_rows(mask, density):
    """Text rows [x0, x1, y0, y1, n] in a mask: dense pixels, split by row profile.

    Glyph outlines are dense.  Stars and the outlines of the picture are not.
    """
    import numpy as np
    from scipy import ndimage as ndi
    text = mask & (ndi.uniform_filter(mask.astype(np.float32), (9, 31)) > density)
    lab, _ = ndi.label(ndi.binary_dilation(text, np.ones((1, WORD_GAP + 1), bool)))
    pieces = []
    for i, sl in enumerate(ndi.find_objects(lab), 1):
        part = text[sl] & (lab[sl] == i)
        if part.sum() < 150:
            continue
        rows = ndi.uniform_filter1d(part.sum(1).astype(float), 3)
        for a, b in _runs(rows >= 0.3 * np.percentile(rows, 90)):
            if not ROW_HEIGHT[0] <= b - a + 1 <= ROW_HEIGHT[1]:
                continue
            cols = part[a:b + 1].sum(0)
            near = ndi.uniform_filter1d(cols.astype(float), 15, mode='constant')
            lit = (near >= 0.25 * np.percentile(near[near > 0], 80)) & (cols > 0)
            for u, v in _runs(lit, WORD_GAP):
                n = int(cols[u:v + 1].sum())
                if n >= 100 and v - u > b - a:
                    pieces.append([sl[1].start + u, sl[1].start + v,
                                   sl[0].start + a, sl[0].start + b, n])
    # join the words of one row, the biggest piece first
    lines = []
    for q in sorted(pieces, key=lambda q: -q[4]):
        for line in lines:
            r = line[0]
            if (min(q[3], r[3]) - max(q[2], r[2]) + 1
                    >= 0.6 * min(q[3] - q[2] + 1, r[3] - r[2] + 1)):
                line.append(q)
                break
        else:
            lines.append([q])
    out = []
    for line in lines:
        line.sort()
        cur = line[0]
        for q in line[1:]:
            if q[0] - cur[1] <= ROW_GAP:
                cur = [cur[0], max(cur[1], q[1]), min(cur[2], q[2]), max(cur[3], q[3]),
                       cur[4] + q[4]]
            else:
                out.append(cur)
                cur = q
        out.append(cur)
    return out


def caption_centre(masks, times, event):
    """x centre of the caption's Japanese row in detector pixels, or None.

    Only pixels that are lit during the event and dark just before and after it
    count.  A caption has two rows, Japanese over Latin, with one centre.  When
    no two rows agree, the centre is not known: that needs a look at the frame.
    """
    import numpy as np
    times = np.asarray(times)

    def lit(t0, t1):
        sel = (times > t0) & (times < t1)
        return masks[sel].mean(axis=0) if sel.any() else np.zeros(masks.shape[1:])

    s, e = event['start'], event['end']
    mask = (lit(s, e) > 0.6) & (lit(s - 0.9, s - 0.1) < 0.4) & (lit(e + 0.1, e + 0.9) < 0.4)
    best = None
    for density in TEXT_DENSITY:
        rows = _text_rows(mask, density)
        for a in rows:
            for b in rows:
                if (0 <= b[2] - a[3] <= LINE_GAP
                        and abs((a[0] + a[1]) - (b[0] + b[1])) / 2.0 <= ROWS_AGREE
                        and (best is None or a[4] + b[4] > best[0])):
                    best = (a[4] + b[4], (a[0] + a[1]) / 2.0)
    return None if best is None else float(best[1])


def detect_all(video, windows, cache_path=None, verbose=True):
    """Detect events for every merged window; optional JSON cache."""
    events = []
    for k, (t0, t1) in enumerate(windows):
        frames, times = _decode(video, t0, t1)
        masks = mask_frames(frames)
        evs = mark_window_edges(find_events(masks, times), [(t0, t1)])
        for e in evs:
            e['cx'] = caption_centre(masks, times, e)
        if verbose:
            print(f'window {t0:.1f}-{t1:.1f}: {len(evs)} events', flush=True)
        events.extend(evs)
    events.sort(key=lambda e: e['start'])
    if cache_path:
        Path(cache_path).parent.mkdir(parents=True, exist_ok=True)
        json.dump(dict(windows=windows, events=events),
                  open(cache_path, 'w'), indent=1)
    return events


# ---------------------------------------------------------------------- main

def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('video', help='mkv on the subtitle timeline (multi.mkv)')
    ap.add_argument('ass', help='post-plan, pre-override synced .ass')
    ap.add_argument('--out', required=True, help='write overrides JSON here')
    ap.add_argument('--cache', help='event cache JSON (shared by both tracks)')
    ap.add_argument('--style', default=STYLE)
    ap.add_argument('--report', help='write the per-cue verdict JSON here')
    ap.add_argument('--apply-check', action='store_true',
                    help='validate output with retime_subs.apply_overrides')
    ap.add_argument('--min-shift', type=float, default=0.08,
                    help='only write an override for cues moving more than this')
    a = ap.parse_args()

    text = Path(a.ass).read_text(encoding='utf-8-sig', errors='replace')
    cues = parse_ass_cues(text, a.style)
    if not cues:
        sys.exit(f'no cues with style {a.style!r} in {a.ass}')
    windows = cue_windows(cues)

    events = None
    if a.cache and Path(a.cache).exists():
        data = json.load(open(a.cache))
        cached = data.get('events', [])
        cw = data.get('windows', [])
        if any('cx' not in e for e in cached):
            print('cache has no caption centres (older version); detecting again')
            cached, cw = [], []
        mark_window_edges(cached, cw)
        missing = [w for w in windows
                   if not any(w[0] >= x[0] - 0.05 and w[1] <= x[1] + 0.05 for x in cw)]
        if missing:
            print(f'cache misses {len(missing)} window(s); detecting them')
            events = cached + detect_all(a.video, merge_intervals(missing))
            if a.cache:
                json.dump(dict(windows=merge_intervals(cw + missing), events=events),
                          open(a.cache, 'w'), indent=1)
        else:
            events = cached
    else:
        events = detect_all(a.video, windows, a.cache)

    matches, total = match_cues(cues, events)
    verdicts = cue_status(cues, events, matches)
    pm = re.search(r'^PlayResX:\s*(\d+)', text, re.M | re.I)
    playres_x = float(pm.group(1)) if pm else 1440.0
    ov = build_overrides(cues, verdicts, a.min_shift, events=events,
                         playres_x=playres_x, style_y=style_anchor_y(text))

    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps(ov, ensure_ascii=False, indent=1) + '\n')
    if a.report:
        Path(a.report).write_text(json.dumps(verdicts, ensure_ascii=False, indent=1) + '\n')
    if a.apply_check:
        import retime_subs as rs
        rs.apply_overrides(text, ov)

    print(f'{len(cues)} {a.style} cues, {len(events)} events, '
          f'{len(ov)} accepted overrides -> {a.out}')
    for v in verdicts:
        cur = f"{fmt_time(v['cur_start'])}-{fmt_time(v['cur_end'])}"
        if v['start'] is None:
            print(f"  review  #{v['cue']:2} {cur}  {v['text'][:40]}  [{v['reason']}]")
        else:
            print(f"  {v['status']:7} #{v['cue']:2} {cur} -> "
                  f"{fmt_time(v['start'])}-{fmt_time(v['end'])} "
                  f"({v['delta_start']:+.2f}s)  {v['text'][:40]}"
                  + (f"  [{v['reason']}]" if v['reason'] else '')
                  + ('  [x not measured: look at the frame]'
                     if events[v['event']].get('cx') is None else ''))


if __name__ == '__main__':
    main()
