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


if __name__ == '__main__':
    unittest.main()
