# Handoff notes for an AI continuing this workflow

Read `README.md` first. It is the reference for the pipeline, the manifest and
the options of every script. `docs/TESTS.md` describes the checks and the tests. This file adds the decisions, the environments
and the known traps that another model needs to continue an episode without
new analysis.

Real episode paths, file names and track titles stay in the gitignored `local/`
folder (`local/epNNN.tsv`, `local/epNNN_subs_*.json`). This tracked file uses
neutral labels (`src1`, `src2`, `sub1`, `sub2`). `DATA/` is the private data
folder and `PROJECT_RULES.md` is its rules file. `seriestitle` stands for the
series-title style of the source ASS. Do not write show, episode, character,
release-group or source file names, or local paths, in a tracked file or a
commit message.

## Environments

- The project has one Python environment, `.venv`, which `uv sync` makes. It
  has `numpy`, `scipy` and `pillow`. Use `uv run python SCRIPT` for
  `bit_depth.py`, `refine_plan.py`, `verify_sync.py`, `song_overrides.py`,
  `sign_collisions.py`, `contact_sheet.py`, `visual_check.py` and the tests.
  `sync-episodes.sh` uses `$ROOT/.venv/bin/python` as `$PY`. `AUTOSYNC_PY`
  overrides `$PY`.
- `./bin/autosync` runs the AutoSync engine from the `vendor/autosync`
  submodule with `$ROOT/.venv/bin/python`. It is the default
  `$AUTOSYNC_BIN`. `AUTOSYNC_DIR` selects another AutoSync checkout.
  `AUTOSYNC_BIN` overrides the wrapper path.
- `uv sync --extra whisper` adds `faster-whisper` and the NVIDIA CUDA
  libraries. `fit_subs.py` and `verify_subs.py` use this extra.
- `./bin/python-whisper SCRIPT [ARGS]` runs a script in `.venv` and sets
  `LD_LIBRARY_PATH` from `.venv`'s `nvidia/*/lib` folders. `./verify_subs.sh`
  calls it. For an ad-hoc Whisper run, use `./bin/python-whisper`.
- `verify_subs.sh` is report-only QA; `sync-episodes.sh` runs `verify_subs.py
  --gate` before the mux and stops a mistimed track. The transcript
  cache is at `work/epNNN/whisper.json`. `fit_subs.py --whisper-cache` reuses
  that cache. `sync-episodes.sh` passes `WHISPER_LANGUAGE` (default `ja`),
  `WHISPER_DEVICE` (default `cuda`) and `WHISPER_COMPUTE` (default `float16`)
  to the gate; `verify_subs.py` also takes `--language`.
- `visual_check.py OUT.mkv OUTDIR [--subs 0,1] [--clips]` makes contact sheets,
  waveform strips and review clips (it needs Pillow, which is in `.venv`).
- The old environments are removed: `.venv-whisper/`, the
  `~/src/AutoSync/AutoSync/.venv` venv and `~/.local/bin/autosync`.
  `PROJECT_RULES.md` (outside the repo, at `DATA/`) uses the
  same project commands.

## Manifest and stages

22 tab-separated columns:
`ep  target  src1  src2  out  subs  subs_ref  sync_args  chapters_from  subs2  subs2_title  audio_order  audio_titles  cover_from  font_dirs  subs_title  subs_plan  subs_overrides  subs2_overrides  subs_lift  dialogue_styles  caption_styles`
(`local/ep003.tsv` is the current worked example.) The last three columns are
optional. `subs_plan` retimes `subs` and `subs2` from raw source ASS files
through that plan. `subs_overrides` and `subs2_overrides` are colon lists of
override JSON files. Like `subs_title`, these columns are optional, and 16- or
9-column manifests still work.

When a source, plan or override file is newer than `.subs.done`, the pipeline
redoes subs and mux automatically and removes the markers.

Each stage writes the marker `work/epNNN/.<stage>.done`. The stages run in this
order:
`probe -> extract -> sync -> refine -> verify -> subs -> chapters -> mux`.
`sync-episodes.sh --manifest local/epNNN.tsv --work work --only N [--stop-after STAGE]`.
Unless you redo the audio from scratch, do not use `--force`. It deletes markers
and generated audio and plans.

The `extract` stage also writes `work/epNNN/bit_depth.tsv` (`label<TAB>16|24`).
The stage marks lossy original sources (AAC, AC3, MP3, Opus, Vorbis, plain DTS)
as 16. It marks lossless sources by a full-stream low-byte scan of the extract
and the target audio.

Labels marked 16 get `--bit-depth 16` on both of their AutoSync calls (`sync`
and the `refine` render-plan). Their `fix_<label>/synced.flac` is then 16-bit
FLAC with triangular dither. Other labels, a 24-bit target and missing entries
stay 24-bit. This needs the AutoSync fork (`djpain/AutoSync`, branch
`feat/bit-depth`, commit `f111e66`).

