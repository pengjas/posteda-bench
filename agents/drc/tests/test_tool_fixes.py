"""Tests for the DRC tools' process handling and layout edits.

    python -m unittest discover -s agents/drc/tests

The tool-process test needs only the standard library. The tool tests need the
agent environment (langchain_core) and the klayout binary, and are skipped
without them.
"""
import importlib.util
import multiprocessing
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

REPO = Path(__file__).resolve().parents[3]

# Load utils.py on its own: the agents.drc.tools package imports langchain.
_spec = importlib.util.spec_from_file_location("drc_tool_utils", REPO / "agents/drc/tools/utils.py")
utils = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(utils)

try:
    import langchain_core  # noqa: F401
    HAVE_AGENT_ENV = True
except ImportError:
    HAVE_AGENT_ENV = False
HAVE_KLAYOUT = shutil.which("klayout") is not None


def _start_long_shell(d):
    # Like query_drc_report: a shell that starts a long KLayout-like run.
    p = subprocess.Popen("sleep 300; true", shell=True)
    d["shell"] = p.pid
    p.wait()


def _finish(d):
    d["result"] = "ok"


def _alive(pid):
    try:
        with open(f"/proc/{pid}/stat") as f:
            return f.read().split()[2] not in ("Z", "X")
    except FileNotFoundError:
        return False


class RunToolIsolatedTests(unittest.TestCase):
    def test_timeout_kills_the_processes_the_tool_started(self):
        with multiprocessing.Manager() as manager:
            d = manager.dict()
            self.assertFalse(utils.run_tool_isolated(_start_long_shell, (d,), 2))
            shell = d["shell"]
        children = subprocess.run(["pgrep", "-P", str(shell)], capture_output=True, text=True).stdout.split()
        deadline = time.time() + 5
        while (_alive(shell) or any(_alive(int(c)) for c in children)) and time.time() < deadline:
            time.sleep(0.1)
        self.assertFalse(_alive(shell))
        self.assertFalse([c for c in children if _alive(int(c))])

    def test_finished_tool_returns_its_result(self):
        with multiprocessing.Manager() as manager:
            d = manager.dict()
            self.assertTrue(utils.run_tool_isolated(_finish, (d,), 30))
            self.assertEqual(d["result"], "ok")


def run_in(directory, code):
    """Run `code` with the repo's tools, in `directory` as the agent's sandbox."""
    env = dict(os.environ, AGENT_RESULT_DIR=str(directory), PYTHONPATH=str(REPO))
    return subprocess.run([sys.executable, "-c", code], cwd=directory, env=env,
                          capture_output=True, text=True, timeout=600)


def top_cells(gds):
    script = gds.with_suffix(".py")
    script.write_text("import pya\nly = pya.Layout(); ly.read(gds)\n"
                      "print(' '.join(sorted(c.name for c in ly.top_cells())))\n")
    out = subprocess.run(["klayout", "-b", "-rd", f"gds={gds}", "-r", str(script)],
                         capture_output=True, text=True, timeout=300)
    return out.stdout.split()


# Two local edits (change_in_cell=False) of one AND3x1 instance, as an agent made them
# on drc_reasoning/L2/q2. The second edit used to leave the first copy unreferenced, a
# second top cell that the DRC deck rejects.
Q2_EDIT = {
    "cell_name": "top_cell", "change_in_cell": False, "context_layers": ["M1", "M2", "V1"],
    "direct_layers": ["M1"], "shape_type": "polygon", "target_shape_index": 1,
    "target_shape_level": "first", "type": "polygon",
    "query_pts": [["3.897", "8.696"], ["3.897", "8.716"], ["3.921", "8.716"], ["3.906", "8.696"]],
}
Q2_SOLUTIONS = [
    [["0.261", "0.034"], ["0.261", "0.094"], ["0.288", "0.094"], ["0.288", "0.183"], ["0.261", "0.183"],
     ["0.261", "0.235"], ["0.279", "0.235"], ["0.279", "0.201"], ["0.306", "0.201"], ["0.306", "0.081"],
     ["0.279", "0.081"], ["0.279", "0.034"]],
    [["0.261", "0.034"], ["0.261", "0.099"], ["0.288", "0.099"], ["0.288", "0.183"], ["0.261", "0.183"],
     ["0.261", "0.235"], ["0.279", "0.235"], ["0.279", "0.201"], ["0.306", "0.201"], ["0.306", "0.081"],
     ["0.279", "0.081"], ["0.279", "0.034"]],
]


@unittest.skipUnless(HAVE_AGENT_ENV and HAVE_KLAYOUT, "requires the agent environment and klayout")
class ToolTests(unittest.TestCase):
    def test_repeated_local_edit_leaves_one_top_cell(self):
        with tempfile.TemporaryDirectory(prefix="drc-tool-test-") as tmp:
            sandbox = Path(tmp)
            shutil.copy(REPO / "benchmark/drc_bench/drc_reasoning/L2/q2/top_cell.gds", sandbox)
            calls = [dict(Q2_EDIT, input_gds=gds, solutions=sol)
                     for gds, sol in zip(("./top_cell.gds", "./modified.gds"), Q2_SOLUTIONS)]
            run = run_in(sandbox, "from agents.drc.tools import change_shape\n"
                                  f"for args in {calls!r}:\n    print(change_shape.invoke(args))\n")
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertEqual(top_cells(sandbox / "modified.gds"), ["top_cell"])

    def test_failed_drc_run_is_reported_and_old_report_removed(self):
        with tempfile.TemporaryDirectory(prefix="drc-tool-test-") as tmp:
            sandbox = Path(tmp)
            make = sandbox / "make.py"
            make.write_text("import pya\nly = pya.Layout()\n"
                            "for name in ('A', 'B'):\n"
                            "    ly.create_cell(name).shapes(ly.layer(19, 0)).insert(pya.Box(0, 0, 100, 100))\n"
                            "ly.write('two_tops.gds')\n")
            subprocess.run(["klayout", "-b", "-r", str(make)], cwd=sandbox, check=True,
                           capture_output=True, timeout=120)
            (sandbox / "report.lyrdb").write_text("a report of an earlier layout")
            run = run_in(sandbox, "from agents.drc.tools import query_drc_report\n"
                                  "print(query_drc_report.invoke({'gds_file_path': './two_tops.gds'}))\n")
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertIn("DRC check of ./two_tops.gds failed", run.stdout)
            self.assertIn("multiple top cells", run.stdout)
            self.assertFalse((sandbox / "report.lyrdb").exists())


if __name__ == "__main__":
    unittest.main()
