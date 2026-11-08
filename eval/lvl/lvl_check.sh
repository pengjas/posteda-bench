#!/bin/bash
# ============================================================================
# lvl_check.sh - ASAP7 layout-vs-layout (LVL) equivalence gate, single entry point.
#
# Answers ONE question: did the agent's edit preserve the circuit that the golden
# layout describes?  It says nothing about how many DRC errors remain - that is
# `final_errors_num` in eval_drc_sr.sh and it stays authoritative for DRC success.
#
# Usage:
#   lvl_check.sh --golden <gds> --modified <gds>
#                [--task-dir <dir>]     # benchmark task dir; reads info.json for
#                                       #   init_cell_name -> TOP_CELL (pins the top
#                                       #   cell by NAME instead of by bbox area)
#                [--tiers 1,2]          # default 1,2,3
#                [--out-json <path>]    # default ./lvl.json
#                [--status-file <path>] # default: <out-json dir>/lvl_status.txt
#                [--timeout <sec>]      # default 1800
#                [--quiet]
#
# Exit codes (house style, cf. eval/equiv/check_equiv.sh):
#   0  PASS           equivalent on every hard check that ran
#   1  FAIL           a hard check found a difference - the circuit changed
#   2  INDETERMINATE  no verdict could be reached: checker ERROR, unreadable or
#                     missing input GDS, timeout, or a hard check skipped by a
#                     size cap.  NEVER evidence of equivalence.
#   3  usage error    bad or missing command-line arguments
#   4  NA             the GOLDEN layout has no circuit at all (0 instances, 0 nets
#                     with terminals), so circuit equivalence is undefined.
#
#   *** WHY NA GETS ITS OWN CODE 4 AND NOT 0 ***
#   20 of the 70 benchmark tasks (all of drc_essential/L1) are single-polygon synthetic
#   layouts with no circuit.  Returning 0 there would let "NA" be read as "PASS"
#   by any caller that tests `if lvl_check.sh ...; then`.  4 is outside the 0..3
#   vocabulary on purpose: a caller that does not know about it will not silently
#   count it as success.  NA is ALSO a flagged field in the JSON
#   (`"lvl_status":"NA"`, `"na":true`) and the first token of the status file, so
#   it can be handled either way.  NA is never a rejection either - it must be
#   excluded from equivalence denominators, not counted as a failure.
#   Tier 0 (per-layer geometry inventory + port-label multiset) still runs and
#   still hard-FAILs on an NA task, so "delete everything" cannot come back NA.
#
# Environment passthrough (all optional, see the asap7_lvl.py header):
#   THREADS[2] QUANT_NM[2] STRICT_FILL[0] T1_MOVE_IS_FAIL[0] AREA_KEEP[0.5]
#   CENSUS_AREA_TOL[0.25] T3_ENFORCE[auto] T3_MAX_INST T3_MAX_DEV
#   SD_CONTACT[sdt] ALLOW_MULTI_TOP[0] TOP_CELL LVL_PY KLAYOUT
# ============================================================================
set -u

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LVL_PY="${LVL_PY:-$HERE/asap7_lvl.py}"
SUMMARIZE="${LVL_SUMMARIZE:-$HERE/lvl_summarize.py}"
KLAYOUT="${KLAYOUT:-klayout}"

GOLDEN=""; MODIFIED=""; TASK_DIR=""; TIERS="${TIERS:-1,2,3}"
OUT_JSON=""; STATUS_FILE=""; TIMEOUT_S="${LVL_TIMEOUT:-1800}"; QUIET=0

usage() {
    sed -n '3,45p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//' >&2
    exit 3
}

while [ "$#" -gt 0 ]; do
    case "$1" in
        --golden)      GOLDEN="${2:-}";      shift 2 || usage ;;
        --modified)    MODIFIED="${2:-}";    shift 2 || usage ;;
        --task-dir)    TASK_DIR="${2:-}";    shift 2 || usage ;;
        --tiers)       TIERS="${2:-}";       shift 2 || usage ;;
        --out-json)    OUT_JSON="${2:-}";    shift 2 || usage ;;
        --status-file) STATUS_FILE="${2:-}"; shift 2 || usage ;;
        --timeout)     TIMEOUT_S="${2:-}";   shift 2 || usage ;;
        --quiet)       QUIET=1;              shift ;;
        -h|--help)     usage ;;
        *) echo "ERROR: unknown argument '$1'" >&2; usage ;;
    esac
done

[ -n "$GOLDEN" ]   || { echo "ERROR: --golden is required" >&2; usage; }
[ -n "$MODIFIED" ] || { echo "ERROR: --modified is required" >&2; usage; }
[ -f "$LVL_PY" ]   || { echo "ERROR: checker not found: $LVL_PY" >&2; usage; }
case "$TIERS" in
    *[!0-9,]*|"") echo "ERROR: --tiers must be a comma-separated digit list, got '$TIERS'" >&2; usage ;;
