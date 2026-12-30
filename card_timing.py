#!/usr/bin/env python3
"""Measure burned-in card subtitle timing (preview / ED / next-episode / title).

One scanner for every agent and every episode: same masks, same threshold,
same edge convention.  Proposals only - it reads the video and the ASS files,
writes a JSON and optional contact sheets, and never touches override JSONs,
ASS files or muxes.

    uv run python card_timing.py --manifest local/ep007.tsv \
        [--out local/ep007_card_proposals.json] [--sheets local] [--work work] \
        [--kinds title,ed,preview,next] [--win 3.0] [--thr 175] [--min-t 1180]

Method (per burned card, native frame rate, absolute PTS via -copyts):
  ref      frame in the cue window (2 fps sampling) with the largest area of
           text blocks (title_align.text_blocks, thr)
  mask     temporal median of frames t_ref +-0.25 s -> text blocks (height
           8..160, width >= 25, area <= 90000) -> luma >= thr pixels inside the
           blocks, dilated 2 px;  ring = dilate(mask, 9) - mask
  score    mean(luma[mask]) - mean(luma[ring]) decoded cropped at native rate
  contrast median score around t_ref minus the 5th percentile of the window
  visible  q = (score - base) / contrast >= max(0.10, 4 * noise / contrast)
           with noise = 1.4826 * MAD of the absent frames (q < 0.5)
  onset    midpoint of the last absent and first visible frame
  offset   midpoint of the last visible and first absent frame
  t50      first frame at >= 50 % of the plateau (information only)

Confidence: high = clean edge, no flags (a card that runs to EOF gets the
eof_bounded flag and keeps its confidence); medium = fade (onset->t50 > 0.15 s);
low = window_edge (card runs past the scan window), span_mismatch (cue
window much longer/shorter than the measured card) or overlapping_card (another
kind of card shares the screen); none = low_contrast, no_ref,
no_mask.  sub2-only staff credit overlays anchored at the top of the frame
(smallfont, pos y < 10 % of PlayResY) are kind 'credit' and are not measured:
they are not burned into the picture.  Zero-pad the manifest name
(local/ep%03d.tsv) - local/ep00$n.tsv crashes at ep10.

Cards are clustered per track (cues within 0.3 s: multi-line credits) and the
clusters of both tracks merged when their cue windows overlap by >= 50 % of the
shorter, so one burned card is measured once and both tracks get the same
numbers.  Track labels are sub1 (manifest `subs`) and sub2 (manifest `subs2`).
"""
import argparse
import csv
import json
import math
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np
from scipy.ndimage import binary_dilation

import title_align as ta
from retime_subs import is_title_card
import contact_sheet as cs

THR = 175
DIL = 2
RING = 9
VIS_MIN = 0.10
NOISE_K = 4.0
FADE_RISE = 0.15
MIN_CONTRAST = 6.0
KINDS = ('title', 'ed', 'preview', 'next')

MANIFEST_COLS = ['ep', 'target', 'src1', 'src2', 'out', 'subs', 'subs_ref',
                 'sync_args', 'chapters_from', 'subs2', 'subs2_title',
                 'audio_order', 'audio_titles', 'cover_from', 'font_dirs',
                 'subs_title', 'subs_plan', 'subs_overrides', 'subs2_overrides',
                 'subs_lift']


def read_manifest(path):
    """One-episode manifest row as a dict (header optional, ep001.tsv has one)."""
    lines = [l for l in Path(path).read_text(encoding='utf-8').splitlines() if l.strip()]
    first = lines[0].split('\t')
    if first[0].strip().lower() == 'ep':
        keys = first
        vals = lines[1].split('\t')
    else:
        keys = MANIFEST_COLS
        vals = first
    return dict(zip(keys, vals))


def track_label(path, fallback):
    """sub1 / sub2 from the override file name (ep006_sub1_overrides.json)."""
    name = Path(path).name
    for cand in ('sub1', 'sub2'):
        if cand in name:
            return cand
    return fallback


