#!/usr/bin/env python3
"""Subtitle timing report from a local Whisper transcript (report only).

Usage (run through verify_subs.sh, or bin/python-whisper):
    verify_subs.py --audio AUDIO --subs SUBS --style def2 --cache CACHE.json

The audio is transcribed once (faster-whisper, word timestamps + VAD) and the
result is cached in CACHE.json together with the model name and audio SHA-256.
Later runs reuse the cache.

For each cue whose style is in --style (dialogue style, e.g. def2 for
sub1 and sub2, Default for sub3) the cue start is matched to the nearest utterance
onset. An utterance onset is a word start preceded by a gap of at least --gap
seconds, or a VAD segment start. Offsets are cue_start - onset: negative means
the cue starts before the speech.

Also reports:
  unmatched: dialogue cues with no onset within --max-match seconds
  uncovered_speech: Whisper segments >= --min-speech seconds with no cue

Exit status is 0 unless a hard error occurs.  With --gate it is 1 when the
dialogue does not follow the speech (see gate_problems); sync-episodes.sh runs
that before the mux.
"""
import argparse
import bisect
import hashlib
import json
import subprocess
import sys
from pathlib import Path

EPS = 1e-6

# --gate.  Set on 20 tracks of 10 episodes: correct tracks are at most 0.21 s from
# USUAL_MS in every window and have 77% or more of their lines near it.  Tracks with
# wrong times were 0.45 s or more off in a window; shifted by 2-90 s, 38% or less.
USUAL_MS = 200.0        # cue start minus Whisper onset of a correct track
WINDOW = 180.0          # seconds
WINDOW_LINES = 12       # matched lines a window needs to be judged
WINDOW_TOL_MS = 300.0   # largest distance of a window's median from USUAL_MS
MIN_WINDOWS = 3
NEAR_MS = 500.0
NEAR_SHARE = 0.60


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for block in iter(lambda: f.read(1 << 20), b''):
            h.update(block)
    return h.hexdigest()


def parse_clock(s):
    h, m, rest = s.strip().split(':')
    return int(h) * 3600 + int(m) * 60 + float(rest)


def parse_cues(subs_path, styles, exclude=()):
    """Return [{'start','end','style','text'}] for Dialogue lines."""
    want = {x.strip().lower() for x in styles}
    out = []
    for line in Path(subs_path).read_text(encoding='utf-8-sig', errors='replace').splitlines():
        if not line.startswith('Dialogue:'):
            continue
        parts = line.split(':', 1)[1].split(',', 9)
        if len(parts) != 10:
            continue
        style = parts[3].strip()
        if style.lower() not in want:
            continue
        start, end = parse_clock(parts[1]), parse_clock(parts[2])
        if any(lo <= start < hi for lo, hi in exclude):
            continue
        out.append(dict(start=start, end=end, style=style, text=parts[9].strip()))
    return out


def utterance_onsets(segments, gap=0.3, dedupe=0.05):
    """Word starts preceded by >= gap seconds of silence, plus segment starts."""
    onsets = []
    prev_end = None
    for seg in segments:
        if seg.get('start') is not None:
            onsets.append(float(seg['start']))
        for w in seg.get('words') or []:
            ws, we = w.get('start'), w.get('end')
            if ws is None:
                continue
            ws = float(ws)
            if prev_end is None or ws - prev_end >= gap:
                onsets.append(ws)
            prev_end = float(we) if we is not None else ws
    onsets.sort()
    out = []
    for x in onsets:
        if not out or x - out[-1] > dedupe:
            out.append(x)
    return out


def match_cues(cues, onsets, max_match=1.5):
    rows = []
    for i, c in enumerate(cues):
        k = bisect.bisect_left(onsets, c['start'])
        cands = [j for j in (k - 1, k) if 0 <= j < len(onsets)]
        if not cands:
            rows.append(dict(index=i, start=c['start'], end=c['end'], onset=None, offset_ms=None,
                             text=c['text']))
            continue
        j = min(cands, key=lambda j: abs(onsets[j] - c['start']))
        off = c['start'] - onsets[j]
        if abs(off) > max_match:
            rows.append(dict(index=i, start=c['start'], end=c['end'], onset=None, offset_ms=None,
                             text=c['text']))
        else:
            rows.append(dict(index=i, start=c['start'], end=c['end'], onset=round(onsets[j], 3),
                             offset_ms=round(off * 1000, 1), text=c['text']))
    return rows


