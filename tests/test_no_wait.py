"""A test bench can look at an output without any wait, or in the moment in which another output changes.

In Icarus a value can then come a tiny step too late. bugcheck's copies must change in the same moment as the design, right or
wrong. What the tests do with a mistake written by hand was measured, too. With real Icarus.
"""

import subprocess

import pytest

from bugcheck import cli
from test_command import CHECKED, NOT_CHECKED, RUN, bugcheck, make_project, private_temp  # noqa: F401

SUM = "module d(input [3:0] a, input [3:0] b, output {} [7:0] y); assign y = a + b; endmodule\n"
SUM_BENCH = "module tb; reg [3:0] a = 0, b = 0; wire [7:0] y; integer i, j; d one(.a(a), .b(b), .y(y));\n{}\nendmodule\n"
SAME = "if (y !== a + b) $fatal(1);"


@pytest.fixture
def check(tmp_path, capsys):
    def check(design, bench):
        project = make_project(tmp_path, "", "`timescale 1ns/1ns\n" + design)
        (project / "tb.v").write_text("`timescale 1ns/1ns\n" + bench)
        return bugcheck(capsys, project)
    return check


@pytest.mark.parametrize("kind", ["wire", "logic"])
@pytest.mark.parametrize("body", [
    "initial begin #1 a = 3; b = 4; if (y !== 7) $fatal(1); $finish; end",
    f"initial begin #1 for (i = 0; i < 16; i = i + 1) for (j = 0; j < 16; j = j + 1) begin a = i; b = j; {SAME} end $finish; end",
    f"always @(a or b) {SAME} initial begin repeat (9) begin #5 a = a + 3; #5 b = b + 5; end $finish; end"],
    ids=["once", "all 256 pairs", "always @(a or b)"])
def test_the_bench_looks_at_once(check, kind, body):
    """The unchanged design passes, so the harmless copy must pass too, or the whole file has no answer."""
    code, rows, text = check(SUM.format(kind), SUM_BENCH.format(body))
    assert rows == {"y": CHECKED} and code == 0, text


@pytest.mark.parametrize("kind", ["wire", "logic"])
def test_the_bench_waits_in_a_loop_without_time(check, monkeypatch, kind):
    """The harmless copy must end like the design. A broken one never ends, and the real time stops it."""
    monkeypatch.setattr(cli, "SPARE_SECONDS", 1)
    code, rows, text = check(SUM.format(kind), SUM_BENCH.format("initial begin #1 a = 3; b = 4; while (y != 7) ; $finish; end"))
    assert rows["y"][:4] == ["CAN'T TELL", *["can't tell"] * 3] and code == 2, text


@pytest.mark.parametrize("kind", ["wire", "logic"])
def test_an_output_with_one_bit(check, kind):
    """This fails if somebody makes verilog.AT_ONCE simpler: -1 has 32 bits, and to cut the result is a step of its own."""
    code, rows, text = check(f"module d(input a, output {kind} y); assign y = a; endmodule\n",
                             "module tb; reg a = 0; wire y; d one(.a(a), .y(y));\n"
                             "initial begin #5 a = 1; if (y !== 1) $fatal(1); #5 $finish; end\nendmodule\n")
    assert rows == {"y": ["PARTLY CHECKED", "failed", "failed", "passed"]}, text


@pytest.mark.parametrize("kind", ["wire", "logic"])
def test_the_opposite_of_the_old_value_looks_right(check, kind):
    """By hand it depends on how the mistake is written: "8'hFF - a" fails, "~a" passes. So the tests can notice it."""
    code, rows, text = check(f"module d(input [7:0] a, output {kind} [7:0] y); assign y = a; endmodule\n",
                             "module tb; reg [7:0] a = 100; wire [7:0] y; d one(.a(a), .y(y));\n"
                             "initial begin #5 a = 20; if (y < 10 || y > 200) $fatal(1); #5 $finish; end\nendmodule\n")
    assert rows == {"y": CHECKED}, text


@pytest.mark.parametrize("kind", ["wire", "logic"])
def test_two_grants_never_both_and_never_none(check, kind):
    """No wrong accusation for g0, and no wrong "failed" for g1: by hand nothing notices g1."""
    code, rows, text = check(
        f"module d(input a, input b, output {kind} g0, output {kind} g1); assign g0 = a; assign g1 = b; endmodule\n",
        "module tb; reg a, b; wire g0, g1; d one(.a(a), .b(b), .g0(g0), .g1(g1));\ninitial begin a = 0; b = 0;\n"
        "#10 b = 1; if (g0 && g1) $fatal(1);\n#10 a = 1; b = 0; if (!g0 && !g1) $fatal(1);\n#10 $finish; end\nendmodule\n")
    assert rows == {"g0": CHECKED, "g1": NOT_CHECKED}, text


@pytest.mark.parametrize("look", ["level < 10 || level > 200", "level !== 20"], ids=["a range", "the exact value"])
@pytest.mark.parametrize("done, level", [("wire", "reg"), ("logic", "reg"), ("wire", "logic")])
def test_a_wire_and_a_register_in_one_module(check, done, level, look):
    """done is made with an "assign" and level is a register. The bench looks at level when done rises."""
    code, rows, text = check(
        f"module d(input clk, input start, input [7:0] in, output {done} done, output {level} [7:0] level);\n"
        "reg done_r = 0; assign done = done_r; initial level = 100;\n"
        "always @(posedge clk) if (start) begin done_r <= 1; level <= in; end\nendmodule\n",
        "module tb; reg clk = 0, start = 0; reg [7:0] in = 20; wire done; wire [7:0] level;\n"
        "d one(.clk(clk), .start(start), .in(in), .done(done), .level(level)); always #5 clk = ~clk;\n"
        f"initial begin @(negedge clk) start = 1; @(posedge done); if ({look}) $fatal(1); #20 $finish; end\nendmodule\n")
    assert rows["level"] == CHECKED, text


