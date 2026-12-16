module row(C, D, Q);
 input C, D;
 output Q;
 wire ci, di, qi;
 sg13cmos5l_buf_1 cb (.A(C), .X(ci));
 sg13cmos5l_buf_1 db (.A(D), .X(di));
 sg13cmos5l_dfrbpq_1 ff (.CLK(ci), .D(di), .RESET_B(1'b1), .Q(qi));
 sg13cmos5l_buf_1 qb (.A(qi), .X(Q));
endmodule