def summarize(rows, n_cues):
    vals = [r['offset_ms'] for r in rows if r['offset_ms'] is not None]
    vals.sort()
    def pct(p):
        if not vals:
            return None
        i = min(len(vals) - 1, max(0, int(round(p * (len(vals) - 1)))))
        return vals[i]
    abss = sorted(abs(v) for v in vals)
    def apct(p):
        if not abss:
            return None
        i = min(len(abss) - 1, max(0, int(round(p * (len(abss) - 1)))))
        return abss[i]
    return dict(
        n_cues=n_cues, n_matched=len(vals), n_unmatched=n_cues - len(vals),
        median_ms=pct(0.5), mean_ms=round(sum(vals) / len(vals), 1) if vals else None,
        p10_ms=pct(0.1), p90_ms=pct(0.9), p90_abs_ms=apct(0.9), max_abs_ms=apct(1.0),
    )


def gate_problems(rows):
    """Reasons why the dialogue does not follow the speech; [] when it does.

    ``rows`` are match_cues rows of the whole episode.  Windows catch an offset, a
    drift and a jump.  The share of near lines catches subtitles that are seconds
    off: those meet some other line, and their medians can average out.
    """
    problems, judged = [], 0
    clock = lambda t: f'{int(t // 60)}:{int(t % 60):02d}'
    end = max((r['start'] for r in rows), default=0.0)
    for k in range(int(end // WINDOW) + 1):
        lo, hi = k * WINDOW, (k + 1) * WINDOW
        vals = sorted(r['offset_ms'] for r in rows
                      if r['offset_ms'] is not None and lo <= r['start'] < hi)
        if len(vals) < WINDOW_LINES:
            continue
        judged += 1
        off = vals[len(vals) // 2] - USUAL_MS
        if abs(off) > WINDOW_TOL_MS:
            problems.append(f'{clock(lo)}-{clock(hi)}: {off:+.0f} ms from the usual offset '
                            f'({len(vals)} lines)')
    if judged < MIN_WINDOWS:
        problems.append(f'only {judged} windows have enough lines to judge '
                        f'(need {MIN_WINDOWS})')
    near = sum(r['offset_ms'] is not None and abs(r['offset_ms'] - USUAL_MS) <= NEAR_MS
               for r in rows)
    if rows and near < NEAR_SHARE * len(rows):
        problems.append(f'only {100 * near // len(rows)}% of the lines are within '
                        f'{NEAR_MS:.0f} ms of the usual offset (need {NEAR_SHARE:.0%})')
    return problems


def uncovered_speech(segments, cues, min_speech=1.0, exclude=()):
    out = []
    for s in segments:
        a, b = float(s['start']), float(s['end'])
        if b - a < min_speech:
            continue
        if any(lo <= a < hi for lo, hi in exclude):
            continue
        if not any(c['start'] < b - EPS and c['end'] > a + EPS for c in cues):
            out.append(dict(start=round(a, 3), end=round(b, 3),
                            text=(s.get('text') or '').strip()))
    return out


def transcribe(audio_path, model_name, language='ja', device='cuda', compute_type='float16'):
    import numpy as np
    from faster_whisper import WhisperModel
    r = subprocess.run(['ffmpeg', '-v', 'error', '-nostdin', '-i', str(audio_path),
                        '-map', '0:a:0', '-ac', '1', '-ar', '16000', '-f', 'f32le', '-'],
                       capture_output=True)
    if r.returncode:
        raise RuntimeError(r.stderr.decode(errors='replace')[-500:])
    audio = np.frombuffer(r.stdout, dtype=np.float32)
    model = WhisperModel(model_name, device=device, compute_type=compute_type)
    it, info = model.transcribe(
        audio, language=language, word_timestamps=True, vad_filter=True,
        condition_on_previous_text=False, beam_size=5)
    segs = []
    for s in it:
        segs.append(dict(
            start=round(float(s.start), 3), end=round(float(s.end), 3),
            text=s.text.strip(), no_speech_prob=round(float(s.no_speech_prob), 4),
            words=[dict(start=round(float(w.start), 3), end=round(float(w.end), 3),
                        word=w.word, probability=round(float(w.probability), 3))
                   for w in (s.words or []) if w.start is not None]))
    return dict(model=model_name, language=info.language,
                language_probability=round(float(info.language_probability), 3),
                duration=round(float(info.duration), 3), segments=segs)


def load_or_transcribe(audio_path, cache_path, model_name, device='cuda',
                       compute_type='float16', language='ja'):
    """Return the cached Whisper transcript for audio, transcribing if stale."""
    audio = Path(audio_path)
    cache_path = Path(cache_path)
    digest = sha256_file(audio)
    cache = None
    if cache_path.exists():
        try:
            cache = json.loads(cache_path.read_text())
        except Exception:
            cache = None
    requested = cache.get('language_requested', cache.get('language')) if cache else None
    if (cache and cache.get('audio_sha256') == digest and cache.get('model') == model_name
            and (requested is None or requested == language)):
        return cache, digest
    cache = transcribe(audio, model_name, language=language, device=device,
                       compute_type=compute_type)
    cache['language_requested'] = language
    cache['audio'] = str(audio)
    cache['audio_sha256'] = digest
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text(json.dumps(cache, ensure_ascii=False))
    print(f'transcribed {audio.name} with {model_name}: {len(cache["segments"])} segments',
          file=sys.stderr)
    return cache, digest


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--audio', required=True)
    ap.add_argument('--subs', required=True)
    ap.add_argument('--style', required=True, help='dialogue style name(s), comma list')
    ap.add_argument('--cache', required=True, help='whisper transcript cache json')
    ap.add_argument('--report', default=None, help='write the report json here (default: stdout)')
    ap.add_argument('--model', default='large-v3')
    ap.add_argument('--language', default='ja', help='spoken language (default ja)')
    ap.add_argument('--device', default='cuda')
    ap.add_argument('--compute-type', default='float16')
    ap.add_argument('--gap', type=float, default=0.3)
    ap.add_argument('--max-match', type=float, default=1.5)
    ap.add_argument('--min-speech', type=float, default=1.0)
    ap.add_argument('--exclude', action='append', default=[],
                    help='skip cues/speech starting in START-END (repeatable)')
    ap.add_argument('--gate', action='store_true',
                    help='exit 1 when the dialogue does not follow the speech')
    ap.add_argument('--sections', default='',
                    help='comma list of [name:]START-END for section stats')
    a = ap.parse_args()

    def parse_ranges(items):
        out = []
        for it in items:
            lo, hi = it.split('-', 1)
            out.append((float(lo), float(hi)))
        return out

    exclude = parse_ranges(a.exclude)
    sections = []
    for part in filter(None, a.sections.split(',')):
        if ':' in part:
            name, rng = part.split(':', 1)
        else:
            name, rng = part, part
        lo, hi = rng.split('-', 1)
        sections.append((name.strip(), float(lo), float(hi)))

    audio = Path(a.audio)
    cache_path = Path(a.cache)
    cache, digest = load_or_transcribe(audio, cache_path, a.model,
                                       device=a.device, compute_type=a.compute_type,
                                       language=a.language)

    segments = cache['segments']
    cues = parse_cues(a.subs, a.style.split(','), exclude)
    onsets = utterance_onsets(segments, gap=a.gap)
    rows = match_cues(cues, onsets, a.max_match)
    report = dict(
        ok=None,
        audio=str(audio), audio_sha256=digest, model=cache.get('model'),
        language=cache.get('language'), duration=cache.get('duration'),
        subs=str(a.subs), styles=a.style.split(','),
        params=dict(gap_s=a.gap, max_match_s=a.max_match, min_speech_s=a.min_speech,
                    exclude=[list(x) for x in exclude]),
        summary=summarize(rows, len(cues)),
        sections={},
        unmatched=[{k: r[k] for k in ('start', 'end', 'text')}
                   for r in rows if r['offset_ms'] is None],
        uncovered_speech=uncovered_speech(segments, cues, a.min_speech, exclude),
        cues=rows,
    )
    for name, lo, hi in sections:
        sub = [r for r in rows if lo <= r['start'] < hi]
        report['sections'][name] = summarize(sub, len(sub))

    text = json.dumps(report, ensure_ascii=False, indent=1)
    if a.report:
        Path(a.report).parent.mkdir(parents=True, exist_ok=True)
        Path(a.report).write_text(text + '\n')
    s = report['summary']
    print(f'{Path(a.subs).name} style={a.style}: {s["n_matched"]}/{s["n_cues"]} matched; '
          f'median {s["median_ms"]} ms, p90|.| {s["p90_abs_ms"]} ms, max|.| {s["max_abs_ms"]} ms')
    for name, st in report['sections'].items():
        print(f'  {name}: n={st["n_matched"]}/{st["n_cues"]} median {st["median_ms"]} ms, '
              f'p90|.| {st["p90_abs_ms"]} ms')
    print(f'  unmatched cues: {len(report["unmatched"])}, '
          f'uncovered speech: {len(report["uncovered_speech"])}')
    if a.gate:
        problems = gate_problems(rows)
        for p in problems:
            print(f'  {p}')
        print(f'speech check {"FAILED" if problems else "OK"}: {a.subs}')
        return 1 if problems else 0
    return 0


if __name__ == '__main__':
    sys.exit(main())
