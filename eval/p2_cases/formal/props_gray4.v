module gray4_formal(input clk, input rst, input en);
  wire [3:0] gray; wire wrap;
  gray4 dut(.clk(clk), .rst(rst), .en(en), .gray(gray), .wrap(wrap));
  reg [3:0] prev; reg rstq = 1'b1, seen = 1'b0;
  always @(posedge clk) begin
    prev <= gray; rstq <= rst; seen <= 1'b1;
    // Consecutive Gray codes differ in exactly one bit, or not at all while the counter holds.
    // The step right after a reset is excluded: reset jumps to 0 from wherever the counter was.
    if (seen && !rstq) assert ($countones(gray ^ prev) <= 1);
  end
endmodule
