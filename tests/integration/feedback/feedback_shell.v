// A -> B passes through unit twice after launch. B -> A goes directly back to unit.
// Output taps expose three feedback nets for the external capacitive load sweep.
module shell(input ck0, ck1, output n, s, z);
    wire x, d0, d1;
    bank unit (.north(ck0), .south(ck1), .d0(d0), .d1(d1), .x(x), .q0(n), .q1(s), .z(z));
    sg13cmos5l_buf_1 leaving (.A(n), .X(x));
    sg13cmos5l_inv_1 returning (.A(z), .Y(d1));
    sg13cmos5l_buf_1 direct (.A(s), .X(d0));
endmodule
