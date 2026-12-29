"""Three rules that keep bugcheck from saying too much.

1. A missed break runs once more, alone. 2. If only the real time ran out, there is no answer. 3. A simulation with nothing
left to do is not "got stuck".
"""

import pytest

from bugcheck import cli, verilog
from test_command import CHECKED, COUNTER, NOT_CHECKED, RUN, bugcheck, make_project, private_temp, verilator  # noqa: F401
from test_notes import ALL, row, run  # noqa: F401


# 1. A missed break runs once more, alone. A small script plays the simulator.

def test_a_miss_that_does_not_come_again_is_no_answer(run, tmp_path):  # noqa: F811
    code, out, errors = run(notes=ALL, diary=str(tmp_path / "diary"), second="top is wrong")
    assert code == 2 and row(out) == (
        "top CAN'T TELL can't tell can't tell can't tell flipped: missed once, but in a second run alone and with the flip written in another "
        "way: failed; stuck at 0 and stuck at 1: missed once, but in a second run alone: failed"), errors
    assert "passed" not in row(out)


def test_misses_run_once_more_after_all_others_and_alone(run, tmp_path):  # noqa: F811
    diary = tmp_path / "diary"
    code, out, errors = run(notes=ALL, diary=str(diary))
    assert code == 1 and row(out) == "top NOT CHECKED passed passed passed", errors
    lines = diary.read_text().splitlines()
    assert len(lines) == 12
    first, again = lines[:6], lines[6:]
    assert sorted(first) == sorted(again)  # so each break was ready once before the first one began again
    assert all(begin.replace("begin", "end") == end for begin, end in zip(again[::2], again[1::2]))


def test_a_noticed_break_does_not_run_again(run, tmp_path):  # noqa: F811
    diary = tmp_path / "diary"
    code, out, errors = run(notes=ALL, diary=str(diary), fails="top is wrong")
    assert code == 0 and row(out) == "top CHECKED failed failed failed", errors
    assert len(diary.read_text().splitlines()) == 6


# 2. If only the real time ran out, there is no answer

def test_a_slow_computer_is_not_a_stuck_test(run, monkeypatch):  # noqa: F811
    monkeypatch.setattr(cli, "SPARE_SECONDS", 1)
    code, out, errors = run(notes=ALL, hangs="before our limit")
    assert code == 2 and row(out).startswith("top CAN'T TELL can't tell can't tell can't tell the time ran out"), errors


def test_a_stuck_simulation_stays_stuck_if_the_command_then_hangs(run, monkeypatch):  # noqa: F811
    monkeypatch.setattr(cli, "SPARE_SECONDS", 1)
    code, out, errors = run(notes=ALL, hangs="after our limit")
    assert code == 2 and row(out) == "top CHECKED? did not end did not end did not end", errors


def test_verilator_never_says_got_stuck(tmp_path, capsys, monkeypatch, verilator):  # noqa: F811
    """bugcheck knows no simulated time there."""
    monkeypatch.setattr(cli, "SPARE_SECONDS", 1)
    project = make_project(tmp_path, "", "module d(input clk, output reg top = 1);\nalways @(posedge clk) top <= 1;\nendmodule\n")
    (project / "tb.v").write_text("`timescale 1ns/1ps\nmodule bench; reg clk = 0; wire top; d dut(.clk(clk), .top(top));\n"
                                  "always #5 clk = ~clk;\ninitial begin repeat (9) @(negedge clk); wait (top); $finish; end\n"
                                  "endmodule\n")
    test = "verilator --binary -O0 -Wno-fatal --top-module bench rtl/d.v tb.v && obj_dir/Vbench"
    code, rows, text = bugcheck(capsys, project, test)
    assert rows["top"][:4] == ["CAN'T TELL", "can't tell", "can't tell", "no change"], text
    assert rows["top"][4].startswith("the time ran out") and code == 2 and "did not end" not in text


def test_a_slow_computer_makes_no_file_unused(run, monkeypatch):  # noqa: F811
    monkeypatch.setattr(cli, "SPARE_SECONDS", 1)
    code, out, errors = run(notes=ALL, unused="yes")
    assert code == 1 and "NOT USED BY THIS TEST" in out, errors
    code, out, errors = run(notes=ALL, unused="slowly")
    assert code == 2 and not out and "the same error in every design file, and the time ran out" in errors


def test_a_slow_computer_makes_no_file_used(run, monkeypatch):  # noqa: F811
    monkeypatch.setattr(cli, "SPARE_SECONDS", 1)
    code, out, errors = run("--used-only", notes=ALL)
    assert code == 0 and "USED BY THIS TEST" in out, errors
    code, out, errors = run("--used-only", notes=ALL, slow_error=True)
    assert code == 2 and not out and "the time ran out with a deliberate error in d.v" in errors


