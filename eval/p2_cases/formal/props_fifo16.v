// Pointer / occupancy consistency of fifo16. The thresholds are free inputs.
module fifo16_formal(input clk, input rst, input push, input [7:0] din, input pop, input flush,
                     input clr_err, input [4:0] af_thresh, input [4:0] ae_thresh);
  wire [7:0] dout;
  wire full, empty, almost_full, almost_empty, overflow, underflow;
  wire [4:0] level, wp, rp;
  fifo16 dut(.clk(clk), .rst(rst), .push(push), .din(din), .pop(pop), .flush(flush), .clr_err(clr_err),
             .af_thresh(af_thresh), .ae_thresh(ae_thresh), .dout(dout), .full(full), .empty(empty),
             .almost_full(almost_full), .almost_empty(almost_empty), .overflow(overflow),
             .underflow(underflow), .level(level), .wp_o(wp), .rp_o(rp));
  always @(posedge clk) begin
    assert (level <= 5'd16);
    assert (level == wp - rp);                 // the occupancy counter matches the pointers
    assert (full == (level == 5'd16));
    assert (empty == (level == 5'd0));
    assert (!(full && empty));
    if (empty) assert (almost_empty);          // level 0 is always <= any ae_thresh
    if (full) assert (almost_full || af_thresh > 5'd16);
  end
endmodule
