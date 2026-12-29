#!/usr/bin/env python3
"""Unit tests for verify_subs.py. Run: python3 -m unittest discover -s tests -v"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import verify_subs as vs  # noqa: E402

ASS = """[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:01.00,0:00:02.50,def2,,0,0,0,,Hello
Dialogue: 0,0:00:03.00,0:00:04.00,Signs,,0,0,0,,Sign
Dialogue: 0,0:00:05.00,0:00:06.50,def2,,0,0,0,,Later
Comment: 0,0:00:01.00,0:00:02.50,def2,,0,0,0,,Not a cue
"""


class TestVerifySubs(unittest.TestCase):
    def test_parse_cues_filters_style_and_exclude(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / 't.ass'
            p.write_text(ASS)
            cues = vs.parse_cues(p, ['def2'])
            self.assertEqual([c['text'] for c in cues], ['Hello', 'Later'])
            cues = vs.parse_cues(p, ['def2'], exclude=[(4.0, 10.0)])
            self.assertEqual([c['text'] for c in cues], ['Hello'])

    def test_utterance_onsets_uses_gaps_and_segment_starts(self):
        segs = [
            {'start': 1.0, 'end': 2.0, 'words': [
                {'start': 1.0, 'end': 1.4}, {'start': 1.5, 'end': 1.9}]},
            {'start': 5.0, 'end': 5.5, 'words': [{'start': 5.0, 'end': 5.5}]},
        ]
        # 1.5 is only 0.1 s after 1.4, so it is not an onset.
        self.assertEqual(vs.utterance_onsets(segs, gap=0.3), [1.0, 5.0])

    def test_utterance_onsets_detects_pause_inside_segment(self):
        segs = [{'start': 0.0, 'end': 2.5, 'words': [
            {'start': 0.0, 'end': 1.0}, {'start': 1.6, 'end': 2.5}]}]
        self.assertEqual(vs.utterance_onsets(segs, gap=0.3), [0.0, 1.6])

    def test_match_and_summary(self):
        cues = [dict(start=1.1, end=2.0, style='def2', text='a'),
                dict(start=3.0, end=4.0, style='def2', text='b'),
                dict(start=20.0, end=21.0, style='def2', text='c')]
        rows = vs.match_cues(cues, [1.0, 3.5], max_match=1.5)
        self.assertEqual([r['offset_ms'] for r in rows], [100.0, -500.0, None])
        s = vs.summarize(rows, len(cues))
        self.assertEqual((s['n_matched'], s['n_unmatched']), (2, 1))
        self.assertEqual(s['mean_ms'], -200.0)

    @staticmethod
    def rows(offset_ms, step=10, end=1400):
        """One matched line every ``step`` seconds; offset_ms(t) is its offset."""
        return [dict(start=float(t), offset_ms=float(offset_ms(t))) for t in range(0, end, step)]

    def test_gate_passes_steady_timing(self):
        self.assertEqual(vs.gate_problems(self.rows(lambda t: 200 + 250 * (t % 3 - 1))), [])

    def test_gate_flags_constant_offset_drift_and_a_jump(self):
        for name, f in (('late', lambda t: 600), ('early', lambda t: -200),
                        ('drift', lambda t: -300 + 0.8 * t),
                        ('jump', lambda t: 200 if t < 1080 else -400)):
            with self.subTest(name):
                self.assertTrue(vs.gate_problems(self.rows(f)))

    def test_gate_names_the_part_that_is_off(self):
        problems = vs.gate_problems(self.rows(lambda t: 800 if 360 <= t < 540 else 200))
        self.assertEqual(problems, ['6:00-9:00: +600 ms from the usual offset (18 lines)'])

    def test_gate_flags_random_matches_that_average_out(self):
        # subtitles that are seconds off meet a random line: offsets spread around 0
        problems = vs.gate_problems(self.rows(lambda t: (t * 7 % 290) * 10 - 1450 + 150))
        self.assertEqual(len(problems), 1)
        self.assertIn('lines are within', problems[0])

    def test_gate_does_not_pass_what_it_cannot_measure(self):
        self.assertTrue(vs.gate_problems([]))
        self.assertTrue(vs.gate_problems(self.rows(lambda t: 200, step=60)))
        lost = [dict(start=float(t), offset_ms=None) for t in range(0, 1400, 10)]
        self.assertTrue(vs.gate_problems(lost))

    def test_uncovered_speech(self):
        segs = [{'start': 1.0, 'end': 2.5, 'text': 'x'},
                {'start': 5.0, 'end': 6.5, 'text': 'y'}]
        cues = [dict(start=1.2, end=2.0)]
        out = vs.uncovered_speech(segs, cues, min_speech=1.0)
        self.assertEqual([(r['start'], r['end']) for r in out], [(5.0, 6.5)])

    def test_load_or_transcribe_uses_valid_cache(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td)
            audio = p / 'a.wav'
            audio.write_bytes(b'not audio')
            digest = vs.sha256_file(audio)
            cache_path = p / 'w.json'
            segs = [{'start': 1.0, 'end': 2.0, 'text': 'x'}]
            cache_path.write_text(json.dumps(
                {'model': 'm', 'audio_sha256': digest, 'segments': segs}))
            cache, got = vs.load_or_transcribe(audio, cache_path, 'm')
            self.assertEqual(got, digest)
            self.assertEqual(cache['segments'], segs)


if __name__ == '__main__':
    unittest.main()
