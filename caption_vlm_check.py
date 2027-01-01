#!/usr/bin/env python3
"""Double-check sign caption positions and times with a vision model.

    caption_vlm_check.py VIDEO ASS [ASS ...] --out REPORT.json
        [--sheets DIR] [--style mactitle] [--endpoint FILE]

VIDEO is the plain picture (no burned subtitles) on the timeline of the ASS
files; the ASS files are the tracks to check, for example a trial build.

The model never sees the subtitles or the values under test.  It gets plain
frames, boxes the burned-in text and transcribes it; this script compares:

- position: the centre of the burned-in Japanese text (all its lines; other
  text only if there is no Japanese) against the cue's x.  A full-width read is
  only good to tens of pixels, so each end of the text is read again in zoomed
  windows, and two windows must agree.
- times: the caption must be readable just inside the cue's start and end and
  not readable just outside.

Only centre-anchored cues in the lower half of the picture are checked; the
number of skipped cues is printed.  This is a check, not a source of values:
look at the frame before you change anything that it flags.  A caption that the
model cannot read is flagged ``unread``, never passed.

The endpoint FILE has a ``URL:`` line and an ``API key:`` line for an
OpenAI-style chat server.  Exit status: 0 no flags, 1 flags, 2 cannot run.
"""
import argparse
import base64
import difflib
import io
import json
import re
import subprocess
import sys
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PIL import Image, ImageDraw

import sign_collisions as sc
import title_align as ta

W, H = 1440, 1080           # every frame is scaled to this; all pixel values use it
BAND = (690, 1010)          # rows that hold a lower-third caption
WINDOW = 480                # width of a zoomed read
OFFSETS = (0.35, 0.5, 0.65, 0.25)   # where in the window the expected end sits
AGREE = 10                  # px: two zoomed reads of one end must be this close
BORDER = 6                  # px: text this close to a window side may continue outside
TOLERANCE = 20              # px: larger distances from the text centre are flagged
EDGE = 0.2                  # s: how far from a cue edge the timing reads are
SAME = 0.6                  # similarity for "the same caption text"
WORKERS = 4
TIMEOUT = 300               # s: a server that loads the model on demand can need 100

JAPANESE = re.compile('[\u3040-\u30ff\u3400-\u9fff]')
# The model likes to answer "no text" for text that is easy to read, so the reply must
# have at least one line.  On a picture without text it invents one; that cannot pass,
# because the timing reads compare the text and two zoomed reads must agree.
PROMPT = ('Detect every line of text in the image. Answer only with a JSON list, one object '
          'per line of text: [{"bbox_2d": [x1, y1, x2, y2], "text": "..."}]')
SCHEMA = {'type': 'array', 'minItems': 1, 'maxItems': 12, 'items': {
    'type': 'object', 'required': ['bbox_2d', 'text'], 'properties': {
        'bbox_2d': {'type': 'array', 'items': {'type': 'integer'},
                    'minItems': 4, 'maxItems': 4},
        'text': {'type': 'string'}}}}


def parse_reply(text):
    """Text lines of a model reply; [] when it is not usable."""
    try:
        data = json.loads(text)
        return [d for d in data
                if len(d['bbox_2d']) == 4 and d['text'].strip()
                and d['bbox_2d'][2] > d['bbox_2d'][0] and d['bbox_2d'][3] > d['bbox_2d'][1]]
    except (ValueError, TypeError, KeyError):
        return []


class Model:
    """Chat endpoint; calling it with an image returns the text lines."""

    def __init__(self, path):
        t = Path(path).expanduser().read_text(encoding='utf-8')
        url, key = (re.search(p, t) for p in (r'URL:\s*(\S+)', r'API key:\s*(\S+)'))
        if not url or not key:
            raise ValueError(f'{path} needs a "URL:" line and an "API key:" line')
        self.base, self.key = url[1].rstrip('./').removesuffix('/v1'), key[1]
        self.name = self._call('/v1/models')['data'][0]['id']
        # Loads the model if the server has not done so, and stops the run when the server
        # rejects the request; later, a rejected request only marks its cue unread.
        self(Image.new('RGB', (64, 64)))

    def _call(self, path, body=None):
        req = urllib.request.Request(
            self.base + path, data=None if body is None else json.dumps(body).encode(),
            headers={'Authorization': 'Bearer ' + self.key, 'Content-Type': 'application/json'})
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            return json.loads(r.read())

    def __call__(self, im):
        png = io.BytesIO()
        im.save(png, 'PNG')
        d = self._call('/v1/chat/completions', {
            'model': self.name, 'temperature': 0, 'max_tokens': 600, 'cache_prompt': False,
            'chat_template_kwargs': {'enable_thinking': False},
            'response_format': {'type': 'json_schema',
                                'json_schema': {'name': 'lines', 'schema': SCHEMA}},
            'messages': [{'role': 'user', 'content': [
                {'type': 'image_url', 'image_url': {
                    'url': 'data:image/png;base64,' + base64.b64encode(png.getvalue()).decode()}},
                {'type': 'text', 'text': PROMPT}]}]})
        return parse_reply(d['choices'][0]['message'].get('content') or '')


