#!/usr/bin/env python3
"""Unit tests for retime_subs.py. Run: python3 -m unittest discover -s tests -v"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import retime_subs as rs  # noqa: E402

PLAN = {
    'segments': [
        {'kind': 'audio', 'target_start': 0.0, 'target_end': 10.0,
         'source_start': 4.0, 'speed': 1.001},
        {'kind': 'audio', 'target_start': 10.0, 'target_end': 20.0,
         'source_start': 16.0, 'speed': 1.0},
        {'kind': 'audio', 'target_start': 20.0, 'target_end': 30.0,
         'source_start': 26.0, 'speed': 0.999},
    ]
}


class MapperTest(unittest.TestCase):
    def setUp(self):
        self.m = rs.Mapper(PLAN)

    def test_inside_speed_segment(self):
        res, why = self.m.map_interval(5.0, 6.0)
        self.assertIsNone(why)
        ts, te, status = res
        self.assertAlmostEqual(ts, (5.0 - 4.0) / 1.001, places=3)
        self.assertAlmostEqual(te, (6.0 - 4.0) / 1.001, places=3)
        self.assertIsNone(status)

    def test_contiguous_boundary_continues(self):
        # 19.0..28.0 crosses from seg2 (speed 1.0) into seg3 (speed 0.999) with
        # no source cut between them, so the cue stays whole.
        res, why = self.m.map_interval(19.0, 28.0)
        self.assertIsNone(why)
        ts, te, status = res
        self.assertAlmostEqual(ts, 10.0 + 3.0, places=3)
        self.assertAlmostEqual(te, 20.0 + (28.0 - 26.0) / 0.999, places=3)
        self.assertIsNone(status)

    def test_cue_goes_on_after_a_cut(self):
        # 13.5 is in seg1, 17.0 in seg2; the 2 s between them were removed.
        # The line is still being spoken after the cut, so it must stay.
        res, why = self.m.map_interval(13.5, 17.0)
        self.assertIsNone(why)
        ts, te, status = res
        self.assertAlmostEqual(ts, (13.5 - 4.0) / 1.001, places=3)
        self.assertAlmostEqual(te, 11.0, places=3)
        self.assertIsNone(status)

    def test_cue_that_only_flashes_at_the_end_of_the_video_is_dropped(self):
        # The video ends where a preview begins: 0.2 s of its caption was left.
        res, why = self.m.map_interval(35.79, 37.79)
        self.assertIsNone(res)
        self.assertIn('dropped', why)

    def test_cue_cut_by_the_end_of_the_video_stays_when_it_can_be_seen(self):
        res, why = self.m.map_interval(34.9, 37.9)
        self.assertAlmostEqual(res[1], 30.0, places=3)
        self.assertIn('after source range', res[2])

    def test_cue_that_ends_in_removed_material_ends_at_the_cut(self):
        res, why = self.m.map_interval(13.5, 15.0)
        self.assertAlmostEqual(res[1], 10.0, places=3)
        self.assertIn('removed', res[2])

    def test_tiny_plan_gap_is_not_a_cut(self):
        # refine-fit jitter leaves a few-ms gap between segments; a cue that
        # spans it keeps its full duration instead of being clipped.
        plan = {'segments': [
            {'kind': 'audio', 'target_start': 0.0, 'target_end': 10.0,
             'source_start': 0.0, 'speed': 1.0},
            {'kind': 'audio', 'target_start': 10.0, 'target_end': 20.0,
             'source_start': 10.03, 'speed': 1.0},
        ]}
        m = rs.Mapper(plan)
        res, why = m.map_interval(9.5, 11.0)
        self.assertIsNone(why)
        ts, te, status = res
        self.assertAlmostEqual(ts, 9.5, places=3)
        self.assertAlmostEqual(te, 10.97, places=3)
        self.assertIsNone(status)

    def test_small_declared_cut_does_not_shorten_a_cue(self):
        # 0.1 s of extra disc audio in the middle of a sentence once left the
        # line on screen for 0.5 s instead of 3.8 s.
        plan = {'segments': [
            {'kind': 'audio', 'target_start': 0.0, 'target_end': 10.0,
             'source_start': 0.0, 'speed': 1.0},
            {'kind': 'audio', 'target_start': 10.0, 'target_end': 20.0,
             'source_start': 10.1, 'speed': 1.0},
        ],
            'source_cuts': [{'target_time': 10.0, 'removed_seconds': 0.1}]}
        res, why = rs.Mapper(plan).map_interval(9.5, 13.3)
        self.assertAlmostEqual(res[0], 9.5, places=3)
        self.assertAlmostEqual(res[1], 13.2, places=3)
        self.assertIsNone(res[2])

    def test_cue_in_removed_gap_is_dropped(self):
        res, why = self.m.map_interval(14.5, 15.5)
        self.assertIsNone(res)
        self.assertIn('dropped', why)

    def test_cue_after_source_is_dropped(self):
        res, why = self.m.map_interval(40.0, 41.0)
        self.assertIsNone(res)
        self.assertIn('dropped', why)

    def test_cue_before_source_is_dropped(self):
        res, why = self.m.map_interval(2.0, 3.0)
        self.assertIsNone(res)
        self.assertIn('dropped', why)

    def test_small_source_overlap_resolves_to_later_segment(self):
        plan = {'segments': [
            {'kind': 'audio', 'target_start': 0.0, 'target_end': 10.0,
             'source_start': 0.0, 'speed': 1.0},
            {'kind': 'audio', 'target_start': 10.0, 'target_end': 20.0,
             'source_start': 9.98, 'speed': 1.0},
        ]}
        m = rs.Mapper(plan)
        res, why = m.map_interval(9.99, 10.05)
        self.assertIsNone(why)
        ts, te, status = res
        self.assertAlmostEqual(ts, 10.01, places=3)
        self.assertAlmostEqual(te, 10.07, places=3)
        self.assertIsNone(status)
        self.assertAlmostEqual(m.map_point(9.99)[0], 10.01, places=3)

    def test_large_source_overlap_still_rejected(self):
        plan = {'segments': [
            {'kind': 'audio', 'target_start': 0.0, 'target_end': 10.0,
             'source_start': 0.0, 'speed': 1.0},
            {'kind': 'audio', 'target_start': 10.0, 'target_end': 20.0,
             'source_start': 9.0, 'speed': 1.0},
        ]}
        with self.assertRaises(ValueError):
            rs.Mapper(plan)

    def test_end_clamped_after_source_end(self):
        res, why = self.m.map_interval(30.0, 40.0)
        self.assertIsNone(why)
        ts, te, status = res
        self.assertAlmostEqual(ts, 20.0 + (30.0 - 26.0) / 0.999, places=3)
        self.assertAlmostEqual(te, 30.0, places=3)
        self.assertIn('after source range', status)


class FormatTest(unittest.TestCase):
    def setUp(self):
        self.m = rs.Mapper(PLAN)

    def test_srt_retime_and_drop(self):
        text = (
            '1\n00:00:05,000 --> 00:00:06,000\nHello\n\n'
            '2\n00:00:14,500 --> 00:00:15,500\nRemoved line\n\n'
            '3\n00:00:19,000 --> 00:00:28,000\nAcross boundary\n'
        )
        out, report = rs.retime_srt(text, self.m)
        self.assertIn('00:00:00,999 --> 00:00:01,998', out)
        self.assertNotIn('Removed line', out)
        self.assertIn('Across boundary', out)
        self.assertIn('00:00:13,000 --> 00:00:22,002', out)
        self.assertEqual(len([r for r in report if 'dropped' in r['action']]), 1)

    def test_srt_renumbers_kept_cues(self):
        text = (
            '1\n00:00:05,000 --> 00:00:06,000\nA\n\n'
            '2\n00:00:40,000 --> 00:00:41,000\nB\n\n'
            '3\n00:00:20,000 --> 00:00:21,000\nC\n'
        )
        out, _ = rs.retime_srt(text, self.m)
        blocks = [b for b in out.strip().split('\n\n') if b.strip()]
        self.assertEqual([b.splitlines()[0] for b in blocks], ['1', '2'])

    def test_ass_preserves_everything_but_times(self):
        text = (
            '[Script Info]\nTitle: test\n\n'
            '[V4+ Styles]\nFormat: Name, Fontname\nStyle: Default,Arial\n\n'
            '[Events]\n'
            'Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n'
            'Comment: 0,0:00:05.00,0:00:06.00,Default,,0,0,0,,keep me\n'
            'Dialogue: 0,0:00:05.00,0:00:06.00,Default,,0,0,0,,{\\an8}Line one\n'
            'Dialogue: 0,0:00:14.50,0:00:15.50,Default,,0,0,0,,Gone\n'
        )
        out, report = rs.retime_ass(text, self.m)
        self.assertIn('Title: test', out)
        self.assertIn('Style: Default,Arial', out)
        self.assertIn('Comment: 0,0:00:05.00,0:00:06.00,Default,,0,0,0,,keep me', out)
        self.assertIn('Dialogue: 0,0:00:01.00,0:00:02.00,Default,,0,0,0,,{\\an8}Line one', out)
        self.assertNotIn('Gone', out)
        self.assertEqual(len(report), 1)

    def test_cli_roundtrip(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td)
            (p / 'plan.json').write_text(json.dumps(PLAN))
            (p / 'in.srt').write_text('1\n00:00:05,000 --> 00:00:06,000\nHi\n')
            r = subprocess.run([sys.executable, str(ROOT / 'retime_subs.py'),
                                str(p / 'plan.json'), str(p / 'in.srt'),
                                str(p / 'out.srt')], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn('00:00:00,999 --> 00:00:01,998',
                          (p / 'out.srt').read_text())
            self.assertIn('1 cues kept', r.stdout)

    def test_unsupported_format_fails(self):
        with self.assertRaises(ValueError):
            rs.convert(b'WEBVTT\n\n', '.vtt', self.m)


class OverridesTest(unittest.TestCase):
    m = rs.Mapper({'segments': [{'kind': 'audio', 'target_start': 0.0,
                                 'target_end': 100.0, 'source_start': 0.0,
                                 'speed': 1.0}]})
    ASS = (
        b'\xef\xbb\xbf[Events]\r\n'
        b'Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\r\n'
        b'Dialogue: 0,0:00:01.00,0:00:02.00,def2,,0,0,0,,Hello there\r\n'
        b'Dialogue: 0,0:00:03.00,0:00:04.00,def2,,0,0,0,,Second line\r\n'
    )

    def test_override_changes_times_only_and_keeps_bom_crlf(self):
        text = self.ASS.decode('utf-8-sig')
        ov = [{'style': 'def2', 'text': 'Hello there', 'old_start': 1.0,
               'start': 0.5, 'end': 2.5}]
        out = rs.apply_overrides(text, ov)
        self.assertIn('Dialogue: 0,0:00:00.50,0:00:02.50,def2,,0,0,0,,Hello there', out)
        self.assertIn('Dialogue: 0,0:00:03.00,0:00:04.00,def2,,0,0,0,,Second line', out)

    def test_override_pos_replaces_position_and_keeps_other_tags(self):
        text = ('[Events]\n'
                'Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n'
                'Dialogue: 0,0:00:01.00,0:00:02.00,mactitle,,0,0,0,,'
                '{\\a6\\fscx62.75\\pos(720,978.75)\\c&HFFFFFF&}Name Card\n')
        ov = [{'style': 'mactitle', 'text': 'Name Card', 'old_start': 1.0, 'pos': [720, 1060]}]
        out = rs.apply_overrides(text, ov)
        self.assertIn('{\\pos(720,1060)}{\\a6\\fscx62.75\\c&HFFFFFF&}Name Card', out)
        self.assertNotIn('978.75', out)

    def test_override_pos_inserted_when_missing_and_accepts_string(self):
        text = ('[Events]\n'
                'Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n'
                'Dialogue: 0,0:00:01.00,0:00:02.00,mactitle,,0,0,0,,'
                '{\\c&HFFFFFF&}Planet Example\n')
        ov = [{'style': 'mactitle', 'text': 'Planet Example', 'old_start': 1.0,
               'start': 0.95, 'end': 2.05, 'pos': '720,1060'}]
        out = rs.apply_overrides(text, ov)
        self.assertIn('Dialogue: 0,0:00:00.95,0:00:02.05,mactitle,,0,0,0,,'
                      '{\\pos(720,1060)}{\\c&HFFFFFF&}Planet Example', out)

    def test_override_nowrap_prepends_q2_and_replaces_existing_q(self):
        text = ('[Events]\n'
                'Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n'
                'Dialogue: 0,0:00:01.00,0:00:02.00,mactitle,,0,0,0,,'
                '{\\q1\\a6\\fscx77.5\\pos(720,978.75)}{\\c&HFFFFFF&}Sample Name von Müster\n')
        ov = [{'style': 'mactitle', 'text': 'Sample Name', 'old_start': 1.0,
               'nowrap': True}]
        out = rs.apply_overrides(text, ov)
        self.assertIn('{\\q2}{\\a6\\fscx77.5\\pos(720,978.75)}{\\c&HFFFFFF&}'
                      'Sample Name von Müster', out)
        self.assertNotIn('\\q1', out)

    def test_override_must_match_exactly_one_cue(self):
        text = self.ASS.decode('utf-8-sig')
        with self.assertRaisesRegex(ValueError, 'matched 0'):
            rs.apply_overrides(text, [{'style': 'def2', 'text': 'nope', 'old_start': 1.0}])
        dup = text.replace('0:00:03.00', '0:00:01.00')
        with self.assertRaisesRegex(ValueError, 'matched 2'):
            rs.apply_overrides(dup, [{'style': 'def2', 'text': 'e', 'old_start': 1.0}])

    def test_convert_with_overrides_roundtrips_bom_crlf(self):
        data, _ = rs.convert(self.ASS, '.ass', self.m, overrides=[
            {'style': 'def2', 'text': 'Second line', 'old_start': 3.0, 'start': 3.5}])
        self.assertTrue(data.startswith(b'\xef\xbb\xbf'))
        self.assertIn(b'Dialogue: 0,0:00:03.50,0:00:04.00,def2,,0,0,0,,Second line\r\n', data)

    def test_overrides_rejected_on_srt(self):
        with self.assertRaises(ValueError):
            rs.convert(b'1\n00:00:01,000 --> 00:00:02,000\nHi\n', '.srt', self.m,
                       overrides=[{'style': 'def2', 'text': 'Hi', 'old_start': 1.0}])

    def test_cli_accepts_repeated_overrides(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td)
            (p / 'plan.json').write_text(json.dumps(
                {'segments': [{'kind': 'audio', 'target_start': 0.0,
                               'target_end': 100.0, 'source_start': 0.0,
                               'speed': 1.0}]}))
            (p / 'in.ass').write_text(
                '[Events]\n'
                'Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n'
                'Dialogue: 0,0:00:01.00,0:00:02.00,def2,,0,0,0,,Hello\n'
                'Dialogue: 0,0:00:03.00,0:00:04.00,def2,,0,0,0,,Second line\n')
            (p / 'o1.json').write_text(json.dumps(
                [{'style': 'def2', 'text': 'Hello', 'old_start': 1.0, 'start': 0.5}]))
            (p / 'o2.json').write_text(json.dumps(
                {'overrides': [{'style': 'def2', 'text': 'Second', 'old_start': 3.0,
                                'start': 3.5}]}))
            r = subprocess.run(
                [sys.executable, str(ROOT / 'retime_subs.py'), str(p / 'plan.json'),
                 str(p / 'in.ass'), str(p / 'out.ass'),
                 '--overrides', str(p / 'o1.json'),
                 '--overrides', str(p / 'o2.json')],
                capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            out = (p / 'out.ass').read_text()
            self.assertIn('Dialogue: 0,0:00:00.50,0:00:02.00,def2,,0,0,0,,Hello', out)
            self.assertIn('Dialogue: 0,0:00:03.50,0:00:04.00,def2,,0,0,0,,Second line', out)

    def test_video_file_rewrites_header_and_keeps_bom_crlf(self):
        ass = (b'\xef\xbb\xbf[Script Info]\r\n'
               b'Audio File: old.mkv\r\n'
               b'Video File: old.mkv\r\n'
               b'Title: keep me\r\n\r\n'
               b'[Events]\r\n'
               b'Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\r\n'
               b'Dialogue: 0,0:00:01.00,0:00:02.00,def2,,0,0,0,,Hello there\r\n')
        data, _ = rs.convert(ass, '.ass', self.m, video_file='new target.mkv')
        self.assertTrue(data.startswith(b'\xef\xbb\xbf'))
        self.assertIn(b'Audio File: new target.mkv\r\n', data)
        self.assertIn(b'Video File: new target.mkv\r\n', data)
        self.assertIn(b'Title: keep me\r\n', data)
        self.assertIn(b'Dialogue: 0,0:00:01.00,0:00:02.00,def2,,0,0,0,,Hello there\r\n', data)

    def test_video_file_missing_header_raises(self):
        with self.assertRaisesRegex(ValueError, 'Audio File'):
            rs.convert(self.ASS, '.ass', self.m, video_file='x.mkv')


class LiftOverlapTest(unittest.TestCase):
    m = rs.Mapper({'segments': [{'kind': 'audio', 'target_start': 0.0,
                                 'target_end': 100.0, 'source_start': 0.0,
                                 'speed': 1.0}]})
    ASS = (
        '[Script Info]\r\n'
        'PlayResY: 1080\r\n'
        '\r\n'
        '[V4+ Styles]\r\n'
        'Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, '
        'BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, '
        'BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\r\n'
        'Style: def2,Arial,72,&H0000FFFF,&H00FFFF00,&H00000008,&H80000008,0,0,0,0,100,100,0,0,1,6.75,0,2,23,23,86,0\r\n'
        'Style: mactitle,Georgia,108,&H0000FFFF,&H00FFFF00,&H00000008,&H80000008,-1,0,0,0,100,100,0,0,1,9,0,2,68,68,68,0\r\n'
        'Style: smallfont,Arial,50,&H0000FFFF,&H00FFFF00,&H00000008,&H80000008,0,0,0,0,100,100,0,0,1,9,0,2,68,68,68,0\r\n'
        '\r\n'
        '[Events]\r\n'
        'Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\r\n'
        'Dialogue: 0,0:00:10.00,0:00:12.00,mactitle,,0,0,0,,{\\pos(720,978.75)}Name Card\r\n'
        'Dialogue: 0,0:00:11.70,0:00:12.50,def2,,0,0,0,,Boundary line\r\n'
        'Dialogue: 0,0:00:11.85,0:00:12.50,def2,,0,0,0,,Short graze\r\n'
        'Dialogue: 0,0:00:11.50,0:00:12.50,def2,,0,0,0,,{\\pos(320,400)}Placed line\r\n'
        'Dialogue: 0,0:00:11.50,0:00:12.50,def2,,0,0,0,,{\\an8}Top line\r\n'
        'Dialogue: 0,0:00:11.50,0:00:12.50,def2,,0,0,0,,{\\c&HFFFF80&}Tagged line\r\n'
        'Dialogue: 0,0:00:20.00,0:00:22.00,mactitle,,0,0,0,,{\\pos(720,978.75)}Touch card\r\n'
        'Dialogue: 0,0:00:22.00,0:00:23.00,def2,,0,0,0,,Touching line\r\n'
        'Dialogue: 0,0:00:30.00,0:00:31.00,smallfont,,0,0,0,,{\\pos(720,1000)}Bottom credit\r\n'
        'Dialogue: 0,0:00:30.50,0:00:31.50,def2,,0,0,0,,Over credit\r\n'
        'Dialogue: 0,0:00:40.00,0:00:42.00,mactitle,,0,0,0,,{\\pos(720,100)}Top caption\r\n'
        'Dialogue: 0,0:00:40.50,0:00:41.50,def2,,0,0,0,,Under top caption\r\n'
        'Dialogue: 0,0:00:50.00,0:00:52.00,mactitle,,0,0,0,,{\\an8}Inline top card\r\n'
        'Dialogue: 0,0:00:50.50,0:00:51.50,def2,,0,0,0,,Under inline top\r\n'
        'Dialogue: 0,0:00:60.00,0:00:62.00,mactitle,,0,0,0,,{\\pos(720,978.75)}Lower card\r\n'
        'Dialogue: 0,0:00:60.50,0:00:61.50,def2,,0,0,0,,{\\a6\\pos(720,832.5)\\c&HFFFFFF&}Low placed\r\n'
        'Dialogue: 0,0:00:63.00,0:00:64.00,def2,,0,0,0,,{\\a6\\pos(720,900)}Lonely low\r\n'
    )

    def test_lifts_unpositioned_dialogue_on_any_bottom_overlap(self):
        out, lifted = rs.lift_dialogue_over_signs(self.ASS)
        self.assertEqual([m['text'] for m in lifted],
                         ['Boundary line', 'Short graze', 'Tagged line', 'Over credit',
                          'Low placed'])
        self.assertIn('0,0:00:11.70,0:00:12.50,def2,,0,0,0,,{\\an8}Boundary line', out)
        self.assertIn('0,0:00:11.50,0:00:12.50,def2,,0,0,0,,{\\an8}{\\c&HFFFF80&}Tagged line', out)
        self.assertIn('0,0:00:11.85,0:00:12.50,def2,,0,0,0,,{\\an8}Short graze', out)
        self.assertIn('0,0:00:30.50,0:00:31.50,def2,,0,0,0,,{\\an8}Over credit', out)
        self.assertIn('0,0:00:11.50,0:00:12.50,def2,,0,0,0,,{\\pos(320,400)}Placed line', out)
        self.assertIn('0,0:00:11.50,0:00:12.50,def2,,0,0,0,,{\\an8}Top line', out)
        self.assertIn('0,0:00:22.00,0:00:23.00,def2,,0,0,0,,Touching line', out)
        self.assertIn('0,0:00:40.50,0:00:41.50,def2,,0,0,0,,Under top caption', out)
        self.assertIn('0,0:00:50.50,0:00:51.50,def2,,0,0,0,,Under inline top', out)
        self.assertIn('0,0:00:10.00,0:00:12.00,mactitle,,0,0,0,,{\\pos(720,978.75)}Name Card', out)
        self.assertIn('0,0:00:60.50,0:00:61.50,def2,,0,0,0,,{\\an8}{\\c&HFFFFFF&}Low placed', out)
        self.assertIn('0,0:00:63.00,0:00:64.00,def2,,0,0,0,,{\\a6\\pos(720,900)}Lonely low', out)
        placed = [m for m in lifted if m['text'] == 'Low placed'][0]
        self.assertTrue(placed['repositioned'])
        self.assertEqual(placed['old_tag'], '\\a6')

    def test_no_mutation_when_nothing_to_lift(self):
        text = 'no signs here'
        out, lifted = rs.lift_dialogue_over_signs(text)
        self.assertEqual(out, text)
        self.assertEqual(lifted, [])

    def test_srt_is_not_lifted(self):
        data, _, lifted, reverted = rs.convert(b'1\n00:00:01,000 --> 00:00:02,000\nHi\n',
                                               '.srt', self.m, return_lifted=True)
        self.assertEqual(lifted, [])
        self.assertEqual(reverted, [])
        self.assertIn(b'Hi', data)

    def test_convert_applies_lift_by_default(self):
        data, _, lifted, reverted = rs.convert(self.ASS.encode(), '.ass', self.m,
                                               return_lifted=True)
        self.assertEqual(reverted, [])
        self.assertEqual(len(lifted), 5)
        self.assertIn(b'{\\an8}Boundary line', data)

    def test_convert_lift_false_keeps_low_dialogue_low(self):
        data, _, raised, reverted = rs.convert(self.ASS.encode(), '.ass', self.m,
                                               return_lifted=True, lift=False)
        self.assertEqual([r['text'] for r in reverted], ['Placed line', 'Top line'])
        self.assertTrue(raised)
        self.assertEqual(len(raised), 7)
        self.assertIn(b',def2,,0,0,0,,Boundary line', data)
        self.assertNotIn(b'{\\an8}Boundary line', data)
        self.assertIn(b'{\\a6\\pos(720,900)}Lonely low', data)


class RaiseLayerTest(unittest.TestCase):
    def setUp(self):
        self.ASS = LiftOverlapTest.ASS
        self.m = LiftOverlapTest.m

    def test_raises_overlapping_dialogue_above_bottom_signs(self):
        out, raised = rs.raise_dialogue_layer(self.ASS)
        names = [r['text'] for r in raised]
        self.assertIn('Boundary line', names)
        self.assertIn('Low placed', names)
        self.assertNotIn('Lonely low', names)       # overlaps nothing
        self.assertNotIn('Touching line', names)    # touching only
        self.assertNotIn('Under top caption', names)  # card is top-half
        self.assertIn('Dialogue: 1,0:00:11.70,0:00:12.50,def2,,0,0,0,,Boundary line', out)
        self.assertIn('Dialogue: 1,0:00:60.50,0:00:61.50,def2,,0,0,0,,{\\a6\\pos(720,832.5)', out)
        self.assertIn('Dialogue: 0,0:00:63.00,0:00:64.00,def2,,0,0,0,,{\\a6\\pos(720,900)}Lonely low', out)
        self.assertIn('Dialogue: 0,0:00:10.00,0:00:12.00,mactitle,,0,0,0,,{\\pos(720,978.75)}Name Card', out)

    def test_raises_one_above_the_highest_overlapping_layer(self):
        text = self.ASS.replace(
            'Dialogue: 0,0:00:10.00,0:00:12.00,mactitle,,0,0,0,,{\\pos(720,978.75)}Name Card',
            'Dialogue: 2,0:00:10.00,0:00:12.00,mactitle,,0,0,0,,{\\pos(720,978.75)}Name Card')
        out, raised = rs.raise_dialogue_layer(text)
        hit = [r for r in raised if r['text'] == 'Boundary line'][0]
        self.assertEqual(hit['layer'], 3)
        self.assertIn('Dialogue: 3,0:00:11.70,0:00:12.50,def2', out)

    def test_idempotent(self):
        out, _ = rs.raise_dialogue_layer(self.ASS)
        again, second = rs.raise_dialogue_layer(out)
        self.assertEqual(second, [])
        self.assertEqual(again, out)

    def test_timing_text_and_position_untouched(self):
        out, raised = rs.raise_dialogue_layer(self.ASS)
        a = [l for l in self.ASS.splitlines() if l.startswith('Dialogue:')]
        b = [l for l in out.splitlines() if l.startswith('Dialogue:')]
        self.assertEqual(len(a), len(b))
        changed = 0
        for x, y in zip(a, b):
            fa, fb = x.split(','), y.split(',')
            self.assertEqual(fa[1:], fb[1:], 'only Layer may change')
            if fa[0] != fb[0]:
                changed += 1
                self.assertEqual(fa[0], 'Dialogue: 0')
                self.assertEqual(fb[0], 'Dialogue: 1')
        self.assertEqual(changed, len(raised))


class ReadingTimeTest(unittest.TestCase):
    def test_dialogue_chars_strips_tags_and_newlines(self):
        text = "{\\an8}Hi\\Nthere {\\c&HFFFFFF&}y'all"
        self.assertEqual(rs.dialogue_chars(text), len("Hi there y'all"))

    def test_flags_short_fast_shrunk(self):
        cues = [
            dict(cue=1, start=0.0, end=2.0, source_start=0.0, source_end=2.0,
                 text='Hello there.'),
            dict(cue=2, start=10.0, end=10.5, source_start=10.0, source_end=10.5,
                 text='Short'),
            dict(cue=3, start=20.0, end=21.0, source_start=20.0, source_end=21.0,
                 text='x' * 30),
            dict(cue=4, start=30.0, end=32.0, source_start=30.0, source_end=33.5,
                 text='Slightly long.'),
        ]
        by = {f['cue']: f for f in rs.reading_time_flags(cues)}
        self.assertNotIn(1, by)
        self.assertEqual(by[2]['flags'], ['short'])
        self.assertEqual(by[3]['flags'], ['fast'])
        self.assertEqual(by[4]['flags'], ['shrunk'])
        self.assertAlmostEqual(by[4]['shrink'], 1.5)
        self.assertAlmostEqual(by[3]['cps'], 30.0)

    def test_report_includes_reading_flags_for_def2(self):
        text = ('[Script Info]\nTitle: t\n\n[Events]\n'
                'Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n'
                'Dialogue: 0,0:00:01.00,0:00:01.50,def2,,0,0,0,,Way too fast to read this line\n')
        plan = {'segments': [{'kind': 'audio', 'target_start': 0.0, 'target_end': 10.0,
                              'source_start': 0.0, 'speed': 1.0}]}
        out, report = rs.retime_ass(text, rs.Mapper(plan))
        flags = [r for r in report if 'flags' in r]
        self.assertEqual(len(flags), 1)
        self.assertEqual(flags[0]['flags'], ['short', 'fast'])


class CutAndMoveTest(unittest.TestCase):
    def test_cue_is_clipped_at_the_real_cut_not_an_earlier_jitter_gap(self):
        m = rs.Mapper({'segments': [
            {'kind': 'audio', 'target_start': 0.0, 'target_end': 10.0,
             'source_start': 0.0, 'speed': 1.0},
            {'kind': 'audio', 'target_start': 10.0, 'target_end': 12.0,
             'source_start': 10.05, 'speed': 1.0},      # 50 ms jitter
            {'kind': 'audio', 'target_start': 12.0, 'target_end': 30.0,
             'source_start': 20.0, 'speed': 1.0}]})     # real cut
        (ts, te, status), _ = m.map_interval(9.0, 21.0)
        self.assertAlmostEqual(ts, 9.0)
        self.assertAlmostEqual(te, 12.0)
        self.assertEqual(status, 'clipped: crosses source cut')

    def bottom(self, tag):
        text = ('[Script Info]\nPlayResY: 1080\n\n[Events]\nFormat: Layer, Start, End, '
                'Style, Name, MarginL, MarginR, MarginV, Effect, Text\n'
                'Dialogue: 0,0:00:01.00,0:00:02.00,x,,0,0,0,,{%s}T\n' % tag)
        _, _, cues, is_bottom, _ = rs._ass_layout(text)
        return is_bottom(cues[0])

    def test_move_times_are_not_y_values(self):
        self.assertFalse(self.bottom('\\move(300,100,300,120,0,2000)'))

    def test_move_that_ends_low_is_bottom(self):
        self.assertTrue(self.bottom('\\move(300,100,300,900,0,200)'))


class OverrideTimesTest(unittest.TestCase):
    ASS = ('[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, '
           'MarginV, Effect, Text\n'
           'Dialogue: 0,0:00:10.00,0:00:11.00,def2,,0,0,0,,Hello\n')

    def apply(self, **kw):
        return rs.apply_overrides(
            self.ASS, [dict(style='def2', text='Hello', old_start=10.0, **kw)])

    def test_start_after_existing_end_raises(self):
        with self.assertRaisesRegex(ValueError, 'end is not after start'):
            self.apply(start=11.2)

    def test_end_equal_to_start_raises(self):
        with self.assertRaisesRegex(ValueError, 'end is not after start'):
            self.apply(end=10.0)

    def test_start_only_before_end_still_applies(self):
        self.assertIn('0:00:10.50,0:00:11.00', self.apply(start=10.5))


class CentreCueXTest(unittest.TestCase):
    ASS = (
        '[Script Info]\r\n'
        'PlayResX: 1440\r\n'
        'PlayResY: 1080\r\n'
        '\r\n'
        '[V4+ Styles]\r\n'
        'Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, '
        'BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, '
        'BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\r\n'
        'Style: def2,Arial,72,&H0000FFFF,&H00FFFF00,&H00000008,&H80000008,0,0,0,0,100,100,0,0,1,6.75,0,2,23,23,86,0\r\n'
        'Style: mactitle,Georgia,108,&H0000FFFF,&H00FFFF00,&H00000008,&H80000008,-1,0,0,0,100,100,0,0,1,9,0,2,68,68,68,0\r\n'
        '\r\n'
        '[Events]\r\n'
        'Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\r\n'
        'Dialogue: 0,0:00:01.00,0:00:02.00,def2,,0,0,0,,{\\a6\\pos(679.5,839.25)}Dialogue off centre\r\n'
        'Dialogue: 0,0:00:03.00,0:00:04.00,def2,,0,0,0,,{\\pos(722,827)}Plain dialogue pos\r\n'
        'Dialogue: 0,0:00:05.00,0:00:06.00,def2,,0,0,0,,{\\move(699.75,900,733.5,900)}Moving line\r\n'
        'Dialogue: 0,0:00:07.00,0:00:08.00,def2,,0,0,0,,{\\an8\\pos(693,820)}Top-centre line\r\n'
        'Dialogue: 0,0:00:09.00,0:00:10.00,def2,,0,0,0,,{\\an4\\pos(300,400)}Left placed line\r\n'
        'Dialogue: 0,0:00:09.50,0:00:10.00,def2,,0,0,0,,{\\pos(300,500)}Centre anchored at 300\r\n'
        'Dialogue: 0,0:00:11.00,0:00:12.00,def2,,0,0,0,,{\\clip(0,0,1440,1080)\\pos(693,820)}Clipped line\r\n'
        'Dialogue: 0,0:00:13.00,0:00:14.00,mactitle,,0,0,0,,{\\pos(1046.25,978.75)}Sign card\r\n'
        'Dialogue: 0,0:00:15.00,0:00:16.00,mactitle,,0,0,0,,{\\pos(720,978.75)}Centred card\r\n'
        'Dialogue: 0,0:00:17.00,0:00:18.00,def2,,0,0,0,,Centred by style\r\n'
    )

    def test_recentres_centre_column_dialogue_only(self):
        out = rs.centre_cue_x(self.ASS)
        self.assertIn('{\\a6\\pos(720,839.25)}Dialogue off centre', out)
        self.assertIn('{\\pos(720,827)}Plain dialogue pos', out)
        self.assertIn('{\\move(720,900,720,900)}Moving line', out)
        self.assertIn('{\\an8\\pos(720,820)}Top-centre line', out)
        self.assertIn('{\\an4\\pos(300,400)}Left placed line', out)   # left anchor kept
        self.assertIn('{\\pos(720,500)}Centre anchored at 300', out)   # centre column recentred
        self.assertIn('{\\clip(0,0,1440,1080)\\pos(693,820)}Clipped line', out)
        self.assertIn('{\\pos(720,978.75)}Sign card', out)             # sign card centred too
        self.assertIn('{\\pos(720,978.75)}Centred card', out)
        self.assertIn('Centred by style', out)

    def test_karaoke_and_credit_styles_are_centred_too(self):
        text = (
            '[Script Info]\nPlayResX: 1440\nPlayResY: 1080\n\n[V4+ Styles]\n'
            'Format: Name, Alignment\nStyle: Kanji Karaoke op,8\nStyle: smallfont,2\n'
            '\n[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, '
            'MarginV, Effect, Text\n'
            'Dialogue: 0,0:00:01.00,0:00:02.00,Kanji Karaoke op,,0,0,0,,{\\pos(414,100)}Song\n'
            'Dialogue: 0,0:00:03.00,0:00:04.00,smallfont,,0,0,0,,{\\pos(614.25,900)}Credit\n'
            'Dialogue: 0,0:00:05.00,0:00:06.00,smallfont,,0,0,0,,{\\move(300,900,300,800)}Roll\n')
        out = rs.centre_cue_x(text)
        self.assertIn('{\\pos(720,100)}Song', out)
        self.assertIn('{\\pos(720,900)}Credit', out)
        self.assertIn('{\\move(720,900,720,800)}Roll', out)

    def test_convert_recentres_dialogue(self):
        text = self.ASS.replace('PlayResX: 1440', 'PlayResX: 1920').replace(
            '{\\a6\\pos(679.5,839.25)}', '{\\a6\\pos(800,839.25)}')
        out = rs.centre_cue_x(text)
        self.assertIn('{\\a6\\pos(960,839.25)}Dialogue off centre', out)

    def test_override_pos_x_is_recentred_even_if_not_720(self):
        out = rs.apply_overrides(self.ASS, [{'style': 'def2', 'text': 'Dialogue off centre',
                                             'old_start': 1.0, 'pos': [679, 821]}])
        out = rs.centre_cue_x(out)
        self.assertIn('{\\pos(720,821)}{\\a6}Dialogue off centre', out)

    def test_convert_keeps_override_pos_x(self):
        # Japanese-text alignment rule (2026-12-27): an override pos runs after
        # centre_cue_x, so an off-centre x survives the build.
        plan = {'segments': [{'kind': 'audio', 'target_start': 0.0,
                              'target_end': 20.0, 'source_start': 0.0, 'speed': 1.0}]}
        data, _ = rs.convert(self.ASS.encode(), '.ass', rs.Mapper(plan),
                             overrides=[{'style': 'mactitle', 'text': 'Sign card',
                                         'old_start': 13.0, 'pos': [434, 978.75]}],
                             lift=False)
        out = data.decode('utf-8-sig')
        self.assertIn('{\\pos(434,978.75)}Sign card', out)
        self.assertIn('{\\pos(720,978.75)}Centred card', out)


class StripTopDialogueTest(unittest.TestCase):
    ASS = (
        '[Script Info]\r\n'
        'PlayResY: 1080\r\n'
        '\r\n'
        '[V4+ Styles]\r\n'
        'Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, '
        'BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, '
        'BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\r\n'
        'Style: def2,Arial,72,&H0000FFFF,&H00FFFF00,&H00000008,&H80000008,0,0,0,0,100,100,0,0,1,6.75,0,2,23,23,86,0\r\n'
        'Style: mactitle,Georgia,108,&H0000FFFF,&H00FFFF00,&H00000008,&H80000008,-1,0,0,0,100,100,0,0,1,9,0,2,68,68,68,0\r\n'
        '\r\n'
        '[Events]\r\n'
        'Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\r\n'
        'Dialogue: 0,0:00:01.00,0:00:02.00,def2,,0,0,0,,{\\an8}Top line\r\n'
        'Dialogue: 0,0:00:02.00,0:00:03.00,def2,,0,0,0,,{\\an8\\i1\\c&HFFFF80&}Formatted top\r\n'
        'Dialogue: 0,0:00:03.00,0:00:04.00,def2,,0,0,0,,{\\a6\\c&HFFFF80&}Legacy top\r\n'
        'Dialogue: 0,0:00:04.00,0:00:05.00,def2,,0,0,0,,{\\an8\\pos(720,300)}Placed top\r\n'
        'Dialogue: 0,0:00:05.00,0:00:06.00,def2,,0,0,0,,{\\an8\\move(720,300,720,200)}Moving top\r\n'
        'Dialogue: 0,0:00:06.00,0:00:07.00,mactitle,,0,0,0,,{\\an8}Top card\r\n'
        'Dialogue: 0,0:00:07.00,0:00:08.00,def2,,0,0,0,,{\\a10}Legacy middle\r\n'
        'Dialogue: 0,0:00:08.00,0:00:09.00,def2,,0,0,0,,{\\alpha&H80&}Alpha fade\r\n'
        'Dialogue: 0,0:00:09.00,0:00:10.00,def2,,0,0,0,,{\\an80}Long tag\r\n'
        'Dialogue: 0,0:00:10.00,0:00:11.00,def2,,0,0,0,,{\\pos(720,200)\\an8}Pos then an8\r\n'
        'Dialogue: 0,0:00:11.00,0:00:12.00,def2,D,0,0,779,,{\\a6\\pos(720,708.75)\\i1}Raised line\r\n'
        'Dialogue: 0,0:00:12.00,0:00:13.00,def2,D,0,0,790,,Raised by margin\r\n'
        'Dialogue: 0,0:00:13.00,0:00:14.00,def2,D,0,0,785,,{\\a6\\pos(720,900)}Over the name\r\n'
        'Dialogue: 0,0:00:14.00,0:00:15.00,def2,,0,0,0,,{\\a6\\pos(720,776.25)}Three\\Nlow\\Nlines\r\n'
        'Dialogue: 0,0:00:15.00,0:00:16.00,def2,TITLE: next,0,0,626,,{\\a6\\pos(718,650)}Next title\r\n'
        'Dialogue: 0,0:00:16.00,0:00:17.00,def2,,0,0,0,,{\\pos(720,697.5)}Preview of the Next Episode\r\n'
    )

    def test_strips_top_alignment_from_unpositioned_dialogue(self):
        out, reverted = rs.strip_dialogue_top_alignment(self.ASS)
        self.assertIn(',def2,,0,0,0,,Top line\r\n', out)
        self.assertIn(',def2,,0,0,0,,{\\i1\\c&HFFFF80&}Formatted top\r\n', out)
        self.assertIn(',def2,,0,0,0,,{\\c&HFFFF80&}Legacy top\r\n', out)
        self.assertEqual([r['text'] for r in reverted],
                         ['Top line', 'Formatted top', 'Legacy top', 'Placed top',
                          'Moving top', 'Pos then an8', 'Raised line', 'Raised by margin'])

    def test_moves_raised_positioned_dialogue_to_the_bottom(self):
        out, _ = rs.strip_dialogue_top_alignment(self.ASS)
        for line in (',def2,,0,0,0,,Placed top', ',def2,,0,0,0,,Moving top',
                     ',def2,,0,0,0,,Pos then an8', ',def2,D,0,0,0,,{\\i1}Raised line',
                     ',def2,D,0,0,0,,Raised by margin'):
            self.assertIn(line + '\r\n', out)

    def test_keeps_low_dialogue_and_title_cards(self):
        out, _ = rs.strip_dialogue_top_alignment(self.ASS)
        for line in (',785,,{\\a6\\pos(720,900)}Over the name',
                     '{\\a6\\pos(720,776.25)}Three\\Nlow\\Nlines',
                     ',626,,{\\a6\\pos(718,650)}Next title',
                     '{\\pos(720,697.5)}Preview of the Next Episode'):
            self.assertIn(line, out)

    def test_keeps_a_white_title_card_in_the_dialogue_style(self):
        cards = ('{\\a6\\pos(384.75,209.25)}{\\c&HFFFFFF&}Sample Title',
                 '{\\a6}{\\c&HFFFFFF&}Sample Title Without Position')
        rows = ''.join('Dialogue: 0,0:22:0%d.00,0:22:0%d.50,def2,(null),0,608,207,,%s\r\n'
                       % (i, i, c) for i, c in enumerate(cards))
        out, reverted = rs.strip_dialogue_top_alignment(self.ASS + rows)
        self.assertTrue(out.endswith(rows))
        self.assertNotIn('Sample Title', [r['text'] for r in reverted])

    def test_title_card_needs_white_text_at_the_top(self):
        for raw in ('{\\a6\\c&HFFFF80&}Narration', '{\\an8}All ships, sortie.',
                    '{\\c&HFFFFFF&}White line at the bottom',
                    '{\\c&HFFFFFF&\\pos(720,1035)}Low sign', '{\\a6\\3c&HFFFFFF&}White outline'):
            self.assertFalse(rs.is_title_card('def2', raw), raw)
        self.assertFalse(rs.is_title_card('mactitle', '{\\a6}{\\c&HFFFFFF&}Sign'))

    def test_keeps_non_dialogue_and_other_tags(self):
        out, _ = rs.strip_dialogue_top_alignment(self.ASS)
        self.assertIn(',mactitle,,0,0,0,,{\\an8}Top card', out)
        self.assertIn('{\\a10}Legacy middle', out)
        self.assertIn('{\\alpha&H80&}Alpha fade', out)
        self.assertIn('{\\an80}Long tag', out)

    def test_idempotent(self):
        once, _ = rs.strip_dialogue_top_alignment(self.ASS)
        twice, reverted = rs.strip_dialogue_top_alignment(once)
        self.assertEqual(once, twice)
        self.assertEqual(reverted, [])

    def test_no_mutation_when_nothing_to_strip(self):
        text, reverted = rs.strip_dialogue_top_alignment('not an ass file\n')
        self.assertEqual(text, 'not an ass file\n')
        self.assertEqual(reverted, [])


if __name__ == '__main__':
    unittest.main()