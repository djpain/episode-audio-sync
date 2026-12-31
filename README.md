# Episode audio sync

This project adds audio tracks and subtitles from other releases to a target
video episode. It uses the AutoSync engine to find the timing differences. It
copies the target video and keeps it unchanged.

See `HANDOFF.md` for operator notes: environments, which stage markers to
clear for a partial rerun, subtitle-fitting limits and current episode state.
See `docs/SUBTITLE_RULES.md` for the subtitle rules that apply across episodes
(override schema, sign timing, dialogue lift, burn-in text placement).
See `docs/TESTS.md` for the checks on an episode and the tests of the code.

## How it works

For each episode, the script runs these stages in order:

1. `probe`: selects the source audio streams.
2. `extract`: copies the target audio stream and converts each source stream to FLAC.
3. `sync`: runs `autosync --audio-only` against the target audio.
4. `refine`: measures the remaining timing error against the target audio.
   Then the script corrects the plan and renders a new FLAC file. A gap in the
   source audio is silent; the script never copies target audio into it.
5. `verify`: compares each synced FLAC with the target audio.
   On failure, the episode stops with `NEEDS_REVIEW`.
6. `subs`: retimes an optional subtitle file to the target timeline. The
   subtitle can also come from a video file that has one text subtitle stream.
   This stage also copies an optional second subtitle and finds the fonts that
   the subtitles need.
7. `chapters`: retimes the chapters of one source file to the target timeline.
8. `mux`: copies the target video, the audio tracks, the subtitles, the fonts
   and the chapters into a new MKV file. The mux adds a cover image only when
   `cover_from` is set (leave it empty for no cover).

The script writes a stage marker in `work/epNNN/` after each stage. A new run
continues from the first missing marker.

At the end of `extract`, `bit_depth.py` decides each track's render depth from
`streams.tsv` and the extracts. The script marks a track 16-bit when its
original source stream is lossy (AAC, AC3, MP3, Opus, Vorbis, plain DTS).
Decoded lossy audio has no precision below 16 bits. The script also marks a
track 16-bit when its extract's low byte is always zero and the target audio
is 16-bit aligned.

Marked tracks pass `--bit-depth 16` to AutoSync on their `sync` and `refine`
renders. Those renders write a 16-bit FLAC with triangular dither instead of
24-bit. Tracks that use the low byte, tracks with a 24-bit target, and tracks
with no scan result stay 24-bit. The script writes the decision to
`work/epNNN/bit_depth.tsv`.

## Requirements

- FFmpeg 8 or later, with `ffprobe`.
- MKVToolNix, with `mkvmerge` and `mkvextract`, to write the output file.
- fontconfig, with `fc-scan`, to find the fonts named by subtitles.
- uv, to make the Python environment.
- Python 3.12. uv installs it when it is missing.
- An NVIDIA GPU for the optional Whisper tools.

The project uses one Python environment, `.venv`, which uv makes. The base
packages are `numpy`, `scipy` and `pillow`. The optional `whisper` extra adds
`faster-whisper` and the NVIDIA CUDA libraries.

The AutoSync engine is a git submodule at `vendor/autosync`. It is the fork
https://github.com/djpain/AutoSync at commit `f111e66` (branch `feat/bit-depth`).
That commit adds the `--bit-depth` option. Upstream
https://github.com/EVA0111/AutoSync at `b7f7f6d` does not have the option.

To use other paths, set these environment variables:

- `AUTOSYNC_PY`: path to the project Python.
- `AUTOSYNC_BIN`: path to the autosync wrapper.
- `AUTOSYNC_DIR`: path to another AutoSync checkout. Default: `vendor/autosync`.
- `WORK`: path to the work folder.

## Set up

1. Install uv.

```
curl -LsSf https://astral.sh/uv/install.sh | sh
```

2. Install FFmpeg, MKVToolNix and fontconfig with your system package manager.

3. Clone this project with the AutoSync submodule and copy the example
   manifest.

```
git clone --recurse-submodules https://github.com/djpain/episode-audio-sync.git episode-audio-sync
cd episode-audio-sync
cp episodes.tsv.example episodes.tsv
```

If you already have the clone without the submodule, run
`git submodule update --init --recursive`.

4. Make the Python environment.

```
uv sync
```

5. For the optional Whisper tools, install the whisper extra.

```
uv sync --extra whisper
```

