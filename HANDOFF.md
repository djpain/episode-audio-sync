# Handoff notes for an AI continuing this workflow

Read `README.md` first: it is the reference for the pipeline, the manifest and
every script's options. This file adds what another model needs to pick up an
episode without re-deriving decisions, environments and known traps.
Real episode paths, file names and track titles stay in the gitignored `local/`
folder (`local/epNNN.tsv`, `local/epNNN_subs_*.json`); this tracked file uses
neutral labels (`src1`, `src2`, `sub1`, `sub2`).

## Environments

- Pipeline (`sync-episodes.sh`): system `python3` for the helper scripts; it
  needs no extra packages. `bit_depth.py` needs numpy, so the script runs it
  with `$PY` (the AutoSync Python) right after extract.
- `~/src/AutoSync/AutoSync/.venv/bin/python`: has `numpy` / `scipy` — use it
  for `verify_sync.py`, `refine_plan.py` and any cross-correlation / onset
  analysis. This is also `$AUTOSYNC_PY` (the default in the script).
- `~/.local/bin/autosync`: AutoSync wrapper (`$AUTOSYNC_BIN`).
- `.venv-whisper/bin/python`: `faster-whisper` + CUDA libs, used by
  `fit_subs.py` and `verify_subs.py`. Call Whisper through `./verify_subs.sh`
  (it exports `LD_LIBRARY_PATH` for cublas/cudnn); for ad-hoc runs export:
  `LD_LIBRARY_PATH=$PWD/.venv-whisper/lib/python3.12/site-packages/nvidia/cublas/lib:$PWD/.venv-whisper/lib/python3.12/site-packages/nvidia/cudnn/lib:$LD_LIBRARY_PATH`
- `verify_subs.sh` is report-only QA; it is not a pipeline gate. Its transcript
  cache (`work/epNNN/whisper.json`) is reused by `fit_subs.py --whisper-cache`.
- `song_overrides.py` needs numpy/scipy: run it with the AutoSync python.
- `visual_check.py OUT.mkv OUTDIR [--subs 0,1] [--clips]` makes contact sheets,
  waveform strips and review clips (needs Pillow).

## Manifest and stages

20 tab-separated columns:
`ep  target  src1  src2  out  subs  subs_ref  sync_args  chapters_from  subs2  subs2_title  audio_order  audio_titles  cover_from  font_dirs  subs_title  subs_plan  subs_overrides  subs2_overrides  subs_lift`
(`local/ep003.tsv` is the current worked example.) The last three columns are
optional: `subs_plan` retimes `subs` and `subs2` from raw source ASS files
through that plan; `subs_overrides` and `subs2_overrides` are colon lists of
override JSON files. Like `subs_title`, these columns are optional and 16- or
9-column manifests still work. When set, a newer source/plan/override file
than `.subs.done` redoes subs and mux automatically (markers are removed).

Stages, in order, each marked by `work/epNNN/.<stage>.done`:
`probe -> extract -> sync -> refine -> verify -> subs -> chapters -> mux`.
`sync-episodes.sh --manifest local/epNNN.tsv --work work --only N [--stop-after STAGE]`.
`--force` deletes markers and generated audio/plans — avoid unless redoing
audio from scratch.

The `extract` stage also writes `work/epNNN/bit_depth.tsv` (`label<TAB>16|24`):
lossy original sources (AAC, AC3, MP3, Opus, Vorbis, plain DTS) are marked 16,
and lossless ones by a full-stream low-byte scan of the extract and the target
audio. Labels marked 16 get `--bit-depth 16` on both their AutoSync calls
(`sync` and the `refine` render-plan), so their `fix_<label>/synced.flac` is
16-bit FLAC with triangular dither; other labels, a 24-bit target, and missing
entries stay 24-bit. This needs the AutoSync fork (`djpain/AutoSync`, branch
`feat/bit-depth`, commit `f111e66`).
To re-render an existing episode at 16-bit without re-running refine: run
`bit_depth.py` on its work dir, move each 16-bit label's old `synced.flac`
aside, render it from the existing plan
(`autosync --render-plan work/epNNN/fix_<label>/plan.json <sync_args> --bit-depth 16`),
then `rm -f work/epNNN/.verify.done work/epNNN/.mux.done`, move the old output
MKV aside and rerun (verify + mux). Do not delete `fix_*` and re-run refine:
`refine_plan.py` can replace a hand-corrected plan with one rebuilt from `out_*`.
Subtitle and chapter stages stay valid.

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
3. Subtitles, in order:
   a. Whisper pre-pass: have `work/epNNN/whisper.json` (run `verify_subs.sh`
      once, or let `fit_subs.py --whisper-cache` transcribe it).
   b. `fit_subs.py --whisper-cache work/epNNN/whisper.json` (Whisper venv):
      Whisper coarse fit -> Silero VAD fit -> automatic baseline shift to
      `--baseline-ms 190`. Review the draft overrides.
   c. Song / lyric cues: `song_overrides.py` against an accepted reference
      episode (AutoSync python; never Whisper for singing).
   d. Retime with `retime_subs.py --overrides` (repeatable), check with
      `verify_subs.sh` and `visual_check.py`, then mux.
