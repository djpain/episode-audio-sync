# Handoff notes for an AI continuing this workflow

Read `README.md` first: it is the reference for the pipeline, the manifest and
every script's options. This file adds what another model needs to pick up an
episode without re-deriving decisions, environments and known traps.
Real episode paths, file names and track titles stay in the gitignored `local/`
folder (`local/epNNN.tsv`, `local/epNNN_subs_*.json`); this tracked file uses
neutral labels (`src1`, `src2`, `sub1`, `sub2`).

## Environments

- Pipeline (`sync-episodes.sh`): system `python3` for the helper scripts; it
  needs no extra packages.
- `~/src/AutoSync/AutoSync/.venv/bin/python`: has `numpy` / `scipy` — use it
  for `verify_sync.py`, `refine_plan.py` and any cross-correlation / onset
  analysis. This is also `$AUTOSYNC_PY` (the default in the script).
- `~/.local/bin/autosync`: AutoSync wrapper (`$AUTOSYNC_BIN`).
- `.venv-whisper/bin/python`: `faster-whisper` + CUDA libs, used by
  `fit_subs.py` and `verify_subs.py`. Call Whisper through `./verify_subs.sh`
  (it exports `LD_LIBRARY_PATH` for cublas/cudnn); for ad-hoc runs export:
  `LD_LIBRARY_PATH=$PWD/.venv-whisper/lib/python3.12/site-packages/nvidia/cublas/lib:$PWD/.venv-whisper/lib/python3.12/site-packages/nvidia/cudnn/lib:$LD_LIBRARY_PATH`
- `verify_subs.sh` is report-only QA; it is not a pipeline gate.
- `visual_check.py OUT.mkv OUTDIR [--subs 0,1] [--clips]` makes contact sheets,
  waveform strips and review clips (needs Pillow).

## Manifest and stages

16 tab-separated columns:
`ep  target  src1  src2  out  subs  subs_ref  sync_args  chapters_from  subs2  subs2_title  audio_order  audio_titles  cover_from  font_dirs  subs_title`
(`local/ep003.tsv` is the current worked example.)

Stages, in order, each marked by `work/epNNN/.<stage>.done`:
`probe -> extract -> sync -> refine -> verify -> subs -> chapters -> mux`.
`sync-episodes.sh --manifest local/epNNN.tsv --work work --only N [--stop-after STAGE]`.
`--force` deletes markers and generated audio/plans — avoid unless redoing
audio from scratch.

To redo only subtitles + mux after a subtitle edit:
1. Regenerate the synced `.ass` (see Subtitle method).
2. `rm -f work/epNNN/.subs.done work/epNNN/.mux.done work/epNNN/needs_review`.
3. `./sync-episodes.sh --manifest local/epNNN.tsv --work work --only N`.
   Do not delete `.sync.done`/`.refine.done`/`.verify.done`: re-syncing src2
   would hit the backward-join block again.
4. The mux stage refuses to overwrite an existing `out` file. Move the old
   file aside first (keep it as `<out>.prev` until the user confirms), then mux.

## Per-episode procedure (what was agreed with the user)

1. Inspect the inputs (`probe` dry-run / `discover.py`) and report the plan to
   the user; wait for an explicit "go" before processing.
2. Run to `--stop-after verify`; fix any verify failure before continuing.
3. Subtitles: run `fit_subs.py` (Whisper venv) against the synced FLAC, review
   the draft overrides, retime with `retime_subs.py --overrides`, check with
   `verify_subs.sh` and `visual_check.py`, then mux.
4. Verify the final MKV against the previous one: `-f streamhash` for video
   and audio, chapters, stream order/titles, subtitle cue counts and content.
   Report the numbers and the assumptions to the user.
5. Keep backups (e.g. `<out>.prev`) until the user says it looks good, then
   delete them (the user says "delete the backup" explicitly).

User preferences (seen so far, applies to every episode):
- Audio order: `src1`, `target`, `src2` — see `audio_order`; titles state the
  source and format (e.g. FLAC 2ch "(from DTS-HD MA ...)", FLAC 5.1 "(from
  TrueHD)", original captures named as analog/digital LD capture).
- Subtitle track titles are set in the manifest (`subs_title`, `subs2_title`);
  copy the existing episode's titles rather than inventing new ones.
- Default subtitle stream is the first one; it has the default disposition.
- Before starting processing, report checks; timing feedback comes as "early",
  "half a second off", "off a bit during the song". Fix by measurement, not by
  hand-editing the ASS.

## Subtitle method and limits

