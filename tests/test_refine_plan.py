#!/usr/bin/env python3
"""Tests for refine_plan.py segment fitting and splitting.

Run with the AutoSync Python (needs numpy and scipy):
  ~/src/AutoSync/AutoSync/.venv/bin/python -m unittest discover -s tests -v
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
try:
    import refine_plan as rp
except ImportError as exc:  # numpy/scipy missing in this interpreter
    rp = None
    SKIP = str(exc)
else:
    SKIP = ''


@unittest.skipIf(rp is None, f'numpy/scipy not available: {SKIP}')
class RefineTest(unittest.TestCase):
    def test_constant_lag_fit(self):
        seg = {'kind': 'audio', 'target_start': 0.0, 'target_end': 40.0,
               'source_start': 100.0, 'speed': 1.0}
        pts = [(t, 0.010) for t in range(2, 39)]
        notes = []
        out = rp.refine_segment(seg, pts, notes)
        self.assertEqual(len(out), 1)
        self.assertAlmostEqual(out[0]['source_start'], 100.01, places=4)
        self.assertAlmostEqual(out[0]['speed'], 1.0, places=6)

    def test_speed_drift_fit(self):
        seg = {'kind': 'audio', 'target_start': 0.0, 'target_end': 40.0,
               'source_start': 100.0, 'speed': 1.0}
        # Lag grows by k per second: new speed must become 1 + k.
        k = 0.001
        pts = [(t, k * t) for t in range(2, 39)]
        notes = []
        out = rp.refine_segment(seg, pts, notes)
        self.assertEqual(len(out), 1)
        self.assertAlmostEqual(out[0]['speed'], 1.001, places=5)
        self.assertAlmostEqual(out[0]['source_start'], 100.0, places=3)

    def test_split_advances_source_for_right_child(self):
        seg = {'kind': 'audio', 'target_start': 0.0, 'target_end': 40.0,
               'source_start': 100.0, 'speed': 1.0}
        pts = ([(t, 0.0) for t in range(2, 18)]
               + [(t, 0.1) for t in range(22, 39)])
        notes = []
        out = rp.refine_segment(seg, pts, notes)
        self.assertEqual(len(out), 2)
        left, right = out
        split = right['target_start']
        self.assertTrue(15 < split < 25, split)
        self.assertAlmostEqual(left['source_start'], 100.0, places=3)
        # Right child must map to parent's source position at the split plus
        # the measured +0.1 s lag, not reset to the parent's start.
        self.assertAlmostEqual(right['source_start'], 100.0 + split + 0.1, places=2)
        self.assertAlmostEqual(left['target_end'], split, places=6)


if __name__ == '__main__':
    unittest.main()
