#!/usr/bin/env python3
"""Every check on one finished output file. Reads only; changes nothing.

The output is compared with the target video, the manifest row and what the mux
stage meant to write (work/epNNN/mux.json: the streams, titles and chapters it
wrote). The sync checks need the work folder: fix_<label>/synced.flac and
fix_<label>/plan.json. The speech check needs work/epNNN/whisper.json or the
whisper extra (uv sync --extra whisper).

  ok     the check passed
  FAIL   a fault
  LOOK   worth a look or an ear, not a fault by itself
  known  accepted on purpose (--known FILE: ep, text, reason)
  skip   a check could not run (missing input or tool); never counted as passed

Usage:
  python audit.py --manifest episodes.tsv [--work DIR] [--known FILE] EP MKV
Exit: 0 all ok, known or LOOK; 1 a FAIL; 2 incomplete (a skip, no FAIL).
"""
import argparse
import collections
import difflib
import importlib.util
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent
sys.path[:0] = [str(ROOT)]
import check_edges as ce
import check_gaps as cg
import check_lags as cl
import refine_plan as rp
import retime_subs as rs
import sign_collisions as sc
from move_join import back_steps

COLUMNS = ('ep target src1 src2 out subs subs_ref sync_args chapters_from subs2 subs2_title '
           'audio_order audio_titles cover_from font_dirs subs_title subs_plan subs_overrides '
           'subs2_overrides subs_lift dialogue_styles caption_styles').split()
FINE_LIMIT, FINE_RUN = 0.030, 1.5     # s: finer than check_lags.py, which only fails on 2 s or more
LOST, LOST_SHARE = 0.6, 0.62          # a line this much shorter than in the source file, and under this share of it
LOUD = -60.0                          # dB: a repeat quieter than this cannot be heard
WHISPER_HINT = 'uv sync --extra whisper, or put a cached transcript in work/epNNN/whisper.json'

clock = lambda s: f'{int(s // 60)}:{s % 60:05.2f}'


def read_manifest(path):
    """[{column: value}] from a TSV manifest; paths are resolved against its folder."""
    path = Path(path)
    base = path.resolve().parent
    lines = [l.rstrip('\r\n') for l in path.read_text(encoding='utf-8-sig').splitlines() if l.strip()]
    header = None
    if lines and not lines[0].split('\t')[0].strip().isdigit():
        header = [h.strip() for h in lines[0].split('\t')]
        lines = lines[1:]
    names = [n if n in COLUMNS else COLUMNS[i] if i < len(COLUMNS) else n for i, n in enumerate(header or COLUMNS)]
    out = []
    for line in lines:
        if line.lstrip().startswith('#'):
            continue
        cols = line.split('\t')
        if header:
            row = {c: '' for c in COLUMNS}
            for i, name in enumerate(names):
                if i < len(cols) and name in row:
                    row[name] = cols[i].strip()
        else:
            row = {c: (cols[i].strip() if i < len(cols) else '') for i, c in enumerate(COLUMNS)}
        for k in ('target', 'src1', 'src2', 'out', 'subs', 'subs2', 'subs_plan'):
            if row.get(k) and not Path(row[k]).is_absolute():
                row[k] = str(base / row[k])
        out.append(row)
    return out


def plain(text):
    text = re.sub(r'\{[^}]*\}', '', text)
    return re.sub(r'\s+', ' ', re.sub(r'\\[Nnh]', ' ', text)).strip()


def cues(text):
    return [c for c in rs._ass_layout(text)[2] if plain(c['text'])]


def spoken(text, styles):
    return sorted((c for c in cues(text) if c['style'].lower() in styles), key=lambda c: c['start'])


def shortened(source, made, end, styles):
    """[(cue, seconds in the source file)] for lines that leave the screen far too early."""
    a, b = spoken(source, styles), spoken(made, styles)
    same = difflib.SequenceMatcher(None, [plain(c['text']) for c in a], [plain(c['text']) for c in b], autojunk=False)
    out = []
    for i, j, n in same.get_matching_blocks():
        for x, y in zip(a[i:i + n], b[j:j + n]):
            was, now = x['end'] - x['start'], y['end'] - y['start']
            if was - now > LOST and now < LOST_SHARE * was and y['end'] < end - 0.1:
                out.append((y, was))
    return out


