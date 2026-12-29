"""A signal that never moves in the tests. CHECKED is right by the rule, but a real mistake in this signal would still pass.

A beginner repaired a test until bugcheck said CHECKED: 5 of 5, and stopped. The FIFO in this test was never full.
"""

import copy
import subprocess
import types

import pytest

from bugcheck import cli, report_page
from test_command import bugcheck, private_temp  # noqa: F401
from test_github import made_up, plain
from test_report_page import GOOD, Page, make

SAME = "no change"
QUIET_0 = ["failed", SAME, "failed"]  # it was always 0, so "stuck at 0" changes nothing
QUIET_1 = ["failed", "failed", SAME]
ONE = ("Never 1 in these tests (for a bus: not one of its bits): full. The tests pass all the same, so they do not check that this "
       "output can ever be 1. If it can be 1, let a test make it happen.")
TWO = ("Never 1 in these tests (for a bus: not one of its bits): full, overflow. The tests pass all the same, so they do not check "
       "that these outputs can ever be 1. If they can be 1, let a test make it happen.")
ZERO = ("Never 0 in these tests (for a bus: not one of its bits): ready. The tests pass all the same, so they do not check that this "
        "output can ever be 0. If it can be 0, let a test make it happen.")
ENDLESS = ["did not end", SAME, "failed"]

CASES = [
    ([("full", "CHECKED", QUIET_0)], [ONE]),
    ([("full", "CHECKED", QUIET_0), ("empty", "CHECKED", ["failed"] * 3), ("overflow", "CHECKED", QUIET_0)], [TWO]),
    ([("full", "CHECKED", QUIET_0), ("ready", "CHECKED", QUIET_1), ("overflow", "CHECKED", QUIET_0)], [TWO, ZERO]),
    ([("full", "CHECKED?", ENDLESS)], [ONE]),  # who counts it as checked must know this too
    ([("full", "CHECKED", ["failed"] * 3)], []),
    # These outputs have something more important to repair first, and the report page says it at each of them
    ([("full", "NOT CHECKED", ["passed", SAME, "passed"])], []),
    ([("full", "PARTLY CHECKED", ["passed", SAME, "failed"])], []),
    ([("full", "PIN NOT CHECKED", ["pin missed", SAME, "pin missed"])], []),
    ([("full", "CAN'T TELL", [SAME] * 3)], []),  # it never has a value, and the reason says so
]
cases = pytest.mark.parametrize("rows, lines", CASES)


FIFO = types.SimpleNamespace(name="fifo", hidden=[])


def results(module, rows):
    data = copy.deepcopy(GOOD)
    data["run"]["rules"] = 4  # the older ones do not know "did not end" and "pin missed"
    data["designs"] = [{"file": f"rtl/{module}.v", "module": module, "test": "make", "outputs": [
        {"name": name, "result": result, "breaks": dict(zip(report_page.BREAKS, did)), "reason": reason}
        for name, result, did, reason in with_reasons(rows)]}]
    return data


def seen(html):
    return " ".join("".join(Page(html).words).split())


def with_reasons(rows):
    return [(name, result, did, "a reason" if result in ("CAN'T TELL", "PIN NOT CHECKED") else "") for name, result, did in rows]


@cases
def test_the_screen(rows, lines):
    text, _ = cli.report("fifo.v", FIFO, with_reasons(rows))
    assert [line for line in text.splitlines() if line.startswith("Never ")] == lines
    if lines:  # below the count of the answers, because there a person stops reading
        assert text.index(f"CHECKED: {len(rows)} of {len(rows)}" if rows[0][1] == "CHECKED" else "CHECKED?: 1 of 1") < text.index("Never ")


@cases
def test_the_exit_code_does_not_change(rows, lines):
    _, code = cli.report("fifo.v", FIFO, with_reasons(rows))
    results = {result for _, result, _ in rows}
    assert code == (0 if results == {"CHECKED"} else 1 if any("passed" in did for _, _, did in rows) else 2)


@cases
def test_the_report_says_it_on_the_first_screen(tmp_path, rows, lines):
    _, html = make(tmp_path, results("fifo", rows))
    first = seen(html[:html.index("<section>")])
    assert seen(html).count("Never ") == first.count("Never ") == len(lines) and all(line in first for line in lines)


@cases
def test_the_text_on_github(tmp_path, rows, lines):
    page, _ = made_up(tmp_path, with_reasons(rows))
    assert [line.replace("`", "") for line in plain(page).splitlines() if line.startswith("Never ")] == lines


