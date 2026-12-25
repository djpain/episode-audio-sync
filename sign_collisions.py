#!/usr/bin/env python3
"""Find signs that cover text burned into the picture, and test new positions.

Signs (``mactitle`` cues) are placed by the ASS, but text burned into the video
has no ASS cue, so the timing/overlap rules cannot see it.  This tool screens
all cues of a style for collisions with near-white lower-half pixels, and
helps pick a ``pos`` override value for the ones that really collide.

    # audit every cue of a style
    ~/src/AutoSync/AutoSync/.venv/bin/python sign_collisions.py VIDEO ASS \
        --fonts FONTS_DIR [--json OUT] [--crops DIR]

    # test candidate y values for one cue (pick by text and/or --at time)
    ~/src/AutoSync/AutoSync/.venv/bin/python sign_collisions.py VIDEO ASS \
        --fonts FONTS_DIR --cue "Planet Example" --at 299 --try-y 1050,1060,1072

VIDEO must be on the subtitle timeline (the muxed multi.mkv).  ASS may be the
current synced file (it is rendered as-is; with --try-y a copy with one cue's
position replaced is used).

How the screen works: for each cue a frame without subtitles and the same
frame with the subtitle filter are rendered (as raw RGB over a pipe) at up to
three points, and the maximum is reported.  The subtitle mask is where the
two frames differ; burned-in text candidates are near-white pixels (all
channels > 195) in the lower half of the plain frame; their intersection is
the collision count.  The mask covers the whole overlay visible at that time
(dialogue and other signs included), not only the audited cue.  This is a
screen, not a text detector: bright artwork (hair, uniforms, tablecloths,
stars) produces false hits, and dim or coloured burned-in text can be missed.
A zero count is a hint, not proof — confirm by eye across the whole cue
interval, including clipping and any text that is on screen only briefly.

Needs numpy and ffmpeg/ffprobe (AutoSync Python).  --crops writes PNGs
through ffmpeg as well (no Pillow needed).
"""
import argparse
import atexit
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np

import retime_subs as rs
from sign_overrides import parse_ass_cues

DIFF_THRESHOLD = 60       # summed per-channel absolute difference
BRIGHT_LEVEL = 195        # every channel above this counts as near-white
MIN_ROW_PIXELS = 20       # a row needs this many mask pixels to count
LOWER_HALF = 0.5          # burned-in candidates only count in rows >= h * this
SAMPLE_INSET = 0.3        # seconds from the cue edges for the 3 sample frames


# ---------------------------------------------------------------- pure Python

def bands(rows, gap=3):
    """Collapse sorted row indices into inclusive (start, end) bands."""
    out = []
    start = prev = None
    for r in rows:
        r = int(r)
        if prev is None or r > prev + gap:
            if start is not None:
                out.append((start, prev))
            start = r
        prev = r
    if start is not None:
        out.append((start, prev))
    return out


def sample_times(cue):
    """Up to three sample times inside a cue: start+0.3, mid, end-0.3."""
    s, e = float(cue['start']), float(cue['end'])
    if e - s <= 2 * SAMPLE_INSET:
        return [round((s + e) / 2, 3)]
    return [round(s + SAMPLE_INSET, 3), round((s + e) / 2, 3),
            round(e - SAMPLE_INSET, 3)]


def collision_stats(plain, sub):
    """Compare a plain frame and a subtitled frame (H x W x 3 arrays).

    Returns dict(coll, sub_bands, bright_bands, clipped): collision pixel
    count, row bands of the subtitle mask, row bands of the burned-in
    candidates, and whether any subtitle band touches the frame edge
    (clipped at row 0 or the last row).
    """
    p = plain.astype(np.int16)
    s = sub.astype(np.int16)
    diff = np.abs(p - s).sum(axis=2) > DIFF_THRESHOLD
    h = plain.shape[0]
    bright = (plain >= BRIGHT_LEVEL).all(axis=2)
    bright[:int(h * LOWER_HALF), :] = False
    coll = int((diff & bright).sum())
    sub_bands = bands(np.where(diff.sum(axis=1) > MIN_ROW_PIXELS)[0])
    bright_bands = bands(np.where(bright.sum(axis=1) > MIN_ROW_PIXELS)[0])
    clipped = bool(sub_bands and (sub_bands[0][0] <= 0 or sub_bands[-1][1] >= h - 1))
    return dict(coll=coll, sub_bands=sub_bands, bright_bands=bright_bands,
                clipped=clipped)


