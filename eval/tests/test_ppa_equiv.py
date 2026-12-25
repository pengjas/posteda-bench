"""Exercise the real RTL simulators on originals and on disposable broken copies."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]
PERF = ROOT / "benchmark/ppa_bench/ppa_mono/perf"
CHECK = ROOT / "eval/equiv/check_equiv.sh"


class EquivalenceTests(unittest.TestCase):
    def check_rtl(self, design, original, candidate, expected):
        result = subprocess.run(["bash", CHECK, original, candidate, design],
                                capture_output=True, text=True, timeout=500)
        self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
        if expected == 0:
            self.assertIn("PASS:", result.stdout)
        return result.stdout + result.stderr

    def exercise(self, design, task, file, old, new):
        original = PERF / task / "src"
        with tempfile.TemporaryDirectory() as tmp:
            candidate = Path(tmp) / "src"
            shutil.copytree(original, candidate)
            self.check_rtl(design, original, candidate, 0)
            rtl = candidate / file
            text = rtl.read_text()
            self.assertEqual(text.count(old), 1)
            rtl.write_text(text.replace(old, new))
            self.check_rtl(design, original, candidate, 1)

    @unittest.skipUnless(shutil.which("verilator"), "requires Verilator")
    def test_ibex_store_data(self):
        self.exercise("ibex_core", "L3/q4", "ibex_load_store_unit.sv",
                      "assign data_wdata_o  = data_wdata;",
                      "assign data_wdata_o  = data_wdata ^ (data_addr_o == 4);")

    @unittest.skipUnless(shutil.which("verilator"), "requires Verilator")
    def test_riscv_xor(self):
        self.exercise("riscv_top", "L2/q4", "alu.v", "result <= exor;", "result <= 0;")

    @unittest.skipUnless(shutil.which("iverilog"), "requires Icarus Verilog")
    def test_jpeg_amplitude(self):
        self.exercise("jpeg_encoder", "L2/q5", "jpeg_rle.v",
                      "assign amp    = rz4_amp;", "assign amp    = 0;")

    @unittest.skipUnless(shutil.which("iverilog"), "requires Icarus Verilog")
    def test_uart_transmit(self):
        self.exercise("uart", "L2/q2", "uart_tx.v", "assign txd = txd_reg;", "assign txd = 1;")

    @unittest.skipUnless(shutil.which("iverilog"), "requires Icarus Verilog")
    def test_arithmetic_stimulus_and_complete_results(self):
        cases = (
            ("adder_pipe_64bit", "ppa_multi/L1/q15", "i_en or adda or addb",
             "result", "o_en", 1000),
            ("multi_16bit", "ppa_mono/power/L2/q4", "start or ain or bin",
             "yout", "done", 200),
        )
        for design, rel, inputs, data, valid, expected in cases:
            with self.subTest(design=design), tempfile.TemporaryDirectory() as tmp:
                original = ROOT / "benchmark/ppa_bench" / rel / "src"
                rtl = Path(tmp) / (design + ".v")
                source = (original / rtl.name).read_text()
                # Comparing two identical designs alone can hide the stimulus race.
                monitor = f"""
    always @({inputs}) if (rst_n && clk) $fatal(1, "Input changed during high clock");
    integer responses = 0;
    always @(posedge clk) if ({valid}) responses <= responses + 1;
"""
                def run(extra, rc):
                    rtl.write_text(source.replace("endmodule", monitor + extra + "\nendmodule"))
                    return self.check_rtl(design, original, rtl.parent, rc)

                self.assertIn(f"PASS: {expected} events matched", run("", 0))
                self.assertIn("mismatch", run(f"initial force {data} = 0;", 1))
                # A matching prefix with the last result missing must fail.
                drop = f"always @(negedge clk) if (responses == {expected - 1}) force {valid} = 0;"
                self.assertIn(f"received {expected - 1}", run(drop, 1))
                early = "initial begin repeat (600) @(negedge clk); $finish; end"
                self.assertIn("incomplete", run(early, 1))

    @unittest.skipUnless(shutil.which("iverilog"), "requires Icarus Verilog")
    def test_gcd_registered_handshake(self):
        original = ROOT / "benchmark/ppa_bench/ppa_multi/L2/q8/src"
        # Sample the request directly in a clocked block. Comparing two copies
        # of the original combinational next-state logic masks a stimulus race.
        model = """\
