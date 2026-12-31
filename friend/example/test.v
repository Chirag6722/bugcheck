// The same test, with a check for "busy" and a better one for "count".

`timescale 1ns/1ps

module test;

reg clk = 0, start = 0;
wire busy, done;
wire [3:0] count;
integer i, pulses = 0;

timer dut(.clk(clk), .start(start), .busy(busy), .done(done), .count(count));

always #5 clk = ~clk;

initial begin
    @(negedge clk) start = 1;
    @(negedge clk) start = 0;
    for (i = 0; i < 20; i = i + 1) begin
        @(negedge clk);
        if (done) pulses = pulses + 1;
        if (busy !== (i < 9)) $fatal(1, "busy is wrong");
        if (count !== (i < 9 ? i + 1 : 10)) $fatal(1, "count is wrong");
    end
    if (pulses != 1) $fatal(1, "done must be 1 for exactly one clock");
    $display("all good");
    $finish;
end

endmodule
