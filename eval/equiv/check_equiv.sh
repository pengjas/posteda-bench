#!/bin/bash
# RTL functional-equivalence sanity check for the PPA agent.
#
# Usage: check_equiv.sh <orig_src_dir> <mod_src_dir> <design_name>
#
# Exit codes:
#   0  = simulated and matched
#   1  = FAIL: modified simulation failed or outputs differed
#   2  = FAIL: could not build orig or mod design (syntax error etc.)
#   3  = usage, missing input or checker error
#
# These are bounded simulations. Compare CPU memory transactions in order
# and allow a fixed latency offset for cycle-stamped traces.

set -u

EQUIV_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TB_DIR="$EQUIV_DIR/tb"

# Language level defaults to 2012 to accept .sv + logic + packages.
IVERILOG_LANG="${IVERILOG_LANG:-2012}"

if [ "$#" -ne 3 ]; then
    echo "Usage: $0 <orig_src_dir> <mod_src_dir> <design_name>" >&2
    exit 3
fi

ORIG_DIR="$1"
MOD_DIR="$2"
DESIGN="$3"
TB_FILE="$TB_DIR/${DESIGN}_tb.v"
RUN_DIR="$(mktemp -d -t equiv_${DESIGN}_XXXXXX)" || exit 3
ulimit -c 0
trap 'rm -rf "$RUN_DIR"' EXIT

if [ ! -f "$TB_FILE" ]; then
    echo "ERROR: no TB for design '$DESIGN'" >&2
    exit 3
fi
if [ ! -d "$ORIG_DIR" ] || [ ! -d "$MOD_DIR" ]; then
    echo "ERROR: missing src dir (orig=$ORIG_DIR mod=$MOD_DIR)" >&2
    exit 3
fi

case "$DESIGN" in
    ibex_core|riscv_top) MODE="transactions" ;;
    fsm|ethmac|uart|jpeg_encoder) MODE="sweep" ;;
    *) MODE="event" ;;
esac