module gcd(input clk, reset, req_val, resp_rdy, input [31:0] req_msg,
           output req_rdy, output reg resp_val, output reg [15:0] resp_msg);
    reg [15:0] a, b, tmp;
    assign req_rdy = !resp_val;
    // Catch edge races even when the simulator happens to sample correctly.
    always @(req_val or req_msg)
        if (!reset && clk) $fatal(1, "Request changed while clk was high");
    always @(posedge clk) begin
        if (reset || (resp_rdy && resp_val))
            resp_val <= 0;
        else if (req_val && req_rdy) begin
            {a, b} = req_msg;
            while (b != 0) begin
                tmp = a % b;
                a = b;
                b = tmp;
            end
            resp_msg <= a;
            resp_val <= 1;
        end
    end
endmodule
"""
        with tempfile.TemporaryDirectory() as tmp:
            candidate = Path(tmp)
            rtl = candidate / "gcd.v"
            rtl.write_text(model)
            self.assertIn("PASS: 500 events matched", self.check_rtl("gcd", original, candidate, 0))
            rtl.write_text(model.replace("resp_msg <= a;", "resp_msg <= a ^ 1;"))
            self.assertIn("mismatch", self.check_rtl("gcd", original, candidate, 1))
            # A correct prefix of 400 responses must not pass.
            rtl.write_text(model.replace("endmodule", """
    integer count = 0;
    always @(posedge clk) if (resp_val && resp_rdy) count <= count + 1;
    always @(negedge clk) if (count == 400) $finish;
endmodule"""))
            self.assertIn("incomplete", self.check_rtl("gcd", original, candidate, 1))

    @unittest.skipUnless(shutil.which("iverilog"), "requires Icarus Verilog")
    def test_uart_incomplete_simulation_and_build_error(self):
        original = PERF / "L2/q2/src"
        with tempfile.TemporaryDirectory() as tmp:
            candidate = Path(tmp) / "src"
            shutil.copytree(original, candidate)
            rtl = candidate / "uart.v"
            rtl.write_text(rtl.read_text().replace("endmodule", "initial #1000 $finish;\nendmodule"))
            self.assertIn("incomplete", self.check_rtl("uart", original, candidate, 1))
            rtl.write_text("invalid Verilog")
            self.assertIn("FAIL_BUILD_MOD", self.check_rtl("uart", original, candidate, 2))

    @unittest.skipUnless(shutil.which("iverilog"), "requires Icarus Verilog")
    def test_multiplier_reference(self):
        # A binary32 product needs at most 48 bits of precision. Python's
        # binary64 holds it exactly until packing back to binary32.
        import math
        import random
        import struct

        def product(a, b):
            def decode(x):
                return struct.unpack(">f", x.to_bytes(4, "big"))[0]
            value = decode(a) * decode(b)
            if math.isnan(value):
                return 0xffc00000
            try:
                return int.from_bytes(struct.pack(">f", value), "big")
            except OverflowError:
                return 0xff800000 if value < 0 else 0x7f800000

        tasks = sorted((ROOT / "benchmark/ppa_bench").glob("**/src/float_multi.v"))
        self.assertEqual(len(tasks), 16)
        self.assertEqual(len({p.read_bytes() for p in tasks}), 1)
        edges = [0, 1, 3, 0x00400000, 0x007fffff, 0x00800000, 0x3f000000,
                 0x3f800000, 0x3f800001, 0x40000000, 0x7f7fffff, 0x7f800000, 0x7fb41dff]
        edges += [v | 0x80000000 for v in edges]
        rng = random.Random(55)
        cases = [(a, b) for a in edges for b in edges]
        cases.extend((rng.getrandbits(32), rng.getrandbits(32)) for _ in range(1000))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "pairs").write_text("".join(
                f"{a:08x} {b:08x} {product(a, b):08x}\n" for a, b in cases))
            (root / "probe.v").write_text("""
module probe;
    reg clk = 0, rst = 1;
    reg [31:0] a, b, expected;
    wire [31:0] z;
    integer fd, n = 0;
    float_multi dut(clk, rst, a, b, z);
    always #5 clk = ~clk;
    initial begin
        fd = $fopen("pairs", "r");
        repeat (2) @(negedge clk);
        rst = 0;
        while ($fscanf(fd, "%h %h %h", a, b, expected) == 3) begin
            repeat (8) @(negedge clk);
            if (z !== expected) $fatal(1, "%h * %h got %h expected %h", a, b, z, expected);
            n = n + 1;
        end
        $display("Checked %0d products", n);
        $finish;
    end
