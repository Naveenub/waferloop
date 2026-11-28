module counter(input clk, input rst, input en, output reg [3:0] q);
  initial q = 4'd0;
  always @(posedge clk)
    if (rst) q <= 4'd0;
    else if (en) q <= (q == 4'd10) ? 4'd0 : q + 4'd1;
endmodule