6. Edit `episodes.tsv` and add the file paths for each episode.

7. Make sure that the tools run.

```
./bin/autosync --help
uv run python -m unittest discover -s tests
```

## Manifest

A manifest is a tab-separated text file with a header row. Each row is one
episode. The columns are:

| Column | Meaning |
|---|---|
| `ep` | Episode number, 3 digits. |
| `target` | The video file to sync to. |
| `src1` | First source file. Leave empty to skip. |
| `src2` | Second source file. Leave empty to skip. |
| `out` | Output file. Leave empty for `<target folder>/Ep<ep>_merged.mkv`. |
| `subs` | Subtitle file, or a video file with one embedded text subtitle stream. Leave empty to skip. |
| `subs_ref` | Source that the subtitle file is timed to: `src1`, `src2` or `target`. Default: `src1`. |
| `sync_args` | Optional extra AutoSync flags for this episode. Example: `--reference-fallback`, which allows gaps; a gap is rendered as silence, never as target audio. Leave empty to skip. |
| `chapters_from` | Source whose chapters are retimed to the target timeline: `src1` or `src2`. Leave empty to keep the target chapters. |
| `subs2` | Optional second subtitle file, already timed to the target. The script copies it unchanged. Leave empty to skip. |
| `subs2_title` | Title of the second subtitle stream. Default: the file name. |
| `audio_order` | Optional comma list of output audio tracks: `target`, a stream label or a label prefix. Example: `src1,target,src2`. Leave empty for `target` then all synced tracks. |
| `audio_titles` | Optional semicolon list of title changes: `token=title`. A token is `target` or a stream label. |
| `cover_from` | Optional cover image: `target`, `src1`, `src2` or an image path. A media file gives its attached picture. Leave empty for no cover image (the current episodes ship without one). |
| `font_dirs` | Optional colon list of folders with extra fonts for the subtitles. |
| `subs_title` | Optional title of the first subtitle stream. Default: the source title tag or the file name. |
| `subs_plan` | Optional plan JSON used to retime `subs` and `subs2` from their source timeline. When empty, `subs` uses the copy or `subs_ref` plan as before and `subs2` is copied. |
| `subs_overrides` | Optional colon list of `retime_subs.py --overrides` JSON files for `subs`. Needs `subs_plan` unless `subs_ref` is not `target`. |
| `subs2_overrides` | Optional colon list of `retime_subs.py --overrides` JSON files for `subs2`. Needs `subs_plan`. With `subs2_overrides` set, `subs2` is retimed instead of copied. |
| `subs_lift` | Optional `0` to skip the bottom-text dialogue lift for this episode (`retime_subs.py --no-lift`). Empty or `1` keeps the lift. |
| `dialogue_styles` | Optional comma/space list of ASS style names that are dialogue: the speech check and `audit.py` use it, and `audit.py` checks for lines the source file had on screen longer and repeated lines in it. Default `def2`. |
| `caption_styles` | Optional comma/space list of ASS style names that are captions or cards (edge check). Default: every style that is not a `dialogue` style. |

The trailing columns are optional (a 22nd `caption_styles` column exists too). An
old manifest with nine columns still works. Relative paths are relative to the
manifest folder. The script uses Python to parse the manifest, so empty
columns stay empty.

Example (`episodes.tsv.example`):

```
ep	target	src1	src2	out	subs	subs_ref	sync_args	chapters_from	subs2	subs2_title	audio_order	audio_titles	cover_from	font_dirs	subs_title	subs_plan	subs_overrides	subs2_overrides
001	target.mkv	source1.mkv	source2.mkv	out/Ep001_merged.mkv	subs/Ep001.srt	src1	--reference-fallback	src1	subs/Ep001-alt.ass	Second subtitle	src1,target,src2	target=Original audio;src2_dts_2ch=FLAC 2ch (from DTS-HD MA 16bit)	src1	fonts	First subtitle	plans/Ep001_plan.json	subs/Ep001_overrides.json	subs/Ep001-alt_overrides.json
```

### Make a draft manifest

`discover.py` makes draft rows from a folder of files. It has no built-in file
patterns. Give one regular expression for each column. Each expression must
contain a named group `(?P<ep>...)` for the episode number.

```
./sync-episodes.sh discover --dir media \
  --target 'MY_TARGET_PATTERN' --src1 'MY_SOURCE1_PATTERN' \
  --src2 'MY_SOURCE2_PATTERN' --subs 'MY_SUBS_PATTERN' > episodes.tsv
```