To re-render an existing episode at 16-bit without a new refine, run
`bit_depth.py` on its work dir. Move the old `synced.flac` of each 16-bit label
aside. Render it from the existing plan
(`autosync --render-plan work/epNNN/fix_<label>/plan.json <sync_args> --bit-depth 16`).
Then run `rm -f work/epNNN/.verify.done work/epNNN/.mux.done`. Move the old
output MKV aside. Rerun verify and mux.

Do not delete `fix_*`. `refine_plan.py` can replace a hand-corrected plan with
one rebuilt from `out_*`. The subtitle and chapter stages stay valid.

To redo only subtitles + mux after a subtitle edit:
1. Regenerate the synced `.ass` (see Subtitle method).
2. `rm -f work/epNNN/.subs.done work/epNNN/.mux.done work/epNNN/needs_review`.
3. `./sync-episodes.sh --manifest local/epNNN.tsv --work work --only N`.
   Do not delete `.sync.done`/`.refine.done`/`.verify.done`. If you sync src2
   again, the backward-join block stops it.
4. The mux stage refuses to overwrite an existing `out` file. Move the old file
   aside first (keep it as `<out>.prev` until the user confirms the result).
   Then mux.

## Per-episode procedure (what was agreed with the user)

1. Inspect the inputs (`probe` dry-run / `discover.py`). Report the plan to the
   user. Wait for an explicit "go" before you start processing.
2. Run to `--stop-after verify`. Fix each verify failure before you continue.
3. Subtitles, in order:
   a. Whisper pre-pass: make sure that `work/epNNN/whisper.json` exists. Run
      `verify_subs.sh` once, or let `fit_subs.py --whisper-cache` transcribe it.
   b. `fit_subs.py --whisper-cache work/epNNN/whisper.json` (Whisper venv). The
      script does the Whisper coarse fit, then the Silero VAD fit, then an
      automatic baseline shift to `--baseline-ms 190`. Review the draft
      overrides.
   c. Song / lyric cues: `song_overrides.py` against an accepted reference
      episode (AutoSync python). Never use Whisper for singing.
   d. Retime with `retime_subs.py --overrides` (repeatable). Make sure that the
      result passes `verify_subs.sh` and `visual_check.py`. Then mux.
4. Make sure that the final MKV matches the previous one. The comparison covers
   `-f streamhash` for video and audio, chapters, stream order and titles,
   subtitle cue counts and content. Report the numbers and the assumptions to
   the user.
5. Keep backups (for example `<out>.prev`) until the user says that the result
   looks good. Delete them only when the user explicitly says "delete the
   backup".

User preferences (seen so far, applies to every episode):
- Audio order: `src1`, `target`, `src2` (see `audio_order`). Titles state the
  source and the format (for example FLAC 2ch "(from DTS-HD MA ...)", FLAC 5.1
  "(from TrueHD)"). The titles name original captures as analog or digital
  capture.
- The manifest sets the subtitle track titles (`subs_title`, `subs2_title`).
  Copy the titles of the existing episode. Do not invent new titles.
- The default subtitle stream is the first stream. It has the default
  disposition.
- Before you start processing, report the checks. Timing feedback comes as
  "early", "half a second off" or "off a bit during the song". Fix the timing
  by measurement, not by a manual edit of the ASS.
- Dialogue stays at the bottom, never at the top (opt 3): `--no-lift` strips
  the raw ASS's own top alignment (`\an8`/`\an7`/`\an9`, legacy `\a5`-`\a7`)
  from dialogue cues without a `\pos` (the ep6 raw ASS carried `{\an8}` on 25
  dialogue lines, 2026-12-27). Dialogue that overlaps lower-half text is
  raised in `Layer` instead.

## Subtitle method and limits

- The plan for retiming is a JSON file from `fit_subs.py`. It fits the original
  subtitle cue starts to Silero VAD speech onsets in the target audio
  (`onset = A + K * source_start`), with per-chapter and rolling-window pieces.
  With `--whisper-cache PATH`, it reads the cached Whisper transcript
  (`verify_subs.py` cache) for a coarse fit and reuses that cache. It transcribes
  again only when the cache is stale. Silero VAD stays the precision source.

  Then it shifts the whole plan automatically, so that the median (cue start -
  Whisper onset) equals `--baseline-ms` (190 ms, the accepted ep1/ep2 baseline).
  The plan JSON `note` field records the pre-pass and the shift. The script never
  uses Whisper timestamps for song lyrics.
- Signs, title cards and captions are picture-timed, so they are not fitted.
  Make sure that they look correct with a visual check or a pixel scan
  (`visual_check.py`).
- `retime_subs.py` maps the cue times through the plan and then applies
  `--overrides FILE.json`. An overrides entry looks like:
  `{"style": "def2", "text": "Planet Example", "old_start": 22.07, "start": 18.58, "end": 22.47}`.
  Each entry must match exactly one cue. `old_start` is the post-plan time.
  Never edit the synced `.ass` by hand for timing. Use overrides.
