#!/usr/bin/env python3
"""Tests for bit_depth.py effective-precision classification.

Run with the AutoSync Python (needs numpy):
  ~/src/AutoSync/AutoSync/.venv/bin/python -m unittest discover -s tests -v
"""
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
try:
    import bit_depth  # noqa: F401
except ImportError as exc:
    SKIP = str(exc)
else:
    SKIP = ''


def make(path, *args):
    subprocess.run(['ffmpeg', '-v', 'error', '-y', *args, str(path)], check=True)


@unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'),
                     'needs ffmpeg and ffprobe')
@unittest.skipIf(SKIP, f'numpy not available: {SKIP}')
class BitDepthTest(unittest.TestCase):
    SINE = ['-f', 'lavfi', '-i', 'sine=frequency=440:sample_rate=48000:duration=1']

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.td = Path(self._tmp.name)
        make(self.td / 'target_audio.mka', *self.SINE, '-ac', '2',
             '-c:a', 'pcm_s16le')

    def tearDown(self):
        self._tmp.cleanup()

    def run_scan(self, labels, sources=None):
        # sources: label -> (source file, audio-relative index); default the
        # extract itself (FLAC, so the measured rule applies).
        lines = []
        for label in labels:
            src, idx = (sources or {}).get(label, (self.td / f'{label}.mka', 0))
            lines.append(f'{src}\t{label}\t{idx}\tdesc\t\t\n')
        (self.td / 'streams.tsv').write_text(''.join(lines))
        return subprocess.run([sys.executable, str(ROOT / 'bit_depth.py'), str(self.td)],
                              capture_output=True, text=True)

    def test_classifies_aligned_and_full_precision(self):
        # Plain 16-bit FLAC.
        make(self.td / 'a16.mka', *self.SINE, '-ac', '2', '-c:a', 'flac', '-sample_fmt', 's16')
        # 24-bit FLAC with real low-byte content.
        make(self.td / 'a24.mka', *self.SINE, '-ac', '2', '-c:a', 'flac', '-sample_fmt', 's32')
        # 24-bit container (metadata says 24) but 16-bit aligned data.
        make(self.td / 'a16pad.mka', '-i', str(self.td / 'a16.mka'), '-c:a', 'flac',
             '-sample_fmt', 's32')
        r = self.run_scan(['a16', 'a24', 'a16pad'])
        self.assertEqual(r.returncode, 0, r.stderr)
        got = dict(line.split('\t') for line in
                   (self.td / 'bit_depth.tsv').read_text().splitlines())
        self.assertEqual(got, {'a16': '16', 'a24': '24', 'a16pad': '16'})

    def test_lossy_source_is_16_even_with_full_precision_extract(self):
        make(self.td / 'source_aac.mka', *self.SINE, '-ac', '2', '-c:a', 'aac', '-b:a', '128k')
        # Extracting AAC to 24-bit FLAC fills the low byte; the source is lossy.
        make(self.td / 'aac_label.mka', '-i', str(self.td / 'source_aac.mka'),
             '-c:a', 'flac', '-sample_fmt', 's32')
        r = self.run_scan(['aac_label'],
                          {'aac_label': (self.td / 'source_aac.mka', 0)})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual((self.td / 'bit_depth.tsv').read_text(), 'aac_label\t16\n')

    def test_24_bit_target_keeps_every_label_24(self):
        make(self.td / 'a16.mka', *self.SINE, '-ac', '2', '-c:a', 'flac', '-sample_fmt', 's16')
        make(self.td / 'target_audio.mka', *self.SINE, '-ac', '2', '-c:a', 'flac',
             '-sample_fmt', 's32')
        r = self.run_scan(['a16'])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual((self.td / 'bit_depth.tsv').read_text(), 'a16\t24\n')

    def test_undecodable_or_empty_file_fails(self):
        (self.td / 'broken.mka').write_bytes(b'')
        r = self.run_scan(['broken'])
        self.assertNotEqual(r.returncode, 0)
        self.assertIn('ERROR:', r.stderr)
        self.assertFalse((self.td / 'bit_depth.tsv').exists())


if __name__ == '__main__':
    unittest.main()
