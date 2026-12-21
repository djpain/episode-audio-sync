#!/usr/bin/env python3
"""Print a draft episodes.tsv manifest from a folder of episode files.

Usage: discover.py --dir DIR --target REGEX [--src1 REGEX] [--src2 REGEX]
                   [--subs REGEX] [--subs-ref NAME] [EP ...]

Each REGEX is matched against file names. It must contain a named group
(?P<ep>...) for the episode number. There are no default patterns.
Rows are printed as a TSV manifest: ep, target, src1, src2, out, subs,
subs_ref. A blank column means no match or more than one match (reported on
stderr). Relative paths are relative to DIR.
"""
import argparse
import os
import re
import sys


def compile_pattern(opt, pattern):
    if not pattern:
        return None
    rx = re.compile(pattern, re.I)
    if 'ep' not in rx.groupindex:
        sys.exit(f'{opt} pattern needs a named group (?P<ep>...)')
    return rx


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--dir', default='.')
    ap.add_argument('--target')
    ap.add_argument('--src1')
    ap.add_argument('--src2')
    ap.add_argument('--subs')
    ap.add_argument('--subs-ref', default='src1')
    ap.add_argument('eps', nargs='*')
    args = ap.parse_args()
    rx = {k: compile_pattern('--' + k, getattr(args, k))
          for k in ('target', 'src1', 'src2', 'subs')}
    if rx['target'] is None:
        sys.exit('--target REGEX is required')
    d = os.path.abspath(args.dir)
    files = [n for n in sorted(os.listdir(d))
             if os.path.isfile(os.path.join(d, n))]

    def index(pattern):
        out = {}
        if pattern is None:
            return out
        for n in files:
            m = pattern.search(n)
            if m:
                out.setdefault(str(m.group('ep')), []).append(n)
        return out

    idx = {k: index(rx[k]) for k in ('target', 'src1', 'src2', 'subs')}
    eps = ([e.zfill(3) for e in args.eps] if args.eps
           else sorted(e.zfill(3) for e in idx['target']))

    def pick(label, ep, lst):
        if len(lst) == 1:
            return lst[0]
        if not lst:
            print(f'ep {ep}: no {label} found', file=sys.stderr)
            return ''
        print(f'ep {ep}: {len(lst)} {label} candidates: {lst}', file=sys.stderr)
        return ''

    print('ep\ttarget\tsrc1\tsrc2\tout\tsubs\tsubs_ref')
    for ep in eps:
        def get(key):
            if rx[key] is None:
                return ''
            lst = idx[key].get(ep) or idx[key].get(str(int(ep))) or []
            return pick(key, ep, lst)

        t = get('target')
        sb = get('subs')
        print('\t'.join([ep, t, get('src1'), get('src2'), '', sb,
                         args.subs_ref if sb else '']))


if __name__ == '__main__':
    main()
