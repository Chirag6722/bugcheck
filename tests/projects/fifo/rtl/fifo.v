// A small FIFO for testing bugcheck itself. It holds up to 4 values.

`timescale 1ns / 1ps

module fifo #
(
    parameter WIDTH = 8
)
(
    input  wire              clk,
    input  wire              rst,
    input  wire              push,
    input  wire              pop,
    input  wire [WIDTH-1:0]  din,
    output reg  [WIDTH-1:0]  dout,
    output wire              full, empty,
    output wire              nearly_full, // only for the outside world: the FIFO itself does not use it
    output reg  [2:0]        count = 0
);

reg [WIDTH-1:0] mem [0:3];
reg [1:0] rd = 0;
reg [1:0] wr = 0;

assign full = count == 4;
assign empty = count == 0;
assign nearly_full = count >= 3;

always @(posedge clk) begin
    if (rst) begin
        rd <= 0;
        wr <= 0;
        count <= 0;
        dout <= 0;
    end else begin
        if (push && !full) begin
            mem[wr] <= din;
            wr <= wr + 1;
        end
        if (pop && !empty) begin
            dout <= mem[rd];
            rd <= rd + 1;
        end
        count <= count + (push && !full) - (pop && !empty);
    end
end

endmodule
