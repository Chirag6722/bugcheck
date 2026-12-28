"""--minutes stops everything in time, and a stopped run never says anything about the tests."""

import os
import signal
import subprocess
import sys
import time

import pytest

from bugcheck import cli

DESIGN = "module d(input clk, output reg q = 0);\nalways @(posedge clk) q <= !q;\nendmodule\n"


@pytest.fixture
def project(tmp_path, monkeypatch):
    (tmp_path / "temp").mkdir()
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path / "temp"))
    folder = tmp_path / "project"
    folder.mkdir()
    (folder / "d.v").write_text(DESIGN)
    before = signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGTERM)
    yield folder
    signal.signal(signal.SIGINT, before[0])
    signal.signal(signal.SIGTERM, before[1])
    assert list((tmp_path / "temp").iterdir()) == []


def words(project, test, *more):
    return ["--project", str(project), "--file", "d.v", "--test", test, *more]


@pytest.mark.parametrize("more", [[], ["--used-only"]])
def test_slow_tests_are_stopped(project, capsys, more):
    marker, began = f"sleep 62.{os.getpid()}", time.monotonic()
    assert cli.main(words(project, marker, "--minutes", "0.01", *more)) == 2
    assert time.monotonic() - began < 10
    printed = capsys.readouterr()
    assert printed.out == "" and "not finished after 0.01 minutes, so there is no answer" in printed.err
    assert subprocess.run(["pgrep", "-f", f"^{marker}"], capture_output=True).returncode == 1  # nothing is left


def test_no_limit_without_the_option(project, capsys):
    assert cli.main(words(project, "sleep 1; false")) == 2
    assert "the tests fail on a copy of the unchanged design" in capsys.readouterr().err


def test_a_person_can_still_stop_it(project, tmp_path):
    marker = f"sleep 63.{os.getpid()}"
    process = subprocess.Popen([sys.executable, "-m", "bugcheck", *words(project, marker, "--minutes", "5")],
                               env={**os.environ, "TMPDIR": str(tmp_path / "temp")}, stderr=subprocess.PIPE)
    while subprocess.run(["pgrep", "-f", f"^{marker}"], capture_output=True).returncode:
        time.sleep(0.05)
    process.send_signal(signal.SIGTERM)
    assert process.wait(timeout=5) == 130


@pytest.mark.parametrize("minutes", ["0", "-1", "nan", "inf", "soon"])
def test_wrong_limits(project, minutes):
    with pytest.raises(SystemExit) as stop:
        cli.main(words(project, "true", "--minutes", minutes))
    assert stop.value.code == 4