def test_a_command_that_may_never_fail(run, monkeypatch):  # noqa: F811
    """The run with the deliberate error is also the proof that the command can report a failure."""
    monkeypatch.setattr(cli, "SPARE_SECONDS", 1)
    code, out, errors = run(notes=ALL, slow_error=True)
    assert code == 2 and not out and "does not know if this test command can report a failure" in errors
    assert 'later no break got the answer "failed"' in errors
    assert "so they use this file" not in errors
    # "Did not end" is no proof, because bugcheck itself ended that run. "~top" is in the flipped output only
    code, out, errors = run(notes=ALL, slow_error=True, hangs="after our limit", only="~top")
    assert code == 2 and not out and "flipped: did not end" in errors


def test_out_of_time_is_not_called_a_failure(run, monkeypatch):  # noqa: F811
    monkeypatch.setattr(cli, "SPARE_SECONDS", 1)
    code, out, errors = run(notes=ALL, slow_error=True, unseen=True)
    assert code == 2 and not out and "the tests run out of time with a deliberate error in d.v. But bugcheck never saw" in errors
    code, out, errors = run(notes=ALL, unseen=True)
    assert code == 2 and not out and "the tests fail with a deliberate error in d.v, so something reads it. But bugcheck" in errors


def test_one_failure_shows_that_the_command_can_fail(run, monkeypatch):  # noqa: F811
    """The opposite."""
    monkeypatch.setattr(cli, "SPARE_SECONDS", 1)
    code, out, errors = run(notes=ALL, slow_error=True, fails="top is wrong", only="~top")
    assert code == 1 and row(out) == "top PARTLY CHECKED failed passed passed", errors
    code, out, errors = run(notes=ALL, slow_error=True, hangs="after our limit")  # nothing is missed, so nobody is blamed
    assert code == 2 and row(out) == "top CHECKED? did not end did not end did not end", errors


def test_a_design_without_a_time_unit(tmp_path, capsys, monkeypatch):
    """Icarus then counts the time of the design in seconds, and our clock never gets a tick."""
    monkeypatch.setattr(cli, "SPARE_SECONDS", 1)
    project = make_project(tmp_path, "if (top !== i[3]) forever @(negedge clk);", COUNTER.replace("`timescale 1ns/1ps\n", ""))
    code, rows, text = bugcheck(capsys, project)
    assert rows["top"][:4] == ["CAN'T TELL", *["can't tell"] * 3] and rows["top"][4].startswith("the time ran out"), text


# 3. A simulation with nothing left to do is not "got stuck". With real Icarus

NOT_NORMAL = "the tests ended without an error, but not in their normal way: nothing was left to do, or they took more than three times as long"
WAITS = """module bench; reg a = 0; wire top; d dut(.a(a), .top(top));
initial begin #5 a = 1; #1 wait (top); #5 $display("all done"); $finish; end
endmodule
"""


def waits(tmp_path):
    """The bench has no clock. If "top" stays 0, it waits, and nothing is left to do."""
    project = make_project(tmp_path, "", "module d(input a, output wire top);\nassign top = a;\nendmodule\n")
    (project / "tb.v").write_text(WAITS)
    return project


def test_a_quiet_end_is_a_miss_if_the_tests_say_so(tmp_path, capsys):
    """Without bugcheck, this test command also ends without an error."""
    code, rows, text = bugcheck(capsys, waits(tmp_path))
    assert rows["top"] == [*NOT_CHECKED, NOT_NORMAL] and code == 1 and "did not end" not in text


def test_a_quiet_end_is_a_failure_if_the_tests_say_so(tmp_path, capsys):
    code, rows, text = bugcheck(capsys, waits(tmp_path), RUN + " | grep 'all done'")
    assert rows["top"] == ["PARTLY CHECKED", "failed", "failed", "passed"] and code == 1, text


def test_waiting_with_a_clock_is_still_stuck(tmp_path, capsys):
    """The opposite: here something is still moving, so our clock has to stop it."""
    code, rows, text = bugcheck(capsys, make_project(tmp_path, "if (top !== i[3]) forever @(negedge clk);"))
    assert rows["top"] == ["CHECKED?", *["did not end"] * 3], text
    assert "\nCHECKED?: 1 of 2 (top)\n" in text, text


def test_a_module_that_makes_the_clock_itself(tmp_path, capsys, monkeypatch):
    """Its broken output stands still. But the right value inside still moves.

    Flipped also inside, the clock really stands still, so there only the real time ends the run.
    """
    monkeypatch.setattr(cli, "SPARE_SECONDS", 1)
    project = make_project(tmp_path, "", "`timescale 1ns/1ps\nmodule d(output top);\nreg clk = 0;\n"
                                         "always #5 clk = ~clk;\nassign top = clk;\nendmodule\n")
    (project / "tb.v").write_text("`timescale 1ns/1ps\nmodule bench; wire top; d dut(.top(top));\n"
                                  "initial begin repeat (10) @(posedge top); $finish; end\nendmodule\n")
    code, rows, text = bugcheck(capsys, project)
    assert rows["top"][:4] == ["CAN'T TELL", "can't tell", "did not end", "did not end"], text


