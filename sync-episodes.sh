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
# target chapters).
# Optional columns after chapters_from:
#   subs2 <TAB> subs2_title <TAB> audio_order <TAB> audio_titles <TAB> cover_from <TAB> font_dirs <TAB> subs_title
# Optional trailing columns:
#   subs_plan <TAB> subs_overrides <TAB> subs2_overrides <TAB> subs_lift
#   <TAB> dialogue_styles <TAB> caption_styles
# subs_plan is the plan JSON used to retime the subtitle source files (subs
# and subs2) instead of copying them. subs_overrides and subs2_overrides are
# colon lists of retime_subs.py --overrides JSON files. Setting subs_plan or
# subs_overrides retimes the subs input through subs_plan (or the subs_ref
# fixplan when subs_ref is not target); setting subs_plan or subs2_overrides
# retimes subs2 through subs_plan. Leave the three columns empty to keep the
# copy behaviour.
# subs2 is a second subtitle file already timed to the target (copied as is;
# title from subs2_title, default: the file name). audio_order is a comma list
# of output audio tokens: target, a label or a label prefix (for example
# src1,target,src2); default: target then all synced tracks. audio_titles is a
# semicolon list of token=title overrides for the muxed audio titles.
# cover_from is target, src1, src2 or an image path; a container source gives
# its attached cover image. font_dirs is a colon list of font folders used to
# resolve font families named by the subtitles that are not already attached.
# subs_title is the title of the first subtitle stream (default: the source
# title tag, or the file name).
# Relative paths resolve against the manifest directory. Out defaults to
# <target dir>/Ep<ep>_merged.mkv.
#
# Stages per episode (markers .<stage>.done in the work dir):
#   probe -> extract -> sync -> refine -> verify -> subs -> chapters -> mux
# A failed verify marks the episode NEEDS_REVIEW and skips subs, chapters and mux.
# sync-episodes.sh [options] audit EP [MKV] runs audit.py on a finished file.
# Before the mux, verify_subs.py --gate compares the dialogue of each ASS/SSA track
# with the speech (needs the whisper extra, or a cached whisper.json). A track that
# fails, or cannot be checked, also gives NEEDS_REVIEW and no mux.
set -euo pipefail

ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
PY=${AUTOSYNC_PY:-$ROOT/.venv/bin/python}
AUTOSYNC=${AUTOSYNC_BIN:-$ROOT/bin/autosync}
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
    audit)
      shift
      local_audit_pos=() ; extra=()
      while (($#)); do
        case "$1" in
          --manifest) MANIFEST=$2; shift 2 ;;
          --work) WORK=$2; shift 2 ;;
          --known) extra+=(--known "$2"); shift 2 ;;
          --language|--device|--compute-type) extra+=("$1" "$2"); shift 2 ;;
          -h|--help) usage; exit 0 ;;
          --*) echo "unknown option: $1" >&2; exit 2 ;;
          *) local_audit_pos+=("$1"); shift ;;
        esac
      done
      (( ${#local_audit_pos[@]} >= 1 )) || { echo "usage: sync-episodes.sh audit EP [MKV] [--manifest FILE] [--work DIR]" >&2; exit 2; }
      [[ $MANIFEST == /* ]] || MANIFEST="$PWD/$MANIFEST"
      [[ -f $MANIFEST ]] || { echo "manifest not found: $MANIFEST" >&2; exit 2; }
      [[ -x $PY ]] || { echo "missing project python: $PY (run: uv sync)" >&2; exit 2; }
      exec "$PY" "$ROOT/audit.py" --manifest "$MANIFEST" --work "$WORK" "${extra[@]}" "${local_audit_pos[@]}"
      ;;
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
[[ -x "$AUTOSYNC" ]] || { echo "missing autosync wrapper: $AUTOSYNC (run: uv sync; git submodule update --init --recursive)" >&2; exit 2; }
[[ -x "$PY" ]] || { echo "missing project python: $PY (run: uv sync)" >&2; exit 2; }
mkdir -p "$WORK"

resolve() {
  local p=$1
  [[ -z $p ]] && { printf ''; return; }
  [[ $p == /* ]] && printf '%s' "$p" || printf '%s/%s' "$MANIFEST_DIR" "$p"
}

resolve_list() {  # colon list of paths -> colon list with each resolved
  local list=$1 item out="" first=1
  [[ -z $list ]] && { printf ''; return; }
  local -a items=()
  IFS=':' read -r -a items <<< "$list"
  for item in "${items[@]}"; do
    item=$(resolve "$item")
    if (( first )); then out=$item; first=0; else out="$out:$item"; fi
  done
  printf '%s' "$out"
}

stage_done() { [[ $FORCE -eq 0 && -f "$DIR/.$1.done" ]]; }
mark() { touch "$DIR/.$1.done"; }
past() { [[ $1 == "$STOP_AFTER" ]]; }
bit_depth_for() {  # label -> 16 or 24 (24 when the extract was not scanned)
  local bd=''
  if [[ -f "$DIR/bit_depth.tsv" ]]; then
    bd=$(awk -F'\t' -v l="$1" '$1 == l {print $2; exit}' "$DIR/bit_depth.tsv")
  fi
  printf '%s' "${bd:-24}"
}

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
  local subs2=${10:-} subs2_title=${11:-} audio_order=${12:-} audio_titles=${13:-} cover_from=${14:-} font_dirs=${15:-} subs_title=${16:-}
  local subs_plan=${17:-} subs_overrides=${18:-} subs2_overrides=${19:-} subs_lift=${20:-}
  local dialogue_styles=${21:-} caption_styles=${22:-}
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
    [[ -n $subs2 ]] && echo "      subs2=$subs2 (title ${subs2_title:-<file name>})"
    [[ -n $subs_title ]] && echo "      subs_title=$subs_title"
    [[ -n $audio_order ]] && echo "      audio_order=$audio_order"
    [[ -n $audio_titles ]] && echo "      audio_titles=$audio_titles"
    [[ -n $cover_from ]] && echo "      cover_from=$cover_from"
    [[ -n $font_dirs ]] && echo "      font_dirs=$font_dirs"
    [[ -n $subs_plan ]] && echo "      subs_plan=$subs_plan"
    [[ -n $subs_overrides ]] && echo "      subs_overrides=$subs_overrides"
    [[ -n $subs2_overrides ]] && echo "      subs2_overrides=$subs2_overrides"
    [[ $subs_lift == 0 ]] && echo "      subs_lift=0 (lift disabled)"
    [[ -n $dialogue_styles ]] && echo "      dialogue_styles=$dialogue_styles"
    [[ -n $caption_styles ]] && echo "      caption_styles=$caption_styles"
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
  for f in "$target" "$src1" "$src2" "$subs" "$subs2"; do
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
      "$DIR"/subtitle_src.* "$DIR"/subtitle.meta "$DIR"/fonts "$DIR"/fonts.tsv \
      "$DIR"/subtitles2.* "$DIR"/subs2.meta "$DIR"/cover.jpg "$DIR"/cover.png "$DIR"/bit_depth.tsv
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
    "$PY" "$ROOT/bit_depth.py" "$DIR" >> "$log" 2>&1 \
      || { logline "bit depth detection failed"; return 2; }
    mark extract
  fi
  past extract && { echo "ep$ep: stopped after extract"; return 0; }

  # ---- sync (AutoSync audio-only pass) ---------------------------------
  if ! stage_done sync; then
    logline "autosync --audio-only for ${LABELS[*]}"
    local jobs=() label
    for label in "${LABELS[@]}"; do
      rm -rf "$DIR/out_$label"
      local -a bdargs=()
      if [[ $(bit_depth_for "$label") == 16 ]]; then bdargs=(--bit-depth 16); fi
      ( timeout "$TIMEOUT" "$AUTOSYNC" --audio "$DIR/$label.mka" --audio-stream 0 \
          --reference "$DIR/target_audio.mka" --audio-only \
          ${extra[@]+"${extra[@]}"} ${bdargs[@]+"${bdargs[@]}"} \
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
      local -a bdargs=()
      if [[ $(bit_depth_for "$label") == 16 ]]; then bdargs=(--bit-depth 16); fi
      ( timeout "$TIMEOUT" "$AUTOSYNC" --render-plan "$DIR/fix_$label/plan.json" \
          ${extra[@]+"${extra[@]}"} ${bdargs[@]+"${bdargs[@]}"} ) \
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
  # When the retime columns are set, newer plan/override/source inputs redo
  # the subs and mux stages.
  if stage_done subs && [[ -n $subs_plan || -n $subs_overrides || -n $subs2_overrides ]]; then
    local -a sin=("$subs" "$subs2" "$subs_plan") sin_list=() sin_ov=()
    local sin_fone
    for sin_fone in "$subs_overrides" "$subs2_overrides"; do
      [[ -z $sin_fone ]] && continue
      IFS=':' read -r -a sin_list <<< "$sin_fone"
      sin_ov+=("${sin_list[@]}")
    done
    sin=("${sin[@]}" "${sin_ov[@]}")
    for sin_fone in "${sin[@]}"; do
      if [[ -n $sin_fone && -f $sin_fone && $sin_fone -nt "$DIR/.subs.done" ]]; then
        logline "subtitle inputs newer than .subs.done; redoing subs and mux"
        rm -f "$DIR/.subs.done" "$DIR/.mux.done"
        break
      fi
    done
  fi
  if ! stage_done subs; then
    logline "subtitles (${subs:-none} ref=${subs_ref:-src1})"
    local -a liftargs=()
    [[ $subs_lift == 0 ]] && liftargs=(--no-lift)
    rm -f "$DIR"/subtitles.* "$DIR"/subtitles2.* "$DIR"/subtitle_src.* "$DIR"/subtitle.meta \
      "$DIR"/fonts.tsv "$DIR"/subs2.meta && rm -rf "$DIR"/fonts \
      || { logline "cannot remove the old subtitle files in $DIR (another user's?)"; return 2; }
    local sub1_file="" sub2_file="" sub2_ext=""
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
      local plan="$subs_plan" ov o
      local -a ovargs=() ovs=()
      if [[ -n $subs_overrides ]]; then
        IFS=':' read -r -a ovs <<< "$subs_overrides"
        for o in "${ovs[@]}"; do
          [[ -n $o ]] || { logline "subs_overrides has an empty path"; return 2; }
          [[ -f $o ]] || { logline "subs override not found: $o"; return 2; }
          ovargs+=(--overrides "$o")
        done
        if (( ${#ovargs[@]} == 0 )); then logline "subs_overrides has no files"; return 2; fi
      fi
      if [[ -n $plan || ${#ovargs[@]} -gt 0 ]]; then
        if [[ -z $plan ]]; then
          if [[ $ref == target ]]; then
            logline "subs_overrides requires subs_plan when subs_ref is target"; return 2
          fi
          for l in "${LABELS[@]}"; do
            if [[ $l == "$ref" || $l == "$ref"_* ]]; then ref_label=$l; break; fi
          done
          if [[ -z $ref_label ]]; then
            logline "no audio label matches subs_ref=$ref (labels: ${LABELS[*]})"; return 2
          fi
          plan="$DIR/fix_$ref_label/plan.json"
        fi
        [[ -f $plan ]] || { logline "subs plan not found: $plan"; return 2; }
        local tmp="$DIR/.subtitles.tmp$ext"
        rm -f "$tmp"
        "$PY" "$ROOT/retime_subs.py" "$plan" "$s_in" "$tmp" \
          ${liftargs[@]+"${liftargs[@]}"} ${ovargs[@]+"${ovargs[@]}"} > "$DIR/subs.log" 2>&1 \
          || { rm -f "$tmp"; logline "retime_subs failed (see subs.log)"; return 2; }
        mv -- "$tmp" "$DIR/subtitles$ext" \
          || { rm -f "$tmp"; logline "subtitle write failed"; return 2; }
      elif [[ $ref == target ]]; then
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
          "$DIR/subtitles$ext" ${liftargs[@]+"${liftargs[@]}"} > "$DIR/subs.log" 2>&1 \
          || { logline "retime_subs failed (see subs.log)"; return 2; }
      fi
      sub1_file="$DIR/subtitles$ext"
    fi
    if [[ -n $subs2 ]]; then
      sub2_ext=".${subs2##*.}"; sub2_ext="${sub2_ext,,}"
      case "$sub2_ext" in
        .srt|.ass|.ssa) ;;
        *) logline "subs2 must be .srt, .ass or .ssa: $subs2"; return 2 ;;
      esac
      local plan2="$subs_plan" o2
      local -a ov2args=() ovs2=()
      if [[ -n $subs2_overrides ]]; then
        IFS=':' read -r -a ovs2 <<< "$subs2_overrides"
        for o2 in "${ovs2[@]}"; do
          [[ -n $o2 ]] || { logline "subs2_overrides has an empty path"; return 2; }
          [[ -f $o2 ]] || { logline "subs2 override not found: $o2"; return 2; }
          ov2args+=(--overrides "$o2")
        done
        if (( ${#ov2args[@]} == 0 )); then logline "subs2_overrides has no files"; return 2; fi
      fi
      if [[ -n $plan2 || ${#ov2args[@]} -gt 0 ]]; then
        if [[ -z $plan2 ]]; then
          logline "subs2_overrides requires subs_plan"; return 2
        fi
        [[ -f $plan2 ]] || { logline "subs2 plan not found: $plan2"; return 2; }
        local tmp2="$DIR/.subtitles2.tmp$sub2_ext"
        rm -f "$tmp2"
        "$PY" "$ROOT/retime_subs.py" "$plan2" "$subs2" "$tmp2" \
          ${liftargs[@]+"${liftargs[@]}"} ${ov2args[@]+"${ov2args[@]}"} > "$DIR/subs2.log" 2>&1 \
          || { rm -f "$tmp2"; logline "retime_subs failed for subs2 (see subs2.log)"; return 2; }
        mv -- "$tmp2" "$DIR/subtitles2$sub2_ext" \
          || { rm -f "$tmp2"; logline "subs2 write failed"; return 2; }
      else
        # Copy path: subs2 claims to be target-timed already. The Video File
        # header names the cut the file was authored against, so a foreign
        # name needs review. A retimed subs2 keeps the raw source header, so
        # it does not get this check.
        if [[ $sub2_ext == .ass || $sub2_ext == .ssa ]]; then
          local vf=""
          vf=$(awk -F': *' 'tolower($1)=="video file" {print $2; exit}' "$subs2" | tr -d '\r')
          vf=${vf%"${vf##*[![:space:]]}"}
          if [[ -n $vf && $(basename -- "$vf") != $(basename -- "$target") ]]; then
            logline "subs2 Video File header ($vf) is not the target ($(basename -- "$target")); timing needs review"
            echo "$out" > "$DIR/needs_review"
            echo "ep$ep: NEEDS_REVIEW (subs2 timing header)"
            return 3
          fi
        fi
        cp -- "$subs2" "$DIR/subtitles2$sub2_ext" || { logline "subs2 copy failed"; return 2; }
      fi
      sub2_file="$DIR/subtitles2$sub2_ext"
      printf '%s\t%s\t%s\n' "${subs2_title:-$(basename -- "$subs2")}" eng "$sub2_ext" > "$DIR/subs2.meta"
    fi
    if [[ -n $sub1_file || -n $sub2_file ]]; then
      local -a fcmd=("$PY" "$ROOT/resolve_fonts.py" "$DIR")
      [[ -n $sub1_file ]] && fcmd+=(--ass "$sub1_file")
      [[ -n $sub2_file ]] && fcmd+=(--ass "$sub2_file")
      if [[ -n $font_dirs ]]; then
        local -a fdarr=() fd
        IFS=':' read -r -a fdarr <<< "$font_dirs"
        for fd in "${fdarr[@]}"; do
          [[ -z $fd ]] && continue
          fd=$(resolve "$fd")
          fcmd+=(--font-dir "$fd")
        done
      fi
      "${fcmd[@]}" > "$DIR/fonts.log" 2>&1 \
        || { logline "font resolution failed (see fonts.log)"; return 2; }
    else
      rm -f "$DIR/fonts.tsv"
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

    # The dialogue must follow the speech. Whisper needs the CUDA library path
    # that bin/python-whisper sets; with a cached transcript any Python will do.
    local -a wpy=("$PY")
    if "$ROOT/bin/python-whisper" -c '' 2>/dev/null; then wpy=("$ROOT/bin/python-whisper"); fi
    local sfile
    : > "$DIR/speech_check.log"
    for sfile in "$DIR"/subtitles.ass "$DIR"/subtitles.ssa "$DIR"/subtitles2.ass "$DIR"/subtitles2.ssa; do
      [[ -f $sfile ]] || continue
      if ! "${wpy[@]}" "$ROOT/verify_subs.py" --gate --audio "$DIR/target_audio.mka" \
          --subs "$sfile" --style "${dialogue_styles:-def2}" --cache "$DIR/whisper.json" \
          --language "${WHISPER_LANGUAGE:-ja}" --device "${WHISPER_DEVICE:-cuda}" \
          --compute-type "${WHISPER_COMPUTE:-float16}" >> "$DIR/speech_check.log" 2>&1; then
        logline "dialogue does not follow the speech, or could not be checked: see $DIR/speech_check.log"
        echo "$out" > "$DIR/needs_review"
        echo "ep$ep: NEEDS_REVIEW ($DIR/speech_check.log)"
        return 3
      fi
    done
    local part="${out%.mkv}.part.mkv"
    rm -f "$part"

    local -A IDX=()
    local j
    for ((j = 0; j < ${#LABELS[@]}; j++)); do IDX[${LABELS[$j]}]=$((j + 1)); done
    local -a mm=()       # what the mux writes: type, label, title, default per stream

    # Output audio order: tokens are target, a label, or a label prefix.
    local -a aorder=()
    local tok l found
    if [[ -n $audio_order ]]; then
      local -a toks=()
      IFS=',' read -r -a toks <<< "$audio_order"
      for tok in "${toks[@]}"; do
        tok=${tok//[[:space:]]/}
        [[ -z $tok ]] && continue
        if [[ $tok == target || -n ${IDX[$tok]:-} ]]; then
          aorder+=("$tok")
        else
          found=0
          for l in "${LABELS[@]}"; do
            if [[ $l == "$tok"_* ]]; then aorder+=("$l"); found=1; fi
          done
          (( found )) || { logline "audio_order token '$tok' matches no audio track"; return 2; }
        fi
      done
    else
      aorder=(target "${LABELS[@]}")
    fi
    local -A seen=()
    for tok in "${aorder[@]}"; do
      if [[ -n ${seen[$tok]:-} ]]; then
        logline "audio_order lists '$tok' more than once"; return 2
      fi
      seen[$tok]=1
    done
    if (( ${#aorder[@]} != ${#LABELS[@]} + 1 )); then
      logline "audio_order must list all $(( ${#LABELS[@]} + 1 )) audio tracks (target + ${LABELS[*]})"; return 2
    fi

    # Title overrides: token=title, token is target or a label.
    local -A TITLE_OV=()
    if [[ -n $audio_titles ]]; then
      local -a items=()
      local it okey oval
      IFS=';' read -r -a items <<< "$audio_titles"
      for it in "${items[@]}"; do
        [[ -z ${it//[[:space:]]/} ]] && continue
        if [[ $it != *=* ]]; then logline "audio_titles item has no '=': $it"; return 2; fi
        okey=${it%%=*}; okey=${okey//[[:space:]]/}; oval=${it#*=}
        if [[ $okey != target && -z ${IDX[$okey]:-} ]]; then
          logline "audio_titles key '$okey' matches no audio track"; return 2
        fi
        TITLE_OV[$okey]=$oval
      done
    fi

    # Inputs: 0 target, 1..n synced FLAC, then subs, subs2, chapters.
    local cmd=(ffmpeg -v error -nostdin -n -i "$target")
    local nxt=1 label
    for label in "${LABELS[@]}"; do
      cmd+=(-i "$DIR/fix_$label/synced.flac")
      nxt=$((nxt + 1))
    done
    local subs_file="" subs_ext="" subs_in=-1
    if [[ -n $subs ]]; then
      if [[ -f "$DIR/subtitle.meta" ]]; then
        IFS=$'\t' read -r _ _ subs_ext < "$DIR/subtitle.meta" || true
      fi
      subs_file="$DIR/subtitles${subs_ext:-.${subs##*.}}"
      [[ -f $subs_file ]] || { logline "missing subtitle file: $subs_file"; return 2; }
      subs_in=$nxt
      cmd+=(-i "$subs_file")
      nxt=$((nxt + 1))
    fi
    local subs2_file="" subs2_ext="" subs2_in=-1
    if [[ -n $subs2 ]]; then
      if [[ -f "$DIR/subs2.meta" ]]; then
        IFS=$'\t' read -r _ _ subs2_ext < "$DIR/subs2.meta" || true
      fi
      subs2_file="$DIR/subtitles2${subs2_ext:-.${subs2##*.}}"
      [[ -f $subs2_file ]] || { logline "missing second subtitle file: $subs2_file"; return 2; }
      subs2_in=$nxt
      cmd+=(-i "$subs2_file")
      nxt=$((nxt + 1))
    fi
    local chap_in=-1
    if [[ -s "$DIR/chapters.ffmeta" ]]; then
      chap_in=$nxt
      cmd+=(-f ffmetadata -i "$DIR/chapters.ffmeta")
      nxt=$((nxt + 1))
    fi

    cmd+=(-map 0:v:0)
    for tok in "${aorder[@]}"; do
      if [[ $tok == target ]]; then cmd+=(-map 0:a:0); else cmd+=(-map "${IDX[$tok]}:a:0"); fi
    done
    if (( subs_in >= 0 )); then cmd+=(-map "$subs_in:s:0"); fi
    if (( subs2_in >= 0 )); then cmd+=(-map "$subs2_in:s:0"); fi
    cmd+=(-c copy)
    if (( chap_in >= 0 )); then cmd+=(-map_chapters "$chap_in"); else cmd+=(-map_chapters 0); fi

    local t_title t_lang
    t_title=$(ffprobe -v error -select_streams a:0 -show_entries stream_tags=title \
      -of default=nw=1:nk=1 "$target" | head -n 1 || true)
    t_lang=$(ffprobe -v error -select_streams a:0 -show_entries stream_tags=language \
      -of default=nw=1:nk=1 "$target" | head -n 1 || true)
    [[ -z $t_title ]] && t_title="$(basename -- "$target") original audio"
    [[ -z $t_lang ]] && t_lang=jpn
    local oa=0
    for tok in "${aorder[@]}"; do
      local atitle="" alang=""
      if [[ $tok == target ]]; then
        atitle=${TITLE_OV[target]:-$t_title}
        alang=$t_lang
      else
        local sdesc stitle slang
        sdesc=$(awk -F'\t' -v l="$tok" '$2 == l {print $4; exit}' "$DIR/streams.tsv")
        stitle=$(awk -F'\t' -v l="$tok" '$2 == l {print $5; exit}' "$DIR/streams.tsv")
        slang=$(awk -F'\t' -v l="$tok" '$2 == l {print $6; exit}' "$DIR/streams.tsv")
        if [[ -n ${TITLE_OV[$tok]:-} ]]; then
          atitle=${TITLE_OV[$tok]}
        elif [[ -n $stitle ]]; then
          atitle=$stitle
        else
          atitle="${sdesc:-$tok} (synced)"
        fi
        alang=${slang:-jpn}
      fi
      cmd+=(-metadata:s:a:$oa title="$atitle" -metadata:s:a:$oa language="$alang")
      if (( oa == 0 )); then cmd+=(-disposition:a:$oa default); else cmd+=(-disposition:a:$oa 0); fi
      mm+=("audio"$'\t'"$tok"$'\t'"$atitle"$'\t'"$(( oa == 0 ? 1 : 0 ))")
      oa=$((oa + 1))
    done

    local so=0 s_title s_lang
    if [[ -n $subs_file ]]; then
      s_title=""; s_lang=""
      if [[ -f "$DIR/subtitle.meta" ]]; then
        IFS=$'\t' read -r s_title s_lang _ < "$DIR/subtitle.meta" || true
      fi
      [[ -n $subs_title ]] && s_title=$subs_title
      cmd+=(-metadata:s:s:$so language="${s_lang:-eng}"
            -metadata:s:s:$so title="${s_title:-$(basename -- "$subs")}")
      if (( so == 0 )); then cmd+=(-disposition:s:$so default); else cmd+=(-disposition:s:$so 0); fi
      mm+=("subtitle"$'\t'"subs"$'\t'"${s_title:-$(basename -- "$subs")}"$'\t'"$(( so == 0 ? 1 : 0 ))")
      so=$((so + 1))
    fi
    if [[ -n $subs2_file ]]; then
      s_title=""; s_lang=""
      if [[ -f "$DIR/subs2.meta" ]]; then
        IFS=$'\t' read -r s_title s_lang _ < "$DIR/subs2.meta" || true
      fi
      cmd+=(-metadata:s:s:$so language="${s_lang:-eng}"
            -metadata:s:s:$so title="${s_title:-$(basename -- "$subs2")}")
      if (( so == 0 )); then cmd+=(-disposition:s:$so default); else cmd+=(-disposition:s:$so 0); fi
      mm+=("subtitle"$'\t'"subs2"$'\t'"${s_title:-$(basename -- "$subs2")}"$'\t'"$(( so == 0 ? 1 : 0 ))")
      so=$((so + 1))
    fi

    local fname fmime nfont=0
    if [[ -s "$DIR/fonts.tsv" ]]; then
      while IFS=$'\t' read -r fname fmime; do
        [[ -z $fname ]] && continue
        cmd+=(-attach "$DIR/fonts/$fname" -metadata:s:t:$nfont mimetype="$fmime"
              -metadata:s:t:$nfont filename="$fname")
        nfont=$((nfont + 1))
      done < "$DIR/fonts.tsv"
    fi
    if [[ -n $cover_from ]]; then
      local csrc="" cfile="" cmime="" cname=""
      case "$cover_from" in
        target) csrc=$target ;;
        src1) csrc=$src1 ;;
        src2) csrc=$src2 ;;
        *) csrc=$(resolve "$cover_from") ;;
      esac
      [[ -n $csrc && -f $csrc ]] || { logline "cover_from source not found: ${csrc:-$cover_from}"; return 2; }
      case "${csrc,,}" in
        *.jpg|*.jpeg) cfile="$DIR/cover.jpg"; cmime="image/jpeg"; cname="cover.jpg"; cp -- "$csrc" "$cfile" ;;
        *.png) cfile="$DIR/cover.png"; cmime="image/png"; cname="cover.png"; cp -- "$csrc" "$cfile" ;;
        *)
          local cmeta
          cmeta=$("$PY" "$ROOT/cover.py" "$csrc" "$DIR") \
            || { logline "cover extract failed: $csrc"; return 2; }
          IFS=$'\t' read -r cfile cmime cname <<< "$cmeta" ;;
      esac
      [[ -n $cfile && -s $cfile ]] || { logline "cover file missing: ${cfile:-}"; return 2; }
      cmd+=(-attach "$cfile" -metadata:s:t:$nfont mimetype="${cmime:-image/jpeg}")
      if [[ -n $cname ]]; then cmd+=(-metadata:s:t:$nfont filename="$cname"); fi
      nfont=$((nfont + 1))
    fi

    # What the mux means to write; audit.py checks the finished file against it.
    if ! "$PY" - "$DIR/mux.json" "${chapters_from:-target}" "${mm[@]}" <<'PY'
import json, sys
out, chapters, entries = sys.argv[1], sys.argv[2], sys.argv[3:]
streams = [{"type": "video"}]
for e in entries:
    kind, label, title, default = e.split('\t', 3)
    streams.append({"type": kind, "label": label, "title": title, "default": default == '1'})
json.dump({"streams": streams, "chapters": {"from": chapters}}, open(out, 'w'), ensure_ascii=False)
PY
    then
      logline "cannot write mux.json"; return 2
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
    mv -- "$part" "$out" || { logline "rename failed: $part -> $out"; return 2; }
    mark mux
    logline "done: $out"
  fi
  echo "ep$ep: OK ($out)"
  return 0
}

# ---- manifest loop --------------------------------------------------------
norm_ep() {  # drop all leading zeros: 001 -> 1, 000 -> 0
  local e=$1
  while [[ $e == 0?* ]]; do e=${e#0}; done
  printf '%s' "${e:-0}"
}

declare -A WANT=() FOUND=()
if [[ -n $ONLY ]]; then
  IFS=',' read -r -a want_arr <<< "$ONLY"
  for e in "${want_arr[@]}"; do WANT[$(norm_ep "$e")]=1; done
fi

# Parse TSV with Python so empty columns do not collapse (tab is a whitespace
# IFS character in bash). Records are separated from fields with \x1f.
mapfile -t ROWS < <("$PY" - "$MANIFEST" <<'PY'
import sys
for raw in open(sys.argv[1], encoding='utf-8-sig'):
    line = raw.rstrip('\r\n')
    if not line.strip():
        continue
    cols = (line.split('\t') + [''] * 22)[:22]
    out = '\x1f'.join(c.strip() for c in cols) + '\n'
    sys.stdout.buffer.write(out.encode('utf-8'))
PY
)

ok=0; review=0; failed=0; ran=0
failed_eps=()

for row in "${ROWS[@]}"; do
  IFS=$'\x1f' read -r ep target src1 src2 out subs subs_ref sync_args chapters_from \
    subs2 subs2_title audio_order audio_titles cover_from font_dirs subs_title \
    subs_plan subs_overrides subs2_overrides subs_lift dialogue_styles caption_styles <<< "$row"
  [[ -z ${ep:-} || $ep == ep || $ep == \#* ]] && continue
  ep=$(norm_ep "$ep")
  if [[ -n $ONLY && -z ${WANT[$ep]:-} ]]; then continue; fi
  FOUND[$ep]=1
  target=$(resolve "$target"); src1=$(resolve "${src1:-}"); src2=$(resolve "${src2:-}")
  out=$(resolve "${out:-}"); subs=$(resolve "${subs:-}"); subs2=$(resolve "${subs2:-}")
  subs_plan=$(resolve "${subs_plan:-}")
  subs_overrides=$(resolve_list "${subs_overrides:-}")
  subs2_overrides=$(resolve_list "${subs2_overrides:-}")
  ran=$((ran + 1))
  set +e
  run_episode "$(printf '%03d' "$ep")" "$target" "$src1" "$src2" "$out" "$subs" \
    "${subs_ref:-}" "${sync_args:-}" "${chapters_from:-}" "${subs2:-}" "${subs2_title:-}" \
    "${audio_order:-}" "${audio_titles:-}" "${cover_from:-}" "${font_dirs:-}" "${subs_title:-}" \
    "${subs_plan:-}" "${subs_overrides:-}" "${subs2_overrides:-}" "${subs_lift:-}" \
    "${dialogue_styles:-}" "${caption_styles:-}"
  rc=$?
  set -e
  case $rc in
    0) ok=$((ok + 1)) ;;
    3) review=$((review + 1)); failed_eps+=("ep$ep:NEEDS_REVIEW") ;;
    *) failed=$((failed + 1)); failed_eps+=("ep$ep:FAILED") ;;
  esac
done

missing=()
for e in "${!WANT[@]}"; do [[ -n ${FOUND[$e]:-} ]] || missing+=("$e"); done
if (( ${#missing[@]} )); then
  echo "requested episodes not in the manifest: ${missing[*]}" >&2
fi

if [[ $DRY_RUN -eq 0 ]]; then
  echo "summary: ok=$ok needs_review=$review failed=$failed (episodes=$ran) work=$WORK"
  (( ${#failed_eps[@]} )) && echo "attention: ${failed_eps[*]}"
fi
[[ $failed -eq 0 && $review -eq 0 && ${#missing[@]} -eq 0 ]]
