"""Exercise the production connectivity gate on small generated GDS pairs."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


HERE = Path(__file__).resolve().parent


@unittest.skipUnless(shutil.which("klayout"), "requires KLayout")
class LayoutEquivalenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        work = tempfile.TemporaryDirectory()
        cls.addClassCleanup(work.cleanup)
        cls.root = Path(work.name)
        subprocess.run(["klayout", "-b", "-r", HERE / "lvl_layouts.py"],
                       cwd=cls.root, check=True)

    def compare(self, candidate, expected, golden="gold"):
        report = self.root / (candidate + ".json")
        run = subprocess.run(
            [sys.executable, "-I", HERE.parent / "connectivity_gate.py",
             "--golden", golden + ".gds", "--modified", candidate + ".gds",
             "--out-json", report, "--status-file", report.with_suffix(".status")],
            cwd=self.root, capture_output=True, text=True)
        self.assertEqual(run.returncode, 0 if expected == "PASS" else 1, run.stdout + run.stderr)
        result = json.loads(report.read_text())
        self.assertEqual(result["lvl_status"], expected, result["reason"])
        return result["raw"]["checker_result"]

    def test_symmetric_outputs_match_by_name(self):
        check = self.compare("reordered", "PASS")
        self.assertEqual(check["t3"]["required_top_net_pairs"], 2)
        self.assertEqual(check["t3"]["named_net_violations"], [])

    def test_duplicate_names_are_not_forced(self):
        check = self.compare("duplicate", "PASS", golden="duplicate")
        self.assertEqual(check["t3"]["required_top_net_pairs"], 0)

    def test_swapping_labels_changes_terminals(self):
        check = self.compare("swapped", "FAIL")
        self.assertEqual(check["t2"]["labelled_nets_changed"], ["A", "B"])

    def test_separating_unused_poly_preserves_connectivity(self):
        check = self.compare("dummy", "PASS")
        self.assertEqual(check["t2"]["masters_changed"], [])

    def test_disconnecting_the_transistor_gate_fails(self):
        check = self.compare("open", "FAIL")
        self.assertEqual(check["t2"]["masters_changed"], ["unit"])
        self.assertFalse(check["t3"]["netlist_comparer_equal"])

    def test_joining_named_islands_changes_the_master(self):
        check = self.compare("joined", "FAIL")
        self.assertEqual(check["t2"]["masters_changed"], ["unit"])
