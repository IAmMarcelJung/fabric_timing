// Two independently clocked copies of examples/array/row.v and an inverting feedthrough.
module bank(input north, south, d0, d1, x, output q0, q1, z);
    wire cn, cs, n, s;
    sg13cmos5l_buf_4 drive_n (.A(north), .X(cn));
    sg13cmos5l_buf_4 drive_s (.A(south), .X(cs));
    row top (.D(d0), .C(cn), .Q(n));
    row bottom (.D(d1), .C(cs), .Q(s));
    sg13cmos5l_buf_4 output_n (.A(n), .X(q0));
    sg13cmos5l_buf_4 output_s (.A(s), .X(q1));
    sg13cmos5l_inv_1 feed (.A(x), .Y(z));
endmodule
