module counter_formal(input clk, input rst, input en);
  wire [3:0] q;
  counter dut(.clk(clk), .rst(rst), .en(en), .q(q));
  always @(posedge clk) assert (q != 4'd12);
endmodule
