module tb;
  reg clk = 1'b0, rst = 1'b1, en = 1'b0;
  wire [3:0] gray;
  wire wrap;
  gray4 dut(.clk(clk), .rst(rst), .en(en), .gray(gray), .wrap(wrap));
  always #5 clk = ~clk;
  initial begin
    repeat (2) @(posedge clk);
    @(negedge clk); rst = 1'b0;
    en = 1'b1;
    @(negedge clk);
    if (gray !== 4'b0001) $fatal(1, "gray after one step");
    en = 1'b0;
    @(negedge clk);
    if (gray !== 4'b0001) $fatal(1, "gray must hold without en");
    $display("WL_TEST_PASS");
    $finish;
  end
endmodule
