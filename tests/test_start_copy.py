"""bugcheck copies the project once at the start. So the user can go on working, and the answer is about the start.

Before, the user saved a half-finished test during a run, and bugcheck said that all outputs are checked.
No test here needs a simulator.
"""

import fcntl
import json
import os
import pty
import shutil
import signal
import subprocess
import sys
import termios
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from bugcheck import cli, record, runner
from bugcheck.runner import CopyError, Runner
from test_notes import ALL, DESIGN, PLAY

BLIND = "print('this test never looks at the output')\n"
CHECKS = ("import re, sys\nfrom pathlib import Path\n"
          "if re.search(r'assign top *= *(~|0|1)', Path('d.v').read_text()): sys.exit('top is not right')\n")
HALF = "import sys\nexpected = 5  # TODO\nsys.exit('expected 5')\n"


@pytest.fixture
def project(tmp_path, monkeypatch):
    (tmp_path / "temp").mkdir()
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path / "temp"))
    monkeypatch.setattr(runner, "PAUSE", 0, raising=False)
    project = tmp_path / "project"
    project.mkdir()
    for name, text in {"d.v": DESIGN, "other.v": "module other; endmodule\n", "play.py": PLAY, "check.py": BLIND}.items():
        (project / name).write_text(text)
    git(project, "git init -q && git add . && git commit -qm 1")
    return project


def git(project, command):
    who = {f"GIT_{role}_{what}": "x" for role in ("AUTHOR", "COMMITTER") for what in ("NAME", "EMAIL")}
    subprocess.run(command, shell=True, cwd=project, check=True, capture_output=True, env={**os.environ, **who})


def start(project, *options, before="true", program=cli):
    """before is a command that runs in each copy before the tests."""
    test = f"{before}; {sys.executable} play.py '{json.dumps({'notes': ALL})}' && {sys.executable} check.py"
    return program.main(["--project", str(project), "--file", "d.v", "--test", test, *options])


def once(project, user, when="grep -q 'deliberate error' d.v"):
    """The user does something in the real project, one time: after the good runs."""
    script = project.parent / "user.sh"
    script.write_text(f"mkdir {project.parent}/done || exit 0\ncd {project}\n{user}\n")
    return f"if {when}; then sh {script} 2>/dev/null; fi"


@pytest.mark.parametrize("jobs", ["1", "2"])
@pytest.mark.parametrize("branch", [False, True])
@pytest.mark.parametrize("first, other, right", [
    (BLIND, HALF, "NOT CHECKED"), (CHECKS, BLIND, "CHECKED"), (CHECKS, HALF, "CHECKED"),
], ids=["blind, half", "good, blind", "good, half"])
def test_the_user_edits_a_test_during_the_run(project, capsys, first, other, right, branch, jobs):
    (project / "check.py").write_text(first)
    git(project, "git add . && git commit -qm 2 --allow-empty && git checkout -qb other")
    (project / "check.py").write_text(other)
    git(project, "git commit -qam 3 --allow-empty && git checkout -q -")
    (project.parent / "saved").write_text(other)
    user = "git checkout -q other" if branch else "cp ../saved check.py"
    assert start(project, "--jobs", jobs, before=once(project, user)) == (1 if right == "NOT CHECKED" else 0)
    assert f"\n{right}: 1 of 1 (top)" in capsys.readouterr().out
    assert (project / "check.py").read_text() == other  # the user did edit it


@pytest.mark.parametrize("user", [
    "echo 'module broken' > d.v", "rm d.v other.v play.py", "mv ../project ../moved",
    "ln -s ../user new", "rm -r sub && ln -s ../user sub", "rm link && ln -s ../user link", "chmod 0 check.py",
])
def test_the_run_goes_on_whatever_the_user_does(project, tmp_path, capsys, user):
    (tmp_path / "user").mkdir()
    (tmp_path / "user" / "file").write_text("mine")
    (project / "sub").mkdir()
    (project / "sub" / "file").write_text("sub")
    (project / "link").symlink_to(project / "sub")
    git(project, "git add .")
    assert start(project, before=once(project, user) + "; echo changed > sub/file; echo changed > link/new") == 1
    assert "NOT CHECKED" in capsys.readouterr().out and (tmp_path / "done").exists()
    assert (tmp_path / "user" / "file").read_text() == "mine" and len(list((tmp_path / "user").iterdir())) == 1
    assert list((tmp_path / "temp").iterdir()) == []


