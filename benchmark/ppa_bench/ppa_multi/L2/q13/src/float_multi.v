module float_multi(clk, rst, a, b, z);

input clk, rst;
input [31:0] a, b;
output reg [31:0] z;

reg [2:0] counter;
reg [23:0] a_mantissa, b_mantissa;
reg signed [9:0] a_exponent, b_exponent;
reg z_sign;
reg special_valid;
reg [31:0] special_result;

wire a_zero = (a[30:0] == 0);
wire b_zero = (b[30:0] == 0);
wire a_nonfinite = (a[30:23] == 8'hff);
wire b_nonfinite = (b[30:23] == 8'hff);
wire nan_result = (a_nonfinite && (a[22:0] != 0 || b_zero)) ||
                  (b_nonfinite && (b[22:0] != 0 || a_zero));

// A subnormal can need up to 23 shifts to expose its leading one.
function [4:0] leading_zeros;
    input [23:0] value;
    integer i;
    begin
        leading_zeros = 0;
        for (i = 0; i < 24; i = i + 1)
            if (value[i]) leading_zeros = 23 - i;
    end
endfunction

reg [4:0] a_shift, b_shift;

always @(posedge clk or posedge rst) begin
    if (rst)
        counter <= 0;
    else
        counter <= counter + 1'b1;
end

// Capture one operand pair per eight clocks. Save special cases for the
// same output cycle as finite products, including the sign of zero.
always @(posedge clk or posedge rst) begin
    if (rst) begin
        a_mantissa <= 0;
        b_mantissa <= 0;
        a_exponent <= 0;
        b_exponent <= 0;
        a_shift <= 0;
        b_shift <= 0;
        z_sign <= 0;
        special_valid <= 0;
        special_result <= 0;
    end
    else if (counter == 1) begin
        a_mantissa <= {a[30:23] != 0, a[22:0]};
        b_mantissa <= {b[30:23] != 0, b[22:0]};
        a_exponent <= (a[30:23] == 0) ? -10'sd126 : $signed({2'b0, a[30:23]}) - 10'sd127;
        b_exponent <= (b[30:23] == 0) ? -10'sd126 : $signed({2'b0, b[30:23]}) - 10'sd127;
        z_sign <= a[31] ^ b[31];
        special_valid <= a_nonfinite || b_nonfinite || a_zero || b_zero;
        if (nan_result)
            special_result <= 32'hffc00000;
        else if (a_nonfinite || b_nonfinite)
            special_result <= {a[31] ^ b[31], 8'hff, 23'd0};
        else
            special_result <= {a[31] ^ b[31], 31'd0};
    end
    else if (counter == 2) begin
        a_shift <= leading_zeros(a_mantissa);
        b_shift <= leading_zeros(b_mantissa);
    end
    else if (counter == 3) begin
        a_mantissa <= a_mantissa << a_shift;
        b_mantissa <= b_mantissa << b_shift;
        a_exponent <= a_exponent - $signed({5'd0, a_shift});
        b_exponent <= b_exponent - $signed({5'd0, b_shift});
    end
end

reg [47:0] product;
reg signed [9:0] product_exponent, z_exponent;
reg [23:0] z_mantissa;
reg guard_bit, sticky;
reg [24:0] rounded;

// Normalize the 48-bit product, then align subnormal results to exponent
// -126. Keep all discarded bits for round-to-nearest, ties-to-even.
wire [47:0] normalized = product[47] ? product : product << 1;
wire signed [9:0] exponent = product_exponent + (product[47] ? 10'sd1 : 10'sd0);
wire [4:0] shift = (exponent >= -126) ? 0 :
                   (exponent < -150) ? 25 : -126 - exponent;
wire [49:0] aligned = {normalized[47:23], 25'd0} >> shift;
wire round_up = guard_bit && (sticky || z_mantissa[0]);
wire signed [9:0] final_exponent = z_exponent + (rounded[24] ? 10'sd1 : 10'sd0);

always @(posedge clk or posedge rst) begin
    if (rst) begin
        product <= 0;
        product_exponent <= 0;
        z_exponent <= 0;
        z_mantissa <= 0;
        guard_bit <= 0;
        sticky <= 0;
        rounded <= 0;
        z <= 0;
    end
    else if (counter == 4) begin
        product <= a_mantissa * b_mantissa;
        product_exponent <= a_exponent + b_exponent;
    end
    else if (counter == 5) begin
        z_exponent <= (exponent < -126) ? -10'sd126 : exponent;
        z_mantissa <= aligned[49:26];
        guard_bit <= aligned[25];
        sticky <= (|aligned[24:0]) || (|normalized[22:0]);
    end
    else if (counter == 6) begin
        rounded <= {1'b0, z_mantissa} + round_up;
    end
    else if (counter == 7) begin
        if (special_valid)
            z <= special_result;
        else if (final_exponent > 127)
            z <= {z_sign, 8'hff, 23'd0};
        else if (final_exponent == -126 && !rounded[23])
            z <= {z_sign, 8'd0, rounded[22:0]};
        else
            z <= {z_sign, final_exponent[7:0] + 8'd127, rounded[22:0]};
    end
end

endmodule
