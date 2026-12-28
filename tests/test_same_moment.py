"""A test can look at an output in the same moment in which another output changes. A broken value must not come too late then.

Before, "flipped" said "passed", and by hand the tests fail. The answers here are the ones that we got by hand. With real
simulators.
"""

import subprocess

import pytest

from bugcheck import verilog
from bugcheck.report_page import ONLY_NO_END
from test_command import CHECKED, ONLY_INSIDE, RUN, bugcheck, make_project, private_temp, verilator  # noqa: F401

DESIGN = """`timescale 1ns/1ns
module d(input wire clk, input wire start, output {kind} done, output {kind} odd);
reg [3:0] c = 0; reg run = 0; reg right_odd = 0; reg [3:0] half = 2;
{signals}
initial begin DONE <= 0; ODD <= 0; end
always @(posedge clk) begin
  DONE <= 0;
  if (start) begin run <= 1; c <= 0; end
  else if (run) begin
    c <= c + 1;
    if (c == 8) begin run <= 0; right_odd <= ~right_odd; half <= half + 1; {order} end
  end
end
endmodule
"""
BENCH = """`timescale 1ns/1ns
module tb; reg clk = 0, start = 0; wire done, odd; integer number; reg right = 0;
d one(.clk(clk), .start(start), .done(done), .odd(odd));
always #5 clk = ~clk;
task go; begin @(negedge clk) start = 1; @(negedge clk) start = 0; end endtask
initial begin {body} $display("ALL GOOD"); $finish; end
endmodule
"""
ODD_LAST, ODD_FIRST = "DONE <= 1; ODD <= {};", "ODD <= {}; DONE <= 1;"
ONCE = "go; @(posedge done); if (odd !== 1) $fatal(1);"
EIGHT = "repeat (8) begin right = ~right; go; @(posedge done); if (odd !== right) $fatal(1); end"
HALF = "for (number = 2; number < 10; number = number + 1) begin go; @(posedge done); if (odd !== number[1]) $fatal(1); end"
LOOKS_AT_1 = ["PARTLY CHECKED", "failed", "failed", "passed"]


def design(order, value, kind="reg"):
    text = DESIGN.replace("{order}", order.format(value)).replace("{kind}", kind)
    if kind != "wire":
        return text.replace("DONE", "done").replace("ODD", "odd").replace("{signals}", "")
    return text.replace("DONE", "done_r").replace("ODD", "odd_r").replace(
        "{signals}", "reg done_r, odd_r; assign done = done_r; assign odd = odd_r;")


@pytest.fixture
def check(tmp_path, capsys):
    def check(text, body, test=RUN, *more):
        project = make_project(tmp_path, "", text)
        (project / "tb.v").write_text(BENCH.replace("{body}", body))
        return bugcheck(capsys, project, test, "rtl/d.v", *more)
    return check


@pytest.mark.parametrize("kind", ["reg", "wire", "logic"])
@pytest.mark.parametrize("order, value, body, row", [
    (ODD_LAST, "1", ONCE, LOOKS_AT_1), (ODD_FIRST, "1", ONCE, LOOKS_AT_1), (ODD_LAST, "1", ONCE.replace("if", "#1 if"), LOOKS_AT_1),
    (ODD_LAST, "~right_odd", EIGHT, CHECKED), (ODD_LAST, "half[1]", HALF, CHECKED)],
    ids=["once", "odd first", "1 ns later", "eight times", "half as often"])
def test_the_bench_looks_when_done_rises(check, kind, order, value, body, row):
    code, rows, text = check(design(order, value, kind), body)
    assert rows["odd"] == row, text
    assert rows["done"] == ["PARTLY CHECKED", "passed", "did not end", "did not end", ONLY_NO_END], text


def test_an_output_that_is_made_from_the_broken_one(tmp_path, capsys):
    """The bench looks only at "top", which the design makes from "odd".

    With "odd" flipped inside the design too, "top" must not come later than in the harmless copy, or the bench sees its old
    wrong value. By hand (a wrong register "odd") the tests fail. So "passed" would be wrong.
    """
    text = design(ODD_LAST, "~right_odd").replace("output reg odd)", "output reg odd, output wire top)").replace(
        "endmodule", "assign top = odd;\nendmodule")
    project = make_project(tmp_path, "", text)
    (project / "tb.v").write_text(BENCH.replace(".odd(odd)", ".odd(odd), .top(top)").replace("wire done, odd;", "wire done, odd, top;")
                                  .replace("{body}", EIGHT.replace("odd !== right", "top !== right")))
    code, rows, text = bugcheck(capsys, project)
    assert rows["top"] == CHECKED and rows["odd"] == ONLY_INSIDE, text


def test_an_output_that_the_design_reads_and_nobody_checks(check):
    """The opposite: here the miss stays a miss."""
    text = design(ODD_LAST, "~right_odd").replace("reg run = 0;", "reg run = 0; reg nobody; always @(posedge clk) nobody <= odd;")
    code, rows, text = check(text, "repeat (8) begin go; @(posedge done); end")
    assert rows["odd"] == ["NOT CHECKED", "passed", "passed", "passed"] and code == 1, text


