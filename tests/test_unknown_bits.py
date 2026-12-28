"""Outputs of which some bits have a value and others have none (X, or Z as in tests/test_released.py).

One of the two ways to write "flipped" then makes all bits unknown, and the other comes a tiny step late. So "failed" counts
only with the second one, and a miss is never sure. With real Icarus.
"""

import pytest

from test_command import CHECKED, RUN, bugcheck, make_project, private_temp  # noqa: F401

NOT_SURE = "the tests passed, but some bits had no value (X) at times, and then bugcheck cannot trust a miss"
AGAIN = "written in another way"


@pytest.fixture
def check(tmp_path, capsys):
    def check(design, bench):
        project = make_project(tmp_path, "", "`timescale 1ns/1ns\n" + design)
        (project / "tb.v").write_text("`timescale 1ns/1ns\n" + bench)
        return bugcheck(capsys, project)
    return check


def test_both_ways_miss_it_and_by_hand_the_tests_fail(check):
    """late_x.v. A register gets one unknown bit when done rises, and "!=" with X is no error. "passed" would be wrong."""
    code, rows, text = check(
        "module d(input clk, input start, input [1:0] in, output reg done, output reg [1:0] y);\ninitial begin done = 0; y = 0; end\n"
        "always @(posedge clk) if (start) begin done <= 1; y <= in; end\nendmodule\n",
        "module tb; reg clk = 0, start = 0; reg [1:0] in = 2'bx1; wire done; wire [1:0] y;\n"
        "d one(.clk(clk), .start(start), .in(in), .done(done), .y(y)); always #5 clk = ~clk;\n"
        "initial begin @(negedge clk) start = 1; @(posedge done); if (y[0] != 1) $fatal(1); #20 $finish; end\nendmodule\n")
    assert rows["y"] == ["PARTLY CHECKED", "can't tell", "failed", "passed", NOT_SURE], text


def test_an_unknown_bit_only_in_the_broken_copy(check):
    """answer_x.v. The bench answers to y, and a wrong y gives an unknown answer. By hand (~) the tests pass.

    So "failed" would be wrong. The bench asks only if y[0] has a value, and that is lost only because of how we flip.
    """
    code, rows, text = check(
        "module d(input low, input high, output [1:0] y); assign y = {high, low}; endmodule\n",
        "module tb; wire [1:0] y; reg low = 0, on = 0, empty; wire high = on && y[0] !== 1'b0 ? empty : 1'b0;\n"
        "d one(.low(low), .high(high), .y(y));\n"
        "initial begin #5 on = 1; #5 if (y[0] === 1'bx) $fatal(1); #10 $finish; end\nendmodule\n")
    assert rows["y"] == ["CAN'T TELL", "can't tell", "no change", "passed", NOT_SURE], text
    assert text.count(AGAIN) == 2, text  # why, and then the run


def test_the_bench_asks_only_for_a_value(check):
    """half.v. The high bits lose their value later. By hand (~) the tests pass, so "failed" would be wrong."""
    code, rows, text = check(
        "module d(input [1:0] low, input known, output [3:0] y);\n"
        "wire [1:0] high = known ? 2'b01 : 2'bxx; assign y = {high, low};\nendmodule\n",
        "module tb; reg [1:0] low = 1; reg known = 1; wire [3:0] y; d one(.low(low), .known(known), .y(y));\n"
        "initial begin #10 if (^y[1:0] === 1'bx) $fatal(1); known = 0; low = 2;\n"
        "#10 if (^y[1:0] === 1'bx) $fatal(1); $finish; end\nendmodule\n")
    assert rows["y"] == ["CAN'T TELL", "can't tell", "passed", "passed", NOT_SURE] and code == 1, text  # 1: a break was missed


NEVER_DRIVEN = "module d(input [6:0] v, output [7:0] s); assign s[6:0] = v; endmodule\n"
VALUES = "module tb; reg [6:0] v = 0; wire [7:0] s; d one(.v(v), .s(s));\n" \
    "initial begin #10 v = 7'h2A; #1 {look} #10 v = 7'h55; #1 {look} #10 $finish; end\nendmodule\n"


def test_a_bit_that_nobody_drives_and_a_bench_that_looks(check):
    """The tests notice it, and an unknown bit must not hide that."""
    code, rows, text = check(NEVER_DRIVEN, VALUES.replace("{look}", "if (s[6:0] !== v) $fatal(1);"))
    assert rows == {"s": CHECKED} and code == 0 and AGAIN not in text, text


def test_a_bit_that_nobody_drives_and_nobody_looks(check):
    """The price of the careful way: this output is not checked, but bugcheck does not say it for "flipped"."""
    code, rows, text = check(NEVER_DRIVEN, VALUES.replace("{look}", ""))
    assert rows == {"s": ["CAN'T TELL", "can't tell", "passed", "passed", NOT_SURE]} and code == 1, text  # 1: a break was missed


def test_an_unknown_value_that_stays_inside_the_design(check):
    """One bit is made from another bit of the same output. If the design reads the flipped output, all bits can stay unknown
    for ever, and that must not look like a miss or like "noticed"."""
    code, rows, text = check(
        "module d(input a, input b, output [1:0] y); assign y[0] = a; assign y[1] = y[0] ^ b; endmodule\n",
        "module tb; reg a = 0, b = 0; wire [1:0] y; d one(.a(a), .b(b), .y(y));\n"
        "initial begin repeat (4) begin #5 a = ~a; #5 b = ~b; end $finish; end\nendmodule\n")
    assert rows["y"][:4] == ["CAN'T TELL", "can't tell", "passed", "passed"], text


def test_the_parts_of_a_wire_arrive_one_after_another_at_the_start(check):
    """In the first moment a part can still be missing. That is no unknown bit, so a real miss stays a miss."""
    code, rows, text = check(
        "module d(input a, input b, input c, output [1:0] y); assign y = {a, b ^ c}; endmodule\n",
        "module tb; reg a = 0, b = 0, c = 1; wire [1:0] y; d one(.a(a), .b(b), .c(c), .y(y));\n"
        "initial begin #5 $finish; end\nendmodule\n")
    assert rows == {"y": ["NOT CHECKED", "passed", "passed", "passed"]} and code == 1, text


def test_all_bits_unknown_at_the_start(check):
    """Before the reset a register has no value at all. That is not "some bits", so a real miss stays a miss."""
    code, rows, text = check(
        "module d(input clk, input reset, output reg [3:0] q); always @(posedge clk) q <= reset ? 4'd5 : q + 4'd3; endmodule\n",
        "module tb; reg clk = 0, reset = 1; wire [3:0] q; d one(.clk(clk), .reset(reset), .q(q));\n"
        "always #5 clk = ~clk; initial begin #22 reset = 0; #100 $finish; end\nendmodule\n")
    assert rows == {"q": ["NOT CHECKED", "passed", "passed", "passed"]} and code == 1, text