def caption_lines(lines):
    """The Japanese lines, or every line when none is Japanese."""
    return [q for q in lines if JAPANESE.search(q['text'])] or lines


def read(ask, im, x0, x1, band, scale=1):
    """Caption lines in columns x0..x1 of the band, boxes in frame pixels."""
    crop = im.crop((x0, band[0], x1, band[1]))      # black outside the frame
    if scale != 1:
        crop = crop.resize((crop.width * scale, crop.height * scale), Image.LANCZOS)
    k = (x1 - x0) / 1000
    return [dict(text=q['text'], x0=x0 + q['bbox_2d'][0] * k, x1=x0 + q['bbox_2d'][2] * k)
            for q in caption_lines(ask(crop))]


def find_end(ask, im, seed, side, band, japanese):
    """x of the caption's left (side -1) or right (+1) end, or None."""
    seen = []
    for i in range(len(OFFSETS) + 2):       # two extra reads to walk to a missed end
        off = OFFSETS[i % len(OFFSETS)]
        a = round(seed - (off if side < 0 else 1 - off) * WINDOW)
        lines = read(ask, im, a, a + WINDOW, band, scale=2)
        if not lines:
            continue
        if japanese and not any(JAPANESE.search(q['text']) for q in lines):
            seed = a + WINDOW if side < 0 else a    # only a longer line in another script
            continue
        x = min(q['x0'] for q in lines) if side < 0 else max(q['x1'] for q in lines)
        if (x - a if side < 0 else a + WINDOW - x) < BORDER and 0 < x < W:
            seed = x                        # the text goes on outside this window
            continue
        for other in seen:
            if abs(x - other) <= AGREE:
                return (x + other) / 2
        seen.append(x)
    return None


def measure(ask, im, band=BAND):
    """dict(x0, x1, text) of the burned-in caption, or None if it is not readable."""
    lines = read(ask, im, 0, W, band)
    if not lines:
        return None
    japanese = any(JAPANESE.search(q['text']) for q in lines)
    x0 = find_end(ask, im, min(q['x0'] for q in lines), -1, band, japanese)
    x1 = find_end(ask, im, max(q['x1'] for q in lines), +1, band, japanese)
    if x0 is None or x1 is None or x1 <= x0:
        return None
    return dict(x0=x0, x1=x1, text=' '.join(q['text'] for q in lines))


def same_text(a, b):
    return bool(a and b) and difflib.SequenceMatcher(None, a, b).ratio() >= SAME


def timing_flags(seen):
    """Flags from caption presence (before start, after start, before end, after end)."""
    before, first, last, after = seen
    return [name for bad, name in ((not first, 'starts early'), (before, 'starts late'),
                                   (after, 'ends early'), (not last, 'ends late')) if bad]


def cue_list(texts, styles):
    """Lower-half cues of the styles, one entry per distinct (time, x).

    ``x`` is a fraction of the width; ``tracks`` are the 1-based track numbers.
    Returns (cues, number of upper-half cues left out).
    """
    found, skipped = {}, set()
    for n, text in enumerate(texts, 1):
        res = {k: float(m[1]) if (m := re.search(rf'^PlayRes{k}:\s*(\d+)', text, re.M | re.I))
               else d for k, d in (('X', W), ('Y', H))}
        for c in ta.parse_cues(text):
            if c['style'] not in styles:
                continue
            pos = ta.POS_XY.search(c['raw'])
            if pos and float(pos[2]) < res['Y'] / 2:
                skipped.add((c['start'], c['text']))
                continue
            x = float(pos[1]) / res['X'] if pos else 0.5
            cue = found.setdefault((c['start'], c['end'], round(x, 4)), dict(
                start=c['start'], end=c['end'], x=x, text=c['text'], style=c['style'], tracks=[]))
            if n not in cue['tracks']:
                cue['tracks'].append(n)
    return sorted(found.values(), key=lambda c: c['start']), len(skipped)