def subtitle_faults(n, text, end, dup_styles):
    out = []
    for c in cues(text):
        say, at = plain(c['text'])[:60], clock(c['start'])
        if c['end'] <= c['start']:
            out.append(('FAIL', f'{at} never shown: {say}'))
        if c['end'] > end + 0.1:
            out.append(('FAIL', f'{at} runs past the end of the video: {say}'))
        elif c['end'] > end - 0.1 and 0 < c['end'] - c['start'] < rs.MIN_AT_END:
            out.append(('FAIL', f'{at} only flashes before the video ends: {say}'))
        if c['start'] > end - 60:
            for k in re.findall(r'[Ee]pisode (\d+)', plain(c['text'])):
                if int(k) != n + 1:
                    out.append(('FAIL', f'{at} names episode {k}, the next one is {n + 1}: {say}'))
    twice = collections.Counter((round(c['start'], 1), c['style'], plain(c['text'])) for c in cues(text)
                                if dup_styles is None or c['style'].lower() in dup_styles)
    out += [('FAIL', f'{clock(k[0])} is in the file {v} times: {k[2][:60]}') for k, v in twice.items() if v > 1]
    return out


def known(n, text, rows):
    return next((why for ep, part, why in rows if int(ep) == n and part in text), None)


def read_known(path):
    if not path or not Path(path).is_file():
        return []
    return [l.split('\t') for l in Path(path).read_text(encoding='utf-8').splitlines() if l.strip() and not l.startswith('#')]


def style_list(v):
    """['a', 'b'] from a comma/space string or an iterable of names."""
    if isinstance(v, str):
        v = v.replace(',', ' ').split()
    return [str(x).strip() for x in (v or []) if str(x).strip()]


def one_track(got, want):
    """A got (type, codec, channels, title, default) matches want; a None in want accepts any value."""
    return len(got) == len(want) and all(w is None or g == w for g, w in zip(got, want))


def same_tracks(got, want):
    return len(got) == len(want) and all(one_track(g, w) for g, w in zip(got, want))