The script matches the patterns against file names. A column is empty when no
file matches or when more than one file matches. Make sure that each row is
correct before you run the script. Keep your own file patterns in a local file
that is not in this repository.

## Run

1. Make sure that the manifest is correct. This command does not run the job:

```
./sync-episodes.sh --manifest episodes.tsv --dry-run
```

2. Run one episode:

```
./sync-episodes.sh --manifest episodes.tsv --only 1
```

3. To stop before the mux:

```
./sync-episodes.sh --manifest episodes.tsv --only 1 --stop-after verify
```

4. Read `work/ep001/verify.json` and `work/ep001/run.log`. `docs/TESTS.md` gives
   the limits, and says what to do when an episode stops.

Other options:

- `--stop-after STAGE`: stop after `probe`, `extract`, `sync`, `refine`,
  `verify`, `subs`, `chapters` or `mux`.
- `--only 18,21`: run only these episodes.
- `--force`: remove stage markers and generated audio and plans before a run.
- `--help`: show the usage text.

## Audit

`audit.py` runs every check on one finished file and changes nothing. `sync-episodes.sh audit EP` does the same from the command line; the mux stage writes `work/epNNN/mux.json` (the streams, titles and chapters it meant to write) and the audit compares the finished file with that record, with the target and with the manifest row.

```
./sync-episodes.sh --manifest episodes.tsv audit 1
uv run python audit.py --manifest episodes.tsv --work work EP OUT.mkv
```

Results, one line per check:

- `ok`: the check passed.
- `FAIL`: a fault. Exit code 1.
- `LOOK`: worth a look or an ear, not a fault by itself.
- `known`: accepted on purpose. One line per finding in `--known FILE`: episode, part of the message, reason.
- `skip`: a check could not run because an input or tool is missing. Never counted as passed: `INCOMPLETE`, exit code 2.

The sync checks need the work folder (`fix_<label>/synced.flac`, `fix_<label>/plan.json`); without them they are `skip`, not `ok`. The checks are listed in `docs/TESTS.md`.

### Speech check and Whisper

The speech check (`verify_subs.py --gate`) needs a transcript. Two ways to get one:

- Install the extra once: `uv sync --extra whisper` (adds `faster-whisper` and, on Linux x86_64, the NVIDIA CUDA libraries). Run through `./bin/python-whisper SCRIPT ...` if the CUDA path is needed, or through the project Python directly.
- Or reuse an existing cache file `work/epNNN/whisper.json`; no Whisper install is needed then (the project Python is enough).

There is no separate command to make the cache. The first gate run for an episode transcribes `work/epNNN/target_audio.mka` and writes `work/epNNN/whisper.json`; later runs reuse it. The cache holds the audio SHA-256 and the model name, so a rebuilt audio track or a different `--model` transcribes again by itself. To fill the cache before a long run, run the gate once on a subtitle file, or:

```
./bin/python-whisper -c "import sys, verify_subs as v; v.load_or_transcribe(sys.argv[1], sys.argv[2], 'large-v3', language='ja')" work/ep001/target_audio.mka work/ep001/whisper.json
```

Options of the gate (and of `audit.py`, which passes them on):

- `--language` (default `ja`): the spoken language of the transcript.
- `--model` (default `large-v3`), `--device` (`cuda` or `cpu`, default `cuda`), `--compute-type` (default `float16`; for CPU use e.g. `int8` or `float32`).
- `sync-episodes.sh` reads `WHISPER_LANGUAGE`, `WHISPER_DEVICE` and `WHISPER_COMPUTE` for its gate run.
- CPU-only machines work with `--device cpu`, slower. A large model download is a few GB and a full episode takes minutes on CPU; measure on your own machine.

If neither the extra nor a cache is present, the audit prints `skip` with this remedy and the run ends `INCOMPLETE`.

## Subtitles

The `subs` column is optional. The subtitle file must be timed to one source.
Set `subs_ref` to that source: `src1`, `src2` or `target`. If it is `target`,
the script copies the subtitle file unchanged. The default is `src1`.

`subs` can be a subtitle file (`.srt`, `.ass`, `.ssa`) or another file with
one embedded text subtitle stream. For an embedded stream, `extract_subs.py`
copies only the subtitle stream to the work folder and saves its font
attachments. If the file has more than one subtitle stream, the stage stops
with an error. Bitmap subtitle streams are not supported.

