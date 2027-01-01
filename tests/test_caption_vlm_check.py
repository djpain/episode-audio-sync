"""Tests for caption_vlm_check.py.  A fake reader stands in for the model."""
import io
import json
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

import numpy as np
from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import caption_vlm_check as cv  # noqa: E402

BAND = (690, 1010)


def picture(*bars):
    """Black 1440x1080 frame with white bars (x0, x1, y0, y1) as text lines."""
    im = Image.new('RGB', (1440, 1080))
    for x0, x1, y0, y1 in bars:
        ImageDraw.Draw(im).rectangle([x0, y0, x1, y1], fill=(255, 255, 255))
    return im


def reader(text='見本', first=None):
    """Read bars as text lines; ``first`` replaces the first (full-width) answer."""
    calls = []

    def ask(im):
        calls.append(im.size)
        if first is not None and len(calls) == 1:
            return first
        a = np.asarray(im.convert('L')) > 128
        rows = np.where(a.any(1))[0]
        out = []
        for run in np.split(rows, np.where(np.diff(rows) > 1)[0] + 1):
            if len(run):
                xs = np.where(a[run[0]:run[-1] + 1].any(0))[0]
                out.append(dict(bbox_2d=[xs[0] * 1000 / im.width, run[0] * 1000 / im.height,
                                         xs[-1] * 1000 / im.width, run[-1] * 1000 / im.height],
                                text=text))
        return out
    return ask


class MeasureTest(unittest.TestCase):
    def centre(self, im, ask):
        m = cv.measure(ask, im, BAND)
        return None if m is None else (m['x0'] + m['x1']) / 2

    def test_zoom_corrects_a_sloppy_first_read(self):
        sloppy = [dict(bbox_2d=[330, 300, 700, 480], text='見本')]
        im = picture((400, 900, 800, 850))
        self.assertAlmostEqual(self.centre(im, reader(first=sloppy)), 650, delta=2)

    def test_two_line_caption_uses_the_widest_extent(self):
        only_first = [dict(bbox_2d=[540, 30, 776, 220], text='見本')]    # misses line 2
        im = picture((778, 1118, 700, 760), (585, 1310, 790, 850))
        self.assertAlmostEqual(self.centre(im, reader(first=only_first)), 947.5, delta=2)

    def test_a_wider_line_in_another_script_does_not_move_the_ends(self):
        boxes = reader()

        def ask(im):
            lines = [dict(q, text='見本' if q['bbox_2d'][1] < 500 else 'Beispiel')
                     for q in boxes(im)]
            if im.width == 1440:        # the full-width read puts the end far too far right
                lines[0]['bbox_2d'][2] = 900
            return lines
        im = picture((523, 934, 790, 840), (270, 1180, 880, 960))
        self.assertAlmostEqual(self.centre(im, ask), 728.5, delta=2)

    def test_line_that_runs_to_the_frame_edge(self):
        self.assertAlmostEqual(self.centre(picture((10, 1400, 800, 850)), reader()), 705, delta=2)

    def test_no_text_is_not_measured(self):
        self.assertIsNone(cv.measure(reader(), picture(), BAND))

    def test_edges_that_never_agree_are_not_measured(self):
        n = iter(range(1000))

        def ask(im):
            k = next(n) * 40 % 300
            return [dict(bbox_2d=[200 + k, 300, 700 - k, 480], text='見本')]
        self.assertIsNone(cv.measure(ask, picture(), BAND))


class LinesTest(unittest.TestCase):
    def test_japanese_lines_win_over_other_text(self):
        lines = [dict(text='見本'), dict(text='Sample')]
        self.assertEqual(cv.caption_lines(lines), lines[:1])

    def test_other_text_is_used_when_there_is_no_japanese(self):
        lines = [dict(text='Beispiel')]
        self.assertEqual(cv.caption_lines(lines), lines)

    def test_unusable_replies_give_no_lines(self):
        for reply in ('', 'no text', '[{"bbox_2d": [1, 2', '{"a": 1}',
                      '[{"bbox_2d": [5, 5, 5, 9], "text": "x"}]'):
            self.assertEqual(cv.parse_reply(reply), [])


class TimingTest(unittest.TestCase):
    def test_verdicts(self):
        for seen, want in (((False, True, True, False), []),
                           ((False, False, True, False), ['starts early']),
                           ((True, True, True, False), ['starts late']),
                           ((False, True, True, True), ['ends early']),
                           ((False, True, False, False), ['ends late'])):
            self.assertEqual(cv.timing_flags(seen), want)

    def test_another_caption_is_not_the_same_text(self):
        self.assertTrue(cv.same_text('見本艦隊司令', '見本艦隊司合'))
        self.assertFalse(cv.same_text('見本艦隊司令', '別人'))
        self.assertFalse(cv.same_text('見本', ''))


