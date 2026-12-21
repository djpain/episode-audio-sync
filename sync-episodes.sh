#!/usr/bin/env bash
# Batch-sync alternate audio tracks to a target video with AutoSync, retime
# subtitles, refine and verify each track, then mux without re-encoding video.
#
#   sync-episodes.sh [options] [EP ...]
#   sync-episodes.sh discover [discover.py options]
#
# Manifest ($ROOT/episodes.tsv unless --manifest): tab-separated columns
#   ep <TAB> target <TAB> src1 <TAB> src2 [<TAB> out <TAB> subs <TAB> subs_ref <TAB> sync_args <TAB> chapters_from]
# Empty src1 or src2 = that source is skipped. subs is a subtitle file or a file
# with one embedded text subtitle stream, timed to the subs_ref source (src1,
# src2 or target; default src1) and is retimed to the target timeline. sync_args
# is optional extra AutoSync flags for this episode
# (for example: --reference-fallback). chapters_from is the source whose
# chapters are retimed to the target timeline (src1 or src2; default: keep the
# target chapters). Relative paths resolve against the manifest directory. Out
# defaults to <target dir>/Ep<ep>_merged.mkv.
#
# Stages per episode (markers .<stage>.done in the work dir):
#   probe -> extract -> sync -> refine -> verify -> subs -> chapters -> mux
# A failed verify marks the episode NEEDS_REVIEW and skips subs, chapters and mux.
set -euo pipefail

ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
PY=${AUTOSYNC_PY:-$HOME/src/AutoSync/AutoSync/.venv/bin/python}
AUTOSYNC=${AUTOSYNC_BIN:-$HOME/.local/bin/autosync}
MANIFEST="$ROOT/episodes.tsv"
WORK=${WORK:-$ROOT/work}
DRY_RUN=0
FORCE=0
STOP_AFTER=mux
ONLY=""
TIMEOUT=${TIMEOUT:-3600}
STAGES=(probe extract sync refine verify subs chapters mux)

usage() { awk 'NR>1 && /^#/{sub(/^# ?/,""); print; next} NR>1{exit}' "${BASH_SOURCE[0]}"; }

if [[ ${1:-} == discover ]]; then
  shift
  exec "$PY" "$ROOT/discover.py" "$@"
fi

while (($#)); do
  case "$1" in
    --manifest) MANIFEST=$2; shift 2 ;;
    --work) WORK=$2; shift 2 ;;
    --only) ONLY=$2; shift 2 ;;
    --stop-after) STOP_AFTER=$2; shift 2 ;;
    --force) FORCE=1; shift ;;
    --dry-run) DRY_RUN=1; shift ;;
    -h|--help) usage; exit 0 ;;
    --*) echo "unknown option: $1" >&2; usage >&2; exit 2 ;;
    *) ONLY="${ONLY:+$ONLY,}$1"; shift ;;
  esac
done

case " ${STAGES[*]} " in *" $STOP_AFTER "*) ;; *)
  echo "bad --stop-after: $STOP_AFTER (choose: ${STAGES[*]})" >&2; exit 2 ;;
esac

