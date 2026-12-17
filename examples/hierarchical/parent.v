// North drives a forwarded clock and two endpoints at different hierarchy levels.
module row_system(input north, south, d0, d1, output q0, q1, monitor);
    wire cn, cs, forwarded, grant;
    sg13cmos5l_buf_4 drive_n (.A(north), .X(cn));
    sg13cmos5l_buf_4 drive_s (.A(south), .X(cs));
    row_array tile (
        .clk_north(cn), .clk_south(cs), .rst_n(1'b1), .din({d1,d0}),
        .grant(grant), .status(q1), .clk_export(forwarded)
    );
    sg13cmos5l_buf_1 output_buffer (.A(grant), .X(q0));
    sg13cmos5l_dfrbpq_1 observer (.D(grant), .CLK(forwarded), .RESET_B(1'b1), .Q(monitor));
endmodule
