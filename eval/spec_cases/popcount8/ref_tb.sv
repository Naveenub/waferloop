module tb;
  reg [7:0] x = 0;
  wire [3:0] count;
  integer errors = 0, i, k, n;
  popcount8 dut (.x(x), .count(count));
  initial begin
    for (i = 0; i < 256; i = i + 1) begin
      x = i[7:0];
      n = 0;
      for (k = 0; k < 8; k = k + 1) n = n + x[k];
      #1;
      if (count !== n[3:0]) begin
        errors = errors + 1;
        $display("FAIL: x=%b count=%0d expected %0d", x, count, n);
      end
    end
    if (errors == 0) $display("TEST PASSED");
    $finish;
  end
  initial begin #100000; $display("FAIL: timeout"); $finish; end
endmodule
