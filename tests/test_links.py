"""Tests that run in our copy must never write into the user's real folders. A link in the project could lead them there.

No test here needs a simulator. All files are made up.
"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from bugcheck import cli, record
from bugcheck.runner import LinkError, Runner
from test_notes import ALL, DESIGN, PLAY, PRIVATE, in_private


@pytest.fixture
def place(tmp_path):
    """A project, and next to it a folder of the user."""
    for name in ("project/real", "project/sub", "user/deep", "temp"):
        (tmp_path / name).mkdir(parents=True)
    for name in ("project/real", "user", "user/deep"):
        (tmp_path / name / "file").write_text("mine")
    (tmp_path / "project" / "d.v").write_text(DESIGN)
    yield tmp_path
    for folder in tmp_path.rglob("*"):
        if folder.is_dir() and not folder.is_symlink():
            folder.chmod(0o700)  # so that pytest can remove it
    for name in ("project/real", "user", "user/deep"):
        assert (tmp_path / name / "file").read_text() == "mine", f"something changed {name}"


def copy(place, command="true", git=True):
    """Runs a command in a copy, and returns the copy."""
    if git:
        subprocess.run("git init -q && git add .", shell=True, cwd=place / "project", check=True)
    runner = Runner(place / "project", "d.v", command, 1, place / "work")
    result = runner.run("good")
    assert result.passed, result.log
    return place / "work" / "good" / "project"


def link(place, name, target):
    (place / "project" / name).symlink_to(str(target).replace("PLACE", str(place)))


@pytest.mark.parametrize("name, target, leads_to", [
    ("out", "PLACE/project/real", "real"),  # a full path
    ("out", "real", "real"),
    ("sub/out", "../real/file", "real/file"),
    ("sub/out", "../../project/real", "real"),  # it goes out and comes back in
    ("out", "PLACE/project/later/deep", "later/deep"),  # nothing is there yet
    ("out", "PLACE/project", "."),
    ("out", "PLACE/user/back", "real"),  # it leads to a link outside that comes back in
])
@pytest.mark.parametrize("git", [True, False])
def test_a_link_inside_leads_to_the_same_place_in_the_copy(place, name, target, leads_to, git):
    (place / "user" / "back").symlink_to(place / "project" / "real")
    link(place, name, target)
    made = copy(place, git=git)
    assert (made / name).is_symlink() and (made / name).resolve() == (made / leads_to).resolve()


def test_a_link_outside_that_changes_during_a_test(place):
    """Before, the copy kept the link to a link outside. That one can lead to another place later."""
    (place / "library").mkdir()
    (place / "library").chmod(0o500)
    (place / "newest").symlink_to(place / "library")
    link(place, "out", "PLACE/newest")
    made = copy(place, f"ln -sfn {place}/user {place}/newest; echo changed > out/file || true")
    assert os.readlink(made / "out") == str(place / "library")


@pytest.mark.parametrize("name, target", [("closed/link", "PLACE/project/real"), ("closed/d.v", "PLACE/user/d.v"), ("closed/d.v", None)])
def test_a_folder_that_nobody_may_write_in(place, name, target):
    """Before, bugcheck could not change the link in its own copy, and crashed. The design was the same."""
    folder = place / "project" / "closed"
    folder.mkdir()
    (place / "user" / "d.v").write_text(DESIGN)
    link(place, name, target) if target else (folder / "d.v").write_text(DESIGN)
    folder.chmod(0o500)
    runner = Runner(place / "project", "closed/d.v" if "d.v" in name else "d.v", "true", 1, place / "work")
    assert runner.run("good").passed and runner.run("broken", "broken").passed
    made = place / "work" / "broken" / "project"
    assert (made / runner.file).read_text() == "broken" and made.joinpath("closed").stat().st_mode & 0o777 == 0o500
    if "link" in name:
        assert (made / name).resolve() == (made / "real").resolve()
    assert (place / "user" / "d.v").read_text() == DESIGN and folder.stat().st_mode & 0o777 == 0o500


def test_links_to_links(place):
    link(place, "a", "sub/b")
    link(place, "sub/b", "PLACE/project/c")
    link(place, "c", "PLACE/project/real")
    made = copy(place, "echo changed > a/file && echo changed > sub/b/new")
    assert (made / "real" / "file").read_text() == (made / "real" / "new").read_text() == "changed\n"
    assert not (place / "project" / "real" / "new").exists()


def test_a_link_that_leads_to_itself_is_no_crash(place):
    link(place, "loop", "loop")
    assert (copy(place) / "loop").is_symlink()


OUTSIDE = [
    ("out", "PLACE/user"), ("out", "../user"), ("sub/out", "PLACE/user/file"),
    ("out", "PLACE/user/later/deep"),  # nothing is there yet, but a test could make it
    ("out", "PLACE/closed"),  # nobody may write in it, but there is an open folder deeper inside
    ("out", "PLACE/closed-2"),  # the same, with a link that leads to the open folder
    ("out", ".."), ("out", "PLACE"), ("out", "/"),  # a folder above the project
]


def make_closed(place):
    (place / "closed" / "deep" / "open").mkdir(parents=True)
    (place / "closed-2" / "deep").mkdir(parents=True)
    (place / "closed-2" / "deep" / "link").symlink_to(place / "user")
    for name in ("closed/deep", "closed", "closed-2/deep", "closed-2"):
        (place / name).chmod(0o500)


@pytest.mark.parametrize("name, target", OUTSIDE)
def test_a_link_to_a_place_outside_where_the_tests_could_write_stops_before_any_test(place, name, target):
    make_closed(place)
    link(place, name, target)
    with pytest.raises(LinkError, match=f"the link {name} .* let git ignore it"):
        copy(place, f"touch {place}/ran")
    assert not (place / "ran").exists()


def test_a_folder_above_the_project_is_refused_even_if_nobody_may_write(place):
    """The tests in the copy would find the good design there."""
    link(place, "out", "..")
    subprocess.run("git init -q && git add .", shell=True, cwd=place / "project", check=True)
    only = place / "only"  # a folder that has nothing but the project
    only.mkdir()
    (place / "project").rename(only / "project")
    for path in [*(only / "project").rglob("*"), only / "project", only]:
        if not path.is_symlink():
            path.chmod(0o500 if path.is_dir() else 0o400)
    try:
        with pytest.raises(LinkError, match="your project is in there"):
            Runner(only / "project", "d.v", "true", 1, place / "work").run("good")
    finally:
        only.chmod(0o700)
        (only / "project").chmod(0o700)
        (only / "project").rename(place / "project")


@pytest.mark.parametrize("target", ["PLACE/library", "../library", "PLACE/library/missing"])
def test_a_link_to_a_place_where_nobody_may_write_stays(place, target):
    (place / "library").mkdir()
    (place / "library" / "part.v").write_text("module part; endmodule")
    (place / "library" / "null").symlink_to("/dev/null")  # everybody may write there, and it changes nothing
    (place / "library" / "part.v").chmod(0o400)
    (place / "library").chmod(0o500)
    link(place, "out", target)
    made = copy(place)
    assert (made / "out").is_symlink() and (made / "out").resolve() == (place / "project" / "out").resolve()


def test_root_may_write_everywhere(place):
    """Also in a folder that is closed for everybody else."""
    if not shutil.which("unshare") or subprocess.run([*PRIVATE, "true"], capture_output=True).returncode:
        pytest.skip("nobody can be root in a private corner here")  # so it is in our container
    (place / "library").mkdir()
    (place / "library").chmod(0o500)
    link(place, "out", "PLACE/library")
    program = ("import sys; from pathlib import Path; from bugcheck.runner import LinkError, Runner\n"
               "try: Runner(Path(sys.argv[1]), 'd.v', 'true', 1, Path(sys.argv[2])).run('good')\n"
               "except LinkError as error: print(error)")
    done = in_private(place / "project", program, place / "project", place / "work")
    assert "would write there" in done.stdout, done.stderr


def test_a_link_that_git_ignores_is_left_out_in_the_first_try(place):
    (place / "project" / ".gitignore").write_text("out\n")
    link(place, "out", "PLACE/user")
    assert not (copy(place, "mkdir out && touch out/built") / "out").is_symlink()
    runner = Runner(place / "project", "d.v", f"touch {place}/ran", 1, place / "work")
    runner.clean = False
    with pytest.raises(LinkError) as error:
        runner.run("good")
    assert "let git ignore it" not in str(error.value)  # git does that already
    assert not (place / "ran").exists()


@pytest.mark.parametrize("target", ["PLACE/user/d.v", "../user/d.v"])
def test_the_design_file_itself_may_be_a_link_to_outside(place, target):
    """bugcheck replaces it anyway. So it is a real file in every copy, and nothing leads to the user's file."""
    shutil.move(place / "project" / "d.v", place / "user" / "d.v")
    link(place, "d.v", target)
    made = copy(place, "echo changed > d.v")
    assert not (made / "d.v").is_symlink() and (place / "user" / "d.v").read_text() == DESIGN