PRINTS = """`timescale 1ns/1ns
module tb; reg clk = 0, start = 0; wire done, odd; d one(.clk(clk), .start(start), .done(done), .odd(odd));
always #5 clk = ~clk;
always @(done) $display("done %b %b", done, odd);
always @(odd) $display("odd %b %b", done, odd);
always @(posedge clk) $display("clk %b %b", done, odd);
always @(posedge clk) #0 $display("clk, a bit later %b %b", done, odd);
initial begin repeat (4) begin @(negedge clk) start = 1; @(negedge clk) start = 0; repeat (15) @(negedge clk); end $finish; end
endmodule
"""


@pytest.mark.parametrize("kind", ["reg", "wire", "logic"])
@pytest.mark.parametrize("order", [ODD_LAST, ODD_FIRST], ids=["odd last", "odd first"])
def test_each_look_sees_exactly_the_opposite(tmp_path, kind, order):
    """The design, the good copy and the flipped one give the same looks in the same order, and only one
    value differs."""
    text = design(order, "~right_odd", kind)
    module = verilog.read_module(text, "d")
    opposite = str.maketrans("01", "10")

    def looks(text):
        (tmp_path / "all.v").write_text(text + PRINTS)
        subprocess.run(["iverilog", "-g2012", "-o", tmp_path / "all.vvp", tmp_path / "all.v"], check=True)
        printed = subprocess.run(["vvp", "-n", tmp_path / "all.vvp"], check=True, capture_output=True, text=True).stdout
        return [line.rsplit(" ", 2) for line in printed.splitlines() if line[:3] in ("don", "odd", "clk")]
    done, odd = module.outputs
    good = looks(text)
    assert len({tuple(look) for look in good}) > 8
    assert looks(verilog.rewrite(text, module, module.outputs)) == good
    assert looks(verilog.rewrite(text, module, [odd], verilog.AT_ONCE)) == [[what, a, b.translate(opposite)] for what, a, b in good]
    assert looks(verilog.rewrite(text, module, [done], verilog.AT_ONCE)) == [[what, a.translate(opposite), b] for what, a, b in good]


def test_a_bench_that_looks_after_no_time(check):
    """A bench sets an input and looks after #0. The harmless copy must still pass."""
    text = "`timescale 1ns/1ns\nmodule d(input wire clk, input wire start, output wire done, output wire odd);\n" \
        "assign done = start; assign odd = start ^ clk;\nendmodule\n"
    code, rows, text = check(text, "repeat (9) begin #1 start = ~start; #0 if (odd !== (start ^ clk) || done !== start) $fatal(1); end")
    assert rows == {"done": CHECKED, "odd": CHECKED} and code == 0, text


def test_the_outputs_come_from_a_deeper_module(check):
    deep = design(ODD_LAST, "~right_odd").replace("module d(", "module deep(")
    top = "\nmodule d(input clk, input start, output done, odd);\ndeep part(.clk(clk), .start(start), .done(done), .odd(odd));\nendmodule\n"
    code, rows, text = check(deep + top, EIGHT, RUN, "--module", "d")
    assert rows["odd"] == CHECKED, text


COCOTB = """import cocotb
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge, RisingEdge

@cocotb.test()
async def looks(dut):
    dut.start.value = 0
    cocotb.start_soon(Clock(dut.clk, 10, "ns").start())
    await FallingEdge(dut.clk)
    dut.start.value = 1
    await FallingEdge(dut.clk)
    dut.start.value = 0
    await RisingEdge(dut.done)
    assert dut.odd.value == 1
"""


@pytest.mark.parametrize("kind", ["reg", "wire"])
def test_cocotb_looks_when_done_rises(tmp_path, capsys, kind):
    project = make_project(tmp_path, "", design(ODD_FIRST, "1", kind))
    (project / "test_d.py").write_text(COCOTB)
    (project / "Makefile").write_text("TOPLEVEL_LANG = verilog\nSIM = icarus\nVERILOG_SOURCES = $(CURDIR)/rtl/d.v\nTOPLEVEL = d\n"
                                      "MODULE = test_d\ninclude $(shell cocotb-config --makefiles)/Makefile.sim\n")
    code, rows, text = bugcheck(capsys, project, "make")
    assert rows["odd"] == LOOKS_AT_1, text


def test_a_test_that_looks_at_nothing_still_misses_it(check):
    """The opposite: the repair must not make a miss look noticed."""
    code, rows, text = check(design(ODD_LAST, "1"), "go; @(posedge done);")
    assert rows["odd"] == ["NOT CHECKED", "passed", "passed", "passed"] and code == 1, text


@pytest.mark.parametrize("kind", ["reg", "wire", "logic"])
def test_verilator(check, verilator, kind):  # noqa: F811
    code, rows, text = check(design(ODD_LAST, "~right_odd", kind), EIGHT,
                             "verilator --binary -O0 -Wno-fatal --top-module tb rtl/d.v tb.v && obj_dir/Vtb")
    assert rows["odd"] == CHECKED, text