- The plan for retiming is a JSON file from `fit_subs.py`: it fits the original
  subtitle cue starts to Silero VAD speech onsets in the target audio
  (`onset = A + K * source_start`), with per-chapter and rolling-window extra
  pieces. A global shift is often applied to match the accepted Whisper
  baseline (cue start minus onset median ~0.17-0.19 s in accepted episodes);
  the script records that shift in the plan JSON's `note` field.
- Signs, title cards and captions are picture-timed: they are not fitted.
  Check them visually or with a pixel scan (`visual_check.py`).
- `retime_subs.py` maps cue times through the plan, then applies
  `--overrides FILE.json`. Overrides entries look like:
  `{"style": "def2", "text": "Planet Fezzan", "old_start": 22.07, "start": 18.58, "end": 22.47}`.
  Each entry must match exactly one cue. `old_start` is the post-plan time.
  Never hand-edit the synced `.ass` for timing; use overrides.
- `--video-file NAME` rewrites the ASS `Audio File:` / `Video File:` header
  lines (any non-events section) to `NAME` while preserving BOM/CRLF. The
  pipeline's `subs2` check requires the `Video File:` basename to equal the
  target file name, so pass the target basename when regenerating a synced
  file that will be used as `subs2` or referenced as target-timed (`subs_ref
  target`). Without this flag, re-running `retime_subs.py` reverts the header
  and the next run stops with `NEEDS_REVIEW`.
- Whisper word timestamps for singing are unreliable (±hundreds of ms, and it
  can drop or merge lines). Treat Whisper as QA only, and compare to a known
  accepted episode rather than to absolute times.
- Songs / ending credits: when an episode's song has the same audio as another
  episode whose timing the user accepted, measure the audio lag between the
  two (cross-correlation via `verify_sync.py` / custom scripts) and map the
  accepted episode's lyric cue times through that lag. Use
  `local/make_ed_overrides.py` as the pattern (ep003 variables: ep2 reference
  files, audio lag fit, pairing by matching lyric text/order). Keep long gaps
  for non-lyric cues (credits, signs) — do not shift them with the lyrics.
- `verify_sync.py` measures lags in windows; `lag_at` in it can be used
  directly for ad-hoc cross-correlation.

## Known pitfalls

- `src2` plans can block on backward source joins: refine produces split
  plans; render them with `autosync --render-plan .../fix_<label>/plan.json
  --reference-fallback` (or put `--reference-fallback` in `sync_args`, which
  ep002/ep003 do). AutoSync prints "ERROR: Output already exists. Use a new
  output folder." — delete the old `synced.flac` before re-rendering.
- After a refine/verify-step, the passing plan is `fix_<label>/plan.json`;
  `out_<label>/plan.json` can be the older single-refine version. Do not
  overwrite the passing plan casually.
- `verify_sync.py` thresholds: median |lag| <= 5 ms, p95 <= 20 ms, max <= 60 ms
  (and >= 50% reliable windows, >= 30 windows). Do not lower them.
- `subs2` Video File header mismatch => `NEEDS_REVIEW` before mux; fix the
  header (`--video-file`) or the name is wrong.
- Source audio may have inverted polarity; that is fine.
- Shell tool note: `&` backgrounding was refused by the terminal tool in this
  workflow; use the tool's background option or separate calls.
- Vision models can misidentify frames (one described a space frame as an
  unrelated anime); trust pixel/time measurements over the caption.

## Current state (episodes 1-3)

- ep001, ep002 delivered; ep002 also had subtitle fixes (NEP retiming) and a
  piecewise plan + overrides in `local/`.
- ep003 delivered: `out` file name in `local/ep003.tsv`; 4 audio tracks in
  order src1/target/src2, 2 subtitle tracks (first default), 9 fonts, cover.
  On 2026-12-22 the ending-song lyric cues were retimed by per-cue overrides in
  `local/ep003_subs_*_overrides.json` (aligned to the accepted ep002 song
  timings via measured audio lag). On 2026-12-22 the two subtitle source files
  for ep003 were found mislabeled (swapped relative to their content) and were
  renamed, along with their `.synced.ass` files and the matching
  `local/ep003_subs_*` plans/overrides, then remuxed; the muxed streams now
  match their titles: stream 5 "English From Central Anime" has the
  "People are hoarding..." lyric wording + the translation-credit block, stream
  6 "English From MTBB" has "In their hearts...". Ep002 labels were already
  correct (ep001's Central Anime subtitle stream is the label ground truth:
  "People are hoarding..." + "Translation: Sue Shambaugh / Time Editing:
  Central Anime(Kansas)").
- `local/make_ed_overrides.py` is the song-override generator used for ep003.
- `local/`, `work/` and `.venv-whisper/` are gitignored: another AI must look
  at the files on disk, not the repository, for real names and paths.
- Open question: the ep003 opening sign cue starts ~0.2 s early (not changed).
