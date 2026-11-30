// Byte-wise CRC-8 (polynomial 0x07, no reflection). `init` clears the running value; `valid`
// is high once at least one byte has been absorbed since the last clear.
module crc8(
  input clk, input rst, input init, input en, input [7:0] data,
  output reg [7:0] crc, output reg valid
);
  function [7:0] step(input [7:0] c, input [7:0] d);
    reg [7:0] x;
    integer i;
    begin
      x = c ^ d;
      for (i = 0; i < 8; i = i + 1) begin
        if (x[7]) x = (x << 1) ^ 8'h07;
        else x = x << 1;
      end
      step = x;
    end
  endfunction
  always @(posedge clk) begin
    if (rst) begin
      crc <= 8'h00; valid <= 1'b0;
    end else if (init) begin
      crc <= 8'h00; valid <= 1'b0;
    end else if (en) begin
      crc <= step(crc, data); valid <= 1'b1;
    end
  end
endmodule
