"""A failure that stands only in a file: then a break that "passed" is "can't tell"."""

import os

import pytest

from bugcheck import runner
from test_command import NOT_CHECKED, RUN, bugcheck, make_project, private_temp, put_in_git  # noqa: F401
from test_plant import UNCLEAR, project  # noqa: F401

BENCH = """`timescale 1ns/1ps
module bench; reg clk = 0; wire [3:0] q; wire top; integer i, f, errors; d dut(.clk(clk), .q(q), .top(top));
always #5 clk = ~clk;
initial begin
  errors = 0;
  for (i = 1; i < 40; i = i + 1) begin @(negedge clk); if (top !== i[3]) errors = errors + 1; end
  f = $fopen("result.txt"); {writes} $fclose(f); $finish;
end
endmodule
"""
REMARK = "the tests ended without an error, but a file has a new line that looks like an error: "
IN_RESULT = ["CAN'T TELL", *["can't tell"] * 3, REMARK + "result.txt"]
ALWAYS = '$fdisplay(f, "0 errors"); '


def check(tmp_path, capsys, writes, test=RUN, before=None):
    folder = make_project(tmp_path, "")
    (folder / "tb.v").write_text(BENCH.replace("{writes}", writes))
    if before is not None:
        (folder / "result.txt").write_text(before)
    code, rows, text = bugcheck(capsys, folder, test)
    return rows["top"], text


@pytest.mark.parametrize("writes, row", [
    ('if (errors) $fdisplay(f, "TEST FAILED");', IN_RESULT),
    ('$fdisplay(f, "Error number: 0");', NOT_CHECKED),
    ('$fdisplay(f, "Error number: %0d", errors);', IN_RESULT),
    (ALWAYS + '$fdisplay(f, "value %0d", errors);', NOT_CHECKED),
    ('$fdisplay(f, "bugcheck__x error %0d", errors);', NOT_CHECKED)],
    ids=["only with the break", "always the same", "the number counts", "another line changes", "our own words"])
def test_a_failure_only_in_a_file(tmp_path, capsys, writes, row):
    found, text = check(tmp_path, capsys, writes)
    assert found == row, text
    assert ("a new line in result.txt: " in text) == (row == IN_RESULT)


def test_a_file_that_is_there_from_the_start(tmp_path, capsys):
    """The good run writes it again with the same content. So its old lines are usual, also when another line changes."""
    row, text = check(tmp_path, capsys, ALWAYS + '$fdisplay(f, "value %0d", errors);', before="0 errors\nvalue 0\n")
    assert row == NOT_CHECKED, text


@pytest.mark.parametrize("more", [
    'echo "$(date +%T.%N) 0 errors, $(date +%F), $(date +%s%N)" > run.log', 'echo "0 errors" > run-$$.log',
    'echo "read_error $$" > dump.vcd', "printf '$date\\n read_error %s' $$ > waves", "printf 'error \\001 %s' $$ > program",
    'echo "// error $$" > new.v', 'echo "error $$" > /dev/null'])
def test_what_is_no_failure(tmp_path, capsys, more):
    """$$ is the number of the shell, so it is different in each run."""
    row, text = check(tmp_path, capsys, "", f"{RUN} && {more}")
    assert row == NOT_CHECKED, text


def test_a_line_that_the_good_run_only_prints(tmp_path, capsys):
    row, text = check(tmp_path, capsys, '$display("3 errors expected"); if (errors) $fdisplay(f, "3  errors expected");')
    assert row == NOT_CHECKED, text


def test_a_big_file_is_named_once(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(runner, "TOO_BIG", 30)
    row, text = check(tmp_path, capsys, '$fdisplay(f, "a long line, and %0d is the number of errors", errors);')
    assert row == NOT_CHECKED and text.count("result.txt: not read, because it is too big") == 1, text


def test_not_used_needs_quiet_files_too(tmp_path, capsys):
    """The command hides that it could not build the file. Without the look into build.log it would say NOT USED."""
    folder = make_project(tmp_path, "")
    (folder / "other.v").write_text("module other; endmodule\n")
    put_in_git(folder, ".")
    test = "iverilog -o other.vvp other.v && {{ iverilog -o d.vvp rtl/d.v {}; true; }}"
    code, _, text = bugcheck(capsys, folder, test.format("> /dev/null 2>&1"))
    assert code == 1 and "NOT USED BY THIS TEST" in text, text
    code, _, text = bugcheck(capsys, folder, test.format("> build.log 2>&1"))
    assert code == 2 and "NOT USED BY THIS TEST" not in text and "a new line in build.log: " in text, text


def test_a_planted_bug(project):  # noqa: F811
    code, found, text = project(test=f"{RUN.replace('sim_build', 'sim')} && if grep -q 'q < 3' rtl/d.v; then echo FAILED > result.txt; fi")
    assert found == {UNCLEAR: 1} and REMARK + "result.txt" in text, text


# Without a simulator

@pytest.mark.parametrize("good, now, same", [
    ("23:59:58 0 errors", "0:03:10 0 errors", True), ("23:59:58 0 errors", "0:03:10 2 errors", False),
    ("errors=0 time=0.62", "errors=0  time=0.71", True), ("fail at 1798300000", "fail at 1798300044", True), ("fail at 100", "fail at 200", False),
    ('failures="0" timestamp="2026-12-26T23:45:01.123"', 'failures="0" timestamp="2026-12-27T00:01:44.871"', True)])
def test_when_two_lines_are_the_same(good, now, same):
    assert (runner.in_files(good) == runner.in_files(now)) == same


def test_which_files_are_read(tmp_path):
    start, copy = tmp_path / "start", tmp_path / "run" / "project"
    for folder in (start, copy):
        (folder / ".git").mkdir(parents=True)
        for name in ("same", "older", "longer", "design.inc"):
            (folder / name).write_text("error 1\n")
            os.utime(folder / name, (1000, 1000))
    os.utime(copy / "older", (900, 900))
    (copy / "longer").write_text(f"error 1\nerror in {tmp_path}/run/project/a\n")
    os.utime(copy / "design.inc", (2000, 2000))
    (copy / ".git" / "log").write_text("error")
    (copy / "obj_dir").mkdir()  # with a file error_unit.v, each miss would be "can't tell"
    (copy / "obj_dir" / "Vd__verFiles.dat").write_text('S 100 4711 1798300000 1 "rtl/error_unit.v"\n')
    (copy / "link").symlink_to(copy / "longer")
    (copy / "sim").write_text("#! /usr/bin/vvp\n:ivl_version \"12.0\";\nerror")
    os.mkfifo(copy / "pipe")  # reading it would wait for ever
    assert runner.read_messages(copy, start, "design.inc") == (
        {"error 1": ("longer", "error 1"), "error in /project/a": ("longer", "error in /project/a")}, [])
    (copy / "longer").unlink()
    assert runner.read_messages(copy, start, "design.inc") == ({"error 1": ("older", "error 1")}, [])
