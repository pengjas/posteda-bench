// gcd: clk, reset (sync), req_msg[31:0]/req_val/req_rdy, resp_msg[15:0]/resp_val/resp_rdy.
// Event-match on (resp_val && resp_rdy) — pipeline depth changes do not affect the
// logged sequence of output messages.
`timescale 1ns/1ps
module equiv_tb;
    localparam integer REQUESTS = 500;

    reg         clk, reset;
    reg  [31:0] req_msg;
    reg         req_val;
    wire        req_rdy;
    wire [15:0] resp_msg;
    wire        resp_val;
    reg         resp_rdy;

    integer i, fd, seed, fired;
    reg [1023:0] logpath;

    gcd dut(.clk(clk), .reset(reset),
            .req_msg(req_msg), .req_val(req_val), .req_rdy(req_rdy),
            .resp_msg(resp_msg), .resp_val(resp_val), .resp_rdy(resp_rdy));

    // clock
    always #5 clk = ~clk;

    // Log every (resp_val && resp_rdy) firing with the transaction index.
    // `fired` is monotonic across both orig and mod runs because stimulus is
    // identical — so plain line-by-line diff works.
    always @(posedge clk) begin
        if (!reset && resp_val && resp_rdy) begin
            $fdisplay(fd, "%0d %h", fired, resp_msg);
            fired = fired + 1;
        end
    end

    initial begin
        if (!$value$plusargs("LOG=%s", logpath)) logpath = "equiv.log";
        fd = $fopen(logpath, "w");
        seed = 42;
        clk = 0;
        reset = 1;
        req_msg = 0;
        req_val = 0;
        resp_rdy = 1;   // always ready to drain
        fired = 0;
        #23 reset = 0;

        for (i = 0; i < REQUESTS; i = i + 1) begin
            // Drive on falling edges so the request is stable when the DUT
            // samples it on the rising edge, regardless of simulator ordering.
            @(negedge clk);
            while (req_rdy !== 1'b1) @(negedge clk);
            req_msg = {$random(seed)};
            // Avoid b=0 which causes GCD to degenerate; force low bits of b non-zero
            if (req_msg[15:0] == 16'h0000) req_msg[15:0] = 16'h0001;
            req_val = 1;
            @(negedge clk);
            req_val = 0;
        end

        // Allow variable latency, then keep the drain window to catch extra
        // responses. The checker bounds a stalled simulation with a timeout.
        wait (fired >= REQUESTS);
        repeat (500) @(negedge clk);
        $fclose(fd);
        if (fired != REQUESTS)
            $fatal(1, "Expected %0d GCD responses, received %0d", REQUESTS, fired);
        $display("EQUIV_DONE");
        $finish;
    end
endmodule
