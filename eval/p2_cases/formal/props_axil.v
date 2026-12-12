// AXI4-Lite handshake rules on a narrow instance (8-bit data, 8-bit address): ready only with valid, and a
// response (valid, payload) is held stable until the master accepts it.
module axil_formal(input clk, input rst, input [7:0] awaddr, input awvalid, input [7:0] wdata,
                   input wstrb, input wvalid, input bready, input [7:0] araddr, input arvalid,
                   input rready, input [7:0] irq_set);
  wire awready, wready, arready, bvalid, rvalid, irq;
  wire [1:0] bresp, rresp;
  wire [7:0] rdata, ctrl_o;
  axil_regs #(.DW(8), .AW(8)) dut(.clk(clk), .rst(rst), .awaddr(awaddr), .awvalid(awvalid), .awready(awready),
    .wdata(wdata), .wstrb(wstrb), .wvalid(wvalid), .wready(wready), .bresp(bresp), .bvalid(bvalid),
    .bready(bready), .araddr(araddr), .arvalid(arvalid), .arready(arready), .rdata(rdata), .rresp(rresp),
    .rvalid(rvalid), .rready(rready), .irq_set(irq_set), .ctrl_o(ctrl_o), .irq(irq));
  reg past_ok = 1'b0, rst_q = 1'b0, bvalid_q = 1'b0, bready_q = 1'b0, rvalid_q = 1'b0, rready_q = 1'b0;
  reg [1:0] bresp_q = 2'd0, rresp_q = 2'd0;
  reg [7:0] rdata_q = 8'd0;
  always @(posedge clk) begin
    past_ok <= 1'b1;
    rst_q <= rst; bvalid_q <= bvalid; bready_q <= bready; bresp_q <= bresp;
    rvalid_q <= rvalid; rready_q <= rready; rresp_q <= rresp; rdata_q <= rdata;
    assert (awready == wready);
    if (awready) assert (awvalid && wvalid && !bvalid);
    if (arready) assert (arvalid && !rvalid);
    if (past_ok && !rst_q && bvalid_q && !bready_q) assert (bvalid && bresp == bresp_q);
    if (past_ok && !rst_q && rvalid_q && !rready_q) assert (rvalid && rresp == rresp_q && rdata == rdata_q);
  end
endmodule
