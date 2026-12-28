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

    def test_clipped_when_mask_reaches_last_column(self):
        plain, sub = self._frames()
        sub[60:90, 30:60] = 255       # runs into column 59 (w-1)
        self.assertTrue(self.sc.collision_stats(plain, sub)['clipped'])

    def test_clipped_when_mask_reaches_first_column(self):
        plain, sub = self._frames()
        sub[60:90, 0:30] = 255
        self.assertTrue(self.sc.collision_stats(plain, sub)['clipped'])

    def test_clipped_when_thin_stroke_reaches_side(self):
        plain, sub = self._frames()
        sub[60:90, 10:40] = 255
        sub[70:78, 40:60] = 255       # a dash: only 8 rows high at the edge
        self.assertTrue(self.sc.collision_stats(plain, sub)['clipped'])

    def test_not_clipped_when_band_inside_frame(self):
        plain, sub = self._frames()
        sub[60:70, 20:50] = 255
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


@unittest.skipIf(np is None, 'numpy not installed')
class TryYTest(unittest.TestCase):
    HEAD = ('[Script Info]\nPlayResX: 1440\nPlayResY: 1080\n\n[Events]\n'
            'Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, '
            'Effect, Text\n')

    def rendered(self, cue_text, *extra, head=HEAD):
        """ASS text main() hands to the renderer for --try-y 1050."""
        import contextlib
        import io
        import tempfile
        from unittest import mock
        import sign_collisions as sc
        seen = []

        class FakeRenderer:            # stands in for ffmpeg only
            def __init__(self, video, fonts=None):
                pass

            def set_ass(self, text):
                seen.append(text)

            def frame(self, t, with_subs):
                return np.zeros((100, 60, 3), np.uint8)

        with tempfile.TemporaryDirectory() as td:
            ass = Path(td) / 'a.ass'
            ass.write_text(head + 'Dialogue: 0,0:00:01.00,0:00:03.00,seriestitle,,0,0,0,,'
                           + cue_text + '\n')
            argv = ['sc', 'v.mkv', str(ass), '--style', 'seriestitle', '--cue', 'Sample',
                    '--try-y', '1050', *extra]
            with mock.patch.object(sc, 'Renderer', FakeRenderer), \
                    mock.patch.object(sys, 'argv', argv), \
                    contextlib.redirect_stdout(io.StringIO()):
                sc.main()
        return seen[0]

    def test_keeps_the_cues_own_x(self):
        self.assertIn('\\pos(1023.5,1050)', self.rendered('{\\pos(1023.5,978)}Sample'))

    def test_centres_a_cue_without_pos(self):
        self.assertIn('\\pos(720,1050)', self.rendered('Sample'))

    def test_explicit_x_wins(self):
        self.assertIn('\\pos(800,1050)',
                      self.rendered('{\\pos(1023.5,978)}Sample', '--x', '800'))

    def test_no_playres_and_no_pos_needs_x(self):
        with self.assertRaisesRegex(SystemExit, 'pass --x'):
            self.rendered('Sample', head=self.HEAD.replace('PlayResX: 1440\n', ''))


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

