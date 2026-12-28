// A small timer: after "start" it counts ten clocks. Then "done" is 1 for one clock.

`timescale 1ns/1ps

module timer(
    input  wire       clk,
    input  wire       start,
    output wire       busy,
    output reg        done = 0,
    output wire [3:0] count
);

reg [3:0] left = 0;  // so many clocks are left

assign busy = left != 0;
assign count = 10 - left;

always @(posedge clk) begin
    done <= 0;
    if (start) begin
        left <= 10;
    end else if (left != 0) begin
        left <= left - 1;
        done <= left == 1;
    end
end

endmodule
