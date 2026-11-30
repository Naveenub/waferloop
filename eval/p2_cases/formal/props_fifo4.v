module fifo4_formal(input clk, input rst, input push, input pop, input [7:0] din);
  wire [7:0] dout;
  wire full, empty;
  wire [2:0] count;
  fifo4 dut(.clk(clk), .rst(rst), .push(push), .pop(pop), .din(din),
            .dout(dout), .full(full), .empty(empty), .count(count));
  reg past_ok = 1'b0;
  reg [2:0] count_q;
  reg push_q, pop_q, rst_q;
  always @(posedge clk) begin
    past_ok <= 1'b1;
    count_q <= count;
    push_q <= push;
    pop_q <= pop;
    rst_q <= rst;
  end
  always @(posedge clk) begin
    assert (count <= 3'd4);
    assert (!(full && empty));
    if (past_ok && rst_q) assert (count == 3'd0);
    if (past_ok && !rst_q) begin
      if (push_q && !pop_q && count_q != 3'd4) assert (count == count_q + 3'd1);
      if (pop_q && !push_q && count_q != 3'd0) assert (count == count_q - 3'd1);
      if (push_q && pop_q && count_q != 3'd0 && count_q != 3'd4) assert (count == count_q);
    end
  end
endmodule
