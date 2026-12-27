#!/usr/bin/env python3
"""Classify each work extract by its effective sample precision.

Usage: bit_depth.py WORKDIR

Every label in WORKDIR/streams.tsv (columns: source path, label, audio-relative
index) is marked 16 when:
- its original source stream is lossy (AAC, AC3, MP3, Opus, Vorbis, plain
  DTS); decoded lossy audio has no meaningful precision below 16 bits; or
- its extract WORKDIR/<label>.mka has a zero low byte in every decoded 24-bit
  sample of every channel, and WORKDIR/target_audio.mka is also 16-bit aligned
  (reference-fill sections come from the target).
Otherwise the label is marked 24. A target whose audio uses the low byte keeps
every label at 24-bit. Writes WORKDIR/bit_depth.tsv (label<TAB>16|24). The
low-byte check measures the decoded signal; container metadata such as
bits_per_raw_sample is not used.

Needs numpy: run it with the project Python (`uv run python bit_depth.py WORKDIR`).
"""
import argparse
import json
import subprocess
import sys
from pathlib import Path

import numpy as np

LOSSY_CODECS = {'aac', 'ac3', 'eac3', 'mp3', 'mp2', 'opus', 'vorbis'}


def source_format(path, index):
    """codec_name and profile of audio stream a:<index> in the source file."""
    out = subprocess.run(
        ['ffprobe', '-v', 'error', '-select_streams', f'a:{index}',
         '-show_entries', 'stream=codec_name,profile', '-of', 'json', str(path)],
        capture_output=True, text=True)
    if out.returncode:
        raise RuntimeError(f'ffprobe failed: {path}\n{out.stderr[-400:]}')
    streams = json.loads(out.stdout or '{}').get('streams') or []
    if not streams:
        raise RuntimeError(f'no audio stream a:{index} in {path}')
    return streams[0].get('codec_name', ''), streams[0].get('profile', '')


def is_lossy(codec, profile):
    return codec in LOSSY_CODECS or (codec == 'dts' and (profile or '') != 'DTS-HD MA')


def channels_of(path):
    out = subprocess.run(
        ['ffprobe', '-v', 'error', '-select_streams', 'a:0',
         '-show_entries', 'stream=channels', '-of', 'default=nw=1:nk=1', str(path)],
        capture_output=True, text=True)
    if out.returncode:
        raise RuntimeError(f'ffprobe failed: {path}\n{out.stderr[-400:]}')
    return int(out.stdout.strip())


def low_byte_used(path, channels):
    """True if any sample low byte is non-zero. The full stream must decode."""
    proc = subprocess.Popen(
        ['ffmpeg', '-v', 'error', '-nostdin', '-i', str(path), '-map', '0:a:0',
         '-vn', '-c:a', 'pcm_s24le', '-f', 's24le', '-'],
        stdout=subprocess.PIPE)
    frame = 3 * channels
    chunk_size = (8 * 1024 * 1024 // frame) * frame
    carry = b''
    frames = 0
    used = False
    try:
        while True:
            chunk = proc.stdout.read(chunk_size)
            if not chunk:
                break
            if carry:
                chunk = carry + chunk
                carry = b''
            rem = len(chunk) % frame
            if rem:
                carry = chunk[-rem:]
                chunk = chunk[:-rem]
            if not chunk:
                continue
            low = np.frombuffer(chunk, dtype=np.uint8).reshape(-1, frame)[:, 0::3]
            frames += low.shape[0]
            if not used and np.any(low):
                used = True
    finally:
        proc.stdout.close()
    rc = proc.wait()
    if rc != 0:
        raise RuntimeError(f'ffmpeg decode failed ({rc}): {path}')
    if frames == 0 or carry:
        raise RuntimeError(f'incomplete or empty decode: {path}')
    return used


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('workdir')
    args = ap.parse_args()
    workdir = Path(args.workdir)
    labels = []
    sources = {}
    for line in (workdir / 'streams.tsv').read_text().splitlines():
        cols = line.split('\t')
        if len(cols) >= 2 and cols[1]:
            label = cols[1]
            labels.append(label)
            idx = int(cols[2]) if len(cols) > 2 and cols[2].strip() else 0
            sources[label] = (cols[0], idx)
    if not labels:
        raise SystemExit('no audio labels in streams.tsv')
    target = workdir / 'target_audio.mka'
    if not target.is_file():
        raise SystemExit(f'missing target audio: {target}')
    target_used = low_byte_used(target, channels_of(target))
    rows = []
    for label in labels:
        path = workdir / f'{label}.mka'
        if not path.is_file():
            raise SystemExit(f'missing extract: {path}')
        if target_used:
            bits, why = 24, 'target audio uses the low byte'
        else:
            codec, profile = source_format(*sources[label])
            if is_lossy(codec, profile):
                bits, why = 16, f'lossy source ({codec})'
            else:
                used = low_byte_used(path, channels_of(path))
                bits, why = (24, 'measured') if used else (16, 'measured')
        rows.append(f'{label}\t{bits}')
        print(f'{label}: {bits}-bit effective ({why})')
    (workdir / 'bit_depth.tsv').write_text('\n'.join(rows) + '\n')


if __name__ == '__main__':
    try:
        main()
    except (RuntimeError, OSError, ValueError) as exc:
        print(f'ERROR: {exc}', file=sys.stderr)
        sys.exit(1)
