module tb;
  reg clk = 0, rst_n = 0, en = 0, sin = 0;
  wire [7:0] q;
  reg [7:0] ref_q = 0, lfsr = 8'hA5;
  integer errors = 0, i;
  sipo8 dut (.clk(clk), .rst_n(rst_n), .en(en), .sin(sin), .q(q));
  always #5 clk = ~clk;
  always @(posedge clk)
    if (!rst_n) ref_q <= 0;
    else if (en) ref_q <= {ref_q[6:0], sin};
  always @(negedge clk)
    if (q !== ref_q) begin
      errors = errors + 1;
      $display("FAIL: q=%b expected %b", q, ref_q);
    end
  initial begin
    repeat (2) @(negedge clk);
    rst_n = 1;
    for (i = 0; i < 200; i = i + 1) begin
      lfsr = {lfsr[6:0], lfsr[7] ^ lfsr[5] ^ lfsr[4] ^ lfsr[3]};
      sin = lfsr[0];
      en = (lfsr[3:1] != 3'd0);  // en low about 1 cycle in 8: shifting must stop
      if (i == 120) rst_n = 0;
      if (i == 123) rst_n = 1;
      @(negedge clk);
    end
    if (errors == 0) $display("TEST PASSED");
    $finish;
  end
  initial begin #100000; $display("FAIL: timeout"); $finish; end
endmodule
