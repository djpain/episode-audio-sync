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
- A `def2` (dialogue) entry with `pos` is allowed: under the opt 3 policy
  (dialogue stays at the bottom, Layer raised above bottom text) it is the
  fix for a dialogue cue that is still unreadable inside a sign card.
  Find y by rendering (dialogue-only vs other-only masks -> overlap 0) and
  prefer placing the block above the card when there is no clean gap below it.
  Only one entry may match a given cue (`apply_overrides` stops at the first
  match): merge `pos` into the cue's existing timing entry instead of adding
  a second one for the same `old_start`.
- Optional `nowrap: true` prepends `{\q2}` (and removes any existing `\qN`):
  libass breaks lines only at explicit `\N`, so a long one-line sign no longer
  wraps at the style margins into a second line that can fall off the bottom
  of the frame. Required when a sign does not fit on one wrapped line.
- Ordering: the plan is applied first, then overrides in file order, then
  the bottom-text lift (below).

## Subtitle centring (`retime_subs.centre_cue_x`)

`retime_subs.py` runs `centre_cue_x` on every ASS/SSA output, after the
overrides and before the lift/layer step. For the subtitle styles
(`CENTRE_X_STYLES` = `def2` dialogue + `mactitle` sign cards) whose effective
alignment is a centre column (numpad 2/5/8; legacy `\a2`/`\a6`/`\a10`) it
rewrites the x of `\pos` and both x values of `\move` to `PlayResX/2`; y and
every other tag stay. Source ASS files and some pos overrides carried an x
tens of pixels off the midline (371-1046 on a 1440-wide script). Cues with
`\clip`/`\iclip`/`\org` are skipped. Karaoke and credit styles keep their
layout (multi-column blocks).

## Fitting inside the frame

Every subtitle must render fully inside the picture: no band may touch row 0
or the last row. `sign_collisions.py` reports `clipped=yes` when any sample
touches the top or bottom edge (separate from `coll`; do not confuse it with
burned-in-text hits). A clipped sign is a hard failure, not a nitpick.
Fixes, in order of preference:

- `nowrap: true` when the text is one logical line that libass wrapped and the
  single line fits the frame width.
- `pos` to move the cue (and/or re-anchor) so the full text fits, still
  clearing burned-in text (below).
- Split into multiple cues with explicit `\N` only if the sign is genuinely
  two lines in the picture.

## Reading time

`retime_subs.py` flags dialogue cues that are hard to read after mapping:
`short` (on screen < 1.0 s), `fast` (> 20 visible characters per second) and
`shrunk` (target more than 0.15 s shorter than its source). Visible characters
are the text with `{...}` tags removed and `\N` counted as a space; only the
dialogue style (`def2`) is checked. Flags are printed in `work/epNNN/subs.log`
and never change timings. `shrunk` points at a cut or clamp in the mapping —
fix that at the source (plan gap, override), not by stretching the cue. A
proposed longer `end` must not overlap the next dialogue cue.

Small gaps (≤ 0.2 s) between plan segments are refine-fit jitter: a cue that
crosses one is mapped through both segments and keeps its duration. Bigger
gaps count as a removed source cut (`clipped: crosses source cut`), and so
does any boundary the plan declares as a cut (`source_cuts`, or a `review`
entry with a `splice` and a "Source-only skip" reason), even when the gap is
small — a real cut under 0.2 s was found in ep4/5 plans that way.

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

Runs automatically after overrides on ASS/SSA files. Pass `--no-lift` (or set
the manifest column `subs_lift` to `0`) to skip it per episode - used when the
group wants hardcoded title text covered instead (current policy, all episodes).

With `--no-lift`, `retime_subs.raise_dialogue_layer` runs instead: every
dialogue cue that overlaps a lower-half non-dialogue cue in time gets
`Layer` = max overlapping other Layer + 1 (only the Layer field changes), so
yellow dialogue draws over the white card instead of under it. Note that
this removes libass's same-layer collision stacking for those cues, so check
the rendered result; it also cannot make a full line that sits inside a big
card readable (see `sign_collisions.py --dialogue-overlap`).

## Visual-merge rule (standing, 2026-12-26)

A merge = dialogue ink touching another **subtitle cue's** ink (a sign/card
`mactitle`, `smallfont` or any other ASS cue), measured by
`sign_collisions.py --dialogue-overlap` (`overlap > 0`). Text burned into the
video is part of the plain frame and is NOT a merge - covering it is intended
(reviewer request). Fix a merge without waiting for per-cue approval and report the
fixed timestamps. Fix = per-cue `def2` `pos` override that moves the dialogue
block just above the other subtitle cue (find the lowest y whose rendered
dialogue mask does not intersect the other-cue mask). Then rebuild, re-run
`--dialogue-overlap` (expect 0 mask intersections) and tell the user which
timestamps to check. Other override kinds (sign timing, nowrap) still need
confirmation. When vision-reviewing, ignore anything present in the plain
panel and ask only about the added subtitle cues.

## Title-card sync rule (standing, 2026-12-27)

