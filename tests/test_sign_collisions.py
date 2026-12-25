#!/usr/bin/env python3
"""Unit tests for sign_collisions.py (pure parts; no ffmpeg needed)."""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

try:
    import numpy as np
except ImportError:  # pragma: no cover - system python without numpy
    np = None


@unittest.skipIf(np is None, 'numpy not installed')
class BandingTest(unittest.TestCase):
    def setUp(self):
        import sign_collisions as sc
        self.sc = sc

    def test_bands_collapse_rows_with_gap(self):
        self.assertEqual(self.sc.bands([1, 2, 3, 10, 11, 20]), [(1, 3), (10, 11), (20, 20)])

    def test_bands_empty(self):
        self.assertEqual(self.sc.bands([]), [])

    def test_sample_times_long_cue(self):
        cue = dict(start=100.0, end=102.0)
        self.assertEqual(self.sc.sample_times(cue), [100.3, 101.0, 101.7])

    def test_sample_times_short_cue_single_mid(self):
        cue = dict(start=100.0, end=100.5)
        self.assertEqual(self.sc.sample_times(cue), [100.25])


@unittest.skipIf(np is None, 'numpy not installed')
class CollisionStatsTest(unittest.TestCase):
    def setUp(self):
        import sign_collisions as sc
        self.sc = sc

    def _frames(self, h=100, w=60):
        plain = np.zeros((h, w, 3), dtype=np.uint8)
        sub = plain.copy()
        return plain, sub

    def test_detects_lower_half_collision(self):
        plain, sub = self._frames()
        # bright burned-in block in the lower half (rows 60-69, 40 cols wide)
        plain[60:70, 20:60] = 255
        sub = plain.copy()
        sub[60:70, 20:60] = 0      # subtitle covers it
        st = self.sc.collision_stats(plain, sub)
        self.assertEqual(st['coll'], 10 * 40)
        self.assertEqual(st['sub_bands'], [(60, 69)])
        self.assertEqual(st['bright_bands'], [(60, 69)])

    def test_ignores_upper_half_bright(self):
        plain, sub = self._frames()
        plain[10:20, 20:40] = 255      # bright in the upper half only
        sub = plain.copy()
        sub[10:20, 20:30] = 0
        st = self.sc.collision_stats(plain, sub)
        self.assertEqual(st['coll'], 0)

    def test_plain_only_no_collision(self):
        plain, sub = self._frames()
        st = self.sc.collision_stats(plain, sub)
        self.assertEqual(st['coll'], 0)
        self.assertEqual(st['sub_bands'], [])
        self.assertFalse(st['clipped'])

    def test_clipped_when_mask_reaches_last_row(self):
        plain, sub = self._frames()
        sub[90:100, 20:60] = 255      # subtitle band runs into row 99 (h-1)
        st = self.sc.collision_stats(plain, sub)
        self.assertTrue(st['clipped'])
        self.assertEqual(st['sub_bands'][-1][1], 99)

    def test_clipped_when_mask_reaches_first_row(self):
        plain, sub = self._frames()
        sub[0:8, 20:60] = 255
        st = self.sc.collision_stats(plain, sub)
        self.assertTrue(st['clipped'])

    def test_not_clipped_when_band_inside_frame(self):
        plain, sub = self._frames()
        sub[60:70, 20:60] = 255
        st = self.sc.collision_stats(plain, sub)
        self.assertFalse(st['clipped'])


@unittest.skipIf(np is None, 'numpy not installed')
class PickCueTest(unittest.TestCase):
    def setUp(self):
        import sign_collisions as sc
        self.sc = sc
        self.cues = [
            dict(start=10.0, end=12.0, style='mactitle', text='Planet Example'),
            dict(start=20.0, end=22.0, style='mactitle', text='Long Sign Sampleship'),
            dict(start=30.0, end=32.0, style='mactitle', text='Long Sign Sampleship'),
        ]

    def test_unique_match(self):
        c = self.sc.pick_cue(self.cues, 'Example', 11.0)
        self.assertEqual(c['start'], 10.0)

    def test_ambiguous_needs_at(self):
        with self.assertRaises(ValueError):
            self.sc.pick_cue(self.cues, 'Sampleship')
        c = self.sc.pick_cue(self.cues, 'Sampleship', 31.0)
        self.assertEqual(c['start'], 30.0)

    def test_no_match_raises(self):
        with self.assertRaises(ValueError):
            self.sc.pick_cue(self.cues, 'Not here')
        with self.assertRaises(ValueError):
            self.sc.pick_cue(self.cues, 'Example', 25.0)


