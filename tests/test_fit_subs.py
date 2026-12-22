#!/usr/bin/env python3
"""Unit tests for fit_subs.py. Run: python3 -m unittest discover -s tests -v"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import fit_subs as fs  # noqa: E402
import retime_subs as rs  # noqa: E402

ASS = """[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:01.00,0:00:02.00,def2,,0,0,0,,Hello
Dialogue: 0,0:00:03.00,0:00:04.00,def2,,0,0,0,,{\\pos(10,10)}Sign
Dialogue: 0,0:00:05.00,0:00:06.00,mactitle,,0,0,0,,Label
Dialogue: 0,0:00:07.00,0:00:08.00,karaoke,,0,0,0,,Sing
"""


class FitTest(unittest.TestCase):
    def test_parse_cues_skips_sign_and_other_styles(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / 't.ass'
            p.write_text(ASS)
            cues = fs.parse_cues(p, ['def2'])
            self.assertEqual([c['text'] for c in cues], ['Hello'])

    def test_robust_linear_recovers_offset_and_speed(self):
        rows = []
        for i in range(60):
            t = 10.0 + i * 20.0
            rows.append(dict(start=t, onset=0.58 + 0.9994 * t + (0.05 if i % 2 else -0.05)))
        # two wild points must be rejected
        rows.append(dict(start=250.0, onset=250.0 + 1.0))
        rows.append(dict(start=850.0, onset=850.0 - 1.0))
        A, K = fs.robust_linear(rows)
        self.assertAlmostEqual(A, 0.58, delta=0.1)
        self.assertAlmostEqual(K, 0.9994, delta=0.0005)

    def test_build_plan_matches_retime_mapper(self):
        A, K = 0.58, 0.9994
        blocks = [dict(lo=300.0, hi=500.0, d=-0.25, label='x'),
                  dict(lo=900.0, hi=1000.0, d=0.9, label='NEP')]
        plan = fs.build_plan(A, K, 1000.0, blocks)
        m = rs.Mapper(plan)
        for s, d in ((100.0, 0.0), (400.0, -0.25), (950.0, 0.9)):
            got = m.map_point(s)[0]
            self.assertAlmostEqual(got, A + K * s + d, places=3)

    def test_detect_blocks_finds_chapter_shift(self):
        rows = []
        for i in range(50):
            s = 10.0 + i * 10.0
            res = 0.9 if s >= 400 else 0.0
            rows.append(dict(start=s, onset=s + res))
        chapters = [dict(start=0.0, end=400.0, title='Part A'),
                    dict(start=400.0, end=500.0, title='NEP')]
        blocks = fs.detect_blocks(rows, 0.0, 1.0, chapters,
                                  block_thresh=9.0)  # disable window blocks
        self.assertEqual(len(blocks), 1)
        self.assertAlmostEqual(blocks[0]['d'], 0.9, places=3)
        self.assertEqual(blocks[0]['label'], 'NEP')
        self.assertAlmostEqual(blocks[0]['lo'], 400.0)


if __name__ == '__main__':
    unittest.main()
