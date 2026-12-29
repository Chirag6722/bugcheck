"""A row of the table can have several reasons. A beginner repaired the wrong thing, because the table named only the first one."""

import subprocess
import sys

import pytest

from bugcheck import cli, github, report_page
from test_command import private_temp  # noqa: F401
from test_github import plain
from test_pin_not_checked import PASSED, play  # noqa: F401

PRINTED = "the tests printed an error but did not fail"
STUCK_OR_SLOW = "the time ran out, and bugcheck does not know if the tests were stuck or only slow"
SLOW = STUCK_OR_SLOW + (". This file has no `timescale line. If your tests use Icarus Verilog and your test bench has such a line, copy it "
                        "into this file")
UNCLEAR, FAILED = "can't tell", "failed"


@pytest.mark.parametrize("ends, words, reason", [
    (["error", "slow", "fail"], [UNCLEAR, UNCLEAR, FAILED], f"flipped: {PRINTED}; stuck at 0: {SLOW}"),
    (["slow", "error", "slow"], [UNCLEAR] * 3, f"flipped and stuck at 1: {SLOW}; stuck at 0: {PRINTED}"),
    (["error", "error", "error"], [UNCLEAR] * 3, PRINTED),  # one reason for all: nothing to choose, so the words stay short
    (["fail", "slow", "fail"], [FAILED, UNCLEAR, FAILED], SLOW),  # the table shows which break it is
])
def test_every_reason_is_in_the_row(play, ends, words, reason):  # noqa: F811
    names = "0-top-flipped", "0-top-stuck-at-0", "0-top-stuck-at-1"
    code, row, shown, _, text = play(*([name, end] for name, end in zip(names, ends)))
    assert (code, row, shown) == (2, ["CAN'T TELL", *words], reason), text


def test_the_reasons_of_breaks_that_have_an_answer_come_only_alone():
    """If something is not clear, only its reason counts. The other remarks say how a test passed."""
    late, off = "the tests ended without an error, but not in their normal way", "the simulation did not start"
    assert cli.reasons([(PASSED, late), (UNCLEAR, off), (FAILED, "")]) == off
    assert cli.reasons([(PASSED, late), (PASSED, late), (FAILED, "")]) == late
    assert cli.reasons([(FAILED, "")] * 3) == ""


def test_the_pages_do_not_call_it_the_first_reason():
    output = {"name": "tick", "result": "CAN'T TELL", "breaks": dict(zip(report_page.BREAKS, [UNCLEAR, UNCLEAR, FAILED])),
              "reason": f"flipped: {PRINTED}; stuck at 0: {SLOW}"}
    assert report_page.how_to_fix(output).endswith(f"The reasons that bugcheck gives: {output['reason']}.")
    assert report_page.how_to_fix({**output, "reason": PRINTED}).endswith(f"The first reason that bugcheck gives: {PRINTED}.")
    assert PRINTED in plain(github.what_happened(output)) and SLOW in plain(github.what_happened(output))


QUIET = cli.about_the_pin([(cli.PIN, cli.INSIDE[FAILED]), (cli.PIN, cli.INSIDE["did not end"]), (PASSED, "")], True)
LONG = cli.reasons([(UNCLEAR, "the tests passed, but some bits had no value (X) at times, and then bugcheck cannot trust a miss"), (UNCLEAR, SLOW),
                    (UNCLEAR, PRINTED)])


@pytest.mark.parametrize("result, did, reason", [
    ("CAN'T TELL", [UNCLEAR] * 3, LONG), ("PIN NOT CHECKED", ["pin missed", "pin missed", PASSED], QUIET), ("NOT CHECKED", [PASSED] * 3, QUIET)])
def test_no_reason_is_cut_off_on_github(result, did, reason):
    """The end of a reason often says what to do."""
    output = {"name": "tick", "result": result, "breaks": dict(zip(report_page.BREAKS, did)), "reason": reason}
    assert len(reason) > 200 and reason in plain(github.what_happened(output)) and "(cut)" not in plain(github.what_happened(output))


@pytest.mark.parametrize("line", ["`timescale 1ns/1ns", '`include "timescale.v"'])
def test_a_file_with_a_timescale_gets_no_advice_about_it(play, tmp_path, line):  # noqa: F811
    """A beginner copied the line from the test bench into the design file, and then the answer was clear. Older projects include it."""
    design = tmp_path / "project/d.v"
    design.write_text(f"{line}\n{design.read_text()}")
    _, row, reason, _, text = play(["0-top-flipped", "slow"], ["0-top-.*", "fail"])
    assert row == ["CAN'T TELL", UNCLEAR, FAILED, FAILED] and reason == STUCK_OR_SLOW, text


def test_the_screen_says_when_only_the_pin_was_wrong(play):  # noqa: F811
    """A beginner read "passed" on the screen and "can't tell" in the table."""
    _, row, _, _, text = play([".*inside-the-design", "fail"])
    assert row[0] == "PIN NOT CHECKED" and "  top flipped: passed with only the pin wrong (" in text, text
    assert "  top flipped, also inside the design: failed (" in text, text


def test_a_design_written_in_python_is_named_as_a_possible_reason(tmp_path, capsys):
    """Its tests use no Verilog file. So they pass with every error in one, and nobody is accused."""
    project = tmp_path / "project"
    project.mkdir()
    (project / "d.v").write_text("module d(input clk, output reg q); always @(posedge clk) q <= ~q; endmodule\n")
    (project / "test.py").write_text("q = 0\nq ^= 1\nassert q == 1\n")
    subprocess.run("git init -q && git add .", shell=True, cwd=project, check=True)
    code = cli.main(["--project", str(project), "--file", "d.v", "--test", f"{sys.executable} test.py"])
    printed = capsys.readouterr()
    assert code == 2 and "or they simulate a design written in Python" in printed.err and "NOT USED" not in printed.out + printed.err