HEAD = ('[Script Info]\nPlayResX: 640\nPlayResY: 480\n\n[Events]\n'
        'Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n')


def line(style, text, start='0:00:01.00'):
    return f'Dialogue: 0,{start},0:00:04.00,{style},,0,0,0,,{text}\n'


class CueTest(unittest.TestCase):
    def test_same_cue_on_both_tracks_is_measured_once(self):
        a = HEAD + line('mactitle', '{\\pos(320,435)}Sample')
        cues, skipped = cv.cue_list([a, a], ['mactitle'])
        self.assertEqual([(c['x'], c['tracks']) for c in cues], [(0.5, [1, 2])])
        self.assertEqual(skipped, 0)

    def test_tracks_with_different_x_are_both_checked(self):
        cues, _ = cv.cue_list([HEAD + line('mactitle', '{\\pos(320,435)}A'),
                               HEAD + line('mactitle', '{\\pos(480,435)}A')], ['mactitle'])
        self.assertEqual([c['x'] for c in cues], [0.5, 0.75])

    def test_only_lower_half_cues_of_the_wanted_style(self):
        text = HEAD + line('def2', 'talk') + line('mactitle', '{\\pos(320,60)}Card') \
            + line('mactitle', 'no pos')
        cues, skipped = cv.cue_list([text], ['mactitle'])
        self.assertEqual([(c['text'], c['x']) for c in cues], [('no pos', 0.5)])
        self.assertEqual(skipped, 1)


class CheckTest(unittest.TestCase):
    CUE = dict(start=1.0, end=4.0, x=650 / 1440, text='Sample', style='mactitle', tracks=[1])

    def check(self, x, frames):
        ask = reader()
        return cv.check_cue(ask, frames, dict(self.CUE, x=x / 1440))

    @staticmethod
    def frames(t):
        return picture((400, 900, 800, 850)) if 1.0 <= t <= 4.0 else picture()

    def test_agreement(self):
        self.assertEqual(self.check(655, self.frames)['flags'], [])

    def test_wrong_position_is_flagged(self):
        r = self.check(500, self.frames)
        self.assertEqual(r['flags'], ['off centre'])
        self.assertAlmostEqual(r['off'], -150, delta=2)

    def test_unreadable_caption_is_flagged_not_passed(self):
        self.assertEqual(self.check(650, lambda t: picture())['flags'], ['unread'])

    def test_wrong_times_are_flagged(self):
        self.assertEqual(self.check(650, lambda t: self.frames(t - 0.5))['flags'],
                         ['starts early', 'ends early'])


class FakeResponse(io.BytesIO):
    def __init__(self, payload):
        super().__init__(json.dumps(payload).encode())


class ModelTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.endpoint = Path(folder.name) / 'endpoint.txt'
        self.endpoint.write_text('URL: http://test/v1\nAPI key: k\n', encoding='utf-8')
        self.chats = []         # (timeout, body) of each chat request

    def start(self, chat):
        """A Model on a fake server; chat() makes the answer to a chat request."""
        def urlopen(req, timeout=None):
            if req.full_url.endswith('/v1/models'):
                return FakeResponse({'data': [{'id': 'test-model'}]})
            self.chats.append((timeout, json.loads(req.data)))
            return chat(req)
        patch = mock.patch.object(cv.urllib.request, 'urlopen', urlopen)
        patch.start()
        self.addCleanup(patch.stop)
        return cv.Model(self.endpoint)

    def test_the_reply_is_forced_to_have_a_line(self):
        content = '[{"bbox_2d": [0, 0, 100, 50], "text": "One"}]'
        model = self.start(lambda req: FakeResponse(
            {'choices': [{'message': {'content': content}}]}))
        self.assertEqual(model(Image.new('RGB', (64, 64))),
                         [dict(bbox_2d=[0, 0, 100, 50], text='One')])
        for _, body in self.chats:
            self.assertEqual(body['model'], 'test-model')
            self.assertEqual(body['chat_template_kwargs'], {'enable_thinking': False})
            schema = body['response_format']['json_schema']['schema']
            self.assertEqual((schema['minItems'], schema['maxItems']), (1, 12))
            box = schema['items']['properties']['bbox_2d']
            self.assertEqual((box['minItems'], box['maxItems']), (4, 4))

    def test_startup_waits_for_a_server_that_still_has_to_load_the_model(self):
        self.start(lambda req: FakeResponse({'choices': [{'message': {'content': '[]'}}]}))
        self.assertEqual(len(self.chats), 1)
        self.assertGreaterEqual(self.chats[0][0], 300)

    def test_a_rejected_request_stops_the_run_at_startup(self):
        def reject(req):
            raise urllib.error.HTTPError(req.full_url, 400, 'Bad Request', {}, None)
        with self.assertRaises(OSError):
            self.start(reject)


if __name__ == '__main__':
    unittest.main()
