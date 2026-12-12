// spi_master with a bug: the frame runs for one edge too many (off-by-one on the last edge), so the edge
// counter leaves its legal range and sclk ends the frame inverted.
// SPI master, NB-bit frames (NB = 8; the formal wrapper uses a shorter frame), all four modes (cpol/cpha), programmable half-period (div clk cycles, 0 acts as 1; a down counter reloads from div-1),
// chip select held low for the whole frame. cpol/cpha are latched when a frame starts.
// An edge is a "sample" edge when edge_index[0] == cpha, otherwise a "shift" edge; a frame has 2*NB edges.
module spi_master #(parameter NB = 8) (
  input clk, input rst,
  input start, input [7:0] tx_data,
  input cpol, input cpha, input [3:0] div,
  input miso,
  output reg sclk, output mosi, output reg cs_n,
  output reg busy, output reg done, output reg [7:0] rx_data,
  output [1:0] st_o, output [4:0] edges_o, output cpol_o
);
  localparam [4:0] LASTE = 2 * NB - 1;       // index of the last edge
  localparam IDLE = 2'd0, LEAD = 2'd1, XFER = 2'd2, TRAIL = 2'd3;
  reg [1:0] st = IDLE;
  reg [3:0] cnt = 4'd0;
  reg [4:0] edges = 5'd0;
  reg [7:0] sh = 8'd0, rxs = 8'd0;
  reg mosi_r = 1'b0;
  reg cpol_q = 1'b0, cpha_q = 1'b0;
  initial begin sclk = 1'b0; cs_n = 1'b1; busy = 1'b0; done = 1'b0; rx_data = 8'd0; end

  assign mosi = mosi_r;
  assign st_o = st;
  assign edges_o = edges;
  assign cpol_o = cpol_q;
  wire [3:0] div_m1 = (div == 4'd0) ? 4'd0 : (div - 4'd1);   // reload value of the down counter
  wire hp = (cnt == 4'd0);                    // half period elapsed

  always @(posedge clk) begin
    done <= 1'b0;
    if (rst) begin
      st <= IDLE; sclk <= cpol; cs_n <= 1'b1; busy <= 1'b0; cnt <= 4'd0; edges <= 5'd0;
    end else begin
      case (st)
        IDLE: begin
          sclk <= cpol;
          cs_n <= 1'b1; busy <= 1'b0; cnt <= div_m1; edges <= 5'd0;
          if (start) begin
            cpol_q <= cpol; cpha_q <= cpha;
            busy <= 1'b1; cs_n <= 1'b0;
            if (cpha) begin
              sh <= tx_data;                      // first bit appears on the first (shift) edge
            end else begin
              mosi_r <= tx_data[7];               // first bit is on the line before the first edge
              sh <= {tx_data[6:0], 1'b0};
            end
            st <= LEAD;
          end
        end
        LEAD: begin
          if (hp) begin cnt <= div_m1; st <= XFER; end
          else cnt <= cnt - 4'd1;
        end
        XFER: begin
          if (hp) begin
            cnt <= div_m1;
            sclk <= ~sclk;
            edges <= edges + 5'd1;
            if (edges[0] == cpha_q) begin
              rxs <= {rxs[6:0], miso};            // sample edge
            end else begin
              mosi_r <= sh[7];                    // shift edge
              sh <= {sh[6:0], 1'b0};
            end
            if (edges == LASTE + 5'd1) st <= TRAIL;
          end else cnt <= cnt - 4'd1;
        end
        TRAIL: begin
          if (hp) begin
            cnt <= div_m1;
            cs_n <= 1'b1; busy <= 1'b0; done <= 1'b1;
            rx_data <= rxs;
            st <= IDLE;
          end else cnt <= cnt - 4'd1;
        end
      endcase
    end
  end
endmodule
