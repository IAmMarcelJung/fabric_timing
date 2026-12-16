module row_array (
    input [1:0] din,
    input clk_north, clk_south, rst_n,
    output status, grant, clk_export
);
    wire a, b, nc, sc, g;
    sg13cmos5l_buf_1 north_clock (.A(clk_north), .X(nc));
    sg13cmos5l_buf_1 south_clock (.A(clk_south), .X(sc));
    sg13cmos5l_buf_1 export_clock (.A(nc), .X(clk_export));
    sg13cmos5l_inv_1 invert (.A(din[0]), .Y(a));
    sg13cmos5l_buf_1 delay_input (.A(din[1]), .X(b));
    sg13cmos5l_dfrbpq_1 north (.CLK(nc), .D(a), .Q(g), .RESET_B(rst_n));
    sg13cmos5l_buf_1 delay_grant (.A(g), .X(grant));
    sg13cmos5l_dfrbpq_1 south (.CLK(sc), .D(b), .Q(status), .RESET_B(rst_n));
endmodule