4. Verify the final MKV against the previous one: `-f streamhash` for video
   and audio, chapters, stream order/titles, subtitle cue counts and content.
   Report the numbers and the assumptions to the user.
5. Keep backups (e.g. `<out>.prev`) until the user says it looks good, then
   delete them (the user says "delete the backup" explicitly).

User preferences (seen so far, applies to every episode):
- Audio order: `src1`, `target`, `src2` — see `audio_order`; titles state the
  source and format (e.g. FLAC 2ch "(from DTS-HD MA ...)", FLAC 5.1 "(from
  TrueHD)", original captures named as analog/digital capture).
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
  pieces. With `--whisper-cache PATH` it first reads the cached Whisper
  transcript (`verify_subs.py` cache; reused, transcribed only if stale) for a
  coarse fit, keeps Silero VAD as the precision source, then automatically
  shifts the whole plan so the median (cue start - Whisper onset) equals
  `--baseline-ms` (190 ms, the accepted ep1/ep2 baseline). The pre-pass and
  shift are recorded in the plan JSON's `note` field. Whisper timestamps are
  never used for song lyrics.
- Signs, title cards and captions are picture-timed: they are not fitted.
  Check them visually or with a pixel scan (`visual_check.py`).
- `retime_subs.py` maps cue times through the plan, then applies
  `--overrides FILE.json`. Overrides entries look like:
  `{"style": "def2", "text": "Planet Example", "old_start": 22.07, "start": 18.58, "end": 22.47}`.
  Each entry must match exactly one cue. `old_start` is the post-plan time.
  Never hand-edit the synced `.ass` for timing; use overrides.
- After the plan and all `--overrides`, `retime_subs.py` lifts `def2` dialogue
  to the top when it overlaps **any** non-dialogue cue drawn in the lower half
  of the frame (`\pos`/`\move` y >= half of PlayResY, inline `\an1-3` /
  legacy `\a1-3`, or a bottom-aligned style). Any positive overlap counts;
  touching endpoints do not. Unpositioned dialogue gets `{\an8}` prepended.
  Positioned dialogue in the lower half has its position tags stripped, its
  margins zeroed and `{\an8}` added; upper-half positioned dialogue is left
  alone. Trigger cues themselves are never changed. The log flags
  `repositioned (...)` and `also overlaps top text: ...`. Full rules:
  `docs/SUBTITLE_RULES.md`.
- `--video-file NAME` rewrites the ASS `Audio File:` / `Video File:` header
  lines (any non-events section) to `NAME` while preserving BOM/CRLF. The
  pipeline's `subs2` check requires the `Video File:` basename to equal the
  target file name, so pass the target basename when regenerating a synced
  file that will be used as `subs2` or referenced as target-timed (`subs_ref
  target`). Without this flag, re-running `retime_subs.py` reverts the header
  and the next run stops with `NEEDS_REVIEW`.
- Whisper word timestamps for singing are unreliable (±hundreds of ms, it can
  drop or merge lines, and it hallucinates over music). Never fit song lyrics
  from Whisper.
