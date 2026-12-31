#!/usr/bin/env python3
"""Tests for audit.py and the audit additions to verify_subs.py."""
import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import audit  # noqa: E402

HEAD = ('[Script Info]\nPlayResX: 1440\nPlayResY: 1080\n\n[V4+ Styles]\nFormat: Name, Fontname, Fontsize, Alignment, MarginV\n'
        'Style: def2,Arial,72,2,86\nStyle: mactitle,Georgia,60,2,20\n\n[Events]\n'
        'Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n')


def ass(*rows):
    t = lambda s: f'{int(s // 3600)}:{int(s // 60) % 60:02d}:{s % 60:05.2f}'
    return HEAD + ''.join(f'Dialogue: 0,{t(a)},{t(b)},{style},,0,0,0,,{text}\n' for a, b, style, text in rows)


class TestManifest(unittest.TestCase):
    def test_header_and_relative_paths(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / 'episodes.tsv'
            p.write_text('ep\ttarget\tsrc1\tsubs\tdialogue_styles\n'
                         '001\ttarget.mkv\tsrc.mkv\tsub.ass\tMain\n')
            row, = audit.read_manifest(p)
            self.assertEqual(row['ep'], '001')
            self.assertEqual(row['target'], str(Path(td) / 'target.mkv'))
            self.assertEqual(row['subs'], str(Path(td) / 'sub.ass'))
            self.assertEqual(row['dialogue_styles'], 'Main')
            self.assertEqual(row['src2'], '')

    def test_no_header_uses_positions(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / 'episodes.tsv'
            p.write_text('001\ttarget.mkv\tsrc.mkv\n')
            row, = audit.read_manifest(p)
            self.assertEqual((row['target'], row['src1']), (str(Path(td) / 'target.mkv'), str(Path(td) / 'src.mkv')))


class TestSubtitles(unittest.TestCase):
    def test_a_line_that_leaves_too_early_is_found(self):
        source = ass((282.25, 286.08, 'def2', 'We could\\Ndepend on his help.'), (290, 292, 'def2', 'Yes.'), (300, 303, 'def2', 'Well...'))
        made = ass((190.28, 190.83, 'def2', '{\\pos(720,900)}We could\\Ndepend on his help.'), (195, 197, 'def2', 'Yes.'), (205, 207.6, 'def2', 'Well...'))
        self.assertEqual([(c['start'], round(was, 2)) for c, was in audit.shortened(source, made, 1330, {'def2'})], [(190.28, 3.83)])

    def test_a_line_cut_by_the_end_of_the_video_is_fine(self):
        self.assertFalse(audit.shortened(ass((100, 104, 'def2', 'Another page turns.')), ass((9, 10, 'def2', 'Another page turns.')), 10.0, {'def2'}))

    def test_subtitle_faults(self):
        text = ass((5, 7, 'def2', 'In episode 3 of something'), (1340, 1342, 'def2', 'Next time, episode 21'), (1343, 1345, 'def2', 'Episode 22'),
                   (1200, 1203, 'def2', '??? Someone'), (1349, 1360, 'def2', 'Too long'), (50, 52, 'def2', 'Twice'), (50, 52, 'def2', 'Twice'))
        got = audit.subtitle_faults(21, text, 1350.0, {'def2'})
        self.assertEqual(sorted(k for k, _ in got), ['FAIL', 'FAIL', 'FAIL'])
        said = ' | '.join(w for _, w in got)
        for part in ('names episode 21', 'past the end', 'in the file 2 times'):
            self.assertIn(part, said)
        self.assertNotIn('???', said)
        self.assertNotIn('names episode 3', said)
        self.assertNotIn('names episode 22', said)

    def test_a_caption_that_only_flashes_at_the_end_is_found(self):
        text = ass((1331.12, 1331.33, 'def2', 'Preview of the Next Episode'), (1328, 1331.33, 'def2', 'Another page turns.'), (100, 100.3, 'def2', 'No!'))
        self.assertEqual([(k, 'flashes' in w) for k, w in audit.subtitle_faults(11, text, 1331.35, {'def2'})], [('FAIL', True)])

    def test_duplicates_ignore_styles_outside_the_given_set(self):
        """A card and a dialogue line at the same time are not 'in the file twice' when only dialogue styles are checked."""
        text = ass((50, 52, 'mactitle', 'Name'), (50, 52, 'mactitle', 'Name'))
        self.assertFalse(audit.subtitle_faults(1, text, 100.0, {'def2'}))
        self.assertEqual(len(audit.subtitle_faults(1, text, 100.0, None)), 1)


class TestKnown(unittest.TestCase):
    def test_known_findings_belong_to_one_episode(self):
        rows = [['7', 'the sound ends', 'as in the target']]
        self.assertEqual(audit.known(7, 'length: the sound ends 0.8 s before the picture', rows), 'as in the target')
        self.assertIsNone(audit.known(8, 'length: the sound ends 0.8 s before the picture', rows))

    def test_a_known_repeat_does_not_hide_another_one(self):
        """One join that stays on purpose must not hide a second one in the same track."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            seg = lambda t, end, source: dict(kind='audio', target_start=t, target_end=end, source_start=source, speed=1.0)
            joined = {1: [seg(0.0, 10.0, 5.0), seg(10.0, 20.0, 14.8), seg(20.0, 40.0, 25.0)],
                      2: [seg(0.0, 10.0, 5.0), seg(10.0, 20.0, 14.8), seg(20.0, 40.0, 24.6)]}
            a = audit.Audit(12, 'x', {}, tmp)
            a.mux = {'streams': []}
            a.target_audio, a.sound_labels = 0, ['a', 'b']
            a.names = {'a': 'Track A', 'b': 'Track B'}
            a.known = [['12', 'Track A repeats no sound: 0:10.00', 'steady background']]
            a.sound = {l: np.full(40 * audit.rp.SR, 0.1) for l in a.sound_labels}
            for l in a.sound_labels:
                (tmp / f'ep012/fix_{l}').mkdir(parents=True)
            flat = [seg(0.0, 40.0, 5.0)]
            for bseg, fails in ((flat, False), (joined[2], True)):
                (tmp / 'ep012/fix_a/plan.json').write_text(json.dumps(dict(segments=joined[1])))
                (tmp / 'ep012/fix_b/plan.json').write_text(json.dumps(dict(segments=bseg)))
                a.failed = False
                a.joins()
                self.assertIs(a.failed, fails)


class TestSkips(unittest.TestCase):
    def test_no_mux_is_incomplete_not_a_pass(self):
        with tempfile.TemporaryDirectory() as td:
            a = audit.Audit(1, 'x', {}, Path(td), mux=None)
            a.sync()
            a.joins()
            self.assertTrue(a.incomplete)
            self.assertFalse(a.failed)
            self.assertEqual(a.exit_code(), 2)

    def test_missing_plan_is_incomplete(self):
        with tempfile.TemporaryDirectory() as td:
            a = audit.Audit(1, 'x', {}, Path(td), mux={'streams': []})
            a.target_audio, a.sound_labels = 0, ['src1_aac_2ch']
            a.sync()
            self.assertTrue(a.incomplete)
            self.assertEqual(a.exit_code(), 2)

    def test_no_whisper_and_no_cache_is_reported_with_the_fix(self):
        with tempfile.TemporaryDirectory() as td:
            a = audit.Audit(1, 'x', {}, Path(td))
            with mock.patch('audit.importlib.util.find_spec', return_value=None):
                ok, why = a.whisper_ok()
            self.assertFalse(ok)
            self.assertIn('uv sync --extra whisper', why)
            (Path(td) / 'ep001').mkdir()
            (Path(td) / 'ep001/whisper.json').write_text('{}')
            with mock.patch('audit.importlib.util.find_spec', return_value=None):
                self.assertTrue(a.whisper_ok()[0])

    def test_a_known_finding_never_hides_a_skip(self):
        with tempfile.TemporaryDirectory() as td:
            a = audit.Audit(1, 'x', {}, Path(td))
            a.known = [['1', 'tracks, names, order and defaults', 'old']]
            a.skip('tracks, names, order and defaults', 'mux.json: not recorded')
            self.assertTrue(a.incomplete)
            self.assertFalse(a.failed)


class TestLayout(unittest.TestCase):
    def test_none_in_the_expectation_accepts_any_value(self):
        got = ('audio', 'flac', 6, 'Surround', False)
        self.assertTrue(audit.one_track(got, ('audio', 'flac', None, 'Surround', False)))
        self.assertFalse(audit.one_track(got, ('audio', 'flac', 2, 'Surround', False)))
        self.assertFalse(audit.one_track(got, ('audio', 'flac', 6, 'Stereo', False)))

    def test_expected_layout_follows_mux_json_and_the_target(self):
        with tempfile.TemporaryDirectory() as td:
            a = audit.Audit(1, 'x', {}, Path(td))
            a.mux = {'streams': [dict(type='video'), dict(type='audio', label='target', title='Original', default=True),
                                 dict(type='audio', label='src1', title='Track 1', channels=2, default=False),
                                 dict(type='subtitle', label='subs', title='Subs', default=True)]}
            a.target_info = [dict(codec_type='video', codec_name='h264'),
                             dict(codec_type='audio', codec_name='pcm_s24le', channels=2)]
            a.audio_entries = a.mux['streams'][1:3]
            want = a.expected_layout()
            self.assertEqual(want[0], ('video', 'h264', None, None, True))
            self.assertEqual(want[1], ('audio', 'pcm', 2, 'Original', True))
            self.assertEqual(want[2], ('audio', 'flac', 2, 'Track 1', False))
            self.assertEqual(want[3], ('subtitle', 'ass', None, 'Subs', True))

    def test_a_wrong_output_does_not_match_the_record(self):
        with tempfile.TemporaryDirectory() as td:
            a = audit.Audit(1, 'x', {}, Path(td))
            a.mux = {'streams': [dict(type='video'), dict(type='audio', label='src1', title='Track 1', channels=2, default=False)]}
            a.target_info = [dict(codec_type='video', codec_name='h264'), dict(codec_type='audio', codec_name='aac', channels=2)]
            a.audio_entries = a.mux['streams'][1:]
            want = a.expected_layout()
            good = [('video', 'h264', None, None, True), ('audio', 'flac', 2, 'Track 1', False)]
            bad = [('video', 'h264', None, None, True), ('audio', 'flac', 2, 'Other title', False)]
            self.assertTrue(audit.same_tracks(good, want))
            self.assertFalse(audit.same_tracks(bad, want))


class TestSoundChecks(unittest.TestCase):
    def test_a_word_removed_by_a_misplaced_cut_is_found(self):
        sr = audit.rp.SR
        sound = np.random.default_rng(1).standard_normal(20 * sr) * 0.05
        capture, other = sound + 0.0005, sound.copy()
        other[int(9.3 * sr):int(9.8 * sr)] = 0
        seg = lambda t, end, source: dict(kind='audio', target_start=t, target_end=end, source_start=source, speed=1.0)
        cut = [seg(0.0, 10.0, 5.0), seg(10.0, 20.0, 16.2)]
        (at, long), = audit.cg.lost_at_cuts(other, [sound, capture], cut)
        self.assertLess(abs(at - 9.3), 0.1)
        self.assertLess(abs(long - 0.5), 0.1)
        self.assertFalse(audit.cg.lost_at_cuts(sound, [sound, capture], cut))
        self.assertFalse(audit.cg.lost_at_cuts(other, [sound, capture], [seg(0.0, 20.0, 5.0)]))   # no cut: the disc is like that
        self.assertFalse(audit.cg.lost_at_cuts(other, [other, capture], cut))                      # only the capture has it


class TestSubtitleApproval(unittest.TestCase):
    def test_a_known_subtitle_finding_does_not_hide_another_one(self):
        """One short line accepted on purpose must not hide a second short line, or a caption at the edge."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            a = audit.Audit(12, 'x', {}, tmp)
            a.x, a.end, a.target = tmp, 1330.0, 'none'
            a.known = [['12', 'Subs B lines stay as long as in the source: 0:05.00', 'cut in the video'],
                       ['12', 'Subs B captions are inside the picture: 0:01.00', 'readable']]
            a.source = lambda key, i: ass((100, 104, 'def2', 'First line.'), (110, 114, 'def2', 'Second line.'))
            a.whisper_ok = lambda: (False, 'no whisper in this test')
            a.dialogue, a.caption_styles = ['def2'], ['mactitle']
            with mock.patch('audit.sc.Renderer', lambda *_: object()), \
                 mock.patch('audit.subprocess.run', lambda *_, **__: subprocess.CompletedProcess([], 0, ' 0 with mask intersection', '')):
                for second, edges, fails in ((19, (1,), False), (16, (1,), True), (19, (1, 2), True)):
                    text = ass((5, 6, 'def2', 'First line.'), (15, second, 'def2', 'Second line.'))
                    ass_file = tmp / 'sub0.ass'
                    ass_file.write_text(text)
                    a.text, a.sub_files = {'Subs B': text}, {'Subs B': (0, 'subs2', str(ass_file))}
                    a.failed = a.incomplete = False
                    with mock.patch('audit.ce.captions', lambda *_: [(0, dict(start=t, text='Name'), 0, 0, 0, 0, ['bottom']) for t in edges]):
                        a.subtitles()
                    self.assertIs(a.failed, fails)


class TestMuxRecord(unittest.TestCase):
    def test_the_mux_stage_record_is_what_the_audit_reads(self):
        """Run the mux stage's record writer with sample entries and feed the JSON to the audit."""
        src = (ROOT / 'sync-episodes.sh').read_text()
        m = re.search(r'"\$PY" - "\$DIR/mux\.json" .*?<<\'PY\'\n(.*?)\nPY', src, re.S)
        self.assertTrue(m, 'the mux.json writer is not in sync-episodes.sh')
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / 'mux.json'
            r = subprocess.run([sys.executable, '-c', m.group(1), str(out), 'src1',
                                'audio\tsrc1_aac_2ch\tTrack 1\t0', 'audio\ttarget\tOriginal\t1',
                                'subtitle\tsubs\tSubs A\t1'], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            mux = json.loads(out.read_text())
            self.assertEqual(mux['chapters'], {'from': 'src1'})
            a = audit.Audit(1, 'x', {}, Path(td), mux=mux)
            a.target_info = [dict(codec_type='video', codec_name='h264'),
                             dict(codec_type='audio', codec_name='aac', channels=2)]
            a.audio_entries = [s for s in mux['streams'] if s.get('type') == 'audio']
            self.assertEqual(a.expected_layout(), [('video', 'h264', None, None, True),
                                                   ('audio', 'flac', None, 'Track 1', False),
                                                   ('audio', 'aac', 2, 'Original', True),
                                                   ('subtitle', 'ass', None, 'Subs A', True)])


class TestWhisperCache(unittest.TestCase):
    def test_the_cache_is_reused_and_a_new_language_transcribes_again(self):
        import verify_subs as vs
        with tempfile.TemporaryDirectory() as td:
            audio = Path(td) / 'a.mka'
            audio.write_bytes(b'x')
            cache = Path(td) / 'w.json'
            calls = []

            def fake(audio_path, model_name, language='ja', **kw):
                calls.append(language)
                return dict(model=model_name, language=language, segments=[])

            with mock.patch.object(vs, 'transcribe', fake):
                vs.load_or_transcribe(audio, cache, 'large-v3')
                vs.load_or_transcribe(audio, cache, 'large-v3')
                vs.load_or_transcribe(audio, cache, 'large-v3', language='en')
                vs.load_or_transcribe(audio, cache, 'large-v3')
            self.assertEqual(calls, ['ja', 'en', 'ja'])


class TestWhisperCli(unittest.TestCase):
    def test_verify_subs_help_lists_the_language_flag(self):
        r = subprocess.run([sys.executable, str(ROOT / 'verify_subs.py'), '--help'], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('--language', r.stdout)


if __name__ == '__main__':
    unittest.main()