def kind_of(c, res_y):
    st = c['style'].lower()
    nm = c['name'] or ''
    tx = c['text'].lower()
    mp = ta.POS_XY.search(c['raw'])
    if st == 'def2' and 'TITLE' in nm:
        return 'next'
    if st == 'karaoke translation op' or is_title_card(c['style'], c['raw']):
        return 'title'
    if st == 'mactitle' and mp and float(mp.group(2)) < res_y / 2.0:
        return 'title'
    if 'preview of the next episode' in tx:
        return 'preview'
    if st == 'smallfont' and re.search(r'\bepisode \d+\s*$', tx):   # series title + number
        return 'next'
    if st == 'smallfont' and mp and float(mp.group(2)) < res_y * 0.10:
        # sub2-only staff credit overlay ("Translation: ..."), top of the frame,
        # never burned into the picture -> not a card to measure
        return 'credit'
    if st == 'smallfont':
        return 'ed'
    return None


def load_ass(path):
    text = Path(path).read_text(encoding='utf-8-sig', errors='replace')
    m = re.search(r'^PlayResY:\s*(\d+)', text, re.M | re.I)
    res_y = float(m.group(1)) if m else 1080.0
    return ta.parse_cues(text), res_y


def tail_groups(cues, res_y, want, min_t):
    """Classified cue groups (one burned card each), merged when they overlap.

    Only cues of the same kind merge: a title card and a "to be continued"
    line can share the screen and are different cards.
    """
    sel = []
    for c in cues:
        if c['start'] < min_t:
            continue
        k = kind_of(c, res_y)
        if k and k in want:
            sel.append((k, c))
    sel.sort(key=lambda kc: kc[1]['start'])
    out = []
    for k, c in sel:
        last = next((g for g in reversed(out) if g['kind'] == k), None)
        if last and c['start'] <= last['end'] - 0.5:
            last['cues'].append(c)
            last['end'] = max(last['end'], c['end'])
        else:
            out.append({'kind': k, 'start': c['start'], 'end': c['end'],
                        'cues': [c]})
    return out


def build_cards(tracks, want, min_t):
    """Cluster groups across tracks: one card = 1+ groups of either track.

    Two groups are the same burned card when they have the same kind and their
    windows overlap by at least half of the shorter one.
    """
    cards = []
    for label, cues, res_y in tracks:
        for g in tail_groups(cues, res_y, want, min_t):
            d = g['end'] - g['start']
            hit = None
            for card in cards:
                if card['kind'] != g['kind']:
                    continue
                ov = min(card['end'], g['end']) - max(card['start'], g['start'])
                other = card['end'] - card['start']
                if ov >= 0.5 * max(1e-6, min(d, other)):
                    hit = card
                    break
            if hit is None:
                cards.append({'kind': g['kind'], 'start': g['start'],
                              'end': g['end'], 'members': [(label, g)]})
            else:
                hit['members'].append((label, g))
                hit['start'] = min(hit['start'], g['start'])
                hit['end'] = max(hit['end'], g['end'])
    cards.sort(key=lambda c: (c['start'], c['kind']))
    return cards


def flag_overlap(meas, card, cards):
    """Mark a measurement low when another kind of card shares its window.

    The text mask covers the whole frame, so it cannot tell which of the two
    texts appeared or left first.  Such a row always needs a person's check.
    """
    for other in cards:
        if other['kind'] == card['kind']:
            continue
        if min(card['end'], other['end']) - max(card['start'], other['start']) >= 0.5:
            meas['flags'] = meas['flags'] + ['overlapping_card']
            if meas['confidence'] != 'none':
                meas['confidence'] = 'low'
            break
    return meas


# ---------------------------------------------------------------- video ---

def duration(video):
    r = subprocess.run(['ffprobe', '-v', 'error', '-show_entries',
                        'format=duration', '-of', 'csv=p=0', str(video)],
                       capture_output=True, text=True)
    return float(r.stdout.strip())


