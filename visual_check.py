#!/usr/bin/env python3
"""Build visual-check previews for a muxed episode MKV.

Usage: visual_check.py OUT.mkv OUTDIR [--subs 0,1] [--clips]

Writes into OUTDIR:
  sheet_s<si>.png        contact sheet of frames with burned-in subtitles
  strip_s<si>_<t>.png    audio waveform + subtitle cue spans around a boundary
  clips/clip_s<si>_<t>.mkv  (optional, --clips) short burned-sub review clips

Uses the MKV's own font attachments via an isolated fontconfig so the render
matches what a player sees. Needs ffmpeg/ffprobe on PATH and Pillow.
"""
import argparse
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw

BOUNDARIES = (605.728, 1242.278, 1333.778)


def run(cmd, **kw):
    r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, **kw)
    if r.returncode:
        sys.stderr.write(r.stderr[-2000:])
        raise SystemExit(f'command failed: {" ".join(map(str, cmd))}')
    return r


def probe(out):
    r = run(['ffprobe', '-v', 'error', '-show_entries',
             'format=duration:stream=index,codec_type:stream_tags=title,language',
             '-of', 'json', str(out)])
    import json
    d = json.loads(r.stdout)
    dur = float(d['format']['duration'])
    subs = [s for s in d['streams'] if s.get('codec_type') == 'subtitle']
    return dur, subs


def secs(s):
    h, m, rest = s.strip().split(':')
    return int(h) * 3600 + int(m) * 60 + float(rest)


def extract_subs(out, tmp, si):
    p = Path(tmp) / f's{si}.ass'
    run(['ffmpeg', '-v', 'error', '-y', '-i', str(out), '-map', f'0:s:{si}', '-c', 'copy', str(p)])
    cues = []
    for line in p.read_text(encoding='utf-8-sig', errors='replace').splitlines():
        if line.startswith('Dialogue:'):
            parts = line.split(':', 1)[1].split(',', 9)
            if len(parts) == 10:
                cues.append((secs(parts[1]), secs(parts[2])))
    return cues


def font_env(out, tmp):
    att = Path(tmp) / 'attach'
    att.mkdir()
    subprocess.run(['ffmpeg', '-v', 'error', '-dump_attachment:t', '', '-i', str(out),
                    '-t', '0', '-f', 'null', '-'], cwd=att, check=False)
    conf = Path(tmp) / 'fc.conf'
    conf.write_text(
        '<?xml version="1.0"?>\n<!DOCTYPE fontconfig SYSTEM "urn:fontconfig:fonts.dtd">\n'
        f'<fontconfig><dir>{att}</dir><cachedir>{tmp}/fc-cache</cachedir></fontconfig>\n')
    import os
    env = dict(os.environ, FONTCONFIG_FILE=str(conf))
    return env, len(list(att.iterdir()))


def frame(out, si, t, png, env):
    run(['ffmpeg', '-v', 'error', '-y', '-copyts', '-ss', f'{t:.3f}', '-i', str(out),
         '-vf', f'subtitles={out}:si={si},scale=640:-2', '-frames:v', '1', '-update', '1',
         str(png)], env=env)


