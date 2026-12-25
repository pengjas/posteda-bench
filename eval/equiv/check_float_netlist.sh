#!/bin/bash
# Check the actual ASAP7 synthesis result against the benchmark RTL. Use the
# flow's Liberty files for the cell logic, never models from the submission.
# Usage: check_float_netlist.sh ORIGINAL_SRC NETLIST ORFS_IMAGE [ORFS_FLOW_DIR]
# As in check_equiv.sh, 1 is a functional failure and 3 is a checker error.
set -u
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if (( $# < 3 || $# > 4 )); then
    echo "Expected reference sources, synthesized netlist, ORFS image and optional flow directory" >&2
    exit 3
fi
if [[ ! -f "$2" || ! -s "$2" || -L "$2" ]]; then
    echo "Missing or invalid synthesized netlist: $2" >&2
    exit 3
fi
tmp=$(mktemp -d -t float_netlist_XXXXXX) || exit 3
trap 'rm -rf "$tmp"' EXIT
cp -- "$2" "$tmp/netlist.v" || exit 3

# The benchmark mounts a local ORFS checkout. Standalone scoring instead
# uses the platform baked into the pinned image. Neither needs agent files.
lib=/OpenROAD-flow-scripts/flow/platforms/asap7/lib/NLDM
mount=()
if [[ -n ${4:-} ]]; then
    platform="$4/platforms/asap7/lib/NLDM"
    [[ -d "$platform" ]] || { echo "Missing ASAP7 library: $platform" >&2; exit 3; }
    mount=(-v "$platform:$lib:ro")
fi
if ! timeout 120 docker run --rm --network=none --pull=never -u "$(id -u):$(id -g)" \
    "${mount[@]}" "$3" bash -ec '
        source /OpenROAD-flow-scripts/env.sh >/dev/null
        cd /tmp
        for family in RVT LVT SLVT; do
            for file in "$1"/asap7sc7p5t_*_"${family}"_FF_nldm_*.lib*; do
                name=$(basename "$file" .gz)
                gzip -dcf "$file" > "$name"
                echo "read_liberty -ignore_miss_func -ignore_miss_dir -ignore_miss_data_latch $name" >> cells.ys
            done
        done
        echo "write_verilog -noattr cells.v" >> cells.ys
        yosys -q -s cells.ys >&2
        cat cells.v
    ' cells "$lib" > "$tmp/cells.v" || [[ ! -s "$tmp/cells.v" ]]; then
    echo "Could not generate ASAP7 cell models" >&2
    exit 3
fi
# read_liberty emits internal Yosys primitives for the clock-gate latches.
cat >> "$tmp/cells.v" <<'VERILOG'
module \$_DLATCH_N_ (input D, E, output reg Q);
    always @* if (!E) Q <= D;
endmodule
module \$_DLATCH_P_ (input D, E, output reg Q);
    always @* if (E) Q <= D;
endmodule
VERILOG

bash "$here/check_equiv.sh" "$1" "$tmp" float_multi
