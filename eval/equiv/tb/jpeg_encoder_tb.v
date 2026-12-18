// Drive complete 8x8 blocks, with a one-clock strobe before each block.
`timescale 1ns/1ps
module equiv_tb;
    reg clk = 0, ena = 1, rst = 0, dstrb = 0;
    reg [7:0] din = 0, qnt_val = 16;
    wire [5:0] qnt_cnt;
    wire [3:0] size, rlen;
    wire [11:0] amp;
    wire douten;
    wire [19:0] symbol = douten ? {size, rlen, amp} : 20'b0;
    integer block, pixel, fd, seed = 42, cyc = 0, symbols = 0;
    string logpath;

    jpeg_encoder dut(.clk(clk), .ena(ena), .rst(rst),
                     .dstrb(dstrb), .din(din),
                     .qnt_val(qnt_val), .qnt_cnt(qnt_cnt),
                     .size(size), .rlen(rlen), .amp(amp), .douten(douten));

    always #5 clk = ~clk;
    // The quantizer expects a synchronous table lookup.
    always @(posedge clk) qnt_val <= 8'd10 + qnt_cnt;

    always @(posedge clk) if (rst) begin
        if ((^{qnt_cnt, douten, symbol}) === 1'bx) $fatal(1, "Unknown JPEG output");
        $fdisplay(fd, "%0d %h %b %h", cyc, qnt_cnt, douten, symbol);
        if (douten) symbols = symbols + 1;
        cyc = cyc + 1;
    end

    initial begin
        if (!$value$plusargs("LOG=%s", logpath)) $fatal(1, "Missing log");
        fd = $fopen(logpath, "w");
        repeat (5) @(negedge clk);
        rst = 1;
        for (block = 0; block < 16; block = block + 1) begin
            dstrb = 1;
            @(negedge clk);
            dstrb = 0;
            for (pixel = 0; pixel < 64; pixel = pixel + 1) begin
                case (block)
                    0: din = 128;
                    1: din = (pixel[0] ^ pixel[3]) ? 255 : 0;
                    2: din = pixel * 4;
                    default: din = $random(seed);
                endcase
                @(negedge clk);
            end
        end
        repeat (320) @(negedge clk);
        if (symbols < 16) $fatal(1, "Insufficient encoded output");
        $fclose(fd);
        $display("EQUIV_DONE");
        $finish;
    end
endmodule
