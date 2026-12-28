"""If bugcheck itself crashes, nobody may read that as "the tests missed a break"."""

import subprocess
import sys

import pytest

DESIGN = "module d(input clk, output reg q = 0);\nalways @(posedge clk) q <= !q;\nendmodule\n"
CHECK = ["--project", "{project}", "--file", "d.v", "--test", "true"]

# A command, a function that it calls, and its arguments.
COMMANDS = [("cli", "verilog.read_module", CHECK), ("record", "verilog.read_module", CHECK),
            ("report_page", "read", ["{project}/results.json", "{project}/page.html"])]

# Starts the command like the installed one, but one of its functions has a mistake.
START = """import sys
from bugcheck import {command} as command
def broken(*_): raise RuntimeError("made for this test")
command.{function} = broken
sys.exit(command.main(sys.argv[1:]))
"""


def crash(tmp_path, command, function, arguments, **more):
    project = tmp_path / "project"
    project.mkdir()
    (project / "d.v").write_text(DESIGN)
    (tmp_path / "temp").mkdir()
    arguments = [argument.format(project=project) for argument in arguments]
    code = "import tempfile; tempfile.tempdir = " + repr(str(tmp_path / "temp")) + "\n"
    code += START.format(command=command, function=function)
    return subprocess.run([sys.executable, "-c", code, *arguments], text=True, **more)


@pytest.mark.parametrize("command, function, arguments", COMMANDS)
def test_crash_has_its_own_exit_code_and_shows_the_error(tmp_path, command, function, arguments):
    result = crash(tmp_path, command, function, arguments, capture_output=True)
    assert result.returncode == 3
    assert result.stdout == ""
    assert "Traceback" in result.stderr and "RuntimeError: made for this test" in result.stderr
    assert result.stderr.endswith("bugcheck itself failed, see the error above. This says nothing about your tests.\n")
    assert list((tmp_path / "temp").iterdir()) == []


@pytest.mark.parametrize("command, function, arguments", COMMANDS)
def test_crash_that_nobody_can_read_is_still_no_answer(tmp_path, command, function, arguments):
    """The place for the error is full, so even the message fails."""
    with open("/dev/full", "w") as full:
        result = crash(tmp_path, command, function, arguments, stdout=full, stderr=full)
    assert result.returncode not in (0, 1, 2)