@pytest.mark.parametrize("git", [True, False])
def test_the_lock_of_an_editor_does_not_stop_the_run(place, git):
    """Emacs makes such a link next to a file while somebody edits it, and removes it when they save."""
    link(place, ".#d.v", "somebody@computer.123:456")
    if git:
        subprocess.run("git init -q && git add d.v", shell=True, cwd=place / "project", check=True)
    runner = Runner(place / "project", "d.v", "test ! -L '.#d.v'", 1, place / "work")
    assert runner.run("good").passed
    (place / "project" / ".#d.v").unlink()
    assert runner.run("next").passed
    link(place, ".#other.v", "somebody@computer.123:456")
    assert runner.run("last").passed


@pytest.mark.parametrize("program, code", [(cli, 4), (record, 2)])
def test_what_the_user_sees(place, monkeypatch, capsys, program, code):
    monkeypatch.setattr("tempfile.tempdir", str(place / "temp"))
    link(place, "build", "PLACE/user")
    words = ["--project", str(place / "project"), "--file", "d.v", "--test", f"touch {place}/ran"]
    if program is cli:
        words += ["--json", str(place / "results.json")]
    assert program.main(words) == code and not (place / "ran").exists()
    errors = capsys.readouterr().err
    assert "the link build leads to" in errors and "would write there" in errors and "Traceback" not in errors
    assert list((place / "temp").iterdir()) == []
    if program is cli:
        assert json.loads((place / "results.json").read_text())["ending"] == "wrong setup"


@pytest.mark.parametrize("jobs", ["1", "2"])
def test_the_users_build_is_still_the_good_design(place, monkeypatch, capsys, jobs):
    """Before, "make" then said "up to date", and the user's next tests ran on our broken design."""
    monkeypatch.setattr("tempfile.tempdir", str(place / "temp"))
    project = place / "project"
    (project / "play.py").write_text(PLAY.replace('Path("d.v").read_text()', 'Path("build/sim").read_text()'))
    link(place, "build", "PLACE/project/real")
    build = "{ [ build/sim -nt d.v ] || cp d.v build/sim; }"  # as "make" does it: only if the design is newer
    subprocess.run(build, shell=True, cwd=project, check=True)
    test = f"{build} && {sys.executable} play.py '{json.dumps({'notes': ALL})}'"
    code = cli.main(["--project", str(project), "--file", "d.v", "--test", test, "--jobs", jobs])
    assert code == 1 and "top  NOT CHECKED" in capsys.readouterr().out.replace("top     ", "top  ")
    assert (project / "real" / "sim").read_text() == DESIGN
