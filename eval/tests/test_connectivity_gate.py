"""Connectivity policy and DRC harness regression tests; no model/EDA runs.

Run with: python3 -B -m unittest discover -s eval/tests -v
"""
import copy
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock


EVAL = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("connectivity_gate", EVAL / "connectivity_gate.py")
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)


def valid_result():
    return {
        "lvl_status": "PASS", "klayout_rc": 0,
        "checker_result": {
            "tiers": [1, 2, 3], "warnings": [], "skipped_hard_checks": [],
            "advisory_fail": False,
            "t0": {"violations": [], "label_texts_lost": [], "label_texts_added": []},
            "t1": {}, "t2": {"nets_gold": 2},
            "t3_policy": {"enforced": True},
            "t3": {"netlist_comparer_equal": True, "devices_gold": 1,
                   "findings": [], "named_net_violations": []},
        },
    }


class ConnectivityPolicyTests(unittest.TestCase):
    def test_complete_circuit_pass(self):
        self.assertEqual(gate.assess(valid_result(), 0)[0], "PASS")

    def test_incomplete_or_advisory_evidence_cannot_pass(self):
        mutations = {
            "partial_klayout_output": lambda d: d.update(klayout_rc=1),
            "missing_tier": lambda d: d["checker_result"].pop("t2"),
            "wrong_tiers": lambda d: d["checker_result"].update(tiers=[1]),
            "advisory": lambda d: d["checker_result"]["t3_policy"].update(enforced=False),
            "comparison_failed": lambda d: d["checker_result"]["t3"].update(netlist_comparer_equal=False),
            "xref_error": lambda d: d["checker_result"]["t3"].update(xref_error="incomplete"),
            "missing_findings": lambda d: d["checker_result"]["t3"].pop("findings"),
            "device_findings": lambda d: d["checker_result"]["t3"].update(findings=["changed"]),
            "skipped_check": lambda d: d["checker_result"].update(skipped_hard_checks=["size cap"]),
            "advisory_failure": lambda d: d["checker_result"].update(advisory_fail=True),
            "unresolved_warning": lambda d: d["checker_result"].update(warnings=["pairing incomplete"]),
            "missing_warnings": lambda d: d["checker_result"].pop("warnings"),
            "malformed_details": lambda d: d.update(checker_result=None),
            "no_connectivity": lambda d: (d["checker_result"]["t2"].update(nets_gold=0),
                                            d["checker_result"]["t3"].update(devices_gold=0)),
        }
        for name, mutate in mutations.items():
            with self.subTest(name=name):
                raw = valid_result()
                mutate(raw)
                self.assertIn(gate.assess(raw, 0)[0], ("ERROR", "INDETERMINATE"))

    def test_moved_instances_and_fillers_pass_once_tiers_2_and_3_pass(self):
        moved = "T1 1 signal cell instance(s) moved/removed"
        filler = "T1 filler/decap instances changed by 2"
        drift = "T2 device census area drift in ['NAND2xp33_ASAP7_75t_R']"
        for warnings in ([moved], [filler], ["T1 3 signal cell instance(s) moved/removed"],
                         [moved, filler, drift]):
            with self.subTest(warnings=warnings):
                raw = valid_result()
                raw["checker_result"]["warnings"] = warnings
                self.assertEqual(gate.assess(raw, 0)[0], "PASS")

    def test_moved_instances_still_need_tiers_2_and_3(self):
        moved = "T1 1 signal cell instance(s) moved/removed"
        cases = {
            "other_warning": (lambda d: d["checker_result"].update(
                warnings=[moved, "T2 move pairing stopped at its work budget; elements left unpaired"]),
                "INDETERMINATE"),
            "devices_differ": (lambda d: d["checker_result"]["t3"].update(netlist_comparer_equal=False),
                               "INDETERMINATE"),
            "device_findings": (lambda d: d["checker_result"]["t3"].update(findings=["count"]),
                                "INDETERMINATE"),
        }
        for name, (mutate, expected) in cases.items():
            with self.subTest(name=name):
                raw = valid_result()
                raw["checker_result"]["warnings"] = [moved]
                mutate(raw)
                self.assertEqual(gate.assess(raw, 0)[0], expected)
        failed = valid_result()
        failed.update(lvl_status="FAIL", reason="T2 net topology changed")
        failed["checker_result"]["warnings"] = [moved]
        self.assertEqual(gate.assess(failed, 1)[0], "FAIL")

    def test_process_failure_cannot_accept_saved_pass(self):
        for rc in (1, 2, 3, 4, 124, 137):
            with self.subTest(rc=rc):
                self.assertEqual(gate.assess(valid_result(), rc)[0], "ERROR")

    def test_rejections_and_unknowns_remain_unsuccessful(self):
        for status in ("FAIL", "ERROR", "INDETERMINATE"):
            with self.subTest(status=status):
                raw = valid_result()
                raw["lvl_status"] = status
                self.assertEqual(gate.assess(raw, gate.EXIT[status])[0], status)

    def test_wrapper_emitted_failures_keep_their_diagnostics(self):
        for status, reason in (("INDETERMINATE", "checker exceeded timeout"),
                               ("ERROR", "modified GDS not found")):
            with self.subTest(status=status):
                self.assertEqual(gate.assess({"lvl_status": status, "reason": reason}, 2),
                                 (status, reason))

    def test_environment_cannot_override_required_policy(self):
        with mock.patch.dict(os.environ, {"PYTHONPATH": ".", "PYTHONHOME": "/invalid",
                                          "TOP_CELL": "wrong", "LVL_PY": "/invalid",
                                          "LVL_SUMMARIZE": "/invalid", "KLAYOUT": "/invalid",
                                          "AREA_KEEP": "0", "T3_ENFORCE": "never"}):
            env = gate.checker_environment()
        for key in ("PYTHONPATH", "PYTHONHOME", "TOP_CELL", "LVL_PY", "LVL_SUMMARIZE", "KLAYOUT"):
            self.assertNotIn(key, env)
        for key, value in gate.POLICY_ENV.items():
            self.assertEqual(env[key], value)

    def test_status_write_failure_does_not_publish_pass_json(self):
        with tempfile.TemporaryDirectory(prefix="posteda-write-test-") as tmp:
            root = Path(tmp)
            status = root / "status"
            status.mkdir()  # A directory cannot receive the status text.
            out = root / "verdict.json"
            with self.assertRaises(OSError):
                gate.write_result(out, status, {"lvl_status": "PASS", "exit_code": 0, "reason": "ok"})
            self.assertFalse(out.exists())

    def test_timeout_still_kills_group_when_pkill_is_unavailable(self):
        with tempfile.TemporaryDirectory(prefix="posteda-timeout-test-") as tmp:
            process = mock.Mock(pid=12345)
            process.wait.side_effect = [subprocess.TimeoutExpired("checker", 1), 0]
            with mock.patch.object(gate.subprocess, "Popen", return_value=process), \
                    mock.patch.object(gate.subprocess, "run", side_effect=FileNotFoundError), \
                    mock.patch.object(gate.os, "killpg") as killpg:
                with self.assertRaises(subprocess.TimeoutExpired):
                    gate.run_checker(["checker"], {}, 1, Path(tmp)/"out", Path(tmp)/"err")
                killpg.assert_called_once_with(12345, gate.signal.SIGKILL)

    def test_geometry_acceptance_requires_explicit_permission_and_reference_evidence(self):
        raw = valid_result()
        raw["lvl_status"] = "NA"
        raw["checker_result"].update(
            degenerate=True,
            degenerate_basis={"n_inst_gold": 0, "n_nets_gold": 0, "device_extraction": True},
        )
        self.assertEqual(gate.assess(raw, 4)[0], "INDETERMINATE")
        self.assertEqual(gate.assess(raw, 4, allow_na=True)[0], "NA")
        circuit = copy.deepcopy(raw)
        circuit["checker_result"]["degenerate_basis"]["n_inst_gold"] = 1
        self.assertEqual(gate.assess(circuit, 4, allow_na=True)[0], "INDETERMINATE")
        raw["checker_result"]["t0"]["violations"] = ["geometry deleted"]
        self.assertEqual(gate.assess(raw, 4, allow_na=True)[0], "FAIL")


