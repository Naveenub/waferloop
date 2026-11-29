module counter4(input clk, input rst_n, input en, output reg [3:0] q);
  always @(posedge clk)
    if (!rst_n) q <= 4'd0;
    else if (en) q <= q + 4'd1;
endmodule
