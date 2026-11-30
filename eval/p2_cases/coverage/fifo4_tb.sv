module tb;
  reg clk = 1'b0, rst = 1'b1, push = 1'b0, pop = 1'b0;
  reg [7:0] din = 8'h00;
  wire [7:0] dout;
  wire full, empty;
  wire [2:0] count;
  fifo4 dut(.clk(clk), .rst(rst), .push(push), .pop(pop), .din(din),
            .dout(dout), .full(full), .empty(empty), .count(count));
  always #5 clk = ~clk;
  initial begin
    repeat (2) @(posedge clk);
    @(negedge clk); rst = 1'b0;
    if (!empty || full || count !== 3'd0) $fatal(1, "not empty after reset");
    push = 1'b1; din = 8'hA5;
    @(negedge clk); push = 1'b0;
    if (empty || dout !== 8'hA5 || count !== 3'd1) $fatal(1, "push");
    pop = 1'b1;
    @(negedge clk); pop = 1'b0;
    if (!empty) $fatal(1, "pop");
    $display("WL_TEST_PASS");
    $finish;
  end
endmodule
