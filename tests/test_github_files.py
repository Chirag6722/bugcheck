"""The tests must never write into GitHub's own files: a broken copy could put "FAILED" on the public page."""

import pytest

from bugcheck.runner import GITHUB_FILES, Runner

# Every name in GitHub's list for a file that a step writes to (read on 26 December 2026, not tried on GitHub):
# https://docs.github.com/en/actions/reference/workflows-and-actions/variables
# GITHUB_STATE is not in that list. It is on the page about workflow commands.
WRITTEN = {"GITHUB_ARTIFACTS", "GITHUB_ENV", "GITHUB_OUTPUT", "GITHUB_PATH", "GITHUB_STATE", "GITHUB_STEP_SUMMARY"}


def test_no_file_of_github_is_missing():
    assert set(GITHUB_FILES) == WRITTEN


@pytest.fixture
def project(tmp_path):
    folder = tmp_path / "project"
    folder.mkdir()
    (folder / "d.v").write_text("module d; endmodule\n")
    return folder


def test_every_copy_gets_its_own_empty_files(project, tmp_path, monkeypatch):
    for name in GITHUB_FILES:
        (tmp_path / name).write_text("real\n")
        monkeypatch.setenv(name, str(tmp_path / name))
    command = " && ".join(f'test -f "${name}" && test ! -s "${name}" && echo FAILED >> "${name}"' for name in GITHUB_FILES)
    runner = Runner(project, "d.v", command, 1, tmp_path / "work")
    for copy in "first", "second", "first":  # also a second run in the same place begins with empty files
        assert runner.run(copy).passed
    assert [(tmp_path / name).read_text() for name in GITHUB_FILES] == ["real\n"] * len(GITHUB_FILES)


def test_the_place_of_the_project_is_the_copy(project, tmp_path, monkeypatch):
    """With the real place, the tests would read the good design, and not the broken copy."""
    monkeypatch.setenv("GITHUB_WORKSPACE", str(project))
    monkeypatch.setenv("RUNNER_WORKSPACE", str(project.parent))
    command = 'test "$GITHUB_WORKSPACE" = "$PWD" && test "$RUNNER_WORKSPACE" = "$(dirname "$PWD")"'
    runner = Runner(project, "d.v", command, 1, tmp_path / "work")
    assert runner.run("one").passed and runner.run("two").passed
    monkeypatch.setenv("GITHUB_WORKSPACE", str(tmp_path / "other"))
    assert Runner(project, "d.v", f'test "$GITHUB_WORKSPACE" = "{tmp_path}/other"', 1, tmp_path / "work").run("three").passed


def test_outside_github_nothing_is_set(project, tmp_path, monkeypatch):
    names = [*GITHUB_FILES, "GITHUB_WORKSPACE", "RUNNER_WORKSPACE"]
    for name in names:
        monkeypatch.delenv(name, raising=False)
    command = " && ".join(f'test -z "${{{name}+set}}"' for name in names)
    assert Runner(project, "d.v", command, 1, tmp_path / "work").run("copy").passed
