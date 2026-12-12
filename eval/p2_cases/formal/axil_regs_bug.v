// axil_regs with a bug: bvalid is dropped one cycle after it is raised, whether or not bready was high, so a
// write response can vanish before the master accepts it (AXI requires it to be held until bready).
// AXI4-Lite slave with an eight-word register file, one outstanding transaction per channel pair.
//   0x00 CTRL     rw, byte strobes; bits [7:0] are the interrupt enable mask
//   0x04 COUNTS   ro, {write count[3:0], read count[3:0]}; a write to it answers SLVERR
//   0x08 SCRATCH0 rw, byte strobes
//   0x0C SCRATCH1 rw, byte strobes
//   0x10..0x18    reserved: write ignored, read as zero (OKAY)
//   0x1C IRQSTAT  read: pending bits; write 1 to clear (byte 0 strobe)
// Addresses at or above 0x20 answer DECERR. irq_set pulses set pending bits; irq = |(pending & CTRL[7:0]).
// DW and AW are parameters so the formal wrapper can use a narrow bus (DW >= 8, AW >= 6).
module axil_regs #(parameter DW = 32, parameter AW = 32) (
  input clk, input rst,
  input [AW-1:0] awaddr, input awvalid, output awready,
  input [DW-1:0] wdata, input [DW/8-1:0] wstrb, input wvalid, output wready,
  output reg [1:0] bresp, output reg bvalid, input bready,
  input [AW-1:0] araddr, input arvalid, output arready,
  output reg [DW-1:0] rdata, output reg [1:0] rresp, output reg rvalid, input rready,
  input [7:0] irq_set,
  output [DW-1:0] ctrl_o, output irq
);
  localparam [1:0] OKAY = 2'b00, SLVERR = 2'b10, DECERR = 2'b11;
  reg [DW-1:0] ctrl = 0, scr0 = 0, scr1 = 0;
  reg [7:0] pend = 8'd0;
  reg [3:0] wr_cnt = 4'd0, rd_cnt = 4'd0;
  integer i;
  initial begin bvalid = 1'b0; bresp = OKAY; rvalid = 1'b0; rresp = OKAY; rdata = 0; end

  assign ctrl_o = ctrl;
  assign irq = |(pend & ctrl[7:0]);

  // write channel: AW and W are accepted together, only when no response is pending
  wire wr_go = awvalid && wvalid && !bvalid;
  assign awready = wr_go;
  assign wready = wr_go;
  wire [2:0] widx = awaddr[4:2];
  wire w_in_range = (awaddr[AW-1:5] == 0);

  // read channel
  wire rd_go = arvalid && !rvalid;
  assign arready = rd_go;
  wire [2:0] ridx = araddr[4:2];
  wire r_in_range = (araddr[AW-1:5] == 0);

  reg [DW-1:0] rmux;
  always @* begin
    case (ridx)
      3'd0: rmux = ctrl;
      3'd1: rmux = {wr_cnt, rd_cnt};
      3'd2: rmux = scr0;
      3'd3: rmux = scr1;
      3'd7: rmux = {{(DW-8){1'b0}}, pend};
      default: rmux = 0;
    endcase
  end

  always @(posedge clk) begin
    if (rst) begin
      bvalid <= 1'b0; bresp <= OKAY; rvalid <= 1'b0; rresp <= OKAY; rdata <= 0;
      ctrl <= 0; scr0 <= 0; scr1 <= 0; pend <= 8'd0; wr_cnt <= 4'd0; rd_cnt <= 4'd0;
    end else begin
      pend <= pend | irq_set;
      if (bvalid) bvalid <= 1'b0;
      if (rvalid && rready) rvalid <= 1'b0;

      if (wr_go) begin
        bvalid <= 1'b1;
        if (!w_in_range) bresp <= DECERR;
        else if (widx == 3'd1) bresp <= SLVERR;
        else begin
          bresp <= OKAY;
          wr_cnt <= wr_cnt + 4'd1;
          case (widx)
            3'd0: for (i = 0; i < DW/8; i = i + 1) if (wstrb[i]) ctrl[8*i +: 8] <= wdata[8*i +: 8];
            3'd2: for (i = 0; i < DW/8; i = i + 1) if (wstrb[i]) scr0[8*i +: 8] <= wdata[8*i +: 8];
            3'd3: for (i = 0; i < DW/8; i = i + 1) if (wstrb[i]) scr1[8*i +: 8] <= wdata[8*i +: 8];
            3'd7: if (wstrb[0]) pend <= (pend | irq_set) & ~wdata[7:0];
            default: ;
          endcase
        end
      end

      if (rd_go) begin
        rvalid <= 1'b1;
        if (!r_in_range) begin rresp <= DECERR; rdata <= 0; end
        else begin rresp <= OKAY; rdata <= rmux; rd_cnt <= rd_cnt + 4'd1; end
      end
    end
  end
endmodule
