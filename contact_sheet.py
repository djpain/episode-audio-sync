#!/usr/bin/env python3
"""Contact sheets of a video's bottom band for subtitle timing review.

Renders a series of frames, crops the band at the bottom of the picture and
tiles them into one PNG with the timestamp in the corner of each cell.

    # window scan: one cell per --step seconds from T0 to T1
    contact_sheet.py VIDEO T0 T1 OUT [--step 0.1] [--cols 3] [--band 0.4]

    # cue edge review: 11 cells from start-0.6 to start+0.4 and 11 cells
    # from end-0.5 to end+0.5, 0.1 s apart (START/END = cue times)
    contact_sheet.py VIDEO START END OUT --edge [--cols 4]

The crop band defaults to the bottom 40% of the frame (proportional, so any
frame size works); each cell is scaled to --width 720.  Needs ffmpeg/ffprobe
on PATH and Pillow (AutoSync Python).
"""
import argparse
import math
import os
import subprocess
import sys
import tempfile
from pathlib import Path


def window_times(t0, t1, step=0.1):
    """Frame times from t0 to t1 inclusive at `step`, rounded to 2 decimals."""
    if step <= 0 or t1 < t0:
        raise ValueError('need 0 <= step and t0 <= t1')
    n = int(math.floor((t1 - t0) / step + 1e-9))
    return [round(t0 + i * step, 2) for i in range(n + 1)]


def edge_times(start, end):
    """22 edge-review times: 11 around the start, 11 around the end (0.1 s)."""
    return ([round(start - 0.6 + 0.1 * i, 2) for i in range(11)] +
            [round(end - 0.5 + 0.1 * i, 2) for i in range(11)])


def probe_size(video):
    r = subprocess.run(['ffprobe', '-v', 'error', '-select_streams', 'v:0',
                        '-show_entries', 'stream=width,height', '-of', 'csv=p=0',
                        str(video)], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       text=True)
    if r.returncode:
        sys.exit(f'ffprobe failed on {video}: {r.stderr.strip()}')
    w, h = r.stdout.strip().split(',')[:2]
    return int(w), int(h)


def make_sheet(video, times, out, cols=3, band=0.4, width=720):
    """Render one cell per time and tile them in a cols-wide PNG grid.

    Times past the last frame have no picture and are left out (with a note on
    stderr).  Returns the number of cells.
    """
    from PIL import Image, ImageDraw
    w, h = probe_size(video)
    if not 0 < band <= 1:
        raise ValueError('band must be in (0, 1]')
    y0 = int(round(h * (1 - band)))
    ch = h - y0
    cells = []
    with tempfile.TemporaryDirectory(prefix='contact_sheet_') as td:
        for i, t in enumerate(times):
            png = os.path.join(td, f'{i}.png')
            r = subprocess.run(
                ['ffmpeg', '-v', 'error', '-y', '-ss', f'{t:.3f}', '-i', str(video),
                 '-frames:v', '1',
                 '-vf', f'crop={w}:{ch}:0:{y0},scale={width}:-2',
                 '-update', '1', png],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            if r.returncode:
                raise RuntimeError(f'ffmpeg failed at t={t}: '
                                   f'{r.stderr.decode(errors="replace")[-300:]}')
            if not os.path.exists(png):     # ffmpeg writes nothing past the last frame
                print(f'no frame at t={t:.2f} (past the end), left out', file=sys.stderr)
                continue
            im = Image.open(png).convert('RGB')
            d = ImageDraw.Draw(im)
            d.rectangle([0, 0, 72, 14], fill=(0, 0, 0))
            d.text((2, 1), f'{t:.2f}', fill=(255, 255, 0))
            cells.append(im)
    if not cells:
        raise ValueError(f'no frames at the given times in {video}')
    cw, chh = cells[0].size
    cols = max(1, cols)
    rows = (len(cells) + cols - 1) // cols
    sheet = Image.new('RGB', (cw * cols, chh * rows), (0, 0, 0))
    for i, im in enumerate(cells):
        sheet.paste(im, ((i % cols) * cw, (i // cols) * chh))
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out)
    return len(cells)


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('video')
    ap.add_argument('t0', type=float, help='window start, or cue start with --edge')
    ap.add_argument('t1', type=float, help='window end, or cue end with --edge')
    ap.add_argument('out')
    ap.add_argument('--step', type=float, default=0.1,
                    help='seconds between cells in window mode (default 0.1)')
    ap.add_argument('--edge', action='store_true',
                    help='treat T0/T1 as cue start/end and sample 22 edge cells')
    ap.add_argument('--cols', type=int, default=None,
                    help='grid columns (default 3, or 4 with --edge)')
    ap.add_argument('--band', type=float, default=0.4,
                    help='fraction of frame height to crop from the bottom (default 0.4)')
    ap.add_argument('--width', type=int, default=720,
                    help='scaled width of each cell in pixels (default 720)')
    a = ap.parse_args()

    if a.edge:
        times = edge_times(a.t0, a.t1)
        cols = a.cols if a.cols is not None else 4
    else:
        times = window_times(a.t0, a.t1, a.step)
        cols = a.cols if a.cols is not None else 3
    n = make_sheet(a.video, times, a.out, cols=cols, band=a.band, width=a.width)
    print(f'{a.out} ({n} cells)')


if __name__ == '__main__':
    main()