def test_the_recorder_uses_the_start_too(project, monkeypatch):
    seen = []

    def record_twice(run, text, module):
        (project / "check.py").write_text(HALF)
        (project / "d.v").write_text("module d; endmodule")
        assert text == DESIGN and run.run("first").passed and run.run("second").passed
        seen.append(run)
        raise cli.NotUsed

    monkeypatch.setattr(record, "record_twice", record_twice)
    assert start(project, program=record) == 2 and len(seen) == 1


# Tests that load a file by the full path of the real project

HANGS = "import time\ntime.sleep(60)\n"


@pytest.mark.parametrize("helper, words", [(HALF, "expected 5"), (HANGS, "")], ids=["fails", "hangs"])
@pytest.mark.parametrize("jobs", ["1", "2"])
def test_a_break_that_only_looks_noticed(project, tmp_path, monkeypatch, capsys, helper, words, jobs):
    """Before, bugcheck said that all outputs are checked, because the user broke the helper during the run."""
    monkeypatch.setattr(cli, "SPARE_SECONDS", 1)
    (tmp_path / "saved").write_text(helper)
    before = once(project, "cp ../saved check.py")
    test = f"{before}; {sys.executable} play.py '{json.dumps({'notes': ALL})}' && {sys.executable} {project}/check.py"
    code = cli.main(["--project", str(project), "--file", "d.v", "--test", test, "--jobs", jobs, "--json", str(tmp_path / "r.json")])
    printed = capsys.readouterr()
    assert code == 2
    if helper == HANGS:  # only the real time ends these runs, so no break looks noticed any more
        assert "\nCAN'T TELL: 1 of 1 (top)\n" in printed.out
        return
    assert printed.out == "" and "at the end, the tests failed on the good design too" in printed.err and words in printed.err
    saved = json.loads((tmp_path / "r.json").read_text())
    assert saved["ending"] == "no answer" and "by chance" in saved["reason"]


@pytest.fixture
def runs(monkeypatch):
    """When each run began and ended."""
    seen, real = {}, Runner.run

    def run(self, name, *words, **more):
        began = time.monotonic()
        result = real(self, name, *words, **more)
        seen[name] = began, time.monotonic()
        return result
    monkeypatch.setattr(Runner, "run", run)
    return seen


def test_the_last_good_run_comes_after_all_others(project, runs):
    (project / "check.py").write_text(CHECKS)
    assert start(project) == 0
    assert list(runs)[-1] == "good-again" and all(end <= runs["good-again"][0] for name, (_, end) in runs.items() if name != "good-again")


def test_without_a_noticed_break_there_is_no_last_run(project, runs):
    assert start(project) == 1 and "good-again" not in runs


def test_the_time_limit_also_ends_the_last_run(project, tmp_path, capsys):
    (project / "check.py").write_text(CHECKS)
    # the first run on the good design makes the file, and the last one finds it
    before = f"if ! grep -q bugcheck d.v; then [ -e {tmp_path}/first ] && sleep 60; touch {tmp_path}/first; fi"
    assert start(project, "--minutes", "0.05", before=before) == 2
    assert "not finished after 0.05 minutes" in capsys.readouterr().err


# While git changes the files

def test_a_copy_while_git_is_busy_is_made_again(project, tmp_path, monkeypatch):
    """git can pause in the middle of a switch to another branch, for example for a big file."""
    lock = project / ".git" / "index.lock"
    lock.touch()
    copies = change_while_copying(monkeypatch, lambda number: number == 2 and ((project / "check.py").write_text(HALF), lock.unlink()))
    run = Runner(project, "d.v", "true", 1, tmp_path / "work")
    assert run.run("good").passed and len(copies) == 3
    assert (tmp_path / "work" / "good" / "project" / "check.py").read_text() == HALF


