#!/usr/bin/env python3
"""Unit tests for contact_sheet.py pure time helpers."""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import contact_sheet as cs  # noqa: E402


class WindowTimesTest(unittest.TestCase):
    def test_basic_window(self):
        self.assertEqual(cs.window_times(0, 1, 0.5), [0.0, 0.5, 1.0])
        self.assertEqual(cs.window_times(0, 1, 0.25), [0.0, 0.25, 0.5, 0.75, 1.0])

    def test_single_point_and_rounding(self):
        self.assertEqual(cs.window_times(1.0, 1.0, 0.1), [1.0])
        self.assertEqual(cs.window_times(298.5, 298.7, 0.1), [298.5, 298.6, 298.7])

    def test_invalid_args(self):
        with self.assertRaises(ValueError):
            cs.window_times(2, 1, 0.1)
        with self.assertRaises(ValueError):
            cs.window_times(0, 1, 0)


class EdgeTimesTest(unittest.TestCase):
    def test_eleven_before_start_and_eleven_after_end(self):
        ts = cs.edge_times(420.75, 425.15)
        self.assertEqual(len(ts), 22)
        self.assertEqual(ts[0], 420.15)
        self.assertEqual(ts[10], 421.15)
        self.assertEqual(ts[11], 424.65)
        self.assertEqual(ts[21], 425.65)

    def test_spacing_is_point_one(self):
        ts = cs.edge_times(100.0, 105.0)
        self.assertTrue(all(abs((ts[i + 1] - ts[i]) - 0.1) < 1e-6 for i in range(10)))
        self.assertTrue(all(abs((ts[i + 1] - ts[i]) - 0.1) < 1e-6 for i in range(11, 21)))


if __name__ == '__main__':
    unittest.main()
