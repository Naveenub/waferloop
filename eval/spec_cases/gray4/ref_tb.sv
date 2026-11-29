module tb;
  reg [3:0] bin = 0;
  wire [3:0] gray;
  reg [3:0] prev;
  integer errors = 0, i;
  gray4 dut (.bin(bin), .gray(gray));
  initial begin
    for (i = 0; i < 16; i = i + 1) begin
      bin = i[3:0];
      #1;
      if (gray !== (bin ^ (bin >> 1))) begin
        errors = errors + 1;
        $display("FAIL: bin=%0d gray=%b", bin, gray);
      end
      if (i > 0 && $countones(gray ^ prev) != 1) begin
        errors = errors + 1;
        $display("FAIL: gray codes %b and %b differ by more than one bit", prev, gray);
      end
      prev = gray;
    end
    if (errors == 0) $display("TEST PASSED");
    $finish;
  end
  initial begin #10000; $display("FAIL: timeout"); $finish; end
endmodule
