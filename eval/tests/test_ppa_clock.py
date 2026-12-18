"""Verify consistency between the PPA baseline, candidate scoring and final scoring."""
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

from agents.ppa.orfs_agent.metrics import extract_metrics
from eval import ppa_metric_collection as collector
from eval.ppa_score import compute


BENCH = Path(__file__).resolve().parents[2] / "benchmark/ppa_bench"


class PeriodTests(unittest.TestCase):
    def test_stored_reports(self):
        for task in BENCH.rglob("q*/info.json"):
            with self.subTest(task=task):
                report = task.parent / "reports/6_finish.rpt"
                if task.parent.relative_to(BENCH).as_posix() in (
                        "ppa_mono/perf/L1/q4", "ppa_mono/perf/L1/q5"):
                    info = json.loads(task.read_text())
                    self.assertEqual(info["effective_period_clock"], "wb_clk_i")
                    expected = info["initial_effective_period"]
                    self.assertEqual(compute(dict(info, final_effective_period=expected)), (0, 0.0))
                else:
                    first = re.search(r"period_min\s*=\s*([\d.]+)", report.read_text())
                    expected = float(first.group(1))
                self.assertEqual(collector.extract_timing_metrics(report)["period_min"], expected)
                self.assertEqual(extract_metrics(task.parent)["period"], expected)

    def test_named_clock_and_stale_score(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            info = root / "info.json"
            info.write_bytes((BENCH / "ppa_mono/perf/L1/q4/info.json").read_bytes())
            report = root / "reports/6_finish.rpt"
            report.parent.mkdir()

            def score(text):
                report.write_text(text)
                subprocess.run([sys.executable, collector.__file__], check=True, cwd=root,
                               capture_output=True, text=True)
                return json.loads(info.read_text())

            # Neither the first nor the slowest clock is the scored clock.
            result = score("rx period_min = 340\n  wb_clk_i period_min = 300.0\ntx period_min = 420\n")
            self.assertEqual(result["final_period_min"], 300)
            self.assertEqual(compute(result), (1, 1.0))
            result = score("rx period_min = 250\nother_wb_clk_i period_min = 200\n")
            self.assertFalse(result["timing_met"])
            self.assertNotIn("final_period_min", result)
            self.assertNotIn("final_effective_period", result)
            self.assertEqual(compute(result), (0, 0.0))