@pytest.mark.parametrize("order", ["quiet first", "quiet last"])
def test_two_copies_and_only_one_has_a_clock(tmp_path, capsys, order):
    project = make_project(tmp_path, "if (top !== i[3]) forever @(negedge clk);")
    bench, quiet = (project / "tb.v").read_text(), "d quiet(.clk(1'b0), .q(), .top());"
    (project / "tb.v").write_text(bench.replace("d dut", f"{quiet} d dut") if order == "quiet first"
                                  else bench.replace("initial begin", f"{quiet} initial begin"))
    code, rows, text = bugcheck(capsys, project)
    assert rows["top"] == ["CHECKED?", *["did not end"] * 3], text


CLOCK_OUTSIDE = """`timescale 1ns/1ps
module bench; reg a = 0, clk = 0; wire top; integer n; d dut(.a(a), .top(top));
always #5 clk = ~clk;
initial begin repeat (4) @(posedge clk); a = 1; #1 for (n = 0; n < {most} && top !== 1; n = n + 1) @(posedge clk); $finish; end
endmodule
"""


@pytest.mark.parametrize("most", ["1000", "2000000000"])
def test_a_module_that_sees_no_clock(tmp_path, capsys, monkeypatch, most):
    """A known limit. If the test then ends by itself, its exit code decides. If not, there is no answer."""
    monkeypatch.setattr(cli, "SPARE_SECONDS", 1)
    project = make_project(tmp_path, "", "`timescale 1ns/1ps\nmodule d(input a, output wire top);\nassign top = a;\nendmodule\n")
    (project / "tb.v").write_text(CLOCK_OUTSIDE.replace("{most}", most))
    code, rows, text = bugcheck(capsys, project)
    if most == "1000":
        assert rows["top"] == [*NOT_CHECKED, NOT_NORMAL] and code == 1, text
    else:
        assert rows["top"][:4] == ["CAN'T TELL", "can't tell", "can't tell", "passed"], text
        assert "went past three times its normal time, but bugcheck did not see this module move" in rows["top"][4] and code == 1


COCOTB = """import cocotb
from cocotb.triggers import RisingEdge, Timer
@cocotb.test()
async def waits(dut):
    dut.a.value = 0
    await Timer(5, units="ns")
    dut.a.value = 1
    await Timer(5, units="ns")
    if not dut.top.value:
        await RisingEdge(dut.top)
"""


def test_cocotb_fails_if_nothing_is_left_to_do(tmp_path, capsys):
    project = make_project(tmp_path, "", "`timescale 1ns/1ps\nmodule d(input a, output wire top);\nassign top = a;\nendmodule\n")
    (project / "test_d.py").write_text(COCOTB)
    (project / "Makefile").write_text("TOPLEVEL_LANG = verilog\nSIM = icarus\nVERILOG_SOURCES = $(CURDIR)/rtl/d.v\nTOPLEVEL = d\n"
                                      "MODULE = test_d\ninclude $(shell cocotb-config --makefiles)/Makefile.sim\n")
    code, rows, text = bugcheck(capsys, project, "make")
    assert rows["top"][:4] == ["PARTLY CHECKED", "failed", "failed", "passed"], text


# Which ports bugcheck waits for. Every simulator must accept them, or no broken copy can be built

def test_unusual_inputs_can_be_built(tmp_path, capsys):
    ports = ["input real r", "input integer i", "input signed [3:0] s", "input tri0 t", "input \\a+b "]
    project = make_project(tmp_path, "if (top !== i[3]) forever @(negedge clk);",
                           COUNTER.replace("input clk", ", ".join(["input clk", *ports])))
    text = (project / "rtl" / "d.v").read_text()
    assert verilog.read_module(text).inputs == ["clk", "r", "i", "s", "t", "\\a+b"]
    code, rows, text = bugcheck(capsys, project, RUN)
    assert rows["top"] == ["CHECKED?", *["did not end"] * 3], text


@pytest.mark.parametrize("head, inputs", [
    ("(input clk, input wire [3:0] a, b, output reg q)", ["clk", "a", "b"]),
    ("(input logic signed [W-1:0] a, input real r, output q)", ["a", "r"]),
    ("(input a, output q, input wire b [3:0], input c)", ["a", "c"]),  # an array
    ("(input my_type t, u, bus.slave s, input `T v, input w, output q)", ["w"]),
    ("(input a,\n`ifdef X\ninput b,\n`endif\ninout p, output q, input \\c+d )", ["a", "\\c+d"]),
    ("(a, b, c, q);\ninput a; input wire [3:0] b, c; output q", ["a", "b", "c"]),
    ("(a, m, q);\ninput a;\n`ifdef X\ninput b;\n`endif\ninput m [3:0]; output q", ["a"]),
    ("(q);\noutput q", [])])
def test_the_simple_inputs(head, inputs):
    assert verilog.read_module(f"module d {head};\nendmodule\n").inputs == inputs
