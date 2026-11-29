module sipo8(input clk, input rst_n, input en, input sin, output reg [7:0] q);
  always @(posedge clk)
    if (!rst_n) q <= 8'd0;
    else if (en) q <= {q[6:0], sin};
endmodule
