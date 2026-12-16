// cfg[0] inserts two data buffers on both sides of the register.
// cfg[1] independently selects a longer register clock path.
module selectable_paths (
    input clk, input d, input reset_n, input [1:0] cfg, output q
);
    wire db1, db2, data_in, cb1, cb2, clock_in, data_out, qb1, qb2;
    sg13cmos5l_buf_1 d1 (.A(d), .X(db1));
    sg13cmos5l_buf_1 d2 (.A(db1), .X(db2));
    sg13cmos5l_mux2_1 input_path (.A0(d), .A1(db2), .S(cfg[0]), .X(data_in));

    sg13cmos5l_buf_1 c1 (.A(clk), .X(cb1));
    sg13cmos5l_buf_1 c2 (.A(cb1), .X(cb2));
    sg13cmos5l_mux2_1 clock_path (.A0(clk), .A1(cb2), .S(cfg[1]), .X(clock_in));
    sg13cmos5l_dfrbpq_1 reg0 (.D(data_in), .CLK(clock_in), .RESET_B(reset_n), .Q(data_out));

    sg13cmos5l_buf_1 q1 (.A(data_out), .X(qb1));
    sg13cmos5l_buf_1 q2 (.A(qb1), .X(qb2));
    sg13cmos5l_mux2_1 output_path (.A0(data_out), .A1(qb2), .S(cfg[0]), .X(q));
endmodule
