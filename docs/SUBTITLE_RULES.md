# Subtitle rules (generic)

Rules and invariants for retiming and placing subtitles with this repo.
They apply to any show. Mechanics for individual stages live in `README.md`
(see "Subtitles", "Sign overrides in the pipeline" and "Manual timing
overrides (--overrides)"); this file records the cross-episode rules that
are not obvious from the code alone.

## Pipeline invariants

- Always regenerate a synced subtitle from the **raw source ASS** plus
  `--overrides` (and the plan). Never retime an already-synced file: it
  contains applied overrides and `{\an8}` lifts, so a second pass shifts
  moved cues again and double-lifts.
- Never hand-edit the synced `.ass` for timing or placement. Use an override
  file (below).
- Before changing anything, prove the baseline: run the pipeline with no
  `--overrides` against the raw source and compare the sha256 to the current
  synced output. When they match, any later diff is exactly your change.
- Dry run before a remux. Make a temp workdir with stub markers
  (`.probe.done`, `.extract.done`, `.sync.done`, `.refine.done`,
  `.verify.done`), an empty `streams.tsv`, and a manifest copy whose `out`
  points to the temp path. Run
  `sync-episodes.sh --manifest M --work W --only N --stop-after subs`,
  then compare sha256 of `subtitles.ass` / `subtitles2.ass` to the files the
  dry run should produce.
- To redo the subs and mux stages for an episode:
  `rm -f work/epNNN/.subs.done work/epNNN/.mux.done work/epNNN/needs_review`.
- After a remux, verify all of:
  - `mkvmerge -J`: track count, codecs, names, default flags, attachments,
    chapters.
  - `mkvextract tracks 5: t5.ass 6: t6.ass` and compare cue text/times to the
    work files (normalise BOM/CRLF, strip trailing whitespace).
  - Video and every audio stream hash with
    `ffmpeg -i X -map 0:v -map 0:a -c copy -f streamhash -hash md5 -`
    identical to the previous mux. Only subtitle bytes may change.
  - Refresh the `xxx...synced.ass` copies from the work files afterwards.

## Override schema (`retime_subs.apply_overrides`)

Each entry in an overrides JSON list:

```json
{"style": "def2", "text": "some text substring", "old_start": 22.07,
 "start": 18.58, "end": 22.47, "pos": [720, 1060]}
```

- `style` must equal the cue style (case-sensitive as written); `text` is a
  substring of the cue's raw text field; `old_start` must be within ±0.05 s
  of the cue start after the plan is applied.
- Every entry must match **exactly one** cue or the whole run fails.
- Optional `start` / `end` set the cue times; optional `pos` (`[x, y]` or
  `"x,y"`) sets placement. `pos` removes an existing `\pos`/`\move` and
  prepends `{\pos(x,y)}`; it keeps `\an` / legacy `\a` alignment so the
  anchor meaning of y (top / middle / bottom edge) stays as the cue had it.
- Ordering: the plan is applied first, then overrides in file order, then
  the bottom-text lift (below).

## Sign timing (`sign_overrides.py`)

- Detector input: video + the post-plan, pre-override synced ASS.
  `cue_windows(before=4.0, after=4.0)` accounts for signs appearing several
  seconds before their cue. `--cache` is shared by both tracks; `--report`
  writes per-cue verdicts; `--apply-check` verifies the JSON matches.
- Only clean `accept` verdicts are written. Rows marked `review`, fade edges,
  competing clusters, or a large duration change need vision. Vision timing
  overrides the detector (0.1 s contact sheets; take the midpoint of the
  last-absent / first-visible frames; same for the end).
- Rows whose shift is below the min-shift (default 0.08 s) keep base times.
- Never re-run the detector onto an existing `--out` draft: it overwrites
  vision-edited values. Use a different `--out` and diff.
- Old anchor cross-check: if detected start/end differ from the previously
  accepted draft by more than ~0.2 s, verify with vision before accepting.
- Merge step: draft sign overrides contain only `mactitle`; merge with the
  non-`mactitle` entries from the subtitle drafts (`smallfont`, karaoke
  lines, etc.), dropping any superseded `mactitle` entries.

## Dialogue lift (`retime_subs.lift_dialogue_over_signs`)

Runs automatically after overrides on ASS/SSA files.

- Dialogue = the `def2` style. Everything else is "bottom text" only when it
  renders in the lower half: `\pos`/`\move` y at or below half of `PlayResY`,
  an inline `\an1`-`\an3` or legacy `\a1`-`\a3`, or a style whose Alignment is
  1-3 (default 2 when unknown).
- Trigger: **any positive overlap** (strictly greater than 0; touching
  endpoints do not count).
- Unpositioned dialogue: prepend `{\an8}`.
- Dialogue already positioned (any `\an`, legacy `\a`, `\pos(`, `\move(`):
  only if it renders in the lower half — its `\pos`/`\move`/`\an`/legacy `\a`
  tags are stripped (other overrides kept), its MarginL/R/V fields zeroed,
  and `{\an8}` prepended. Upper-half positioned dialogue is left alone.
  Trigger cues themselves are never changed.
- Log lines to read every time: `moved N cues to top (any overlap with bottom
  text)`, per-cue `[style] trigger text: dialogue`, `repositioned (stripped
  \a6)` and `also overlaps top text: ...`. The last is a check: a lifted cue
  may now collide with top-positioned picture text; verify visually.

## Burned-in picture text (`pos` overrides)

Text baked into the video has no ASS cue, so the lift rule cannot see it; a
sign can sit on top of it. Fix per sign with a `pos` override, chosen by
measurement:

1. For each candidate sign cue, render the frame at cue midpoint without
   subtitles and with the current synced subtitles.
2. Subtitle mask = pixels where the two frames differ (per-channel sum > 60).
   Subtitle rows = rows with > ~20 mask pixels.
3. Burned-in candidate = near-white pixels (all channels > 195) in the lower
   half of the plain frame. Intersection with the subtitle mask is a hit.
4. **Vision-confirm every hit.** Bright artwork (hair, uniforms, tablecloths,
   stars) produces hits too; only hide caption text is a real collision.
5. Pick a new y by rendering test values and measuring the collision count
   until it is zero. Prefer below the burned caption (gap of a few px); if
   there is no room (subtitle bottom would pass ~1075 of 1080), place above
   the caption's top row. Keep ≥ ~8 px from the frame edge.
6. Add `"pos": [x, y]` to the sign's override entry and rebuild. Produce a
   before/after crop sheet for the user to check.

## Backups and rollback

- Old mux: `<name>.multi.mkv.prev`, `.prev2`, … (one per remux).
- Old synced ASS: `*.synced.nosigns.ass` (before sign overrides),
  `*.synced.old01.ass`, `old02.ass` (before later passes).
- Old manifest with the previous column count: `local/epNNN.tsv.bak16`.
- Delete backups only after the user confirms.

## Tooling notes

- Scripts that need numpy/scipy/PIL run with the AutoSync Python
  (`~/src/AutoSync/AutoSync/.venv/bin/python`); pillow is installed there.
- Unit tests: `~/src/AutoSync/AutoSync/.venv/bin/python -m unittest discover -s tests`.
- Long jobs (streamhash over a 3 GB file, remux) run in the background; do
  not wait in a foreground call.
- In `cmd | tee log`, the shell exit status is `tee`'s, not `cmd`'s.
- The ad-hoc audit/review helper scripts used on this project live in
  `~/.hermes/cache/scratch` (they are ephemeral) — rebuild them from the
  procedures above if missing.
