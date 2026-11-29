module edge_rise(input clk, input rst_n, input d, output pulse);
  reg d_q;
  always @(posedge clk)
    if (!rst_n) d_q <= 1'b0;
    else d_q <= d;
  assign pulse = d & ~d_q;
endmodule