esac

[ -n "$OUT_JSON" ] || OUT_JSON="./lvl.json"
mkdir -p "$(dirname "$OUT_JSON")" 2>/dev/null
[ -n "$STATUS_FILE" ] || STATUS_FILE="$(dirname "$OUT_JSON")/lvl_status.txt"

# --- TOP_CELL: pin the top cell by name so an unreferenced pristine twin of an
#     emptied top cell cannot be compared instead of the real one.
TOP_CELL="${TOP_CELL:-}"
if [ -z "$TOP_CELL" ] && [ -n "$TASK_DIR" ] && [ -f "$TASK_DIR/info.json" ]; then
    TOP_CELL=$(python3 -c 'import json,sys
try:
    print(json.load(open(sys.argv[1])).get("init_cell_name") or "")
except Exception:
    print("")' "$TASK_DIR/info.json" 2>/dev/null)
fi

emit() {   # emit <VERDICT> <exit_code> <reason>
    local v="$1" rc="$2" reason="$3"
    python3 "$SUMMARIZE" --emit --verdict "$v" --exit-code "$rc" \
        --golden "$GOLDEN" --modified "$MODIFIED" --tiers "$TIERS" \
        --task-dir "$TASK_DIR" --top-cell "$TOP_CELL" --checker "$LVL_PY" \
        --out-json "$OUT_JSON" --status-file "$STATUS_FILE" \
        --wall "$WALL" --reason "$reason" --quiet-flag "$QUIET"
    exit "$rc"
}

WALL=0
if [ ! -f "$GOLDEN" ]; then
    emit ERROR 2 "golden GDS not found: $GOLDEN"
fi
if [ ! -f "$MODIFIED" ]; then
    emit ERROR 2 "modified GDS not found: $MODIFIED"
fi
if [ ! -s "$GOLDEN" ] || [ ! -s "$MODIFIED" ]; then
    emit ERROR 2 "input GDS is empty (gold=$(stat -c%s "$GOLDEN" 2>/dev/null) bytes, gate=$(stat -c%s "$MODIFIED" 2>/dev/null) bytes)"
fi

RAW_JSON="${OUT_JSON}.checker.json"
LOG="${OUT_JSON}.log"
# Clear stale outputs first: a leftover verdict from an earlier invocation must
# never be mistaken for this one's.
rm -f "$RAW_JSON" "$OUT_JSON" "$STATUS_FILE"
T_START=$(date +%s.%N)

TOP_CELL="$TOP_CELL" \
GOLD="$GOLDEN" GATE="$MODIFIED" OUT="$RAW_JSON" TIERS="$TIERS" \
THREADS="${THREADS:-2}" PYTHONHASHSEED=0 \
timeout "$TIMEOUT_S" "$KLAYOUT" -b -r "$LVL_PY" > "$LOG" 2>&1
KRC=$?

WALL=$(python3 -c "import sys;print('%.2f'%(float(sys.argv[1])-float(sys.argv[2])))" \
        "$(date +%s.%N)" "$T_START" 2>/dev/null || echo 0)

if [ "$KRC" -eq 124 ] || [ "$KRC" -eq 137 ]; then
    emit INDETERMINATE 2 "checker exceeded --timeout ${TIMEOUT_S}s (killed); no verdict"
fi

# The checker writes a verdict JSON on every path including ERROR. If it is
# missing the checker did not even start (bad klayout, OOM kill) -> never PASS.
if [ ! -s "$RAW_JSON" ]; then
    emit ERROR 2 "checker produced no verdict JSON (klayout rc=$KRC); see $LOG"
fi

python3 "$SUMMARIZE" --from-checker "$RAW_JSON" \
    --golden "$GOLDEN" --modified "$MODIFIED" --tiers "$TIERS" \
    --task-dir "$TASK_DIR" --top-cell "$TOP_CELL" --checker "$LVL_PY" \
    --out-json "$OUT_JSON" --status-file "$STATUS_FILE" \
    --wall "$WALL" --klayout-rc "$KRC" --quiet-flag "$QUIET"
RC=$?

# The raw checker JSON is embedded verbatim under "checker_result" in $OUT_JSON and
# the checker's one-line stdout is reproduced above, so both sidecars are redundant
# on a clean run. Keep them when something went wrong, or with LVL_KEEP_RAW=1.
if [ "${LVL_KEEP_RAW:-0}" != "1" ]; then
    rm -f "$RAW_JSON"
    [ "$KRC" -eq 0 ] && [ "$RC" -ne 2 ] && rm -f "$LOG"
fi
exit "$RC"
