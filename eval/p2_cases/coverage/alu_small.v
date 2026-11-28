module alu_small(input [1:0] op, input [7:0] a, input [7:0] b, output reg [7:0] y);
  always @* begin
    case (op)
      2'd0: y = a + b;
      2'd1: y = a - b;
      2'd2: y = a & b;
      default: y = a | b;
    endcase
  end
endmodule
