import unittest

try:
    import numpy as np
    import title_align as ta
    HAVE_NUMPY = True
except ImportError:  # pragma: no cover
    HAVE_NUMPY = False


@unittest.skipUnless(HAVE_NUMPY, 'needs numpy')
class TextBlocksTest(unittest.TestCase):
    def _frame(self):
        im = np.zeros((1080, 1440), np.uint8)
        im[100:170, 200:700] = 255          # the caption block
        im[130:140, 1000:1003] = 255        # a stray star column
        im[500:560, 900:1300] = 255         # second block, lower
        return im

    def test_star_column_does_not_stretch_the_bbox(self):
        bl = ta.text_blocks(self._frame())
        self.assertEqual(len(bl), 2)
        self.assertEqual(bl[0], (200, 699, 100, 169))
        self.assertEqual(bl[1], (900, 1299, 500, 559))

    def test_word_spacing_stays_one_block(self):
        im = np.zeros((1080, 1440), np.uint8)
        im[100:170, 200:400] = 255
        im[100:170, 430:700] = 255          # 30 px gap < colgap
        bl = ta.text_blocks(im)
        self.assertEqual(bl, [(200, 699, 100, 169)])


@unittest.skipUnless(HAVE_NUMPY, 'needs numpy')
class BlockPickScaleTest(unittest.TestCase):
    def test_cue_y_is_scaled_to_frame_rows(self):
        # PlayResY 480 on a 1080-row frame: cue y=300 -> 675 px.
        blocks = [(0, 100, 300, 560), (0, 100, 600, 700)]
        res_y, h, y = 480.0, 1080, 300.0
        y_px = y * h / res_y
        blk = min(blocks, key=lambda b: abs(b[3] - y_px))
        self.assertEqual(blk[3], 700)
        # the unscaled comparison would have picked the other block
        blk_wrong = min(blocks, key=lambda b: abs(b[3] - y))
        self.assertEqual(blk_wrong[3], 560)


@unittest.skipUnless(HAVE_NUMPY, 'needs numpy')
class TitlePositionTest(unittest.TestCase):
    """The rule moves x only: y must stay where the cue renders now."""

    def overrides(self, text_field, alignment=2, marginv=0, style='SeriesTitle'):
        import contextlib
        import io
        import json
        import sys
        import tempfile
        from pathlib import Path
        from unittest import mock
        im = np.zeros((1080, 1440), np.uint8)
        im[330:400, 900:1300] = 255                 # Japanese title, off centre
        with tempfile.TemporaryDirectory() as td:
            ass, out = Path(td) / 'a.ass', Path(td) / 'o.json'
            ass.write_text(
                '[Script Info]\nPlayResX: 1440\nPlayResY: 1080\n\n[V4+ Styles]\n'
                'Format: Name, Alignment, MarginV\nStyle: %s,%d,60\n\n[Events]\n'
                'Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, '
                'Effect, Text\nDialogue: 0,0:00:01.00,0:00:03.00,%s,,0,0,%d,,%s\n'
                % (style, alignment, style, marginv, text_field))
            argv = ['ta', 'v.mkv', str(ass), '--out', str(out)]
            with mock.patch.object(ta, 'frame', lambda v, t: im), \
                    mock.patch.object(sys, 'argv', argv), \
                    contextlib.redirect_stdout(io.StringIO()):
                ta.main()
            return [o['pos'] for o in json.loads(out.read_text())]

    def test_cue_without_pos_keeps_its_style_anchor(self):
        self.assertEqual(self.overrides('Title'), [[1099.5, 1020.0]])

    def test_cue_margin_beats_the_style_margin(self):
        self.assertEqual(self.overrides('Title', marginv=100), [[1099.5, 980.0]])

    def test_cue_with_pos_keeps_its_y(self):
        self.assertEqual(self.overrides('{\\pos(720,390)}Title'), [[1099.5, 390.0]])

    def test_unknown_anchor_is_skipped(self):
        self.assertEqual(self.overrides('Title', alignment=8), [])
        self.assertEqual(self.overrides('{\\an8}Title'), [])
        self.assertEqual(self.overrides('{\\a6}Title'), [])
        self.assertEqual(self.overrides('{\\move(720,300,720,900)}Title'), [])

    def test_dialogue_style_title_card_is_measured(self):
        self.assertEqual(self.overrides('{\\a6\\pos(384,390)}{\\c&HFFFFFF&}Title', style='def2'),
                         [[1099.5, 390.0]])
        with self.assertRaisesRegex(SystemExit, 'no title-card cues matched'):
            self.overrides('Ordinary line', style='def2')

    def test_default_styles_skip_bottom_sign_captions(self):
        with self.assertRaisesRegex(SystemExit, 'no title-card cues matched'):
            self.overrides('{\\pos(720,900)}Sign', style='mactitle')
        self.assertEqual(len(self.overrides('{\\pos(720,900)}Name', style='OtherTitle')), 1)


if __name__ == '__main__':
    unittest.main()
