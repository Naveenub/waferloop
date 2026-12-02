module tb;
  reg clk = 1'b0, rst = 1'b1, load = 1'b0, en = 1'b0;
  reg [7:0] seed = 8'h00;
  wire [7:0] q;
  wire hit;
  lfsr8 dut(.clk(clk), .rst(rst), .load(load), .en(en), .seed(seed), .q(q), .hit(hit));
  always #5 clk = ~clk;
  initial begin
    repeat (2) @(posedge clk);
    @(negedge clk); rst = 1'b0;
    if (q !== 8'h01) $fatal(1, "reset value");
    en = 1'b1;
    @(negedge clk);
    if (q !== 8'h02) $fatal(1, "first shift");
    $display("WL_TEST_PASS");
    $finish;
  end
endmodule
