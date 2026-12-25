// No valid signal. Allow 40 clocks of latency, then require a stable result
// through one full eight-clock operation. Drive and sample on falling edges.
`timescale 1ns/1ps
module equiv_tb;
    reg clk, rst;
    reg [31:0] a, b;
    wire [31:0] z;
    integer i, fd, seed, fired;
    reg [1023:0] logpath;

    float_multi dut(.clk(clk), .rst(rst), .a(a), .b(b), .z(z));

    always #5 clk = ~clk;
    initial #2000000 $fatal(1, "Multiplier test timed out");

    task automatic check_pair(input [31:0] left, input [31:0] right);
        reg [31:0] sample;
        begin
            a = left;
            b = right;
            repeat (40) @(negedge clk);
            sample = z;
            if ((^sample) === 1'bx)
                $fatal(1, "Unknown product at event %0d for %h * %h", fired, a, b);
            repeat (8) begin
                @(negedge clk);
                if (z !== sample)
                    $fatal(1, "Unstable product at event %0d for %h * %h", fired, a, b);
            end
            $fdisplay(fd, "%0d %h", fired, sample);
            fired = fired + 1;
        end
    endtask

    initial begin
        if (!$value$plusargs("LOG=%s", logpath)) $fatal(1, "Missing log");
        fd = $fopen(logpath, "w");
        if (!fd) $fatal(1, "Cannot open log");
        seed = 42;
        clk = 0; rst = 1; a = 0; b = 0; fired = 0;
        repeat (2) @(negedge clk);
        rst = 0;

        // Preserve the original random sequence, including the NaN at event 71.
        for (i = 0; i < 100; i = i + 1) begin
            a = $random(seed);
            b = $random(seed);
            check_pair(a, b);
        end
        // NaNs, invalid products, signed infinities and signed zeros.
        check_pair(32'h7fc00001, 32'h3f800000);
        check_pair(32'h6f411dde, 32'h7fb41dff);
        check_pair(32'h7f800000, 32'h80000000);
        check_pair(32'h00000000, 32'hff800000);
        check_pair(32'h7f800000, 32'hbf800000);
        check_pair(32'hc0000000, 32'hff800000);
        check_pair(32'h80000000, 32'h40000000);
        check_pair(32'hbf800000, 32'h80000000);
        // Repeat a subnormal after different products to catch stale state.
        check_pair(32'h3f800000, 32'h3f800000);
        check_pair(32'h00400000, 32'h40800000);
        check_pair(32'h3fc00000, 32'h40000000);
        check_pair(32'h00400000, 32'h40800000);
        check_pair(32'h3f800000, 32'h007fffff);
        check_pair(32'h00000001, 32'h3f800000);
        check_pair(32'h00800000, 32'h3f000000);
        check_pair(32'h7f7fffff, 32'h40000000);

        $fclose(fd);
        $display("EQUIV_DONE");
        $finish;
    end
endmodule
