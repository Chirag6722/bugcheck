// A test for timer.v that is too weak. bugcheck shows what it does not check.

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
    end
    if (pulses != 1) $fatal(1, "done must be 1 for exactly one clock");
    if (count == 0) $fatal(1, "the timer did not count");
    $display("all good");
    $finish;
end

endmodule
// A first try of the comment under a pull request.
// A second line for the same try.
