#!/usr/bin/env python3
"""Unit tests for sign_overrides.py.

Run with the project Python (all tests need numpy and scipy):
    uv run python -m unittest tests.test_sign_overrides -v
"""
import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
import sys
sys.path.insert(0, str(ROOT))
import sign_overrides as so  # noqa: E402
import retime_subs as rs  # noqa: E402

try:
    import numpy  # noqa: F401
    import scipy  # noqa: F401
    HAVE_NUMPY = True
except ImportError:
    HAVE_NUMPY = False

ASS = """[Script Info]
PlayResX: 1440
PlayResY: 1080

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: mactitle,Georgia,108,&H0000FFFF,&H00FFFF00,&H00000008,&H80000008,-1,0,0,0,100,100,0,0,1,9,0,2,68,68,68,0
Style: def2,Arial,72,&H0000FFFF,&H00FFFF00,&H00000008,&H80000008,0,0,0,0,100,100,0,0,1,6.75,0,2,23,23,86,0

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:04:57.23,0:04:59.93,mactitle,D,0,0,0,,{\\c&HFFFFFF&\\fscx87.5\\fscy83.75}Planet Example
Dialogue: 0,0:05:28.50,0:05:32.00,mactitle,D,0,0,0,,{\\an6\\pos(720,978.75)}Admiral Sample
Dialogue: 0,0:04:57.50,0:04:57.70,def2,D,0,0,0,,Hello there
"""


class ParseTest(unittest.TestCase):
    def test_parse_cues_only_style(self):
        cues = so.parse_ass_cues(ASS, 'mactitle')
        self.assertEqual(len(cues), 2)
        self.assertEqual(cues[0]['text'], 'Planet Example')
        self.assertAlmostEqual(cues[0]['start'], 297.23); self.assertAlmostEqual(cues[0]['end'], 299.93)

    def test_match_text_is_substring_of_raw(self):
        cues = so.parse_ass_cues(ASS, 'mactitle')
        for c in cues:
            self.assertIn(c['match_text'], c['raw'])

    def test_merge_intervals(self):
        self.assertEqual(so.merge_intervals([(1, 2), (2.5, 3), (5, 6)]),
                         [(1, 2), (2.5, 3), (5, 6)])
        self.assertEqual(so.merge_intervals([(1, 3), (2, 4)]), [(1, 4)])

    def test_merge_intervals_accepts_json_lists(self):
        # the detect cache stores windows as lists; mixed tuple/list input crashed
        self.assertEqual(so.merge_intervals([[1, 3], (2, 4)]), [(1, 4)])

    def test_cue_windows_merge_overlaps(self):
        cues = so.parse_ass_cues(ASS, 'mactitle')
        w = so.cue_windows(cues)
        # two cues 30 s apart -> two windows
        self.assertEqual(len(w), 2)

    def test_cue_windows_cover_early_signs(self):
        # signs can appear >2 s before their subtitle cue (ep2 Example -3.7 s)
        cues = [dict(start=22.22, end=24.18)]
        w = so.cue_windows(cues)
        self.assertLessEqual(w[0][0], 18.25)   # >= ~4 s before the cue
        self.assertGreaterEqual(w[0][1], 28.17)