def test_the_report_names_the_module_only_if_there_are_several(tmp_path):
    data = results("fifo", [("full", "CHECKED", QUIET_0)])
    data["designs"] += results("other", [("full", "CHECKED", QUIET_0)])["designs"]
    text = seen(make(tmp_path, data)[1])
    assert "In fifo: never 1 in these tests (for a bus: not one of its bits): full." in text and "In other: never 1 in these tests" in text


def test_many_names_do_not_fill_the_page_on_github(tmp_path):
    page, _ = made_up(tmp_path, [(f"full{number}", "CHECKED", QUIET_0, "") for number in range(30)])
    [line] = [line for line in plain(page).splitlines() if line.startswith("Never ")]
    assert "`full9`, and 20 more. The tests pass all the same, so they" in line and "full10" not in line


DESIGN = """module d(input clk, input rst, input push, output full, output reg [2:0] n);
assign full = n == 4;
always @(posedge clk) n <= rst ? 0 : n + (push && !full);
endmodule
"""
BENCH = """`timescale 1ns/1ns
module tb; reg clk = 0, rst = 1, push = 0; wire full; wire [2:0] n; integer i;
d dut(clk, rst, push, full, n);
always #5 clk = ~clk;
initial begin
  @(negedge clk) rst = 0; push = 1;
  for (i = 0; i < {steps}; i = i + 1) begin
    if (n !== (i < 4 ? i : 4)) $fatal(1, "n is wrong");
    if (full !== (i >= 4)) $fatal(1, "full is wrong");
    @(negedge clk);
  end
  $finish;
end
endmodule
"""


@pytest.mark.parametrize("steps, said, wrong", [(3, True, 0), (7, False, 1)])
def test_with_a_real_simulator(tmp_path, capsys, steps, said, wrong):
    """The sentence is true: with this test, a design that is never full passes. A test that fills it notices the mistake."""
    project = tmp_path / "project"
    (project / "rtl").mkdir(parents=True), (project / "tb").mkdir()
    (project / "rtl/d.v").write_text("`timescale 1ns/1ns\n" + DESIGN)
    (project / "tb/tb.v").write_text(BENCH.replace("{steps}", str(steps)))
    command = "iverilog -g2012 -o sim_build.vvp rtl/d.v tb/tb.v && vvp -n sim_build.vvp"
    code, rows, text = bugcheck(capsys, project, command)
    assert code == 0 and rows["full"] == ["CHECKED", "failed", SAME if said else "failed", "failed"], text
    assert (ONE in text) == said
    (project / "rtl/d.v").write_text("`timescale 1ns/1ns\n" + DESIGN.replace("full = n == 4", "full = 0"))
    done = subprocess.run(command, shell=True, cwd=project, capture_output=True)
    assert bool(done.returncode) == bool(wrong)


LATE = """`timescale 1ns/1ns
module d(input clk, input rst, output reg ready);
always @(posedge clk) if (rst) ready <= 1;
endmodule
"""
WAITS = """`timescale 1ns/1ns
module tb; reg clk = 0, rst = 0; wire ready;
d dut(clk, rst, ready);
always #5 clk = ~clk;
initial #{limit} $fatal(1, "ready never came");
initial begin
  @(negedge clk) rst = 1;
  @(posedge ready);
  repeat (5) begin @(negedge clk); if (ready !== 1) $fatal(1, "ready went away"); end
  $finish;
end
endmodule
"""


@pytest.mark.parametrize("limit, result, did, wanted", [(120, "CHECKED", "failed", 0), (1000, "CHECKED?", "did not end", 2)])
def test_it_does_not_promise_what_another_design_would_do(tmp_path, capsys, limit, result, did, wanted):
    """The case: "ready" has no value at first, and then it is always 1. A design in which it is 1 from the beginning fails here.

    A good run ends after 60 ns. With a limit of 1000 ns in the test bench, bugcheck stops the simulation long before it.
    """
    project = tmp_path / "project"
    (project / "rtl").mkdir(parents=True), (project / "tb").mkdir()
    (project / "rtl/d.v").write_text(LATE), (project / "tb/tb.v").write_text(WAITS.replace("{limit}", str(limit)))
    command = "iverilog -g2012 -o sim_build.vvp rtl/d.v tb/tb.v && vvp -n sim_build.vvp"
    code, rows, text = bugcheck(capsys, project, command)
    assert code == wanted and rows["ready"] == [result, did, did, SAME] and ZERO in text and "would still pass" not in text, text
    (project / "rtl/d.v").write_text(LATE.replace("output reg ready", "output ready").replace("always @(posedge clk) if (rst) ready <= 1", "assign ready = 1"))
    assert subprocess.run(command, shell=True, cwd=project, capture_output=True).returncode != 0
