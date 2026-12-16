`timescale 1ns/1ps

// Zero-delay configuration protocol experiment. Only the user fabric is stubbed.
module config_protocol_tb;
    logic clk = 0, resetn = 0, valid = 0;
    logic [31:0] addr, wdata;
    wire awready, wready, bvalid, cfg_we, com_active;
    wire [1:0] bresp;
    wire [31:0] cfg_data;
    always #10 clk = ~clk;

    efpga_manager mgr (
        .clk_i(clk), .rstn_i(resetn),
        .s_axil_awaddr(addr), .s_axil_awprot(3'b0), .s_axil_awvalid(valid),
        .s_axil_awready(awready), .s_axil_wvalid(valid), .s_axil_wready(wready),
        .s_axil_wdata(wdata), .s_axil_wstrb(4'hf), .s_axil_bready(1'b1),
        .s_axil_bvalid(bvalid), .s_axil_bresp(bresp),
        .s_axil_arvalid(1'b0), .s_axil_rready(1'b0), .s_axil_araddr('0), .s_axil_arprot('0),
        .efpga_com_active_i(com_active), .efpga_bitbang_active_i(1'b0),
        .efpga_config_data_o(cfg_data), .efpga_config_we_o(cfg_we)
    );
    eFPGA_top fabric (
        .CLK(clk), .resetn(resetn), .SelfWriteData(cfg_data), .SelfWriteStrobe(cfg_we),
        .Rx(1'b1), .ComActive(com_active), .s_clk(1'b0), .s_data(1'b0)
    );

    // X0Y1 uses row [63:32] and column X0 [19:0]. Observe bit 0 of two frames.
    wire [237:0] config_bits;
    AXI_M_IO_W_9_ConfigMem memory (
        .FrameData(fabric.FrameData[63:32]), .FrameStrobe(fabric.FrameSelect[19:0]),
        .ConfigBits(config_bits), .ConfigBits_N()
    );
    wire frame0 = config_bits[206];
    wire frame1 = config_bits[174];

    integer writes;
    time previous;
    bit dma;
    task automatic send(input logic [31:0] word, input integer spacing);
        // Keep both channels valid through the handshake. The FSM samples
        // the manager's registered write enable and byte-swapped data.
        repeat (spacing - 2) @(posedge clk);
        @(negedge clk);
        addr = dma ? (32'h10000 + 4 * writes) : 32'h8;
        wdata = {word[7:0], word[15:8], word[23:16], word[31:24]};
        valid = 1;
        @(posedge clk);
        if (awready || wready || cfg_we) $fatal(1, "unexpected early write");
        @(posedge clk);
        if (!(awready && wready && bvalid && bresp == 0 && cfg_we && cfg_data == word))
            $fatal(1, "manager did not deliver the expected word %h", word);
        if (writes && ($time - previous != 20 * spacing)) $fatal(1, "wrong word spacing");
        previous = $time;
        #1;
        valid = 0;
        writes++;
    endtask

    // Vary the separation between frame 0's final word and frame 1's header
    // independently of the payload cadence. Both gaps count accepted clock edges.
    task automatic run(input bit increment, input integer payload, input integer header);
        logic [5:0] masks;
        logic [2:0] strobe, second;
        dma = increment;
        writes = 0;
        resetn = 0;
        repeat (4) @(posedge clk);
        @(negedge clk);
        resetn = 1;
        send(32'hFAB0_FAB1, payload);
        send(32'h2, payload);
        repeat (18) send(32'h0, payload); // preload frame 1 with zeros
        send(32'h1, 5);                 // allow the preload to close first
        if (frame1 !== 0) $fatal(1, "preload failed");
        repeat (18) send(32'hffff_ffff, payload);
        // n is the rising edge that captured the final word of frame 0.
        if (fabric.FrameData !== '1 || fabric.FrameSelect !== 0) $fatal(1, "bad n");
        fork
            begin
                send(32'h2, header);
                repeat (18) send(32'h0, payload);
                send(32'h0010_0000, payload);
                if (fabric.FrameAddressRegister !== 32'h2) $fatal(1, "desync changed address");
            end
            begin
                for (integer n = 1; n <= 5; n++) begin
                    @(posedge clk);
                    #2; // sample after the edge and after all zero-delay logic settles
                    if (n <= 3) begin
                        if (fabric.FrameData !== '1) $fatal(1, "unstable previous frame");
                        masks[(3-n)*2 +: 2] = fabric.FrameSelect[1:0];
                        strobe[3-n] = fabric.LongFrameStrobe;
                        second[3-n] = frame1;
                    end
                    if (fabric.FrameData[575] !== (n < header + payload))
                        $fatal(1, "unexpected first data word");
                    if (fabric.LongFrameStrobe !== (n <= 2)) $fatal(1, "wrong long strobe");
                    if (fabric.FrameSelect !== (n > 2 ? 220'd0 :
                            (n == 2 && header == 2) ? 220'd2 : 220'd1)) $fatal(1, "wrong mask");
                    if (frame0 !== 1 || frame1 !== (n >= 2 && header == 2))
                        $fatal(1, "unexpected frame state");
                end
            end
        join
        repeat (4) @(posedge clk);
        if (writes != 59 || mgr.config_count_reg !== writes || frame0 !== 1 ||
            frame1 !== 0 || fabric.FrameSelect !== 0) $fatal(1, "bad completed sequence");
        $display("OBS %b %0d %0d %03b %02b/%02b/%02b %03b %0d %b%b",
            dma, payload, header, strobe, masks[5:4], masks[3:2], masks[1:0],
            second, writes, frame0, frame1);
    endtask

    initial begin
        for (integer window = 0; window < 2; window++) begin
            run(window, 2, 2);
            run(window, 2, 5);
            run(window, 5, 5);
        end
        $display("PASS config_protocol_tb");
        $finish;
    end
endmodule
