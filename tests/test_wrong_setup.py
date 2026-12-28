"""If the user must change something first, that has its own exit code. It says nothing about the tests."""

import os

import pytest

from bugcheck import cli

TWO = "module a(output x);\nendmodule\nmodule b(output y);\nendmodule\n"


@pytest.fixture
def project(tmp_path, monkeypatch):
    (tmp_path / "temp").mkdir()
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path / "temp"))
    monkeypatch.setattr(cli.Runner, "run", lambda *_, **__: pytest.fail("it started the tests"))
    folder = tmp_path / "project"
    folder.mkdir()
    (folder / "two.v").write_text(TWO)
    (folder / "broken.v").write_text("module a(output x;")
    (folder / "header.vh").write_text("`define A 1\n")
    yield folder
    assert list((tmp_path / "temp").iterdir()) == []


def run(project, *more):
    return cli.main(["--project", str(project), "--test", "true", *more])


@pytest.mark.parametrize("words, message", [
    (["--file", "missing.v"], "there is no file missing.v"),
    (["--file", "../outside.v"], "inside the project folder"),
    (["--file", "two.v"], "choose one with --module: a, b"),
    (["--file", "two.v", "--module", "c"], "there is no module c in this file, only a, b"),
])
def test_wrong_setup(project, capsys, words, message):
    assert run(project, *words) == 4
    assert message in capsys.readouterr().err


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read every file")
def test_file_that_nobody_may_read(project, capsys):
    (project / "two.v").chmod(0)
    assert run(project, "--file", "two.v") == 4
    assert "cannot open two.v (Permission denied)" in capsys.readouterr().err


@pytest.mark.parametrize("words", [["--file", "two.v", "--jobs", "0"], ["--file", "two.v", "--jbos", "2"], []])
def test_wrong_words(project, words):
    with pytest.raises(SystemExit) as stop:
        run(project, *words)
    assert stop.value.code == 4


def test_no_such_project_folder(tmp_path):
    (tmp_path / "file").write_text("")
    for folder in "missing", "file":
        with pytest.raises(SystemExit) as stop:
            run(tmp_path / folder, "--file", "two.v")
        assert stop.value.code == 4


@pytest.mark.parametrize("file", ["broken.v", "header.vh"])
def test_design_that_bugcheck_cannot_read_is_no_answer(project, file):
    """The user did nothing wrong here."""
    assert run(project, "--file", file) == 2
