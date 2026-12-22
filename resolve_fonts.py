#!/usr/bin/env python3
"""Resolve the fonts an ASS subtitle names and write the attachment list.

Usage: resolve_fonts.py WORKDIR --ass FILE [--ass FILE ...] [--font-dir DIR]...

WORKDIR/fonts/ holds the font files already attached to the subtitle source,
listed in WORKDIR/fonts.tsv (name<TAB>mimetype).  The script reads the font
families named by each ASS file (Style Fontname fields and \\fn overrides).
If no current font has a family, it searches the --font-dir folders in the
order given and copies every file of that family from the first folder that
has one.  Extra fonts are appended to headings.tsv in name order.  Exits 1
when a family cannot be found.
"""
import argparse
import hashlib
import re
import shutil
import subprocess
import sys
from pathlib import Path

MIME = {'.ttf': 'application/x-truetype-font',
        '.ttc': 'application/x-truetype-font',
        '.otf': 'application/vnd.ms-opentype'}
FONT_EXT = tuple(MIME)


class FontError(Exception):
    pass


def _split_families(text):
    return {x.strip().casefold() for x in text.split(',') if x.strip()}


def font_families(path):
    """Return the casefolded fontconfig family names of one font file."""
    r = subprocess.run(['fc-scan', '--format', '%{family}\n', str(path)],
                       capture_output=True, text=True)
    if r.returncode:
        return set()
    fams = set()
    for line in r.stdout.splitlines():
        fams |= _split_families(line)
    return fams


def ass_families(path):
    """Return the font families named by an ASS/SSA file, in first-use order."""
    text = Path(path).read_text(encoding='utf-8-sig', errors='replace')
    section = ''
    fmt = None
    order = []

    def add(name):
        name = ' '.join(str(name).split())
        if name and name not in order:
            order.append(name)

    for raw in text.splitlines():
        s = raw.strip()
        if not s:
            continue
        if s.startswith('[') and s.endswith(']'):
            section = s[1:-1].strip().lower()
            continue
        if 'styles' in section:
            if s.lower().startswith('format:'):
                fmt = [x.strip() for x in s.split(':', 1)[1].split(',')]
            elif s.lower().startswith('style:') and fmt:
                vals = [x.strip() for x in s.split(':', 1)[1].split(',')]
                d = dict(zip(fmt, vals))
                add(d.get('Fontname', ''))
        elif section == 'events' and s.startswith('Dialogue:'):
            for m in re.finditer(r'\\fn([^\\}]*)', s):
                add(m.group(1))
    return order


def _safe_name(name):
    name = str(name).replace('\\', '/').split('/')[-1]
    name = re.sub(r'[^A-Za-z0-9._-]+', '_', name).strip('._')
    return name or 'font'


def _existing(workdir):
    tsv = workdir / 'fonts.tsv'
    rows = []
    if tsv.is_file():
        for line in tsv.read_text(encoding='utf-8-sig').splitlines():
            if not line.strip():
                continue
            name, _, mime = line.partition('\t')
            name = name.strip()
            if not name:
                continue
            mime = mime.strip() or MIME.get(Path(name).suffix.lower(),
                                            'application/octet-stream')
            rows.append((name, mime))
    covered = set()
    for name, _ in rows:
        f = workdir / 'fonts' / name
        if f.is_file():
            covered |= font_families(f)
    return rows, covered


def resolve(workdir, ass_files, font_dirs):
    """Add fonts needed by ass_files to WORKDIR/fonts and fonts.tsv."""
    workdir = Path(workdir)
    rows, covered = _existing(workdir)
    required = []
    for a in ass_files:
        for fam in ass_families(a):
            if fam.casefold() not in {x.casefold() for x in required}:
                required.append(fam)
    missing = [f for f in required if f.casefold() not in covered]
    if not missing:
        return rows

    scans = {}

    def scan_dir(d):
        d = str(d)
        if d not in scans:
            items = []
            base = Path(d)
            if base.is_dir():
                for p in sorted(base.rglob('*')):
                    if p.is_file() and p.suffix.lower() in FONT_EXT:
                        items.append((p, font_families(p)))
            scans[d] = items
        return scans[d]

    added = []
    seen_paths = set()
    unresolved = []
    for fam in missing:
        found = []
        for d in font_dirs:
            hits = [p for p, fams in scan_dir(d) if fam.casefold() in fams]
            if hits:
                found = hits
                break
        if not found:
            unresolved.append(fam)
            continue
        for p in found:
            key = p.resolve()
            if key not in seen_paths:
                seen_paths.add(key)
                added.append(p)
    if unresolved:
        raise FontError('no font file for: ' + ', '.join(unresolved))

    added.sort(key=lambda p: p.name)
    dest = workdir / 'fonts'
    dest.mkdir(parents=True, exist_ok=True)
    for p in added:
        name = _safe_name(p.name)
        target = dest / name
        if target.exists():
            same = (hashlib.sha1(target.read_bytes()).digest()
                    == hashlib.sha1(p.read_bytes()).digest())
            if same:
                continue
            stem, dot, suffix = name.rpartition('.')
            n = 2
            while target.exists():
                cand = f'{stem}_{n}{dot}{suffix}' if dot else f'{name}_{n}'
                target = dest / cand
                n += 1
            name = target.name
        shutil.copy2(p, target)
        mime = MIME.get(target.suffix.lower(), 'application/octet-stream')
        rows.append((name, mime))
    (workdir / 'fonts.tsv').write_text(
        ''.join(f'{n}\t{m}\n' for n, m in rows), encoding='utf-8')
    return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('workdir')
    ap.add_argument('--ass', action='append', default=[])
    ap.add_argument('--font-dir', action='append', default=[])
    args = ap.parse_args()
    try:
        rows = resolve(args.workdir, args.ass, args.font_dir)
    except FontError as e:
        sys.exit(f'font resolution failed: {e}')
    print(f'fonts: {len(rows)}')


if __name__ == '__main__':
    main()