The `subs` stage runs `retime_subs.py` with the refined plan for that source
(`work/epNNN/fix_<label>/plan.json`). It maps each cue start and end from the
source timeline to the target timeline. It handles removed source sections in
these ways:

- If a cue starts or ends inside removed material, the script clips the cue at
  the join.
- If a cue is fully inside removed material, the script drops the cue.
- If a cue starts before removed material and ends after it, the cue goes on
  after the join, because the line is still spoken there. If more than 2 s was
  removed, the cue ends at the join (log line `clipped: crosses source cut`).
- If the end of the video cuts a cue off and less than 0.5 s of it is left, the
  script drops the cue.
- After mapping, the script calculates the reading time of each dialogue cue.
  The script flags a cue in three cases. The cue is on screen for less than
  1.0 s. The cue is faster than 20 characters per second. The cue is more
  than 0.15 s shorter than its source (`short`, `fast`, `shrunk`). The flags
  are report only and the script prints them in `work/epNNN/subs.log`. They
  never change timings. `shrunk` points at a cut in the mapping.

Supported input formats are `.srt`, `.ass` and `.ssa`. The `subs` stage keeps
the format. For `.ass` and `.ssa`, it changes the Start and End fields of
`Dialogue:` lines.

After the script applies the overrides, it also prepends `{\an8}` to a `def2`
dialogue cue when the cue overlaps any bottom text. To skip this, use
`subs_lift=0` / `--no-lift`. That option instead strips source-authored top
alignment from dialogue cues without a `\pos`/`\move` (`\an7`/`\an8`/`\an9`,
legacy `\a5`-`\a7`), so dialogue renders at the bottom, and then raises the
dialogue Layer above every lower-half cue that it overlaps. Bottom text is any
other cue that the script draws in the lower half of the frame (`\pos`/`\move`
y at or below half of `PlayResY`, an inline `\an1`-`\an3`/`\a1`-`\a3`, or a
bottom-aligned style). Any positive overlap counts.

Before the script adds the `{\an8}`, it strips `\pos`/`\move`/`\an`/legacy `\a`
tags from dialogue that is already in the lower half. It also zeroes the
margin fields. Dialogue in the upper half keeps its placement. The script
never changes sign cues themselves. The log flags a lifted cue that also
overlaps top-positioned text. All other lines stay byte-for-byte the same.

The mux copies the source subtitle stream's own title and language tags when
it has them. Otherwise it uses the subtitle file name and `eng`. The first
subtitle stream has default disposition.

Set `subs2` to add a second subtitle file. It must already be timed to the
target. The script copies it unchanged. Use `subs2_title` for its title
(default: the file name). If it is a copied ASS file with a `Video File:` line
in `[Aegisub Project Garbage]`, the name must be the target file name. When it
is not, the episode stops with `NEEDS_REVIEW`. A `subs2` retimed through
`subs_plan` does not get this check: it is timed to the target by the plan, and
a raw source file keeps the subber's own Video File header.

### Sign overrides in the pipeline

The three trailing columns make the `subs` stage retime raw source subtitle
files and apply override files itself:

- `subs_plan` is a plan JSON. When this column is set, the script treats
  `subs` and `subs2` as raw source-timeline files. It retimes both through
  `retime_subs.py` with that plan, even when `subs_ref` is `target`. The
  script no longer copies `subs2`.
- `subs_overrides` and `subs2_overrides` are colon lists of override JSON files
  (the `--overrides` format from `retime_subs.py`). One list entry for each
  file. Repeat `--overrides` in order.
- `subs_lift` = `0` passes `--no-lift` to both retime calls. Dialogue stays at
  the bottom: the script prepends no `{\an8}`, strips source-authored top
  alignment from dialogue without a `\pos`, and keeps positional tags. The
  script raises the Layer of every dialogue cue that overlaps lower-half text
  above it, so the yellow dialogue draws on top of the sign/translation.
- If `subs_overrides` is set and `subs_plan` is empty, `subs` uses the existing
  `subs_ref` plan (`fix_<label>/plan.json`). That needs `subs_ref` to be a
  source, not `target`. `subs2_overrides` always needs `subs_plan`.
- Leave the columns empty to keep the copy behaviour. A missing plan or
  override file stops the `subs` stage with a log line and writes no subtitle
  output.
