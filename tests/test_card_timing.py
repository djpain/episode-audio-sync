"""Synthetic tests for card_timing.py (no media needed).

Edge convention under test (docs/SUBTITLE_RULES.md):
  onset  = midpoint of the last absent and the first visible frame
  offset = midpoint of the last visible and the first absent frame
  visible: q = (score - base) / contrast >= max(0.10, 4 * noise / contrast)
"""
import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
try:
    import card_timing as ct
    HAVE = True
except ImportError:  # pragma: no cover
    HAVE = False

FPS = 19001.0 / 317.0
DT = 1.0 / FPS


def trace(score_fn, t0=10.0, t1=22.0):
    times = np.arange(t0, t1, DT)
    return times, np.array([score_fn(t) for t in times], float)


@unittest.skipUnless(HAVE, 'needs numpy')
class AnalyzeTest(unittest.TestCase):
    def test_hard_cut_edges_are_midpoints(self):
        times, s = trace(lambda t: 100.0 if 15.0 <= t < 18.0 else 0.0)
        r = ct.analyze(times, s, 16.5)
        self.assertAlmostEqual(r['meas_onset'], 15.0, delta=DT)
        self.assertAlmostEqual(r['meas_offset'], 18.0, delta=DT)
        self.assertEqual(r['confidence'], 'high')
        self.assertEqual(r['flags'], [])

    def test_fade_in_onset_precedes_half_brightness(self):
        def f(t):
            if t < 15.0 or t >= 19.0:
                return 0.0
            if t < 15.5:
                return 100.0 * (t - 15.0) / 0.5
            if t < 18.5:
                return 100.0
            return 100.0 * (19.0 - t) / 0.5
        times, s = trace(f)
        r = ct.analyze(times, s, 17.0)
        self.assertLess(r['meas_onset'], r['meas_t50'] - 0.1)
        self.assertGreater(r['meas_onset'], 15.0)
        self.assertIn('fade', r['flags'])
        self.assertEqual(r['confidence'], 'medium')

    def test_old_count_threshold_is_later_on_a_fade(self):
        # negative control: the retired box-count onset (first frame at >= 50 %
        # of the plateau) fires well after the midpoint onset on a fade
        def f(t):
            if t < 15.0 or t >= 19.0:
                return 0.0
            if t < 15.5:
                return 100.0 * (t - 15.0) / 0.5
            if t < 18.5:
                return 100.0
            return 100.0 * (19.0 - t) / 0.5
        times, s = trace(f)
        r = ct.analyze(times, s, 17.0)
        old_onset = float(times[next(i for i, v in enumerate(s) if v >= 50.0)])
        self.assertGreater(old_onset - r['meas_onset'], 0.1)

    def test_low_contrast_is_none(self):
        times, s = trace(lambda t: 2.0 if 15.0 <= t < 17.0 else 0.0)
        r = ct.analyze(times, s, 16.0)
        self.assertEqual(r['confidence'], 'none')
        self.assertIn('low_contrast', r['flags'])
        self.assertIsNone(r['meas_onset'])

    def test_card_past_window_edge_is_flagged_low(self):
        times, s = trace(lambda t: 100.0 if t >= 11.0 else 0.0, 10.0, 20.0)
        r = ct.analyze(times, s, 15.0)
        self.assertIn('window_edge', r['flags'])
        self.assertEqual(r['confidence'], 'low')

    def test_card_ending_at_eof_is_eof_bounded(self):
        # a next-episode card that runs to the end of the file has no absent
        # frame after it: flag eof_bounded, not window_edge, and stay high
        times, s = trace(lambda t: 100.0 if t >= 15.0 else 0.0, 10.0, 20.0)
        r = ct.analyze(times, s, 18.0, eof_end=True)
        self.assertIn('eof_bounded', r['flags'])
        self.assertNotIn('window_edge', r['flags'])
        self.assertEqual(r['confidence'], 'high')

    def test_span_mismatch_flags_low(self):
        times, s = trace(lambda t: 100.0 if 15.0 <= t < 16.0 else 0.0)
        r = ct.analyze(times, s, 15.5, cur_start=10.0, cur_end=20.0)
        self.assertIn('span_mismatch', r['flags'])
        self.assertEqual(r['confidence'], 'low')

    def test_short_trace_is_flagged(self):
        r = ct.analyze(np.arange(5) * DT, np.zeros(5), 0.02)
        self.assertEqual(r['confidence'], 'none')
        self.assertIn('short_decode', r['flags'])

    def test_noise_threshold_floor_and_growth(self):
        self.assertEqual(ct.noise_threshold(np.zeros(50), 100.0), ct.VIS_MIN)
        rng = np.random.default_rng(0)
        noisy = rng.normal(0.0, 3.0, 200)
        thr = ct.noise_threshold(noisy, 100.0)
        # two-sided bound (sigma 3, contrast 100 -> 4*MAD/contrast ~ 0.117):
        # catches an over-estimated noise floor too, and a lowered-contrast
        # mutation (~0.58) goes red
        self.assertGreater(thr, ct.VIS_MIN)
        self.assertLess(thr, 0.2)

    def test_moves_cue_threshold_for_sheets(self):
        # a high-confidence row still needs a sheet when it would move the cue
        self.assertFalse(ct.moves_cue(None, None))
        self.assertFalse(ct.moves_cue(0.02, -0.03))
        self.assertTrue(ct.moves_cue(0.2, None))
        self.assertTrue(ct.moves_cue(None, -0.1))

    def test_sheet_times_clipped_to_duration(self):
        # a cell past EOF makes ffmpeg write nothing and Image.open crash
        meas = dict(meas_onset=1350.0, meas_offset=1353.7)
        self.assertEqual(ct.sheet_times(meas, dur=1353.75),
                         [1349.8, 1350.0, 1350.2, 1353.5, 1353.7])

    def test_ed_cursor_only_from_clean_rows(self):
        # a low/none row must not advance the ED sequence cursor
        self.assertIsNone(ct.ed_cursor(dict(confidence='low', meas_offset=1250.0)))
        self.assertIsNone(ct.ed_cursor(dict(confidence='none')))
        self.assertAlmostEqual(ct.ed_cursor(dict(confidence='high', meas_offset=1250.0)), 1249.9)
        self.assertAlmostEqual(ct.ed_cursor(dict(confidence='medium', meas_offset=1250.0)), 1249.9)

    def test_ed_suspect_flags_backward_or_far_rows(self):
        # ~5.27 s card spacing: a row < 3 s after the previous onset, or > 3 s
        # from its own cue start, has locked onto the wrong card
        self.assertTrue(ct.ed_suspect(dict(meas_onset=1344.0), 1343.0, 1347.0))
        self.assertTrue(ct.ed_suspect(dict(meas_onset=1344.0), 1339.0, 1340.0))
        self.assertFalse(ct.ed_suspect(dict(meas_onset=1344.0), 1339.0, 1344.0))
        self.assertFalse(ct.ed_suspect(dict(meas_onset=None), 1343.0, 1347.0))

    def test_absent_frame_noise_raises_threshold_over_floor(self):
        # with sigma 4 noise on the absent frames the threshold must be the
        # 4*noise term (~0.15), not the 0.10 floor; the old lower-half MAD
        # estimator returned ~0.06 and fell back to the floor
        rng = np.random.default_rng(1)

        def f(t):
            return (100.0 if 15.0 <= t < 18.0 else 0.0) + float(rng.normal(0.0, 4.0))
        times, s = trace(f)
        r = ct.analyze(times, s, 16.5)
        self.assertGreaterEqual(ct.noise_threshold(s, r['contrast'], 0.0), 0.12)
        self.assertAlmostEqual(r['meas_onset'], 15.0, delta=3 * DT)
        self.assertAlmostEqual(r['meas_offset'], 18.0, delta=3 * DT)


