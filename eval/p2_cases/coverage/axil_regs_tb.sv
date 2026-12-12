module tb;
  reg clk = 1'b0, rst = 1'b1;
  reg [31:0] awaddr = 0, wdata = 0, araddr = 0;
  reg [3:0] wstrb = 4'hF;
  reg awvalid = 1'b0, wvalid = 1'b0, bready = 1'b1, arvalid = 1'b0, rready = 1'b1;
  reg [7:0] irq_set = 8'd0;
  wire awready, wready, arready, bvalid, rvalid, irq;
  wire [1:0] bresp, rresp;
  wire [31:0] rdata, ctrl_o;
  integer guard;
  axil_regs dut(.clk(clk), .rst(rst), .awaddr(awaddr), .awvalid(awvalid), .awready(awready),
    .wdata(wdata), .wstrb(wstrb), .wvalid(wvalid), .wready(wready), .bresp(bresp), .bvalid(bvalid),
    .bready(bready), .araddr(araddr), .arvalid(arvalid), .arready(arready), .rdata(rdata), .rresp(rresp),
    .rvalid(rvalid), .rready(rready), .irq_set(irq_set), .ctrl_o(ctrl_o), .irq(irq));
  always #5 clk = ~clk;

  task write(input [31:0] a, input [31:0] d);
    begin
      awaddr = a; wdata = d; awvalid = 1'b1; wvalid = 1'b1;
      guard = 0;
      while (!(awready && wready) && guard < 50) begin @(negedge clk); guard = guard + 1; end
      @(negedge clk); awvalid = 1'b0; wvalid = 1'b0;
      guard = 0;
      while (!bvalid && guard < 50) begin @(negedge clk); guard = guard + 1; end
      @(negedge clk);
    end
  endtask

  task read(input [31:0] a);
    begin
      araddr = a; arvalid = 1'b1;
      guard = 0;
      while (!arready && guard < 50) begin @(negedge clk); guard = guard + 1; end
      @(negedge clk); arvalid = 1'b0;
      guard = 0;
      while (!rvalid && guard < 50) begin @(negedge clk); guard = guard + 1; end
    end
  endtask

  initial begin
    repeat (3) @(posedge clk);
    @(negedge clk); rst = 1'b0;
    @(negedge clk);
    write(32'h08, 32'hDEADBEEF);
    if (bresp !== 2'b00) $fatal(1, "write response");
    read(32'h08);
    if (rdata !== 32'hDEADBEEF || rresp !== 2'b00) $fatal(1, "read back %h", rdata);
    @(negedge clk);
    $display("WL_TEST_PASS");
    $finish;
  end
endmodule
