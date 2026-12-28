"""If the tests pass with a deliberate error in the file, bugcheck cannot know why. It must say only what it saw."""

import signal
import subprocess

import pytest

from bugcheck import cli, record

QUIET = "! grep -q 'deliberate error' {}"  # stands in for a test: it fails without a word if no tool can read the file


@pytest.fixture
def project(tmp_path, monkeypatch):
    (tmp_path / "temp").mkdir()
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path / "temp"))
    folder = tmp_path / "project"
    folder.mkdir()
    for name in "d", "other":
        (folder / f"{name}.v").write_text(f"module {name}(input a, output q);\nassign q = a;\nendmodule\n")
    subprocess.run("git init -q && git add .", shell=True, cwd=folder, check=True)
    before = signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGTERM)
    yield folder
    signal.signal(signal.SIGINT, before[0])
    signal.signal(signal.SIGTERM, before[1])


@pytest.mark.parametrize("command, more, code", [
    (cli.main, [], 1), (cli.main, ["--used-only"], 1), (record.main, [], 2),
], ids=["the command", "--used-only", "the recorder"])
@pytest.mark.parametrize("test", [
    f"{QUIET.format('d.v')}; {QUIET.format('other.v')}",  # it uses the file, but the shell only looks at the last step
    QUIET.format("other.v"),  # it really does not use the file
], ids=["a; b", "only b"])
def test_it_says_only_what_it_saw(project, capsys, command, more, code, test):
    assert command(["--project", str(project), "--file", "d.v", "--test", test, *more]) == code
    printed = capsys.readouterr()
    text = " ".join((printed.out + printed.err).split())
    assert "bugcheck put a deliberate error in d.v, and this test command still passed." in text
    assert 'Either the command does not use this file, or it hides the failure of one of its steps, for example with "a; b".' in text
    assert "cannot notice" not in text and "do not use" not in text
    assert printed.out.startswith("NOT USED BY THIS TEST: d.v\n") == (command is cli.main)
