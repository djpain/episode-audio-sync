#!/usr/bin/env python3
"""Extract the subtitle stream and font attachments from a source file.

Usage: extract_subs.py SOURCE OUTDIR

The file must contain exactly one text subtitle stream (ass, ssa or subrip).
Writes OUTDIR/subtitle_src.<ext>, dumps attachment fonts to OUTDIR/fonts/,
writes OUTDIR/fonts.tsv (filename<TAB>mimetype) and OUTDIR/subtitle.meta
(title<TAB>language<TAB>ext). Exits 2 if there are no subtitle streams,
several subtitle streams, or an unsupported (bitmap) codec.
"""
import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

CODEC_EXT = {'ass': '.ass', 'ssa': '.ssa', 'subrip': '.srt'}
FONT_MIME = {'.ttf': 'application/x-truetype-font',
             '.ttc': 'application/x-truetype-font',
             '.otf': 'font/otf'}


def safe_name(name, fallback):
    name = str(name).replace('\\', '/').split('/')[-1]
    name = re.sub(r'[^A-Za-z0-9._-]+', '_', name).strip('._')
    return name or fallback


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('source')
    ap.add_argument('outdir')
    args = ap.parse_args()
    out = Path(args.outdir)
    out.mkdir(parents=True, exist_ok=True)
    r = subprocess.run(['ffprobe', '-v', 'error', '-show_streams', '-of', 'json',
                        args.source], capture_output=True, text=True)
    if r.returncode:
        sys.exit(f'ffprobe failed: {args.source}\n{r.stderr}')
    streams = json.loads(r.stdout).get('streams', [])
    subs = [s for s in streams if s.get('codec_type') == 'subtitle']
    if not subs:
        sys.exit(f'no subtitle streams in {args.source}')
    if len(subs) > 1:
        detail = ', '.join(f"{s.get('index')}:{s.get('codec_name')}:"
                           f"{(s.get('tags') or {}).get('language', '?')}:"
                           f"{(s.get('tags') or {}).get('title', '?')}" for s in subs)
        sys.exit(f'multiple subtitle streams ({detail}); extract one to a '
                 f'subtitle file and set subs to that file')
    s = subs[0]
    codec = s.get('codec_name', '')
    ext = CODEC_EXT.get(codec)
    if not ext:
        sys.exit(f'unsupported subtitle codec {codec!r} (need ass, ssa or subrip)')
    dst = out / f'subtitle_src{ext}'
    r = subprocess.run(['ffmpeg', '-v', 'error', '-nostdin', '-y', '-i',
                        args.source, '-map', f"0:{s['index']}", '-c', 'copy',
                        str(dst)], capture_output=True, text=True)
    if r.returncode or not dst.exists():
        sys.exit(f'subtitle extract failed: {r.stderr.strip()}')

    tags = s.get('tags') or {}
    title = ' '.join(str(tags.get('title', '')).split())
    lang = ' '.join(str(tags.get('language', '')).split())
    (out / 'subtitle.meta').write_text(f'{title}\t{lang}\t{ext}\n')

    fonts_dir = out / 'fonts'
    if fonts_dir.exists():
        for p in fonts_dir.iterdir():
            if p.is_file():
                p.unlink()
    atts = [st for st in streams if st.get('codec_type') == 'attachment']
    lines = []
    if atts:
        fonts_dir.mkdir(parents=True, exist_ok=True)
        # mkv containers: mkvextract reads attachments without scanning the
        # whole file (ffmpeg -dump_attachment has to demux the entire stream).
        mkv_atts = None
        if Path(args.source).suffix.lower() == '.mkv':
            r = subprocess.run(['mkvmerge', '-J', args.source], capture_output=True, text=True)
            if r.returncode == 0:
                try:
                    mkv_atts = json.loads(r.stdout).get('attachments') or None
                except ValueError:
                    mkv_atts = None
        used = set()
        # mkvextract needs the attachment id; look it up by file name, since
        # ffprobe and mkvmerge do not promise the same attachment order.
        mkv_by_name = {}
        for a in (mkv_atts or []):
            key = str(a.get('file_name') or '').strip().casefold()
            if key:
                mkv_by_name[key] = a
        for j, st in enumerate(atts):
            at = st.get('tags') or {}
            raw_name = at.get('filename') or st.get('codec_name') or ''
            name = safe_name(raw_name, f'attachment_{j}.ttf')
            if name in used:
                stem, dot, suffix = name.rpartition('.')
                name = f'{stem}_{j}{dot}{suffix}' if dot else f'{name}_{j}'
            used.add(name)
            fdst = fonts_dir / name
            ma = mkv_by_name.get(str(raw_name).strip().casefold())
            if ma is not None:
                aid = ma.get('id', j + 1)
                r = subprocess.run(['mkvextract', args.source, 'attachments',
                                    f'{aid}:{fdst}'], capture_output=True, text=True)
                mime = str(ma.get('content_type') or '')
            else:
                r = subprocess.run(['ffmpeg', '-v', 'error', '-nostdin', '-y',
                                    f'-dump_attachment:t:{j}', str(fdst), '-i',
                                    args.source, '-map', '0', '-c', 'copy', '-f', 'null', '-'],
                                   capture_output=True, text=True)
                mime = str(at.get('mimetype') or '')
            if r.returncode or not fdst.exists():
                sys.exit(f'font attachment dump failed: {name}: {r.stderr.strip()}')
            mime = mime or FONT_MIME.get(fdst.suffix.lower(), '')
            if not mime:
                mime = 'application/octet-stream'
            lines.append(f'{name}\t{mime}\n')
    (out / 'fonts.tsv').write_text(''.join(lines))
    print(f'{ext} {title!r} {lang!r} fonts={len(lines)}')


if __name__ == '__main__':
    main()
