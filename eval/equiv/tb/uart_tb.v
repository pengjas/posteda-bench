// UART with 8 data bits, no parity, one stop bit and 32 clocks per bit.
`timescale 1ns/1ps
module equiv_tb;
    reg         clk, rst;
    reg  [7:0]  s_axis_tdata;
    reg         s_axis_tvalid;
    wire        s_axis_tready;
    wire [7:0]  m_axis_tdata;
    wire        m_axis_tvalid;
    reg         m_axis_tready;
    reg         rxd;
    wire        txd;
    wire        tx_busy, rx_busy, rx_overrun_error, rx_frame_error;
    reg  [15:0] prescale;

    integer i, bit_no, fd, cyc, received;
    reg [7:0] rx_byte;
    string logpath;

    uart dut(.clk(clk), .rst(rst),
             .s_axis_tdata(s_axis_tdata), .s_axis_tvalid(s_axis_tvalid),
             .s_axis_tready(s_axis_tready),
             .m_axis_tdata(m_axis_tdata), .m_axis_tvalid(m_axis_tvalid),
             .m_axis_tready(m_axis_tready),
             .rxd(rxd), .txd(txd),
             .tx_busy(tx_busy), .rx_busy(rx_busy),
             .rx_overrun_error(rx_overrun_error), .rx_frame_error(rx_frame_error),
             .prescale(prescale));

    always #5 clk = ~clk;

    always @(posedge clk) begin
        if (!rst) begin
            if ((^{m_axis_tvalid, s_axis_tready, txd, tx_busy, rx_busy,
                   rx_overrun_error, rx_frame_error}) === 1'bx ||
                (m_axis_tvalid && (^m_axis_tdata === 1'bx)))
                $fatal(1, "Unknown UART output");
            $fdisplay(fd, "%0d %h %b %b %b %b %b %b %b", cyc,
                      m_axis_tvalid ? m_axis_tdata : 8'b0, m_axis_tvalid,
                      s_axis_tready, txd, tx_busy, rx_busy, rx_overrun_error, rx_frame_error);
            if (m_axis_tvalid && m_axis_tready) received = received + 1;
            cyc = cyc + 1;
        end
    end

    initial begin
        if (!$value$plusargs("LOG=%s", logpath)) $fatal(1, "Missing log");
        fd = $fopen(logpath, "w");
        clk = 0; rst = 1; cyc = 0; received = 0;
        s_axis_tdata = 0; s_axis_tvalid = 0;
        m_axis_tready = 1; rxd = 1; prescale = 16'd4;
        repeat (5) @(negedge clk);
        rst = 0;
        repeat (32) @(negedge clk);

        for (i = 0; i < 16; i = i + 1) begin
            rx_byte = i * 37 + 5;
            s_axis_tdata = i * 19 + 3;
            s_axis_tvalid = 1;
            rxd = 0;
            @(negedge clk);
            s_axis_tvalid = 0;
            repeat (31) @(negedge clk);
            for (bit_no = 0; bit_no < 8; bit_no = bit_no + 1) begin
                rxd = rx_byte[bit_no];
                repeat (32) @(negedge clk);
            end
            // Exercise backpressure and one malformed stop bit.
            m_axis_tready = i[0];
            rxd = (i != 15);
            repeat (22) @(negedge clk);
            m_axis_tready = 1;
            rxd = 1;
            repeat (74) @(negedge clk);
        end
        repeat (320) @(negedge clk);
        if (received != 15) $fatal(1, "Unexpected UART receive count");
        $fclose(fd);
        $display("EQUIV_DONE");
        $finish;
    end
endmodule
