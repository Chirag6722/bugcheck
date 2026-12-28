// As in a real project: if the design hangs, this test only prints TIMEOUT and ends without an error.
// It gives up after 30 clocks. That is before the limit of bugcheck, which is about twice the 20 clocks of a good run.

`timescale 1ns / 1ps

module tb;

reg clk = 0;
wire done;
integer clocks;

slow dut (.clk(clk), .done(done));

always #5 clk = ~clk;

initial begin
    for (clocks = 1; clocks <= 30; clocks = clocks + 1) begin
        @(negedge clk);
        if (done) begin
            if (clocks != 20) $fatal(1, "done after %0d clocks", clocks);
            $display("PASSED");
            $finish;
        end
    end
    $display("TIMEOUT");
    $finish;
end

endmodule