def check_cue(ask, frame, cue):
    """The cue plus the model's reading and its flags.  ``frame(t)`` gives an image."""
    r = dict(cue, x=round(cue['x'] * W, 1))
    m = measure(ask, frame((cue['start'] + cue['end']) / 2))
    if m is None:
        return dict(r, flags=['unread'])
    centre = (m['x0'] + m['x1']) / 2
    r.update(burned=m['text'], x0=round(m['x0']), x1=round(m['x1']), centre=round(centre, 1),
             off=round(r['x'] - centre, 1))
    s, e = cue['start'], cue['end']
    seen = [same_text(m['text'], ' '.join(q['text'] for q in read(ask, frame(t), 0, W, BAND)))
            for t in (s - EDGE, s + EDGE, e - EDGE, e + EDGE)]
    r['flags'] = (['off centre'] if abs(r['off']) > TOLERANCE else []) + timing_flags(seen)
    return r


def grab(video, t):
    """Frame at t scaled to WxH; black outside the video."""
    p = subprocess.run(['ffmpeg', '-v', 'error', '-ss', f'{max(t, 0):.3f}', '-i', str(video),
                        '-frames:v', '1', '-vf', f'scale={W}:{H}', '-f', 'rawvideo',
                        '-pix_fmt', 'rgb24', '-'], capture_output=True, check=True).stdout
    return Image.frombytes('RGB', (W, H), p) if p else Image.new('RGB', (W, H))


def draw(im, r, path):
    """Picture of a flagged cue: red = subtitle x, green = where the model saw the text."""
    c = im.crop((0, H // 2, W, H))
    d = ImageDraw.Draw(c)
    d.line([r['x'], 0, r['x'], c.height], fill=(255, 0, 0), width=3)
    for k in ('x0', 'centre', 'x1'):
        if k in r:
            d.line([r[k], 0, r[k], c.height], fill=(0, 255, 0), width=3 if k == 'centre' else 1)
    c.save(path)


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('video')
    ap.add_argument('ass', nargs='+')
    ap.add_argument('--out', required=True, help='report JSON')
    ap.add_argument('--sheets', help='folder for a picture of each flagged cue')
    ap.add_argument('--style', action='append', help='cue style (repeatable; default mactitle)')
    ap.add_argument('--endpoint', default='local/vlm_endpoint.txt')
    a = ap.parse_args()
    try:
        sc.probe_size(a.video)
        ask = Model(a.endpoint)
    except (OSError, ValueError, RuntimeError) as e:
        print(f"cannot run: {e}", file=sys.stderr)
        return 2
    cues, skipped = cue_list([Path(p).read_text(encoding='utf-8-sig') for p in a.ass],
                             a.style or ['mactitle'])

    def one(cue):
        for last in (False, True):
            try:
                return check_cue(ask, lambda t: grab(a.video, t), cue)
            except OSError as e:
                if last:
                    return dict(cue, x=round(cue['x'] * W, 1), flags=['unread'], error=str(e))

    with ThreadPoolExecutor(WORKERS) as ex:
        rows = list(ex.map(one, cues))
    Path(a.out).write_text(json.dumps(dict(model=ask.name, video=str(a.video), rows=rows),
                                      ensure_ascii=False, indent=1), encoding='utf-8')
    if a.sheets:
        Path(a.sheets).mkdir(parents=True, exist_ok=True)
    bad = 0
    for r in rows:
        bad += bool(r['flags'])
        print(f"{int(r['start'] // 60)}:{r['start'] % 60:05.2f} t{'+'.join(map(str, r['tracks']))} "
              f"x {r['x']:.0f} model {r.get('centre', float('nan')):.0f} "
              f"{', '.join(r['flags']) or 'ok'}  {r['text'][:50]}")
        if a.sheets and r['flags']:
            draw(grab(a.video, (r['start'] + r['end']) / 2), r,
                 Path(a.sheets) / f"{Path(a.video).stem}_{r['start']:07.2f}.png")
    print(f'{len(rows)} cues checked, {bad} flagged, {skipped} upper-half cues not checked')
    return 1 if bad else 0


if __name__ == '__main__':
    sys.exit(main())
