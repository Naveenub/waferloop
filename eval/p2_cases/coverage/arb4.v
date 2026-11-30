// 4-requester round-robin arbiter with a registered one-hot grant. `last` is the requester
// granted most recently; the next search starts just after it.
module arb4(input clk, input rst, input [3:0] req, output reg [3:0] grant);
  reg [1:0] last;
  reg [3:0] g;
  initial begin grant = 4'b0000; last = 2'd3; end
  always @* begin
    g = 4'b0000;
    case (last)
      2'd0: begin
        if (req[1]) g = 4'b0010;
        else if (req[2]) g = 4'b0100;
        else if (req[3]) g = 4'b1000;
        else if (req[0]) g = 4'b0001;
      end
      2'd1: begin
        if (req[2]) g = 4'b0100;
        else if (req[3]) g = 4'b1000;
        else if (req[0]) g = 4'b0001;
        else if (req[1]) g = 4'b0010;
      end
      2'd2: begin
        if (req[3]) g = 4'b1000;
        else if (req[0]) g = 4'b0001;
        else if (req[1]) g = 4'b0010;
        else if (req[2]) g = 4'b0100;
      end
      default: begin
        if (req[0]) g = 4'b0001;
        else if (req[1]) g = 4'b0010;
        else if (req[2]) g = 4'b0100;
        else if (req[3]) g = 4'b1000;
      end
    endcase
  end
  always @(posedge clk) begin
    if (rst) begin
      grant <= 4'b0000;
      last <= 2'd3;
    end else begin
      grant <= g;
      if (g[0]) last <= 2'd0;
      else if (g[1]) last <= 2'd1;
      else if (g[2]) last <= 2'd2;
      else if (g[3]) last <= 2'd3;
    end
  end
endmodule
