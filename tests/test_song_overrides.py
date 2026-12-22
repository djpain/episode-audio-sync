#!/usr/bin/env python3
"""Unit tests for song_overrides.py. Run: python3 -m unittest discover -s tests -v"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import song_overrides as so  # noqa: E402


class SongOverridesTest(unittest.TestCase):
    def test_fit_lag_recovers_line(self):
        pts = [(100.0, -1.7), (200.0, -1.6), (300.0, -1.5)]
        slope, intercept = so.fit_lag(pts)
        self.assertAlmostEqual(slope, 0.001, places=6)
        self.assertAlmostEqual(intercept, -1.8, places=3)

    def test_fit_lag_needs_three_points(self):
        with self.assertRaises(ValueError):
            so.fit_lag([(1.0, 0.0), (2.0, 0.0)])

    def test_map_time(self):
        self.assertAlmostEqual(so.map_time(100.0, 0.001, -1.8), 98.3, places=3)

    def test_build_overrides_pairs_and_maps(self):
        this = [dict(start=10.0, end=12.0, style='Kanji Karaoke op',
                     text='{\\pos(1,2)}Hello world')]
        ref = [dict(start=12.0, end=14.0, style='Kanji Karaoke op',
                    text='Hello world')]
        ov = so.build_overrides(this, ref, 0.0, -2.0)
        self.assertEqual(ov, [dict(style='Kanji Karaoke op', text='Hello world',
                                   old_start=10.0, start=10.0, end=12.0)])

    def test_build_overrides_count_mismatch(self):
        this = [dict(start=1.0, end=2.0, style='Kanji Karaoke op', text='Hello')]
        ref = []
        with self.assertRaisesRegex(ValueError, 'count mismatch'):
            so.build_overrides(this, ref, 0.0, 0.0)

    def test_build_overrides_text_mismatch(self):
        this = [dict(start=1.0, end=2.0, style='Kanji Karaoke op', text='Hello there')]
        ref = [dict(start=1.0, end=2.0, style='Kanji Karaoke op', text='Something else')]
        with self.assertRaisesRegex(ValueError, 'text mismatch'):
            so.build_overrides(this, ref, 0.0, 0.0)


if __name__ == '__main__':
    unittest.main()
