`timescale 1ns/1ps
module equiv_tb;
    reg clk = 0, rst_n = 0;
    wire instr_req, data_req, data_we, minor, major, sleeping;
    wire [31:0] instr_addr, instr, data_addr, data_wdata;
    wire [3:0] data_be;
    reg instr_valid = 0, data_valid = 0;
    reg [31:0] instr_rdata, data_rdata, mem [0:2];
    integer fd, transactions = 0;
    string logpath;

    always #5 clk = ~clk;
    // Ibex starts 128 bytes above boot_addr_i.
    rv32_program #(.LOAD_BACK(1)) rom(.offset(instr_addr - 32'h80), .instr(instr));

    ibex_core dut(
        .clk_i(clk), .rst_ni(rst_n), .test_en_i(1'b0),
        .hart_id_i(32'b0), .boot_addr_i(32'b0), .fetch_enable_i(1'b1),
        .instr_req_o(instr_req), .instr_gnt_i(instr_req), .instr_rvalid_i(instr_valid),
        .instr_addr_o(instr_addr), .instr_rdata_i(instr_rdata), .instr_err_i(1'b0),
        .data_req_o(data_req), .data_gnt_i(data_req), .data_rvalid_i(data_valid),
        .data_we_o(data_we), .data_be_o(data_be), .data_addr_o(data_addr),
        .data_wdata_o(data_wdata), .data_rdata_i(data_rdata), .data_err_i(1'b0),
        .irq_software_i(1'b0), .irq_timer_i(1'b0), .irq_external_i(1'b0),
        .irq_fast_i(15'b0), .irq_nm_i(1'b0), .debug_req_i(1'b0),
        .alert_minor_o(minor), .alert_major_o(major), .core_sleep_o(sleeping)
    );

    // Grant immediately and respond one clock later. Compare transactions
    // independently of instruction prefetches and pipeline latency.
    always @(posedge clk) if (rst_n) begin
        instr_valid <= instr_req;
        instr_rdata <= instr;
        data_valid <= data_req;
        if (minor || major || (sleeping && transactions > 0)) $fatal(1, "Unexpected alert or sleep");
        if (data_req) begin
            if (data_addr > 8 || data_addr[1:0] != 0 || data_be != 4'hf)
                $fatal(1, "Invalid word access");
            data_rdata <= mem[data_addr[3:2]];
            if (data_we) mem[data_addr[3:2]] <= data_wdata;
            $fdisplay(fd, "%b %h %h", data_we, data_addr, data_we ? data_wdata : 0);
            transactions = transactions + 1;
            if (data_we && data_addr == 8) begin
                if (transactions != 94 || data_wdata != 496)
                    $fatal(1, "Incorrect final store");
                $fclose(fd);
                $display("EQUIV_DONE");
                $finish;
            end
        end
    end

    initial begin
        if (!$value$plusargs("LOG=%s", logpath)) $fatal(1, "Missing log");
        fd = $fopen(logpath, "w");
        repeat (5) @(negedge clk);
        rst_n = 1;
        repeat (5000) @(negedge clk);
        $fatal(1, "Ibex did not finish the program");
    end
endmodule
