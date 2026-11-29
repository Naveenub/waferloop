module tb;
  reg [7:0] req = 0;
  wire [2:0] idx;
  wire valid;
  integer errors = 0, i, k;
  reg [2:0] exp_idx;
  reg exp_valid;
  prienc8 dut (.req(req), .idx(idx), .valid(valid));
  initial begin
    for (i = 0; i < 256; i = i + 1) begin
      req = i[7:0];
      exp_idx = 0;
      exp_valid = (i != 0);
      for (k = 0; k < 8; k = k + 1) if (req[k]) exp_idx = k[2:0];  // highest set bit wins
      #1;
      if (valid !== exp_valid) begin
        errors = errors + 1;
        $display("FAIL: req=%b valid=%b expected %b", req, valid, exp_valid);
      end
      if (exp_valid && idx !== exp_idx) begin
        errors = errors + 1;
        $display("FAIL: req=%b idx=%0d expected %0d", req, idx, exp_idx);
      end
    end
    if (errors == 0) $display("TEST PASSED");
    $finish;
  end
  initial begin #100000; $display("FAIL: timeout"); $finish; end
endmodule
