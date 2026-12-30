#!/usr/bin/env python3
"""Retime a subtitle file from a source edition to the target timeline.

Usage: retime_subs.py PLAN IN_SUBS OUT_SUBS

PLAN is a refined AutoSync plan.json (target time -> source audio time).
Each audio segment maps source time s to target time
    target = target_start + (s - source_start) / speed
for s in [source_start, source_start + speed * (target_end - target_start)].

Cues are mapped through the plan. A cue that crosses a removed source
interval is clipped at the join. A cue fully inside removed material is
dropped. Supported inputs: .srt, .ass, .ssa. The output keeps the input
format. ASS/SSA keep all non-Dialogue lines byte-for-byte.
"""
import argparse
import json
import re
import sys
from pathlib import Path

EPS = 0.002
# Gaps smaller than this between plan segments are refine-fit jitter, not
# removed source material: cues may span them instead of being clipped.
JITTER_GAP = 0.2
MAX_BRIDGE = 2.0      # s of removed source that a cue can span
MIN_AT_END = 0.5      # s that must be left of a cue the end of the video cuts off
READ_MIN_DUR = 1.0        # seconds on screen
READ_MAX_CPS = 20.0       # visible characters per second
READ_MAX_SHRINK = 0.15    # source duration - target duration, seconds
DIALOGUE_STYLES = ('def2',)
RAISED_FRAC = 0.7          # dialogue anchored above this part of the frame height is raised
POSITION_TAG = re.compile(r'\\(?:an[1-9]|a[1-9]|pos\s*\(|move\s*\()')
POS_TAG = re.compile(r'\\(?:pos|move)\(([^)]*)\)')
AN_TAG = re.compile(r'\\an([1-9])')
A_TAG = re.compile(r'\\a(\d+)')
STRIP_POS_TAG = re.compile(r'\\(?:pos\s*\([^)]*\)|move\s*\([^)]*\)|an[1-9]|a(?=\d)\d+)')
STRIP_POS_MOVE_TAG = re.compile(r'\\(?:pos\s*\([^)]*\)|move\s*\([^)]*\))')
STRIP_WRAP_TAG = re.compile(r'\\q[0-3]')
# Top alignment on dialogue: numpad \an7/\an8/\an9, legacy \a5/\a6/\a7.
STRIP_TOP_ALIGN_TAG = re.compile(r'\\(?:an[789]|a(?:5|6|7))(?!\d)')

WHITE_TAG = re.compile(r'\\1?c&H(?:00)?FFFFFF&', re.I)


def is_title_card(style, raw):
    """A burned-in title translated in the dialogue style: white, at the top.

    Dialogue raised by the source is never white, so it is not matched.
    """
    return (style in DIALOGUE_STYLES and bool(STRIP_TOP_ALIGN_TAG.search(raw))
            and bool(WHITE_TAG.search(raw)))


def parse_clock(s):
    s = s.strip().replace(',', '.')
    parts = s.split(':')
    if len(parts) == 3:
        h, m, sec = parts
    elif len(parts) == 2:
        h, m, sec = '0', parts[0], parts[1]
    else:
        raise ValueError(f'bad time: {s!r}')
    return int(h) * 3600 + int(m) * 60 + float(sec)


def srt_time(t):
    ms = max(0, int(round(t * 1000)))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f'{h:02d}:{m:02d}:{s:02d},{ms:03d}'