- After the plan and all `--overrides`, `retime_subs.py` lifts `def2` dialogue to
  the top. It does this when the dialogue overlaps **any** non-dialogue cue in
  the lower half of the frame. The cue has `\pos` or `\move` y >= half of
  PlayResY, an inline `\an1-3`, a legacy `\a1-3`, or a bottom-aligned style.
  Any positive overlap counts. Touching endpoints do not count. Unpositioned
  dialogue gets `{\an8}` prepended.

  The lift removes the position tags and the margins of positioned dialogue in
  the lower half, and it adds `{\an8}`. The lift leaves upper-half positioned
  dialogue alone. Trigger cues themselves never change. The log flags
  `repositioned (...)` and `also overlaps top text: ...`. Full rules:
  `docs/SUBTITLE_RULES.md`.
- `--video-file NAME` rewrites the ASS `Audio File:` / `Video File:` header
  lines to `NAME` and keeps BOM/CRLF. The rewrite applies to any non-events
  section. The pipeline `subs2` check requires the `Video File:` basename to
  equal the target file name. For a synced file that will be a `subs2` stream
  or a target-timed reference (`subs_ref target`), pass the target basename.
  Without this flag, a new run of `retime_subs.py` reverts the header. The next
  run then stops with `NEEDS_REVIEW`.
- Whisper word timestamps for singing are unreliable (±hundreds of ms). Whisper
  can drop or merge lines, and it hallucinates over music. Never fit song lyrics
  from Whisper.
- When another episode with an accepted subtitle timing shares the song audio,
  use `song_overrides.py` for the song or lyric cues. The script needs
  numpy/scipy, so use the AutoSync python. It samples `verify_sync.lag_at` across
  the reference lyric span and fits `lag(t) = slope * t + intercept`. It maps the
  reference cue times onto this timeline and writes a
  `retime_subs.py --overrides` JSON.

  Cues pair by content: same count and same text prefix. Pass the reference
  subtitle file with the SAME translation. After the ep003 label swap, ep2
  `subtitles.ass` has sub2 content and `subtitles2.ass` has sub1 content. Keep
  credits and signs out of the lyric shift because they follow the picture.
  `local/make_ed_overrides.py` is the ep003-specific original of this script.

  If the ED of the episode has a different timeline offset, pass a larger
  `--max-shift` so that `lag_at` can find it. The ep5 ED is ~90 s later than ep2
  and needed `--max-shift 120`. A song with no accepted reference still needs a
  manual or visual check.
- `verify_sync.py` measures lags in windows. You can use `lag_at` in it directly
  for ad-hoc cross-correlation.

## Known pitfalls

- `src2` plans can block on backward source joins, because refine produces split
  plans. Render a split plan with
  `autosync --render-plan .../fix_<label>/plan.json --reference-fallback`. Or put
  `--reference-fallback` in `sync_args`, as ep002/ep003 do. AutoSync then prints
  "ERROR: Output already exists. Use a new output folder." Delete the old
  `synced.flac` before the new render.
- After a refine or verify step, the passing plan is `fix_<label>/plan.json`.
  `out_<label>/plan.json` can be the older single-refine version. Do not
  overwrite the passing plan without a reason.
