# Subtitle rules (generic)

Rules and invariants for retiming and placing subtitles with this repo.
They apply to any show. `README.md` gives the mechanics for each stage (see
"Subtitles", "Sign overrides in the pipeline" and "Manual timing overrides
(--overrides)"). This file records the cross-episode rules that the code
alone does not show.

## Pipeline invariants

- Always regenerate a synced subtitle from the **raw source ASS** plus
  `--overrides` (and the plan). Never retime an already-synced file. The
  synced file contains applied overrides and `{\an8}` lifts. A second pass
  then shifts the moved cues again and double-lifts.
- Never hand-edit the synced `.ass` for timing or placement. Use an override
  JSON (below).
- Before you change anything, prove the baseline. Run the pipeline with no
  `--overrides` against the raw source. Compare the sha256 to the current
  synced output. When the two match, any later diff is your change alone.
- Before a remux, do a dry run. Make a temp workdir with stub markers
  (`.probe.done`, `.extract.done`, `.sync.done`, `.refine.done`,
  `.verify.done`), an empty `streams.tsv`, and a manifest copy. The `out`
  field of the copy points to the temp path. Run
  `sync-episodes.sh --manifest M --work W --only N --stop-after subs`.
  Then compare the sha256 of `subtitles.ass` and `subtitles2.ass` to the
  files that the dry run must produce.
- To redo the subs and mux stages for an episode, use this command:
  `rm -f work/epNNN/.subs.done work/epNNN/.mux.done work/epNNN/needs_review`.
- After a remux, make sure that all of these items are correct:
  - `mkvmerge -J`: track count, codecs, names, default flags, attachments,
    chapters.
  - `mkvextract tracks 5: t5.ass 6: t6.ass`. Then compare the cue text and the
    cue times to the work files. Normalise the BOM and CRLF, and strip
    trailing whitespace.
  - The video stream and every audio stream hash with
    `ffmpeg -i X -map 0:v -map 0:a -c copy -f streamhash -hash md5 -`,
    identical to the previous mux. Only the subtitle bytes can change.
  - After that, refresh the `xxx...synced.ass` copies from the work files.

## Override schema (`retime_subs.apply_overrides`)

Each entry in an override JSON list has this form:

```json
{"style": "def2", "text": "some text substring", "old_start": 22.07,
 "start": 18.58, "end": 22.47, "pos": [720, 1060]}
```

- `style` must equal the cue style (case-sensitive as written). `text` is a
  substring of the raw text field of the cue. `old_start` must be within
  ±0.05 s of the cue start after the plan is applied.
- Every entry must match **exactly one** cue. If an entry matches a different
  number, the whole run fails.
- The optional `start` and `end` fields set the cue times. The optional `pos`
  field (`[x, y]` or `"x,y"`) sets the placement. `pos` removes an existing
  `\pos`/`\move` and prepends `{\pos(x,y)}`. It keeps the `\an` / legacy `\a`
  alignment, so the anchor meaning of y (top / middle / bottom edge) stays as
  the cue had it.
- A `def2` (dialogue) entry with `pos` is legal. Under the opt 3 policy
  (dialogue stays at the bottom, Layer raised above bottom text) it is the fix
  for a dialogue cue that is still unreadable inside a sign card. Find y by
  rendering (dialogue-only vs other-only masks -> overlap 0). Prefer to place
  the block above the card when there is no clean gap below it. Only one entry
  can match a given cue, because `apply_overrides` stops at the first match.
  Merge `pos` into the existing timing entry of the cue instead of adding a
  second entry for the same `old_start`.
- The optional `nowrap: true` field prepends `{\q2}` and removes any existing
  `\qN`. libass breaks lines only at an explicit `\N`. As a result, a long
  one-line sign no longer wraps at the style margins into a second line. That
  second line can fall off the bottom of the frame. When a sign does not fit
  on one wrapped line, this field is mandatory.
- Order of operations: the pipeline applies the plan first. Then it applies
  the overrides in file order. Then it applies the bottom-text lift (below).

## Subtitle centring (`retime_subs.centre_cue_x`)

`retime_subs.py` runs `centre_cue_x` on every ASS/SSA output. It runs after
the strip and before the overrides and the lift/layer step (the overrides come
after it, so an explicit `pos` override keeps its x). It applies to every cue
with a centre column as its effective alignment (numpad 2/5/8, legacy
`\a2`/`\a6`/`\a10`), in all styles. This includes karaoke and end credits (user
decision, 2026-12-28: do not move the end credits). The function rewrites the x
of `\pos` and both x values of `\move` to `PlayResX/2`. The y value and every
other tag stay.

Source ASS files and some pos overrides carried an x that was tens of pixels
off the midline (371-1046 on a 1440-wide script). The function skips cues with
`\clip`/`\iclip`/`\org`.

## Japanese-text alignment rule (standing, 2026-12-27)

A subtitle cue that translates burned-in Japanese text is centred on that
Japanese text, not on the frame midline (user decision: "centre-to-centre with
the Japanese text", covering "title cards and sign captions").

- Applies to: title cards (episode-title card — `Karaoke Translation op` or a
  title `mactitle` — series `seriestitle`, next-episode title and badge, preview
  card) and sign captions (`mactitle` on-screen signs). Ordinary dialogue keeps
  the centre column. So do the end credits and lyrics.
- x = horizontal centre of the burned Japanese text block, measured on the
  plain frame at the cue midpoint (`title_align.py` row-block bbox): threshold
  luma >= 200; rows with >= 2% of width bright pixels group into blocks;
  within a block a column counts only if lit on >= 8% of the block rows
  (star columns dropped), columns split into runs at >40 px gaps, runs
  narrower than 20 px or with <40 lit pixels dropped. The cue's own y is
  scaled to frame rows before picking the block. Scale frame pixels to
  PlayResX (`x = px * PlayResX / W`).
- y is unchanged; the cue keeps its existing y (a `pos` override only rewrites
  x).
- Deadband: |x - PlayResX/2| <= 4 px keeps the default centre.
- Clamp: x is only a starting point — if the moved cue is clipped (the
  `sign_collisions.py` clipped check), pull x toward the centre until
  `clipped=no`.
- Sign captions: `sign_overrides.py` emits the `pos` x from the caption centre
  of the matched event in `signs_detect` (`cx`, 720-wide scale; multiply by
  PlayResX/720), in the same pass that emits the timing override. It finds the
  two text rows of the caption and uses the centre of the Japanese row, but only
  when both rows have the same centre. If not, it writes no x and prints
  `x not measured`: measure x on the frame. Do not use the event bbox (x0/x1):
  bright background moves it. The detector only covers the bottom 40% band
  (`BAND_FRAC = 0.60`).
- Title cards: measured with the row-block bbox method per cue and written as
  a `pos` override into each track's override JSON (both tracks).
- `pos` override wins over `centre_cue_x` (override runs after centring).
- After any x move: re-run `sign_collisions.py --dialogue-overlap` and the
  clip check on both tracks; an x move can create new mask intersections.

## Fitting inside the frame

Every subtitle must render fully inside the picture. No band can touch row 0,
the last row, or the first or last column. `sign_collisions.py` reports
`clipped=yes` when any sample touches one of the four edges. This report is separate from `coll`. Do not
confuse it with burned-in-text hits. A clipped sign is a hard failure, not a
nitpick.

Use these fixes in order of preference:

- Use `nowrap: true` when libass wrapped one logical line and the single line
  fits the frame width.
- Use `pos` to move the cue and to re-anchor it when necessary, so the full
  text fits. The result must still clear burned-in text (below).
- If the sign is genuinely two lines in the picture, split it into multiple
  cues with an explicit `\N`.

## Reading time

`retime_subs.py` flags dialogue cues that are hard to read after the mapping.
The flags are `short` (on screen < 1.0 s), `fast` (> 20 visible characters per
second) and `shrunk` (target more than 0.15 s shorter than its source). Visible
characters are the text with `{...}` tags removed and `\N` counted as a space.
The check applies to the dialogue style (`def2`) only.

The script prints the flags in `work/epNNN/subs.log` and never changes timings.
`shrunk` points at a cut or clamp in the mapping. Fix the cut or the clamp at
the source (plan gap, override), not by stretching the cue. A proposed longer
`end` must not overlap the next dialogue cue.

Small gaps (≤ 0.2 s) between plan segments are refine-fit jitter. The pipeline
maps a cue that crosses one through both segments and keeps its duration.
Bigger gaps count as a removed source cut (`clipped: crosses source cut`). A
boundary that the plan declares as a cut also counts, even when the gap is
small. The plan declares a cut with `source_cuts`, or with a `review` entry
that has a `splice` and a "Source-only skip" reason. That method found a real
cut under 0.2 s in the ep4/5 plans.

## Sign timing (`sign_overrides.py`)

- The detector input is the video and the synced ASS after the plan and before
  the overrides. `cue_windows(before=4.0, after=4.0)` accounts for signs that
  appear several seconds before their cue. `--cache` is shared by both tracks.
  `--report` writes per-cue verdicts. `--apply-check` makes sure that the JSON
  matches.
- The script writes only clean `accept` verdicts. Rows with a `review` mark,
  fade edges, competing clusters, or a large duration change need vision.
  Vision timing overrides the detector. Use 0.1 s contact sheets and take the
  midpoint of the last-absent and first-visible frames. Use the same method
  for the end.
- Rows with a shift below the min-shift (default 0.08 s) keep the base times.
- Never re-run the detector onto an existing `--out` draft. It overwrites the
  values that vision edited. Use a different `--out` and diff the two files.
- Old anchor cross-check: compare the detected start and end with the
  previously accepted draft. If a difference is more than ~0.2 s, use vision to
  make sure of it before you accept it.
- Merge step: the draft sign overrides contain only `mactitle`. Merge them with
  the non-`mactitle` entries from the subtitle drafts (`smallfont`, karaoke
  lines and other styles). Drop any superseded `mactitle` entries.

## Vision-model double check (`caption_vlm_check.py`)

Run this check on the new ASS files of both tracks before you rebuild an episode
with changed sign captions. Build the ASS to a scratch folder first.

- The model is a check, not a source of values. Take values from a pixel
  measurement. When the two disagree, look at the frame.
- Do not tell the model the expected value, and do not ask it "is this centred?".
  Ask it to box the text, and compare in code.
- One read of the full width is only good to tens of pixels. The script reads each
  end of the caption again in zoomed windows, and two windows must agree.
- Some captions have two Japanese lines. The script uses the extent of both.
- `unread` is not a pass. Look at the frame.
- It checks centre-anchored cues in the lower half of the picture only. Use
  `title_align.py` and `card_timing.py` for title cards.

## Dialogue lift (`retime_subs.lift_dialogue_over_signs`)

The function runs automatically after the overrides on ASS/SSA files. Pass
`--no-lift` (or set the manifest column `subs_lift` to `0`) to skip it for one
episode. The group uses this option when it wants hardcoded title text covered
instead (current policy, all episodes).

With `--no-lift`, `retime_subs.strip_dialogue_top_alignment` runs first:
dialogue that the source raised goes back to the bottom. A dialogue cue is raised
when it has top alignment (`\an7`/`\an8`/`\an9`, legacy `\a5`-`\a7`) and no
`\pos`/`\move`, or when its `\pos`/`\move` y or its MarginV puts it above 70%
of the frame height (`RAISED_FRAC`). The function strips the alignment, the
position and the MarginV, so a later `pos` override is the bottom of the text.
Lower positioned dialogue, the next-episode cards and non-dialogue styles (sign
cards, credits) keep their placement. A line that comes down can touch the white
caption: run `sign_collisions.py --dialogue-overlap` (visual-merge rule). The log line is `reverted N dialogue cues from source
top alignment to bottom`. Then `retime_subs.raise_dialogue_layer` runs. Every
dialogue cue that overlaps a lower-half non-dialogue cue in time gets `Layer` =
max overlapping other Layer + 1 (only the Layer field changes). As a result,
yellow dialogue draws over the white card instead of under it. Note that this
removes the same-layer collision stacking of libass for those cues. Make sure
that the rendered result is correct. It also cannot make a full line that sits
inside a big card readable (see `sign_collisions.py --dialogue-overlap`).

## Visual-merge rule (standing, 2026-12-26)

A merge is dialogue ink that touches the ink of another **subtitle cue** (a
sign/card `mactitle`, `smallfont` or any other ASS cue).
`sign_collisions.py --dialogue-overlap` measures it (`overlap > 0`). Text
burned into the video is part of the plain frame and is not a merge. Covering
it is intended (reviewer request).

Fix a merge without waiting for per-cue approval, and report the fixed
timestamps. The fix is a per-cue `def2` `pos` override that moves the dialogue
block directly above the other subtitle cue. Find the lowest y whose rendered
dialogue mask does not intersect the other-cue mask. Then rebuild and re-run
`--dialogue-overlap`. Expect 0 mask intersections, and tell the user which
timestamps to check.

Other override kinds (sign timing, nowrap) still need approval. When you
review with vision, ignore anything present in the plain panel. Ask only about
the added subtitle cues.

## Title-card sync rule (standing, 2026-12-27)

Every subtitle cue that translates a burned-in title card must be timed to the
card on **both** subtitle tracks. A title card is the series title style
`seriestitle`, an episode title, or a next-episode title. Get the start and the
end from the picture with the rule 5 method: a frame-level scan and vision.
Use the midpoint of last-absent and first-visible for the start, and of
last-visible and first-absent for the end. Use 0.1 s contact sheets when
frames are ambiguous.

A quick alternative for episode-title cards: take the title block bbox from
`title_align.text_blocks` at the cue midpoint (pad 6 px), decode with
`-copyts` so PTS is absolute, count pixels with luma >= 200 (2 px step), and
call a frame present when count >= 300. The midpoints of the same
last-absent/first-present frames are the edges.

The `\fad` of the cue starts at zero opacity, so do not shift `start` back by
the fade length. Apply the times as `start`/`end` in the override JSON of each
track (`old_start` = the post-plan cue time, not the raw source time).
Regenerate from the raw ASS plus the overrides and remux. Never hand-edit the
synced ASS. For each new episode, look for a title card in the opening. If
there is no card, leave the cue dropped.

The sign detector defaults to `--style mactitle`. For a title card, run it with
`--style seriestitle`, the vision probe, or both. Sign-timing approval (rule 4
in `PROJECT_RULES.md`) still applies unless the user explicitly asks for the
fix.

## Card timing scan (`card_timing.py`, 2026-12-28)

One shared scanner for episode-title, preview, ED-credit and next-episode
cards. Agents run this script; they do not write their own probe (five
private scanners gave five onset definitions and `method_disagreement`).

    uv run python card_timing.py --manifest local/ep00N.tsv \
        [--out local/ep00N_card_proposals.json] [--sheets local] \
        [--work work] [--kinds title,ed,preview,next] \
        [--win 3.0] [--thr 175] [--min-t 1180]

    # zero-pad the manifest path: printf 'local/ep%03d.tsv' N
    # (a loop over local/ep00$n.tsv makes local/ep0010.tsv and crashes at ep10)

It reads `work/epNNN/subtitles.ass` (sub1) and `subtitles2.ass` (sub2) — the
manifest `subs`/`subs2` columns are raw source ASS on the pre-sync timeline —
and the per-track override JSON for `old_start`. Writes the proposals JSON and
optional contact sheets; never touches override JSONs, ASS files or muxes.

Method (native rate, `-copyts` absolute PTS):
- ref frame: middle of the run of frames (2 fps sampling) whose text-block area
  is >= 95 % of the window maximum (`title_align.text_blocks`, thr 175,
  blocks 8..160 px tall, >= 25 wide, <= 90000 px2).
- mask: temporal median over `t_ref +-0.25 s` -> text blocks -> luma >= 175
  inside the blocks, dilated 2 px; ring = dilate 9 px - mask; crop to even
  pixels (yuv420p silently shrinks an odd crop width, which misaligns the
  rawvideo frames).
- score: `mean(luma[mask]) - mean(luma[ring])` for every frame of the window.
- contrast: median score near `t_ref` minus the 5th percentile of the window.
  visible: `q = (score - base) / contrast >= max(0.10, 4 * noise / contrast)`,
  noise = 1.4826 * MAD of the absent frames (q < 0.5) about their own median.
- onset: midpoint of the last absent and first visible frame; offset: midpoint
  of the last visible and first absent frame (rule 5 convention). `t50` is
  reported for information.
- Cards are clustered per track (overlapping cues: multi-line credits) and the
  clusters of both tracks merged by overlap so one burned card gets one
  measurement and both tracks share the numbers. ED cards are matched in
  sequence order (the ref search starts at the previous ED card's offset), not
  by nearest time — ep1 ED cues run up to 2.5 s early against 5.27 s card
  spacing. The sequence cursor (`ed_cursor`) only advances from a clean
  (high/medium) row: a low span_mismatch overrun must not push the next card's
  search past that card (ep5 off-by-one, ep8/ep10 wrong card). The search start
  is not clamped to the cue start - the previous card legitimately ends after
  the next cue starts (cross-dissolve).

Contact sheets (`--sheets`) are written for every non-high row and for any
high row that would move a cue by |d| > 0.05 s (`moves_cue`); cells at or past
EOF are dropped (`sheet_times(meas, dur)` — ffmpeg exits 0 without a frame
past EOF and the sheet build crashes).

Confidence: `high` clean edges, no flags — a next-episode card that runs to the
end of the file carries `eof_bounded` and keeps its confidence (bounded by EOF,
not a window edge); `medium` fade (`t50 - onset > 0.15 s`); `low` `window_edge`
or `span_mismatch` (cue window much shorter/longer than the measured card)
or `overlapping_card` (another kind of card is on screen at the same time);
`none` `low_contrast` / `no_ref` / `no_mask`. ED credit cards cross-dissolve
without a dark gap, so the mask walk can run into the next card: those rows
carry `span_mismatch`/`window_edge` — read the contact sheet, do not treat them
as a clean number.

Not measured at all: sub2-only staff credit overlays (`Translation: …`,
`Time Editing: …`, `Additional Editing: …`) — `smallfont` cues anchored at the
top of the frame (`pos` y below 10 % of PlayResY, y ≈ 27–58 on 1080). They are
not burned into the picture: classified `credit`, not in `KINDS`, so they get
no records.

Output: one record per cue per track — `track` (`sub1`/`sub2`), `kind`
(`title`/`ed`/`preview`/`next`), `style`, `old_start`, `text_plain`,
`cur_start`, `cur_end`, `meas_onset`, `meas_t50`, `meas_offset`,
`proposed_start`, `proposed_end`, `d_start`, `d_end`, `confidence`, `flags`,
`roi`. Proposals only: applying a row is an override edit and still needs the
user's yes/no with the sheet in front of them.

## Dialogue-overlap scan (`sign_collisions.py --dialogue-overlap`)

The scan finds dialogue that shares screen pixels with another subtitle cue,
for example a `mactitle` card. It finds pairs by time overlap (>0.05 s) and
samples them at start+0.1, middle and end-0.1 of the overlap. The script
renders each frame with the "alpha trick". Every cue except the dialogue group
gets `{\alpha&HFF&}` prepended, and every cue except the other group gets the
same prefix. In this way, the measurement uses the real stacked layout.

`overlap` = dilated-mask intersection (2 px). `occluded` = pixels of the
dialogue mask where the full render looks more like the other-only render than
the dialogue-only render. It is 0 once the Layer of the dialogue is above the
card.

`--crops DIR` writes side-by-side crops for every hit. Every hit is a merge
under the visual-merge rule above. Fix it with a `def2` `pos` override. Do not
triage hits with vision. The earlier vision-triage step was superseded on
2026-12-26.

- Dialogue is the `def2` style. The scan treats everything else as "bottom
  text" only when it renders in the lower half. That condition applies when
  the `\pos`/`\move` y is at or below half of `PlayResY`. It also applies when
  the cue has an inline `\an1`-`\an3` or legacy `\a1`-`\a3`. A style whose
  Alignment is 1-3 also counts (default 2 when unknown).
- Trigger: **any positive overlap** (strictly greater than 0). Touching
  endpoints do not count.
- For unpositioned dialogue, prepend `{\an8}`.
- For dialogue that is already positioned (any `\an`, legacy `\a`, `\pos(`,
  `\move(`) needs the steps below only if it renders in the lower half.
  Strip its `\pos`/`\move`/`\an`/legacy `\a` tags and keep the other overrides.
  Set its MarginL/R/V fields to zero and prepend `{\an8}`. Upper-half
  positioned dialogue is left alone. The scan never changes the trigger cues
  themselves.
- Read these log lines every time: `moved N cues to top (any overlap with bottom
  text)`, per-cue `[style] trigger text: dialogue`, `repositioned (stripped
  \a6)` and `also overlaps top text: ...`. The last line is a check: a lifted
  cue can now collide with top-positioned picture text. Use vision to make
  sure that it does not collide.

## Burned-in picture text (`pos` overrides)

Text baked into the video has no ASS cue, so the lift rule cannot see it. A
sign can sit on top of the text. `sign_collisions.py` screens for that and
finds a new y:

```
# audit every cue of a style
uv run python sign_collisions.py VIDEO ASS \
    --fonts FONTS_DIR [--json OUT] [--crops DIR]

# test candidate y values for one cue (pick by text and/or --at time)
uv run python sign_collisions.py VIDEO ASS \
    --fonts FONTS_DIR --cue "Planet Example" --at 299 --try-y 1050,1060,1072
```

The script renders each cue at up to three points (start+0.3, mid, end-0.3),
without and with the subtitles. Subtitle mask = pixels where the frames differ
(per-channel sum > 60). Burned-in candidates = near-white pixels (all channels
> 195) in the lower half of the plain frame. The intersection is the collision
count.

The mask is the whole overlay that is visible at that timestamp (dialogue and
other cues included). The sampling is a heuristic: bright artwork (hair,
uniforms, tablecloths, stars) produces hits too. Dim or coloured burned-in text
can go missing, and a zero count is a hint, not proof. Make sure that every hit
looks correct across the whole cue interval, including clipping.

1. Run the audit and collect the cues with `coll > 0` and the cues with
   `clipped=yes`. `--crops DIR` writes plain|subtitled bottom-band strips, and
   the crop set includes them. Fix clipping first (see "Fitting inside the
   frame"). Run the audit once per subtitle track. Each ASS has its own text
   and wrapping, so a clean result on one track says nothing about the other
   track. A two-track episode had a clipped cue only on the track with the
   longer sign text.
2. **Use vision to examine every hit.** Only hidden caption text is a real
   collision.
3. Use `--try-y y1,y2,...` to find a y with collision 0. `--cue`/`--at` must
   select exactly one cue. `--x` defaults to the cue's own `\pos` x, or
   PlayResX / 2 without one. Prefer a position
   below the burned caption (gap of a few px). If there is no room below,
   place the cue above the top row of the caption. Keep a small margin from the
   frame edge.
4. Add `"pos": [x, y]` to the override entry of the sign and rebuild. Produce a
   before/after crop sheet for the user to check.

## Backups and rollback

- Old mux: `<name>.multi.mkv.prev`, `.prev2`, … (one per remux).
- Old synced ASS: `*.synced.nosigns.ass` (before sign overrides),
  `*.synced.old01.ass`, `old02.ass` (before later passes).
- Old manifest with the previous column count: `local/epNNN.tsv.bak16`.
- Delete backups only after the user approves.

## Tooling notes

- Run Python scripts in the project environment: `uv run python SCRIPT`. The
  environment has `numpy`, `scipy` and `pillow`. Add the whisper extra with
  `uv sync --extra whisper`.
- For unit tests, run `uv run python -m unittest discover -s tests`.
- Run Whisper scripts with `./bin/python-whisper SCRIPT`. It sets
  `LD_LIBRARY_PATH` for the CUDA libraries. `./verify_subs.sh` is the wrapper
  for `verify_subs.py`.
- Long jobs (streamhash over a 3 GB file, remux) run in the background. Do not
  wait for them in a foreground call.
- In `cmd | tee log`, the shell exit status is the status of `tee`, not of
  `cmd`.
- The repo commits the collision audit as `sign_collisions.py`. It does the
  audit and `--try-y`, and it includes the `clipped` edge check.
  `contact_sheet.py` does the frame tiling for timing review (window mode and
  `--edge` mode). It needs Pillow. The remaining one-off review helpers
  (per-episode crop sheets) live in `~/.hermes/cache/scratch` and are
  ephemeral.