def pick_cue(cues, text=None, at=None):
    """Return the single cue whose text contains ``text`` (and covers ``at``).

    Raises ValueError for no match or several matches, so a --try-y run can
    never silently move the wrong cue.
    """
    cands = [c for c in cues if text is None or text in c['text']]
    if at is not None:
        cands = [c for c in cands if c['start'] - 0.05 <= at <= c['end'] + 0.05]
    if not cands:
        raise ValueError(f'no cue matches text={text!r} at={at!r}')
    if len(cands) > 1:
        times = ', '.join(f"{c['start']:.2f}-{c['end']:.2f}" for c in cands)
        raise ValueError(f'{len(cands)} cues match text={text!r} at={at!r}: {times} '
                         '— narrow it with a longer text or --at')
    return cands[0]


def playres_x(text):
    """Return the ASS script's PlayResX, or None if it has none."""
    m = re.search(r'^PlayResX:\s*(\d+)', text, re.M)
    return int(m.group(1)) if m else None


def with_cue_position(text, cue, x, y):
    """Return ASS text with the one dialogue line of ``cue`` moved to (x, y).

    Uses retime_subs.set_position so the tag semantics match the pipeline
    (\\an / legacy \\a alignment is kept).
    """
    lines = text.splitlines(keepends=True)
    out = []
    hits = 0
    for line in lines:
        if line.startswith('Dialogue:'):
            f = line[len('Dialogue:'):].split(',', 9)
            if (len(f) == 10 and f[3].strip() == cue['style']
                    and abs(rs.parse_clock(f[1]) - cue['start']) < 0.01):
                nl = line[len(line.rstrip('\r\n')):]
                f[9] = rs.set_position(f[9].rstrip('\r\n'), (x, y))
                line = 'Dialogue:' + ','.join(f) + nl
                hits += 1
        out.append(line)
    if hits != 1:
        raise ValueError(f"expected 1 dialogue line for cue {cue['text']!r} "
                         f"at {cue['start']:.2f}, found {hits}")
    return ''.join(out)


# -------------------------------------------------------------------- ffmpeg

def _escape_filter_path(p):
    return (str(p).replace('\\', '\\\\').replace(':', '\\:')
            .replace("'", r"\'").replace(',', r'\,').replace('[', r'\[')
            .replace(']', r'\]'))


def probe_size(video):
    r = subprocess.run(['ffprobe', '-v', 'error', '-select_streams', 'v:0',
                        '-show_entries', 'stream=width,height', '-of', 'csv=p=0',
                        str(video)], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       text=True)
    if r.returncode:
        raise RuntimeError(f'ffprobe failed on {video}: {r.stderr.strip()}')
    w, h = r.stdout.strip().split(',')[:2]
    return int(w), int(h)