class MatchTest(unittest.TestCase):
    def setUp(self):
        self.cues = so.parse_ass_cues(ASS, 'mactitle')

    def test_matches_shifted_event(self):
        ev = [dict(start=299.0, end=301.0, n=5000, fade=False, confidence=1.0)]
        m, _ = so.match_cues(self.cues, ev)
        self.assertEqual(m, {0: 0})
        v = so.cue_status(self.cues, ev, m)
        self.assertEqual(v[0]['status'], 'accept')
        self.assertAlmostEqual(v[0]['delta_start'], 299.0 - 297.23, places=2)
        # second cue has no event -> review, not shifted
        self.assertEqual(v[1]['status'], 'review')
        self.assertIsNone(v[1]['start'])

    def test_skip_prevents_cascade(self):
        # the first cue has no event; the second must still match its own
        ev = [dict(start=328.5, end=332.0, n=3000, fade=False, confidence=1.0)]
        m, _ = so.match_cues(self.cues, ev)
        self.assertEqual(m, {1: 0})

    def test_far_event_not_matched(self):
        ev = [dict(start=500.0, end=502.0, n=5000, fade=False, confidence=1.0)]
        m, _ = so.match_cues(self.cues, ev)
        self.assertEqual(m, {})

    def test_fade_flagged(self):
        ev = [dict(start=299.0, end=301.0, n=5000, fade=True, confidence=0.4)]
        m, _ = so.match_cues(self.cues, ev)
        v = so.cue_status(self.cues, ev, m)
        self.assertEqual(v[0]['status'], 'review')
        self.assertIn('fade', v[0]['reason'])

    def test_shared_event_flagged(self):
        # two cues both matching one event: DP can only assign one, the other
        # is review (no caption event) -- it must never be silently accepted
        ev = [dict(start=299.0, end=301.0, n=5000, fade=False, confidence=1.0)]
        m, _ = so.match_cues(self.cues, ev)
        v = so.cue_status(self.cues, ev, m)
        self.assertTrue(all(x['status'] == 'accept' or x['start'] is None for x in v))
        self.assertEqual(sum(1 for x in v if x['status'] == 'accept'), 1)

    def test_build_overrides_skips_small_shifts(self):
        ev = [dict(start=297.25, end=299.95, n=5000, fade=False, confidence=1.0)]
        m, _ = so.match_cues(self.cues, ev)
        v = so.cue_status(self.cues, ev, m)
        self.assertEqual(so.build_overrides(self.cues, v, 0.05), [])
        self.assertEqual(len(so.build_overrides(self.cues, v, 0.0)), 1)

    def test_build_overrides_emits_pos_from_the_caption_centre(self):
        text = ('[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, '
                'MarginR, MarginV, Effect, Text\n'
                'Dialogue: 0,0:05:00.00,0:05:02.00,mactitle,,0,0,0,,'
                '{\\pos(720,978.75)}Test sign\n')
        cues = so.parse_ass_cues(text, 'mactitle')
        ev = [dict(start=300.0, end=302.0, n=5000, fade=False, confidence=1.0,
                   cx=217, x0=20, x1=700, y0=800, y1=860)]
        v = [dict(cue=0, event=0, text='Test sign', cur_start=300.0, cur_end=302.0,
                  start=300.0, end=302.0, delta_start=0.0, delta_end=0.0,
                  status='accept', reason='')]
        ov = so.build_overrides(cues, v, 0.05, events=ev, playres_x=1440.0)
        self.assertEqual(len(ov), 1)
        self.assertEqual(ov[0]['pos'], [434.0, 978.75])
        self.assertNotIn('start', ov[0])

    def test_build_overrides_pos_deadband(self):
        text = ('[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, '
                'MarginR, MarginV, Effect, Text\n'
                'Dialogue: 0,0:05:00.00,0:05:02.00,mactitle,,0,0,0,,'
                '{\\pos(720,978.75)}Test sign\n')
        cues = so.parse_ass_cues(text, 'mactitle')
        ev = [dict(start=300.0, end=302.0, n=5000, fade=False, confidence=1.0,
                   cx=360, x0=350, x1=370, y0=800, y1=860)]
        v = [dict(cue=0, event=0, text='Test sign', cur_start=300.0, cur_end=302.0,
                  start=300.0, end=302.0, delta_start=0.0, delta_end=0.0,
                  status='accept', reason='')]
        self.assertEqual(so.build_overrides(cues, v, 0.05, events=ev,
                                            playres_x=1440.0), [])

    def test_no_pos_when_the_caption_centre_is_not_measured(self):
        ev = [dict(start=299.0, end=301.0, n=5000, fade=False, confidence=1.0,
                   cx=None, x0=20, x1=300, y0=800, y1=860)]
        m, _ = so.match_cues(self.cues, ev)
        v = so.cue_status(self.cues, ev, m)
        ov = so.build_overrides(self.cues, v, 0.05, events=ev,
                                style_y=so.style_anchor_y(ASS))
        self.assertEqual(ov[0]['start'], 299.0)
        self.assertNotIn('pos', ov[0])

    def test_apply_overrides_round_trip(self):
        ev = [dict(start=299.0, end=301.0, n=5000, fade=False, confidence=1.0)]
        m, _ = so.match_cues(self.cues, ev)
        v = so.cue_status(self.cues, ev, m)
        ov = so.build_overrides(self.cues, v, 0.05)
        self.assertEqual(len(ov), 1)
        out = rs.apply_overrides(ASS, ov)
        cues2 = so.parse_ass_cues(out, 'mactitle')
        self.assertAlmostEqual(cues2[0]['start'], 299.0, places=2)
        self.assertAlmostEqual(cues2[0]['end'], 301.0, places=2)
        # other cues untouched
        self.assertAlmostEqual(cues2[1]['start'], 328.5, places=1)


