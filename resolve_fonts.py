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
    return {x.strip().casefold().lstrip('@') for x in text.split(',') if x.strip()}

def _norm_family(name):
    """Family name as libass matches it: no leading '@' (vertical-writing prefix)."""
    return ' '.join(str(name).split()).lstrip('@').strip()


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


def font_italic(path):
    """True when the font file is an italic/oblique face (fc-scan slant)."""
    r = subprocess.run(['fc-scan', '--format', '%{slant}\n', str(path)],
                       capture_output=True, text=True)
    if r.returncode:
        return False
    for line in r.stdout.splitlines():
        try:
            if int(line.strip()) != 0:
                return True
        except ValueError:
            pass
    return False


def _ass_scan(path):
    """Return (families, italic_families) named by an ASS/SSA file.

    families are in first-use order; italic_families are the subset actually
    used with an italic style or an active \\i tag.
    """
    text = Path(path).read_text(encoding='utf-8-sig', errors='replace')
    section = ''
    fmt = None
    order = []
    italic = []
    styles = {}

    def add(name, ital=False):
        name = _norm_family(name)
        if not name:
            return
        if name not in order:
            order.append(name)
        if ital and name not in italic:
            italic.append(name)

    def inline_italic(text):
        on = False
        seen = False
        for m in re.finditer(r'\\i(\d?)(?![A-Za-z])', text):
            v = m.group(1)
            on = True if v in ('', '1') else v != '0'
            seen = seen or on
        return seen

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
                st = d.get('Fontname', '')
                styles[d.get('Name', '').strip()] = (
                    st, d.get('Italic', '0').strip() not in ('0', ''))
                add(st)
        elif section == 'events' and s.startswith('Dialogue:'):
            parts = s.split(':', 1)[1].split(',', 9)
            if len(parts) < 10:
                continue
            st_name = parts[3].strip()
            st_font, st_ital = styles.get(st_name, ('', False))
            text = parts[9]
            for m in re.finditer(r'\\fn([^\\}]*)', text):
                add(m.group(1))
            ital = st_ital or inline_italic(text)
            if st_font:
                add(st_font, ital)
            for m in re.finditer(r'\\fn([^\\}]*)', text):
                if m.group(1):
                    add(m.group(1), ital)
    return order, italic


def ass_families(path):
    """Return the font families named by an ASS/SSA file, in first-use order.

    The leading '@' that marks a vertical-writing alias is dropped, as libass
    does when it matches the family.
    """
    return _ass_scan(path)[0]


def ass_italic_families(path):
    """Return the families actually used italic by an ASS/SSA file."""
    return _ass_scan(path)[1]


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
    italic_required = []
    for a in ass_files:
        for fam in ass_italic_families(a):
            if fam.casefold() not in {x.casefold() for x in italic_required}:
                italic_required.append(fam)
    missing = [f for f in required if f.casefold() not in covered]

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

    # Families used italic need an italic face attached: libass synthesizes
    # one from the regular face, but a real italic face is attached when the
    # font dirs have one.  Look through every font dir (a family's regular
    # face can live in an earlier dir than its italic face).
    covered_italic = set()
    for name, _ in rows:
        f = workdir / 'fonts' / name
        if f.is_file() and font_italic(f):
            covered_italic |= font_families(f)
    for p in added:
        if font_italic(p):
            covered_italic |= font_families(p)
    for fam in italic_required:
        if fam.casefold() in covered_italic:
            continue
        for d in font_dirs:
            hits = [p for p, fams in scan_dir(d)
                    if fam.casefold() in fams and font_italic(p)]
            if hits:
                for p in hits:
                    key = p.resolve()
                    if key not in seen_paths:
                        seen_paths.add(key)
                        added.append(p)
                break

    if not added:
        return rows

    added.sort(key=lambda p: p.name)
    dest = workdir / 'fonts'
    dest.mkdir(parents=True, exist_ok=True)
    for p in added:
        name = _safe_name(p.name)
        target = dest / name
        same = target.exists() and (hashlib.sha1(target.read_bytes()).digest()
                                    == hashlib.sha1(p.read_bytes()).digest())
        if same and name in {n for n, _ in rows}:
            continue
        if target.exists() and not same:
            stem, dot, suffix = name.rpartition('.')
            n = 2
            while target.exists():
                cand = f'{stem}_{n}{dot}{suffix}' if dot else f'{name}_{n}'
                target = dest / cand
                n += 1
            name = target.name
        if not same:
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
