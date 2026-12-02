module lfsr8_formal(input clk, input rst, input load, input en, input [7:0] seed);
  wire [7:0] q; wire hit;
  lfsr8 dut(.clk(clk), .rst(rst), .load(load), .en(en), .seed(seed), .q(q), .hit(hit));
  reg seen = 1'b0;
  always @(posedge clk) begin
    seen <= 1'b1;
    // The register never reaches the all-zero lock-up state, whatever the inputs do.
    if (seen) assert (q != 8'h00);
  end
endmodule
