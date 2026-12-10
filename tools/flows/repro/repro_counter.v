// Default design for `make flow-repro` (P0 exit criterion). Small, self-contained, no network:
// the flow runs twice in the sandbox and the manifest, netlist hash, GDS digest and metrics must match.
module repro_counter (
    input  wire        clk,
    input  wire        rst,
    input  wire        en,
    output reg  [15:0] count
);
    always @(posedge clk) begin
        if (rst) count <= 16'd0;
        else if (en) count <= count + 16'd1;
    end
endmodule
