// gray4 with the Gray conversion dropped (plain binary output): must violate the one-bit-change property.
module gray4(
  input clk, input rst, input en,
  output [3:0] gray, output reg wrap
);
  reg [3:0] bin;
  initial begin bin = 4'd0; wrap = 1'b0; end
  assign gray = bin;
  always @(posedge clk) begin
    if (rst) begin
      bin <= 4'd0; wrap <= 1'b0;
    end else begin
      wrap <= 1'b0;
      if (en) begin
        bin <= bin + 4'd1;
        if (bin == 4'd15) wrap <= 1'b1;
      end
    end
  end
endmodule
