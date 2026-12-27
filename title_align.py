#!/usr/bin/env python3
"""Measure burned-in Japanese title cards and emit pos-x overrides.

Standing rule (docs/SUBTITLE_RULES.md, 2026-12-27): a subtitle cue that
translates burned-in Japanese text is centred centre-to-centre on that
Japanese text block.  Sign captions (mactitle) get their x from
sign_overrides.py; this tool does the title cards.

    uv run python title_align.py VIDEO ASS --out OUT.json
        [--styles "Karaoke Translation op,seriestitle"] [--name TITLE]
        [--text SUBSTR] [--deadband 4] [--thr 200]

VIDEO is on the subtitle timeline (the muxed multi.mkv, or the target mkv).
ASS is the post-plan, pre-override synced file (its starts are the override
``old_start`` values).  For each selected cue the frame at its midpoint is
thresholded (luma >= --thr), split into row blocks, and the block nearest the
cue's own y anchor is taken as the Japanese text; x = its column centre scaled
to PlayResX.  |x - PlayResX/2| <= deadband keeps the default centre.

Cue selection: styles in --styles (case-insensitive), plus any cue whose Name
field contains --name (default TITLE, the next-episode cards) and any cue
whose text contains "Preview of the Next Episode".
"""
import argparse
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image

POS_XY = re.compile(r'\\pos\(\s*([-\d.]+)\s*,\s*([-\d.]+)\s*\)')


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
                raw=raw,
                text=re.sub(r'\{[^}]*\}', '', raw).replace('\\N', ' ').strip(),
            ))
    return cues


def parse_clock(s):
    h, m, sec = s.strip().split(':')
    return int(h) * 3600 + int(m) * 60 + float(sec)


def frame(video, t):
    p = tempfile.mktemp(suffix='.png')
    subprocess.run(['ffmpeg', '-y', '-v', 'error', '-ss', '%.3f' % t,
                    '-i', video, '-frames:v', '1', p], check=True)
    im = np.asarray(Image.open(p).convert('L'))
    Path(p).unlink(missing_ok=True)
    return im


def text_blocks(im, thr=200, minrowfrac=0.02, gap=12, minw=20):
    """Row-block bboxes (x0, x1, y0, y1) of bright text in a frame."""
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
        cols = np.where(m[a:b + 1].sum(0) >= 2)[0]
        if len(cols) < minw:
            continue
        out.append((int(cols[0]), int(cols[-1]), int(a), int(b)))
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('video')
    ap.add_argument('ass')
    ap.add_argument('--out', help='write pos overrides JSON here')
    ap.add_argument('--styles', default='Karaoke Translation op,seriestitle')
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
        if (c['style'].lower() in styles or top_mactitle
                or (a.name and a.name.lower() in c['name'].lower())
                or 'preview of the next episode' in c['text'].lower()
                or (a.text and a.text.lower() in c['text'].lower())):
            sel.append(c)
    if not sel:
        sys.exit('no title-card cues matched')
    ov = []
    for c in sel:
        t = round((c['start'] + c['end']) / 2, 3)
        im = frame(a.video, t)
        blocks = text_blocks(im, a.thr)
        mp = POS_XY.search(c['raw'])
        y = float(mp.group(2)) if mp else (im.shape[0] if not blocks else blocks[0][3])
        if blocks:
            # the Japanese block nearest the cue's own anchor line
            blk = min(blocks, key=lambda b: abs(b[3] - y) if y else abs(b[2]))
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
