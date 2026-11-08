#!/usr/bin/env python3
"""Helper for lvl_check.sh: normalise a checker verdict into the wrapper contract.

Plain CPython (NOT klayout batch) - it only reads JSON. Two modes:

  --emit --verdict V --exit-code N --reason "..."   synthesise a wrapper verdict
                                                    (missing input, timeout, ...)
  --from-checker <checker.json>                     wrap a real checker verdict

Both write:
  * <out-json>      the wrapper JSON  (checker payload under "checker_result")
  * <status-file>   one line: "<VERDICT> <exit_code> <reason>"
and print ONE summary line to stdout. Exit code is the wrapper exit code, so
lvl_check.sh can just `exit $?`.

Verdict -> exit code:  PASS 0 | FAIL 1 | INDETERMINATE,ERROR 2 | NA 4
(3 is reserved for usage errors and is only produced by lvl_check.sh itself.)
"""
import argparse
import json
import os
import sys

EXIT = {"PASS": 0, "FAIL": 1, "INDETERMINATE": 2, "ERROR": 2, "NA": 4}


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--emit", action="store_true")
    p.add_argument("--from-checker", default="")
    p.add_argument("--verdict", default="")
    p.add_argument("--exit-code", type=int, default=2)
    p.add_argument("--reason", default="")
    p.add_argument("--golden", default="")
    p.add_argument("--modified", default="")
    p.add_argument("--tiers", default="")
    p.add_argument("--task-dir", default="")
    p.add_argument("--top-cell", default="")
    p.add_argument("--checker", default="")
    p.add_argument("--out-json", default="lvl.json")
    p.add_argument("--status-file", default="")
    p.add_argument("--wall", default="0")
    p.add_argument("--klayout-rc", type=int, default=0)
    p.add_argument("--quiet-flag", default="0")
    a = p.parse_args()

    ck = {}
    if a.from_checker:
        try:
            ck = json.load(open(a.from_checker))
        except Exception as e:
            ck = {}
            a.verdict = "ERROR"
            a.reason = "verdict JSON unreadable (%s: %s)" % (type(e).__name__, e)
    if not a.verdict:
        a.verdict = ck.get("verdict", "ERROR")
        a.reason = str(ck.get("reason", ""))

    v = a.verdict if a.verdict in EXIT else "ERROR"
    if v != a.verdict:
        a.reason = "unknown checker verdict %r; treated as ERROR. %s" % (a.verdict, a.reason)
    rc = EXIT[v]

    out = {
        "lvl_status": v,
        "na": v == "NA",
        "equivalent": v == "PASS",
        "exit_code": rc,
        "reason": a.reason,
        "golden": os.path.abspath(a.golden) if a.golden else "",
        "modified": os.path.abspath(a.modified) if a.modified else "",
        "task_dir": os.path.abspath(a.task_dir) if a.task_dir else "",
        "top_cell": a.top_cell,
        "tiers": a.tiers,
        "checker": os.path.abspath(a.checker) if a.checker else "",
        "wall_s": float(a.wall or 0),
        "klayout_rc": a.klayout_rc,
        "warnings": ck.get("warnings", []),
        "advisory_findings": ck.get("advisory_findings", []),
        "advisory_fail": ck.get("advisory_fail", False),
        "skipped_hard_checks": ck.get("skipped_hard_checks", []),
        "schema": "lvl_check/1",
    }
    # Keep the full tier detail so a paper table can be rebuilt without re-running.
    if ck:
        out["checker_result"] = ck

    try:
        d = os.path.dirname(os.path.abspath(a.out_json))
        if d:
            os.makedirs(d, exist_ok=True)
        with open(a.out_json, "w") as fh:
            json.dump(out, fh, indent=1, sort_keys=True)
    except Exception as e:
        print("LVL WARN: could not write %s (%s)" % (a.out_json, e), file=sys.stderr)

    if a.status_file:
        try:
            with open(a.status_file, "w") as fh:
                fh.write("%s %d %s\n" % (v, rc, out["reason"].replace("\n", " ")[:400]))
        except Exception as e:
            print("LVL WARN: could not write %s (%s)" % (a.status_file, e), file=sys.stderr)

    if a.quiet_flag != "1":
        print("LVL %-13s exit=%d gold=%s gate=%s tiers=%s wall=%ss :: %s" % (
            v, rc, os.path.basename(a.golden), os.path.basename(a.modified),
            a.tiers, out["wall_s"], out["reason"].replace("\n", " ")[:200]))
    return rc


if __name__ == "__main__":
    sys.exit(main())
