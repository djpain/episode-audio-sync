#!/usr/bin/env python3
"""Unit tests for resolve_fonts.py. Run: python3 -m unittest discover -s tests -v"""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import resolve_fonts as rf  # noqa: E402

ASS = """[Script Info]
Title: test

[V4+ Styles]
Format: Name, Fontname, Fontsize
Style: Default,Gandhi Sans,60
Style: Signs,Arial,50

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:01.00,0:00:02.00,Signs,,0,0,0,,{\\fnAlexandria\\b1}Hello
Comment: 0,0:00:01.00,0:00:02.00,Signs,,0,0,0,,{\\fnIgnored}No
"""


def fake_families(path):
    return {
        'old.ttf': {'old font'},
        'new1.ttf': {'new font'},
        'new2.ttf': {'new font'},
        'other.ttf': {'other font'},
        'a.ttf': {'new font'},
    }.get(Path(path).name, set())


class AssFamiliesTest(unittest.TestCase):
    def test_styles_and_fn_overrides_in_order(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / 'a.ass'
            p.write_text(ASS, encoding='utf-8')
            self.assertEqual(rf.ass_families(p),
                             ['Gandhi Sans', 'Arial', 'Alexandria'])

    def test_plain_text_subtitle_has_no_families(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / 'a.srt'
            p.write_text('1\n00:00:01,000 --> 00:00:02,000\nHi\n')
            self.assertEqual(rf.ass_families(p), [])


class ResolveTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.work = self.root / 'work'
        (self.work / 'fonts').mkdir(parents=True)
        (self.work / 'fonts' / 'old.ttf').write_bytes(b'old')
        (self.work / 'fonts.tsv').write_text(
            'old.ttf\tapplication/x-truetype-font\n')
        self.dir1 = self.root / 'dir1'
        self.dir1.mkdir()
        self.dir2 = self.root / 'dir2'
        self.dir2.mkdir()
        self.ass = self.root / 'a.ass'
        self.ass.write_text(ASS)

    def tearDown(self):
        self.tmp.cleanup()

    def test_font_already_in_the_folder_is_still_listed(self):
        for d in (self.dir1, self.work / 'fonts'):
            (d / 'new1.ttf').write_bytes(b'same')
        (self.work / 'fonts.tsv').unlink()
        ass = self.root / 'one.ass'
        ass.write_text('[V4+ Styles]\nFormat: Name, Fontname\n'
                       'Style: Default,New Font\n')
        with mock.patch.object(rf, 'font_families', side_effect=fake_families):
            rows = rf.resolve(self.work, [ass], [str(self.dir1)])
        self.assertEqual([n for n, _ in rows], ['new1.ttf'])
        self.assertIn('new1.ttf', (self.work / 'fonts.tsv').read_text())

    def test_first_font_dir_wins_per_family(self):
        def fams(path):
            return {
                'old.ttf': {'old font'},
                'new1.ttf': {'new font'},
                'a.ttf': {'new font'},
            }.get(Path(path).name, set())
        (self.dir1 / 'new1.ttf').write_bytes(b'n1')
        (self.dir2 / 'a.ttf').write_bytes(b'a')
        ass = self.root / 'one.ass'
        ass.write_text('[V4+ Styles]\nFormat: Name, Fontname\n'
                       'Style: Default,New Font\n')
        with mock.patch.object(rf, 'font_families', side_effect=fams):
            rows = rf.resolve(self.work, [ass],
                              [str(self.dir1), str(self.dir2)])
        self.assertEqual([n for n, _ in rows], ['old.ttf', 'new1.ttf'])
        self.assertFalse((self.work / 'fonts' / 'a.ttf').exists())

    def test_missing_family_raises(self):
        (self.dir1 / 'new1.ttf').write_bytes(b'n1')
        with mock.patch.object(rf, 'font_families', side_effect=fake_families):
            with self.assertRaises(rf.FontError) as cm:
                rf.resolve(self.work, [self.ass], [str(self.dir1)])
        self.assertIn('Gandhi Sans', str(cm.exception))

    def test_resolves_all_families_and_copies_all_faces_sorted(self):
        # Make every ASS family resolvable by name so resolve completes.
        def fams(path):
            n = Path(path).name
            return {
                'old.ttf': {'gandhi sans'},
                'new1.ttf': {'arial'},
                'new2.ttf': {'alexandria'},
                'new3.ttf': {'arial'},
                'other.ttf': {'other font'},
            }.get(n, set())
        (self.dir1 / 'new1.ttf').write_bytes(b'n1')
        (self.dir1 / 'new2.ttf').write_bytes(b'n2')
        (self.dir1 / 'new3.ttf').write_bytes(b'n3')
        (self.dir1 / 'other.ttf').write_bytes(b'o')
        with mock.patch.object(rf, 'font_families', side_effect=fams):
            rows = rf.resolve(self.work, [self.ass], [str(self.dir1)])
        self.assertEqual([n for n, _ in rows],
                         ['old.ttf', 'new1.ttf', 'new2.ttf', 'new3.ttf'])
        self.assertFalse((self.work / 'fonts' / 'other.ttf').exists())
        lines = (self.work / 'fonts.tsv').read_text().splitlines()
        self.assertEqual(lines[0], 'old.ttf\tapplication/x-truetype-font')
        self.assertEqual(lines[1], 'new1.ttf\tapplication/x-truetype-font')

    def test_nothing_missing_leaves_fonts_tsv_unchanged(self):
        (self.work / 'fonts.tsv').write_text(
            'old.ttf\tapplication/x-truetype-font\n')
        ass = self.root / 'plain.ass'
        ass.write_text('[V4+ Styles]\nFormat: Name, Fontname\n'
                       'Style: Default,Old Font\n')
        with mock.patch.object(rf, 'font_families', side_effect=fake_families):
            rows = rf.resolve(self.work, [ass], [str(self.dir1)])
        self.assertEqual(rows, [('old.ttf', 'application/x-truetype-font')])
        self.assertEqual(list((self.work / 'fonts').iterdir()),
                         [self.work / 'fonts' / 'old.ttf'])


ASS_ITALIC = """[Script Info]
Title: test

[V4+ Styles]
Format: Name, Fontname, Italic
Style: Default,Arial,0
Style: Song,Arial,-1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:01.00,0:00:02.00,Default,,0,0,0,,{\\i1}Hello
Dialogue: 0,0:00:03.00,0:00:04.00,Song,,0,0,0,,World
"""


class ItalicFaceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.work = self.root / 'work'
        (self.work / 'fonts').mkdir(parents=True)
        (self.work / 'fonts' / 'regular.ttf').write_bytes(b'reg')
        (self.work / 'fonts.tsv').write_text(
            'regular.ttf\tapplication/x-truetype-font\n')
        self.dir1 = self.root / 'dir1'
        self.dir1.mkdir()
        self.dir2 = self.root / 'dir2'
        self.dir2.mkdir()
        (self.dir1 / 'arial-regular.ttf').write_bytes(b'r')
        (self.dir2 / 'arial-italic.ttf').write_bytes(b'i')
        self.ass = self.root / 'a.ass'
        self.ass.write_text(ASS_ITALIC)

    def tearDown(self):
        self.tmp.cleanup()

    def test_italic_families_detected(self):
        self.assertEqual(rf.ass_italic_families(self.ass), ['Arial'])
        self.assertEqual(rf.ass_families(self.ass), ['Arial'])

    def test_italic_face_copied_from_later_dir_only(self):
        def fams(path):
            return {
                'regular.ttf': {'arial'},
                'arial-regular.ttf': {'arial'},
                'arial-italic.ttf': {'arial'},
            }.get(Path(path).name, set())

        def ital(path):
            return Path(path).name == 'arial-italic.ttf'

        with mock.patch.object(rf, 'font_families', side_effect=fams), \
                mock.patch.object(rf, 'font_italic', side_effect=ital):
            rows = rf.resolve(self.work, [self.ass],
                              [str(self.dir1), str(self.dir2)])
        self.assertEqual([n for n, _ in rows],
                         ['regular.ttf', 'arial-italic.ttf'])
        self.assertFalse((self.work / 'fonts' / 'arial-regular.ttf').exists())


if __name__ == '__main__':
    unittest.main()
