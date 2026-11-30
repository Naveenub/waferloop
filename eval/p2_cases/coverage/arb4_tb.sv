module tb;
  reg clk = 1'b0, rst = 1'b1;
  reg [3:0] req = 4'b0000;
  wire [3:0] grant;
  arb4 dut(.clk(clk), .rst(rst), .req(req), .grant(grant));
  always #5 clk = ~clk;
  initial begin
    repeat (2) @(posedge clk);
    @(negedge clk); rst = 1'b0;
    req = 4'b0001;
    @(posedge clk); #1;
    if (grant !== 4'b0001) $fatal(1, "grant requester 0");
    $display("WL_TEST_PASS");
    $finish;
  end
endmodule