def contact_sheet(out, si, cues, dur, outdir, tmp, env):
    picks = []
    for frac in (0.03, 0.12, 0.25, 0.38, 0.5, 0.62, 0.75, 0.88, 0.97):
        target = frac * dur
        c = min(cues, key=lambda c: abs((c[0] + 0.5 * min(c[1] - c[0], 0.6)) - target))
        picks.append(c)
    cells = []
    for i, (a, b) in enumerate(picks):
        t = a + min(0.35, max(0.0, (b - a) * 0.5))
        png = Path(tmp) / f'cell_{si}_{i}.png'
        frame(out, si, t, png, env)
        im = Image.open(png).convert('RGB')
        d = ImageDraw.Draw(im)
        d.rectangle([0, 0, 150, 18], fill=(0, 0, 0))
        d.text((3, 3), f'{t:8.2f}s  cue {a:.2f}-{b:.2f}', fill=(255, 255, 0))
        cells.append(im)
    w, h = cells[0].size
    cols, rows = 3, (len(cells) + 2) // 3
    sheet = Image.new('RGB', (w * cols, h * rows), (20, 20, 20))
    for i, im in enumerate(cells):
        sheet.paste(im, ((i % cols) * w, (i // cols) * h))
    p = outdir / f'sheet_s{si}.png'
    sheet.save(p)
    return p


def strip(out, si, cues, center, outdir, tmp, env, width=1400, height=200):
    t0, dur = max(0.0, center - 8.0), 16.0
    wave = Path(tmp) / f'wave_{si}_{center:.0f}.png'
    run(['ffmpeg', '-v', 'error', '-y', '-ss', f'{t0:.3f}', '-t', f'{dur:.3f}', '-i', str(out),
         '-filter_complex', f'[0:a:0]showwavespic=s={width}x{height}:colors=0x66ccff',
         '-frames:v', '1', '-update', '1', str(wave)])
    img = Image.open(wave).convert('RGBA')
    ov = Image.new('RGBA', img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)
    for a, b in cues:
        if b < t0 or a > t0 + dur:
            continue
        xa = max(0, (a - t0) / dur * width)
        xb = min(width, (b - t0) / dur * width)
        d.rectangle([xa, 0, xb, height], fill=(255, 180, 0, 70))
        d.line([xa, 0, xa, height], fill=(0, 255, 0, 255), width=2)
        d.line([xb, 0, xb, height], fill=(255, 60, 60, 255), width=2)
    img = Image.alpha_composite(img, ov).convert('RGB')
    d2 = ImageDraw.Draw(img)
    d2.rectangle([0, 0, 380, 16], fill=(0, 0, 0))
    d2.text((3, 2), f's{si}  {t0:.2f}-{t0+dur:.2f}s  green=start red=end', fill=(255, 255, 255))
    p = outdir / f'strip_s{si}_{int(center)}.png'
    img.save(p)
    return p


def clip(out, si, center, outdir, tmp, env, pre=6.0, post=10.0):
    t0 = max(0.0, center - pre)
    d = outdir / 'clips'
    d.mkdir(exist_ok=True)
    p = d / f'clip_s{si}_{int(center)}.mkv'
    # -copyts keeps episode times so the filter draws the right cues; the clip is
    # shifted back to 0 afterwards, by the same amount for picture and sound
    run(['ffmpeg', '-v', 'error', '-y', '-copyts', '-ss', f'{t0:.3f}', '-t', f'{pre+post:.1f}',
         '-i', str(out),
         '-vf', f'subtitles={out}:si={si},scale=480:-2,setpts=PTS-{t0:.3f}/TB',
         '-af', f'asetpts=PTS-{t0:.3f}/TB', '-sn', '-c:v', 'libx264', '-preset', 'veryfast',
         '-crf', '27', '-c:a', 'aac', '-b:a', '128k', str(p)], env=env)
    return p


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('out')
    ap.add_argument('outdir')
    ap.add_argument('--subs', default='all', help='comma list of subtitle stream ordinals (default all)')
    ap.add_argument('--clips', action='store_true', help='also write short burned-sub review clips')
    a = ap.parse_args()
    out = Path(a.out).resolve()
    outdir = Path(a.outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    dur, streams = probe(out)
    sids = list(range(len(streams))) if a.subs == 'all' else [int(x) for x in a.subs.split(',')]
    with tempfile.TemporaryDirectory() as tmp:
        env, nfonts = font_env(out, tmp)
        print(f'{out.name}: {dur:.3f}s, {len(streams)} subtitle tracks, {nfonts} attached fonts')
        for si in sids:
            cues = extract_subs(out, tmp, si)
            title = streams[si].get('tags', {}).get('title', '')
            print(f'sub {si} ({title}): {len(cues)} cues')
            print('  sheet:', contact_sheet(out, si, cues, dur, outdir, tmp, env))
            for c in BOUNDARIES:
                print('  strip:', strip(out, si, cues, c, outdir, tmp, env))
            if a.clips:
                for c in BOUNDARIES:
                    print('  clip :', clip(out, si, c, outdir, tmp, env))


if __name__ == '__main__':
    main()
