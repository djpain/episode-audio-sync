# Tests and checks

There are two kinds:

- **Checks on an episode** run in the pipeline. They stop an episode that is not
  correct.
- **Tests of the code** run on synthetic data. Run them after each change.

## Checks on an episode

### Audio (`verify_sync.py`)

`verify_sync.py` compares each synced FLAC with the target audio in windows
across the episode. It skips windows near joins (0.3 s on each side). A track
passes when all of these conditions are true:

- At least 50 % of the windows have a reliable correlation, and there are at
  least 30 such windows.
- The median absolute lag is at most 5 ms.
- The 95th percentile absolute lag is at most 20 ms.
- The largest absolute lag is at most 60 ms.

A plan with `"timed_from": "LABEL"` is compared with that synced track, not with
the target audio. Use it for a second mix from the same source, for example a
5.1 track that takes its timing from the stereo track.

On failure, the script prints `NEEDS_REVIEW` and does not mux. The details are
in `work/epNNN/verify.json` and `work/epNNN/fix_*/refine.txt`.

### Subtitle timing (`verify_subs.py`)

`verify_subs.py` (run through `verify_subs.sh`) transcribes the episode audio
with a local Whisper model and reports how dialogue cue starts line up with
speech onsets. By itself it is a report. With `--gate` it exits 1 when the
dialogue is offset, drifts or jumps against the speech. `sync-episodes.sh` runs
that on each ASS/SSA track before the mux. A track that fails, or that cannot be
checked (no whisper extra and no cached `whisper.json`), gives `NEEDS_REVIEW`.

Set up the whisper extra once. It downloads the Whisper model to the Hugging
Face cache:

```
uv sync --extra whisper
```

Run:

```
./verify_subs.sh --audio work/ep002/fix_src2_dts_2ch/synced.flac \
  --subs work/ep002/subtitles.ass --style def2 \
  --cache work/ep002/whisper.json --exclude 1242.278-1333.778 \
  --sections "PartA:0-605.728,PartB:605.728-1242.278,NEP:1333.778-1353.686" \
  --report work/ep002/subtitle_verify_sub2.json
```

The script caches the transcript with the audio SHA-256 and model name. The
script matches a cue start to the nearest utterance onset within 1.5 s. The
onset is a word start after at least 0.3 s of silence, or a VAD segment
start. Offset = cue start - onset:
negative means the cue starts before the speech. The report also lists
unmatched cues and Whisper speech of 1 s or longer with no cue.

Read the numbers against a known-good episode rather than as a pass/fail test.
For example, the accepted ep1 sub2 subtitles give median +180 ms and
p90 |offset| 510 ms. Word timestamps are about ±100-200 ms and English/Japanese
line breaks differ, so outliers of a few hundred ms are normal.

### If the `sync` stage stops

If the `sync` stage fails, read `work/epNNN/out_*.log`. AutoSync blocks export
in some cases:

- A source section has no usable audio at the edges. AutoSync reports
  "reference fallback needed".
- There is an unresolved cut or a backward source join (replay risk).

Do not lower the check thresholds. Review the reported intervals and correct
the source files or the plan.

### Checks by eye

These scripts give a report or pictures. Look at the result yourself:

| Script | Finds |
|---|---|
| `sign_collisions.py` | captions at the frame edge or over burned-in text; with `--dialogue-overlap`, dialogue that touches a caption |
| `sign_overrides.py` | captions that are not on screen together with their burned-in text |
| `caption_vlm_check.py` | captions whose position or times a vision model does not agree with |
| `contact_sheet.py`, `visual_check.py` | nothing by themselves: they make the pictures and clips to look at |

`README.md` describes how to run them.

## Tests of the code

Run all tests with one of these commands:

```
uv run python -m unittest discover -s tests
.venv/bin/python -m pytest tests -q
```

273 tests pass (2026-12-30).

| File in `tests/` | Covers |
|---|---|
| `test_env.py` | project Python, wrappers, environment variables, declared packages |
| `test_pipeline_subs.py` | `sync-episodes.sh`: `--only`, the `subs` stage, plans and overrides, marker invalidation, a failed final rename |
| `test_bit_depth.py` | 16-bit and 24-bit detection, lossy sources, a file that cannot be decoded |
| `test_refine_plan.py` | constant lag, speed drift, split, a source that starts late or ends early |
| `test_silent_gaps.py` | a gap in a synced track is silent and the timing stays the same |
| `test_verify_sync.py` | a track that ends early fails; a track with `timed_from` is compared with that track |
| `test_chapters.py` | point mapping, clamping, snapping in removed material, ffmetadata output |
| `test_retime_subs.py` | cue mapping, cues that go on after a cut or end with the video, overrides, dialogue placement and Layer, title cards, reading time, SRT and ASS preservation |
| `test_fonts.py` | font families of styles and `\fn`, folder order, missing families, italic faces |
| `test_fit_subs.py` | linear fit, chapter shifts, onset filter, baseline shift |
| `test_song_overrides.py` | lag fit, time mapping, cue pairing |
| `test_verify_subs.py` | speech onsets, matching, the `--gate` limits, transcript cache |
| `test_sign_overrides.py` | caption events, windows, fades, caption centre, apply-check |
| `test_sign_collisions.py` | overlap masks, frame-edge clipping, position rewrite, dialogue overlap |
| `test_card_timing.py` | card kinds, edges, fades, grouping |
| `test_title_align.py` | text blocks, scaling, kept y anchor, title cards in the dialogue style |
| `test_caption_vlm_check.py` | model replies, position and time verdicts, unreadable captions |
| `test_contact_sheet.py`, `test_visual_check.py` | sheet times and clip contents |

### When you change the code

1. Write a test that fails in the same way as the episode did.
2. Make sure that it fails without the change. A test that passes without the
   change proves nothing.
3. Make the change and run all tests.
4. Do not lower a limit of a check to make an episode pass.

### Smoke test

`tests/make_smoke_slice.sh` builds short slices from three files for a smoke
test. On the test slice, all stages passed. The output had 6 streams: 1 video
stream, 4 audio streams and 1 subtitle stream. The measured lag was:

| Track | Median | 95th percentile | Maximum |
|---|---|---|---|
| Source 1 | 3.06 ms | 7.0 ms | 9.12 ms |
| Source 2 DTS 2.0 | 2.0 ms | 6.5 ms | 10.0 ms |
| Source 2 TrueHD 5.1 | 2.0 ms | 6.0 ms | 8.0 ms |

The smoke test used a synthetic subtitle file. It kept 3 cues, dropped 1 cue
inside a removed section and clipped 1 cue at a join.
