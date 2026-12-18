// A bounded RV32I program shared by the CPU checks. Each iteration stores
// the running sum and a second result dependent on it. The final sum is 496.
module rv32_program #(parameter LOAD_BACK = 0)
    (input [31:0] offset, output reg [31:0] instr);
    always @* begin
        case (offset)
             0: instr = 32'h00100093;  // addi x1, x0, 1
             4: instr = 32'h02000113;  // addi x2, x0, 32
             8: instr = 32'h00000193;  // addi x3, x0, 0
            12: instr = 32'h001181b3;  // add  x3, x3, x1
            16: instr = 32'h00302023;  // sw   x3, 0(x0)
            20: instr = LOAD_BACK ? 32'h00002203 :  // lw   x4, 0(x0)
                                    32'h00718213;   // addi x4, x3, 7
            24: instr = 32'h001242b3;  // xor  x5, x4, x1
            28: instr = 32'h00502223;  // sw   x5, 4(x0)
            32: instr = 32'h00108093;  // addi x1, x1, 1
            36: instr = 32'hfe2094e3;  // bne  x1, x2, -24
            40: instr = 32'h00302423;  // sw   x3, 8(x0)
            44: instr = 32'h00000073;  // ecall
            default: instr = 32'h0000006f; // jal x0, 0
        endcase
    end
endmodule