@unittest.skipUnless(HAVE_NUMPY, 'needs numpy/scipy')
class WindowEdgeTest(unittest.TestCase):
    """A caption cut by the scan window has no measured start or end."""

    def verdict(self, cue, on, off, t0, t1):
        """Detect a caption visible on [on, off) in the window [t0, t1]."""
        import numpy as np
        times = [t0 + i / 10.0 for i in range(int(round((t1 - t0) * 10)))]
        masks = np.zeros((len(times), 100, 100), bool)
        for i, t in enumerate(times):
            masks[i, 80:90, 20:80] = on <= t < off
        events = so.mark_window_edges(so.find_events(masks, times, min_pix=200),
                                      [(t0, t1)])
        cues = [dict(start=cue[0], end=cue[1], style='mactitle', raw='x',
                     text='x', match_text='x')]
        matches, _ = so.match_cues(cues, events)
        self.assertEqual(matches, {0: 0})
        return so.cue_status(cues, events, matches)[0]

    def test_caption_visible_when_window_opens_is_reviewed(self):
        v = self.verdict((100.0, 103.0), 94.0, 102.0, 96.0, 107.0)
        self.assertEqual(v['status'], 'review')
        self.assertIn('window edge', v['reason'])

    def test_caption_visible_when_window_closes_is_reviewed(self):
        v = self.verdict((100.0, 103.0), 101.0, 120.0, 96.0, 107.0)
        self.assertEqual(v['status'], 'review')
        self.assertIn('window edge', v['reason'])

    def test_caption_inside_window_is_accepted(self):
        v = self.verdict((100.0, 103.0), 98.0, 102.0, 96.0, 107.0)
        self.assertEqual(v['status'], 'accept')

    def test_caption_at_video_start_is_accepted(self):
        # the window opens at 0: there is nothing earlier to miss
        v = self.verdict((1.0, 4.0), 0.0, 4.0, 0.0, 8.0)
        self.assertEqual(v['status'], 'accept')


