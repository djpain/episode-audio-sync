# Episode audio sync

This project adds audio tracks and subtitles from other releases to a target
video episode. It uses the AutoSync engine to find the timing differences. It
copies the target video and keeps it unchanged.

## How it works

For each episode, the script runs these stages in order:

1. `probe`: select the source audio streams.
2. `extract`: copy the target audio stream and convert each source stream to FLAC.
3. `sync`: run `autosync --audio-only` against the target audio.
4. `refine`: measure the remaining timing error against the target audio.
   Then correct the plan and render a new FLAC file.
5. `verify`: check each synced FLAC against the target audio.
   On failure, the episode stops with `NEEDS_REVIEW`.
6. `subs`: retime an optional subtitle file to the target timeline. The
   subtitle can also come from a video file that has one text subtitle stream.
7. `chapters`: retime the chapters of one source file to the target timeline.
8. `mux`: copy the target video, the original audio, the synced FLAC files,
   the subtitles and the chapters into a new MKV file.

The script writes a stage marker in `work/epNNN/` after each stage. A new run
continues from the first missing marker.

## Requirements

- FFmpeg 8 or later, with `ffprobe`.
- AutoSync v1.4.2 (commit `b7f7f6d`) from https://github.com/EVA0111/AutoSync.
- A Python 3.12 virtual environment for AutoSync with `numpy` and `scipy`.
- A wrapper program `autosync` that runs `AutoSync/autosync.py`.

The default paths are:

- Python: `~/src/AutoSync/AutoSync/.venv/bin/python`
- Wrapper: `~/.local/bin/autosync`

To use other paths, set these environment variables:

- `AUTOSYNC_PY`: path to the AutoSync Python.
- `AUTOSYNC_BIN`: path to the autosync wrapper.
- `WORK`: path to the work folder.

## Set up

1. Clone the AutoSync source at tag `v1.4.2` into `~/src/AutoSync`.

```
git clone https://github.com/EVA0111/AutoSync ~/src/AutoSync
```

2. Make the AutoSync Python environment.

```
cd ~/src/AutoSync/AutoSync
python3.12 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

3. Make the wrapper command.

```
mkdir -p ~/.local/bin
printf '#!/usr/bin/env bash\nexec "$HOME/src/AutoSync/AutoSync/.venv/bin/python" -u "$HOME/src/AutoSync/AutoSync/autosync.py" "$@"\n' > ~/.local/bin/autosync
chmod +x ~/.local/bin/autosync
```

4. Clone this project and copy the example manifest.

```
git clone https://github.com/djpain/episode-audio-sync.git episode-audio-sync
cd episode-audio-sync
cp episodes.tsv.example episodes.tsv
```

5. Edit `episodes.tsv` and add the file paths for each episode.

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
| `sync_args` | Optional extra AutoSync flags for this episode. Example: `--reference-fallback`. Leave empty to skip. |
| `chapters_from` | Source whose chapters are retimed to the target timeline: `src1` or `src2`. Leave empty to keep the target chapters. |

Relative paths are relative to the manifest folder. The script uses Python to
parse the manifest, so empty columns stay empty.

Example (`episodes.tsv.example`):

```
ep	target	src1	src2	out	subs	subs_ref	sync_args	chapters_from
001	target.mkv	source1.mkv	source2.mkv	out/Ep001_merged.mkv	subs/Ep001.srt	src1	--reference-fallback	src1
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
file matches or when more than one file matches. Check each row before you
run the script. Keep your own file patterns in a local file that is not in
this repository.

## Run

1. Check the manifest without running the job:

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

4. Read `work/ep001/verify.json` and `work/ep001/run.log`.

Other options:

- `--stop-after STAGE`: stop after `probe`, `extract`, `sync`, `refine`,
  `verify`, `subs`, `chapters` or `mux`.
- `--only 18,21`: run only these episodes.
- `--force`: remove stage markers and generated audio and plans before a run.
- `--help`: show the usage text.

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
- The script writes a summary with dropped and clipped cues to
  `work/epNNN/subs.log`.

Supported input formats are `.srt`, `.ass` and `.ssa`. The `subs` stage keeps
the format. For `.ass` and `.ssa`, it changes only the Start and End fields of
`Dialogue:` lines. All other lines stay byte-for-byte the same. For an
embedded subtitle stream, the mux also attaches the source font attachments
with their original file names and mimetypes. For a separate subtitle file it
does not attach fonts. If the subtitle uses custom fonts, attach the font
files to the MKV separately or the player uses a substitute font.

The mux copies the source subtitle stream's own title and language tags when
it has them. Otherwise it uses the subtitle file name and `eng`. The subtitle
stream has default disposition.

## Audio titles and chapters

The mux copies each source stream's own title and language tag into the
output. If a source stream has no title, the script uses `<description>
(synced)`. If it has no language, the script uses `jpn`. The target audio
stream keeps its own title if it has one; otherwise it uses `<target file
name> original audio`.

Set `chapters_from` to retime the chapters of one source file to the target
timeline. The `chapters` stage maps each chapter start with the refined plan
for that source (`work/epNNN/fix_<label>/plan.json`). A chapter point inside
removed source material snaps to the join. The first chapter starts at 0 and
the last chapter ends at the target duration. Chapter titles stay the same.
If `chapters_from` is empty, the script keeps the target chapters.

## Check results

`verify_sync.py` compares each synced FLAC with the target audio in windows
across the episode. It skips windows near joins (0.3 s on each side). A track
passes when all of these conditions are true:

- At least 50 % of the windows have a reliable correlation, and there are at
  least 30 such windows.
- The median absolute lag is at most 5 ms.
- The 95th percentile absolute lag is at most 20 ms.
- The largest absolute lag is at most 60 ms.

On failure, the script prints `NEEDS_REVIEW` and does not mux. The details are
in `work/epNNN/verify.json` and `work/epNNN/fix_*/refine.txt`.

If the `sync` stage fails, read `work/epNNN/out_*.log`. AutoSync blocks export
in some cases:

- A source section has no usable audio at the edges. AutoSync reports
  "reference fallback needed".
- There is an unresolved cut or a backward source join (replay risk).

Do not lower the check thresholds. Review the reported intervals and correct
the source files or the plan.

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

## Tests

Run the unit tests with the AutoSync Python, which has `numpy` and `scipy`:

```
~/src/AutoSync/AutoSync/.venv/bin/python -m unittest discover -s tests -v
```

26 unit tests passed on 2026-12-21:

- 14 tests for `retime_subs.py`: mapping inside a segment, speed, continuous
  joins, cuts, dropped cues, clamping, SRT numbering, ASS preservation, CLI
  round trip and unsupported format, plus small and large source overlaps.
- 3 tests for `refine_plan.py`: constant lag, speed drift and step split.
- 9 tests for `retime_chapters.py` and `Mapper.map_point`: point mapping,
  clamping at both ends, snapping in removed material, chapter ends and
  ffmetadata output.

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

## License

MIT. See `LICENSE`. AutoSync is a separate project by EVA0111 under the MIT
license.
