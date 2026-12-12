module tb;
  reg clk = 1'b0, rst = 1'b1, start = 1'b0, cpol = 1'b0, cpha = 1'b0, miso = 1'b0;
  reg [7:0] tx_data = 8'h00;
  reg [3:0] div = 4'd2;
  wire sclk, mosi, cs_n, busy, done, cpol_q;
  wire [7:0] rx_data;
  wire [1:0] st;
  wire [4:0] edges;
  integer guard;
  spi_master dut(.clk(clk), .rst(rst), .start(start), .tx_data(tx_data), .cpol(cpol), .cpha(cpha),
                 .div(div), .miso(miso), .sclk(sclk), .mosi(mosi), .cs_n(cs_n), .busy(busy), .done(done),
                 .rx_data(rx_data), .st_o(st), .edges_o(edges), .cpol_o(cpol_q));
  always #5 clk = ~clk;
  always @* miso = mosi;                    // loopback: what is shifted out comes back in
  initial begin
    repeat (3) @(posedge clk);
    @(negedge clk); rst = 1'b0;
    repeat (2) @(posedge clk);
    // one mode-0 frame
    @(negedge clk); tx_data = 8'hC5; start = 1'b1;
    @(negedge clk); start = 1'b0;
    guard = 0;
    while (!done && guard < 2000) begin @(negedge clk); guard = guard + 1; end
    if (!done) $fatal(1, "frame did not finish");
    if (rx_data !== 8'hC5) $fatal(1, "loopback mismatch %h", rx_data);
    if (!cs_n || busy) $fatal(1, "cs not released");
    $display("WL_TEST_PASS");
    $finish;
  end
endmodule