def ass_time(t):
    cs = max(0, int(round(t * 100)))
    h, cs = divmod(cs, 360000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f'{h}:{m:02d}:{s:02d}.{cs:02d}'


class Mapper:
    def __init__(self, plan, strict=True):
        self.segs = []
        for s in plan.get('segments', []):
            if s.get('kind') != 'audio':
                continue
            sp = float(s['speed'])
            t0 = float(s['target_start'])
            t1 = float(s['target_end'])
            a = float(s['source_start'])
            b = a + (t1 - t0) * sp
            self.segs.append((a, b, sp, t0, t1))
        self.segs.sort()
        if not self.segs:
            raise ValueError('plan has no audio segments')
        if strict:
            for i, (x, y) in enumerate(zip(self.segs, self.segs[1:])):
                overlap = x[1] - y[0]
                if overlap > EPS:
                    if overlap > 0.05:
                        raise ValueError('plan source segments overlap; cannot map subtitles')
                    # Small overlap from refine fit jitter: resolves to the
                    # later segment, matching map_point's rule.
                    a, b, sp, t0, t1 = x
                    b = y[0]
                    self.segs[i] = (a, b, sp, t0, t0 + (b - a) / sp)
        self.cuts = self._declared_cuts(plan)

    @staticmethod
    def _declared_cuts(plan):
        """Target times of source cuts the plan declares (any gap size).

        Refine writes ``source_cuts`` and ``review`` entries marked
        "Source-only skip" with a ``splice`` time.  Such a boundary is a real
        cut even when the measured gap is smaller than JITTER_GAP.
        """
        cuts = []
        for c in plan.get('source_cuts') or []:
            if c.get('target_time') is not None:
                cuts.append(float(c['target_time']))
        for r in plan.get('review') or []:
            if r.get('splice') is not None and 'skip' in str(r.get('reason', '')).lower():
                cuts.append(float(r['splice']))
        return sorted(cuts)

    def _is_declared_cut(self, target_time):
        return any(abs(target_time - c) <= 0.05 for c in self.cuts)

    def map_point(self, t):
        """Map one source time point to target time. Returns (target, status).

        Points outside the mapped source range clamp to the nearest target end.
        Points in removed source material snap to the following join.
        status is None when the point is inside a segment."""
        segs = self.segs
        if t < segs[0][0] - EPS:
            return segs[0][3], 'clamped: before source range'
        if t > segs[-1][1] + EPS:
            return segs[-1][4], 'clamped: after source range'
        hits = self._hits(t)
        if hits:
            a, b, sp, t0, t1 = segs[hits[-1]]
            return t0 + (min(max(t, a), b) - a) / sp, None
        for i in range(len(segs) - 1):
            a, b, sp, t0, t1 = segs[i]
            if b < t < segs[i + 1][0]:
                if (segs[i + 1][0] - b <= JITTER_GAP
                        and not self._is_declared_cut(segs[i + 1][3])):
                    return t0 + (t - a) / sp, None
                return segs[i + 1][3], 'snapped: in removed source material'
        return segs[-1][4], 'clamped: after source range'

    def _hits(self, t):
        return [i for i, (a, b, *_) in enumerate(self.segs)
                if a - EPS <= t <= b + EPS]

    def map_interval(self, s, e):
        """Return ((target_start, target_end, status|None), None) or (None, reason)."""
        segs = self.segs
        if s < segs[0][0] - EPS:
            if e <= segs[0][0] + EPS:
                return None, 'dropped: before source range'
            i = 0
            ts = segs[0][3]
            st = 'clipped: starts before source range'
        else:
            hits = self._hits(s)
            if hits:
                i = hits[-1]
                a, b, sp, t0, t1 = segs[i]
                ts = t0 + (min(max(s, a), b) - a) / sp
                st = None
            else:
                nxt = next((k for k, (a, b, *_) in enumerate(segs) if a > s), None)
                if nxt is None:
                    return None, 'dropped: after source range'
                i = nxt
                ts = segs[i][3]
                st = 'clipped: start in removed source'

        if e < segs[0][0] - EPS:
            return None, 'dropped: before source range'
        if e > segs[-1][1] + EPS:
            j = len(segs) - 1
            te = segs[j][4]
            if te - ts < MIN_AT_END:
                return None, 'dropped: only a flash of it is left before the end'
            et = 'clipped: end after source range'
        else:
            hits = self._hits(e)
            if hits:
                j = hits[0]
                a, b, sp, t0, t1 = segs[j]
                te = t0 + (min(max(e, a), b) - a) / sp
                et = None
            else:
                nxt = next((k for k, (a, b, *_) in enumerate(segs) if a > e), None)
                if nxt is None or nxt == 0:
                    return None, 'dropped: before source range'
                j = nxt - 1
                te = segs[j][4]
                et = 'clipped: end in removed source'

        if j > i:
            # A line is still being spoken after a small cut, so it goes on.
            # Where more was removed, the scene is another one: end it there.
            cut = next((k for k in range(i + 1, j + 1)
                        if segs[k][0] > segs[k - 1][1] + MAX_BRIDGE), None)
            if cut is not None:
                te = segs[cut - 1][4]
                et = 'clipped: crosses source cut'
        elif j < i:
            return None, 'dropped: end before start'

        if te - ts <= 0.004:
            return None, 'dropped: zero duration after mapping'
        status = '; '.join(x for x in (st, et) if x) or None
        return (ts, te, status), None


SRT_TIME = r'\d{1,2}:\d{2}:\d{2}[,.]\d{1,3}'
SRT_LINE = re.compile(r'^(\s*)(' + SRT_TIME + r')(\s*-->\s*)(' + SRT_TIME + r')(.*)$')


def retime_srt(text, mapper):
    blocks = re.split(r'(\r?\n\s*\r?\n)', text)
    out = []
    report = []
    cue_no = 0
    kept = 0
    i = 0
    while i < len(blocks):
        blk = blocks[i]
        sep = blocks[i + 1] if i + 1 < len(blocks) else ''
        i += 2
        lines = blk.splitlines()
        tline = None
        tm = None
        for k, line in enumerate(lines):
            m = SRT_LINE.match(line)
            if m:
                tline, tm = k, m
                break
        if tline is None:
            out.append(blk)
            if sep:
                out.append(sep)
            continue
        cue_no += 1
        s = parse_clock(tm.group(2))
        e = parse_clock(tm.group(4))
        res, why = mapper.map_interval(s, e)
        if res is None:
            report.append(dict(cue=cue_no, source_start=s, source_end=e, action=why))
            continue
        ts, te, status = res
        if status:
            report.append(dict(cue=cue_no, source_start=s, source_end=e,
                               target_start=ts, target_end=te, action=status))
        lines[tline] = (tm.group(1) + srt_time(ts) + tm.group(3)
                        + srt_time(te) + tm.group(5))
        kept += 1
        if tline == 1 and lines[0].strip().isdigit():
            lines[0] = str(kept)
        out.append('\n'.join(lines))
        if sep:
            out.append(sep)
    result = ''.join(out)
    result = re.sub(r'(\r?\n){3,}', '\n\n', result).strip('\n') + '\n'
    return result, report


def dialogue_chars(text):
    """Visible character count of a cue: tags removed, \\N counted as a space."""
    t = re.sub(r'\{[^}]*\}', '', text).replace('\\N', ' ').replace('\\n', ' ')
    return len(t.strip())


def reading_time_flags(cues):
    """Return cues whose display time looks too short for the text.

    cues: dicts with cue, start, end, source_start, source_end, text (seconds).
    Flags: 'short' (duration < READ_MIN_DUR), 'fast' (visible chars/second >
    READ_MAX_CPS), 'shrunk' (target shorter than source by > READ_MAX_SHRINK).
    Report only; the thresholds are heuristics.
    """
    out = []
    for c in cues:
        dur = c['end'] - c['start']
        chars = dialogue_chars(c['text'])
        cps = chars / dur if dur > 0 else 0.0
        shrink = (c['source_end'] - c['source_start']) - dur
        flags = []
        if dur < READ_MIN_DUR:
            flags.append('short')
        if cps > READ_MAX_CPS:
            flags.append('fast')
        if shrink > READ_MAX_SHRINK:
            flags.append('shrunk')
        if flags:
            out.append(dict(c, dur=round(dur, 3), chars=chars,
                            cps=round(cps, 1), shrink=round(shrink, 3),
                            flags=flags))
    return out


def retime_ass(text, mapper):
    lines = text.splitlines(keepends=True)
    section = ''
    fields = None
    cues = []
    line_cue = {}
    for li, line in enumerate(lines):
        st = line.strip()
        if st.startswith('['):
            section = st.lower()
            fields = None
        if section == '[events]' and st.lower().startswith('format:'):
            fields = [x.strip().lower() for x in st.split(':', 1)[1].split(',')]
        if (section == '[events]' and fields and 'start' in fields and 'end' in fields
                and st.lower().startswith('dialogue:')):
            key, payload = line.split(':', 1)
            parts = payload.split(',', len(fields) - 1)
            if len(parts) != len(fields):
                continue
            si, ei = fields.index('start'), fields.index('end')
            try:
                s, e = parse_clock(parts[si]), parse_clock(parts[ei])
            except ValueError:
                continue
            cues.append((li, key, parts, si, ei, s, e,
                         fields.index('style') if 'style' in fields else None,
                         fields.index('text') if 'text' in fields else None))
            line_cue[li] = len(cues) - 1
    report = []
    kept = []
    for ci, (li, key, parts, si, ei, s, e, sti, txi) in enumerate(cues):
        res, why = mapper.map_interval(s, e)
        if res is None:
            parts[si] = None
            report.append(dict(cue=ci + 1, source_start=s, source_end=e, action=why))
        else:
            ts, te, status = res
            parts[si] = ass_time(ts)
            parts[ei] = ass_time(te)
            if status:
                report.append(dict(cue=ci + 1, source_start=s, source_end=e,
                                   target_start=ts, target_end=te, action=status))
            if sti is not None and txi is not None and parts[sti].strip() in DIALOGUE_STYLES:
                kept.append(dict(cue=ci + 1, start=ts, end=te, source_start=s,
                                 source_end=e, text=parts[txi]))
    for f in reading_time_flags(kept):
        report.append(dict(f, action='; '.join(f['flags'])))
    out = []
    for li, line in enumerate(lines):
        if li in line_cue:
            ci = line_cue[li]
            _, key, parts, si, ei, s, e, sti, txi = cues[ci]
            if parts[si] is None:
                continue
            line = key + ':' + ','.join(parts)
        out.append(line)
    return ''.join(out), report


def strip_position_tags(text):
    """Remove \\pos/\\move/\\an/legacy \\a tags from override blocks, drop empty blocks."""
    def repl(m):
        inner = STRIP_POS_TAG.sub('', m.group(1))
        return '{' + inner + '}' if inner.strip() else ''
    return re.sub(r'\{([^}]*)\}', repl, text)


def set_position(text, pos):
    """Force a cue's text anchor to pos ('x,y' or [x, y]), keeping other overrides.

    Only an existing ``\\pos``/``\\move`` is replaced; alignment tags (``\\an``,
    legacy ``\\a``) are kept so the meaning of y (top / middle / bottom edge of
    the text) is unchanged.
    """
    if isinstance(pos, str):
        x, y = [float(v) for v in pos.split(',')]
    else:
        x, y = float(pos[0]), float(pos[1])
    order = '\\pos(%g,%g)' % (x, y)

    def repl(m):
        inner = STRIP_POS_MOVE_TAG.sub('', m.group(1))
        return '{' + inner + '}' if inner.strip() else ''

    return '{' + order + '}' + re.sub(r'\{([^}]*)\}', repl, text)


def set_nowrap(text):
    """Disable automatic line wrapping for a cue (``\\q2``), keeping other tags.

    libass wraps a long line at the style margins even when ``\\pos`` is set,
    which can push a second line off the bottom of the frame.  ``\\q2`` makes
    the line break only at explicit ``\\N``.  An existing ``\\q`` tag is
    replaced.
    """
    def repl(m):
        inner = STRIP_WRAP_TAG.sub('', m.group(1))
        return '{' + inner + '}' if inner.strip() else ''

    return '{\\q2}' + re.sub(r'\{([^}]*)\}', repl, text)


def apply_overrides(text, overrides):
    """Apply manual timing overrides to retimed ASS/SSA text.

    Each override is a dict with 'style', 'text' (substring of the cue text),
    'old_start' (seconds, in the post-plan timeline) and optional 'start' /
    'end' (seconds), 'pos' (x,y) and 'nowrap' (true adds \\q2).  Every override
    must match exactly one Dialogue cue, and new times must leave the end after
    the start; otherwise ValueError is raised so nothing partial is written.
    """
    lines = text.splitlines(keepends=True)
    hits = [0] * len(overrides)
    out = []
    for line in lines:
        if line.startswith('Dialogue:'):
            f = line[len('Dialogue:'):].split(',', 9)
            if len(f) == 10:
                style = f[3].strip()
                start = parse_clock(f[1])
                for i, ov in enumerate(overrides):
                    if style != ov['style']:
                        continue
                    if ov['text'] not in f[9]:
                        continue
                    if abs(start - float(ov['old_start'])) > 0.05:
                        continue
                    if 'start' in ov:
                        f[1] = ass_time(float(ov['start']))
                    if 'end' in ov:
                        f[2] = ass_time(float(ov['end']))
                    if ('start' in ov or 'end' in ov) and \
                            parse_clock(f[2]) <= parse_clock(f[1]):
                        raise ValueError(
                            f'override #{i}: end is not after start '
                            f'({f[1].strip()} -> {f[2].strip()}): {ov}')
                    if 'pos' in ov:
                        f[9] = set_position(f[9], ov['pos'])
                    if ov.get('nowrap'):
                        f[9] = set_nowrap(f[9])
                    hits[i] += 1
                    line = 'Dialogue:' + ','.join(f)
                    break
        out.append(line)
    for i, n in enumerate(hits):
        if n != 1:
            raise ValueError(f'override #{i} matched {n} cues: {overrides[i]}')
    return ''.join(out)


def _pos_ys(m):
    """The y values of a POS_TAG match (one for \\pos, two for \\move)."""
    ys = []
    for tok in m.group(1).split(','):
        try:
            ys.append(float(tok))
        except ValueError:
            pass
    return ys[:4][1::2]            # \\move(x1,y1,x2,y2,t1,t2): the times are not y


def _ass_layout(text):
    """Parse ASS/SSA style alignments and event lines.

    Returns (lines, fields, cues, is_bottom, styles): the original lines with
    their line endings, the [Events] Format fields, the Dialogue cue
    dicts (li, key, parts, si, ei, style, start, end, text), is_bottom(cue)
    (True when the cue renders in the lower half) and the style name ->
    numpad Alignment dict.
    """
    lines = text.splitlines(keepends=True)
    section = ''
    fields = None
    style_fields = None
    styles = {}
    res_y = 288.0
    cues = []
    for li, line in enumerate(lines):
        st = line.strip()
        low = st.lower()
        if st.startswith('['):
            section = st.lower()
            fields = None
            style_fields = None
            continue
        if section == '[script info]' and low.startswith('playresy:'):
            try:
                res_y = float(st.split(':', 1)[1].strip())
            except ValueError:
                pass
            continue
        if section in ('[v4+ styles]', '[v4 styles]'):
            if low.startswith('format:'):
                style_fields = [x.strip().lower() for x in st.split(':', 1)[1].split(',')]
            elif low.startswith('style:') and style_fields:
                parts = st.split(':', 1)[1].split(',')
                if len(parts) >= len(style_fields):
                    d = dict(zip(style_fields, [p.strip() for p in parts]))
                    try:
                        styles[d.get('name', '').lower()] = int(d.get('alignment', 2))
                    except ValueError:
                        pass
            continue
        if section == '[events]' and low.startswith('format:'):
            fields = [x.strip().lower() for x in st.split(':', 1)[1].split(',')]
        if (section == '[events]' and fields and 'start' in fields and 'end' in fields
                and 'style' in fields and 'text' in fields
                and low.startswith('dialogue:')):
            key, payload = line.split(':', 1)
            parts = payload.split(',', len(fields) - 1)
            if len(parts) != len(fields):
                continue
            si, ei = fields.index('start'), fields.index('end')
            try:
                s, e = parse_clock(parts[si]), parse_clock(parts[ei])
            except ValueError:
                continue
            cues.append(dict(li=li, key=key, parts=parts, si=si, ei=ei,
                             style=parts[fields.index('style')].strip().lower(),
                             start=s, end=e, text=parts[fields.index('text')]))

    def is_bottom(c):
        m = POS_TAG.search(c['text'])
        if m:
            ys = _pos_ys(m)
            if ys:
                return any(y >= res_y / 2.0 for y in ys)
        m = AN_TAG.search(c['text'])
        if m:
            return int(m.group(1)) in (1, 2, 3)
        m = A_TAG.search(c['text'])
        if m:
            return int(m.group(1)) in (1, 2, 3)
        return styles.get(c['style'], 2) in (1, 2, 3)

    return lines, fields, cues, is_bottom, styles



LEGACY_A_TO_AN = {'1': 1, '2': 2, '3': 3, '5': 7, '6': 8, '7': 9,
                  '9': 4, '10': 5, '11': 6}
CENTRE_AN = (2, 5, 8)
POS_XY_TAG = re.compile(r'\\pos\(\s*([-\d.]+)\s*,\s*([-\d.]+)\s*\)')
MOVE_TAG = re.compile(r'\\move\(\s*([^)]*)\)')
CLIP_ORG_TAG = re.compile(r'\\(?:i?clip|org)\s*\(')


def centre_cue_x(text):
    """Centre centre-anchored subtitle cues on the PlayResX midline.

    Source ASS files place some cues' ``\\pos`` x tens of pixels off
    PlayResX/2.  For every cue, karaoke and end credits included, whose
    effective alignment is a centre column (numpad 2/5/8; legacy ``\\a2``/``\\a6``/
    ``\\a10``) rewrite the x of ``\\pos`` and both x values of ``\\move`` to
    PlayResX/2.  y and every other tag stay.  Cues with ``\\clip``/``\\iclip``/
    ``\\org`` are left alone.
    """
    m = re.search(r'^PlayResX:\s*(\d+)', text, re.M | re.I)
    if not m:
        return text
    cx = int(m.group(1)) / 2.0
    lines, fields, cues, _, styles = _ass_layout(text)
    if not fields or 'style' not in fields or 'text' not in fields:
        return text
    ti = fields.index('text')
    changed = {}
    for c in cues:
        if CLIP_ORG_TAG.search(c['text']):
            continue
        align = None
        m = AN_TAG.search(c['text'])
        if m:
            align = int(m.group(1))
        else:
            m = A_TAG.search(c['text'])
            if m:
                align = LEGACY_A_TO_AN.get(m.group(1))
        if align is None:
            align = styles.get(c['style'], 2)
        if align not in CENTRE_AN:
            continue
        new = POS_XY_TAG.sub(lambda g: '\\pos(%g,%s)' % (cx, g.group(2)),
                             c['text'])
        new = MOVE_TAG.sub(lambda g: '\\move(' + ','.join(
            ('%g' % cx) if i in (0, 2) else v.strip()
            for i, v in enumerate(g.group(1).split(','))) + ')', new)
        if new != c['text']:
            c['parts'][ti] = new
            changed[c['li']] = c['key'] + ':' + ','.join(c['parts'])
    if not changed:
        return text
    return ''.join(changed.get(i, line) for i, line in enumerate(lines))


def lift_dialogue_over_signs(text):
    """Move dialogue to the top when any bottom text overlaps it.

    ASS/SSA only. Dialogue is the ``def2`` style. Bottom text is every other
    cue that renders in the lower half of the frame: an explicit ``\\pos`` or
    ``\\move`` y at or below half of PlayResY, an inline bottom alignment
    (``\\an1-\\an3`` or legacy ``\\a1-\\a3``), or the style Alignment 1-3.
    Unpositioned dialogue gets ``{\\an8}`` prepended. Dialogue that already
    carries a position/alignment tag is only touched when it renders in the
    lower half: its ``\\pos``/``\\move``/``\\an``/legacy ``\\a`` tags are
    stripped (keeping every other override) and ``{\\an8}`` is prepended.
    Dialogue placed in the upper half keeps its placement. Any positive
    overlap (not just touching endpoints) lifts the whole cue.
    """
    lines, fields, cues, is_bottom, styles = _ass_layout(text)

    def plain(t):
        return re.sub(r'\{[^}]*\}', '', t).replace('\\N', ' ').strip()

    bottom = [c for c in cues if c['style'] not in DIALOGUE_STYLES and is_bottom(c)]
    top = [c for c in cues if c['style'] not in DIALOGUE_STYLES and not is_bottom(c)]
    lifted = []
    if bottom and fields:
        ti = fields.index('text')
        for ci, c in enumerate(cues, 1):
            if c['style'] not in DIALOGUE_STYLES:
                continue
            pos_tag = POSITION_TAG.search(c['text'])
            if pos_tag and not is_bottom(c):
                continue
            best = 0.0
            hit = None
            for t in bottom:
                ov = min(c['end'], t['end']) - max(c['start'], t['start'])
                if ov > best:
                    best = ov
                    hit = t
            if best <= 1e-9:
                continue
            top_hit = None
            for t in top:
                ov = min(c['end'], t['end']) - max(c['start'], t['start'])
                if ov > 0 and (top_hit is None or ov > top_hit[0]):
                    top_hit = (ov, t)
            if pos_tag:
                new_text = '{\\an8}' + strip_position_tags(c['parts'][ti])
                for mf in ('marginl', 'marginr', 'marginv'):
                    if mf in fields:
                        c['parts'][fields.index(mf)] = '0'
            else:
                new_text = '{\\an8}' + c['parts'][ti]
            c['parts'][ti] = new_text
            c['lifted'] = True
            lifted.append(dict(
                cue=ci, start=c['start'], end=c['end'], overlap=best, text=plain(c['text']),
                trigger_style=hit['style'], trigger_text=plain(hit['text']),
                repositioned=bool(pos_tag), old_tag=(pos_tag.group(0) if pos_tag else ''),
                top_collision=(plain(top_hit[1]['text']) if top_hit else '')))
    if not lifted:
        return text, []
    replaced = {c['li']: c['key'] + ':' + ','.join(c['parts'])
                for c in cues if c.get('lifted')}
    out = [replaced.get(li, line) for li, line in enumerate(lines)]
    return ''.join(out), lifted


def strip_dialogue_top_alignment(text):
    """Move raised source dialogue back to the bottom (opt 3).

    Some source ASS files carry the subber's own top alignment on dialogue
    cues (``\\an7``/``\\an8``/``\\an9`` or legacy ``\\a5``/``\\a6``/``\\a7``).
    With ``--no-lift`` the pipeline no longer lifts dialogue, but such a tag
    still renders the cue at the top.  Others raise a line above a burned-in
    caption with ``\\pos``/``\\move`` or a large MarginV.  Strip the placement
    from dialogue cues that are top-aligned without a position, or anchored
    above RAISED_FRAC of the frame height.  Lower positioned dialogue,
    title cards and non-dialogue styles keep their placement.  Returns
    (text, reverted) with one dict per changed cue.
    """
    lines, fields, cues, _, _ = _ass_layout(text)
    if not fields or 'style' not in fields or 'text' not in fields:
        return text, []
    ti = fields.index('text')
    ni = fields.index('name') if 'name' in fields else None
    mi = fields.index('marginv') if 'marginv' in fields else None
    m = re.search(r'^PlayResY:\s*(\d+)', text, re.M | re.I)
    res_y = float(m.group(1)) if m else 288.0

    def is_card(c):
        return ((ni is not None and 'title:' in c['parts'][ni].lower())
                or 'preview of the next episode' in c['text'].lower()
                or is_title_card(c['style'], c['text']))

    def margin(c):
        try:
            return float(c['parts'][mi]) if mi is not None else 0.0
        except ValueError:
            return 0.0

    def plain(t):
        return re.sub(r'\{[^}]*\}', '', t).replace('\\N', ' ').strip()

    def repl(m):
        inner = STRIP_POS_TAG.sub('', m.group(1))
        return '{' + inner + '}' if inner.strip() else ''

    changed = {}
    reverted = []
    for ci, c in enumerate(cues, 1):
        if c['style'] not in DIALOGUE_STYLES or is_card(c):
            continue
        m = POS_TAG.search(c['text'])
        if m:
            ys = _pos_ys(m)
            raised = bool(ys) and max(ys) < RAISED_FRAC * res_y
        else:
            m = STRIP_TOP_ALIGN_TAG.search(c['text'])
            raised = bool(m) or res_y - margin(c) < RAISED_FRAC * res_y
        if not raised:
            continue
        reverted.append(dict(cue=ci, start=c['start'], end=c['end'],
                             tag=m.group(0) if m else f'MarginV {margin(c):g}',
                             text=plain(c['text'])))
        c['parts'][ti] = re.sub(r'\{([^}]*)\}', repl, c['text'])
        if margin(c):
            c['parts'][mi] = '0'
        changed[c['li']] = c['key'] + ':' + ','.join(c['parts'])
    if not changed:
        return text, []
    out = [changed.get(i, line) for i, line in enumerate(lines)]
    return ''.join(out), reverted


def raise_dialogue_layer(text):
    """Draw dialogue over the other lower-half text it overlaps.

    ASS/SSA only. Dialogue is the ``def2`` style. libass spreads overlapping
    cues apart only when they share a Layer and are unpositioned; a raised
    Layer puts the dialogue on top of the sign/translation it covers instead.
    Only dialogue cues that overlap a lower-half non-dialogue cue in time are
    raised, to that cue's Layer + 1. Returns (text, raised) where raised lists
    one dict per changed cue.
    """
    lines, fields, cues, is_bottom, styles = _ass_layout(text)
    if not fields or 'layer' not in fields:
        return text, []
    li = fields.index('layer')

    def as_layer(c):
        try:
            return int(c['parts'][li].strip())
        except ValueError:
            return 0

    def plain(t):
        return re.sub(r'\{[^}]*\}', '', t).replace('\\N', ' ').strip()

    others = [c for c in cues if c['style'] not in DIALOGUE_STYLES and is_bottom(c)]
    raised = []
    for ci, c in enumerate(cues, 1):
        if c['style'] not in DIALOGUE_STYLES:
            continue
        best = 0.0
        hit = None
        top = -1
        for t in others:
            ov = min(c['end'], t['end']) - max(c['start'], t['start'])
            if ov > 1e-9:
                top = max(top, as_layer(t))
                if ov > best:
                    best, hit = ov, t
        if hit is None:
            continue
        layer = top + 1
        if layer > as_layer(c):
            raw = c['parts'][li]
            lead = raw[:len(raw) - len(raw.lstrip())]
            c['parts'][li] = lead + str(layer)
            c['raised'] = True
            raised.append(dict(cue=ci, start=c['start'], end=c['end'],
                               overlap=best, layer=layer,
                               text=plain(c['text']),
                               trigger_style=hit['style'],
                               trigger_text=plain(hit['text'])))
    if not raised:
        return text, []
    replaced = {c['li']: c['key'] + ':' + ','.join(c['parts'])
                for c in cues if c.get('raised')}
    out = [replaced.get(i, line) for i, line in enumerate(lines)]
    return ''.join(out), raised


def set_video_file(text, name):
    """Rewrite the ASS/SSA Audio/Video File header lines to name.

    Aegisub stores them in [Aegisub Project Garbage]; other tools put them in
    [Script Info], so accept any non-events section.
    """
    lines = text.splitlines(keepends=True)
    section = ''
    found = False
    for i, line in enumerate(lines):
        st = line.strip()
        if st.startswith('['):
            section = st.lower()
            continue
        if section == '[events]' or ':' not in line:
            continue
        key = line.split(':', 1)[0].strip().lower()
        if key in ('audio file', 'video file'):
            eol = line[len(line.rstrip('\r\n')):]
            lines[i] = line[:line.index(':') + 1] + ' ' + name + eol
            found = True
    if not found:
        raise ValueError('no Audio File / Video File header line in [Script Info]')
    return ''.join(lines)


def convert(raw, suffix, mapper, overrides=None, video_file=None, return_lifted=False,
            lift=True):
    bom = raw.startswith(b'\xef\xbb\xbf')
    if raw.startswith((b'\xff\xfe', b'\xfe\xff')):
        encoding = 'utf-16'
    else:
        encoding = 'utf-8-sig' if bom else 'utf-8'
    text = raw.decode(encoding)
    suffix = suffix.lower()
    lifted = []
    reverted = []
    if suffix == '.srt':
        if overrides:
            raise ValueError('overrides are only supported for ASS/SSA')
        out, report = retime_srt(text, mapper)
        enc = 'utf-8-sig' if bom else 'utf-8'
    elif suffix in ('.ass', '.ssa'):
        out, report = retime_ass(text, mapper)
        if not lift:
            out, reverted = strip_dialogue_top_alignment(out)
        # centre the default column first; explicit pos overrides run after
        # this and keep their x (Japanese-text alignment rule 2026-12-27)
        out = centre_cue_x(out)
        if overrides:
            out = apply_overrides(out, overrides)
        if lift:
            out, lifted = lift_dialogue_over_signs(out)
        else:
            out, lifted = raise_dialogue_layer(out)
        if video_file:
            out = set_video_file(out, video_file)
        enc = encoding
    else:
        raise ValueError(f'unsupported subtitle format: {suffix} (use .srt, .ass or .ssa)')
    result = out.encode(enc)
    if return_lifted:
        return result, report, lifted, reverted
    return result, report


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('plan')
    ap.add_argument('in_subs')
    ap.add_argument('out_subs')
    ap.add_argument('--overrides', action='append', default=[], metavar='FILE',
                    help='JSON file of manual timing overrides (ass/ssa only, '
                         'applied after the plan); repeatable')
    ap.add_argument('--video-file', default=None,
                    help='rewrite the ASS/SSA [Script Info] Audio/Video File '
                         'header lines to this value')
    ap.add_argument('--no-lift', action='store_true',
                    help='keep dialogue at its source placement (skip the '
                         'lift-over-signs rule)')
    args = ap.parse_args()
    plan = json.loads(Path(args.plan).read_text(encoding='utf-8-sig'))
    mapper = Mapper(plan)
    src = Path(args.in_subs)
    dst = Path(args.out_subs)
    overrides = []
    for ov_path in args.overrides:
        data = json.loads(Path(ov_path).read_text(encoding='utf-8-sig'))
        if isinstance(data, dict):
            data = data.get('overrides', [])
        overrides.extend(data)
    data, report, lifted, reverted = convert(src.read_bytes(), dst.suffix, mapper,
                                             overrides, args.video_file,
                                             return_lifted=True,
                                             lift=not args.no_lift)
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_bytes(data)
    text = data.decode('utf-8-sig', errors='replace')
    if dst.suffix.lower() == '.srt':
        total = len(re.findall(r'-->\s*\d', text))
    else:
        total = sum(1 for line in text.splitlines()
                    if line.lstrip().lower().startswith('dialogue:'))
    dropped = sum(1 for r in report
                  if 'flags' not in r and r['action'].startswith('dropped'))
    clipped = sum(1 for r in report if 'flags' not in r) - dropped
    flagged = sum(1 for r in report if 'flags' in r)
    print(f'{src.name}: {total} cues kept, {dropped} dropped, {clipped} clipped/clamped, '
          f'{flagged} reading-time flags')
    if args.no_lift:
        print(f'reverted {len(reverted)} dialogue cues from source top alignment to bottom')
        for m in reverted:
            print(f"  cue {m['cue']} {m['start']:.2f}-{m['end']:.2f}s "
                  f"stripped {m['tag']}: {m['text'][:80]}")
        print(f'raised {len(lifted)} dialogue cues above signs (layer)')
        for m in lifted:
            print(f"  cue {m['cue']} {m['start']:.2f}-{m['end']:.2f}s "
                  f"layer {m['layer']} [{m.get('trigger_style', '')}] "
                  f"{m.get('trigger_text', '')[:48]}: {m['text'][:80]}")
    else:
        print(f'moved {len(lifted)} cues to top (any overlap with bottom text)')
        for m in lifted:
            print(f"  cue {m['cue']} {m['start']:.2f}-{m['end']:.2f}s "
                  f"overlap {m['overlap']:.2f}s [{m.get('trigger_style', '')}] "
                  f"{m.get('trigger_text', '')[:48]}: {m['text'][:80]}")
            if m.get('repositioned'):
                print(f"    repositioned (stripped {m.get('old_tag', '')})")
            if m.get('top_collision'):
                print(f"    also overlaps top text: {m['top_collision'][:80]}")
    for r in report:
        if 'flags' in r:
            print(f"  cue {r['cue']} {r['start']:.2f}-{r['end']:.2f}s "
                  f"({r['dur']:.2f}s, {r['cps']:.1f} cps, source "
                  f"{r['source_end'] - r['source_start']:.2f}s, "
                  f"{', '.join(r['flags'])}): {r['text'][:80]}")
        else:
            print(f"  cue {r['cue']} source {r['source_start']:.3f}-{r['source_end']:.3f}s: "
                  f"{r['action']}")
    sys.exit(0 if total else 1)


if __name__ == '__main__':
    main()