@pytest.mark.parametrize("worktree", [False, True])
def test_a_lock_that_stays_is_named(project, tmp_path, capsys, worktree):
    if worktree:  # there the file is in another place
        git(project, "git worktree add -q ../other")
        project = tmp_path / "other"
    lock = tmp_path / "project" / ".git" / ("worktrees/other/index.lock" if worktree else "index.lock")
    lock.touch()
    assert start(project, before=f"touch {tmp_path}/ran") == 2 and not (tmp_path / "ran").exists()
    errors = capsys.readouterr().err
    assert str(lock) in errors and "crash" in errors and "Traceback" not in errors and lock.exists()


# While the start copy is made

def change_while_copying(monkeypatch, change):
    """change(number) runs in the middle of each copy of the project, and number counts them."""
    real, copies = shutil.copy2, []

    def copy2(source, target, **more):
        if Path(source).name == "play.py" and "temp" not in Path(source).parts and "work" not in Path(source).parts:
            copies.append(source)
            change(len(copies))
        return real(source, target, **more)

    monkeypatch.setattr(runner.shutil, "copy2", copy2)
    return copies


def touch_same_size(path):
    """The same size and the same time, as after "cp -p" or a tool that sets the time back."""
    old = path.stat()
    path.write_text(path.read_text().replace("never", "maybe"))
    os.utime(path, ns=(old.st_atime_ns, old.st_mtime_ns))


CHANGES = {
    "a file": lambda project: (project / "check.py").write_text(CHECKS),
    "the same size and time": lambda project: touch_same_size(project / "check.py"),
    "a new file": lambda project: (project / "new.v").write_text("module new; endmodule"),
    "a file that is gone": lambda project: (project / "other.v").unlink(),
    "the list of git": lambda project: git(project, "echo loose >> .git/info/exclude"),
    "a folder that is a link now": lambda project: ((project / "sub").rename(project.parent / "user" / "sub"),
                                                    (project / "sub").symlink_to(project.parent / "user" / "sub")),
    "another commit": lambda project: git(project, "git commit -qm 9 --allow-empty"),
}


@pytest.mark.parametrize("what", CHANGES)
def test_a_change_during_the_copy_makes_a_new_copy(project, tmp_path, monkeypatch, what):
    (tmp_path / "user").mkdir()
    (project / "sub").mkdir()
    (project / "sub" / "link").symlink_to(project / "check.py")
    (project / "loose").write_text("git does not know this file")
    copies = change_while_copying(monkeypatch, lambda number: number == 1 and CHANGES[what](project))
    run = Runner(project, "d.v", "true", 1, tmp_path / "work")
    run.also = lambda: subprocess.run(["git", "rev-parse", "HEAD"], cwd=project, capture_output=True).stdout
    if what == "a folder that is a link now":  # the new copy finds the link to a folder of the user
        with pytest.raises(runner.LinkError):
            run.run("good")
        assert os.readlink(tmp_path / "user" / "sub" / "link") == str(project / "check.py")
        return
    assert run.run("good").passed and len(copies) == 2
    copy = tmp_path / "work" / "good" / "project"
    names = {str(path.relative_to(copy)) for path in copy.rglob("*") if path.is_file() and not path.is_symlink()}
    loose = set() if what == "the list of git" else {"loose"}
    assert names == {path.name for path in project.iterdir() if path.is_file()} - {"loose"} | loose
    assert (copy / "check.py").read_text() == (project / "check.py").read_text()


