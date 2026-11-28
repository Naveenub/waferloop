module tb;
  reg [1:0] op;
  reg [7:0] a, b;
  wire [7:0] y;
  alu_small dut(.op(op), .a(a), .b(b), .y(y));
  initial begin
    a = 8'd7; b = 8'd5;
    op = 2'd0; #1; if (y !== 8'd12) $fatal(1, "add");
    op = 2'd1; #1; if (y !== 8'd2) $fatal(1, "sub");
    $display("WL_TEST_PASS");
    $finish;
  end
endmodule