- When any of these columns is set and any input (subtitle source, plan or
  override) is newer than `.subs.done`, the next run removes `.subs.done` and
  `.mux.done` and redoes the subs and mux stages. The timestamp check does not
  detect a switch to an older file or the removal of an override. In that
  case, remove the markers by hand.

### Sign timing detector (sign_overrides.py)

`sign_overrides.py` finds when a burned-in sign is actually on screen and
writes timing overrides for its `mactitle` cue. Run it with the project Python:

```
uv run python sign_overrides.py VIDEO ASS \
    --out DRAFT.json [--cache CACHE.json] [--report REPORT.json] [--apply-check]
```

`ASS` is the post-plan, pre-override synced subtitle. The detector compares
each cue's window against bright picture activity in the video and emits
`accept` or `review` verdicts. It writes only clean `accept` rows. Shifts below
`--min-shift` (default 0.08 s) stay at base times.

For an `accept` row the draft also carries a `pos` entry (Japanese-text
alignment rule, 2026-12-27, `docs/SUBTITLE_RULES.md`): x = the centre of the
Japanese row of the caption (`signs_detect` `cx`, scaled from the 720-wide
detector to PlayResX), y = the cue's current anchor (its `\pos`, else the style's bottom
anchor `PlayResY - MarginV`). A `pos`-only entry is written when the timing
shift is within `--min-shift` but the x is more than 4 px off centre. When the
script cannot measure the centre it writes no x and prints `x not measured`: look
at the frame. A cache from an older version has no `cx` and is detected again.
`title_align.py VIDEO ASS --out FILE` does the same for title cards
(`Karaoke Translation op`, the series-title style, a `TITLE:` name, a top-half `mactitle`
title, a white top-aligned cue in the dialogue style, the preview card): it measures the row-block bbox of the burned
Japanese block on the plain frame at the cue midpoint.

Use your eye on every other row, with `contact_sheet.py` or a 0.1 s edge
sheet. Never point `--out` at an existing draft. A rerun overwrites
vision-edited values. Write a new draft and diff. See `docs/SUBTITLE_RULES.md`
for the full procedure.

### Burned-in picture text (sign_collisions.py)

Text burned into the picture has no ASS cue, so neither the lift rule nor the
timing rules see it. `sign_collisions.py` screens a style's cues for overlap
with near-white lower-half picture pixels and tests new y values for a `pos`
override:

```
uv run python sign_collisions.py VIDEO ASS \
    --fonts work/epNNN/fonts [--json OUT] [--crops DIR]

uv run python sign_collisions.py VIDEO ASS \
    --fonts work/epNNN/fonts --cue "Planet Example" --at 299 --try-y 1050,1060,1072
```

The script renders each cue without and with the subtitles at up to three
points (start+0.3, mid, end-0.3). It reports the maximum collision count. The
mask covers the whole overlay visible at that time (dialogue and other cues
included). It is a screen, not a text detector: bright artwork gives false
hits and dim or coloured text can be missed.

The audit also reports `clipped=yes` when any subtitle band touches the frame
edge (top, bottom, left or right) at any sample. That is a sign that is cut off or
wraps off the bottom. Fix it with a `nowrap` or `pos` override. Look at every
hit with your eye. Also look at the whole cue interval and at the clipping,
not only the count.

Run the audit once per subtitle track: each ASS has its own text and wrapping,
so a clean result on one track says nothing about the other. See
`docs/SUBTITLE_RULES.md` for the procedure and the override format.

### Contact sheets for timing review (contact_sheet.py)

`contact_sheet.py` tiles the bottom band of frames and writes the timestamp in
each cell. Use it to make sure that sign or credit edge timing is correct, by
eye or with `visual_check.py`:

```
# window scan: one cell per --step seconds (default 0.1)
contact_sheet.py VIDEO T0 T1 OUT.png [--step 0.1] [--cols 3] [--band 0.4]

# cue edge review: 11 cells around the start and 11 around the end (0.1 s)
contact_sheet.py VIDEO START END OUT.png --edge [--cols 4]
```

The crop band is a fraction of frame height (default bottom 0.4) and the
script scales each cell to `--width 720`. Needs Pillow (same as
`visual_check.py`).

### Vision-model check (caption_vlm_check.py)

`caption_vlm_check.py` double-checks the position and the times of the sign
captions with a vision model:

```
uv run python caption_vlm_check.py VIDEO ASS [ASS ...] --out REPORT.json \
    [--sheets DIR] [--style mactitle] [--endpoint local/vlm_endpoint.txt]
```

`VIDEO` is the target video without burned subtitles. Give the ASS files of both
tracks. The model gets plain frames only. It does not see the subtitles or the
values under test. The script flags a cue more than 20 px (on a 1440 px frame)
from the centre of the burned-in text, and a cue that starts or ends more than
0.2 s from the caption. It also flags a caption that the model cannot read. The
exit status is 0 with no flags, 1 with flags and 2 when the check cannot run.

The endpoint file has a `URL:` line and an `API key:` line for an OpenAI-style
chat server with a vision model. Keep this file in `local/`.

### Fonts

The `subs` stage reads the font families named by each ASS subtitle: the
`Fontname` values in styles and the `\fn` overrides. Fonts that come with the
subtitle source stay as they are. For each family that is still missing, the
script searches the `font_dirs` folders in order and copies every file of that
family from the first folder that has one. It writes the list to
`work/epNNN/fonts.tsv` and attaches each file to the MKV. When a family is not
found, the episode fails. The player does not fall back to a default font.

### Cover

Set `cover_from` to add a cover image. Use `src1`, `src2` or `target` to take
the attached picture stream of that file, or give a path to an image file. The
mux adds the image as an attachment, not as a video track. Leave `cover_from`
empty for no cover image. In that case the outputs carry only the subtitle font
attachments (the current episodes 1-5 ship without a cover).

## Audio titles and chapters

The mux copies each source stream's own title and language tag into the
output. If a source stream has no title, the script uses `<description>
(synced)`. If it has no language, the script uses `jpn`. The target audio
stream keeps its own title if it has one. If it has no title, the script uses
`<target file name>
original audio`.

Use `audio_order` to set the output audio track order. The tokens are `target`,
a stream label from `work/epNNN/streams.tsv`, or a label prefix such as `src1`.
Every audio track must appear exactly once. The first audio track has default
disposition. The other audio tracks do not. Without `audio_order`, the target
audio comes first and then the synced tracks.

Use `audio_titles` to set output titles. It is a semicolon list of
`token=title` items. The token is `target` or a stream label. A title change
is an error when the token does not match a track in that episode.

Set `chapters_from` to retime the chapters of one source file to the target
timeline. The `chapters` stage maps each chapter start with the refined plan
for that source (`work/epNNN/fix_<label>/plan.json`). A chapter point inside
removed source material snaps to the join. The first chapter starts at 0 and
the last chapter ends at the target duration. Chapter titles stay the same.
If `chapters_from` is empty, the script keeps the target chapters.

### Proposing a subtitle plan (fit_subs.py)

`fit_subs.py` fits the original subtitle cue starts to speech onsets in the
target audio and writes a plan for `retime_subs.py`. Run it with the whisper
extra, on the original subtitle file and the synced audio:

```
./bin/python-whisper fit_subs.py \
  --subs /path/to/ORIGINAL.ass \
  --audio work/ep002/fix_src2_dts_2ch/synced.flac \
  --styles def2 --chapters work/ep002/chapters.ffmeta \
  --whisper-cache work/ep002/whisper.json \
  --out local/ep002_subs_sub2.json \
  --overrides-out local/ep002_subs_sub2_overrides.draft.json
```

With `--whisper-cache`, the script first loads the cached Whisper transcript
(the `verify_subs.py` cache, which the script recomputes only when it is
stale). Then it fits a coarse alignment of cue starts to Whisper utterance
starts. The script skips low-confidence segments. The `--exclude START-END`
option drops music chapters.

Then the script takes speech segment starts from Silero VAD (threshold 0.5).
It matches each dialogue cue (not `\pos` / `\a6` sign cues) to the nearest
onset within 1.5 s.

The script fits `onset = A + K * source_start` with a robust Theil-Sen line and
outlier rejection. It also proposes extra pieces where the residuals are
large: one per chapter (for example the next-episode preview) and
rolling-window runs. Each boundary goes in the largest gap between cue starts
near the change. Finally the script shifts the whole plan so the median (cue
start - Whisper onset) equals `--baseline-ms` (default 190 ms, the accepted
ep1/ep2 baseline). The script prints the shift and records it in the plan
`note`.