def test_a_project_that_always_changes_is_no_answer(project, tmp_path, monkeypatch, capsys):
    copies = change_while_copying(monkeypatch, lambda number: (project / "log.txt").write_text("x" * number))
    assert start(project, before=f"touch {tmp_path}/ran") == 2 and len(copies) == 3
    errors = capsys.readouterr().err
    assert "changed each time" in errors and "log.txt" in errors and "Traceback" not in errors
    assert not (tmp_path / "ran").exists() and list((tmp_path / "temp").iterdir()) == []


def test_an_error_that_is_no_change_is_shown(project, tmp_path, monkeypatch):
    def fails(number):
        raise PermissionError(13, "made-up error")
    copies = change_while_copying(monkeypatch, fails)
    with pytest.raises(OSError, match="made-up error"):
        Runner(project, "d.v", "true", 1, tmp_path / "work").run("good")
    assert len(copies) == 1


@pytest.mark.parametrize("words, code", [(["--minutes", "0.002"], 2), ([], 130)])
def test_a_stop_during_the_copy_runs_no_test(project, tmp_path, monkeypatch, capsys, words, code):
    """While the project always changes. So this also ends the waiting for a quiet moment."""
    def change(number):
        (project / "log.txt").write_text("x" * number)
        time.sleep(0.2)
        if not words:
            os.kill(os.getpid(), signal.SIGINT)
    copies = change_while_copying(monkeypatch, change)
    assert start(project, *words, before=f"touch {tmp_path}/ran") == code and len(copies) == 1
    assert not (tmp_path / "ran").exists() and list((tmp_path / "temp").iterdir()) == []


def test_two_jobs_wait_for_one_complete_copy(project, tmp_path, monkeypatch):
    copies = change_while_copying(monkeypatch, lambda number: time.sleep(0.3))
    run = Runner(project, "d.v", "test -e play.py -a -e other.v -a -e check.py -a -e d.v", 1, tmp_path / "work")
    with ThreadPoolExecutor(2) as pool:
        assert all(result.passed for result in pool.map(run.run, ["one", "two"]))
    assert len(copies) == 1


def test_after_an_error_nobody_uses_the_half_copy(project, tmp_path, monkeypatch):
    def fails_once(number):
        if number == 1:
            raise PermissionError(13, "made-up error")
    change_while_copying(monkeypatch, fails_once)
    run = Runner(project, "d.v", "test -e play.py -a -e other.v -a -e check.py", 1, tmp_path / "work")
    with pytest.raises(OSError):
        run.run("one")
    assert run.run("two").passed


# The second try with everything

@pytest.mark.parametrize("jobs", ["1", "2"])
def test_the_second_try_makes_its_own_copy(project, tmp_path, capsys, jobs):
    """The design and the good runs must belong together. Here the user changes both between the two tries."""
    (project / ".gitignore").write_text("needed\n")
    git(project, "git add . && git commit -qm 2")
    (project / "needed").write_text("x")
    new = DESIGN.replace("top = clk", "top = clk & 1'b1")
    (tmp_path / "new.v").write_text(new)
    before = once(project, f"cp ../new.v d.v; printf '%s' \"{CHECKS}\" > check.py", when="true")
    before += "; test -e needed || exit 1; grep -q \"1'b1\" d.v || { echo old design; exit 1; }"
    assert start(project, "--jobs", jobs, "--json", str(tmp_path / "r.json"), before=before) == 0
    printed = capsys.readouterr()
    assert "Trying again with everything" in printed.err and "CHECKED: 1 of 1" in printed.out
    assert json.loads((tmp_path / "r.json").read_text())["project"]["version"].endswith("with changes that are not committed")


def test_the_design_is_gone_before_the_second_try(project, capsys):
    (project / ".gitignore").write_text("needed\n")
    (project / "needed").write_text("x")
    git(project, "git add . && git commit -qm 2")
    assert start(project, before=once(project, "rm d.v", when="true") + "; test -e needed || exit 1") == 2
    errors = capsys.readouterr().err
    assert "there is no file d.v in the project any more" in errors and "Traceback" not in errors


