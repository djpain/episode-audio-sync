"""A gap in a synced track is silent: the target's own sound never goes into it."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
SR = 48000


def write_flac(path, x):
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'f32le', '-ar', str(SR), '-ac', '2', '-i', '-', '-c:a', 'flac',
                    str(path)], input=np.repeat(x[:, None], 2, 1).astype(np.float32).tobytes(), check=True)


def read(path):
    raw = subprocess.run(['ffmpeg', '-v', 'error', '-i', str(path), '-f', 'f32le', '-ac', '2', '-'],
                         check=True, capture_output=True).stdout
    return np.frombuffer(raw, np.float32).reshape(-1, 2)


@unittest.skipUnless(shutil.which('ffmpeg'), 'missing ffmpeg')
@unittest.skipUnless((ROOT / 'vendor/autosync/AutoSync/autosync.py').is_file(), 'missing AutoSync checkout')
class SilentGapTest(unittest.TestCase):
    def test_gaps_are_silent_and_timing_is_kept(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            rng = np.random.default_rng(1)
            disc = rng.uniform(-.3, .3, 10 * SR)
            write_flac(d / 'disc.flac', disc)
            write_flac(d / 'capture.flac', rng.uniform(-.002, .002, 10 * SR))   # hiss
            piece = lambda a, b: dict(kind='audio', target_start=a, target_end=b, source_start=a, speed=1.0)
            plan = dict(audio=str(d / 'disc.flac'), audio_stream=0, reference=str(d / 'capture.flac'), reference_stream=0,
                        duration=10.0, segments=[dict(kind='reference', target_start=0.0, target_end=.5), piece(.5, 4),
                                                 dict(kind='reference', target_start=4.0, target_end=4.5), piece(4.5, 9.5),
                                                 dict(kind='reference', target_start=9.5, target_end=10.0)])
            text = json.dumps(plan)
            (d / 'plan.json').write_text(text)
            cp = subprocess.run([str(ROOT / 'bin/autosync'), '--render-plan', str(d / 'plan.json'), '--reference-fallback',
                                 '--bit-depth', '16'], capture_output=True, text=True,
                                env={**os.environ, 'AUTOSYNC_PY': sys.executable})
            self.assertEqual(cp.returncode, 0, cp.stdout + cp.stderr)
            out = read(d / 'synced.flac')
            self.assertEqual(len(out), 10 * SR)
            for a, b in ((0, .5), (4, 4.5), (9.5, 10)):
                part = out[int((a + .02) * SR):int((b - .02) * SR)]
                self.assertLess(np.abs(part).max(), 1e-4, f'sound in the gap at {a} s')      # 16-bit dither only
            for a, b in ((.6, 3.9), (4.6, 9.4)):
                i, j = int(a * SR), int(b * SR)
                self.assertLess(np.abs(out[i:j, 0] - disc[i:j]).max(), 1e-3)
            self.assertEqual((d / 'plan.json').read_text(), text)


if __name__ == '__main__':
    unittest.main()