class Audit:
    """One episode. ROW is a manifest row (read_manifest), MUX the record the mux stage wrote."""

    def __init__(self, ep, mkv, row, work, mux=None, known_rows=None, names=None,
                 dialogue_styles=None, caption_styles=None, source=None, approved=None,
                 language='ja', device='cuda', compute_type='float16'):
        self.ep, self.mkv, self.row, self.work = int(ep), str(mkv), row, Path(work)
        self.mux = mux
        self.known = known_rows or []
        self.names = names or {}
        raw = dialogue_styles if dialogue_styles else (row.get('dialogue_styles') or 'def2')
        self.dialogue = [s.lower() for s in style_list(raw)]
        caps = caption_styles if caption_styles is not None else (row.get('caption_styles') or '')
        self.caption_styles = style_list(caps) or None
        self.source = source or self.source_from_manifest
        self.approved_check = approved
        self.whisper = dict(language=language, device=device, compute_type=compute_type)
        self.failed = self.incomplete = False

    # ---- output -----------------------------------------------------------
    def say(self, kind, what, text=''):
        why = known(self.ep, f'{what}: {text}', self.known) if kind == 'FAIL' else None
        if why:
            kind, text = 'known', f'{text} ({why})'
        self.failed |= kind == 'FAIL'
        self.incomplete |= kind == 'skip'
        print(f'{kind:5} {what}' + (f': {text}' if text else ''), flush=True)

    def check(self, what, ok, text=''):
        self.say('ok' if ok else 'FAIL', what, '' if ok else text)

    def skip(self, what, why):
        self.say('skip', what, why)

    def each(self, what, faults):
        """One line per fault: a known one must not hide another."""
        for text in faults:
            self.say('FAIL', what, text)
        if not faults:
            self.say('ok', what)

    def ff(self, *args):
        r = subprocess.run(['ffmpeg', '-v', 'error', '-nostdin', '-y', *map(str, args)], capture_output=True)
        if r.returncode:
            raise RuntimeError(r.stderr.decode(errors='replace')[-300:])
        return r

    def name(self, label, default=None):
        return self.names.get(label) or default or label

    # ---- run --------------------------------------------------------------
    def run(self, x):
        self.x = Path(x)
        self.probe()
        self.unpack()
        for step in (self.layout, self.same_as_target, self.sync, self.joins, self.subtitles):
            step()
        verdict = 'FAIL' if self.failed else 'INCOMPLETE' if self.incomplete else 'PASS'
        print(f"ep{self.ep} audit: {verdict}")
        return self.exit_code()

    def exit_code(self):
        return 1 if self.failed else 2 if self.incomplete else 0

    def probe(self):
        r = subprocess.run(['ffprobe', '-v', 'error', '-show_streams', '-show_format', '-show_chapters', '-of', 'json', self.mkv],
                           capture_output=True, check=True)
        self.info = json.loads(r.stdout)
        self.end = float(self.info['format']['duration'])
        target = self.row.get('target', '')
        self.target = target if target and Path(target).is_file() else None
        self.target_info, self.target_chapters = None, None
        if self.target:
            r = subprocess.run(['ffprobe', '-v', 'error', '-show_streams', '-show_chapters', '-of', 'json', self.target], capture_output=True)
            if not r.returncode:
                info = json.loads(r.stdout)
                self.target_info, self.target_chapters = info['streams'], info.get('chapters', [])

    def entries(self, kind):
        """The mux entry for each output stream of this kind, in output order."""
        if not self.mux:
            return None
        return [s for s in self.mux.get('streams', []) if s.get('type') == kind]

    def unpack(self):
        x = self.x
        streams = [(i, s) for i, s in enumerate(self.info['streams']) if s['codec_type'] in ('audio', 'subtitle')]
        audio = [s for s in self.info['streams'] if s['codec_type'] == 'audio']
        subs = [s for s in self.info['streams'] if s['codec_type'] == 'subtitle']
        self.audio_entries = self.entries('audio')
        self.sub_entries = self.entries('subtitle')
        self.target_audio = None
        self.sound_labels = []
        if self.audio_entries is not None and len(self.audio_entries) == len(audio):
            for i, (s, e) in enumerate(zip(audio, self.audio_entries)):
                label = e.get('label', f'a:{i}')
                if label == 'target':
                    self.target_audio = i
                else:
                    self.sound_labels.append(label)
                    (x / f'fix_{label}').mkdir(parents=True, exist_ok=True)
                    self.ff('-i', self.mkv, '-map', f'0:a:{i}', '-c', 'copy', x / f'fix_{label}/synced.flac')
        else:
            self.audio_entries = None
        if self.target_audio is not None:
            self.ff('-i', self.mkv, '-map', f'0:a:{self.target_audio}', '-c', 'copy', x / 'target_audio.mka')
        # the pipeline's own extract when it is there: the whisper cache is keyed on its hash
        w = self.work / f'ep{self.ep:03d}/target_audio.mka'
        self.tref = w if w.is_file() else x / 'target_audio.mka'
        self.text = {}
        self.sub_files = {}
        for i, s in enumerate(subs):
            label = (self.sub_entries[i].get('label') if self.sub_entries and i < len(self.sub_entries) else None) or f'subs{i + 1}'
            title = (self.sub_entries[i].get('title') if self.sub_entries and i < len(self.sub_entries) else None) or s.get('tags', {}).get('title')
            key = self.name(label, title or f'S{i + 1}')
            p = x / f'sub{i}.ass'
            self.ff('-i', self.mkv, '-map', f'0:s:{i}', '-c', 'copy', p)
            self.text[key] = p.read_text(encoding='utf-8-sig', errors='replace')
            self.sub_files[key] = (i, label, str(p))
        (x / 'fonts').mkdir(exist_ok=True)
        # ffmpeg reports an error here because no output file is named; the fonts are written.
        subprocess.run(['ffmpeg', '-v', 'quiet', '-nostdin', '-dump_attachment:t', '', '-i', self.mkv], cwd=x / 'fonts')

    # ---- checks -----------------------------------------------------------
    def layout(self):
        tag = lambda s, k: s.get('tags', {}).get(k)
        got = [(s['codec_type'], s['codec_name'].split('_')[0], s.get('channels'), tag(s, 'title'), s['disposition']['default'])
               for s in self.info['streams'] if s['codec_type'] in ('video', 'audio', 'subtitle')]
        want = self.expected_layout()
        if want is None:
            self.skip('tracks, names, order and defaults', 'mux.json: the mux stage did not record what it wrote (rerun mux)')
        else:
            self.check('tracks, names, order and defaults', same_tracks(got, want),
                       str([g for g, w in zip(got, want) if not one_track(g, w)] or f'{len(got)} != {len(want)}: {got}'))
            ch = (self.mux.get('chapters') or {}).get('from')
            if ch == 'target':
                self.check('chapters', self.target_chapters is not None and len(self.info['chapters']) == len(self.target_chapters),
                           f"{len(self.info['chapters'])} chapters, the target has {len(self.target_chapters or [])}")
            elif ch:
                self.check('chapters', len(self.info['chapters']) >= 1, 'no chapters')
            else:
                self.skip('chapters', 'mux.json has no chapters record')
        r = subprocess.run(['fc-scan', '--format', '%{family}|%{fullname}|%{postscriptname}\\n', self.x / 'fonts'], capture_output=True, text=True)
        have = {f.strip().lower() for f in re.split(r'[|,\n]', r.stdout)}
        need = set()
        for text in self.text.values():
            font = {}
            for l in text.splitlines():
                if l.startswith('Style:'):
                    f = l[6:].strip().split(',')
                    font[f[0].strip().lstrip('*').lower()] = f[1].strip().lstrip('@').lower()
            for c in cues(text):
                need.add(font.get(c['style'].lower().lstrip('*'), f"style {c['style']} is not defined"))
                need |= {f.strip().lstrip('@').lower() for f in re.findall(r'\\fn([^\\}]+)', c['text'])}
        self.check('fonts attached', need <= have, str(sorted(need - have)))

    def expected_layout(self):
        """[(type, codec, channels, title, default)] as the mux stage meant to write it."""
        if not self.mux or not self.target_info or self.audio_entries is None:
            return None
        tv = next((s for s in self.target_info if s['codec_type'] == 'video'), None)
        ta = next((s for s in self.target_info if s['codec_type'] == 'audio'), None)
        out = []
        for e in self.mux.get('streams', []):
            if e.get('type') == 'video':
                out.append(('video', (tv or {}).get('codec_name', '').split('_')[0], None, None, bool(e.get('default', True))))
            elif e.get('type') == 'audio':
                if e.get('label') == 'target':
                    out.append(('audio', (ta or {}).get('codec_name', '').split('_')[0], (ta or {}).get('channels'),
                                e.get('title'), bool(e.get('default'))))
                else:
                    ch = e.get('channels')
                    if ch is None and e.get('label'):
                        f = self.work / f'ep{self.ep:03d}' / f'fix_{e["label"]}/synced.flac'
                        if f.is_file():
                            r = subprocess.run(['ffprobe', '-v', 'error', '-select_streams', 'a:0', '-show_entries',
                                                'stream=channels', '-of', 'default=nw=1:nk=1', str(f)], capture_output=True, text=True)
                            ch = int(r.stdout.strip()) if r.stdout.strip().isdigit() else None
                    out.append(('audio', 'flac', ch, e.get('title'), bool(e.get('default'))))
            elif e.get('type') == 'subtitle':
                out.append(('subtitle', 'ass', None, e.get('title'), bool(e.get('default'))))
        return out

    def same_as_target(self):
        r = subprocess.run(['ffmpeg', '-v', 'error', '-nostdin', '-i', self.mkv, '-map', '0:v', '-map', '0:a', '-f', 'null', '-'],
                           capture_output=True, text=True)
        self.check('plays without errors', not r.stderr and not r.returncode, r.stderr[:200])
        if not self.target:
            for what in ('picture is the target file', 'target sound is the target file'):
                self.skip(what, 'target file is not available')
            return
        md5 = lambda f, m, *codec: self.ff('-i', f, '-map', m, *codec, '-f', 'md5', '-').stdout
        self.check('picture is the target file', md5(self.mkv, '0:v:0', '-c', 'copy') == md5(self.target, '0:v:0', '-c', 'copy'), 'differs')
        if self.target_audio is None:
            self.skip('target sound is the target file', 'mux.json: the output audio track labelled target is not known')
            return
        pcm = ('-c:a', 'pcm_f32le')
        self.check('target sound is the target file',
                   md5(self.mkv, f'0:a:{self.target_audio}', *pcm) == md5(self.target, '0:a:0', *pcm), 'differs')

    def plans(self):
        out = {}
        for l in self.sound_labels:
            p = self.work / f'ep{self.ep:03d}' / f'fix_{l}/plan.json'
            if p.is_file():
                out[l] = json.loads(p.read_text())
        return out

    def sync(self):
        if self.mux is None or self.target_audio is None:
            for what in ('in sync', 'has no missed cut', 'has silent gaps', 'loses no sound at a cut'):
                self.skip(f'sound {what}', 'no mux.json or no target audio track in the output')
            return
        plans = self.plans()
        missing = [l for l in self.sound_labels if l not in plans]
        if missing:
            self.skip('sound checks', f'no plan.json in {self.work}/ep{self.ep:03d}/fix_*/ for: ' + ' '.join(missing))
            return
        target = rp.load(self.tref)
        ref, end = rp.envelope(target), len(target) / rp.SR
        self.sound = {l: rp.load(self.x / f'fix_{l}/synced.flac') for l in self.sound_labels}
        if self.end - end > 0.3:
            self.say('LOOK', 'length', f'the sound ends {self.end - end:.1f} s before the picture')
        capture = cg.first_channel(self.tref)
        show = lambda runs: ' '.join(f'{clock(a)}-{clock(b)} {l * 1000:+.0f}ms' for a, b, l in runs)
        heard = {l: rp.envelope(w) for l, w in self.sound.items()}
        plain_tracks = [l for l in self.sound_labels if not plans[l].get('timed_from')]
        first = plain_tracks[0] if plain_tracks else None
        for l in self.sound_labels:
            name = self.name(l)
            pts = cl.lags(heard[l], ref, end)
            other = plans[l].get('timed_from')
            if other:
                runs = cl.bad_runs(cl.lags(self.sound[l], self.sound[other], end, rp.SR))
                self.check(f'{name} in sync with {self.name(other)}', not runs and len(pts) >= 500,
                           show(runs) or f'only {len(pts)} windows could be measured')
            else:
                runs = cl.bad_runs(pts)
                self.check(f'{name} in sync', not runs and len(pts) >= 500,
                           show(runs) or f'only {len(pts)} windows could be measured')
            fine = cl.bad_runs(pts, FINE_LIMIT, FINE_RUN)
            if fine and not (runs and not other):
                self.say('LOOK', f'{name} against the capture', show(fine))
            disc = None if l == first else heard[first]
            far = cg.far_off(heard[l], ref, end, disc)
            self.check(f'{name} has no missed cut', not far, ' '.join(f'{clock(a)}-{clock(b)} {s:+.2f}s' for a, b, s, _ in far))
            fills = cg.copied(cg.first_channel(self.x / f'fix_{l}/synced.flac'), capture)
            self.check(f'{name} has silent gaps', not fills, 'capture sound at ' + ' '.join(clock(a) for a, _ in fills))
            if l != first:
                lost = cg.lost_at_cuts(self.sound[l], [self.sound[first], target] if first else [target], plans[l]['segments'])
                self.check(f'{name} loses no sound at a cut', not lost,
                           ' '.join(f'{clock(a)} {s:.2f}s' for a, s in lost))

    def joins(self):
        if self.mux is None or self.target_audio is None:
            return
        plans = self.plans()
        if any(l not in plans for l in self.sound_labels):
            return
        if not hasattr(self, 'sound'):
            return
        for l in self.sound_labels:
            s = plans[l].get('segments', [])
            loud = []
            for i, d in back_steps(s):
                t, w = s[i]['target_start'], self.sound[l]
                if int((t + d) * rp.SR) > len(w):
                    continue
                level = 20 * np.log10(np.sqrt(np.mean(w[int((t - d) * rp.SR):int((t + d) * rp.SR)] ** 2)) + 1e-6)
                if level > LOUD:
                    loud.append(f'{clock(t)} {d:.2f}s')
            self.each(f'{self.name(l)} repeats no sound', loud)

    def source_from_manifest(self, key, i):
        """(path, text) of the subtitle file the manifest names for this track, or None."""
        col = ('subs', 'subs2')[i] if i < 2 else None
        p = self.row.get(col, '') if col else ''
        if not p or not Path(p).is_file():
            return None
        if Path(p).suffix.lower() not in ('.ass', '.ssa'):
            return None
        return Path(p).read_text(encoding='utf-8-sig', errors='replace')

    def whisper_ok(self):
        """(True, cache) when the speech check can run; (False, why) otherwise."""
        cache = self.work / f'ep{self.ep:03d}/whisper.json'
        if cache.is_file():
            return True, cache
        if importlib.util.find_spec('faster_whisper'):
            return True, cache
        return False, 'no cached whisper.json and faster-whisper is not installed: ' + WHISPER_HINT

    def subtitles(self):
        if not self.text:
            return
        renderer = sc.Renderer(self.target, str(self.x / 'fonts')) if self.target else None
        for key, text in self.text.items():
            i, label, ass = self.sub_files[key]
            if self.approved_check:
                self.check(f'{key} is what the user approved', self.approved_check(key, label, i, text), 'differs from the draft')
            dup = self.dialogue if self.caption_styles is None else self.dialogue + [s.lower() for s in self.caption_styles]
            for kind, what in subtitle_faults(self.ep, text, self.end, None if self.caption_styles is None else set(dup)):
                self.say(kind, key, what)
            src = self.source(key, i)
            if src is None:
                self.skip(f'{key} lines stay as long as in the source', 'no ASS source file in the manifest for this track')
            else:
                short = shortened(src, text, self.end, self.dialogue)
                self.each(f'{key} lines stay as long as in the source',
                          [f"{clock(c['start'])} {c['end'] - c['start']:.1f}s instead of {was:.1f}s: {plain(c['text'])[:40]}" for c, was in short])
            ok, cache = self.whisper_ok()
            if not ok:
                self.skip(f'{key} follows the speech', cache)
            else:
                cmd = [sys.executable, ROOT / 'verify_subs.py', '--gate', '--audio', self.tref, '--subs', ass,
                       '--style', ','.join(self.dialogue), '--cache', cache, '--language', self.whisper['language'],
                       '--device', self.whisper['device'], '--compute-type', self.whisper['compute_type']]
                r = subprocess.run(cmd, capture_output=True, text=True, cwd=self.work)
                self.check(f'{key} follows the speech', r.returncode == 0, (r.stdout + r.stderr)[-300:].replace('\n', ' '))
            if not self.target:
                self.skip(f'{key} has no touching text', 'target file is not available')
            else:
                r = subprocess.run([sys.executable, ROOT / 'sign_collisions.py', self.target, ass, '--fonts', self.x / 'fonts',
                                    '--dialogue-overlap'], capture_output=True, text=True)
                self.check(f'{key} has no touching text', ' 0 with mask intersection' in r.stdout,
                           (r.stdout + r.stderr)[-300:].replace('\n', ' '))
            if not renderer:
                self.skip(f'{key} captions are inside the picture', 'target file is not available')
                continue
            styles = None if self.caption_styles is None else set(self.caption_styles)
            cut = [f"{clock(c['start'])} {'/'.join(side)}: {plain(c['text'])[:40]}"
                   for _, c, _, _, _, _, side in ce.captions(renderer, Path(ass), styles) if side]
            self.each(f'{key} captions are inside the picture', cut)


