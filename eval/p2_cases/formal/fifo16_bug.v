// fifo16 with a bug: when a push and a pop happen in the same cycle the level counter is incremented, so
// it drifts away from wp - rp.
// 16-entry x 8-bit synchronous FIFO with registered occupancy, programmable almost-full / almost-empty
// thresholds, sticky overflow / underflow flags, a flush input and a first-word-fall-through read port.
// Pointers are 5 bits wide (one extra wrap bit) and `level` is kept separately so the two can be
// cross-checked: level == wp - rp at all times.
module fifo16(
  input clk, input rst,
  input push, input [7:0] din,
  input pop,
  input flush, input clr_err,
  input [4:0] af_thresh,       // almost_full  when level >= af_thresh
  input [4:0] ae_thresh,       // almost_empty when level <= ae_thresh
  output [7:0] dout,
  output full, output empty, output almost_full, output almost_empty,
  output reg overflow, output reg underflow,
  output [4:0] level,
  output [4:0] wp_o, output [4:0] rp_o
);
  reg [7:0] mem [0:15];
  reg [4:0] wp = 5'd0, rp = 5'd0, lvl = 5'd0;
  initial begin overflow = 1'b0; underflow = 1'b0; end

  assign level = lvl;
  assign wp_o = wp;
  assign rp_o = rp;
  assign full  = (lvl == 5'd16);
  assign empty = (lvl == 5'd0);
  assign almost_full  = (lvl >= af_thresh);
  assign almost_empty = (lvl <= ae_thresh);
  assign dout = mem[rp[3:0]];

  wire do_push = push && !full;
  wire do_pop  = pop && !empty;

  always @(posedge clk) begin
    if (rst || flush) begin
      wp <= 5'd0; rp <= 5'd0; lvl <= 5'd0;
    end else begin
      if (do_push) begin
        mem[wp[3:0]] <= din;
        wp <= wp + 5'd1;
      end
      if (do_pop) rp <= rp + 5'd1;
      if (do_push) lvl <= lvl + 5'd1;
      else if (do_pop && !do_push) lvl <= lvl - 5'd1;
    end
    if (rst || clr_err) begin
      overflow <= 1'b0; underflow <= 1'b0;
    end else begin
      if (push && full && !pop) overflow <= 1'b1;
      if (pop && empty) underflow <= 1'b1;
    end
  end
endmodule
