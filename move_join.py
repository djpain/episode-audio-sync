#!/usr/bin/env python3
"""Move a join where the disc is shorter than the target into silence.

The left piece runs to NEW, a silent gap covers the missing time, then the
right piece starts. AT is any time within 5 s of the join as it is now.

Usage: python move_join.py work/epNNN LABEL AT NEW [--write]
       python local/move_join.py work/epNNN              (list such joins)
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import refine_plan as rp

LIST = 0.06


def back_steps(segments):
    """[(index of right piece, seconds the source repeats)]"""
    out = []
    for i, (a, b) in enumerate(zip(segments, segments[1:])):
        if a['kind'] == b['kind'] == 'audio':
            end = a['source_start'] + a['speed'] * (a['target_end'] - a['target_start'])
            if end - b['source_start'] > LIST:
                out.append((i + 1, end - b['source_start']))
    return out


def move(segments, i, new):
    a, b = segments[i - 1], segments[i]
    k = b['speed']
    source_at_new = a['source_start'] + a['speed'] * (new - a['target_start'])
    resume = b['target_start'] + (source_at_new - b['source_start']) / k    # same source time on the right line
    if not a['target_start'] < new < resume < b['target_end']:
        raise SystemExit(f'{new} does not fit between the pieces')
    return [*segments[:i - 1], dict(a, target_end=new),
            dict(kind='reference', target_start=new, target_end=resume, reason='target-only padding at section break'),
            dict(b, target_start=resume, source_start=source_at_new), *segments[i + 1:]]


def main():
    args = [a for a in sys.argv[1:] if not a.startswith('--')]
    work = Path(args[0])
    if len(args) == 1:
        for p in sorted(work.glob('fix_*/plan.json')):
            s = json.loads(p.read_text())['segments']
            print(p.parent.name[4:], [(round(s[i]['target_start'], 2), round(d, 3)) for i, d in back_steps(s)])
        return
    label, at, new = args[1], float(args[2]), float(args[3])
    path = work / f'fix_{label}' / 'plan.json'
    plan = json.loads(path.read_text())
    hit = [(i, d) for i, d in back_steps(plan['segments']) if abs(plan['segments'][i]['target_start'] - at) < 5]
    if len(hit) != 1:
        sys.exit(f'{label}: {len(hit)} joins near {at}')
    plan['segments'] = move(plan['segments'], hit[0][0], new)
    gap = plan['segments'][hit[0][0]]
    print(f"{label}: silent gap at {gap['target_start']:.3f}-{gap['target_end']:.3f}")
    plan['source_cuts'] = rp.derive_source_cuts(plan['segments'])
    plan.setdefault('review', []).append(dict(start=gap['target_start'], end=gap['target_end'], confidence='manual',
                                              reason='Disc is shorter here; silent target audio covers it.'))
    if '--write' in sys.argv:
        path.write_text(json.dumps(plan, indent=2))


if __name__ == '__main__':
    main()
