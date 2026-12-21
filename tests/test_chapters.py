#!/usr/bin/env python3
"""Unit tests for retime_chapters.py / Mapper.map_point."""
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import retime_subs as rs  # noqa: E402
import retime_chapters as rc  # noqa: E402

PLAN = {
    'duration': 30.0,
    'segments': [
        {'kind': 'audio', 'target_start': 0.0, 'target_end': 10.0,
         'source_start': 4.0, 'speed': 1.0},
        {'kind': 'audio', 'target_start': 10.0, 'target_end': 20.0,
         'source_start': 16.0, 'speed': 1.0},
        {'kind': 'audio', 'target_start': 20.0, 'target_end': 30.0,
         'source_start': 26.0, 'speed': 0.999},
    ],
}

# Source ranges: 4-14, 16-26, 26-35.99; removed gap 14-16 maps to target 10.
CHAPTERS = [
    {'start_time': '0.000000', 'end_time': '9.000000', 'tags': {'title': 'Alpha'}},
    {'start_time': '9.000000', 'end_time': '15.000000', 'tags': {'title': 'In gap'}},
    {'start_time': '17.000000', 'end_time': '28.000000', 'tags': {'title': 'Gamma'}},
]


class MapPointTest(unittest.TestCase):
    def setUp(self):
        self.m = rs.Mapper(PLAN)

    def test_point_inside_segment_maps_with_offset(self):
        self.assertEqual(self.m.map_point(5.0), (1.0, None))

    def test_point_in_removed_span_snaps_to_join(self):
        t, status = self.m.map_point(15.0)
        self.assertAlmostEqual(t, 10.0, places=6)
        self.assertIn('snapped', status)

    def test_point_before_source_clamps_to_target_start(self):
        t, status = self.m.map_point(1.0)
        self.assertAlmostEqual(t, 0.0, places=6)
        self.assertIn('before', status)

    def test_point_after_source_clamps_to_target_end(self):
        t, status = self.m.map_point(40.0)
        self.assertAlmostEqual(t, 30.0, places=6)
        self.assertIn('after', status)

    def test_strict_mapper_still_rejects_overlap(self):
        bad = {'segments': PLAN['segments'] + [
            {'kind': 'audio', 'target_start': 30.0, 'target_end': 31.0,
             'source_start': 35.0, 'speed': 1.0}]}
        # last seg already ends at 35.99, so 35.0 overlaps it
        with self.assertRaises(ValueError):
            rs.Mapper(bad)


class ChaptersTest(unittest.TestCase):
    def setUp(self):
        self.m = rs.Mapper(PLAN, strict=False)

    def test_first_starts_at_zero_last_ends_at_duration(self):
        rows = rc.retime_chapters(CHAPTERS[:1] + CHAPTERS[2:], self.m, 30.0)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]['start'], 0.0)
        self.assertEqual(rows[0]['title'], 'Alpha')
        self.assertAlmostEqual(rows[-1]['end'], 30.0, places=6)

    def test_chapter_in_removed_span_snaps(self):
        rows = rc.retime_chapters(CHAPTERS, self.m, 30.0)
        # chapter 2 (source 9.0) is inside target segment 1 -> target 5.0
        # chapter 3 (source 17.0) -> target 10 + 1.0 = 11.0
        self.assertAlmostEqual(rows[1]['start'], 5.0, places=6)
        self.assertAlmostEqual(rows[2]['start'], 11.0, places=6)
        # ends follow next starts
        self.assertAlmostEqual(rows[0]['end'], 5.0, places=6)
        self.assertAlmostEqual(rows[1]['end'], 11.0, places=6)

    def test_removed_span_point_snaps_to_next_join(self):
        ch = [{'start_time': '0.0', 'end_time': '9.0', 'tags': {'title': 'a'}},
              {'start_time': '15.0', 'end_time': '20.0', 'tags': {'title': 'b'}}]
        rows = rc.retime_chapters(ch, self.m, 30.0)
        self.assertAlmostEqual(rows[1]['start'], 10.0, places=6)
        self.assertIn('snapped', rows[1]['status'])

    def test_ffmeta_format_and_escape(self):
        rows = rc.retime_chapters(CHAPTERS[:1], self.m, 30.0)
        rows[0]['title'] = 'Part A; x=1'
        text = rc.render_ffmeta(rows)
        self.assertTrue(text.startswith(';FFMETADATA1\n'))
        self.assertIn('[CHAPTER]\nTIMEBASE=1/1000\nSTART=0\nEND=30000\n',
                      text)
        self.assertIn('title=Part A\\; x\\=1', text)


if __name__ == '__main__':
    unittest.main()