def write_stub_gate(root):
    """A gate that records its arguments and the layout it checked."""
    adapter = root / "stub_gate.py"
    adapter.write_text(
        "import json, os, sys\nfrom pathlib import Path\n"
        "Path(os.environ['GATE_ARGS']).write_text(json.dumps(sys.argv[1:]))\n"
        "changed = Path(sys.argv[sys.argv.index('--modified')+1]).read_text()\n"
        "Path(os.environ['GATE_ARGS']).with_name('checked.txt').write_text(changed)\n"
        "if os.environ.get('CHECK_IN_PLACE') == '1':\n"
        " gold = Path(sys.argv[sys.argv.index('--golden')+1]).read_text()\n"
        " if gold != changed: sys.exit(1)\n"
        "sys.exit(int(os.environ['GATE_RC']))\n"
    )
    return adapter


def write_runner(root, entry):
    """A script that defines the eval's attempt functions and calls `entry`."""
    source = (EVAL / "eval_drc_sr.sh").read_text()
    functions = "score_attempt() {" + source.split("\nscore_attempt() {", 1)[1].split(
        "\n# Export functions", 1)[0]
    runner = root / "run.sh"
    runner.write_text(
        "extract_attempt_metrics() { : > \"$2\"; }\n"
        "calculate_err() { echo 1.0; }\n"
        "klayout() { printf '{\"final_errors_num\": 0}\\n' > info.json; "
        "printf 'scored\\n' >> \"$SCORING_LOG\"; }\n"
        'python() { "$TEST_PYTHON" "$@"; }\n'
        + functions + "\n" + entry + ' "$@"\n'
    )
    return runner


