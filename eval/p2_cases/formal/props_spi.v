// Frame and clock invariants of spi_master with free mode and miso inputs.
module spi_formal(input clk, input rst, input start, input cpol, input cpha,
                  input miso);
  localparam NB = 2;                                // shallow frame: 4 edges
  localparam [4:0] NE = 2 * NB;                     // edges per frame
  localparam [4:0] NE1 = 2 * NB - 1;
  wire [3:0] div = 4'd1;                            // one cycle per half period keeps the frame shallow
  wire [7:0] tx_data = 8'hA5;                       // payload does not matter for these invariants
  wire sclk, mosi, cs_n, busy, done, cpol_q;
  wire [7:0] rx_data;
  wire [1:0] st;
  wire [4:0] edges;
  spi_master #(.NB(NB)) dut(.clk(clk), .rst(rst), .start(start), .tx_data(tx_data), .cpol(cpol), .cpha(cpha),
                 .div(div), .miso(miso), .sclk(sclk), .mosi(mosi), .cs_n(cs_n), .busy(busy), .done(done),
                 .rx_data(rx_data), .st_o(st), .edges_o(edges), .cpol_o(cpol_q));
  always @(posedge clk) begin
    assert (edges <= NE);                          // 2*NB clock edges per frame, never more
    assert (busy == !cs_n);                           // chip select frames the transfer
    if (st == 2'd0) assert (!busy);
    if (st == 2'd1) assert (edges == 5'd0);
    if (st == 2'd3) assert (edges == NE);
    if (st == 2'd2) assert (edges <= NE1);
    if (busy) assert (sclk == (cpol_q ^ edges[0]));   // sclk toggles once per edge from its idle level
    if (done) assert (!busy);
  end
endmodule