compile_cpu() {
    local label="$1" srcdir="$2" out="$3"
    local args=() file
    if [ "$DESIGN" = ibex_core ]; then
        # Match the benchmark's source list. Declare the package before
        # any module that imports it, and only include the required prim.
        args+=("-I$srcdir/vendor/lowrisc_ip/prim/rtl" "$srcdir/ibex_pkg.sv")
        for file in "$srcdir"/*.sv; do
            [ "$file" = "$srcdir/ibex_pkg.sv" ] || args+=("$file")
        done
        args+=("$srcdir/syn/rtl/prim_clock_gating.v")
    else
        # The supplied dmem drives we_mem and mem_out procedurally.
        args+=(-Wno-PROCASSWIRE "$srcdir"/*.v)
    fi
    CCACHE_TEMPDIR="$RUN_DIR" CCACHE_DIR="$RUN_DIR/ccache" \
        timeout 180 verilator --binary --timing -j 2 --top-module equiv_tb \
        -Wno-fatal --Mdir "$RUN_DIR/${label}_obj" -o "$out" \
        "${args[@]}" "$TB_DIR/rv32_program.v" "$TB_FILE"
}

compile() {
    local label="$1" srcdir="$2" out="$3"
    if [ "$MODE" = transactions ]; then
        compile_cpu "$label" "$srcdir" "$out"
        return $?
    fi
    # Pick up .v and .sv; skip include/ (headers pulled in via `include).
    mapfile -t srcs < <(find "$srcdir" \
        \( -name '*.v' -o -name '*.sv' \) -type f \
        -not -path '*/include/*' | sort)
    if [ "${#srcs[@]}" -eq 0 ]; then
        echo "ERROR: no .v/.sv files in $srcdir" >&2
        return 1
    fi
    local inc_args=()
    while IFS= read -r d; do
        inc_args+=( -I "$d" )
    done < <(find "$srcdir" -type d)
    if [ "$DESIGN" = jpeg_encoder ]; then
        # The JPEG sources use #1 delays without specifying a timescale.
        # Compile the TB first so the DUT inherits its nanosecond units.
        srcs=("$TB_FILE" "${srcs[@]}")
    else
        srcs+=("$TB_FILE")
    fi
    iverilog -g"$IVERILOG_LANG" -Wno-timescale -o "$out" "${inc_args[@]}" \
        -s equiv_tb "${srcs[@]}"
}

run() {
    local binary="$1" log="$2"
    local command=("$binary")
    if [ "$MODE" != transactions ]; then command=(vvp -n "$binary"); fi
    timeout 60 "${command[@]}" +LOG="$log" > "${log}.stdout" 2>&1 || return 1
    [ -s "$log" ] || return 1
    case "$DESIGN" in
        adder_pipe_64bit|multi_16bit|float_multi|gcd|ibex_core|riscv_top|jpeg_encoder|uart)
            # A premature $finish may otherwise produce a matching prefix.
            grep -qx EQUIV_DONE "${log}.stdout" || return 1 ;;
    esac
    return 0
}

for label in orig mod; do
    srcdir="$ORIG_DIR"
    if [ "$label" = mod ]; then srcdir="$MOD_DIR"; fi
    if ! compile "$label" "$srcdir" "$RUN_DIR/$label.sim" > "$RUN_DIR/$label.build" 2>&1; then
        echo "FAIL_BUILD_${label^^}"
        tail -60 "$RUN_DIR/$label.build" >&2
        exit 2
    fi
    if ! run "$RUN_DIR/$label.sim" "$RUN_DIR/$label.log"; then
        echo "FAIL: $label simulation failed or incomplete"
        tail -20 "$RUN_DIR/$label.log.stdout" >&2
        if [ "$label" = orig ]; then exit 3; fi
        exit 1
    fi
done

if [ "$MODE" = transactions ] || [ "$DESIGN" = float_multi ]; then
    if cmp -s "$RUN_DIR/orig.log" "$RUN_DIR/mod.log"; then
        echo "PASS: $(wc -l < "$RUN_DIR/orig.log") transactions matched"
        exit 0
    fi
    echo "FAIL: transaction mismatch"
    diff "$RUN_DIR/orig.log" "$RUN_DIR/mod.log" | head -20
    exit 1
fi

if [ "$MODE" = "event" ]; then
    n_orig=$(wc -l < "$RUN_DIR/orig.log")
    n_mod=$(wc -l < "$RUN_DIR/mod.log")
    # If one run produced fewer than half the events of the other, the mod
    # DUT likely deadlocked (handshake broken) — call that a fail even if
    # the shorter prefix happens to match.
    lo=$(( n_orig < n_mod ? n_orig : n_mod ))
    hi=$(( n_orig > n_mod ? n_orig : n_mod ))
    if [ "$hi" -gt 0 ] && [ "$lo" -lt $(( hi / 2 )) ]; then
        echo "FAIL: event-count mismatch (orig=$n_orig mod=$n_mod) — likely deadlock"
        exit 1
    fi
    n="$lo"
    head -n "$n" "$RUN_DIR/orig.log" > "$RUN_DIR/orig.trim"
    head -n "$n" "$RUN_DIR/mod.log"  > "$RUN_DIR/mod.trim"
    if diff -q "$RUN_DIR/orig.trim" "$RUN_DIR/mod.trim" > /dev/null; then
        echo "PASS: $n events matched"
        exit 0
    fi
    echo "FAIL: event-stream mismatch"
    diff "$RUN_DIR/orig.trim" "$RUN_DIR/mod.trim" | head -20
    exit 1
else
    python3 "$EQUIV_DIR/compare.py" --sweep 16 --warmup 8 \
        "$RUN_DIR/orig.log" "$RUN_DIR/mod.log"
    exit $?
fi
