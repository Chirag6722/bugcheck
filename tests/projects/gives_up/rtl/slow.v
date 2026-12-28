// Needs 20 clocks, and then says that it is done.

`timescale 1ns / 1ps

module slow
(
    input  wire clk,
    output wire done
);

reg [4:0] count = 0;

assign done = count == 20;

always @(posedge clk)
    count <= count + 1;

endmodule
