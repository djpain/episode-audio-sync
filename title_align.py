#!/usr/bin/env python3
"""Measure burned-in Japanese title cards and emit pos-x overrides.

Standing rule (docs/SUBTITLE_RULES.md, 2026-12-27): a subtitle cue that
translates burned-in Japanese text is centred centre-to-centre on that
Japanese text block.  Sign captions (mactitle) get their x from
sign_overrides.py; this tool does the title cards.

    uv run python title_align.py VIDEO ASS --out OUT.json
        [--styles "Karaoke Translation op,*[!c]title"] [--name TITLE]
        [--text SUBSTR] [--deadband 4] [--thr 200]

VIDEO is on the subtitle timeline (the muxed multi.mkv, or the target mkv).
ASS is the post-plan, pre-override synced file (its starts are the override
``old_start`` values).  For each selected cue the frame at its midpoint is
thresholded (luma >= --thr), split into row blocks, and the block nearest the
cue's own y anchor is taken as the Japanese text; x = its column centre scaled
to PlayResX.  |x - PlayResX/2| <= deadband keeps the default centre.

Cue selection: styles in --styles (case-insensitive, wildcards allowed; the
default takes any series-title style but not ``mactitle``), any ``mactitle`` cue
in the top half of the frame, a white top-aligned dialogue-style cue
(``retime_subs.is_title_card``), plus any cue whose Name
field contains --name (default TITLE, the next-episode cards) and any cue
whose text contains "Preview of the Next Episode".
"""
import argparse
import fnmatch
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image

from retime_subs import is_title_card
from sign_overrides import style_anchor_y

POS_XY = re.compile(r'\\pos\(\s*([-\d.]+)\s*,\s*([-\d.]+)\s*\)')


ANCHOR_TAG = re.compile(r'\\(?:move\s*\(|an\d|a\d)')


def parse_cues(text):
    """Dialogue cues with style/name/start/end/raw/clean text."""
    cues = []
    section = ''
    fields = None
    for line in text.splitlines():
        st = line.strip()
        if st.startswith('['):
            section = st.lower()
            fields = None
            continue
        if section != '[events]':
            continue
        if st.lower().startswith('format:'):
            fields = [x.strip().lower() for x in st.split(':', 1)[1].split(',')]
            continue
        if fields and st.lower().startswith('dialogue:'):
            parts = line.split(':', 1)[1].split(',', len(fields) - 1)
            if len(parts) != len(fields):
                continue
            d = dict(zip(fields, parts))
            raw = d.get('text', '')
            cues.append(dict(
                style=d.get('style', '').strip(),
                name=d.get('name', '').strip(),
                start=parse_clock(d.get('start', '0:00:00.00')),
                end=parse_clock(d.get('end', '0:00:00.00')),
                marginv=d.get('marginv', '').strip(),
                raw=raw,
                text=re.sub(r'\{[^}]*\}', '', raw).replace('\\N', ' ').strip(),
            ))
    return cues


def parse_clock(s):
    h, m, sec = s.strip().split(':')
    return int(h) * 3600 + int(m) * 60 + float(sec)


def cue_anchor_y(cue, style_y, res_y):
    """The y the cue renders at now, or None when it cannot be known.

    Its own \\pos y; else, for bottom-centre cues, PlayResY minus the cue's
    or the style's MarginV.  Cues with \\move or an inline alignment and no
    \\pos have no single known anchor.
    """
    mp = POS_XY.search(cue['raw'])
    if mp:
        return float(mp.group(2))
    if ANCHOR_TAG.search(cue['raw']) or cue['style'].lower() not in style_y:
        return None
    try:
        margin = float(cue.get('marginv') or 0)
    except ValueError:
        margin = 0.0
    return res_y - margin if margin else style_y[cue['style'].lower()]


def frame(video, t):
    p = tempfile.mktemp(suffix='.png')
    subprocess.run(['ffmpeg', '-y', '-v', 'error', '-ss', '%.3f' % t,
                    '-i', video, '-frames:v', '1', p], check=True)
    im = np.asarray(Image.open(p).convert('L'))
    Path(p).unlink(missing_ok=True)
    return im


