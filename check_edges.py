#!/usr/bin/env python3
"""Find captions that are cut off at the edge of the picture.

Draws each caption alone (all other styles hidden) and looks for text in the
outermost rows and columns. audit.py uses captions(); the --fix loop used during
production is kept privately, outside this repo.

    r = sign_collisions.Renderer(target, fonts)
    for i, c, text, hide, t, plain, sides in captions(r, ass_path, styles): ...
"""
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import retime_subs as rs
import sign_collisions as sc

EDGE, MARGIN, STEP = 4, 10, 4


def touching(mask, w):
    return [k for k, e in dict(top=mask[:w], bottom=mask[-w:], left=mask[:, :w], right=mask[:, -w:]).items() if e.any()]


def captions(r, path, styles=None):
    """Yield (index, cue, text, hide, time, plain frame, touched sides).

    STYLES: the style names to look at; None means every cue.
    """
    text = path.read_text(encoding='utf-8-sig')
    lay = rs._ass_layout(text)
    if styles is None:
        styles = {c['style'] for c in lay[2]}
    hide = {c['style'] for c in lay[2]} - set(styles)
    for i, c in enumerate(lay[2]):
        if c['style'] in styles:
            t = (c['start'] + c['end']) / 2
            r.set_ass(sc._alpha_hide(text, lay, hide))
            plain = r.frame(t, False)
            yield i, c, text, hide, t, plain, touching(sc.sub_mask(plain, r.frame(t, True)), EDGE)


def inside(r, c, text, hide, t, plain):
    """Smallest move of cue C that leaves MARGIN pixels free: [x, y]."""
    x, y = (float(v) for v in re.search(r'\\pos\(([\d.]+),([\d.]+)', c['text']).groups())
    for _ in range(60):
        moved = sc.with_cue_position(text, c, x, y)
        r.set_ass(sc._alpha_hide(moved, rs._ass_layout(moved), hide))
        side = touching(sc.sub_mask(plain, r.frame(t, True)), MARGIN)
        if not side:
            return [x, y]
        if {'left', 'right'} <= set(side) or {'top', 'bottom'} <= set(side):
            break
        x += STEP * (('left' in side) - ('right' in side))
        y += STEP * (('top' in side) - ('bottom' in side))
    raise SystemExit(f"does not fit in the picture: {c['text']!r}")


if __name__ == '__main__':
    raise SystemExit('check_edges.py is a library for audit.py; use local/check_edges.py --fix for episodes')
