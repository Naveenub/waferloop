// 8-bit Fibonacci LFSR (taps 8,6,5,4). `load` takes `seed` (a zero seed is replaced by 8'h01, so
// the register never locks up); `en` shifts. `hit` flags the state 8'hA5.
module lfsr8(
  input clk, input rst, input load, input en, input [7:0] seed,
  output reg [7:0] q, output hit
);
  initial q = 8'h01;
  wire fb = q[7] ^ q[5] ^ q[4] ^ q[3];
  assign hit = (q == 8'hA5);
  always @(posedge clk) begin
    if (rst) q <= 8'h01;
    else if (load) q <= (seed == 8'h00) ? 8'h01 : seed;
    else if (en) q <= {q[6:0], fb};
  end
endmodule
