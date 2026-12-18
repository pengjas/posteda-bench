`timescale 1ns/1ps
// Synchronous SRAM stand-in for the ASAP7 macro used by dmem.
module fakeram7_256x32(input clk, ce_in, we_in, input [7:0] addr_in,
                      input [31:0] wd_in, output reg [31:0] rd_out);
    reg [31:0] mem [0:255];
    always @(posedge clk) if (ce_in) begin
        if (we_in) mem[addr_in] <= wd_in;
        else rd_out <= mem[addr_in];
    end
endmodule

module equiv_tb;
    reg clk = 0, reset = 1, valid_reg = 0;
    wire [31:0] pc, instr, writedata, dataadr;
    wire valid = pc[31];
    wire memwrite, suspend, ready;
    integer fd, stores = 0;
    string logpath;

    always #5 clk = ~clk;
    // The built-in boot ROM jumps to external instructions at 0x80000000.
    always @(posedge clk) valid_reg <= valid;
    rv32_program rom(.offset(pc - 32'h80000000), .instr(instr));
    riscv_top dut(.clk(clk), .reset(reset), .instr(instr),
                  .valid(valid), .valid_reg(valid_reg), .ready(ready),
                  .writedata(writedata), .dataadr(dataadr),
                  .memwrite(memwrite), .suspend(suspend), .pc(pc));

    always @(posedge clk) if (!reset) begin
        if (ready != valid) $fatal(1, "Unexpected instruction ready signal");
        if (memwrite) begin
            $fdisplay(fd, "%h %h %h", pc, dataadr, writedata);
            stores = stores + 1;
            if (stores == 63 && (dataadr != 8 || writedata != 496))
                $fatal(1, "Incorrect final store");
        end
        if (suspend) begin
            if (pc != 32'h8000002c || stores != 63) $fatal(1, "Unexpected halt");
            $fclose(fd);
            $display("EQUIV_DONE");
            $finish;
        end
    end

    initial begin
        if (!$value$plusargs("LOG=%s", logpath)) $fatal(1, "Missing log");
        fd = $fopen(logpath, "w");
        repeat (5) @(negedge clk);
        reset = 0;
        repeat (2000) @(negedge clk);
        $fatal(1, "RISC-V did not finish the program");
    end
endmodule
