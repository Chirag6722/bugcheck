"""Runs the whole command on small projects where we know the right answer."""

import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from bugcheck import cli
from bugcheck.report_page import ONLY_NO_END
from bugcheck.runner import Runner

FIFO = Path(__file__).parent / "projects" / "fifo"
RUN = "iverilog -g2012 -o sim_build.vvp rtl/d.v tb.v && vvp -n sim_build.vvp"

COUNTER = """`timescale 1ns/1ps
module d(input clk, output reg [3:0] q = 0, output wire top);
assign top = q[3];
always @(posedge clk) q <= q + 1;
endmodule
"""
BENCH = """`timescale 1ns/1ps
module bench; reg clk = 0; wire [3:0] q; wire top; integer i; d dut(.clk(clk), .q(q), .top(top));
always #5 clk = ~clk;
initial begin
  for (i = 1; i < 40; i = i + 1) begin @(negedge clk); {check} end
  $finish;
end
endmodule
"""
CHECK_Q = 'if (q !== i[3:0]) $fatal(1, "q is wrong");'
CHECK_TOP = 'if (top !== i[3]) $fatal(1, "top is wrong");'

# What the report should say about one output: the result, then what the tests did with each break.
CHECKED = ["CHECKED", "failed", "failed", "failed"]
NOT_CHECKED = ["NOT CHECKED", "passed", "passed", "passed"]
TOO = "the tests pass if only the pin is wrong. If the design uses the wrong value too, "
ONLY_INSIDE = ["PIN NOT CHECKED", *["pin missed"] * 3, f"{TOO}a test fails"]


@pytest.fixture(autouse=True)
def private_temp(tmp_path, monkeypatch):
    """Every run must clean up its copies, whatever happens."""
    temp = tmp_path / "temp"
    temp.mkdir()
    monkeypatch.setattr("tempfile.tempdir", str(temp))
    # The projects' own test commands need the same Python environment as we do.
    monkeypatch.setenv("PATH", f"{Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}")
    yield
    assert list(temp.iterdir()) == []