- Songs / lyrics: when the song audio is shared with another episode whose
  subtitle timing the user accepted, use `song_overrides.py` (AutoSync python;
  needs numpy/scipy). It samples `verify_sync.lag_at` across the reference
  lyric span, fits `lag(t) = slope * t + intercept`, maps the reference cue
  times onto this timeline and writes a `retime_subs.py --overrides` JSON.
  Cues pair by content: same count + same text prefix, so pass the reference
  subtitle file with the SAME translation (after the ep003 label swap: ep2
  `subtitles.ass` = sub2 content, `subtitles2.ass` = sub1 content). Keep
  credits/signs out of the lyric shift: they follow the picture.
  `local/make_ed_overrides.py` is the ep003-specific original of this script.
  If the episode's ED is at a different timeline offset than the reference
  episode, pass a larger `--max-shift` so `lag_at` can find it (ep5 ED is
  ~90 s later than ep2 and needed `--max-shift 120`).
  A song with no accepted reference still needs a manual/visual check.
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
  match their titles: stream 5 "English sub2" has the
  "first lyric (sub2)..." lyric wording + the translation-credit block, stream
  6 "English sub1" has "first lyric (sub1)...". Ep002 labels were already
  correct (ep001's sub2 subtitle stream is the label ground truth:
  "first lyric (sub2)..." + "Translation: A. Person / Time Editing:
  sub2 group").
- `song_overrides.py` is the tracked, generalised version of
  `local/make_ed_overrides.py` (the ep003-specific script used for the fixes).
- `local/`, `work/` and `.venv-whisper/` are gitignored: another AI must look
  at the files on disk, not the repository, for real names and paths.
- **Subtitle placement policy (2026-12-25, reviewer feedback; from ep1,
  applies to all episodes)**: covering the hardcoded text is wanted, so the
  dialogue lift is OFF for every episode — `subs_lift=0` (20th manifest
  column) -> `retime_subs.py --no-lift`, which calls
  `raise_dialogue_layer` (every `def2` cue overlapping lower-half
  non-dialogue text gets Layer = max(other Layers)+1; only the Layer field
  changes). Sign cards keep their source `pos` (no `mactitle` `pos`
  overrides); `coll>0` burn-in hits are expected, `clipped=yes` must still be
  0. Dialogue-overlap is checked with `sign_collisions.py
  --dialogue-overlap`; a dialogue cue still unreadable inside a card gets a
  per-cue `def2` `pos` override (ep1: sub1 420.11 -> [720,760]). A hand-built
  `def2` pos override may cross burned-in captions.
- ep1 (2026-12-25, OPT 3 + Layer raise + sub1 7:00 pos): after reviewer
  feedback the group wants hardcoded title text covered, so ep1 runs with
  the lift OFF (`subs_lift=0` in `local/ep001.tsv` ->
  `retime_subs.py --no-lift`) and the six sign `pos` overrides removed:
  yellow dialogue stays at source placement, white title cards sit back
  over the burned captions. With `--no-lift`, `raise_dialogue_layer` puts
  every overlapping dialogue cue one Layer above the bottom text (27 sub1 /
  26 sub2). One `def2` pos override lives in
  `local/ep001_signs_sub1_overrides.draft.json` (420.11 -> `pos [720,760]`,
  clears the Sample Name card; the block still crosses the burned-in
  caption, accepted). Timing overrides and the Sample Name `nowrap` kept.
  Remuxed 2026-12-25 and verified (extracted t5 == work ASS `ffcfdc92…`,
  t6 unchanged `6b9607a8…`, streamhash identical to `.prev3`). Backups:
  `.prev`, `.prev2`, `.prev3`, `.synced.old01/02/03.ass`, override
  `*.bak-pos` / `.bak-0700`, tsv `.bak19`.
  Reviews: `DATA/dialogue_overlap_review/ep1/`,
  `DATA/style_preview/ep1/`.
  ep5 (2026-12-25) is on the new lift rule + jitter-gap clip fix (18
  tight-but-clear hits, 0 clipped); approved by the user. ep2–4 (2026-12-25)
  are on the new lift rule, the declared-cut fix and the per-track burn-in
  audit: ep2 gained `pos [720,1072]` for Sample City and the sub2 `nowrap`
  on Sample Name; ep3/ep4 needed no override change. All three verified
  (t5/t6 cue-equal, streamhash identical to `.prev3`, 11 attachments, 1
  chapter, t5 sub1 (Revised) default).
  `retime_subs.Mapper` now honours plan-declared source cuts
  (`source_cuts`, or a `review` entry with `splice` + "skip" reason) at any
  gap size (commit `61525aa`); `retime_subs.py --no-lift` / manifest
  `subs_lift=0` per-episode lift switch (commit `c030198`, 137 tests).
  ep1/ep5 old backups + review dirs were removed 2026-12-25 at the user's
  request. Per-episode state: `DATA/PROJECT_RULES.md`.
- **Visual-merge rule (2026-12-26, standing)**: a merge = dialogue ink
  touching another *subtitle cue's* ink (the `mactitle`/`smallfont` lines or
  any other ASS cue), as measured by `sign_collisions.py --dialogue-overlap`
  (`overlap > 0`); text burned into the video is part of the plain frame and
  is ignored (covering it is intended, reviewer request). A merged cue is moved just
  above the other cue with a per-cue `def2` `pos` override (lowest y with 0
  overlap), rebuilt and reported for testing - no per-cue confirmation needed
  for this fix (sign timing / nowrap still need it). Vision review must
  ignore anything present in the plain panel. Applied to EVERY `overlap > 0` row of both tracks in
  all five episodes: ep1 sub1 12 / sub2 17, ep2 sub1 9 / sub2 12, ep3 sub1 5 / sub2 8,
  ep4 sub1 7 / sub2 8 (incl. sub2 105.51 `[720,820]` and the 3:36.9 cue pair
  `[713,959]`/`[720,971]`), ep5 sub1 12 / sub2 14. All five remuxed 2026-12-26
  02:19-02:24 on opt 3 + Layer raise; re-scan of the fixed ASS shows 0 mask
  intersections on every track; t5/t6 byte-equal to work ASS, video+audio
  streamhash equal to the previous builds. Backups: `.prev4`/`.prev` (ep1-4 /
  ep5 MKVs), `.synced.old04` (ep1) / `.old03` (ep2-4) / `.old02` (ep5),
  override JSONs `.bak-merge`. Ep2 and ep5 were approved on the old lift-rule
  builds before this change (those are the backups now). Tables of fixed
  cues: `DATA/PROJECT_RULES.md` ("Visual-merge fixes
  2026-12-26"). The `dialogue_overlap_review/epN/after_fix/` renders
  show yellow dialogue over burned-in titles; that is intended.
- **Opt 3 rollout 2026-12-25 (docs recorded)**: ep1 shipped with opt 3 + Layer
  raise + sub1 7:00.11 `pos [720,760]` (verified from the muxed t5 `ffcfdc92…`,
  which contains `{\pos(720,760)}{\a6}We've received reports`). ep2–5
  manifests are already `subs_lift=0` and ep2's `mactitle` `pos` was removed
  (`.bak-pos`), but the shipped ep2–5 MKVs are still the lift-rule builds;
  opt-3 dry runs live in `/tmp/ep{2,3,4,5}dry2` and the dialogue-overlap crops
  in `DATA/dialogue_overlap_review/ep{2,3,4,5}/`. Pending:
  vision triage of remaining crops, ep4 sub2 105.51 `def2` `pos [720,820]`
  (reverted, unconfirmed), ep1 sub1 7:24.91 still merged with the name card.
  Per-episode settings: `DATA/PROJECT_RULES.md`
  ("Per-episode settings (recorded 2026-12-25)").

- **Centring rule (2026-12-26, commit `0098771`)**: `retime_subs.centre_cue_x`
  runs on every ASS output after overrides and before the lift/layer step.
  For centre-anchored cues (numpad 2/5/8; legacy `\a2`/`\a6`/`\a10`) in the
  `def2` dialogue and `mactitle` sign-card styles it rewrites `\pos` x (and
  both `\move` x values) to PlayResX/2; y stays. `\clip`/`\iclip`/`\org`
  cues are skipped; karaoke/credit styles untouched. Source ASS and some pos
  overrides carried x 675-754 (dialogue) and 371-1046 (cards) on a 1440
  script. All five episodes rebuilt; 7 override x values set to 720 (ep1 x2,
  ep2 x2, ep3 x1, ep4 x2). Two dialogue-overlap merges caused by centring
  were fixed with `def2` pos lifts: ep3 sub2 8.69 (a dialogue line) y 830.25 -> 827 and ep4 sub2 169.06 (a dialogue line) y
  843.75 -> 840. Checks after rebuild: 20 pixel-centring TSVs (def2/`mactitle`
  both tracks; max|off| 7.0 / 6.0 px = glyph-bbox bias), 10 dialogue-overlap
  logs 0 mask intersections, VLM pass on 532 cue-frames overlapping
  `signs_detect` windows (Q6_K): centred YES 507 / NO 25, all 25 within
  6.5 px on the pixel check. Evidence: `DATA/centering_review/`
  (vlm frames deleted). Helper scripts (untracked, `local/`):
  `centre_pixel_check.py`, `burnin_centre_vlm.py`.
- **ep4 Sample Name card end (2026-12-27, user-approved)**: `mactitle`
  "Sample Name von Müster" `end` 331.6 -> 331.10 in both ep4
  override JSONs (burned-in name disappears with the shot cut at ~331.12);
  ep4 rebuilt (`.prev8`) then verified cue-equal. All `.prev*` / `.opt3cand`
  backups for ep1-5 were deleted 2026-12-27 at the user's request; ep1-5 are
  final. Every earlier `.prev*` backup name in this file is historical.
- **Episode 6**: not started. No `ep6/` folder, no `local/ep006*` manifest or
  overrides on disk as of 2026-12-27; inputs must be staged first.

- **No cover image in outputs (2026-12-27, user)**: the `cover.jpg` attachment was
  removed from all five episode MKVs and must not be copied again.
  `cover_from` is left empty in every `local/ep00N.tsv` (mux attaches a cover
  only when `cover_from` is set; an empty column is safe — the manifest is
  parsed by Python, so empty fields do not shift the later columns). `work/ep00N/cover.jpg`
  deleted. ep1-5 rebuilt from `.mux.done` only (subs untouched): every output
  now has 10 font attachments and no image attachment; video, audio and both
  subtitle tracks byte-equal to the previous build; 1 chapter; tracks and
  default flags unchanged. The `.prev9` backups were deleted 2026-12-27 at the
  user's request (no `.prev*` backups remain). `episodes.tsv.example` and
  README now show `cover_from` empty as the default; the two movie
  outputs never had a cover. Future episodes: leave `cover_from` empty.

- **Title-card sync rule (2026-12-27, user)**: any subtitle cue translating a
  burned-in title card (`seriestitle`, episode title, next-episode title) must
  be timed to the card on both tracks — frame-level scan + vision (rule 5
  method; midpoint last-absent/first-visible for start, last-visible/
  first-absent for end), applied as a `start`/`end` override in both
  override JSONs, then regenerate from raw + overrides. Never hand-edit the
  synced ASS. Check every new episode's opening for a title card. Full text:
  `PROJECT_RULES.md` rule 11 and `docs/SUBTITLE_RULES.md` "Title-card sync
  rule".
  Applied to ep1 and ep5 `seriestitle` ("Sample Series Title"):
  ep1 `13.85–18.51 -> 11.44–18.59` (image boundaries 11.411/11.428 and
  18.585/18.602; 11.44 is the first clearly-changed frame, one frame after
  the 11.42 midpoint) and ep5 `14.19–18.86 -> 11.32–18.53` (boundaries
  11.311/11.328 and 18.518/18.535). ep2–4 have no `seriestitle` dialogue cue
  in the final ASS and no title card at the opening. The ep5 rebuild also
  applied the pending centring pass (karaoke/smallfont/credits x -> 720,
  17 sub1 / 19 sub2 non-title lines) because its work ASS predated commit
  `0098771`; ep2 work ASS is still pre-centring (34-line diff if
  regenerated) — flagged, not touched. Backups now on disk:
  `ep1/...multi.mkv.prev`, `ep5/...multi.mkv.prev`, and the four override
  JSONs `.bak-titlecard`. Verified: extracted t5/t6 byte-equal to work ASS,
  only subtitle streams differ old vs new, video/audio/attachments/chapters
  and metadata hashes identical, no other cue overlaps the widened title
  window.