class Renderer:
    """Render single frames (as numpy arrays) from a video, with or without
    an ASS overlay.  The ASS is copied to a plain temp path so the ffmpeg
    subtitles filter never sees spaces/colons/brackets from the real name."""

    def __init__(self, video, fonts=None):
        self.video = str(video)
        self.fonts = str(fonts) if fonts else None
        self.width, self.height = probe_size(video)
        self.tmp = tempfile.mkdtemp(prefix='sign_collisions_')
        atexit.register(shutil.rmtree, self.tmp, True)
        self.ass_path = Path(self.tmp) / 'subs.ass'
        self.ass_path.write_text('', encoding='utf-8')

    def set_ass(self, text):
        self.ass_path.write_text(text, encoding='utf-8-sig')

    def frame(self, t, with_subs):
        cmd = ['ffmpeg', '-v', 'error', '-copyts', '-ss', f'{t:.3f}', '-i', self.video,
               '-frames:v', '1']
        if with_subs:
            vf = 'subtitles=' + _escape_filter_path(self.ass_path)
            if self.fonts:
                vf += ':fontsdir=' + _escape_filter_path(self.fonts)
            cmd += ['-vf', vf]
        cmd += ['-f', 'rawvideo', '-pix_fmt', 'rgb24', '-']
        r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if r.returncode:
            raise RuntimeError(f'ffmpeg failed at t={t:.2f}: '
                               f'{r.stderr.decode(errors="replace")[-500:]}')
        need = self.width * self.height * 3
        if len(r.stdout) < need:
            raise RuntimeError(f'ffmpeg returned {len(r.stdout)} bytes at t={t:.2f}, '
                               f'expected {need} ({self.width}x{self.height})')
        return np.frombuffer(r.stdout[:need], dtype=np.uint8).reshape(
            self.height, self.width, 3)


def cue_stats(renderer, times):
    """Max collision stats over the sample times, plus the worst time.

    ``clipped`` is true if any sample touches the frame edge.
    """
    worst = None
    worst_t = times[0]
    clipped = False
    for t in times:
        plain = renderer.frame(t, False)
        sub = renderer.frame(t, True)
        st = collision_stats(plain, sub)
        clipped = clipped or st['clipped']
        if worst is None or st['coll'] > worst['coll']:
            worst = st
            worst_t = t
    worst['clipped'] = clipped
    worst['t'] = worst_t
    return worst


def _write_png(arr, path):
    """Write an H x W x 3 uint8 array as a PNG via ffmpeg (no Pillow)."""
    h, w, _ = arr.shape
    r = subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'rawvideo',
                        '-pix_fmt', 'rgb24', '-s', f'{w}x{h}', '-i', '-',
                        '-frames:v', '1', str(path)],
                       input=arr.astype(np.uint8).tobytes(),
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if r.returncode:
        raise RuntimeError(f'ffmpeg png write failed: '
                           f'{r.stderr.decode(errors="replace")[-300:]}')


def save_crop(path, plain, sub):
    """Write a side-by-side bottom-band strip (plain | subtitled) as PNG."""
    y0 = int(plain.shape[0] * 0.65)
    strip = np.concatenate([plain[y0:], sub[y0:]], axis=1)
    _write_png(strip, path)


def _slug(text):
    s = ''.join(ch if ch.isalnum() else '_' for ch in text)[:40].strip('_')
    return s or 'cue'


# -------------------------------------------------------------------- modes

def do_audit(a, text, cues, renderer):
    rows = []
    renderer.set_ass(text)
    for i, c in enumerate(cues):
        st = cue_stats(renderer, sample_times(c))
        label = (f"{i:2d} {c['start']:8.2f}-{c['end']:8.2f}  coll={st['coll']:6d}  "
                 f"clipped={'yes' if st['clipped'] else 'no ':3s}  t={st['t']:.2f}  "
                 f"sub={st['sub_bands']}  bright={st['bright_bands']}  "
                 f"{c['text'][:44]}")
        print(label)
        rows.append(dict(index=i, start=c['start'], end=c['end'], text=c['text'],
                         coll=st['coll'], t=st['t'], sub_bands=st['sub_bands'],
                         bright_bands=st['bright_bands'], clipped=st['clipped']))
        if a.crops and (st['coll'] > 0 or st['clipped'] or a.all_cues):
            plain = renderer.frame(st['t'], False)
            sub = renderer.frame(st['t'], True)
            name = f'{i:02d}_{_slug(c["text"])}.png'
            save_crop(Path(a.crops) / name, plain, sub)
    hits = [r for r in rows if r['coll'] > 0]
    clipped = [r for r in rows if r['clipped']]
    print(f'{len(cues)} cues, {len(hits)} with collisions > 0, '
          f'{len(clipped)} clipped at a frame edge (vision-check each)')
    if a.json:
        Path(a.json).parent.mkdir(parents=True, exist_ok=True)
        Path(a.json).write_text(json.dumps(rows, ensure_ascii=False, indent=1) + '\n')
    return rows