@pytest.fixture
def verilator(monkeypatch):
    """Verilator, installed or only unpacked into the folder .tools."""
    unpacked = Path(__file__).parent.parent / ".tools" / "ubuntu" / "usr"
    if shutil.which("verilator"):
        return
    if not (unpacked / "bin" / "verilator").exists():
        pytest.skip("needs Verilator")
    monkeypatch.setenv("PATH", f"{unpacked / 'bin'}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("VERILATOR_ROOT", str(unpacked / "share" / "verilator"))
    monkeypatch.setenv("VERILATOR_BIN", "../../bin/verilator_bin")


def make_project(tmp_path, check, design=COUNTER):
    project = tmp_path / "project"
    (project / "rtl").mkdir(parents=True)
    (project / "rtl" / "d.v").write_text(design)
    (project / "tb.v").write_text(BENCH.replace("{check}", check))
    return project


def bugcheck(capsys, project, test=RUN, file="rtl/d.v", *more):
    before = snapshot(project)
    code = cli.main(["--project", str(project), "--file", file, "--test", test, *more])
    assert snapshot(project) == before, "the original project was changed"
    printed = capsys.readouterr()
    table = [re.split(r"\s{2,}", line.strip()) for line in printed.out.splitlines() if line.startswith("  ")]
    assert not table or table[0] == ["output", "result", "flipped", "stuck at 0", "stuck at 1"]
    return code, {row[0]: row[1:] for row in table[1:]}, printed.out + printed.err


def snapshot(project):
    return {path.relative_to(project): path.read_bytes() for path in project.rglob("*") if path.is_file()}


# Real cocotb projects: one design, once with good tests and once with weak tests.

def test_no_false_alarm_when_the_tests_are_good(capsys):
    code, rows, text = bugcheck(capsys, FIFO, "pytest -p no:cacheprovider tb/good", "rtl/fifo.v")
    assert rows == dict.fromkeys(["dout", "full", "empty", "nearly_full", "count"], CHECKED) and code == 0
    assert "\nCHECKED: 5 of 5 (dout, full, empty, nearly_full, count)" in text and "did not end" not in text


def test_failure_that_only_the_results_file_shows(tmp_path):
    # cocotb's own Makefile ends without an error even when a test failed.
    runner = Runner(FIFO, "rtl/fifo.v", "make -C tb/good && touch no-error", 1, tmp_path)
    broken = (FIFO / "rtl" / "fifo.v").read_text().replace("empty = count == 0", "empty = count != 0")
    with ThreadPoolExecutor(2) as pool:
        good, bad = pool.map(lambda job: runner.run(*job), [("good", None), ("bad", broken)])
    assert (tmp_path / "bad" / "project" / "no-error").exists()
    assert good.passed and not bad.passed


@pytest.mark.parametrize("name", ["results.xml", "d-results.xml", "results_d.xml"])
def test_results_file_can_have_another_name(tmp_path, name):
    runner = Runner(make_project(tmp_path, ""), "rtl/d.v", f"echo '<failure />' > {name}", 1, tmp_path / "work")
    assert not runner.run("bad").passed


def test_finds_the_outputs_that_weak_tests_ignore(capsys):
    # The weak tests ignore three outputs. But the FIFO needs "full" and "empty" itself, so with a real bug
    # in one of these, it would lose data. The tests do notice that.
    code, rows, text = bugcheck(capsys, FIFO, "pytest -p no:cacheprovider tb/weak", "rtl/fifo.v")
    assert rows == {"dout": CHECKED, "full": ONLY_INSIDE, "empty": ONLY_INSIDE, "nearly_full": NOT_CHECKED,
                    "count": CHECKED} and code == 1
    assert "\nNOT CHECKED: 1 of 5 (nearly_full)" in text and "\nPIN NOT CHECKED: 2 of 5 (full, empty)" in text


# Small projects with a plain Verilog test, for everything that could give a wrong answer.

def test_plain_verilog_tests(tmp_path, capsys):
    code, rows, _ = bugcheck(capsys, make_project(tmp_path, CHECK_Q))
    assert rows == {"q": CHECKED, "top": NOT_CHECKED} and code == 1


def test_all_outputs_checked(tmp_path, capsys):
    code, rows, _ = bugcheck(capsys, make_project(tmp_path, CHECK_Q + CHECK_TOP))
    assert rows == {"q": CHECKED, "top": CHECKED} and code == 0


# Checks inside the design. In these projects the test bench never looks at "top".

def project_with_a_part(tmp_path, use, part):
    project = make_project(tmp_path, CHECK_Q, COUNTER.replace("endmodule", f"{use} endmodule"))
    (project / "rtl" / "part.v").write_text(f"`timescale 1ns/1ps\n{part}")
    return project


CHECK_INSIDE = 'always @(negedge clk) if (top !== q[3]) begin $display("*** error: top"); $stop; end'


def test_checker_inside_the_design_counts(tmp_path, capsys):
    # This was a false alarm in a real project: the checker is a part of the design, in another file.
    project = project_with_a_part(tmp_path, "watch w(.clk(clk), .q(q), .top(top));",
                                  f"module watch(input clk, input [3:0] q, input top); {CHECK_INSIDE} endmodule")
    run = f"({RUN.replace('rtl/d.v', 'rtl/d.v rtl/part.v')}) > log && ! grep -F '*** error' log"
    code, rows, text = bugcheck(capsys, project, run)
    assert rows == {"q": CHECKED, "top": CHECKED} and code == 0 and "inside the design" not in text


def test_check_in_the_same_file_counts(tmp_path, capsys):
    design = COUNTER.replace("endmodule", f"{CHECK_INSIDE} endmodule")
    code, rows, _ = bugcheck(capsys, make_project(tmp_path, CHECK_Q, design), f"({RUN}) > log && ! grep -F '*** error' log")
    assert rows == {"q": CHECKED, "top": CHECKED} and code == 0


def test_check_of_the_signal_behind_the_output(tmp_path, capsys):
    design = COUNTER.replace("top = q[3];", "top = top_reg; wire top_reg = q[3];")
    design = design.replace("endmodule", f"{CHECK_INSIDE.replace('top !==', 'top_reg !==')} endmodule")
    code, rows, _ = bugcheck(capsys, make_project(tmp_path, CHECK_Q, design), f"({RUN}) > log && ! grep -F '*** error' log")
    assert rows == {"q": CHECKED, "top": ONLY_INSIDE} and code == 2


def test_no_accusation_if_it_is_not_clear_what_the_design_does(tmp_path, capsys):
    design = COUNTER.replace("endmodule", "wire unused; buf part(unused, top); endmodule")  # it does not know "buf"
    code, rows, _ = bugcheck(capsys, make_project(tmp_path, CHECK_Q, design))
    not_clear = "the tests passed, but it is not clear what the design itself does with this output"
    assert rows == {"q": CHECKED, "top": ["CAN'T TELL", *["can't tell"] * 3, not_clear]} and code == 2


@pytest.mark.parametrize("check, expected", [(CHECK_INSIDE, ONLY_INSIDE), ("", NOT_CHECKED)])
def test_output_that_the_design_uses_itself(tmp_path, capsys, check, expected):
    # The part has an output, so it could be more than a check. bugcheck then tries the break inside the design, too.
    project = project_with_a_part(
        tmp_path, "wire unused; stage s(.clk(clk), .q(q), .top(top), .out(unused));",
        f"module stage(input clk, input [3:0] q, input top, output reg out); always @(posedge clk) out <= top; {check} endmodule")
    run = f"({RUN.replace('rtl/d.v', 'rtl/d.v rtl/part.v')}) > log && ! grep -F '*** error' log"
    code, rows, text = bugcheck(capsys, project, run)
    assert rows == {"q": CHECKED, "top": expected} and code == (2 if check else 1)
    assert "top flipped, also inside the design: " + ("failed" if check else "passed") in text


def test_verilator_with_a_cpp_test_bench(tmp_path, capsys, verilator):
    # The strictest case: every warning is an error, and there is no simulated time.
    project = make_project(tmp_path, "", COUNTER.replace("q + 1", "q + 4'd1"))
    (project / "main.cpp").write_text("""#include "Vd.h"
int main() {
    Vd dut;
    dut.clk = 0; dut.eval();
    for (int i = 1; i < 40; i++) {
        dut.clk = 1; dut.eval(); dut.clk = 0; dut.eval();
        if (dut.q != i % 16) return 1;
    }
}""")
    code, rows, _ = bugcheck(capsys, project, "verilator -Wall -O0 --cc --exe --build rtl/d.v main.cpp && obj_dir/Vd")
    assert rows == {"q": CHECKED, "top": NOT_CHECKED} and code == 1


def test_verilator_with_a_verilog_test_bench(tmp_path, capsys, verilator):
    project = make_project(tmp_path, CHECK_Q)
    run = "verilator --binary -O0 -Wno-fatal --top-module bench rtl/d.v tb.v && obj_dir/Vbench"
    code, rows, _ = bugcheck(capsys, project, run)
    assert rows == {"q": CHECKED, "top": NOT_CHECKED} and code == 1


def test_partly_checked_by_a_test_that_looks_only_once(tmp_path, capsys):
    look = 'if (i == 20 && top !== 0) $fatal(1, "top is wrong");'
    code, rows, text = bugcheck(capsys, make_project(tmp_path, CHECK_Q + look))
    assert rows["top"] == ["PARTLY CHECKED", "failed", "passed", "failed"] and code == 1
    assert "\nPARTLY CHECKED: 1 of 2 (top)" in text and "did not end" not in text


def test_partly_checked_only_by_getting_stuck(tmp_path, capsys):
    # As in a real project: the test waits for the output, but accepts it at the wrong time.
    code, rows, text = bugcheck(capsys, make_project(tmp_path, "if (i == 1) wait (top);"))
    assert rows["top"] == ["PARTLY CHECKED", "passed", "did not end", "passed", ONLY_NO_END] and code == 1
    # The test never looks at q. But the design uses q to make top, so with q stuck at 0 inside, it gets stuck, too.
    assert rows["q"] == ["PIN NOT CHECKED", "passed", "pin missed", "passed", f"with at least one break, {TOO}the simulation does not end"]
    assert "CHECKED?" not in text


def test_break_that_changes_nothing_does_not_count(tmp_path, capsys):
    design = COUNTER.replace("top = q[3]", "top = 1'b0")
    code, rows, text = bugcheck(capsys, make_project(tmp_path, CHECK_Q, design))
    assert rows["top"] == ["NOT CHECKED", "passed", "no change", "passed"] and code == 1
    assert '"no change" means' in text


def test_two_runs_match_and_keep_leaves_the_copies(tmp_path, capsys):
    project = make_project(tmp_path, CHECK_Q)
    first = bugcheck(capsys, project)
    second = bugcheck(capsys, project, RUN, "rtl/d.v", "--jobs", "1", "--keep")
    assert first[:2] == second[:2]
    kept = Path(re.search(r"^Copies and logs are in (.+)$", second[2], re.M)[1])
    assert "top = ~top__bugcheck" in (kept / "1-top-flipped" / "project" / "rtl" / "d.v").read_text()
    at_the_start = Path(re.search(r"^The copy of the project from the start is in (.+)$", second[2], re.M)[1])
    [design] = at_the_start.glob("start*/project/rtl/d.v")
    assert design.read_text() == (project / "rtl" / "d.v").read_text()
    shutil.rmtree(kept)
    shutil.rmtree(at_the_start)


def test_error_that_is_only_printed_is_not_a_false_alarm(tmp_path, capsys):
    # Many plain Verilog tests print an error and then end normally.
    project = make_project(tmp_path, CHECK_Q + CHECK_TOP.replace("$fatal(1, ", "$display("))
    code, rows, text = bugcheck(capsys, project)
    assert rows["top"] == ["CAN'T TELL", *["can't tell"] * 3, "the tests printed an error but did not fail"]
    assert "top flipped: the tests printed: top is wrong" in text and code == 2


@pytest.mark.parametrize("line", ["TIMEOUT", "Timeout after 500 clocks", "time-out", "the read timed out"])
def test_giving_up_looks_like_an_error(line):
    assert cli.error_lines(f"start\n{line}\nend") == {line}


def test_test_that_gives_up_without_an_error_is_not_a_false_alarm(capsys):
    # If "done" stays 0, this test prints TIMEOUT and ends normally. With every other wrong value it fails.
    project = Path(__file__).parent / "projects" / "gives_up"
    code, rows, text = bugcheck(capsys, project, RUN.replace("d.v", "slow.v"), "rtl/slow.v")
    assert rows == {"done": ["CAN'T TELL", "failed", "can't tell", "failed", "the tests printed an error but did not fail"]}
    assert "done stuck at 0: the tests printed: TIMEOUT" in text and code == 2


def test_failure_that_the_command_hides_gets_a_hint(tmp_path, capsys):
    hide = RUN.replace("vvp -n sim_build.vvp", "(vvp -n sim_build.vvp > /dev/null 2>&1 || true)")
    code, _, text = bugcheck(capsys, make_project(tmp_path, CHECK_Q + CHECK_TOP), hide)
    assert code == 1 and "make sure that the test command ends with an error" in text


def test_good_design_must_pass_first(tmp_path, capsys):
    code, rows, text = bugcheck(capsys, make_project(tmp_path, CHECK_Q.replace("!==", "===")))
    assert code == 2 and not rows and "tests fail on a copy of the unchanged design" in text and "q is wrong" in text


def test_edit_that_does_not_reach_the_simulator_is_not_an_answer(tmp_path, capsys):
    reject = "! grep -q 'q = ~q' rtl/d.v && "
    code, rows, _ = bugcheck(capsys, make_project(tmp_path, CHECK_Q + CHECK_TOP), reject + RUN)
    assert rows["q"] == ["CAN'T TELL", "can't tell", "failed", "failed", "the simulation did not start"]
    assert rows["top"] == CHECKED and code == 2


def test_tests_that_dislike_renamed_signals_give_no_answer(tmp_path, capsys):
    code, rows, text = bugcheck(capsys, make_project(tmp_path, CHECK_Q), "! grep -q __bugcheck rtl/d.v && " + RUN)
    assert code == 2 and not rows and "without breaking anything" in text


def test_stuck_test_is_stopped_by_simulated_time(tmp_path, capsys):
    # Ending a simulation early is not an error for the simulator, so only our own note can tell.
    began = time.monotonic()
    code, rows, _ = bugcheck(capsys, make_project(tmp_path, "if (i == 1 && top !== 0) forever @(negedge clk);"))
    assert rows["top"] == ["PARTLY CHECKED", "did not end", "passed", "did not end", ONLY_NO_END] and time.monotonic() - began < 10
    assert rows["q"][0] == "PIN NOT CHECKED" and code == 1  # the design uses q to make top, and no test looks at q itself


def test_a_bench_without_finish(tmp_path, capsys):
    """It ends when nothing is left to do. Our own clock and our own limit must not keep it alive."""
    project = make_project(tmp_path, "", "module d(input a, output wire top, output wire same);\n"
                                         "assign top = !a;\nassign same = a;\nendmodule\n")
    (project / "tb.v").write_text("module bench; reg a = 0; wire top, same; d dut(.a(a), .top(top), .same(same));\n"
                                  'initial begin #5 if (top !== 1) $fatal(1, "bad"); a = 1; #5 if (top !== 0) $fatal(1, "bad"); end\n'
                                  "endmodule\n")
    code, rows, text = bugcheck(capsys, project)
    assert rows["top"] == CHECKED and rows["same"] == NOT_CHECKED and code == 1, text


def test_output_without_a_value_is_not_called_wrong(tmp_path, capsys):
    design = COUNTER.replace("top = q[3]", "top = 1'bx")
    code, rows, _ = bugcheck(capsys, make_project(tmp_path, CHECK_Q, design))
    assert rows["top"] == ["CAN'T TELL", *["no change"] * 3, "it never has a value in these tests"] and code == 2


def test_stuck_test_is_stopped_even_if_simulated_time_stands_still(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(cli, "SPARE_SECONDS", 1)
    endless = "if (top !== i[3]) forever #0;"
    code, rows, text = bugcheck(capsys, make_project(tmp_path, CHECK_Q + endless))
    assert rows["top"][:4] == ["CAN'T TELL", *["can't tell"] * 3] and rows["top"][4].startswith("the time ran out") and code == 2


def test_linked_design_file_is_not_changed(tmp_path, capsys):
    project = make_project(tmp_path, CHECK_Q)
    outside = tmp_path / "shared.v"
    (project / "rtl" / "d.v").rename(outside)
    (project / "rtl" / "d.v").symlink_to(outside)
    assert bugcheck(capsys, project)[0] == 1
    assert outside.read_text() == COUNTER


def test_linked_folder_outside_the_project_is_refused(tmp_path, capsys):
    project = make_project(tmp_path, CHECK_Q)
    (project / "rtl").rename(tmp_path / "shared")
    (project / "rtl").symlink_to(tmp_path / "shared")
    code, _, text = bugcheck(capsys, project)
    assert code == 4 and "the link rtl leads to" in text


def test_output_it_cannot_break_is_listed(tmp_path, capsys):
    design = COUNTER.replace("output wire top", "output wire top,\n`ifndef NEVER\noutput wire extra\n`endif\n")
    code, rows, _ = bugcheck(capsys, make_project(tmp_path, CHECK_Q + CHECK_TOP, design))
    assert rows["extra"] == ["CAN'T TELL", "-", "-", "-", "it is inside an `ifdef"] and code == 2


def test_copies_that_write_the_same_file_run_one_at_a_time(tmp_path, capsys):
    # As in a real project, whose memory model always writes to the same files in /tmp. Two copies at once give wrong answers.
    shared = Path(tempfile.gettempdir()) / "shared.vvp"
    run = f"iverilog -g2012 -o {shared} rtl/d.v tb.v && sleep 0.2 && vvp -n {shared}"
    code, rows, text = bugcheck(capsys, make_project(tmp_path, CHECK_Q), run)
    shared.unlink()
    assert rows == {"q": CHECKED, "top": NOT_CHECKED} and code == 1 and "shared.vvp" in text and "one at a time" in text


# Is the file even used? bugcheck asks this first, with a deliberate error in the file.

ASK = pytest.mark.parametrize("more", [[], ["--used-only"]], ids=["with breaks", "used only"])


def put_in_git(project, *files):
    for command in (["init", "-q"], ["add", *files]):
        subprocess.run(["git", *command], cwd=project, check=True)


def project_with_unused_file(tmp_path):
    project = make_project(tmp_path, CHECK_Q + CHECK_TOP)
    (project / "rtl" / "unused.v").write_text(COUNTER.replace("module d(", "module unused("))
    put_in_git(project, ".")
    return project


@ASK
def test_file_that_the_tests_do_not_use(tmp_path, capsys, more):
    code, rows, text = bugcheck(capsys, project_with_unused_file(tmp_path), RUN, "rtl/unused.v", *more)
    assert text.startswith("NOT USED BY THIS TEST: rtl/unused.v\n") and code == 1 and not rows


@ASK
@pytest.mark.parametrize("switch", ["USE_LITE", "LITE_USE"])
def test_wrong_switch_name_in_the_build(tmp_path, capsys, switch, more):
    # As in a real project: the build sets one name, but the Verilog checks another. So the tests never use the small design.
    project = make_project(tmp_path, CHECK_Q + CHECK_TOP)
    (project / "rtl" / "lite.v").write_text(COUNTER.replace("module d(", "module lite("))
    bench = (project / "tb.v").read_text()
    (project / "tb.v").write_text(bench.replace(" d dut(", "\n`ifdef USE_LITE\nlite\n`else\nd\n`endif\ndut("))
    put_in_git(project, ".")
    run = f"iverilog -g2012 -D{switch} -y rtl -o sim_build.vvp tb.v && vvp -n sim_build.vvp"
    code, rows, text = bugcheck(capsys, project, run, "rtl/lite.v", *more)
    if switch == "LITE_USE":
        assert text.startswith("NOT USED BY THIS TEST: rtl/lite.v\n") and code == 1 and not rows
    elif more:
        assert text.startswith("USED BY THIS TEST: rtl/lite.v\n") and "in the simulation" in text and code == 0
    else:
        assert rows == {"q": CHECKED, "top": CHECKED} and code == 0


@pytest.mark.parametrize("program, found", [("old.vvp", True), ("ignored/program", True), ("program", False)])
@pytest.mark.parametrize("in_git", [True, False])
def test_old_build_cannot_hide_the_answer(tmp_path, capsys, in_git, program, found):
    # These tests build only if there is no build yet.
    project = make_project(tmp_path, CHECK_Q)
    build = f"mkdir -p ignored; iverilog -g2012 -o {program} rtl/d.v tb.v"
    subprocess.run(build, shell=True, cwd=project, check=True)
    (project / ".gitignore").write_text("/ignored/\n")
    if in_git:
        put_in_git(project, "rtl", "tb.v", ".gitignore")
    code, rows, text = bugcheck(capsys, project, f"test -e {program} || ({build}); vvp -n {program}")
    if found and (in_git or program == "old.vvp"):
        assert rows == {"q": CHECKED, "top": NOT_CHECKED} and code == 1
    else:
        assert code == 2 and not rows and "old build" in text and "NOT USED" not in text


@ASK
@pytest.mark.parametrize("program", ["old.vvp", "program"])
def test_old_build_of_the_good_design_is_not_trusted(tmp_path, capsys, program, more):
    project = make_project(tmp_path, CHECK_Q)
    subprocess.run(["iverilog", "-g2012", "-o", program, "rtl/d.v", "tb.v"], cwd=project, check=True)
    code, rows, text = bugcheck(capsys, project, f"vvp -n {program}", "rtl/d.v", *more)
    assert code == 2 and not rows and "old build" in text and "USED BY" not in text


@pytest.mark.parametrize("known", ["rtl", "tb.v"])
def test_new_files_that_are_not_in_git_yet(tmp_path, capsys, known):
    project = make_project(tmp_path, CHECK_Q)
    put_in_git(project, known)
    code, rows, text = bugcheck(capsys, project)
    assert rows == {"q": CHECKED, "top": NOT_CHECKED} and code == 1 and "They fail without" not in text


@ASK
def test_new_test_that_is_not_in_git_yet(tmp_path, capsys, more):
    # Only the new test uses the file. So "not used" would be wrong.
    project = project_with_unused_file(tmp_path)
    (project / "tb_new.v").write_text((project / "tb.v").read_text().replace(" d dut(", " unused dut("))
    run = "for test in tb*.v; do iverilog -g2012 -y rtl -o sim_build.vvp $test && vvp -n sim_build.vvp || exit 1; done"
    code, rows, text = bugcheck(capsys, project, run, "rtl/unused.v", *more)
    assert code == 0 and (text.startswith("USED BY THIS TEST") if more else rows == {"q": CHECKED, "top": CHECKED})


@ASK
def test_file_that_git_does_not_know_could_be_an_old_build(tmp_path, capsys, more):
    project = project_with_unused_file(tmp_path)
    (project / "something").write_text("")
    code, rows, text = bugcheck(capsys, project, RUN, "rtl/unused.v", *more)
    assert code == 2 and not rows and "git does not know something," in text and "NOT USED" not in text


@ASK
@pytest.mark.parametrize("file", ["rtl/d.v", "rtl/unused.v"])
def test_command_that_never_fails_is_not_an_answer(tmp_path, capsys, file, more):
    project = project_with_unused_file(tmp_path)
    code, rows, text = bugcheck(capsys, project, f"({RUN}) > /dev/null 2>&1 || true", file, *more)
    assert code == 2 and not rows and "test command" in text and "USED BY" not in text


@ASK
@pytest.mark.parametrize("step, reason", [
    ("iverilog -t null rtl/unused.v &&", "never saw a simulation"),
    ("iverilog -t null rtl/unused.v ||", "must end with an error"),
    ("cp rtl/d.v rtl/unused.v &&", "write rtl/unused.v themselves"),
], ids=["only compiled", "its error is ignored", "written by the tests"])
def test_file_that_is_read_but_not_simulated(tmp_path, capsys, step, reason, more):
    step = step.replace("||", "|| true;")
    code, rows, text = bugcheck(capsys, project_with_unused_file(tmp_path), f"{step} {RUN}", "rtl/unused.v", *more)
    assert code == 2 and not rows and reason in text and "USED BY" not in text


def test_files_without_a_module(tmp_path, capsys):
    project = make_project(tmp_path, CHECK_Q, '`include "step.vh"\n' + COUNTER.replace("q + 1", "q + `STEP"))
    for name in ("step.vh", "unused.vh"):
        (project / "rtl" / name).write_text("`define STEP 1\n")
    put_in_git(project, ".")
    run = RUN.replace("-g2012", "-g2012 -I rtl")
    code, _, text = bugcheck(capsys, project, run, "rtl/step.vh", "--used-only")
    assert text.startswith("USED BY THIS TEST: rtl/step.vh\n") and "no module" in text and code == 0
    code, _, text = bugcheck(capsys, project, run, "rtl/unused.vh", "--used-only")
    assert text.startswith("NOT USED BY THIS TEST: rtl/unused.vh\n") and code == 1


@pytest.mark.parametrize("how", [signal.SIGINT, signal.SIGTERM])
def test_stopping_it_leaves_nothing_behind(tmp_path, how):
    project = make_project(tmp_path, CHECK_Q)
    marker = f"sleep 61.{os.getpid()}"
    command = [sys.executable, "-m", "bugcheck", "--project", project, "--file", "rtl/d.v", "--test", marker]
    process = subprocess.Popen(command, env={**os.environ, "TMPDIR": str(tmp_path / "temp")}, stderr=subprocess.PIPE)
    while subprocess.run(["pgrep", "-f", f"^{marker}"], capture_output=True).returncode:
        time.sleep(0.05)
    process.send_signal(how)
    assert process.wait(timeout=5) == 130
    assert subprocess.run(["pgrep", "-f", f"^{marker}"], capture_output=True).returncode == 1


@pytest.mark.parametrize("file", ["rtl/missing.v", "../outside.v"])
def test_wrong_file_name(tmp_path, capsys, file):
    project = make_project(tmp_path, CHECK_Q)
    (tmp_path / "outside.v").write_text(COUNTER)
    code, rows, text = bugcheck(capsys, project, file=file)
    assert code == 4 and not rows and "bugcheck: " in text


def test_more_copies_of_a_module_than_files_can_be_open(tmp_path, capsys):
    # The tests miss only "stuck at 0". If the note that "top" had a 1 gets lost, that break is not even tried.
    copies = "wire [1099:0] tops; generate genvar g; for (g = 0; g < 1100; g = g + 1) begin : many " \
             "d one(.clk(clk), .q(), .top(tops[g])); end endgenerate\ninteger own;\n"
    project = make_project(tmp_path, CHECK_Q + ' if (top === 1 && !i[3]) $fatal(1, "top is wrong");')
    bench = (project / "tb.v").read_text().replace("always #5", copies + "always #5")
    bench = bench.replace("  for (i", '  #1 own = $fopen("own.txt", "w"); if (own == 0) $fatal(1, "no file");\n  for (i')
    (project / "tb.v").write_text(bench)
    code, rows, text = bugcheck(capsys, project)
    assert rows["top"] == ["PARTLY CHECKED", "failed", "passed", "failed"] and code == 1, text


# The bench opens files until the simulator can open no more, and says nothing. The tests do not look at "top".
FILLS_UP = "integer own;\ninitial begin #200 own = 1; while (own != 0) own = $fopen(\"own.txt\", \"w\"); end\n"


def test_a_lost_note_in_the_good_run_gives_no_answer(tmp_path, capsys):
    project = make_project(tmp_path, CHECK_Q)
    (project / "tb.v").write_text((project / "tb.v").read_text().replace("always #5", FILLS_UP + "always #5"))
    code, rows, text = bugcheck(capsys, project)
    assert code == 2 and not rows and "bugcheck could not write down what it saw" in text


def test_a_lost_note_in_a_broken_run_does_not_look_noticed(tmp_path, capsys):
    # The first copy of d can write that "top" was wrong. The second one starts later, and cannot.
    late = "reg late = 0; initial #300 late = 1; d second(.clk(clk && late), .q(), .top());\n"
    project = make_project(tmp_path, CHECK_Q)
    bench = (project / "tb.v").read_text()
    (project / "tb.v").write_text(bench.replace("always #5", f"{late}`ifdef FULL\n{FILLS_UP}`endif\nalways #5"))
    test = RUN.replace("-g2012", "-g2012 $(grep -q '/wrong\"' rtl/d.v && echo -DFULL)")  # only in the broken copies
    code, rows, text = bugcheck(capsys, project, test)
    assert rows["top"] == ["NOT CHECKED", "passed", "passed", "passed"] and code == 1, text


def test_a_lost_note_that_the_command_hides(tmp_path, capsys):
    # The tests miss only "stuck at 0". Without the note that "top" had a 1, that break would not even be tried.
    project = make_project(tmp_path, 'if (q !== i[3:0] || top === 1 && !i[3]) $display("FAIL");')
    full = FILLS_UP.replace("#200", "#30")  # "top" gets its first 1 at 75
    (project / "tb.v").write_text((project / "tb.v").read_text().replace("always #5", full + "always #5"))
    test = "iverilog -g2012 -o sim.vvp rtl/d.v tb.v && { vvp -n sim.vvp > sim.log; ! grep -q FAIL sim.log; }"
    code, rows, text = bugcheck(capsys, project, test)
    assert code == 2 and not rows and "bugcheck could not write down what it saw" in text, text


def test_a_lost_note_that_the_command_hides_with_verilator(tmp_path, capsys, verilator):
    project = make_project(tmp_path, 'if (q !== i[3:0] || top === 1 && !i[3]) $display("FAIL");')
    full = FILLS_UP.replace("#200", "#30")
    (project / "tb.v").write_text((project / "tb.v").read_text().replace("always #5", full + "always #5"))
    test = "verilator --binary -O0 -Wno-fatal --top-module bench rtl/d.v tb.v && { obj_dir/Vbench > l; ! grep -q FAIL l; }"
    code, rows, text = bugcheck(capsys, project, test)
    assert code == 2 and not rows and "bugcheck could not write down what it saw" in text, text


def test_a_good_run_that_is_killed_keeps_its_answer(tmp_path, capsys):
    # This bench never ends by itself. That is no lost note. Its simulated time stands still, so each run is the same.
    project = make_project(tmp_path, CHECK_Q, COUNTER.replace("q[3]", "1'b0"))
    (project / "tb.v").write_text((project / "tb.v").read_text().replace("$finish;", '$display("done"); $fflush; forever #0;'))
    test = "iverilog -g2012 -o s.vvp rtl/d.v tb.v && { vvp -n s.vvp > l & until grep -q 'done\\|FATAL' l; do sleep 0.05; done; " \
           "kill -9 $!; ! grep FATAL l; }"
    code, rows, text = bugcheck(capsys, project, test)
    assert rows["q"][0] == "CHECKED" and rows["top"][:4] == ["NOT CHECKED", "passed", "no change", "passed"], text


@pytest.mark.parametrize("old", ["-g1995", "-g2001", "-g2005"])
def test_old_verilog_and_a_long_run(tmp_path, capsys, monkeypatch, old):
    found = []

    class Watched(cli.Runner):
        def run(self, name, *words, **more):
            result = super().run(name, *words, **more)
            found.append((name, result))
            return result
    monkeypatch.setattr(cli, "Runner", Watched)
    design = "`timescale 1ns/1ps\nmodule d(clk, q, top);\ninput clk; output [3:0] q; output top;\nreg [3:0] q;\ninitial q = 0;\n" \
             "assign top = q[3];\nalways @(posedge clk) q <= q + 1;\nendmodule\n"
    project = make_project(tmp_path, CHECK_Q, design)
    (project / "tb.v").write_text((project / "tb.v").read_text().replace("$finish", "#1000000 $finish"))
    code, rows, text = bugcheck(capsys, project, RUN.replace("-g2012", old))
    assert rows["top"] == NOT_CHECKED and rows["q"] == CHECKED and code == 1, text
    good = dict(found)["harmless"]
    assert good.clock >= 900000 and len(good.notes) < 200