def test_the_version_in_the_results_is_the_one_of_the_copy(project, tmp_path, monkeypatch, capsys):
    change_while_copying(monkeypatch, lambda number: number == 1 and git(project, "git commit -qm new --allow-empty"))
    assert start(project, "--json", str(tmp_path / "r.json")) == 1
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=project, capture_output=True, text=True).stdout.strip()
    assert json.loads((tmp_path / "r.json").read_text())["project"]["version"] == head


# What is left, and what is read

@pytest.mark.parametrize("keep", [False, True])
def test_the_start_copy_stays_only_with_keep(project, tmp_path, keep):
    assert start(project, *["--keep"] * keep) == 1
    kept = list((tmp_path / "temp").glob("bugcheck-start-*/start*/project/d.v"))
    assert len(kept) == keep and all(path.read_text() == DESIGN for path in kept)


@pytest.mark.parametrize("program", [cli, record])
def test_a_search_two_folders_up_does_not_find_the_start_copy(project, tmp_path, monkeypatch, program):
    if program is record:
        monkeypatch.setattr(record, "record_twice", lambda run, text, module: (run.run("first").passed or 1 / 0) and ({}, {}))
    before = f"find ../.. -name d.v >> {tmp_path}/found"
    assert start(project, "--jobs", "1", before=before, program=program) == (1 if program is cli else 0)
    assert all("start" not in line for line in (tmp_path / "found").read_text().splitlines())
    assert list((tmp_path / "temp").iterdir()) == []


@pytest.mark.parametrize("how", [["INT"] * 2, ["INT"] * 4, ["TERM", "INT"], ["TERM"], ["HUP", "HUP"]])
@pytest.mark.parametrize("module", ["bugcheck", "bugcheck.record"])
def test_two_quick_stops_leave_nothing(project, tmp_path, how, module):
    """Before, the second one interrupted the clean-up, and the copies stayed on the disk."""
    for number in range(3000):
        (project / f"file-{number}").touch()  # so that the clean-up takes a moment
    process = subprocess.Popen([sys.executable, "-m", module, "--project", project, "--file", "d.v",
                                "--test", f"touch {tmp_path}/ran-$$; sleep 60"], stderr=subprocess.PIPE, text=True,
                               env={**os.environ, "TMPDIR": str(tmp_path / "temp"), "PYTHONPATH": str(Path(cli.__file__).parents[1])})
    while len(list(tmp_path.glob("ran-*"))) < 2:
        time.sleep(0.01)
    for name in how:
        process.send_signal(getattr(signal, f"SIG{name}"))
        time.sleep(0.05)
    errors = process.communicate(timeout=30)[1]
    assert process.returncode == 130 and "Stopped.\n" in errors and "Traceback" not in errors
    assert list((tmp_path / "temp").iterdir()) == []


SLOW = """
import sys, time
from bugcheck import cli, record
real = cli.clean_up
def slow(folder):
    time.sleep(1)
    real(folder)
cli.clean_up = record.clean_up = slow
sys.exit({}.main(sys.argv[1:]))
"""


@pytest.mark.parametrize("second, lines", [("INT", 1), ("TERM", 0), (None, 0)])
@pytest.mark.parametrize("module", ["cli", "record"])
def test_a_second_ctrl_c_says_what_bugcheck_does(project, tmp_path, module, second, lines):
    """Before, if the clean-up was slow, bugcheck seemed to hang."""
    process = subprocess.Popen([sys.executable, "-c", SLOW.format(module), "--project", project, "--file", "d.v",
                                "--test", f"touch {tmp_path}/ran-$$; sleep 60"], stderr=subprocess.PIPE, text=True,
                               env={**os.environ, "TMPDIR": str(tmp_path / "temp"), "PYTHONPATH": str(Path(cli.__file__).parents[1])})
    while len(list(tmp_path.glob("ran-*"))) < 2:
        time.sleep(0.01)
    process.send_signal(signal.SIGINT)
    time.sleep(0.5)
    if second:
        process.send_signal(getattr(signal, f"SIG{second}"))
    errors = process.communicate(timeout=30)[1]
    assert errors.count("still cleaning up") == errors.count("Ctrl+\\ ") == lines and "Traceback" not in errors
    assert process.returncode == 130 and list((tmp_path / "temp").iterdir()) == []