Any subtitle cue that translates a burned-in title card (the series title
style `seriestitle`, an episode title, a next-episode title) must be timed to
the card on **both** subtitle tracks. Get start and end from the picture
using the rule 5 method: frame-level scan + vision, midpoint of
last-absent/first-visible for the start and last-visible/first-absent for the
end (0.1 s contact sheets when frames are ambiguous). The cue's own `\fad`
starts at zero opacity, so do not shift `start` back by the fade length.
Apply as `start`/`end` in each track's override JSON (`old_start` = the
post-plan cue time, not raw source time), regenerate from the raw ASS +
overrides and remux (never hand-edit the synced ASS). Check every new
episode's opening for a title card; if there is no card, leave the cue
dropped. The sign detector defaults to `--style mactitle`; for a title card
run it with `--style seriestitle` and/or the vision probe. Sign-timing
confirmation (rule 4 in `PROJECT_RULES.md`) still applies unless the user has
explicitly asked for the fix.

## Dialogue-overlap scan (`sign_collisions.py --dialogue-overlap`)

Finds dialogue that shares screen pixels with another subtitle cue (e.g. a
`mactitle` card). Pairs are found by time overlap (>0.05 s) and sampled at
start+0.1, middle and end-0.1 of the overlap. Each frame is rendered with
the "alpha trick": every cue except the dialogue group (resp. the other
group) gets `{\alpha&HFF&}` prepended, so the real stacked layout is
measured. `overlap` = dilated-mask intersection (2 px); `occluded` = pixels
of the dialogue mask where the full render looks more like the other-only
render than the dialogue-only render (0 once the dialogue's Layer is above
the card). `--crops DIR` writes side-by-side crops for every hit; every hit
is a merge under the visual-merge rule above - fix it with a `def2` `pos`
override; no vision triage (superseded 2026-12-26).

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
sign can sit on top of it. `sign_collisions.py` screens for that and finds a
new y:

```
# audit every cue of a style
~/src/AutoSync/AutoSync/.venv/bin/python sign_collisions.py VIDEO ASS \
    --fonts FONTS_DIR [--json OUT] [--crops DIR]

# test candidate y values for one cue (pick by text and/or --at time)
~/src/AutoSync/AutoSync/.venv/bin/python sign_collisions.py VIDEO ASS \
    --fonts FONTS_DIR --cue "Planet Example" --at 299 --try-y 1050,1060,1072
```

It renders each cue at up to three points (start+0.3, mid, end-0.3) without
and with the subtitles: subtitle mask = pixels where the frames differ
(per-channel sum > 60); burned-in candidates = near-white pixels (all channels
> 195) in the lower half of the plain frame; the intersection is the collision
count. The mask is the whole overlay visible at that timestamp (dialogue and
other cues included), and the sampling is a heuristic: bright artwork (hair,
uniforms, tablecloths, stars) produces hits too, dim or coloured burned-in
text can be missed, and a zero count is a hint, not proof. Confirm every hit
by eye across the whole cue interval, including clipping.

1. Run the audit and collect the cues with `coll > 0` and those with
   `clipped=yes` (`--crops DIR` writes plain|subtitled bottom-band strips;
   they are included in the crop set). Fix clipping first (see "Fitting
   inside the frame"). Run it once per subtitle track: each ASS has its own
   text and wrapping, so a clean result on one track says nothing about the
   other (a two-track episode had a clipped cue only on the track with the
   longer sign text).
2. **Vision-confirm every hit.** Only hidden caption text is a real collision.
3. Use `--try-y y1,y2,...` (`--cue`/`--at` must select exactly one cue; `--x`
   defaults to PlayResX / 2) to find a y with collision 0. Prefer below the
   burned caption (gap of a few px); if there is no room below, place above
   the caption's top row. Keep a small margin from the frame edge.
4. Add `"pos": [x, y]` to the sign's override entry and rebuild. Produce a
   before/after crop sheet for the user to check.

## Backups and rollback

- Old mux: `<name>.multi.mkv.prev`, `.prev2`, … (one per remux).
- Old synced ASS: `*.synced.nosigns.ass` (before sign overrides),
  `*.synced.old01.ass`, `old02.ass` (before later passes).
- Old manifest with the previous column count: `local/epNNN.tsv.bak16`.
- Delete backups only after the user confirms.

## Tooling notes

- Scripts that need numpy/scipy run with the AutoSync Python
  (`~/src/AutoSync/AutoSync/.venv/bin/python`).
- Unit tests: `~/src/AutoSync/AutoSync/.venv/bin/python -m unittest discover -s tests`.
- Long jobs (streamhash over a 3 GB file, remux) run in the background; do
  not wait in a foreground call.
- In `cmd | tee log`, the shell exit status is `tee`'s, not `cmd`'s.
- The collision audit is committed as `sign_collisions.py` (audit + `--try-y`,
  includes the `clipped` edge check). Frame tiling for timing review is
  `contact_sheet.py` (window mode and `--edge` mode; needs Pillow).
  Remaining one-off review helpers (per-episode crop sheets) are in
  `~/.hermes/cache/scratch` and are ephemeral.
