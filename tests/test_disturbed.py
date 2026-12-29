"""bugcheck's recorder can disturb the user's tests. Then bugcheck must not say that these tests fail. Needs Icarus Verilog.

Most test commands here find out for themselves if the recorder is there. So their answers do not depend on luck. Two are
cases that really happened.
"""

import os

import pytest

from bugcheck import cli, plant, record
from test_command import private_temp  # noqa: F401
from test_notes import clock  # noqa: F401

DESIGN = """`timescale 1ns/1ps
module d(input clk, output reg q);
initial q = 0;
always @(posedge clk) q <= ~q;
endmodule
"""
BENCH = """`timescale 1ns/1ps
module tb; reg clk = 0; wire q; reg want = 0;
d one(.clk(clk), .q(q));
initial begin
  $display("ready"); $fflush;
  repeat (50) begin #5 clk = 1; #5 clk = 0; want = ~want; if (q !== want) $fatal; end
  if ($test$plusargs("end")) $finish;
  forever #1 ;
end
final $display("last line");
endmodule
"""
BUILD = "iverilog -g2012 -o sim.vvp rtl/d.v tb.v"
RUN = f"{BUILD} && vvp -n sim.vvp +end"
RECORDED = "command -v vvp | grep -q /programs/"  # true if the tests find bugcheck's own vvp
SEEN = "grep -q 'last line' out"

FAIL_ALONE = "the tests fail on a copy of the unchanged design. A test, the command or the design itself can be wrong. First find out which one."
BLAMES = FAIL_ALONE, "the tests fail even when bugcheck edits the file"


@pytest.fixture
def run(tmp_path, capsys):
    def run(tool, test, *more, bench=BENCH):
        project = tmp_path / "project"
        (project / "rtl").mkdir(parents=True, exist_ok=True)
        (project / "rtl" / "d.v").write_text(DESIGN)
        (project / "tb.v").write_text(bench)
        code = tool.main(["--project", str(project), "--file", "rtl/d.v", "--test", test, *more])
        printed = capsys.readouterr()
        return code, printed.out + printed.err
    return run


def no_blame(text):
    return not any(blame in text for blame in BLAMES)


@pytest.mark.parametrize("tool", [record, plant])
def test_the_recorder_disturbs_the_tests(run, tool):
    code, text = run(tool, f"{RUN} && ! {RECORDED}")
    assert code == 2 and "your tests passed without the recorder, but not while bugcheck recorded" in text and no_blame(text), text


@pytest.mark.parametrize("tool, name", [(record, "second"), (plant, "second"), (plant, "good-at-the-end")])
def test_a_later_good_run_fails(run, tool, name):
    code, text = run(tool, f"{RUN} && ! pwd | grep -q /{name}/")
    assert code == 2 and record.NOT_AGAIN in text and no_blame(text), text


@pytest.mark.parametrize("tool", [cli, record, plant])
def test_tests_that_really_fail_are_named(run, tool):
    code, text = run(tool, RUN, bench=BENCH.replace("q !== want", "q === want"))
    assert code == 2 and "once more, alone, to be sure" in text and FAIL_ALONE in text, text


@pytest.mark.parametrize("tool", [cli, record, plant])
def test_tests_that_fail_only_beside_another_copy(run, tool):
    code, text = run(tool, f"{RUN} && ! pwd | grep -q /good/")
    assert code == 2 and "when they run alone, but they failed when two copies ran" in text and no_blame(text), text


@pytest.mark.parametrize("tool", [cli, record])
def test_one_failure_is_no_blame_with_one_job(run, tool):
    code, text = run(tool, f"{RUN} && ! pwd | grep -q /good/", "--jobs", "1")
    assert code == 2 and "So they sometimes fail by chance" in text and no_blame(text), text


@pytest.mark.parametrize("tool", [record, plant])
def test_the_run_with_the_deliberate_error_has_no_recorder(run, tool):
    """With the recorder, this command hides every error. Alone, it does not, so bugcheck must not say that it does."""
    code, text = run(tool, f"{RUN} || {RECORDED}")
    assert code == 0 and "the tests pass even" not in text, text


def test_a_text_that_is_missing_only_with_the_recorder(run):
    code, text = run(plant, f"{RUN} && {{ {RECORDED} || echo READY; }}", "--must-print", "READY")
    assert code == 2 and "printed 'READY' without the recorder, but not each time while bugcheck recorded" in text, text
    code, text = run(plant, RUN, "--must-print", "READY")
    assert code == 2 and "passed with the good design, but did not print 'READY'" in text, text


@pytest.mark.parametrize("test", [
    f"{BUILD} && printf 'run:\\n\\t@vvp -n sim.vvp > out\\n' > Makefile && {{ timeout 0.4 make -s run; {SEEN}; }}",
    f"{BUILD} && {{ vvp -n sim.vvp > out & until grep -q ready out; do sleep 0.01; done; kill -INT $!; kill -TERM $!; wait; {SEEN}; }}"],
    ids=["timeout stops make", "SIGINT, directly after it SIGTERM"])
def test_cases_that_really_happened(run, test):
    for _ in range(5):
        code, text = run(record, test)
        assert code == 2 and no_blame(text), text


@pytest.mark.parametrize("tool", [record, plant])
def test_the_last_file_of_the_recorder_comes_during_the_clean_up(run, tool, clock, monkeypatch):  # noqa: F811
    """This happened with "timeout" above, but not each time. Here a last file comes each time, in the way in which the recorder writes it."""
    unlink, late = os.unlink, []

    def remove_and_write(path, *args, **options):
        unlink(path, *args, **options)
        if os.fspath(path).endswith(".end") and not late:
            late.append(folder := options["dir_fd"])
            os.close(os.open("999.part", os.O_CREAT | os.O_WRONLY, dir_fd=folder))
            os.rename("999.part", "999.end", src_dir_fd=folder, dst_dir_fd=folder)
    monkeypatch.setattr(os, "unlink", remove_and_write)
    code, text = run(tool, RUN)
    assert code == 0 and late and len(clock.waits) == 1 and "could not remove" not in text, text
