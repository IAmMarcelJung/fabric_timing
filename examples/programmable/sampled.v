// Both row registers can drive q. A separate mux can also bypass both.
module sampled(input north, south, d, select_row, bypass, output q);
    wire cn, cs, cs2, qn, qs, chosen;
    sg13cmos5l_buf_1 nclk (.A(north), .X(cn));
    sg13cmos5l_buf_1 sclk (.A(south), .X(cs));
    sg13cmos5l_buf_1 sdelay (.A(cs), .X(cs2));
    sg13cmos5l_dfrbpq_1 nreg (.D(d), .CLK(cn), .Q(qn), .RESET_B(1'b1));
    sg13cmos5l_dfrbpq_1 sreg (.D(d), .CLK(cs2), .Q(qs), .RESET_B(1'b1));
    sg13cmos5l_mux2_1 row_mux (.A0(qn), .A1(qs), .S(select_row), .X(chosen));
    sg13cmos5l_mux2_1 path_mux (.A0(chosen), .A1(d), .S(bypass), .X(q));
endmodule
