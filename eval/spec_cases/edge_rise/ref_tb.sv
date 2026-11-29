module tb;
  reg clk = 0, rst_n = 0, d = 0, ref_d = 0;
  wire pulse;
  reg [15:0] pat = 16'b0011_0111_1010_0110;
  integer errors = 0, i;
  edge_rise dut (.clk(clk), .rst_n(rst_n), .d(d), .pulse(pulse));
  always #5 clk = ~clk;
  always @(posedge clk)
    if (!rst_n) ref_d <= 0;
    else ref_d <= d;
  task check;
    begin
      #1;
      if (pulse !== (d & ~ref_d)) begin
        errors = errors + 1;
        $display("FAIL: d=%b pulse=%b expected %b", d, pulse, d & ~ref_d);
      end
    end
  endtask
  initial begin
    repeat (2) @(negedge clk);
    check;
    rst_n = 1;
    for (i = 0; i < 32; i = i + 1) begin
      d = pat[i % 16];
      check;
      @(negedge clk);
    end
    d = 1; check; @(negedge clk); check;  // held high: one pulse only
    rst_n = 0; d = 1; @(negedge clk); rst_n = 1; check;  // reset clears history
    if (errors == 0) $display("TEST PASSED");
    $finish;
  end
  initial begin #100000; $display("FAIL: timeout"); $finish; end
endmodule
