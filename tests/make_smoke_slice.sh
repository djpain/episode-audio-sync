#!/usr/bin/env bash
# Make short slice fixtures for a smoke test of sync-episodes.sh.
# Usage: make_smoke_slice.sh OUT_FOLDER TARGET TARGET_START TARGET_SECONDS \
#          SRC1 SRC1_START SRC1_SECONDS SRC2 SRC2_START SRC2_SECONDS
# Copies one slice of the target and of each source file, then writes a
# manifest with source labels src1 and src2.
set -euo pipefail
if (( $# != 10 )); then
  echo "usage: $0 OUT_FOLDER TARGET TARGET_START TARGET_SECONDS SRC1 SRC1_START SRC1_SECONDS SRC2 SRC2_START SRC2_SECONDS" >&2
  exit 2
fi
OUT=$1 TARGET=$2 T_START=$3 T_SEC=$4 SRC1=$5 S1_START=$6 S1_SEC=$7 SRC2=$8 S2_START=$9 S2_SEC=${10}
mkdir -p "$OUT/in" "$OUT/work"
(
  ffmpeg -v error -nostdin -n -ss "$T_START" -t "$T_SEC" -i "$TARGET" \
    -map 0:v:0 -map 0:a -c copy "$OUT/in/target.mkv" &
  ffmpeg -v error -nostdin -n -ss "$S1_START" -t "$S1_SEC" -i "$SRC1" \
    -map 0:v:0 -map 0:a -c copy "$OUT/in/src1.mkv" &
  ffmpeg -v error -nostdin -n -ss "$S2_START" -t "$S2_SEC" -i "$SRC2" \
    -map 0:v:0 -map 0:a -c copy "$OUT/in/src2.mkv" &
  wait
)
printf 'ep\ttarget\tsrc1\tsrc2\tout\tsubs\tsubs_ref\n001\t%s\t%s\t%s\t%s\t\t\n' \
  "$OUT/in/target.mkv" "$OUT/in/src1.mkv" "$OUT/in/src2.mkv" \
  "$OUT/out/Ep001_merged.mkv" > "$OUT/episodes.tsv"
echo "Wrote $OUT/episodes.tsv"
