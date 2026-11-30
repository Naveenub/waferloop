// fifo4 with a bug: a push is accepted even when the FIFO is full, so the count overflows.
module fifo4(
  input clk, input rst, input push, input pop, input [7:0] din,
  output [7:0] dout, output full, output empty, output [2:0] count
);
  reg [7:0] m0, m1, m2, m3;
  reg [1:0] wp, rp;
  reg [2:0] cnt;
  initial begin wp = 2'd0; rp = 2'd0; cnt = 3'd0; end
  assign full = (cnt == 3'd4);
  assign empty = (cnt == 3'd0);
  assign count = cnt;
  assign dout = (rp == 2'd0) ? m0 : (rp == 2'd1) ? m1 : (rp == 2'd2) ? m2 : m3;
  wire do_push = push;
  wire do_pop = pop && !empty;
  always @(posedge clk) begin
    if (rst) begin
      wp <= 2'd0; rp <= 2'd0; cnt <= 3'd0;
    end else begin
      if (do_push) begin
        case (wp)
          2'd0: m0 <= din;
          2'd1: m1 <= din;
          2'd2: m2 <= din;
          default: m3 <= din;
        endcase
        wp <= wp + 2'd1;
      end
      if (do_pop) rp <= rp + 2'd1;
      if (do_push && !do_pop) cnt <= cnt + 3'd1;
      else if (do_pop && !do_push) cnt <= cnt - 3'd1;
    end
  end
endmodule