def main():
    ap = argparse.ArgumentParser(description='Every check on one finished output file.')
    ap.add_argument('--manifest', required=True, help='TSV manifest (episodes.tsv)')
    ap.add_argument('--work', default=None, help='work folder (default: <manifest folder>/work)')
    ap.add_argument('--known', default=None, help='TSV of accepted findings: ep, text, reason')
    ap.add_argument('--language', default='ja', help='speech language for whisper (default ja)')
    ap.add_argument('--device', default='cuda', help='whisper device: cuda or cpu (default cuda)')
    ap.add_argument('--compute-type', default='float16', help='whisper compute type (default float16)')
    ap.add_argument('ep', type=int)
    ap.add_argument('mkv', nargs='?', help='output file (default: the manifest out column, or EpNNN_merged.mkv beside the target)')
    a = ap.parse_args()
    rows = read_manifest(a.manifest)
    row = next((r for r in rows if r['ep'].strip() and int(r['ep']) == a.ep), None)
    if row is None:
        sys.exit(f'ep{a.ep}: not in {a.manifest}')
    work = Path(a.work) if a.work else Path(a.manifest).resolve().parent / 'work'
    if not a.mkv:
        a.mkv = row.get('out') or str(Path(row['target']).parent / f'Ep{a.ep:03d}_merged.mkv')
    if not Path(a.mkv).is_file():
        sys.exit(f'no such output file: {a.mkv}')
    if not Path(a.mkv).is_file():
        sys.exit(f'no such output file: {a.mkv}')
    if not Path(a.mkv).is_file():
        sys.exit(f'no such output file: {a.mkv}')
    if not Path(a.mkv).is_file():
        sys.exit(f'no such output file: {a.mkv}')
    muxp = work / f'ep{a.ep:03d}' / 'mux.json'
    mux = json.loads(muxp.read_text()) if muxp.is_file() else None
    audit = Audit(a.ep, a.mkv, row, work, mux=mux, known_rows=read_known(a.known),
                  language=a.language, device=a.device, compute_type=a.compute_type)
    with tempfile.TemporaryDirectory() as x:
        sys.exit(audit.run(Path(x)))


if __name__ == '__main__':
    main()
