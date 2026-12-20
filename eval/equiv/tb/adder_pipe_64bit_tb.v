// adder_pipe_64bit: clk, rst_n (async), i_en, adda[63:0], addb[63:0], result[64:0], o_en.
// Log one result per clock while o_en is asserted.
`timescale 1ns/1ps
module equiv_tb;
    localparam integer REQUESTS = 1000;
    reg         clk, rst_n, i_en;
    reg  [63:0] adda, addb;
    wire [64:0] result;
    wire        o_en;
    integer i, fd, seed, fired;
    reg [1023:0] logpath;

    adder_pipe_64bit dut(.clk(clk), .rst_n(rst_n), .i_en(i_en),
                         .adda(adda), .addb(addb),
                         .result(result), .o_en(o_en));

    always #5 clk = ~clk;

    always @(posedge clk) begin
        if (rst_n && o_en) begin
            $fdisplay(fd, "%0d %h", fired, result);
            fired = fired + 1;
        end
    end

    initial begin
        if (!$value$plusargs("LOG=%s", logpath)) logpath = "equiv.log";
        fd = $fopen(logpath, "w");
        seed = 42;
        clk = 0;
        rst_n = 0;
        i_en = 0;
        adda = 0;
        addb = 0;
        fired = 0;
        #23 rst_n = 1;

        // Hold inputs stable across each rising edge, independent of DUT ordering.
        for (i = 0; i < REQUESTS; i = i + 1) begin
            @(negedge clk);
            adda = {$random(seed), $random(seed)};
            addb = {$random(seed), $random(seed)};
            i_en = 1;
        end
        @(negedge clk);
        i_en = 0;

        // Drain pipeline
        repeat (200) @(negedge clk);
        $fclose(fd);
        if (fired != REQUESTS)
            $fatal(1, "Expected %0d sums, received %0d", REQUESTS, fired);
        $display("EQUIV_DONE");
        $finish;
    end
endmodule