def _run_pipe(cmd, w, h, on_frame):
    """Run an ffmpeg rawvideo decode; on_frame(i, frame); return pts list."""
    errf = tempfile.NamedTemporaryFile(prefix='card_timing_', suffix='.log',
                                       delete=False)
    errf.close()
    n = w * h
    i = 0
    try:
        with open(errf.name, 'wb') as ef:
            p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=ef)
            while True:
                b = p.stdout.read(n)
                if len(b) < n:
                    break
                fr = np.frombuffer(b, dtype=np.uint8).reshape(h, w)
                on_frame(i, fr)
                i += 1
            p.wait()
        txt = Path(errf.name).read_bytes()
        return [float(x) for x in re.findall(rb'pts_time:([0-9.]+)', txt)]
    finally:
        Path(errf.name).unlink(missing_ok=True)


def _cmd(video, t0, t1, w, h, crop=None, fps=None):
    parts = []
    if crop:
        x, y, cw, ch = crop
        parts.append(f'crop={cw}:{ch}:{x}:{y}')
    if fps:
        parts.append(f'fps={fps}')
    parts.append('showinfo')
    return ['ffmpeg', '-nostdin', '-v', 'info', '-ss', f'{t0:.3f}',
            '-t', f'{max(0.0, t1 - t0):.3f}', '-copyts', '-i', str(video),
            '-an', '-vf', ','.join(parts), '-fps_mode', 'passthrough',
            '-f', 'rawvideo', '-pix_fmt', 'gray', '-']


def block_ok(b):
    bh = b[3] - b[2] + 1
    bw = b[1] - b[0] + 1
    return 8 <= bh <= 160 and bw >= 25 and bw * bh <= 90000


