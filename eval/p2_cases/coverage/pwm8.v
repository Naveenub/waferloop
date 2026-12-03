// 8-bit PWM. `duty` is sampled at the start of each period; out is high while count < sampled duty.
// `period_end` pulses on the last count of a period. duty == 255 holds the output high, 0 low.
module pwm8(
  input clk, input rst, input en, input [7:0] duty,
  output reg out, output period_end
);
  reg [7:0] cnt, d;
  assign period_end = (cnt == 8'hFF);
  always @(posedge clk) begin
    if (rst) begin
      cnt <= 8'd0; d <= 8'd0; out <= 1'b0;
    end else if (en) begin
      cnt <= cnt + 8'd1;
      if (period_end) d <= duty;
      if (d == 8'hFF) out <= 1'b1;
      else out <= (cnt < d);
    end
  end
endmodule