@unittest.skipUnless(HAVE, 'needs numpy')
class ClassifyTest(unittest.TestCase):
    @staticmethod
    def cue(**kw):
        d = dict(style='smallfont', name='', text='', raw='', start=1250.0, end=1255.0)
        d.update(kw)
        return d

    def test_kinds(self):
        c = self.cue
        self.assertEqual(ct.kind_of(c(style='Karaoke Translation op',
                                      text='Sample Episode Title'), 1080), 'title')
        self.assertEqual(ct.kind_of(c(style='mactitle', raw='{\\pos(700,100)}X'), 1080), 'title')
        self.assertIsNone(ct.kind_of(c(style='mactitle', raw='{\\pos(700,900)}X'), 1080))
        self.assertEqual(ct.kind_of(c(style='def2',
                                      text='Preview of the Next Episode'), 1080), 'preview')
        self.assertEqual(ct.kind_of(c(text='Sample Series Title Episode 08'), 1080),
                         'next')
        self.assertEqual(ct.kind_of(c(style='def2', name='TITLE', text='X'), 1080), 'next')
        self.assertEqual(ct.kind_of(c(style='smallfont', text='[ Sample Song ]'), 1080),
                         'ed')
        self.assertIsNone(ct.kind_of(c(style='def2', text='dialogue'), 1080))
        self.assertEqual(ct.kind_of(c(style='def2', text='X',
                                      raw='{\\a6\\pos(384,209)}{\\c&HFFFFFF&}X'), 1080), 'title')
        self.assertEqual(ct.kind_of(c(style='def2', name='TITLE: next', text='X',
                                      raw='{\\a6\\pos(718,650)}{\\c&HFFFFFF&}X'), 1080), 'next')

    def test_ca_top_overlay_credits_are_not_cards(self):
        # sub2-only staff credits sit at the top of the frame (pos y ~27-58) and
        # are never burned into the picture: not a card to measure
        c = self.cue(style='smallfont', raw='{\\a6\\pos(720,36)\\c&HFFFFFF&}Translation: A. Person',
                     text='Translation: A. Person')
        self.assertEqual(ct.kind_of(c, 1080), 'credit')
        self.assertNotIn('credit', ct.KINDS)
        # a real ED credit line anchored at y=112 stays an ed cue
        self.assertEqual(ct.kind_of(self.cue(style='smallfont', raw='{\\pos(720,112)}End Theme',
                                             text='End Theme'), 1080), 'ed')

    def _tail(self):
        """ep6: a title card and a "to be continued" line on screen together."""
        return [self.cue(style='mactitle', raw='{\\pos(700,100)}Second Sample Title',
                         text='Second Sample Title', start=1330.07, end=1334.33),
                self.cue(text='To be continued next time...', start=1330.21, end=1334.97)]

    def test_overlapping_cards_of_different_kinds_stay_apart(self):
        cards = ct.build_cards([('sub1', self._tail(), 1080)], set(ct.KINDS), 1180)
        self.assertEqual([(c['kind'], c['start'], c['end']) for c in cards],
                         [('title', 1330.07, 1334.33), ('ed', 1330.21, 1334.97)])

    def test_lines_of_one_card_still_group_around_another_kind(self):
        cues = self._tail() + [self.cue(text='Second line', start=1330.3, end=1334.97)]
        cards = ct.build_cards([('sub1', cues, 1080)], set(ct.KINDS), 1180)
        self.assertEqual([(c['kind'], len(c['members'][0][1]['cues'])) for c in cards],
                         [('title', 1), ('ed', 2)])

    def test_cards_sharing_the_screen_are_never_approvable(self):
        # both are on screen in the reference frame, so the mask covers both
        cards = ct.build_cards([('sub1', self._tail(), 1080)], set(ct.KINDS), 1180)
        for card in cards:
            meas = ct.flag_overlap(dict(confidence='high', flags=[]), card, cards)
            self.assertEqual(meas['confidence'], 'low')
            self.assertIn('overlapping_card', meas['flags'])
        alone = ct.flag_overlap(dict(confidence='high', flags=[]), cards[0], cards[:1])
        self.assertEqual(alone, dict(confidence='high', flags=[]))

    def test_track_label_from_override_name(self):
        self.assertEqual(ct.track_label('local/ep006_sub1_overrides.json', 'sub2'), 'sub1')
        self.assertEqual(ct.track_label('local/ep006_sub2_overrides.json', 'sub1'), 'sub2')
        self.assertEqual(ct.track_label('', 'sub2'), 'sub2')


