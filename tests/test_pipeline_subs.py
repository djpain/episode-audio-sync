#!/usr/bin/env python3
"""Integration tests for sync-episodes.sh subtitle retime columns.

Run: python3 -m unittest discover -s tests -v
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / 'sync-episodes.sh'

COLS = ['ep', 'target', 'src1', 'src2', 'out', 'subs', 'subs_ref',
        'sync_args', 'chapters_from', 'subs2', 'subs2_title', 'audio_order',
        'audio_titles', 'cover_from', 'font_dirs', 'subs_title',
        'subs_plan', 'subs_overrides', 'subs2_overrides']

ASS = """[Script Info]
ScriptType: v4.00+

[V4+ Styles]
Format: Name, Fontname, Fontsize
Style: def2,,20

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:05.00,0:00:06.00,def2,,0,0,0,,Hello
Dialogue: 0,0:00:15.00,0:00:16.00,def2,,0,0,0,,World
"""

# A source-timeline raw file: its Video File header names the subber's own cut.
ASS_VF = ASS.replace('[V4+ Styles]',
                     '[Aegisub Project Garbage]\n'
                     'Video File: other project.mkv\n\n[V4+ Styles]')

PLAN = {'segments': [
    {'kind': 'audio', 'target_start': 0.0, 'target_end': 10.0,
     'source_start': 4.0, 'speed': 1.0},
    {'kind': 'audio', 'target_start': 10.0, 'target_end': 20.0,
     'source_start': 14.0, 'speed': 1.0},
]}


def need_tools():
    missing = [t for t in ('bash', 'ffmpeg', 'ffprobe') if not shutil.which(t)]
    return f'missing {", ".join(missing)}' if missing else ''


@unittest.skipIf(need_tools(), need_tools())
class SubsStageTest(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.addCleanup(self.td.cleanup)
        self.d = Path(self.td.name)
        self.work = self.d / 'work'
        self.ep = self.work / 'ep001'
        self.ep.mkdir(parents=True)
        for stage in ('probe', 'extract', 'sync', 'refine', 'verify'):
            (self.ep / f'.{stage}.done').touch()
        (self.ep / 'streams.tsv').write_text('')
        self.target = self.d / 'target.mkv'
        self.target.write_bytes(b'0')
        self.raw1 = self.d / 'raw1.ass'
        self.raw1.write_text(ASS, encoding='utf-8')
        self.raw2 = self.d / 'raw2.ass'
        self.raw2.write_text(ASS, encoding='utf-8')
        self.plan = self.d / 'plan.json'
        self.plan.write_text(json.dumps(PLAN), encoding='utf-8')
        self.ov_hello = self.d / 'ov_hello.json'
        self.ov_hello.write_text(json.dumps([
            {'style': 'def2', 'text': 'Hello', 'old_start': 1.0,
             'start': 7.0, 'end': 8.0}]), encoding='utf-8')
        self.ov_world = self.d / 'ov_world.json'
        self.ov_world.write_text(json.dumps([
            {'style': 'def2', 'text': 'World', 'old_start': 11.0,
             'start': 12.0, 'end': 13.0}]), encoding='utf-8')
        self.ov2 = self.d / 'ov2.json'
        self.ov2.write_text(json.dumps([
            {'style': 'def2', 'text': 'Hello', 'old_start': 1.0,
             'start': 2.0, 'end': 3.0}]), encoding='utf-8')
        self.out = self.d / 'out.mkv'
        self.manifest = self.d / 'manifest.tsv'

    def write_manifest(self, ncols=19, **values):
        row = {c: '' for c in COLS}
        row.update(ep='001', target=str(self.target), out=str(self.out),
                   subs=str(self.raw1), subs_ref='target')
        for k, v in values.items():
            row[k] = str(v)
        names = COLS[:ncols]
        self.manifest.write_text(
            '\t'.join(names) + '\n' + '\t'.join(row[n] for n in names) + '\n',
            encoding='utf-8')

    def run_subs(self):
        env = os.environ.copy()
        env['AUTOSYNC_PY'] = sys.executable
        env['AUTOSYNC_BIN'] = shutil.which('true') or '/bin/true'
        return subprocess.run(
            ['bash', str(SCRIPT), '--manifest', str(self.manifest),
             '--work', str(self.work), '--only', '1', '--stop-after', 'subs'],
            env=env, capture_output=True, text=True)

    def log(self):
        return (self.ep / 'run.log').read_text(encoding='utf-8')

    def test_legacy_16_columns_copies_target_timed(self):
        self.write_manifest(ncols=16, subs2=str(self.raw2))
        cp = self.run_subs()
        self.assertEqual(cp.returncode, 0, cp.stdout + cp.stderr)
        self.assertEqual((self.ep / 'subtitles.ass').read_bytes(),
                         self.raw1.read_bytes())
        self.assertEqual((self.ep / 'subtitles2.ass').read_bytes(),
                         self.raw2.read_bytes())
        self.assertTrue((self.ep / '.subs.done').exists())

    @unittest.skipIf(os.geteuid() == 0, 'root ignores directory permissions')
    def test_old_fonts_that_cannot_be_removed_stop_the_build(self):
        # the leftover fonts were not listed again, so the MKV got no fonts at all
        fonts = self.ep / 'fonts'
        fonts.mkdir()
        (fonts / 'old.ttf').write_bytes(b'font')
        fonts.chmod(0o555)
        self.addCleanup(fonts.chmod, 0o755)
        self.write_manifest(ncols=16, subs2=str(self.raw2))
        cp = self.run_subs()
        self.assertNotEqual(cp.returncode, 0, cp.stdout + cp.stderr)
        self.assertIn('cannot remove', self.log())
        self.assertFalse((self.ep / '.subs.done').exists())

    def test_plan_and_overrides_retime_both_tracks(self):
        self.write_manifest(
            subs=str(self.raw1), subs2=str(self.raw2),
            subs_plan=str(self.plan),
            subs_overrides=f'{self.ov_hello}:{self.ov_world}',
            subs2_overrides=str(self.ov2))
        cp = self.run_subs()
        self.assertEqual(cp.returncode, 0, cp.stdout + cp.stderr)
        text1 = (self.ep / 'subtitles.ass').read_text(encoding='utf-8')
        text2 = (self.ep / 'subtitles2.ass').read_text(encoding='utf-8')
        self.assertIn('Dialogue: 0,0:00:07.00,0:00:08.00,def2,,0,0,0,,Hello',
                      text1)
        self.assertIn('Dialogue: 0,0:00:12.00,0:00:13.00,def2,,0,0,0,,World',
                      text1)
        self.assertIn('Dialogue: 0,0:00:02.00,0:00:03.00,def2,,0,0,0,,Hello',
                      text2)
        self.assertIn('Dialogue: 0,0:00:11.00,0:00:12.00,def2,,0,0,0,,World',
                      text2)

    def test_retimed_subs2_source_video_header_is_not_checked(self):
        # Both ep6 raw ASS files carry a foreign Video File header. A subs2
        # retimed through the plan is timed to the target by construction, so
        # the header must not trip needs_review.
        self.raw2.write_text(ASS_VF, encoding='utf-8')
        self.write_manifest(subs=str(self.raw1), subs2=str(self.raw2),
                            subs_plan=str(self.plan))
        cp = self.run_subs()
        self.assertEqual(cp.returncode, 0, cp.stdout + cp.stderr)
        self.assertTrue((self.ep / 'subtitles2.ass').exists())
        self.assertFalse((self.ep / 'needs_review').exists())

    def test_copied_subs2_foreign_video_header_needs_review(self):
        self.raw2.write_text(ASS_VF, encoding='utf-8')
        self.write_manifest(ncols=16, subs2=str(self.raw2))
        cp = self.run_subs()
        self.assertNotEqual(cp.returncode, 0)
        self.assertIn('subs2 timing header', cp.stdout + cp.stderr)
        self.assertTrue((self.ep / 'needs_review').exists())

    def test_overrides_without_plan_use_ref_plan(self):
        self.ep.joinpath('fix_src1').mkdir()
        (self.ep / 'fix_src1' / 'plan.json').write_text(
            json.dumps(PLAN), encoding='utf-8')
        (self.ep / 'streams.tsv').write_text(
            f'{self.d / "s.mkv"}\tsrc1\t0\tdesc\tlang\n')
        self.write_manifest(subs_ref='src1',
                            subs_overrides=str(self.ov_hello))
        cp = self.run_subs()
        self.assertEqual(cp.returncode, 0, cp.stdout + cp.stderr)
        text = (self.ep / 'subtitles.ass').read_text(encoding='utf-8')
        self.assertIn('Dialogue: 0,0:00:07.00,0:00:08.00,def2,,0,0,0,,Hello',
                      text)
        self.assertIn('Dialogue: 0,0:00:11.00,0:00:12.00,def2,,0,0,0,,World',
                      text)

    def test_missing_override_fails_cleanly(self):
        self.write_manifest(subs_plan=str(self.plan),
                            subs_overrides=str(self.d / 'nope.json'))
        cp = self.run_subs()
        self.assertNotEqual(cp.returncode, 0)
        self.assertIn('override not found', self.log())
        self.assertFalse((self.ep / 'subtitles.ass').exists())
        self.assertFalse((self.ep / '.subs.done').exists())

    def test_missing_plan_fails_cleanly(self):
        self.write_manifest(subs_plan=str(self.d / 'nope.json'),
                            subs_overrides=str(self.ov_hello))
        cp = self.run_subs()
        self.assertNotEqual(cp.returncode, 0)
        self.assertIn('plan not found', self.log())
        self.assertFalse((self.ep / 'subtitles.ass').exists())
        self.assertFalse((self.ep / '.subs.done').exists())

    def test_bad_override_leaves_no_partial_output(self):
        bad = self.d / 'bad.json'
        bad.write_text(json.dumps([
            {'style': 'def2', 'text': 'Missing', 'old_start': 1.0,
             'start': 2.0, 'end': 3.0}]), encoding='utf-8')
        self.write_manifest(subs_plan=str(self.plan),
                            subs_overrides=str(bad))
        cp = self.run_subs()
        self.assertNotEqual(cp.returncode, 0)
        self.assertIn('retime_subs failed', self.log())
        self.assertFalse((self.ep / 'subtitles.ass').exists())
        self.assertFalse((self.ep / '.subtitles.tmp.ass').exists())
        self.assertFalse((self.ep / '.subs.done').exists())

    def test_changed_input_invalidates_subs_and_mux_markers(self):
        self.write_manifest(subs_plan=str(self.plan),
                            subs_overrides=str(self.ov_hello))
        cp = self.run_subs()
        self.assertEqual(cp.returncode, 0, cp.stdout + cp.stderr)
        (self.ep / '.mux.done').touch()
        self.ov_hello.write_text(json.dumps([
            {'style': 'def2', 'text': 'Hello', 'old_start': 1.0,
             'start': 9.0, 'end': 9.5}]), encoding='utf-8')
        future = (self.ep / '.subs.done').stat().st_mtime + 60
        os.utime(self.ov_hello, (future, future))
        cp = self.run_subs()
        self.assertEqual(cp.returncode, 0, cp.stdout + cp.stderr)
        self.assertFalse((self.ep / '.mux.done').exists())
        self.assertIn('redoing subs and mux', self.log())
        text = (self.ep / 'subtitles.ass').read_text(encoding='utf-8')
        self.assertIn('Dialogue: 0,0:00:09.00,0:00:09.50,def2,,0,0,0,,Hello',
                      text)


@unittest.skipIf(need_tools(), need_tools())
class RunnerStatusTest(unittest.TestCase):
    """The exit status must match what really happened."""

    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.d = Path(td.name)
        self.ep = self.d / 'work' / 'ep001'
        self.ep.mkdir(parents=True)
        for stage in ('probe', 'extract', 'sync', 'refine', 'verify', 'subs', 'chapters'):
            (self.ep / f'.{stage}.done').touch()
        (self.ep / 'streams.tsv').write_text('')
        self.target = self.d / 'target.mkv'
        subprocess.run(
            ['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=size=64x64:duration=1',
             '-f', 'lavfi', '-i', 'sine=duration=1', '-c:v', 'mpeg4', '-c:a', 'flac',
             str(self.target)], check=True)
        self.out = self.d / 'out.mkv'
        self.manifest = self.d / 'm.tsv'
        self.manifest.write_text(f'001\t{self.target}\t\t\t{self.out}\n')
        self.env = dict(os.environ, AUTOSYNC_PY=sys.executable,
                        AUTOSYNC_BIN=shutil.which('true'))

    def run_script(self, *args):
        return subprocess.run(
            ['bash', str(SCRIPT), '--manifest', str(self.manifest),
             '--work', str(self.d / 'work'), *args],
            env=self.env, capture_output=True, text=True)

    def write_dialogue(self, late):
        """Subtitles ``late`` seconds after the usual 0.2 s, and the cached speech."""
        clock = lambda t: f'{int(t // 3600)}:{int(t % 3600 // 60):02d}:{t % 60:05.2f}'
        times = range(5, 1200, 10)
        head = ASS[:ASS.index('Dialogue:')]
        (self.ep / 'subtitles.ass').write_text(head + ''.join(
            f'Dialogue: 0,{clock(t + 0.2 + late)},{clock(t + 2)},def2,,0,0,0,,Line\n'
            for t in times))
        audio = self.ep / 'target_audio.mka'
        audio.write_bytes(b'audio')
        (self.ep / 'whisper.json').write_text(json.dumps(dict(
            model='large-v3', audio_sha256=hashlib.sha256(b'audio').hexdigest(),
            segments=[dict(start=float(t), end=t + 2.0, text='x') for t in times])))

    def test_mistimed_dialogue_is_not_muxed(self):
        self.write_dialogue(late=0.6)
        cp = self.run_script()
        self.assertEqual(cp.returncode, 1, cp.stdout + cp.stderr)
        self.assertIn('NEEDS_REVIEW', cp.stdout)
        self.assertIn('usual offset', (self.ep / 'speech_check.log').read_text())
        self.assertFalse(self.out.exists())
        self.assertFalse((self.ep / '.mux.done').exists())

    def test_well_timed_dialogue_passes_the_speech_check(self):
        self.write_dialogue(late=0.0)
        self.run_script()
        self.assertIn('speech check OK', (self.ep / 'speech_check.log').read_text())
        self.assertFalse((self.ep / 'needs_review').exists())

    def test_failed_final_rename_fails_the_episode(self):
        stub = self.d / 'bin'
        stub.mkdir()
        (stub / 'mv').write_text('#!/bin/sh\nexit 1\n')
        (stub / 'mv').chmod(0o755)
        self.env['PATH'] = f"{stub}:{self.env['PATH']}"
        cp = self.run_script()
        self.assertTrue((self.d / 'out.part.mkv').exists(), cp.stdout + cp.stderr)
        self.assertNotEqual(cp.returncode, 0)
        self.assertNotIn('ep001: OK', cp.stdout)
        self.assertFalse((self.ep / '.mux.done').exists())
        self.assertIn('rename failed', (self.ep / 'run.log').read_text())

    def test_only_accepts_any_zero_padding(self):
        for value in ('1', '01', '001'):
            with self.subTest(only=value):
                cp = self.run_script('--only', value, '--stop-after', 'chapters')
                self.assertIn('episodes=1', cp.stdout, cp.stderr)
                self.assertEqual(cp.returncode, 0)

    def test_only_with_unknown_episode_fails(self):
        cp = self.run_script('--only', '1,99', '--stop-after', 'chapters')
        self.assertNotEqual(cp.returncode, 0)
        self.assertIn('not in the manifest: 99', cp.stderr)

    def test_edited_overrides_redo_only_their_own_episode(self):
        rows = []
        for n in ('001', '002'):
            ep = self.d / 'work' / f'ep{n}'
            ep.mkdir(exist_ok=True)
            (ep / 'streams.tsv').write_text('')
            files = {k: self.d / f'{n}_{k}' for k in ('raw.ass', 'plan.json', 'ov.json')}
            files['raw.ass'].write_text(ASS)
            files['plan.json'].write_text(json.dumps(PLAN))
            files['ov.json'].write_text('[]')
            for p in files.values():
                os.utime(p, (1000, 1000))
            for stage in ('probe', 'extract', 'sync', 'refine', 'verify', 'subs', 'chapters'):
                (ep / f'.{stage}.done').touch()
                os.utime(ep / f'.{stage}.done', (2000, 2000))
            row = dict.fromkeys(COLS, '')
            row.update(ep=n, target=str(self.target), out=str(self.d / f'{n}.mkv'),
                       subs=str(files['raw.ass']), subs_ref='target',
                       subs_plan=str(files['plan.json']), subs_overrides=str(files['ov.json']))
            rows.append('\t'.join(row[c] for c in COLS))
        os.utime(self.d / '001_ov.json', (3000, 3000))      # only ep001 was edited
        self.manifest.write_text('\n'.join(rows) + '\n')
        cp = self.run_script('--stop-after', 'subs')
        self.assertEqual(cp.returncode, 0, cp.stdout + cp.stderr)
        note = 'subtitle inputs newer'
        self.assertIn(note, (self.d / 'work/ep001/run.log').read_text())
        log2 = self.d / 'work/ep002/run.log'
        self.assertNotIn(note, log2.read_text() if log2.exists() else '')


if __name__ == '__main__':
    unittest.main()