def test_one_word_reg_for_two_outputs(check):
    code, rows, text = check(
        "module d(input clk, output reg q, r); initial begin q = 0; r = 0; end\n"
        "always @(posedge clk) begin q <= ~q; r <= ~r; end\nendmodule\n",
        "module tb; reg clk = 0, right = 0; wire q, r; d one(.clk(clk), .q(q), .r(r));\n"
        "initial begin repeat (6) begin #5 clk = 1; right = ~right; #5 clk = 0; if (q !== right) $fatal(1); end $finish; end\nendmodule\n")
    assert rows == {"q": CHECKED, "r": NOT_CHECKED}, text


def test_the_bench_writes_to_the_output_itself(check):
    """The port is a net in our copies, so this cannot work there. The message must say it."""
    code, rows, text = check("module d(input clk, output reg y); always @(posedge clk) y <= 1; endmodule\n",
                             "module tb; reg clk = 0; wire y; d one(.clk(clk), .y(y));\n"
                             "initial begin one.y = 0; #5 clk = 1; #5 if (y !== 1) $fatal(1); $finish; end\nendmodule\n")
    assert code == 2 and not rows and "your test bench writes to an output of this module itself" in text, text


LEVEL = "always @(posedge clk) if (start) level <= in; endmodule\n"


@pytest.mark.parametrize("declared", ["output reg [7:0] level = 100);", "output logic [7:0] level = 100);",
                                      "output [7:0] level); reg [7:0] level = 100;"], ids=["reg", "logic", "declared twice"])
@pytest.mark.parametrize("body, did", [
    ("always @(level) changes = changes + 1; initial begin #7 start = 1; #40 if (changes !== 1) $fatal(1); $finish; end", "failed"),
    ("always @(level) if (level !== 20) $fatal(1); initial begin #7 start = 1; #40 $finish; end", "passed")],
    ids=["counts the changes", "checks at each change"])
def test_a_start_value_and_a_bench_that_waits_for_each_change(check, declared, body, did):
    """A stuck output never changes, also not at the very start. By hand (every value is 0, or all bits 1)
    the first bench fails and the second one passes. "flipped" is not here: see the known limit below."""
    if declared.startswith("output [7:0] level);"):
        design = f"module d(clk, start, in, level); input clk, start; input [7:0] in; output [7:0] level; {declared.split('; ', 1)[1]}\n"
    else:
        design = f"module d(input clk, input start, input [7:0] in, {declared}\n"
    code, rows, text = check(design + LEVEL, "module tb; reg clk = 0, start = 0; reg [7:0] in = 20; wire [7:0] level;\n"
                             "integer changes = 0; d one(.clk(clk), .start(start), .in(in), .level(level));\n"
                             f"always #5 clk = ~clk;\n{body}\nendmodule\n")
    assert rows["level"][2:4] == [did, did], text


@pytest.mark.parametrize("kind", ["reg", "logic"])
def test_a_led_with_a_start_value_and_a_normal_bench(check, kind):
    """Small designs are often written like this."""
    code, rows, text = check(
        f"module d(input clk, output {kind} led = 0, output {kind} other = 0);\n"
        "always @(posedge clk) begin led <= ~led; other <= ~other; end\nendmodule\n",
        "module tb; reg clk = 0, right = 0; wire led, other; d one(.clk(clk), .led(led), .other(other));\nalways #5 clk = ~clk;\n"
        "initial begin repeat (8) begin @(negedge clk) right = ~right; if (led !== right) $fatal(1); end $finish; end\nendmodule\n")
    assert rows == {"led": CHECKED, "other": NOT_CHECKED}, text


def test_a_known_limit_a_bench_that_counts_every_change(check, tmp_path):
    """Not good, but known (docs/details.md): with a start value the flipped copy has one more change at the very start.

    So bugcheck says "failed", and the same mistake written by hand is not noticed. If this test fails because the answer is
    now "passed" or "can't tell", the limit is gone. Then change the docs.
    """
    design = "module d(input clk, output reg level = {}); always @(posedge clk) level <= ~level; endmodule\n"
    bench = ("module tb; reg clk = 0; wire level; integer changes = 0; d one(.clk(clk), .level(level));\n"
             "always @(level) changes = changes + 1;\n"
             "initial begin repeat (6) begin #5 clk = 1; #5 clk = 0; end if (changes !== 6) $fatal(1); $finish; end\nendmodule\n")
    code, rows, text = check(design.format(0), bench)
    assert rows["level"][1] == "failed", text
    by_hand = tmp_path / "by_hand.v"
    by_hand.write_text("`timescale 1ns/1ns\n" + design.format(1) + bench)
    subprocess.run(["iverilog", "-g2012", "-o", tmp_path / "by_hand", by_hand], check=True)
    assert subprocess.run(["vvp", "-n", tmp_path / "by_hand"]).returncode == 0