def harness_env(root, adapter, gate_rc, check_in_place):
    env = os.environ.copy()
    env.update(
        REPO_ROOT=str(root), LVL_CHECK_SCRIPT=str(adapter),
        TEST_PYTHON=sys.executable, PYTHONDONTWRITEBYTECODE="1",
        GATE_RC=str(gate_rc), GATE_ARGS=str(root / "args.json"),
        CHECK_IN_PLACE="1" if check_in_place else "0",
        SCORING_LOG=str(root / "scoring.log"),
    )
    return env


@unittest.skipUnless(shutil.which("bash") and shutil.which("jq"), "requires bash and jq")
class DrcHarnessTests(unittest.TestCase):
    def run_attempt(self, task, gate_rc, modified=True, in_place=False):
        with tempfile.TemporaryDirectory(prefix="posteda-gate-test-") as tmp:
            root = Path(tmp)
            task_dir = root / "benchmark" / "drc_bench" / task
            task_dir.mkdir(parents=True)
            (task_dir / "top_cell.gds").write_text("reference layout")
            (task_dir / "prompt.txt").write_text("stub task")
            (task_dir / "info.json").write_text('{"init_errors_num": 1}')
            result_dir = root / "result"
            result_dir.mkdir()
            agent = root / "agent.py"
            agent.write_text(
                "from pathlib import Path\n"
                "Path('report.lyrdb').write_text('saved report')\n"
                + ("Path('modified.gds').write_text('modified layout')\n" if modified else "")
                + ("Path('top_cell.gds').write_text('changed in place')\n" if in_place else "")
            )
            adapter = write_stub_gate(root)
            verifier = root / "verifier.py"
            verifier.write_text("# stub verifier; the shell function records scoring\n")
            # Exercise the actual attempt function without launching the suite.
            runner = write_runner(root, "run_single_attempt")
            env = harness_env(root, adapter, gate_rc, in_place)
            subprocess.run(
                ["bash", str(runner), str(task_dir), task, "1", str(result_dir),
                 str(result_dir / "agent.log"), str(root), str(agent), str(verifier), "0", "8"],
                check=True, capture_output=True, text=True, env=env, timeout=20,
            )
            edited = result_dir / "edited_top_cell.gds"
            return {
                "success": (result_dir / "success.txt").read_text().strip(),
                "scored": (root / "scoring.log").exists(),
                "args": json.loads((root / "args.json").read_text()),
                "reference": str(task_dir / "top_cell.gds"),
                "report": (result_dir / "report.lyrdb").read_text(),
                "edited": edited.read_text() if edited.exists() else None,
            }

    def rescore(self, saved, gate_rc=0, check_in_place=True):
        """Run rescore_attempt on a result folder holding `saved` {name: text}."""
        with tempfile.TemporaryDirectory(prefix="posteda-rescore-test-") as tmp:
            root = Path(tmp)
            task = "drc_reasoning/L2/q5"
            task_dir = root / "benchmark" / "drc_bench" / task
            task_dir.mkdir(parents=True)
            (task_dir / "top_cell.gds").write_text("reference layout")
            (task_dir / "info.json").write_text('{"init_errors_num": 1}')
            result_dir = root / "result"
            result_dir.mkdir()
            (result_dir / "status.txt").write_text(task + "/run1: fail (old verdict)\n")
            (result_dir / "success.txt").write_text("0\n")
            for name, text in saved.items():
                (result_dir / name).parent.mkdir(exist_ok=True)
                (result_dir / name).write_text(text)
            adapter = write_stub_gate(root)
            verifier = root / "verifier.py"
            verifier.write_text("# stub verifier\n")
            runner = write_runner(root, "rescore_attempt")
            env = harness_env(root, adapter, gate_rc, check_in_place)
            subprocess.run(["bash", str(runner), str(task_dir), task, "1", str(result_dir),
                            str(root), str(verifier)],
                           check=True, capture_output=True, text=True, env=env, timeout=20)
            args = json.loads((root / "args.json").read_text())
            return {
                "success": (result_dir / "success.txt").read_text().strip(),
                "status": (result_dir / "status.txt").read_text(),
                "kept": (result_dir / "pre_rescore" / "status.txt").read_text(),
                "checked": (root / "checked.txt").read_text(),
                "golden": args[args.index("--golden") + 1],
                "reference": str(task_dir / "top_cell.gds"),
                "sandbox_left": (result_dir / "work_sandbox").exists(),
                "saved_after": sorted(p.name for p in result_dir.iterdir()),
            }

    def test_circuit_requires_successful_gate(self):
        for rc in (0, 1, 2, 3, 4, 124, 137):
            with self.subTest(rc=rc):
                result = self.run_attempt("drc_reasoning/L2/q5", rc)
                self.assertEqual(result["success"], "1" if rc == 0 else "0")
                self.assertEqual(result["scored"], rc == 0)
                self.assertNotIn("--allow-na", result["args"])
                self.assertEqual(result["report"], "saved report")

    def test_geometry_exception_is_limited_to_declared_tasks(self):
        for task, allowed in (("drc_essential/L1/q1", True), ("drc_essential/L1/q20", True),
                              ("drc_essential/L1/q0", False), ("drc_essential/L1/q21", False),
                              ("drc_essential/L2/q1", False)):
            with self.subTest(task=task):
                result = self.run_attempt(task, 4)
                self.assertEqual(result["success"], "1" if allowed else "0")
                self.assertEqual(result["scored"], allowed)
                self.assertEqual("--allow-na" in result["args"], allowed)
        for rc in (1, 2, 3, 124, 137):
            with self.subTest(geometry_error=rc):
                result = self.run_attempt("drc_essential/L1/q1", rc)
                self.assertEqual(result["success"], "0")
                self.assertFalse(result["scored"])

    def test_unmodified_layout_is_checked_against_reference(self):
        result = self.run_attempt("drc_reasoning/L2/q5", 0, modified=False)
        self.assertEqual(result["success"], "1")
        self.assertEqual(result["args"][result["args"].index("--modified") + 1], "./top_cell.gds")
        self.assertEqual(result["args"][result["args"].index("--golden") + 1], result["reference"])

    def test_in_place_edit_is_not_replaced_by_reference_self_comparison(self):
        result = self.run_attempt("drc_reasoning/L2/q5", 0, modified=False, in_place=True)
        self.assertEqual(result["success"], "0")
        self.assertFalse(result["scored"])
        self.assertEqual(result["edited"], "changed in place")

    def test_unchanged_layout_is_not_copied(self):
        self.assertIsNone(self.run_attempt("drc_reasoning/L2/q5", 0, modified=False)["edited"])
        self.assertIsNone(self.run_attempt("drc_reasoning/L2/q5", 0)["edited"])

    def test_rescore_checks_the_saved_modified_layout(self):
        result = self.rescore({"modified.gds": "reference layout", "report.lyrdb": "r"})
        self.assertEqual(result["checked"], "reference layout")
        self.assertEqual(result["golden"], result["reference"])
        self.assertEqual(result["success"], "1")
        self.assertIn("run1: success", result["status"])
        self.assertIn("old verdict", result["kept"])
        self.assertFalse(result["sandbox_left"])
        self.assertIn("modified.gds", result["saved_after"])   # copied, not moved

    def test_rescore_rejects_a_changed_layout(self):
        result = self.rescore({"modified.gds": "changed", "report.lyrdb": "r"})
        self.assertEqual(result["success"], "0")
        self.assertIn("connectivity unverified or rejected, exit 1", result["status"])

    def test_rescore_uses_the_saved_in_place_edit(self):
        result = self.rescore({"edited_top_cell.gds": "changed in place", "report.lyrdb": "r"})
        self.assertEqual(result["checked"], "changed in place")
        self.assertEqual(result["success"], "0")

    def test_rescore_without_a_saved_layout_checks_the_task_layout(self):
        result = self.rescore({"report.lyrdb": "r"})
        self.assertEqual(result["checked"], "reference layout")
        self.assertEqual(result["success"], "1")

    def test_rescore_keeps_the_first_verdict(self):
        result = self.rescore({"modified.gds": "reference layout", "report.lyrdb": "r",
                               "pre_rescore/status.txt": "first verdict\n"})
        self.assertEqual(result["kept"], "first verdict\n")


