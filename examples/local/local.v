// The same macro can connect the interface to three register tiles.
// The example's placement rule permits only the two on the north clock.
module region(input north, south, d, choose, distant, output q);
    wire a, b, c, selected;
    row left  (.C(north), .D(d), .Q(a));
    row right (.C(north), .D(d), .Q(b));
    row far   (.C(south), .D(d), .Q(c));
    sg13cmos5l_mux2_1 pair (.A0(a), .A1(b), .S(choose), .X(selected));
    sg13cmos5l_mux2_1 output_mux (.A0(selected), .A1(c), .S(distant), .X(q));
endmodule