def in_a_terminal_that_closes(project, tmp_path, command, test, runs):
    """Starts bugcheck in its own terminal, and closes this terminal when so many tests run."""
    def begin():
        signal.signal(signal.SIGHUP, signal.SIG_DFL)  # also if somebody runs these tests with nohup
        fcntl.ioctl(0, termios.TIOCSCTTY, 0)

    ours, theirs = pty.openpty()
    process = subprocess.Popen([*command, "--project", project, "--file", "d.v", "--test", f"echo $$ > {tmp_path}/ran-$$; {test}"],
                               stdin=theirs, stdout=theirs, stderr=theirs, cwd=tmp_path, start_new_session=True, preexec_fn=begin,
                               env={**os.environ, "TMPDIR": str(tmp_path / "temp"), "PYTHONPATH": str(Path(cli.__file__).parents[1])})
    os.close(theirs)
    while len(list(tmp_path.glob("ran-*"))) < runs:
        time.sleep(0.01)
    os.close(ours)
    return process.wait(timeout=30)


@pytest.mark.parametrize("module", ["bugcheck", "bugcheck.record"])
def test_a_closed_terminal_ends_everything(project, tmp_path, module):
    """Before, bugcheck ended, but its copies stayed, and the tests went on without it."""
    code = in_a_terminal_that_closes(project, tmp_path, [sys.executable, "-m", module], "sleep 60", 2)
    assert code == 130 and list((tmp_path / "temp").iterdir()) == []
    for path in tmp_path.glob("ran-*"):
        with pytest.raises(ProcessLookupError):
            os.kill(int(path.read_text()), 0)


def test_a_closed_terminal_does_not_end_a_run_with_nohup(project, tmp_path):
    test = f"sleep 0.3; {sys.executable} play.py '{json.dumps({'notes': ALL})}'"
    assert in_a_terminal_that_closes(project, tmp_path, ["nohup", sys.executable, "-m", "bugcheck"], test, 2) == 1
    assert "NOT CHECKED: 1 of 1 (top)" in (tmp_path / "nohup.out").read_text() and list((tmp_path / "temp").iterdir()) == []


def test_no_test_runs_in_the_start_copy(project, tmp_path):
    before = "pwd >> " + str(tmp_path / "places")
    assert start(project, "--keep", before=before + "; echo changed > other.v; echo changed > new") == 1
    places = (tmp_path / "places").read_text().split()
    [kept] = (tmp_path / "temp").glob("bugcheck-start-*/start*/project")
    assert len(places) > 3 and str(kept) not in places
    assert (kept / "other.v").read_text() == "module other; endmodule\n" and not (kept / "new").exists()


@pytest.mark.parametrize("program", [cli, record])
def test_nothing_reads_the_project_after_the_start(project, tmp_path, monkeypatch, program):
    """The real project is gone as soon as the start copy is complete."""
    real = Runner.start_copy

    def start_copy(self):
        place = real(self)
        if project.exists():
            project.rename(tmp_path / "gone")
        return place

    monkeypatch.setattr(Runner, "start_copy", start_copy)
    if program is record:
        monkeypatch.setattr(record, "record_twice", lambda run, text, module: (run.run("first").passed or 1 / 0) and ({}, {}))
    assert start(project, program=program) == (1 if program is cli else 0) and not project.exists()


def test_a_design_that_git_ignores(project, capsys):
    """It is not in the first copy. But bugcheck knows its text from the same moment."""
    (project / ".gitignore").write_text("d.v\n")
    git(project, "git rm -q --cached d.v && git add . && git commit -qm 2")
    assert start(project) == 1
    printed = capsys.readouterr()
    assert "Trying again with everything" in printed.err and "NOT CHECKED: 1 of 1" in printed.out
