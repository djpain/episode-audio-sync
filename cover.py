#!/usr/bin/env python3
"""Copy the cover image stream of a media file into a folder.

Usage: cover.py SOURCE OUTDIR

Finds the first image stream with the attached_pic disposition (mjpeg or png),
copies one frame to OUTDIR/cover.<ext> without re-encoding and prints
<path><TAB><mimetype><TAB><filename>.  Exits 1 when the file has no cover.
"""
import json
import subprocess
import sys
from pathlib import Path

CODEC = {'mjpeg': ('.jpg', 'image/jpeg', 'cover.jpg'),
         'png': ('.png', 'image/png', 'cover.png')}


def main():
    if len(sys.argv) != 3:
        sys.exit('usage: cover.py SOURCE OUTDIR')
    src, outdir = sys.argv[1], Path(sys.argv[2])
    r = subprocess.run(['ffprobe', '-v', 'error', '-show_streams', '-of',
                        'json', src], capture_output=True, text=True)
    if r.returncode:
        sys.exit(f'ffprobe failed: {src}\n{r.stderr.strip()}')
    pic = None
    for s in json.loads(r.stdout).get('streams', []):
        if (s.get('disposition') or {}).get('attached_pic') == 1 \
                and s.get('codec_name') in CODEC:
            pic = s
            break
    if pic is None:
        sys.exit(f'no cover image stream in {src}')
    ext, mime, default_name = CODEC[pic['codec_name']]
    outdir.mkdir(parents=True, exist_ok=True)
    out = outdir / f'cover{ext}'
    r = subprocess.run(['ffmpeg', '-v', 'error', '-nostdin', '-y', '-i', src,
                        '-map', f"0:{pic['index']}", '-frames:v', '1',
                        '-c', 'copy', str(out)],
                       capture_output=True, text=True)
    if r.returncode or not out.exists():
        sys.exit(f'cover copy failed: {r.stderr.strip()}')
    name = (pic.get('tags') or {}).get('filename') or default_name
    print(f'{out}\t{mime}\t{name}')


if __name__ == '__main__':
    main()
