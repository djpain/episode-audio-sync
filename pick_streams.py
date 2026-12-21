#!/usr/bin/env python3
"""Pick audio streams from a source file for syncing.

Usage: pick_streams.py PREFIX FILE

Prints TSV rows: src<TAB>label<TAB>audio_index<TAB>title
audio_index is relative to the file's audio streams (AutoSync's convention).
Every audio stream is kept, except AC-3/E-AC-3 streams when another audio
stream exists. Labels start with PREFIX, for example src2_dts_2ch.
Exit 1 when no usable stream is found.
"""
import json
import re
import subprocess
import sys

CH_LAYOUT = {1: '1.0', 2: '2.0', 6: '5.1', 7: '6.1', 8: '7.1'}


def probe(path):
    r = subprocess.run(['ffprobe', '-v', 'error', '-select_streams', 'a',
                        '-show_entries', 'stream=index,codec_name,profile,channels,channel_layout',
                        '-of', 'json', path], capture_output=True, text=True)
    if r.returncode:
        sys.exit(f'ffprobe failed: {path}\n{r.stderr}')
    return json.loads(r.stdout).get('streams', [])


def main():
    if len(sys.argv) != 3:
        sys.exit('usage: pick_streams.py PREFIX FILE')
    prefix, path = sys.argv[1], sys.argv[2]
    if not re.fullmatch(r'[A-Za-z0-9]+', prefix):
        sys.exit(f'bad prefix: {prefix!r} (letters and digits only)')
    streams = probe(path)
    if not streams:
        sys.exit(f'no audio streams in {path}')
    keep = [i for i, s in enumerate(streams)
            if s.get('codec_name') not in ('ac3', 'eac3')]
    if not keep:
        keep = list(range(len(streams)))
    used = {}
    rows = []
    for i in keep:
        s = streams[i]
        ch = s.get('channels', 0)
        layout = s.get('channel_layout') or CH_LAYOUT.get(ch, f'{ch}ch')
        codec = s.get('codec_name', 'audio')
        label = f'{prefix}_{codec}_{ch}ch'
        used[label] = used.get(label, 0) + 1
        if used[label] > 1:
            label = f'{label}_{used[label]}'
        rows.append((label, i, f'{prefix} {codec.upper()} {layout}'))
    for label, idx, title in rows:
        print('\t'.join([path, label, str(idx), title]))


if __name__ == '__main__':
    main()
