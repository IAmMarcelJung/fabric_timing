module fabric(input clk, input [2:0] d, output [2:0] q);
row row0 (.D(d[0]), .Q(q[0]), .C(clk));
row row1 (.D(d[1]), .Q(q[1]), .C(clk));
row row2 (.D(d[2]), .Q(q[2]), .C(clk));
endmodule
