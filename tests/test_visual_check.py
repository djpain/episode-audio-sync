#!/usr/bin/env python3
"""Test for visual_check.py review clips (needs ffmpeg with libass)."""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import visual_check as vc  # noqa: E402

ASS = """[Script Info]
PlayResX: 320
PlayResY: 240

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, Alignment
Style: d,Sans,60,&H00FFFFFF,5

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:12.00,0:00:14.00,d,,0,0,0,,{\\p1}m 0 0 l 200 0 200 100 0 100
"""


@unittest.skipUnless(shutil.which('ffmpeg'), 'missing ffmpeg')
class ClipTest(unittest.TestCase):
    def test_clip_shows_the_cues_of_its_own_time(self):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            (td / 's.ass').write_text(ASS)
            src = td / 'v.mkv'
            subprocess.run(
                ['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=black:s=320x240:r=10:d=20',
                 '-f', 'lavfi', '-i', 'sine=duration=20', '-i', str(td / 's.ass'),
                 '-map', '0', '-map', '1', '-map', '2', '-c:v', 'mpeg4', '-c:a', 'flac',
                 '-c:s', 'copy', str(src)], check=True)
            # clip covers 10-16 s: the cue must show at 2-4 s of the clip
            out = vc.clip(src, 0, 13.0, td, td, dict(os.environ), pre=3.0, post=3.0)
            raw = subprocess.run(
                ['ffmpeg', '-v', 'error', '-i', str(out), '-vf', 'fps=10,scale=1:1,format=gray',
                 '-f', 'rawvideo', '-'], capture_output=True, check=True).stdout
            self.assertAlmostEqual(len(raw), 60, delta=3)       # 6 s at 10 fps
            lit = [i / 10 for i, v in enumerate(raw) if v > 40]
            self.assertTrue(lit, 'no subtitle in the clip')
            self.assertAlmostEqual(lit[0], 2.0, delta=0.2)
            self.assertAlmostEqual(lit[-1], 3.9, delta=0.2)
            starts = subprocess.run(
                ['ffprobe', '-v', 'error', '-show_entries', 'stream=start_time',
                 '-of', 'csv=p=0', str(out)], capture_output=True, text=True).stdout.split()
            self.assertEqual(len(starts), 2)
            for s in starts:
                self.assertAlmostEqual(float(s.strip(',')), 0.0, delta=0.15)


if __name__ == '__main__':
    unittest.main()
