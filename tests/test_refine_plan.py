#!/usr/bin/env python3
"""Tests for refine_plan.py segment fitting and splitting.

Run with the project Python (needs numpy and scipy):
  uv run python -m unittest discover -s tests -v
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


@unittest.skipIf(rp is None, f'numpy/scipy not available: {SKIP}')
class SourceStartsLateTest(unittest.TestCase):
    """A correction that needs audio from before the source file begins."""
    SEG = {'kind': 'audio', 'target_start': 0.0, 'target_end': 100.0,
           'source_start': 0.0, 'speed': 1.0}

    def refine(self, lag, seg=None):
        pts = [(t, lag) for t in range(2, 99)]
        return rp.refine_segment(dict(seg or self.SEG), pts, [])

    def test_correction_is_kept_and_the_gap_uses_target_audio(self):
        gap, audio = self.refine(-0.040)
        self.assertEqual(gap['kind'], 'reference')
        self.assertAlmostEqual(gap['target_start'], 0.0)
        self.assertAlmostEqual(gap['target_end'], 0.040, places=6)
        self.assertEqual(audio['source_start'], 0.0)
        self.assertEqual(audio['target_start'], gap['target_end'])
        self.assertEqual(audio['target_end'], 100.0)

    def test_tiny_shift_adds_no_sliver(self):
        out = self.refine(-0.003)
        self.assertEqual([s['kind'] for s in out], ['audio'])
        self.assertEqual((out[0]['target_start'], out[0]['source_start']), (0.0, 0.0))

    def test_gap_joins_the_reference_before_it(self):
        lead = {'kind': 'reference', 'target_start': 0.0, 'target_end': 5.0,
                'reason': 'source starts late'}
        seg = dict(self.SEG, target_start=5.0)
        segs = rp.join_references([lead] + self.refine(-0.040, seg))
        self.assertEqual([s['kind'] for s in segs], ['reference', 'audio'])
        self.assertAlmostEqual(segs[0]['target_end'], 5.040, places=6)
        self.assertEqual(segs[1]['target_start'], segs[0]['target_end'])
        self.assertEqual(lead['target_end'], 5.0)      # input not modified

    def test_verified_insert_is_not_joined(self):
        lead = {'kind': 'reference', 'target_start': 0.0, 'target_end': 5.0,
                'verified_insert': True}
        gap = {'kind': 'reference', 'target_start': 5.0, 'target_end': 5.04}
        self.assertEqual(rp.join_references([lead, gap]), [lead, gap])


if __name__ == '__main__':
    unittest.main()