@unittest.skipUnless(HAVE, 'needs numpy')
class ManifestAndOverridesTest(unittest.TestCase):
    def test_read_manifest_headerless_and_with_header(self):
        import tempfile
        from pathlib import Path
        cols = ct.MANIFEST_COLS
        vals = ['%03d' % 7] + ['x'] * (len(cols) - 1)
        vals[cols.index('out')] = '/data/ep7/x.mkv'
        vals[cols.index('subs')] = 'a.ass'
        vals[cols.index('subs2')] = 'b.ass'
        vals[cols.index('subs_overrides')] = 'local/ep007_sub1_overrides.json'
        vals[cols.index('subs2_overrides')] = 'local/ep007_sub2_overrides.json'
        with tempfile.TemporaryDirectory() as td:
            p1 = Path(td) / 'h.tsv'
            p1.write_text('\t'.join(cols) + '\n' + '\t'.join(vals) + '\n')
            r1 = ct.read_manifest(p1)
            p2 = Path(td) / 'n.tsv'
            p2.write_text('\t'.join(vals) + '\n')
            r2 = ct.read_manifest(p2)
        for r in (r1, r2):
            self.assertEqual(r['ep'], '007')
            self.assertEqual(r['out'], '/data/ep7/x.mkv')
            self.assertEqual(r['subs2'], 'b.ass')
            self.assertEqual(r['subs_overrides'], 'local/ep007_sub1_overrides.json')
            self.assertEqual(r['subs2_overrides'], 'local/ep007_sub2_overrides.json')

    def test_old_start_matches_style_text_time(self):
        cue = dict(style='Karaoke Translation op', text='Sample Episode Title',
                   start=1325.93, end=1330.27)
        ovs = [dict(style='Karaoke Translation op', text='Sample Episode Title',
                    old_start=1325.34, start=1325.93, end=1330.27, pos=[494.5, 105.75])]
        self.assertEqual(ct.old_start_for(cue, ovs), 1325.34)
        # no matching override -> the cue's current start
        self.assertEqual(ct.old_start_for(cue, []), 1325.93)

    def test_old_start_matches_partial_override_text(self):
        # apply_overrides treats the override text as a substring of the cue
        cue = dict(style='def2', start=1422.48, end=1424.23,
                   text='Preview of the Next Episode      (WARNING: SPOILERS AHEAD!)')
        ovs = [dict(style='def2', text='Preview of the Next Episode',
                    old_start=1422.8, start=1422.48, end=1424.23)]
        self.assertEqual(ct.old_start_for(cue, ovs), 1422.8)

    def test_old_start_prefers_the_whole_text(self):
        cue = dict(style='def2', text='Hello there', start=5.0, end=6.0)
        ovs = [dict(style='def2', text='Hello', old_start=1.0, start=5.0),
               dict(style='def2', text='Hello there', old_start=2.0, start=5.0)]
        self.assertEqual(ct.old_start_for(cue, ovs), 2.0)

    def test_load_overrides_accepts_what_the_pipeline_accepts(self):
        import json
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / 'signs.json').write_text(json.dumps([{'text': 'a'}]))
            (Path(td) / 'credits.json').write_text(
                json.dumps({'note': 'x', 'overrides': [{'text': 'b'}]}))
            got = ct.load_overrides('signs.json:credits.json', td)
            self.assertEqual([o['text'] for o in got], ['a', 'b'])
            self.assertEqual(ct.load_overrides('', td), [])

    def test_load_overrides_stops_on_a_missing_or_broken_file(self):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaisesRegex(SystemExit, 'nope.json'):
                ct.load_overrides('nope.json', td)
            (Path(td) / 'bad.json').write_text('{')
            with self.assertRaisesRegex(SystemExit, 'bad.json'):
                ct.load_overrides('bad.json', td)

    def test_plain_strips_tags(self):
        self.assertEqual(ct.plain('{\\an6}hello\\Nworld'), 'hello world')


if __name__ == '__main__':
    unittest.main()