@unittest.skipUnless(shutil.which("bash") and shutil.which("timeout"), "requires bash and timeout")
class CheckerIsolationTests(unittest.TestCase):
    def test_real_wrapper_ignores_sandbox_modules_and_policy_overrides(self):
        with tempfile.TemporaryDirectory(prefix="posteda-isolation-test-") as tmp:
            root = Path(tmp)
            sandbox = root / "agent"
            sandbox.mkdir()
            (sandbox / "json.py").write_text("raise RuntimeError('agent module imported')\n")
            task = root / "task"
            task.mkdir()
            (task / "info.json").write_text('{"init_cell_name": "EXPECTED_TOP"}')
            (task / "top_cell.gds").write_text("stub layout for wrapper test")
            binaries = root / "bin"
            binaries.mkdir()
            checker = valid_result()["checker_result"]
            checker.update(verdict="PASS", reason="complete stub checks")
            klayout = binaries / "klayout"
            klayout.write_text(
                "#!/usr/bin/env python3\nimport json, os\nfrom pathlib import Path\n"
                "assert os.environ['TOP_CELL'] == 'EXPECTED_TOP'\n"
                "assert os.environ['AREA_KEEP'] == '0.5'\n"
                "assert 'PYTHONPATH' not in os.environ\n"
                "assert not Path('json.py').exists()\n"
                f"Path(os.environ['OUT']).write_text(json.dumps({checker!r}))\n"
            )
            klayout.chmod(0o755)
            env = os.environ.copy()
            env.update(PATH=str(binaries)+os.pathsep+env.get("PATH", ""),
                       PYTHONPATH=str(sandbox)+os.pathsep, TOP_CELL="WRONG_TOP",
                       AREA_KEEP="0", LVL_PY="/invalid", LVL_SUMMARIZE="/invalid", KLAYOUT="/invalid")
            out = root / "result.json"
            completed = subprocess.run(
                [sys.executable, "-I", str(EVAL/"connectivity_gate.py"),
                 "--golden", "../task/top_cell.gds", "--modified", "../task/top_cell.gds",
                 "--task-dir", "../task", "--out-json", str(out),
                 "--status-file", str(root/"status"), "--timeout", "5", "--quiet"],
                cwd=sandbox, env=env, capture_output=True, text=True, timeout=15,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            result = json.loads(out.read_text())
            self.assertEqual(result["lvl_status"], "PASS")
            self.assertEqual(result["raw"]["top_cell"], "EXPECTED_TOP")
            self.assertEqual(result["checker_policy"], gate.POLICY_ENV)


if __name__ == "__main__":
    unittest.main()