@unittest.skipIf(np is None, 'numpy not installed')
class WithCuePositionTest(unittest.TestCase):
    ASS = ('[Events]\n'
           'Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n'
           'Dialogue: 0,0:00:10.00,0:00:12.00,mactitle,,0,0,0,,'
           '{\\c&HFFFFFF&\\fscx87.5\\fscy83.75}Planet Example\n')

    def test_moves_only_target_cue(self):
        import sign_collisions as sc
        cue = dict(start=10.0, end=12.0, style='mactitle', text='Planet Example')
        out = sc.with_cue_position(self.ASS, cue, 720, 1060)
        self.assertIn('{\\pos(720,1060)}{\\c&HFFFFFF&\\fscx87.5\\fscy83.75}Planet Example', out)

    def test_missing_cue_raises(self):
        import sign_collisions as sc
        cue = dict(start=99.0, end=101.0, style='mactitle', text='Nope')
        with self.assertRaises(ValueError):
            sc.with_cue_position(self.ASS, cue, 720, 1060)

    def test_crlf_line_endings_are_kept(self):
        import sign_collisions as sc
        text = self.ASS.replace('\n', '\r\n')
        cue = dict(start=10.0, end=12.0, style='mactitle', text='Planet Example')
        out = sc.with_cue_position(text, cue, 720, 1060)
        self.assertEqual(out.count('\r\n'), text.count('\r\n'))
        self.assertIn('{\\pos(720,1060)}', out)


@unittest.skipIf(np is None, 'numpy not installed')
class PlayResTest(unittest.TestCase):
    def test_playres_x(self):
        import sign_collisions as sc
        self.assertEqual(sc.playres_x('PlayResX: 1440\nPlayResY: 1080\n'), 1440)
        self.assertIsNone(sc.playres_x('no resolution here'))


if __name__ == '__main__':
    unittest.main()

@unittest.skipIf(np is None, 'numpy not installed')
class DialogueOverlapTest(unittest.TestCase):
    def setUp(self):
        import sign_collisions as sc
        self.sc = sc

    def test_dilate_mask_grows_square(self):
        m = np.zeros((9, 9), dtype=bool)
        m[4, 4] = True
        self.assertEqual(int(self.sc.dilate_mask(m, 2).sum()), 25)
        self.assertEqual(int(self.sc.dilate_mask(m, 0).sum()), 1)

    def test_overlap_pixels_counts_intersection_after_dilation(self):
        a = np.zeros((20, 20), dtype=bool)
        b = np.zeros((20, 20), dtype=bool)
        a[5, 5] = True
        b[5, 11] = True
        self.assertEqual(self.sc.overlap_pixels(a, b, 2), 0)
        self.assertGreater(self.sc.overlap_pixels(a, b, 4), 0)
        self.assertEqual(self.sc.overlap_pixels(a, a, 2), 25)

    def test_sub_mask_marks_changed_pixels(self):
        plain = np.zeros((10, 10, 3), dtype=np.uint8)
        sub = plain.copy()
        sub[2:4, 1:4] = 255
        m = self.sc.sub_mask(plain, sub)
        self.assertEqual(int(m.sum()), 6)

    def test_dialogue_overlap_pairs_only_mac_other_and_positive_time(self):
        cues = [
            dict(style='def2', start=10.0, end=12.0, text='A'),
            dict(style='mactitle', start=11.0, end=13.0, text='Card'),
            dict(style='def2', start=20.0, end=21.0, text='B'),
            dict(style='mactitle', start=21.0, end=22.0, text='Touch'),
            dict(style='smallfont', start=10.5, end=11.5, text='Credit'),
            dict(style='def2', start=30.0, end=31.0, text='C'),
            dict(style='def2', start=30.2, end=30.8, text='D'),
        ]
        pairs = self.sc.dialogue_overlap_pairs(cues)
        self.assertEqual(len(pairs), 2)
        self.assertEqual({p[1]['text'] for p in pairs}, {'Card', 'Credit'})
        self.assertEqual(pairs[0][2], 10.5 if pairs[0][1]['text'] == 'Credit' else 11.0)

    def test_pair_times_inset_and_mid(self):
        self.assertEqual(self.sc.pair_times(100.0, 102.0), [100.1, 101.0, 101.9])
        self.assertEqual(self.sc.pair_times(100.0, 100.2), [100.1])

    def test_alpha_hide_adds_invisible_tag_to_matching_styles(self):
        text = ('[Events]\n'
                'Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n'
                'Dialogue: 0,0:00:10.00,0:00:12.00,def2,,0,0,0,,Hello\n'
                'Dialogue: 0,0:00:10.00,0:00:12.00,mactitle,,0,0,0,,{\\pos(1,2)}Card\n')
        layout = self.sc.rs._ass_layout(text)
        out = self.sc._alpha_hide(text, layout, {'def2'})
        self.assertIn(',def2,,0,0,0,,{\\alpha&HFF&}Hello', out)
        self.assertIn(',mactitle,,0,0,0,,{\\pos(1,2)}Card', out)