@unittest.skipUnless(HAVE_NUMPY, 'needs numpy/scipy')
class EventTest(unittest.TestCase):
    def _masks(self, T=100, H=100, W=100):
        import numpy as np
        return np.zeros((T, H, W), bool)

    def test_clean_event(self):
        m = self._masks()
        m[30:60, 80:90, 20:80] = True     # in band (>=60% of H=60)
        times = [i * 0.1 for i in range(100)]
        evs = so.find_events(m, times, min_pix=200, min_dur=0.6)
        self.assertEqual(len(evs), 1)
        self.assertAlmostEqual(evs[0]['start'], 2.95, delta=0.06)
        self.assertAlmostEqual(evs[0]['end'], 5.95, delta=0.06)

    def test_two_adjacent_events(self):
        m = self._masks()
        m[20:40, 80:90, 10:40] = True
        m[50:80, 80:90, 10:40] = True
        times = [i * 0.1 for i in range(100)]
        evs = so.find_events(m, times, min_pix=200, min_dur=0.6)
        self.assertEqual(len(evs), 2)
        self.assertLess(evs[0]['end'], evs[1]['start'])

    def test_blip_ignored(self):
        m = self._masks()
        m[10:15, 80:90, 10:40] = True   # 0.5 s blip (too short)
        m[40:70, 80:90, 10:40] = True
        times = [i * 0.1 for i in range(100)]
        evs = so.find_events(m, times, min_pix=200, min_dur=0.6)
        self.assertEqual(len(evs), 1)
        self.assertAlmostEqual(evs[0]['start'], 3.95, delta=0.06)

    def test_region_outside_band_ignored(self):
        import numpy as np
        m = self._masks()
        m[30:60, 5:20, 20:80] = True    # top of frame
        times = [i * 0.1 for i in range(100)]
        evs = so.find_events(m, times, min_pix=200, min_dur=0.6)
        self.assertEqual(evs, [])

    def test_fade_flagged(self):
        import numpy as np
        T = 100
        m = np.zeros((T, 100, 100), bool)
        # ramping fraction of the template over 10 samples
        for k in range(8):
            m[30 + k, 80:90, 20 + 10 * k:30 + 10 * k] = True
        m[38:70, 80:90, 20:80] = True
        times = [i * 0.1 for i in range(100)]
        evs = so.find_events(m, times, min_pix=200, min_dur=0.6)
        self.assertTrue(any(e.get('fade') for e in evs))

    def test_empty_masks(self):
        m = self._masks()
        times = [i * 0.1 for i in range(100)]
        self.assertEqual(so.find_events(m, times), [])


@unittest.skipUnless(HAVE_NUMPY, 'needs numpy/scipy')
class CaptionCentreTest(unittest.TestCase):
    """Two text rows centred on x=360 (720x540 detector picture)."""
    EVENT = dict(start=1.95, end=3.95)
    TIMES = [i * 0.1 for i in range(60)]

    def masks(self, *boxes):
        import numpy as np
        m = np.zeros((60, 540, 720), bool)
        for x0, x1, y0, y1 in boxes:
            m[20:40, y0:y1, x0:x1:3] = True         # upright strokes, dense like glyphs
        return m

    ROWS = ((250, 470, 398, 424), (280, 440, 450, 486))

    def centre(self, m):
        return so.caption_centre(m, self.TIMES, self.EVENT)

    def test_centre_of_the_text_rows(self):
        self.assertAlmostEqual(self.centre(self.masks(*self.ROWS)), 360, delta=2)

    def test_picture_that_cuts_in_with_the_caption_is_ignored(self):
        import numpy as np
        m = self.masks(*self.ROWS)
        rng = np.random.default_rng(1)
        m[20:40, rng.integers(330, 540, 900), rng.integers(0, 230, 900)] = True   # stars
        m[20:40, 330:540, 610:612] = True                                         # an edge
        self.assertAlmostEqual(self.centre(m), 360, delta=2)

    def test_picture_that_is_there_before_the_caption_is_ignored(self):
        m = self.masks(*self.ROWS)
        m[:, 398:424, 480:640:3] = True
        self.assertAlmostEqual(self.centre(m), 360, delta=2)

    def test_words_of_one_row_are_joined(self):
        rows = ((200, 330, 398, 424), (380, 520, 398, 424), (280, 440, 450, 486))
        self.assertAlmostEqual(self.centre(self.masks(*rows)), 360, delta=2)

    def test_rows_that_disagree_give_no_centre(self):
        self.assertIsNone(self.centre(self.masks((250, 470, 398, 424), (400, 560, 450, 486))))

    def test_one_row_gives_no_centre(self):
        self.assertIsNone(self.centre(self.masks(self.ROWS[0])))

    def test_empty_picture_gives_no_centre(self):
        self.assertIsNone(self.centre(self.masks()))


if __name__ == '__main__':
    unittest.main()