endmodule
""")
            subprocess.run(["iverilog", "-g2012", "-s", "probe", "-o", "sim",
                            "probe.v", tasks[0]], cwd=root, timeout=30, check=True)
            result = subprocess.run(["vvp", "-n", "sim"], cwd=root, timeout=30,
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn(f"Checked {len(cases)} products", result.stdout)

    @unittest.skipUnless(shutil.which("iverilog"), "requires Icarus Verilog")
    def test_multiplier_latency_and_unstable_output(self):
        src = ROOT / "benchmark/ppa_bench/ppa_multi/L2/q16/src"
        with tempfile.TemporaryDirectory() as tmp:
            rtl = Path(tmp) / "float_multi.v"
            original = (src / rtl.name).read_text()
            # A fixed five-cycle delay used to fail on the NaN at event 71.
            delayed = original.replace("module float_multi(", "module core(") + """
module float_multi(input clk, rst, input [31:0] a, b, output [31:0] z);
    wire [31:0] raw;
    core dut(clk, rst, a, b, raw);
    reg [159:0] pipe;
    always @(posedge clk) pipe <= {pipe[127:0], raw};
    assign z = pipe[159:128];
endmodule
"""
            rtl.write_text(delayed)
            self.assertIn("116 transactions matched", self.check_rtl("float_multi", src, tmp, 0))
            rtl.write_text(original.replace("endmodule", """
    always @(posedge clk) if (counter == 2 && special_valid) z <= 32'hdeadbeef;
endmodule
"""))
            self.assertIn("Unstable product", self.check_rtl("float_multi", src, tmp, 1))
            rtl.write_text(original.replace("endmodule", "initial begin repeat (4000) @(posedge clk); $finish; end endmodule"))
            self.assertIn("incomplete", self.check_rtl("float_multi", src, tmp, 1))

    def test_missing_testbench_fails(self):
        original = PERF / "L2/q2/src"
        self.check_rtl("no_such_design", original, original, 3)

    @unittest.skipUnless(shutil.which("iverilog"), "requires Icarus Verilog")
    def test_benchmark_requires_pass_before_scoring(self):
        # Run the actual attempt function with a local agent and a scorer
        # that would give full credit if the RTL check let it through.
        source = (ROOT / "eval/eval_ppa_sr.sh").read_text()
        attempt = source[source.index("run_single_attempt() {"):source.index("# Export functions")]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            runner = root / "run.sh"
            runner.write_text('python() { "$TEST_PYTHON" "$@"; }\n'
                              'score_task() { echo "1 1.0"; }\n'
                              + attempt + '\nrun_single_attempt "$@"\n')
            agent = root / "agent.py"
            verifier = root / "verify.py"
            verifier.write_text("")
            env = dict(os.environ, REPO_ROOT=str(ROOT), TEST_PYTHON=sys.executable)
            for status, edit in [
                ("PASS", ""),
                ("FAIL_BUILD_MOD", 'Path("src/uart.v").write_text("invalid Verilog")'),
                ("FAIL_INFRA", ""),
                ("FAIL_FUNCTIONAL", 'tx = Path("src/uart_tx.v")\n'
                 'tx.write_text(tx.read_text().replace("assign txd = txd_reg;", "assign txd = 1;"))'),
            ]:
                with self.subTest(status=status):
                    checker = CHECK
                    if status == "FAIL_INFRA":
                        checker = root / "broken-reference.sh"
                        checker.write_text("echo FAIL_BUILD_ORIG\nexit 2\n")
                    agent.write_text('from pathlib import Path\n'
                                     'next(Path("config").glob("*.mk")).write_text("export DESIGN_NAME = other")\n'
                                     + edit)
                    out = root / status
                    out.mkdir()
                    subprocess.run(["bash", runner, PERF / "L2/q2", "L2/q2", "1", out,
                                    out / "agent.log", root, agent, verifier, "0", "1"],
                                   check=True, cwd=root, timeout=60,
                                   env=dict(env, EQUIV_CHECK_SCRIPT=str(checker)))
                    self.assertEqual((out / "equiv_status.txt").read_text().strip(), status)
                    if status == "FAIL_BUILD_MOD":
                        self.assertIn("submitted RTL failed to compile", (out / "status.txt").read_text())
                    if status == "FAIL_INFRA":
                        self.assertIn("RTL verification unavailable", (out / "status.txt").read_text())
                    self.assertEqual(int((out / "success.txt").read_text()), int(status == "PASS"))
                    self.assertEqual(float((out / "vrr.txt").read_text()), float(status == "PASS"))


if __name__ == "__main__":
    unittest.main()
