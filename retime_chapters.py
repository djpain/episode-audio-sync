#!/usr/bin/env python3
"""Retime chapters from a source file to the target timeline.

Usage: retime_chapters.py PLAN SOURCE_MKV OUT_FFMETA

PLAN is a refined AutoSync plan.json (target time -> source audio time) for
that source file. Chapter start times from SOURCE_MKV are mapped through the
plan to target time, using the same Mapper as retime_subs.py. The result is
written as an ffmetadata file with TIMEBASE=1/1000. Chapter titles are kept.
A point in removed source material snaps to the following join; a point
outside the mapped source range clamps to the nearest end; the first chapter
starts at 0 and the last chapter ends at the target duration. The source
container start_time is subtracted before mapping if it is non-zero.
"""
import argparse
import json
import subprocess
import sys
from pathlib import Path

from retime_subs import Mapper


def probe_chapters(path):
    r = subprocess.run(['ffprobe', '-v', 'error', '-show_format', '-show_chapters',
                        '-of', 'json', path], capture_output=True, text=True)
    if r.returncode:
        raise RuntimeError(f'ffprobe failed: {path}\n{r.stderr}')
    info = json.loads(r.stdout)
    offset = float((info.get('format') or {}).get('start_time') or 0)
    return offset, info.get('chapters', [])


def retime_chapters(chapters, mapper, duration, source_offset=0.0):
    """Return a list of chapters: start, end, title, status, source_start."""
    pts = []
    for c in chapters:
        try:
            src_start = float(c['start_time']) - source_offset
        except (KeyError, TypeError, ValueError):
            continue
        t, status = mapper.map_point(src_start)
        t = min(max(t, 0.0), duration)
        title = ((c.get('tags') or {}).get('title') or '')
        pts.append([t, title, status, src_start])
    out = []
    for p in pts:
        if out and p[0] <= out[-1][0] + 0.0005:
            continue
        out.append(p)
    if out:
        out[0][0] = 0.0
    res = []
    for i, (t, title, status, src_start) in enumerate(out):
        end = out[i + 1][0] if i + 1 < len(out) else duration
        res.append(dict(start=t, end=end, title=title, status=status,
                        source_start=src_start))
    return res


def ffmeta_escape(value):
    out = []
    for ch in value:
        if ch in '\\=;#\n':
            out.append('\\' + ch)
        else:
            out.append(ch)
    return ''.join(out)


def render_ffmeta(chapters):
    lines = [';FFMETADATA1']
    for c in chapters:
        start_ms = int(round(c['start'] * 1000))
        end_ms = int(round(c['end'] * 1000))
        if end_ms <= start_ms:
            continue
        lines.append('[CHAPTER]')
        lines.append('TIMEBASE=1/1000')
        lines.append(f'START={start_ms}')
        lines.append(f'END={end_ms}')
        if c.get('title'):
            lines.append('title=' + ffmeta_escape(c['title']))
    return '\n'.join(lines) + '\n'


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('plan')
    ap.add_argument('source')
    ap.add_argument('out')
    args = ap.parse_args()
    plan = json.loads(Path(args.plan).read_text())
    mapper = Mapper(plan, strict=False)
    try:
        offset, chapters = probe_chapters(args.source)
    except (KeyError, TypeError, ValueError, RuntimeError) as e:
        sys.exit(str(e))
    if not chapters:
        sys.exit(f'no chapters in {args.source}')
    dur = float(plan['duration'])
    rows = retime_chapters(chapters, mapper, dur, offset)
    if not rows:
        sys.exit(f'no usable chapters in {args.source}')
    Path(args.out).write_text(render_ffmeta(rows))
    kept = 0
    for r in rows:
        note = r['status'] or 'in segment'
        print(f"chapter {r['start']:.3f}-{r['end']:.3f}  "
              f"source {r['source_start']:.3f}  {note}  {r['title']!r}")
        kept += 1
    print(f'{kept} chapters written to {args.out}')


if __name__ == '__main__':
    main()
