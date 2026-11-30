module arb4_formal(input clk, input rst, input [3:0] req);
  wire [3:0] grant;
  arb4 dut(.clk(clk), .rst(rst), .req(req), .grant(grant));
  reg [3:0] req_q = 4'd0;
  always @(posedge clk) req_q <= req;
  always @(posedge clk) begin
    assert ((grant & (grant - 4'd1)) == 4'd0);  // at most one grant
    assert ((grant & ~req_q) == 4'd0);          // only a requester is granted
  end
endmodule