Without `--whisper-cache` the fit is VAD-only and the script applies no
baseline shift. The script does not use Whisper timestamps for song lyrics
(see `song_overrides.py`). The script prints the before/after residuals and
per-chapter medians.

The plan is a proposal, not a guarantee. Signs, title cards and captions are
picture-timed and are not part of the fit. Time them with `sign_overrides.py`.
Make sure that their edges have the correct time with `contact_sheet.py`. Use
`sign_collisions.py` to find overlap with burned-in picture text or frame-edge
clipping. `--overrides-out` writes a draft list of cues that are still off by
0.35 s or more. Keep only the entries that you reviewed in the real overrides
file.

### Manual timing overrides (--overrides)

`retime_subs.py` accepts `--overrides FILE.json` to patch single cues after
the plan is applied. The option is repeatable. The script applies several
files in order.
Each entry has a `style`, a `text` substring of the cue, the post-plan
`old_start` and optional `start` / `end` / `pos` / `nowrap`:

```
{"style": "def2", "text": "Planet Example", "old_start": 22.07,
 "start": 18.58, "end": 22.47}
{"style": "mactitle", "text": "Planet Example", "old_start": 297.23,
 "pos": [720, 1060]}
{"style": "mactitle", "text": "Sample Name", "old_start": 419.9,
 "nowrap": true}
```

Every entry must match exactly one cue, or the run fails. Timing overrides
change only the Start/End fields. `pos` changes the cue's placement tags, and
`nowrap: true` prepends `{\q2}`. Text, styles, BOM and line endings stay the
same. `old_start` is in the post-plan timeline, so an overrides file belongs
to its plan.

`pos` (`[x,y]` or `"x,y"`) forces the cue's anchor. The script removes an
existing `\pos`/`\move` (other overrides, including `\an`/legacy `\a`
alignment, are kept) and prepends `{\pos(x,y)}`. Use it to keep a sign off
text burned into the picture, which has no ASS cue and cannot be detected
from the subtitle file alone. `nowrap` (`\q2`, line breaks only at explicit
`\N`) stops libass from wrapping a long one-line sign at the margins into a
second line that falls off the bottom of the frame. The tag replaces an
existing `\q` tag.

### Song lyric overrides (song_overrides.py)

Whisper word timestamps are unreliable for singing, so song lyrics are not
fitted from it. When the song audio is the same recording as in an episode
whose subtitle timing was accepted, build the lyric overrides from that
reference. Run `song_overrides.py` with the project Python (numpy/scipy):

```
uv run python song_overrides.py \
  --this-audio work/ep003/fix_src2_dts_2ch/synced.flac \
  --ref-audio  work/ep002/fix_src2_dts_2ch/synced.flac \
  --this-subs  /path/to/ep003.synced.ass \
  --ref-subs   work/ep002/subtitles.ass \
  --style 'Kanji Karaoke op' \
  --out local/ep003_subs_sub2_song_overrides.json
```

It samples the lag between the two audio tracks with `verify_sync.lag_at`
across the reference lyric span. Then it fits `lag(t) = slope * t + intercept`
and maps the reference cue times onto this episode's timeline.

Cues pair in order and must match by text prefix. Pass the reference subtitle
file with the same translation. The result is a normal overrides file. Pass it
with `retime_subs.py --overrides` (alongside any manual overrides file). If the
song occurs at a different timeline offset than the reference episode, raise
`--max-shift` so `lag_at` can find it (ep005 was about +90 s from ep002 and
needed `--max-shift 120`).

## Tests and checks

See `docs/TESTS.md`.

## Known limits

- A full episode run can stop in the `sync` stage. AutoSync blocks export on
  edge audio gaps, unresolved cuts and backward source joins.
- Some source audio has inverted polarity against the target. The script keeps
  it as it is. `verify_sync.py` uses the absolute correlation, so inverted
  audio still passes.
- Small differences in openings, endings, eyecatches and next-episode
  previews are not tested. The script does not use `--main-only` or
  `--keep-target-op-ed`.
- The script sets the language of every audio track to `jpn`.
- The script drops AC-3 and E-AC-3 source streams when another audio stream
  exists.
- The source speed differs per episode. The script measures it and does not
  assume a value.
- Font matching uses the fontconfig family name. A family with a style that is
  not in the folder still gets the faces that are there. The player can make a
  synthetic bold or italic.

## License

MIT. See `LICENSE`. AutoSync is a separate project by EVA0111 under the MIT
license.