[[ $MANIFEST == /* ]] || MANIFEST="$PWD/$MANIFEST"
MANIFEST_DIR=$(cd -- "$(dirname -- "$MANIFEST")" && pwd)
[[ -f "$MANIFEST" ]] || { echo "manifest not found: $MANIFEST" >&2; exit 2; }
for bin in ffmpeg ffprobe; do
  command -v "$bin" >/dev/null || { echo "missing $bin" >&2; exit 2; }
done
[[ -x "$AUTOSYNC" ]] || { echo "missing autosync wrapper: $AUTOSYNC" >&2; exit 2; }
[[ -x "$PY" ]] || { echo "missing AutoSync python: $PY" >&2; exit 2; }
mkdir -p "$WORK"

resolve() {
  local p=$1
  [[ -z $p ]] && { printf ''; return; }
  [[ $p == /* ]] && printf '%s' "$p" || printf '%s/%s' "$MANIFEST_DIR" "$p"
}

stage_done() { [[ $FORCE -eq 0 && -f "$DIR/.$1.done" ]]; }
mark() { touch "$DIR/.$1.done"; }
past() { [[ $1 == "$STOP_AFTER" ]]; }

# Wait for "pid:label" list; returns 1 if any job failed.
wait_jobs() {
  local j pid lab rc=0
  for j in "$@"; do
    pid=${j%%:*}; lab=${j#*:}
    if ! wait "$pid"; then echo "job failed: $lab" >> "$DIR/run.log"; rc=1; fi
  done
  return $rc
}

run_episode() {
  local ep=$1 target=$2 src1=$3 src2=$4 out=$5 subs=$6 subs_ref=$7 sync_args=${8:-} chapters_from=${9:-}
  local -a extra=()
  [[ -n $sync_args ]] && read -r -a extra <<< "$sync_args"
  DIR="$WORK/ep$ep"
  mkdir -p "$DIR"
  local log="$DIR/run.log"
  logline() { printf '%s [ep%s] %s\n' "$(date -u +%H:%M:%S)" "$ep" "$*" >> "$log"; }
  : >> "$log"

  [[ -z $out ]] && out="$(dirname -- "$target")/Ep${ep}_merged.mkv"
  local outdir; outdir=$(dirname -- "$out"); mkdir -p "$outdir"

  if [[ $DRY_RUN -eq 1 ]]; then
    echo "ep$ep: target=$target"
    echo "      src1=${src1:-<none>}  src2=${src2:-<none>}"
    echo "      subs=${subs:-<none>} (ref ${subs_ref:-src1}) out=$out work=$DIR"
    [[ -n $sync_args ]] && echo "      sync_args=$sync_args"
    [[ -n $chapters_from ]] && echo "      chapters_from=$chapters_from"
    [[ -n $src1 ]] && "$PY" "$ROOT/pick_streams.py" src1 "$src1" | sed 's/^/      stream: /'
    [[ -n $src2 ]] && "$PY" "$ROOT/pick_streams.py" src2 "$src2" | sed 's/^/      stream: /'
    local done_list=""
    for s in "${STAGES[@]}"; do stage_done "$s" && done_list="$done_list $s"; done
    echo "      stages done:${done_list:- none}"
    local avail_kb; avail_kb=$(df -Pk "$outdir" | awk 'NR==2{print $4}')
    local need_kb=$(( ($(stat -c %s "$target") / 1024) * 11 / 10 + 4 * 1024 * 1024 ))
    echo "      free: $((avail_kb / 1024 / 1024)) GiB, need: $((need_kb / 1024 / 1024)) GiB"
    return 0
  fi

  logline "start target=$target out=$out subs=${subs:-none}"
  for f in "$target" "$src1" "$src2" "$subs"; do
    [[ -n $f && -f $f ]] || { [[ -n $f ]] && { logline "missing input: $f"; return 2; }; }
  done
  local avail_kb need_kb
  avail_kb=$(df -Pk "$outdir" | awk 'NR==2{print $4}')
  need_kb=$(( ($(stat -c %s "$target") / 1024) * 11 / 10 + 4 * 1024 * 1024 ))
  if (( avail_kb < need_kb )); then
    logline "not enough space in $outdir: $((avail_kb / 1048576)) GiB free, $((need_kb / 1048576)) GiB needed"
    return 2
  fi

  if [[ $FORCE -eq 1 ]]; then
    rm -f "$DIR"/.*.done
    rm -rf "$DIR"/out_* "$DIR"/fix_* "$DIR"/streams.tsv "$DIR"/subtitles.* "$DIR"/chapters.ffmeta \
      "$DIR"/subtitle_src.* "$DIR"/subtitle.meta "$DIR"/fonts "$DIR"/fonts.tsv
  fi

  # ---- probe ------------------------------------------------------------
  if ! stage_done probe; then
    logline "probe"
    : > "$DIR/streams.tsv"
    if [[ -n $src1 ]]; then
      "$PY" "$ROOT/pick_streams.py" src1 "$src1" >> "$DIR/streams.tsv" \
        || { logline "stream pick failed (src1): $src1"; return 2; }
    fi
    if [[ -n $src2 ]]; then
      "$PY" "$ROOT/pick_streams.py" src2 "$src2" >> "$DIR/streams.tsv" \
        || { logline "stream pick failed (src2): $src2"; return 2; }
    fi
    if [[ ! -s "$DIR/streams.tsv" ]]; then
      logline "no source audio streams selected"; return 2
    fi
    mapfile -t LABELS < <(cut -f2 "$DIR/streams.tsv")
    logline "labels: ${LABELS[*]}"
    mark probe
  fi
  mapfile -t LABELS < <(cut -f2 "$DIR/streams.tsv")
  past probe && { echo "ep$ep: stopped after probe"; return 0; }

  # ---- extract ----------------------------------------------------------
  if ! stage_done extract; then
    logline "extract audio (target + ${LABELS[*]})"
    rm -f "$DIR/target_audio.mka"
    ffmpeg -v error -nostdin -n -i "$target" -map 0:a:0 -c copy "$DIR/target_audio.mka" \
      >> "$log" 2>&1 || { logline "target audio extract failed"; return 2; }
    local jobs=() src label idx desc otitle olang
    while IFS=$'\t' read -r src label idx desc otitle olang; do
      [[ -z ${label:-} ]] && continue
      rm -f "$DIR/$label.mka"
      ( ffmpeg -v error -nostdin -n -i "$src" -map "0:a:$idx" -c:a flac "$DIR/$label.mka" ) \
        > "$DIR/extract_$label.log" 2>&1 &
      jobs+=("$!:extract_$label")
    done < "$DIR/streams.tsv"
    wait_jobs "${jobs[@]}" || { logline "source audio extract failed"; return 2; }
    mark extract
  fi
  past extract && { echo "ep$ep: stopped after extract"; return 0; }

  # ---- sync (AutoSync audio-only pass) ---------------------------------
  if ! stage_done sync; then
    logline "autosync --audio-only for ${LABELS[*]}"
    local jobs=() label
    for label in "${LABELS[@]}"; do
      rm -rf "$DIR/out_$label"
      ( timeout "$TIMEOUT" "$AUTOSYNC" --audio "$DIR/$label.mka" --audio-stream 0 \
          --reference "$DIR/target_audio.mka" --audio-only \
          ${extra[@]+"${extra[@]}"} \
          --out "$DIR/out_$label" ) > "$DIR/out_$label.log" 2>&1 &
      jobs+=("$!:sync_$label")
    done
    wait_jobs "${jobs[@]}" || { logline "autosync failed (see out_*.log)"; return 2; }
    mark sync
  fi
  past sync && { echo "ep$ep: stopped after sync"; return 0; }

  # ---- refine (measure residuals, fix plans, re-render FLAC) -----------
  if ! stage_done refine; then
    logline "refine plans"
    rm -rf "$DIR"/fix_*
    "$PY" "$ROOT/refine_plan.py" "$DIR" >> "$log" 2>&1 \
      || { logline "refine_plan.py failed"; return 2; }
    local jobs=() label
    for label in "${LABELS[@]}"; do
      ( timeout "$TIMEOUT" "$AUTOSYNC" --render-plan "$DIR/fix_$label/plan.json" \
          ${extra[@]+"${extra[@]}"} ) \
        > "$DIR/fix_$label.log" 2>&1 &
      jobs+=("$!:render_$label")
    done
    wait_jobs "${jobs[@]}" || { logline "render-plan failed (see fix_*.log)"; return 2; }
    mark refine
  fi
  past refine && { echo "ep$ep: stopped after refine"; return 0; }

  # ---- verify -----------------------------------------------------------
  if ! stage_done verify; then
    logline "verify"
    if "$PY" "$ROOT/verify_sync.py" "$DIR" >> "$log" 2>&1; then
      mark verify
    else
      logline "verification failed: see $DIR/verify.json, $DIR/fix_*/refine.txt"
      echo "$out" > "$DIR/needs_review"
      echo "ep$ep: NEEDS_REVIEW ($DIR/verify.json)"
      return 3
    fi
  fi
  past verify && { echo "ep$ep: stopped after verify"; return 0; }

  # ---- subs -------------------------------------------------------------
  if ! stage_done subs; then
    logline "subtitles (${subs:-none} ref=${subs_ref:-src1})"
    rm -f "$DIR"/subtitles.* "$DIR"/subtitle_src.* "$DIR"/subtitle.meta "$DIR"/fonts.tsv
    rm -rf "$DIR"/fonts
    if [[ -n $subs ]]; then
      local ref=${subs_ref:-src1} ref_label="" l ext s_in="$subs"
      case "${subs,,}" in
        *.srt|*.ass|*.ssa)
          ext=".${subs##*.}" ;;
        *)
          "$PY" "$ROOT/extract_subs.py" "$subs" "$DIR" > "$DIR/subtitle_src.log" 2>&1 \
            || { logline "subtitle extract failed (see subtitle_src.log)"; return 2; }
          IFS=$'\t' read -r _ _ ext < "$DIR/subtitle.meta"
          s_in="$DIR/subtitle_src$ext" ;;
      esac
      if [[ $ref == target ]]; then
        # Subtitles already timed to the target video: use them as they are.
        cp -- "$s_in" "$DIR/subtitles$ext" || { logline "subtitle copy failed"; return 2; }
      else
        for l in "${LABELS[@]}"; do
          if [[ $l == "$ref" || $l == "$ref"_* ]]; then ref_label=$l; break; fi
        done
        if [[ -z $ref_label ]]; then
          logline "no audio label matches subs_ref=$ref (labels: ${LABELS[*]})"; return 2
        fi
        "$PY" "$ROOT/retime_subs.py" "$DIR/fix_$ref_label/plan.json" "$s_in" \
          "$DIR/subtitles$ext" > "$DIR/subs.log" 2>&1 \
          || { logline "retime_subs failed (see subs.log)"; return 2; }
      fi
    fi
    mark subs
  fi
  past subs && { echo "ep$ep: stopped after subs"; return 0; }

  # ---- chapters ---------------------------------------------------------
  if ! stage_done chapters; then
    logline "chapters (${chapters_from:-target})"
    rm -f "$DIR/chapters.ffmeta"
    if [[ -n $chapters_from && $chapters_from != target ]]; then
      local cref=$chapters_from clabel="" l csrc
      for l in "${LABELS[@]}"; do
        if [[ $l == "$cref" || $l == "$cref"_* ]]; then clabel=$l; break; fi
      done
      if [[ -z $clabel ]]; then
        logline "no audio label matches chapters_from=$cref (labels: ${LABELS[*]})"; return 2
      fi
      csrc=$(awk -F'\t' -v l="$clabel" '$2 == l {print $1; exit}' "$DIR/streams.tsv")
      "$PY" "$ROOT/retime_chapters.py" "$DIR/fix_$clabel/plan.json" "$csrc" \
        "$DIR/chapters.ffmeta" > "$DIR/chapters.log" 2>&1 \
        || { logline "retime_chapters failed (see chapters.log)"; return 2; }
    fi
    mark chapters
  fi
  past chapters && { echo "ep$ep: stopped after chapters"; return 0; }

  # ---- mux --------------------------------------------------------------
  if ! stage_done mux; then
    logline "mux -> $out"
    if [[ -e $out ]]; then
      logline "output exists, refusing to overwrite: $out"
      return 2
    fi
    local part="${out%.mkv}.part.mkv"
    rm -f "$part"
    local cmd=(ffmpeg -v error -nostdin -n -i "$target")
    local i=1 label title
    for label in "${LABELS[@]}"; do
      cmd+=(-i "$DIR/fix_$label/synced.flac")
      i=$((i + 1))
    done
    local subs_file="" subs_idx=-1 chap_idx=-1 sub_ext=""
    if [[ -n $subs ]]; then
      if [[ -f "$DIR/subtitle.meta" ]]; then
        IFS=$'\t' read -r _ _ sub_ext < "$DIR/subtitle.meta" || true
      fi
      subs_file="$DIR/subtitles${sub_ext:-.${subs##*.}}"
      [[ -f $subs_file ]] || { logline "missing subtitle file: $subs_file"; return 2; }
      subs_idx=$i
      cmd+=(-i "$subs_file")
      i=$((i + 1))
    fi
    if [[ -s "$DIR/chapters.ffmeta" ]]; then
      chap_idx=$i
      cmd+=(-f ffmetadata -i "$DIR/chapters.ffmeta")
      i=$((i + 1))
    fi
    cmd+=(-map 0:v:0 -map 0:a:0)
    for ((j = 1; j <= ${#LABELS[@]}; j++)); do cmd+=(-map "${j}:a:0"); done
    if (( subs_idx >= 0 )); then cmd+=(-map "${subs_idx}:s:0"); fi
    cmd+=(-c copy)
    if (( chap_idx >= 0 )); then cmd+=(-map_chapters "$chap_idx"); else cmd+=(-map_chapters 0); fi
    local t_title t_lang
    t_title=$(ffprobe -v error -select_streams a:0 -show_entries stream_tags=title \
      -of default=nw=1:nk=1 "$target" | head -n 1 || true)
    t_lang=$(ffprobe -v error -select_streams a:0 -show_entries stream_tags=language \
      -of default=nw=1:nk=1 "$target" | head -n 1 || true)
    [[ -z $t_title ]] && t_title="$(basename -- "$target") original audio"
    [[ -z $t_lang ]] && t_lang=jpn
    cmd+=(-metadata:s:a:0 title="$t_title" -metadata:s:a:0 language="$t_lang")
    local k=1 sdesc stitle slang
    for label in "${LABELS[@]}"; do
      sdesc=$(awk -F'\t' -v l="$label" '$2 == l {print $4; exit}' "$DIR/streams.tsv")
      stitle=$(awk -F'\t' -v l="$label" '$2 == l {print $5; exit}' "$DIR/streams.tsv")
      slang=$(awk -F'\t' -v l="$label" '$2 == l {print $6; exit}' "$DIR/streams.tsv")
      if [[ -n $stitle ]]; then
        cmd+=(-metadata:s:a:"$k" title="$stitle")
      else
        cmd+=(-metadata:s:a:"$k" title="${sdesc:-$label} (synced)")
      fi
      cmd+=(-metadata:s:a:"$k" language="${slang:-jpn}")
      k=$((k + 1))
    done
    cmd+=(-disposition:a:0 default)
    if (( subs_idx >= 0 )); then
      local s_title="" s_lang="" fname fmime nfont=0
      if [[ -f "$DIR/subtitle.meta" ]]; then
        IFS=$'\t' read -r s_title s_lang _ < "$DIR/subtitle.meta" || true
      fi
      cmd+=(-metadata:s:s:0 language="${s_lang:-eng}"
            -metadata:s:s:0 title="${s_title:-$(basename -- "$subs")}"
            -disposition:s:0 default)
      if [[ -s "$DIR/fonts.tsv" ]]; then
        while IFS=$'\t' read -r fname fmime; do
          [[ -z $fname ]] && continue
          cmd+=(-attach "$DIR/fonts/$fname" -metadata:s:t:$nfont mimetype="$fmime")
          nfont=$((nfont + 1))
        done < "$DIR/fonts.tsv"
      fi
    fi
    cmd+=("$part")
    if ! "${cmd[@]}" >> "$log" 2>&1; then
      rm -f "$part"
      logline "mux failed"
      return 2
    fi
    if ! ffprobe -v error -show_entries format=duration,size \
        -show_entries stream=index,codec_type,codec_name,channels -of compact=p=0 "$part" \
        >> "$log" 2>&1; then
      rm -f "$part"
      logline "muxed file failed ffprobe"
      return 2
    fi
    mv -- "$part" "$out"
    mark mux
    logline "done: $out"
  fi
  echo "ep$ep: OK ($out)"
  return 0
}

# ---- manifest loop --------------------------------------------------------
declare -A WANT=()
if [[ -n $ONLY ]]; then
  IFS=',' read -r -a want_arr <<< "$ONLY"
  for e in "${want_arr[@]}"; do WANT[${e#0}]=1; done
fi

# Parse TSV with Python so empty columns do not collapse (tab is a whitespace
# IFS character in bash). Records are separated from fields with \x1f.
mapfile -t ROWS < <("$PY" - "$MANIFEST" <<'PY'
import sys
for raw in open(sys.argv[1], encoding='utf-8-sig'):
    line = raw.rstrip('\r\n')
    if not line.strip():
        continue
    cols = (line.split('\t') + [''] * 9)[:9]
    out = '\x1f'.join(c.strip() for c in cols) + '\n'
    sys.stdout.buffer.write(out.encode('utf-8'))
PY
)

ok=0; review=0; failed=0; ran=0
failed_eps=()

for row in "${ROWS[@]}"; do
  IFS=$'\x1f' read -r ep target src1 src2 out subs subs_ref sync_args chapters_from <<< "$row"
  [[ -z ${ep:-} || $ep == ep || $ep == \#* ]] && continue
  ep=${ep#0}; ep=${ep#0}; [[ -z $ep ]] && ep=0
  if [[ -n $ONLY && -z ${WANT[$ep]:-} ]]; then continue; fi
  target=$(resolve "$target"); src1=$(resolve "${src1:-}"); src2=$(resolve "${src2:-}")
  out=$(resolve "${out:-}"); subs=$(resolve "${subs:-}")
  ran=$((ran + 1))
  set +e
  run_episode "$(printf '%03d' "$ep")" "$target" "$src1" "$src2" "$out" "$subs" "${subs_ref:-}" "${sync_args:-}" "${chapters_from:-}"
  rc=$?
  set -e
  case $rc in
    0) ok=$((ok + 1)) ;;
    3) review=$((review + 1)); failed_eps+=("ep$ep:NEEDS_REVIEW") ;;
    *) failed=$((failed + 1)); failed_eps+=("ep$ep:FAILED") ;;
  esac
done

if [[ $DRY_RUN -eq 0 ]]; then
  echo "summary: ok=$ok needs_review=$review failed=$failed (episodes=$ran) work=$WORK"
  (( ${#failed_eps[@]} )) && echo "attention: ${failed_eps[*]}"
fi
[[ $failed -eq 0 && $review -eq 0 ]]