def do_try_y(a, text, cues, renderer):
    cue = pick_cue(cues, a.cue, a.at)
    ys = [float(v) for v in a.try_y.split(',') if v.strip()]
    print(f"cue {cue['start']:.2f}-{cue['end']:.2f} {cue['text'][:60]}")
    times = sample_times(cue)
    results = []
    first_text = None
    for y in ys:
        newtext = with_cue_position(text, cue, a.x, y)
        if first_text is None:
            first_text = newtext
        renderer.set_ass(newtext)
        st = cue_stats(renderer, times)
        print(f"  y={y:g}: max coll={st['coll']:5d}  "
              f"clipped={'yes' if st['clipped'] else 'no'}  t={st['t']:.2f}  "
              f"sub={st['sub_bands']}")
        results.append(dict(y=y, coll=st['coll'], t=st['t'],
                            sub_bands=st['sub_bands'], clipped=st['clipped']))
        if a.crops:
            mid = round((cue['start'] + cue['end']) / 2, 3)
            plain = renderer.frame(mid, False)
            sub = renderer.frame(mid, True)
            save_crop(Path(a.crops) / f'{_slug(cue["text"])}_y{y:g}.png', plain, sub)
    if a.try_out:
        Path(a.try_out).parent.mkdir(parents=True, exist_ok=True)
        Path(a.try_out).write_text(first_text, encoding='utf-8-sig')
        print(f'wrote {a.try_out} (y={ys[0]:g})')
    return results


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('video')
    ap.add_argument('ass')
    ap.add_argument('--fonts', help='fonts directory for libass')
    ap.add_argument('--style', default='mactitle', help='cue style to audit')
    ap.add_argument('--json', help='write audit rows JSON here')
    ap.add_argument('--crops', help='write plain|subtitled crops for hits here')
    ap.add_argument('--all-cues', action='store_true',
                    help='crops for every cue, not only hits')
    ap.add_argument('--cue', help='cue text substring for --try-y')
    ap.add_argument('--at', type=float, help='time inside the wanted cue')
    ap.add_argument('--try-y', help='comma separated y values to test')
    ap.add_argument('--x', type=float, default=None,
                    help='x for --try-y (default PlayResX / 2)')
    ap.add_argument('--try-out', help='write ASS with the first --try-y y applied')
    a = ap.parse_args()

    ass_path = Path(a.ass).resolve()
    video_path = Path(a.video).resolve()
    for flag, val in (('--json', a.json), ('--try-out', a.try_out)):
        if val and Path(val).resolve() in (ass_path, video_path):
            sys.exit(f'{flag} would overwrite an input file: {val}')
    text = Path(a.ass).read_text(encoding='utf-8-sig', errors='replace')
    cues = parse_ass_cues(text, a.style)
    if not cues:
        sys.exit(f'no cues with style {a.style!r} in {a.ass}')
    if a.try_y and a.x is None:
        px = playres_x(text)
        if px is None:
            sys.exit('ASS has no PlayResX; pass --x')
        a.x = px / 2.0
    renderer = Renderer(a.video, a.fonts)
    if a.crops:
        Path(a.crops).mkdir(parents=True, exist_ok=True)

    if a.try_y:
        if a.cue is None and a.at is None:
            sys.exit('--try-y needs --cue and/or --at')
        do_try_y(a, text, cues, renderer)
    else:
        do_audit(a, text, cues, renderer)


if __name__ == '__main__':
    main()
