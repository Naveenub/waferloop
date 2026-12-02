module tb;
  reg clk = 1'b0, rst = 1'b1, en = 1'b0;
  reg [7:0] duty = 8'd0;
  wire out, period_end;
  pwm8 dut(.clk(clk), .rst(rst), .en(en), .duty(duty), .out(out), .period_end(period_end));
  always #5 clk = ~clk;
  integer i, high;
  initial begin
    repeat (2) @(posedge clk);
    @(negedge clk); rst = 1'b0; en = 1'b1; duty = 8'd64;
    repeat (256) @(negedge clk);
    high = 0;
    for (i = 0; i < 256; i = i + 1) begin
      @(negedge clk);
      if (out) high = high + 1;
    end
    if (high < 60 || high > 68) $fatal(1, "duty 64 gave %0d high cycles", high);
    $display("WL_TEST_PASS");
    $finish;
  end
endmodule
