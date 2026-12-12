// UART transceiver: baud tick generator, transmitter (8 data bits, optional parity, 1 stop bit) and a
// receiver with 16x oversampling, mid-bit sampling, parity, framing, break and overrun detection.
// parity: 0 = none, 1 = even, 2 = odd (3 behaves as none). One tick = 1/OSR of a bit time (OSR = 16).
// OSR and the transmitter's TXBITS exist so the formal wrapper can instantiate a shallow configuration.

module uart_baud #(parameter DIV = 8) (input clk, input rst, output tick);
  reg [15:0] c = 16'd0;
  assign tick = (c == DIV - 1);
  always @(posedge clk) begin
    if (rst || tick) c <= 16'd0;
    else c <= c + 16'd1;
  end
endmodule

module uart_tx #(parameter OSR = 16, parameter NBITS = 8) (
  input clk, input rst, input tick, input start, input [7:0] data, input [1:0] parity,
  output reg txd, output busy, output reg done,
  output [2:0] st_o, output [2:0] bit_o, output [3:0] os_o
);
  localparam IDLE = 3'd0, START = 3'd1, DATA = 3'd2, PAR = 3'd3, STOP = 3'd4;
  localparam [3:0] OSL = OSR - 1;      // last tick of a bit
  localparam [2:0] NBL = NBITS - 1;    // index of the last data bit
  reg [2:0] st = IDLE;
  reg [3:0] os = 4'd0;      // ticks into the current bit
  reg [2:0] bi = 3'd0;      // data bits already sent
  reg [7:0] sh = 8'd0;
  reg pacc = 1'b0;          // running parity of the bits sent so far
  reg [1:0] par_q = 2'd0;
  initial begin txd = 1'b1; done = 1'b0; end
  assign busy = (st != IDLE);
  assign st_o = st;
  assign bit_o = bi;
  assign os_o = os;
  wire par_on = (par_q == 2'd1) || (par_q == 2'd2);
  always @(posedge clk) begin
    done <= 1'b0;
    if (rst) begin
      st <= IDLE; txd <= 1'b1; os <= 4'd0; bi <= 3'd0;
    end else begin
      case (st)
        IDLE: begin
          txd <= 1'b1;
          if (start) begin
            sh <= data;
            par_q <= parity;
            pacc <= 1'b0;
            txd <= 1'b0;
            os <= 4'd0;
            st <= START;
          end
        end
        START: if (tick) begin
          if (os == OSL) begin
            os <= 4'd0; bi <= 3'd0;
            txd <= sh[0];
            pacc <= sh[0];
            sh <= {1'b0, sh[7:1]};
            st <= DATA;
          end else os <= os + 4'd1;
        end
        DATA: if (tick) begin
          if (os == OSL) begin
            os <= 4'd0;
            if (bi == NBL) begin
              if (par_on) begin txd <= (par_q == 2'd2) ? ~pacc : pacc; st <= PAR; end
              else begin txd <= 1'b1; st <= STOP; end
            end else begin
              txd <= sh[0];
              pacc <= pacc ^ sh[0];
              sh <= {1'b0, sh[7:1]};
              bi <= bi + 3'd1;
            end
          end else os <= os + 4'd1;
        end
        PAR: if (tick) begin
          if (os == OSL) begin os <= 4'd0; txd <= 1'b1; st <= STOP; end
          else os <= os + 4'd1;
        end
        STOP: if (tick) begin
          if (os == OSL) begin os <= 4'd0; st <= IDLE; done <= 1'b1; end
          else os <= os + 4'd1;
        end
        default: st <= IDLE;
      endcase
    end
  end
endmodule

module uart_rx #(parameter OSR = 16) (
  input clk, input rst, input tick, input rxd, input [1:0] parity, input rd,
  output reg [7:0] data, output reg valid, output reg perr, output reg ferr,
  output reg brk, output reg ovr, output busy,
  output [2:0] st_o, output [2:0] bit_o, output [3:0] os_o
);
  localparam IDLE = 3'd0, START = 3'd1, DATA = 3'd2, PAR = 3'd3, STOP = 3'd4;
  localparam [3:0] OSL = OSR - 1;
  localparam [3:0] OSH = (OSR / 2) - 1;   // mid-bit tick
  reg [2:0] st = IDLE;
  reg [3:0] os = 4'd0;
  reg [2:0] bi = 3'd0;
  reg [7:0] sh = 8'd0;
  reg pbit = 1'b0;
  reg pacc = 1'b0;          // running parity of the sampled data bits
  reg s1 = 1'b1, s2 = 1'b1;   // two-flop synchronizer
  initial begin data = 8'd0; valid = 1'b0; perr = 1'b0; ferr = 1'b0; brk = 1'b0; ovr = 1'b0; end
  assign busy = (st != IDLE);
  assign st_o = st;
  assign bit_o = bi;
  assign os_o = os;
  wire par_on = (parity == 2'd1) || (parity == 2'd2);
  wire exp_par = (parity == 2'd2) ? ~pacc : pacc;
  always @(posedge clk) begin
    s1 <= rxd;
    s2 <= s1;
    if (rd) begin valid <= 1'b0; perr <= 1'b0; ferr <= 1'b0; brk <= 1'b0; ovr <= 1'b0; end
    if (rst) begin
      st <= IDLE; os <= 4'd0; bi <= 3'd0;
      valid <= 1'b0; perr <= 1'b0; ferr <= 1'b0; brk <= 1'b0; ovr <= 1'b0;
    end else begin
      case (st)
        IDLE: if (!s2) begin st <= START; os <= 4'd0; end
        START: if (tick) begin
          if (os == OSH) begin
            if (!s2) begin os <= 4'd0; bi <= 3'd0; pacc <= 1'b0; st <= DATA; end
            else st <= IDLE;                       // glitch, not a start bit
          end else os <= os + 4'd1;
        end
        DATA: if (tick) begin
          if (os == OSL) begin
            os <= 4'd0;
            sh <= {s2, sh[7:1]};
            pacc <= pacc ^ s2;
            if (bi == 3'd7) st <= par_on ? PAR : STOP;
            else bi <= bi + 3'd1;
          end else os <= os + 4'd1;
        end
        PAR: if (tick) begin
          if (os == OSL) begin os <= 4'd0; pbit <= s2; st <= STOP; end
          else os <= os + 4'd1;
        end
        STOP: if (tick) begin
          if (os == OSL) begin
            os <= 4'd0;
            st <= IDLE;
            if (valid && !rd) ovr <= 1'b1;         // previous byte not read yet: drop this one
            else begin
              data <= sh;
              valid <= 1'b1;
              ferr <= !s2;
              perr <= par_on && (pbit != exp_par);
              brk <= !s2 && (sh == 8'd0) && (!par_on || !pbit);
            end
          end else os <= os + 4'd1;
        end
        default: st <= IDLE;
      endcase
    end
  end
endmodule

module uart_core #(parameter DIV = 8, parameter OSR = 16, parameter TXBITS = 8) (
  input clk, input rst, input [1:0] parity,
  input [7:0] tx_data, input tx_start, output txd, output tx_busy, output tx_done,
  input rxd, input rx_read, output [7:0] rx_data, output rx_valid,
  output rx_perr, output rx_ferr, output rx_brk, output rx_ovr, output rx_busy,
  output [2:0] dbg_tx_state, output [2:0] dbg_tx_bit, output [3:0] dbg_tx_os,
  output [2:0] dbg_rx_state, output [2:0] dbg_rx_bit, output [3:0] dbg_rx_os
);
  wire tick;
  uart_baud #(.DIV(DIV)) baud(.clk(clk), .rst(rst), .tick(tick));
  uart_tx #(.OSR(OSR), .NBITS(TXBITS)) tx(.clk(clk), .rst(rst), .tick(tick), .start(tx_start), .data(tx_data), .parity(parity),
             .txd(txd), .busy(tx_busy), .done(tx_done),
             .st_o(dbg_tx_state), .bit_o(dbg_tx_bit), .os_o(dbg_tx_os));
  uart_rx #(.OSR(OSR)) rx(.clk(clk), .rst(rst), .tick(tick), .rxd(rxd), .parity(parity), .rd(rx_read),
             .data(rx_data), .valid(rx_valid), .perr(rx_perr), .ferr(rx_ferr), .brk(rx_brk),
             .ovr(rx_ovr), .busy(rx_busy),
             .st_o(dbg_rx_state), .bit_o(dbg_rx_bit), .os_o(dbg_rx_os));
endmodule