- Do not lower the thresholds of `verify_sync.py` (`docs/TESTS.md`).
- A copied `subs2` with a foreign Video File header gives `NEEDS_REVIEW` before
  mux. Fix the header (`--video-file`), or the name is wrong. A `subs2`
  retimed through `subs_plan` is not checked (a raw source file keeps the
  subber's own Video File header).
- Source audio can have inverted polarity. That is fine.
- Shell tool note: the terminal tool refused `&` backgrounding in this workflow.
  Use the background option of the tool or separate calls.
- Vision models can misidentify frames (one described a space frame as an
  unrelated anime). Trust pixel and time measurements over the caption.

## Current state (2026-12-30)

- Season 1 (26 episodes) is delivered. The operator uses one command,
  `local/ep.sh`, which calls the scripts of this repo. Its rules, its audit and
  the state of each episode are private (`DATA/PROJECT_RULES.md`, `local/`).
- A gap in a synced track is silent. `bin/autosync` renders a copy of the plan in
  which each gap is a silent clip, because AutoSync copies the target audio.
- A second mix from the same source takes the timing of the first one
  (`timed_from` in its plan). `verify_sync.py` then compares the two mixes.
- `refine_plan.py` ends a track with a gap when the source runs out first.
- `retime_subs.py`: a cue goes on after a cut of up to 2 s, also when the plan
  declares the cut. A cue of which less than 0.5 s is left at the end of the
  video is dropped. A white top-aligned cue in the dialogue style is a title
  card and keeps its place.

## History

The newest entries are at the end. An entry can be replaced by a later one or by
"Current state".


- ep001 and ep002 are delivered. ep002 also had subtitle fixes (NEP retiming)
  and a piecewise plan and overrides in `local/`.
- ep003 is delivered: the `out` file name is in `local/ep003.tsv`. It has 4 audio
  tracks in order src1/target/src2, 2 subtitle tracks (the first is default),
  9 fonts and a cover. On 2026-12-22 per-cue overrides in
  `local/ep003_subs_*_overrides.json` retimed the ending-song lyric cues. The
  overrides align to the accepted ep002 song timings through a measured audio
  lag. On 2026-12-22 the two subtitle source files for ep003 had a swapped
  label, because the label did not match the content.

  The fix renamed the two files, their `.synced.ass` files and the matching
  `local/ep003_subs_*` plans and overrides. Then it remuxed the episode. The
  muxed streams now match their titles. Stream 5 "English sub2"
  has the "first lyric (sub2)..." lyric wording and the translation-credit
  block. Stream 6 "English sub1" has "first lyric (sub1)...".

  Ep002 labels were already correct. The ep001 sub2 subtitle stream is
  the label ground truth. It has "first lyric (sub2)..." and "Translation: A.
  Person / Time Editing: sub2 group".
- `song_overrides.py` is the tracked, generalised version of
  `local/make_ed_overrides.py`. The ep003-specific script did the fixes.
- `local/` and `work/` are gitignored. Another AI must look at
  the files on disk for real names and paths, not at the repository.
- **Subtitle placement policy (2026-12-25, reviewer feedback. From ep1,
  applies to all episodes)**: covering the hardcoded text is wanted, so the
  dialogue lift is OFF for every episode. The setting is `subs_lift=0` (20th
  manifest column), which gives `retime_subs.py --no-lift`. That flag calls
  `raise_dialogue_layer`, so every `def2` cue that overlaps lower-half
  non-dialogue text gets Layer = max(other Layers)+1. Only the Layer field
  changes.

  Sign cards keep their source `pos` (no `mactitle` `pos` overrides). `coll>0`
  burn-in hits are expected, and `clipped=yes` must still be 0.
  `sign_collisions.py --dialogue-overlap` looks at the dialogue overlap. A
  dialogue cue that is still unreadable inside a card gets a per-cue `def2` `pos`
  override (ep1: sub1 420.11 -> [720,760]). A hand-built `def2` pos override can
  cross burned-in captions.
- ep1 (2026-12-25, OPT 3 + Layer raise + sub1 7:00 pos): after the reviewer
  feedback the group wants the hardcoded title text covered. ep1 therefore runs
  with the lift OFF (`subs_lift=0` in `local/ep001.tsv` ->
  `retime_subs.py --no-lift`) and with the six sign `pos` overrides removed.
  Yellow dialogue stays at the source placement, and white title cards sit back
  over the burned captions. With `--no-lift`, `raise_dialogue_layer` puts every
  overlapping dialogue cue one Layer above the bottom text (27 sub1 / 26 sub2).

  One `def2` pos override lives in
  `local/ep001_signs_sub1_overrides.draft.json` (420.11 -> `pos [720,760]`),
  and it clears the Sample Name card. The block still crosses the
  burned-in caption, which is accepted. The timing overrides and the Sample Name
  `nowrap` remain.

  The remux and the verification ran on 2026-12-25. The extracted t5 equals the
  work ASS `ffcfdc92…`, and t6 is unchanged `6b9607a8…`. The streamhash is
  identical to `.prev3`. Backups: `.prev`, `.prev2`, `.prev3`,
  `.synced.old01/02/03.ass`, the override files `*.bak-pos` and `.bak-0700`, and
  the tsv `.bak19`. Reviews:
  `DATA/dialogue_overlap_review/ep1/`,
  `DATA/style_preview/ep1/`.

  ep5 (2026-12-25) uses the new lift rule and the jitter-gap clip fix (18
  tight-but-clear hits, 0 clipped), and the user approved it. ep2–4 (2026-12-25)
  use the new lift rule, the declared-cut fix and the per-track burn-in audit.
  ep2 gained `pos [720,1072]` for Sample City and the sub2 `nowrap` on Sample
  Name. ep3/ep4 needed no override change. All three verified: t5/t6
  cue-equal, streamhash identical to `.prev3`, 11 attachments, 1 chapter, t5
  sub1 (Revised) default.

  (Replaced 2026-12-30, see "Current state".)
  `retime_subs.Mapper` now honours plan-declared source cuts (`source_cuts`, or a
  `review` entry with `splice` + "skip" reason) at any gap size (commit
  `370bee5`). The per-episode lift switch is `retime_subs.py --no-lift` or the
  manifest `subs_lift=0` (commit `db96a10`, 137 tests). On 2026-12-25 the old
  backups and review dirs for ep1 and ep5 were removed at the user's request.
  Per-episode state: `DATA/PROJECT_RULES.md`.
- **Visual-merge rule (2026-12-26, standing)**: a merge is dialogue ink that
  touches the ink of another *subtitle cue*. The cue is a `mactitle`/`smallfont`
  line or any other ASS cue. `sign_collisions.py --dialogue-overlap` measures
  the merge (`overlap > 0`). Text burned into the video is part of the plain
  frame and is ignored, because covering it is intended (reviewer request).

  The fix moves a merged cue just above the other cue with a per-cue `def2`
  `pos` override (lowest y with 0 overlap). It then rebuilds and reports the
  result for testing. This fix needs no per-cue confirmation (sign timing and
  nowrap still need it). Vision review must ignore anything present in the
  plain panel.

  All five episodes received this fix on every `overlap > 0` row of both tracks.
  The counts are ep1 sub1 12 / sub2 17, ep2 sub1 9 / sub2 12 and ep3 sub1 5 / sub2 8. ep4 has
  sub1 7 / sub2 8, with sub2 105.51 `[720,820]` and the 3:36.9 cue pair
  `[713,959]`/`[720,971]`. ep5 has sub1 12 / sub2 14. All five remuxed 2026-12-26
  02:19-02:24 on opt 3 + Layer raise.

  A new scan of the fixed ASS shows 0 mask intersections on every track. t5/t6
  are byte-equal to the work ASS, and the video and audio streamhash equal the
  previous builds.

  Backups: `.prev4`/`.prev` (ep1-4 / ep5 MKVs), `.synced.old04` (ep1) / `.old03`
  (ep2-4) / `.old02` (ep5), and the override JSONs `.bak-merge`. The user
  approved ep2 and ep5 on the old lift-rule builds before this change. Those
  builds are the backups now. Tables of fixed cues:
  `DATA/PROJECT_RULES.md` ("Visual-merge fixes 2026-12-26").
  The `dialogue_overlap_review/epN/after_fix/` renders show yellow dialogue over
  burned-in titles. That is intended.
- **Opt 3 rollout 2026-12-25 (docs recorded)**: ep1 shipped with opt 3, the
  Layer raise and sub1 7:00.11 `pos [720,760]`. The muxed t5 `ffcfdc92…` confirms
  this, because it contains `{\pos(720,760)}{\a6}We've received reports`. ep2–5
  manifests are already `subs_lift=0`, and ep2 runs without its `mactitle` `pos`
  (`.bak-pos`). However, the shipped ep2–5 MKVs are still the lift-rule builds.
  The opt-3 dry runs live in `/tmp/ep{2,3,4,5}dry2`, and the dialogue-overlap
  crops live in `DATA/dialogue_overlap_review/ep{2,3,4,5}/`.

  Pending work: vision triage of the remaining crops, and ep4 sub2 105.51 `def2`
  `pos [720,820]` (reverted, unconfirmed). ep1 sub1 7:24.91 is still merged with
  the name card. Per-episode settings:
  `DATA/PROJECT_RULES.md` ("Per-episode settings (recorded
  2026-12-25)").
- **Centring rule (2026-12-26, commit `fee37e8`)**: `retime_subs.centre_cue_x`
  runs on every ASS output after the overrides and before the lift or layer
  step. It applies to centre-anchored cues (numpad 2/5/8, legacy
  `\a2`/`\a6`/`\a10`) in all styles, karaoke and end credits included. For
  these cues it rewrites the `\pos` x (and both `\move` x values) to PlayResX/2,
  and y stays. It skips `\clip`/`\iclip`/`\org` cues. Source ASS files and some pos overrides had x 675-754
  (dialogue) and 371-1046 (cards) on a 1440 script. All five episodes are
  rebuilt, and 7 override x values are set to 720 (ep1 x2, ep2 x2, ep3 x1,
  ep4 x2).

  Two dialogue-overlap merges caused by centring got a `def2` pos lift. One is
  ep3 sub2 8.69 (a dialogue line) y 830.25 -> 827. The
  other is ep4 sub2 169.06 (a dialogue line) y 843.75 -> 840.

  Results after the rebuild: 20 pixel-centring TSVs (def2/`mactitle` both tracks,
  max|off| 7.0 / 6.0 px = glyph-bbox bias). The 10 dialogue-overlap logs have 0
  mask intersections. A VLM pass covered 532 cue-frames that overlap
  `signs_detect` windows (Q6_K). The VLM pass gives centred YES 507 / NO 25, and
  all 25 are within 6.5 px on the pixel check. Evidence:
  `DATA/centering_review/` (vlm frames deleted). Helper
  scripts (untracked, `local/`): `centre_pixel_check.py`,
  `burnin_centre_vlm.py`.
- **ep4 Sample Name card end (2026-12-27, user-approved)**: in both ep4 override
  JSONs, the `mactitle` "Sample Name von Müster" `end` value is 331.6 ->
  331.10. The burned-in name disappears with the shot cut at ~331.12. ep4 is
  rebuilt (`.prev8`) and verified cue-equal.

  All `.prev*` / `.opt3cand` backups for ep1-5 were deleted on 2026-12-27 at the
  user's request. ep1-5 are final. Every earlier `.prev*` backup name in this
  file is historical.

  HISTORICAL: ep1-5 were frozen after the 2026-12-27 no-top strip (user: "leave
  ep1-5 alone. They have already shipped"). The freeze is LIFTED on
  2026-12-27 for the Japanese-text alignment redo (user: "re do episodes 1-8
  even the locked ones"). ep1 sub1 0:14:10.28 (a dialogue line) is still top-aligned in the shipped file, so a rerun differs from
  shipped by that one cue (the no-top strip will now also change it).

- **Japanese-text alignment rule (2026-12-27, standing)**: a subtitle cue that
  translates burned-in Japanese text is centred centre-to-centre on that
  Japanese text (not the frame midline) — title cards (episode-title card,
  `seriestitle`, next-episode title/badge, preview card) and sign captions
  (`mactitle`), both tracks, all episodes. Ordinary dialogue keeps
  PlayResX/2. x = measured centre of the Japanese text block; y unchanged;
  deadband 4 px; clamp inside frame. Code: `retime_subs.convert` now runs
  `centre_cue_x` BEFORE `apply_overrides` so an explicit `pos` x is kept;
  `sign_overrides.py` emits `pos` x from the matched event bbox;
  `title_align.py` measures title cards. Docs: docs/SUBTITLE_RULES.md
  "Japanese-text alignment rule", PROJECT_RULES rule 13.
- **Episode 6 (shipped 2026-12-27)**: inputs in `DATA/ep6/`:
  `target.mkv` (target), `src1.mkv`
  (src1), `src2.mkv` (src2; first staging was zero-filled from
  byte 0, re-staged and re-verified), `xxx…006…sub1.ass` and `…sub2_Revised.ass`.
  Track titles are `sub1 (Revised)` and
  `sub2 (Revised)` (`local/ep006.tsv`, `subs_lift=0`, no cover).
  - Audio: src1 synced directly. DTS-HD MA and TrueHD blocked at backwards
    joins 1330.98 / 1330.94 s → anchor-line plans
    (`local/make_section_plans_ep6.py`), refine + recursive fine split
    (`local/fine_split_ep6.py`), 53–56 segments. TrueHD has three step offsets
    vs DTS (measured against the DTS synced render):
    −17.75 ms (src < 1332.6), −47.81 ms (1332.6 ≤ src < 1428.0), −78.94 ms
    (src ≥ 1428.0), tail split at target 1334.839 (`local/make_truehd_plan_ep6.py`).
  - Subs: the raw ASS files are **already target-timed** → identity plan
    `local/ep006_subs_base.json` (one audio segment 0→1354.92, speed 1.0;
    390/382 cues kept, 0 dropped). A source→target plan would drop 25/22 cues.
  - Placement (new no-top rule): sub1 raw carried `{\an8}` on 25 def2 cues;
    `--no-lift` now strips source top alignment (`retime_subs.strip_dialogue_top_alignment`,
    commit da24f9d). After the strip, 19 new def2 `pos` overrides sub1 (lowest y
    with 0 overlap vs cards; 10:06.27 → y 900 and 4:38.66 → y 965 are the
    highest) + 3 sub2 from the earlier merge scan. Final: dialogue-overlap 0/0
    both, scan_all 0 both, clipped 0 both, centre max |off| 7.0 px.
  - Verify: src1 1265/1352 0.936 {2.44, 4.12, 8.19}; dts 437/557 0.785
    {2.0, 6.0, 36.0}; truehd 398/555 0.717 {2.0, 8.0, 34.0}; ok=1.
  - Output `target.multi.mkv` (3,113,273,004 B).
    Backups and `/tmp` scratch deleted 2026-12-27 at the user's request; ep6
    final.
- **Pipeline fix (2026-12-27, commit 623c61d)**: the subs2 `Video File:` header
  check runs only on the copy path; a retimed subs2 is exempt (ep6 sub2 names a
  foreign editor file). Tests in `tests/test_pipeline_subs.py`.
- **No cover image in outputs (2026-12-27, user)**: all five episode MKVs no
  longer have the `cover.jpg` attachment. Do not copy it again.
  `cover_from` is left empty in every `local/ep00N.tsv`. The mux stage attaches a
  cover only when `cover_from` is set. An empty column is safe because Python
  parses the manifest, so empty fields do not shift the later columns.
  `work/ep00N/cover.jpg` is deleted.

  ep1-5 are rebuilt from `.mux.done` only (the subs are untouched). Every output
  now has 10 font attachments and no image attachment. The video, the audio and
  both subtitle tracks are byte-equal to the previous build. Each output has 1
  chapter, and the tracks and default flags are unchanged. The `.prev9` backups
  were deleted on 2026-12-27 at the user's request (no `.prev*` backups remain).

  `episodes.tsv.example` and README now show `cover_from` empty as the default.
  The two movie outputs never had a cover. For future episodes: leave
  `cover_from` empty.
- **Title-card sync rule (2026-12-27, user)**: any subtitle cue that translates a
  burned-in title card must be timed to the card on both tracks. The card types
  are `seriestitle`, the episode title and the next-episode title. Use a
  frame-level scan and vision (rule 5 method). For the start, use the midpoint of
  last-absent and first-visible. For the end, use the midpoint of last-visible
  and first-absent. Apply the result as a `start`/`end` override in both
  override JSONs.

  Regenerate from the raw file and the overrides. Never edit the synced ASS by
  hand. Look for a title card at the opening of every new episode. Full text:
  `PROJECT_RULES.md` rule 11 and `docs/SUBTITLE_RULES.md` "Title-card sync rule".

  Applied to ep1 and ep5 `seriestitle` ("Sample Series Title"). For ep1
  the range is `13.85–18.51 -> 11.44–18.59`. The image boundaries are
  11.411/11.428 and 18.585/18.602, and 11.44 is the first clearly-changed frame,
  one frame after the 11.42 midpoint. For ep5 the range is
  `14.19–18.86 -> 11.32–18.53` (boundaries 11.311/11.328 and 18.518/18.535).
  ep2–4 have no `seriestitle` dialogue cue in the final ASS and no title card at
  the opening.

  The ep5 rebuild also applied the pending centring pass
  (karaoke/smallfont/credits x -> 720, 17 sub1 / 19 sub2 non-title lines), because
  its work ASS predated commit `fee37e8`. The work ASS of ep2 is still
  pre-centring (a 34-line diff if it regenerates), which is flagged and not
  touched. Backups now on disk: `ep1/...multi.mkv.prev`,
  `ep5/...multi.mkv.prev`, and the four override JSONs `.bak-titlecard`.

  Verified: the extracted t5/t6 are byte-equal to the work ASS, and only the
  subtitle streams differ between the old and the new file. The video, audio,
  attachments, chapters and metadata hashes are identical. No other cue overlaps
  the widened title window.

## 2026-12-28 — episode-title card retime (ep1-8, ep10)

Episode-title cards were measured against the burned Japanese title with a
luma-count scan (title block from `title_align.text_blocks` at the cue
midpoint, box padded 6 px, `-copyts` absolute PTS, luma >= 200 at 2 px step,
present when count >= 300, edges = midpoints of the last-absent/first-present
frames). Applied as `start`/`end` on the existing `Karaoke Translation op`
entry (ep6: `mactitle`) in both override JSONs, `pos` untouched:

- ep1 1325.93-1330.27, ep2 1234.43-1240.38, ep3 1233.42-1238.86,
  ep4 1231.51-1238.85, ep5 1323.58-1330.85, ep6 1330.07-1334.33,
  ep7 1234.08-1240.40, ep8 1237.78-1242.82, ep10 1231.77-1240.55.
  ep9 unchanged (1325.07-1332.94, already exact).

Re-verified after rebuild (same boxes): |dstart| and |dend| <= 0.017 s on all
ten. 0 clipped, 0 mask intersections, video/audio streamhash equal to the
.previous mux, embedded subtitles equal the work ASS. Preview, ED-credit and
next-episode cards were NOT reliably measured (the box picks up scene text)
and are untouched.

## 2026-12-28 — ep6 prompt retired, old backups deleted

- The old ep6 prompt file was deleted at the user's request; its standing rules were
  migrated into `DATA/PROJECT_RULES.md` "User rules" 14-16
  (build/verify workflow + verify_sync thresholds, vision/model rules, redo
  procedure). `PROJECT_RULES.md` is the canonical rules file.
- Old backups deleted (56.65 GB): all `.prevN` except the newest per episode
  (kept: ep1 `.prev2`, ep2 `.prev3`, ep3 `.prev2`, ep4 `.prev3`, ep5 `.prev3`,
  ep6 `.prev4`, ep7 `.prev4`, ep8 `.prev3`, ep9 `.prev1`, ep10 `.prev3`;
  30 GB), the four `ep7`/`ep8` `.synced.old01.ass`, `local/*.bak-centre`, and
  the `/tmp` override/subs backups.
- `PROJECT_RULES.md` wording: "1 chapter" -> "1 chapter edition"; Arial-Italic is
  attached only when the ASS uses italic (ep10 ships 9 attachments); the
  episode-title retime method and values are recorded under rule 11.

## 2026-12-28 - card_timing.py (one shared card-timing scanner)

- New repo script `card_timing.py` (+ `tests/test_card_timing.py`, 20
  synthetic tests; full suite 178 passed). Manifest-driven: reads
  `work/epNNN/subtitles.ass` / `subtitles2.ass` and the track override JSONs,
  writes `local/ep00N_card_proposals.json` and contact sheets (every non-high
  row, plus any high row that would move a cue by |d| > 0.05 s; sheet cells
  past EOF are dropped). Proposals only - never edits overrides, ASS or muxes.
- Method: temporal-median text mask + ring contrast, visible = max(0.10,
  4*MAD/contrast), rule-5 edge midpoints, ED cards matched in sequence order,
  both tracks share one measurement per burned card.
- sub2-only staff credit overlays (smallfont anchored at the top of the frame,
  pos y < 10 % PlayResY) are kind `credit` and are not measured - they are not
  burned in. A next-episode card that runs to the end of the file is flagged
  `eof_bounded` (confidence kept, not `window_edge`).
- Zero-pad the manifest path (`printf 'local/ep%03d.tsv' N`); a shell loop over
  `local/ep00$n.tsv` makes `local/ep0010.tsv` and crashes at ep10.
- ED sequence cursor (previous card's offset - 0.1) only advances from clean
  high/medium rows (`ed_cursor`): a low span_mismatch overrun used to shift
  the following ED cards by one (ep5) or pick the wrong card (ep8, ep10).
  Not clamped to the cue start - a clamp broke ep1 cast3 (cross-dissolve).
- First full run 2026-12-28: all 10 proposals regenerated with `card_timing.py`,
  56 contact sheets; output is deterministic (ep6 identical across two runs).
  The five agent scanners were deleted on user approval (2026-12-28).
- ep1-7 trial run (2026-12-28, outputs in /tmp/ep0NN_ct.json only): ep1 title
  1325.28-1330.62 (fade), ep1 preview 1422.48-1424.23, ep6 title 1329.75-1334.73,
  ep6 preview 1334.99-1336.94, ep6 next 1351.43-1354.88, ep2 preview
  1333.99-1335.76, ep5 preview 1422.75-1424.75 - these match the agent
  numbers within a frame or two. ED cross-dissolve rows mostly flag low
  (span_mismatch/window_edge); a few ep5 cards report no_mask. The five agent
  scanners are superseded by this tool (still in local/, gitignored).

## 2026-12-28 - code review fixes

- `centre_cue_x` centres every centre-anchored style, karaoke and end credits
  included. The review commit limited it to `def2` and `mactitle`, which moved
  the end credits. That part is reverted (user, 2026-12-28: the end credits are
  correct, do not move them). The code gives the same cues as the ep1-10 work
  ASS files, so no rebuild is necessary. The ep1 override files also have `pos`
  entries for the end credits. They are redundant but harmless.
- ep1 calendar card (three `Karaoke Translation op` cues, both tracks):
  155.69-159.23 -> 156.26-160.10. The burned-in text fades, so the times are the
  50% points of the fades. `card_timing.py` does not measure this card.
- Checks that passed bad results now fail: short synced audio, side clipping,
  signs cut by the scan window, a failed final rename, `--only` with no match,
  and overrides that end before they start.
- `card_timing.py`: cards of different kinds stay apart; when they share the
  screen both rows are `low` with `overlapping_card`. The ep6 title and "to be
  continued" cues still carry one merged timing and need a manual check.
- `fit_subs.py`: the Whisper pre-pass now guides the fit (offsets up to 120 s).
  On ep1-5 it is within 0.2-0.33 s (median) of the accepted plans.
- Full suite: 223 tests.

## 2026-12-29 - vision-model double check

- `caption_vlm_check.py` checks caption position and times with a vision model
  (see `docs/SUBTITLE_RULES.md`). On ep1-10 it read all 166 captions. The median
  distance from the subtitle x was 4 px. It flagged 8: five real errors, one
  fade-out, one end card that fades in and out, and one cue that covers two cards.
- As a test, it checked ep1 with the times from before the sign pass. It flagged
  the 30 captions that had wrong times and passed the 4 that were correct.
- `contact_sheet.py` leaves out times past the last frame. An edited override file
  no longer makes `sync-episodes.sh` redo the later episodes of the manifest.
- `sign_overrides.py` measured x from all bright pixels that appear with a
  caption, background included. It now measures the two text rows and writes no x
  when they disagree. On the 159 accepted captions of ep1-10: more than 20 px off
  34 -> 2, largest error 446 -> 26 px, 32 not measured. The limits were chosen on
  these episodes, so still run `caption_vlm_check.py` on new ones.
- The caption corrections and 52 dialogue moves are in ep1-9. ep10 needed none.
- `--no-lift` now also brings down dialogue that the source raised with `\pos`,
  `\move` or MarginV. It strips the old alignment tag too, so a `pos` override on
  such a line is the bottom of the text. 48 local overrides were restated for
  this; ep1-10 draw the same as before.
- Full suite: 254 tests.

## 2026-12-29 - dialogue timing check before the mux

- ep6-10 used an identity plan: the subtitle files were taken as already timed to
  the target. Nothing compared them with the speech. ep7 was 0.6 s early, ep8
  0.4 s late, and ep9 and ep10 drifted by about 1 s. ep6 was 0.1 s late.
- `verify_subs.py --gate` now runs before the mux. A correct track starts its lines
  about 0.2 s after the Whisper onset. The check fails when a 3-minute window is
  more than 0.3 s from that, or when under 60% of the lines are within 0.5 s of it.
  It passes ep1-6 and the retimed ep7-10, and fails the old ep7-10. The limits were
  chosen on these episodes.
- ep6-10 were retimed: ep6-8 with section offsets, ep9-10 through the src2 audio
  plan with a constant lead. Cues timed to the picture kept their times.
- A `fonts` folder that could not be removed gave an MKV with no fonts and `OK`.
  The build now stops, and `resolve_fonts.py` lists a font that is already there.
- Full suite: 263 tests.
