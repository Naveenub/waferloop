module tb;
  reg clk = 1'b0, rst = 1'b1, push = 1'b0, pop = 1'b0, flush = 1'b0, clr_err = 1'b0;
  reg [7:0] din = 8'h00;
  reg [4:0] af_thresh = 5'd12, ae_thresh = 5'd2;
  wire [7:0] dout;
  wire full, empty, almost_full, almost_empty, overflow, underflow;
  wire [4:0] level, wp, rp;
  integer i;
  fifo16 dut(.clk(clk), .rst(rst), .push(push), .din(din), .pop(pop), .flush(flush), .clr_err(clr_err),
             .af_thresh(af_thresh), .ae_thresh(ae_thresh), .dout(dout), .full(full), .empty(empty),
             .almost_full(almost_full), .almost_empty(almost_empty), .overflow(overflow),
             .underflow(underflow), .level(level), .wp_o(wp), .rp_o(rp));
  always #5 clk = ~clk;
  initial begin
    repeat (2) @(posedge clk);
    @(negedge clk); rst = 1'b0;
    if (!empty || full || level !== 5'd0) $fatal(1, "not empty after reset");
    // write five words, then read them back in order
    for (i = 0; i < 5; i = i + 1) begin
      push = 1'b1; din = 8'h10 + i;
      @(negedge clk);
    end
    push = 1'b0;
    if (level !== 5'd5 || empty) $fatal(1, "level after five pushes");
    for (i = 0; i < 5; i = i + 1) begin
      if (dout !== 8'h10 + i) $fatal(1, "word %0d", i);
      pop = 1'b1;
      @(negedge clk);
    end
    pop = 1'b0;
    if (!empty || level !== 5'd0) $fatal(1, "not drained");
    $display("WL_TEST_PASS");
    $finish;
  end
endmodule
