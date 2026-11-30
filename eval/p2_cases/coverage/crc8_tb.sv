module tb;
  reg clk = 1'b0, rst = 1'b1, init = 1'b0, en = 1'b0;
  reg [7:0] data = 8'h00;
  wire [7:0] crc;
  wire valid;
  crc8 dut(.clk(clk), .rst(rst), .init(init), .en(en), .data(data), .crc(crc), .valid(valid));
  always #5 clk = ~clk;
  initial begin
    repeat (2) @(posedge clk);
    @(negedge clk); rst = 1'b0;
    data = 8'h31; en = 1'b1;
    @(negedge clk); en = 1'b0;
    if (crc !== 8'h97 || !valid) $fatal(1, "crc of 0x31");
    $display("WL_TEST_PASS");
    $finish;
  end
endmodule
