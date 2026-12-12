module tb;
  reg clk = 1'b0, rst = 1'b1, tx_start = 1'b0, rx_read = 1'b0;
  reg [1:0] parity = 2'd0;
  reg [7:0] tx_data = 8'h00;
  wire txd, tx_busy, tx_done, rx_valid, rx_perr, rx_ferr, rx_brk, rx_ovr, rx_busy;
  wire [7:0] rx_data;
  wire [2:0] dts, dtb, drs, drb;
  wire [3:0] dto, dro;
  integer guard;
  // txd is wired straight back into rxd (loopback), DIV = 2 keeps the run short
  uart_core #(.DIV(2)) dut(.clk(clk), .rst(rst), .parity(parity), .tx_data(tx_data), .tx_start(tx_start),
    .txd(txd), .tx_busy(tx_busy), .tx_done(tx_done), .rxd(txd), .rx_read(rx_read), .rx_data(rx_data),
    .rx_valid(rx_valid), .rx_perr(rx_perr), .rx_ferr(rx_ferr), .rx_brk(rx_brk), .rx_ovr(rx_ovr),
    .rx_busy(rx_busy), .dbg_tx_state(dts), .dbg_tx_bit(dtb), .dbg_tx_os(dto),
    .dbg_rx_state(drs), .dbg_rx_bit(drb), .dbg_rx_os(dro));
  always #5 clk = ~clk;
  initial begin
    repeat (3) @(posedge clk);
    @(negedge clk); rst = 1'b0;
    repeat (4) @(posedge clk);
    @(negedge clk);
    tx_data = 8'hA7; tx_start = 1'b1;
    @(negedge clk); tx_start = 1'b0;
    guard = 0;
    while (!rx_valid && guard < 2000) begin @(negedge clk); guard = guard + 1; end
    if (!rx_valid) $fatal(1, "no byte received");
    if (rx_data !== 8'hA7 || rx_perr || rx_ferr || rx_brk || rx_ovr) $fatal(1, "bad byte %h", rx_data);
    rx_read = 1'b1;
    @(negedge clk); rx_read = 1'b0;
    if (rx_valid) $fatal(1, "valid not cleared");
    $display("WL_TEST_PASS");
    $finish;
  end
endmodule
