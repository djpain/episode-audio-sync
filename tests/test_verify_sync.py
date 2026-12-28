#!/usr/bin/env python3
"""Tests for verify_sync.py on short synthetic tracks (needs ffmpeg)."""
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
SR = 16000


def write_wav(path, samples):
    with wave.open(str(path), 'wb') as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes((samples * 8000).astype('<i2').tobytes())


@unittest.skipUnless(shutil.which('ffmpeg'), 'missing ffmpeg')
class SyncedLengthTest(unittest.TestCase):
    def verify(self, synced_seconds, target_seconds=60):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        work = Path(td.name)
        noise = np.random.default_rng(1).uniform(-1, 1, SR * 70)
        write_wav(work / 'target_audio.mka', noise[:int(SR * target_seconds)])
        fix = work / 'fix_src1'
        fix.mkdir()
        write_wav(fix / 'synced.flac', noise[:int(SR * synced_seconds)])
        (fix / 'plan.json').write_text(json.dumps({'segments': [
            {'kind': 'audio', 'target_start': 0.0, 'target_end': 60.0,
             'source_start': 0.0, 'speed': 1.0}]}))
        cp = subprocess.run([sys.executable, str(ROOT / 'verify_sync.py'), str(work)],
                            capture_output=True, text=True)
        return cp, json.loads((work / 'verify.json').read_text())

    def test_track_that_ends_early_fails(self):
        cp, result = self.verify(45)
        self.assertEqual(cp.returncode, 1, cp.stdout + cp.stderr)
        self.assertFalse(result['ok'])
        self.assertIn('ends 15.00s before the target', cp.stdout)

    def test_full_length_track_passes(self):
        cp, result = self.verify(60)
        self.assertEqual(cp.returncode, 0, cp.stdout + cp.stderr)
        self.assertTrue(result['ok'])

    def test_small_length_difference_passes(self):
        cp, _ = self.verify(59.8)
        self.assertEqual(cp.returncode, 0, cp.stdout + cp.stderr)


if __name__ == '__main__':
    unittest.main()
