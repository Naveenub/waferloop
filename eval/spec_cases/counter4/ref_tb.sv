module tb;
  reg clk = 0, rst_n = 0, en = 0;
  wire [3:0] q;
  reg [3:0] ref_q = 0;
  integer errors = 0, i;
  counter4 dut (.clk(clk), .rst_n(rst_n), .en(en), .q(q));
  always #5 clk = ~clk;
  always @(posedge clk)
    if (!rst_n) ref_q <= 0;
    else if (en) ref_q <= ref_q + 1;
  always @(negedge clk)
    if (q !== ref_q) begin
      errors = errors + 1;
      $display("FAIL: q=%0d expected %0d", q, ref_q);
    end
  initial begin
    repeat (2) @(negedge clk);
    rst_n = 1; en = 1;
    repeat (40) @(negedge clk);  // wraps 15 -> 0 more than once
    en = 0;
    repeat (5) @(negedge clk);   // holds
    en = 1;
    repeat (7) @(negedge clk);
    rst_n = 0;                   // synchronous reset mid-count
    repeat (3) @(negedge clk);
    rst_n = 1;
    repeat (20) @(negedge clk);
    if (errors == 0) $display("TEST PASSED");
    $finish;
  end
  initial begin #100000; $display("FAIL: timeout"); $finish; end
endmodule