def pick_ref(video, size, t0, t1, thr=THR):
    """Time in [t0, t1] whose text-block area is largest (2 fps sampling)."""
    w, h = size
    t1 = max(t1, t0 + 0.5)
    areas = []

    def on_frame(i, fr):
        bl = [b for b in ta.text_blocks(fr, thr) if block_ok(b)]
        areas.append(sum((b[1] - b[0] + 1) * (b[3] - b[2] + 1) for b in bl))

    pts = _run_pipe(_cmd(video, t0, t1, w, h, fps=2), w, h, on_frame)
    n = min(len(areas), len(pts))
    if n == 0 or max(areas[:n]) <= 0:
        return None
    amax = max(areas[:n])
    # middle of the max-area run, so the +-0.25 s median sits on the plateau
    good = [i for i in range(n) if areas[i] >= 0.95 * amax]
    return pts[good[len(good) // 2]]


def median_mask(video, size, t_ref, thr=THR):
    """Text mask + ring from the temporal median around t_ref."""
    w, h = size
    frames = []
    t0, t1 = max(0.0, t_ref - 0.25), t_ref + 0.25
    _run_pipe(_cmd(video, t0, t1, w, h),
              w, h, lambda i, fr: frames.append(fr.astype(np.uint8)))
    if len(frames) < 3:
        return None
    med = np.median(np.stack(frames), axis=0).astype(np.uint8)
    blocks = [b for b in ta.text_blocks(med, thr) if block_ok(b)]
    if not blocks:
        return None
    m0 = np.zeros(med.shape, bool)
    for b in blocks:
        m0[b[2]:b[3] + 1, b[0]:b[1] + 1] = med[b[2]:b[3] + 1, b[0]:b[1] + 1] >= thr
    if not m0.any():
        return None
    md = binary_dilation(m0, iterations=DIL)
    ring = binary_dilation(m0, iterations=RING) & ~md
    ys, xs = np.where(md)
    x0, y0 = max(0, int(xs.min()) - 6), max(0, int(ys.min()) - 6)
    x1, y1 = min(w, int(xs.max()) + 7), min(h, int(ys.max()) + 7)
    # crop must land on even pixels (yuv420p): ffmpeg would silently shrink an
    # odd crop width and the rawvideo frame size would no longer be cw*ch
    x0 -= x0 % 2
    y0 -= y0 % 2
    x1 = min(w, x1 + (x1 % 2))
    y1 = min(h, y1 + (y1 % 2))
    return dict(crop=(x0, y0, x1 - x0, y1 - y0),
                mask=md[y0:y1, x0:x1], ring=ring[y0:y1, x0:x1],
                blocks=blocks, roi=[int(x0), int(y0), int(x1), int(y1)])


def scan_scores(video, t0, t1, crop, mask, ring):
    x, y, cw, ch = crop
    scores = []

    def on_frame(i, fr):
        scores.append(float(fr[mask].mean() - fr[ring].mean()))

    pts = _run_pipe(_cmd(video, t0, t1, cw, ch, crop=crop), cw, ch, on_frame)
    n = min(len(pts), len(scores))
    return np.asarray(pts[:n], float), np.asarray(scores[:n], float)


# ---------------------------------------------------------------- edges ---

def noise_threshold(scores, contrast, base=None):
    """Visibility threshold in q units: max(VIS_MIN, 4 * noise / contrast).

    noise is the MAD of the ABSENT frames (q < 0.5) about their own median,
    scaled to sigma.  MAD of the lower half of the whole window (the earlier
    estimator) measured spread around the wrong centre on a ramp and came out
    about 2x too small for Gaussian noise, so the floor always won.
    """
    scores = np.asarray(scores, float)
    if base is None:
        base = float(np.percentile(scores, 5))
    q = (scores - base) / max(contrast, 1e-6)
    absent = scores[q < 0.5]
    if len(absent) < 3:
        return VIS_MIN
    m = float(np.median(absent))
    noise = 1.4826 * float(np.median(np.abs(absent - m)))
    return max(VIS_MIN, NOISE_K * noise / max(contrast, 1e-6))


def analyze(times, scores, t_ref, cur_start=None, cur_end=None, eof_end=False):
    """Onset / t50 / offset from a score trace, with confidence + flags.

    eof_end: the scan window runs to the end of the video, so a visible last
    frame is an EOF-bounded card (next-episode card), not a window_edge.
    """
    times = np.asarray(times, float)
    scores = np.asarray(scores, float)
    out = dict(meas_onset=None, meas_t50=None, meas_offset=None,
               contrast=None, confidence='none', flags=[])
    n = len(scores)
    if n < 8:
        out['flags'].append('short_decode')
        return out
    m_ref = np.abs(times - t_ref) <= 0.25
    if int(m_ref.sum()) >= 3:
        ref = float(np.median(scores[m_ref]))
    else:
        ref = float(scores[int(np.argmin(np.abs(times - t_ref)))])
    base = float(np.percentile(scores, 5))
    contrast = ref - base
    out['contrast'] = round(contrast, 2)
    if contrast < MIN_CONTRAST:
        out['flags'].append('low_contrast')
        return out
    thr = noise_threshold(scores, contrast, base)
    q = (scores - base) / contrast
    vis = q >= thr
    iref = int(np.argmin(np.abs(times - t_ref)))

    def walk(step):
        j = iref
        last = iref
        gap = 0
        while 0 <= j + step < n:
            j += step
            if vis[j]:
                last = j
                gap = 0
            else:
                gap += 1
                if gap >= 2:
                    break
        return last

    i0, i1 = walk(-1), walk(1)
    flags = out['flags']
    if i0 > 0:
        onset = (times[i0 - 1] + times[i0]) / 2.0
    else:
        onset = float(times[0])
        flags.append('window_edge')
    if i1 < n - 1:
        offset = (times[i1] + times[i1 + 1]) / 2.0
    else:
        offset = float(times[-1])
        if eof_end:
            flags.append('eof_bounded')
        elif 'window_edge' not in flags:
            flags.append('window_edge')
    t50 = None
    for k in range(i0, iref + 1):
        if q[k] >= 0.5:
            t50 = float(times[k])
            break
    if t50 is not None and (t50 - onset) > FADE_RISE:
        flags.append('fade')
    if cur_start is not None and cur_end is not None:
        cue_dur = cur_end - cur_start
        meas_dur = offset - onset
        if abs(meas_dur - cue_dur) > max(1.0, 0.25 * cue_dur):
            flags.append('span_mismatch')
    if 'window_edge' in flags or 'span_mismatch' in flags:
        conf = 'low'
    elif 'fade' in flags:
        conf = 'medium'
    else:
        conf = 'high'
    out.update(meas_onset=round(onset, 3), meas_t50=None if t50 is None else round(t50, 3),
               meas_offset=round(offset, 3), confidence=conf)
    return out


# ------------------------------------------------------------ proposals ---

def plain(s):
    return re.sub(r'\{[^}]*\}', '', s or '').replace('\\N', ' ').strip()


def load_overrides(paths, base='.'):
    """Entries of a manifest overrides column, in the forms the pipeline takes.

    ``paths`` is a colon list; relative paths resolve against ``base`` (the
    manifest folder).  A file is a list or {"overrides": [...]}.  A missing or
    broken file stops the run: without it every old_start would be wrong.
    """
    out = []
    for item in (paths or '').split(':'):
        if not item.strip():
            continue
        p = Path(base) / item.strip()
        try:
            d = json.loads(p.read_text(encoding='utf-8-sig'))
        except (OSError, ValueError) as exc:
            sys.exit(f'cannot read overrides {p}: {exc}')
        out.extend(d.get('overrides', []) if isinstance(d, dict) else d)
    return out


def old_start_for(cue, ovs):
    """The pre-override cue start the apply step keys on.

    Like retime_subs.apply_overrides, an override's text may be any part of the
    cue's text; an override that names the whole text is tried first.
    """
    ovs = [e for e in ovs if isinstance(e, dict)]
    for e in sorted(ovs, key=lambda e: plain(e.get('text', '')) != cue['text']):
        if (e.get('style') or '') != cue['style']:
            continue
        if plain(e.get('text', '')) not in cue['text']:
            continue
        cur = e.get('start', e.get('old_start'))
        try:
            if cur is not None and abs(float(cur) - cue['start']) <= 0.05:
                return round(float(e['old_start']), 3)
        except (TypeError, ValueError):
            continue
    return round(cue['start'], 3)


def measure_card(video, size, dur, card, win=3.0, thr=THR, search_lo=None):
    """Measure one card.  search_lo overrides the start of the ref search
    (ED cards are matched in sequence order, so the cursor from the previous
    card keeps a drifted cue from latching onto a neighbour)."""
    t0 = max(0.0, card['start'] - win)
    t1 = min(dur, card['end'] + win)
    flags = []
    if search_lo is None:
        t_ref = pick_ref(video, size, max(t0, card['start']), min(t1, card['end']), thr)
        if t_ref is None:
            t_ref = pick_ref(video, size, t0, t1, thr)
            if t_ref is not None:
                flags.append('ref_from_pad')
    else:
        t_ref = pick_ref(video, size, max(0.0, search_lo), t1, thr)
        if t_ref is None:
            return dict(flags=['no_ref'], confidence='none', meas_onset=None,
                        meas_t50=None, meas_offset=None, contrast=None, roi=None)
    if t_ref is None:
        return dict(flags=['no_ref'], confidence='none', meas_onset=None,
                    meas_t50=None, meas_offset=None, contrast=None, roi=None)
    mm = median_mask(video, size, t_ref, thr)
    if mm is None:
        return dict(flags=['no_mask'], confidence='none', meas_onset=None,
                    meas_t50=None, meas_offset=None, contrast=None, roi=None)
    span = max(0.0, card['end'] - card['start'])
    w0 = max(0.0, t_ref - win - span)
    w1 = min(dur, t_ref + win + span)
    times, scores = scan_scores(video, w0, w1, mm['crop'], mm['mask'], mm['ring'])
    eof = (t_ref + win + span) >= dur - 0.05
    res = analyze(times, scores, t_ref, card['start'], card['end'], eof_end=eof)
    res['flags'] = flags + res['flags']
    if mm['roi']:
        res['roi'] = mm['roi']
    res['t_ref'] = round(t_ref, 3)
    return res


def ed_cursor(meas):
    """Cursor for the next ED ref search (previous card's offset - 0.1).

    Only a clean (high/medium) row advances it: a low span_mismatch overrun
    used to push the next card's search past that card's real onset (ep5
    off-by-one, ep8 cast2/cast3, ep10 cast2).  The search start is NOT clamped
    to the cue start: the previous card legitimately ends after the next cue
    starts (cross-dissolve) and a clamp broke ep1 cast3.
    """
    if meas.get('confidence') not in ('high', 'medium'):
        return None
    off = meas.get('meas_offset')
    return None if off is None else off - 0.1


def ed_suspect(meas, prev_onset, cue_start):
    """True when an ED row almost certainly locked onto the wrong card.

    Card spacing is ~5.27 s, so a row whose onset is not at least 3 s after the
    previous ED card's onset (or is more than 3 s from its cue's start) has
    jumped backwards onto the previous card. A wrong card at high confidence
    is worse than a low row because it looks approvable.
    """
    on = meas.get('meas_onset')
    if on is None:
        return False
    if prev_onset is not None and on < prev_onset + 3.0:
        return True
    if cue_start is not None and abs(on - cue_start) > 3.0:
        return True
    return False


def moves_cue(d_start, d_end, tol=0.05):
    """True when a proposed edge would move the cue by more than a frame.

    Contact sheets are due for every non-high row AND for any high row that
    would change the cue: the ep1 ED drift rows measure high but still need a
    sheet for the user's yes/no.
    """
    return any(d is not None and abs(d) > tol for d in (d_start, d_end))


def sheet_times(meas, dur=None):
    s, e = meas.get('meas_onset'), meas.get('meas_offset')
    if s is None or e is None:
        return None
    ts = sorted({round(v, 2) for v in (s - 0.2, s, s + 0.2, e - 0.2, e, e + 0.2)})
    if dur is not None:
        # a time past EOF makes ffmpeg exit 0 without writing a frame -> the
        # sheet build crashed on Image.open; drop those cells instead
        ts = [t for t in ts if 0 < t < dur - 0.02]
    return ts


def run_manifest(manifest, out=None, sheets=None, kinds=KINDS, win=3.0,
                 thr=THR, min_t=1180.0, work='work', log=print):
    row = read_manifest(manifest)
    ep = row['ep']
    video = row['out']
    if not Path(video).exists():
        sys.exit(f'video not found: {video}')
    # The synced ASS files (post-plan, post-override) live in the work dir;
    # the manifest `subs`/`subs2` columns are the source ASS before retiming.
    wdir = Path(work) / ('ep%s' % ep)
    tracks = []
    ovs = {}
    for fname, ovkey, fb in (('subtitles.ass', 'subs_overrides', 'sub1'),
                             ('subtitles2.ass', 'subs2_overrides', 'sub2')):
        ass = wdir / fname
        if not ass.exists():
            continue
        label = track_label(row.get(ovkey, ''), fb)
        cues, res_y = load_ass(ass)
        tracks.append((label, cues, res_y))
        ovs[label] = load_overrides(row.get(ovkey, ''), Path(manifest).resolve().parent)
    want = set(kinds)
    cards = build_cards(tracks, want, min_t)
    size = cs.probe_size(video)
    dur = duration(video)
    rows = []
    cursor = None
    prev_ed_onset = None
    for card in cards:
        search_lo = cursor if (card['kind'] == 'ed' and cursor is not None) else None
        meas = measure_card(video, size, dur, card, win, thr, search_lo=search_lo)
        meas = flag_overlap(meas, card, cards)
        if card['kind'] == 'ed':
            if ed_suspect(meas, prev_ed_onset, card['start']):
                meas['confidence'] = 'low'
                meas.setdefault('flags', []).append('dup_card')
            if meas.get('meas_onset') is not None:
                prev_ed_onset = meas['meas_onset']
            cursor = ed_cursor(meas)   # None on a low/none row: reset the search
        moved = False
        for label, grp in card['members']:
            for c in grp['cues']:
                ms, me = meas['meas_onset'], meas['meas_offset']
                ds = None if ms is None else round(ms - c['start'], 3)
                de = None if me is None else round(me - c['end'], 3)
                if moves_cue(ds, de):
                    moved = True
                rows.append({
                    'track': label, 'kind': card['kind'], 'style': c['style'],
                    'old_start': old_start_for(c, ovs.get(label, [])),
                    'text_plain': c['text'][:80],
                    'cur_start': round(c['start'], 3), 'cur_end': round(c['end'], 3),
                    'meas_onset': ms, 'meas_t50': meas['meas_t50'],
                    'meas_offset': me,
                    'proposed_start': ms, 'proposed_end': me,
                    'd_start': ds, 'd_end': de,
                    'confidence': meas['confidence'],
                    'flags': meas['flags'],
                    'roi': meas.get('roi'),
                })
        log('%-7s %-4s cue %8.3f-%8.3f  -> %s-%s  %s%s' % (
            card['kind'], ','.join(l for l, _ in card['members']),
            card['start'], card['end'],
            '-' if meas['meas_onset'] is None else '%.3f' % meas['meas_onset'],
            '-' if meas['meas_offset'] is None else '%.3f' % meas['meas_offset'],
            meas['confidence'],
            (' [' + ','.join(meas['flags']) + ']') if meas['flags'] else ''))
        if sheets and (meas['confidence'] != 'high' or moved):
            ts = sheet_times(meas, dur)
            if ts:
                name = 'ep%03d_card_%s_%04d.png' % (int(ep), card['kind'], int(round(card['start'])))
                cs.make_sheet(video, ts, str(Path(sheets) / name), cols=3,
                              band=1.0, width=640)
    rows.sort(key=lambda r: (r['track'] != 'sub1', r['cur_start'], r['kind']))
    if out:
        Path(out).parent.mkdir(parents=True, exist_ok=True)
        Path(out).write_text(json.dumps(rows, ensure_ascii=False, indent=1) + '\n')
    return rows


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--manifest', required=True,
                    help='local/epNNN.tsv (one episode row; header optional)')
    ap.add_argument('--out', default=None,
                    help='proposals JSON (default local/epNNN_card_proposals.json)')
    ap.add_argument('--sheets', default=None,
                    help='directory for contact sheets of flagged cards')
    ap.add_argument('--kinds', default=','.join(KINDS))
    ap.add_argument('--win', type=float, default=3.0,
                    help='seconds of scan window on each side of the cue')
    ap.add_argument('--thr', type=int, default=THR)
    ap.add_argument('--min-t', type=float, default=1180.0,
                    help='ignore cues starting before this time')
    ap.add_argument('--work', default='work',
                    help='work dir holding epNNN/subtitles.ass (default work)')
    a = ap.parse_args()
    out = a.out
    if out is None:
        out = str(Path(a.manifest).with_name(
            'ep%s_card_proposals.json' % Path(a.manifest).stem.lstrip('ep').zfill(3)))
    rows = run_manifest(a.manifest, out, a.sheets,
                        [k.strip() for k in a.kinds.split(',') if k.strip()],
                        a.win, a.thr, a.min_t, a.work)
    bad = [r for r in rows if r['confidence'] == 'none']
    print('%d records -> %s (%d none / %d low / %d medium)' % (
        len(rows), out, len(bad),
        sum(r['confidence'] == 'low' for r in rows),
        sum(r['confidence'] == 'medium' for r in rows)))


if __name__ == '__main__':
    main()