def text_blocks(im, thr=200, minrowfrac=0.02, gap=12, minw=20, colgap=40,
                minrun=20, minpix=40, colfrac=0.08):
    """Row-block bboxes (x0, x1, y0, y1) of bright text in a frame.

    A column counts only if at least ``colfrac`` of the block's rows are lit
    (kills stray star columns in dark frames).  Columns are then split into
    runs; runs narrower than ``minrun`` px or with fewer than ``minpix`` lit
    pixels are dropped; runs separated by up to ``colgap`` px stay one block
    (Japanese word spacing).
    """
    h, w = im.shape
    m = im >= thr
    rows = np.where(m.sum(1) >= minrowfrac * w)[0]
    if len(rows) == 0:
        return []
    blocks = []
    s = prev = rows[0]
    for r in rows[1:]:
        if r - prev > gap:
            blocks.append((s, prev))
            s = r
        prev = r
    blocks.append((s, prev))
    out = []
    for a, b in blocks:
        bh = b - a + 1
        cthr = max(2, int(colfrac * bh))
        cols = np.where(m[a:b + 1].sum(0) >= cthr)[0]
        if len(cols) < minw:
            continue
        runs = []
        rs = rp = cols[0]
        for c in cols[1:]:
            if c - rp > colgap:
                runs.append((rs, rp))
                rs = c
            rp = c
        runs.append((rs, rp))
        keep = [(x0, x1) for x0, x1 in runs
                if x1 - x0 + 1 >= minrun and m[a:b + 1, x0:x1 + 1].sum() >= minpix]
        if not keep:
            continue
        out.append((int(keep[0][0]), int(keep[-1][1]), int(a), int(b)))
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('video')
    ap.add_argument('ass')
    ap.add_argument('--out', help='write pos overrides JSON here')
    ap.add_argument('--styles', default='Karaoke Translation op,*[!c]title')
    ap.add_argument('--name', default='TITLE:',
                    help='select cues whose Name field contains this')
    ap.add_argument('--text', default=None, help='select cues containing this')
    ap.add_argument('--deadband', type=float, default=4.0)
    ap.add_argument('--thr', type=int, default=200)
    ap.add_argument('--crops', help='optional dir for plain-frame crops')
    a = ap.parse_args()

    text = Path(a.ass).read_text(encoding='utf-8-sig', errors='replace')
    m = re.search(r'^PlayResX:\s*(\d+)', text, re.M | re.I)
    res_x = float(m.group(1)) if m else 1440.0
    styles = {s.strip().lower() for s in a.styles.split(',') if s.strip()}
    cues = parse_cues(text)
    resy_m = re.search(r'^PlayResY:\s*(\d+)', text, re.M | re.I)
    res_y = float(resy_m.group(1)) if resy_m else 1080.0
    sel = []
    for c in cues:
        mp = POS_XY.search(c['raw'])
        top_mactitle = (c['style'].lower() == 'mactitle' and mp
                        and float(mp.group(2)) < res_y / 2.0)
        if (any(fnmatch.fnmatchcase(c['style'].lower(), s) for s in styles)
                or top_mactitle
                or is_title_card(c['style'], c['raw'])
                or (a.name and a.name.lower() in c['name'].lower())
                or 'preview of the next episode' in c['text'].lower()
                or (a.text and a.text.lower() in c['text'].lower())):
            sel.append(c)
    if not sel:
        sys.exit('no title-card cues matched')
    ov = []
    style_y = style_anchor_y(text)
    for c in sel:
        t = round((c['start'] + c['end']) / 2, 3)
        y = cue_anchor_y(c, style_y, res_y)
        if y is None:
            print('%.2f %-18s %-36s SKIPPED: no \\pos and not bottom-centre, set '
                  'pos by hand' % (t, c['style'][:18], c['text'][:36]))
            continue
        im = frame(a.video, t)
        blocks = text_blocks(im, a.thr)
        h = im.shape[0]
        y_px = y * h / res_y
        if blocks:
            # the Japanese block nearest the cue's own anchor line
            blk = min(blocks, key=lambda b: abs(b[3] - y_px))
            cx = (blk[0] + blk[1]) / 2.0 * res_x / im.shape[1]
        else:
            blk = None
            cx = None
        print('%.2f %-18s %-36s blocks=%s chosen=%s x=%s dx=%s' % (
            t, c['style'][:18], c['text'][:36], blocks[:5], blk,
            None if cx is None else round(cx, 1),
            None if cx is None else round(cx - res_x / 2, 1)))
        if cx is None or abs(cx - res_x / 2) <= a.deadband:
            continue
        ov.append(dict(style=c['style'], text=c['raw'], old_start=round(c['start'], 2),
                       pos=[round(cx, 1), y]))
    if a.out:
        Path(a.out).write_text(json.dumps(ov, ensure_ascii=False, indent=1) + '\n')
    print('%d cues selected, %d pos overrides' % (len(sel), len(ov)))


if __name__ == '__main__':
    main()
