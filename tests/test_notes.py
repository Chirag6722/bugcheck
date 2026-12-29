"""What the good run writes down must be complete, or bugcheck must know that it is not. A lost note can hide a gap.

A small script plays the simulator, so no test here needs one. test_command.py has the same with a real simulator.
"""

import errno
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from bugcheck import cli, record, runner, verilog
from bugcheck.runner import LOST_NOTE, watch_broken_run, watch_good_run

DESIGN = "module d(input clk, output wire top);\nassign top = clk;\nendmodule\n"
# "top" is 0 first, and 1 from time 960 on. The simulation ends at 1000.
PLAY = r'''
import json, re, sys, time
from pathlib import Path
case, text = json.loads(sys.argv[1]), Path("d.v").read_text()
if case.get("locks"):  # nobody can remove a file from this folder
    Path("locked").mkdir()
    Path("locked", "file").touch()
    Path("locked").chmod(0o500)
if case.get("unused"):  # these tests use only the other file
    everywhere = "deliberate error" in Path("other.v").read_text()
    time.sleep(60 if everywhere and case["unused"] == "slowly" else 0)
    sys.exit(everywhere)
if case.get("writes"):
    Path("d.v").write_text(case["writes"])
    sys.exit()
if "deliberate error" in text:
    time.sleep(60 if case.get("slow_error") else 0)
    sys.exit("d.v: syntax error")
found = re.search(r'"([^"]*)/started"', text)
if found:
    place = Path(found[1])
    if not case.get("unseen"):
        (place / "started").touch()
    if '/has-1-0"' in text:
        for name in case["notes"]:
            (place / name).touch()
        print(case.get("print", "").replace("DESIGN", text))
        if case.get("lost"):
            sys.exit(1)
        if case.get("no_finish"):  # only our own clock is left. The real tests would have ended
            if "forever begin #(bugcheck__wait)" in text:
                sys.exit("this simulation would never end")
            (place / "idle").touch()
    else:
        (place / "wrong").touch()
        if case.get("diary"):  # what ran when. And the same break can end in another way the second time
            what = re.search(r"assign top = (.*?);", text)[1].replace(" ", "")
            with open(case["diary"], "a") as diary:
                second = f"begin {what}\n" in Path(case["diary"]).read_text()
                print("begin", what, file=diary, flush=True)
                time.sleep(0.2)
                print("end", what, file=diary, flush=True)
            if second and case.get("second"):
                sys.exit(case["second"])
        chosen = case.get("only", "") in text
        if case.get("hangs") and chosen:
            (place / "limit").touch() if case["hangs"] == "after our limit" else None
            time.sleep(60)
        limit = re.search(r"#\(64'd(\d+)\)", text)
        if limit and (int(limit[1]) < 1000 or case.get("no_finish")):
            (place / "limit").touch()
        elif case.get("fails") and chosen:
            sys.exit(case["fails"])
        elif case.get("looks") and "assign top = 0;" not in text:  # these tests only look for a wrong 1
            print("FAIL")
if case.get("hides"):
    Path(case["hides"]).chmod(0)
print("PASS")
'''
ALL = ["has-0-0", "has-1-0", "clock-1", "clock-400", "clock-950"]
WITHOUT_1 = [name for name in ALL if name != "has-1-0"]


@pytest.fixture
def run(tmp_path, capsys, monkeypatch):
    (tmp_path / "temp").mkdir(exist_ok=True)
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path / "temp"))
    project = tmp_path / "project"
    project.mkdir()
    (project / "d.v").write_text(DESIGN)
    (project / "other.v").write_text("module other; endmodule\n")
    (project / "play.py").write_text(PLAY)
    subprocess.run("git init -q && git add .", shell=True, cwd=project, check=True)

    def run(*options, hide=False, **case):
        test = f"{sys.executable} play.py '{json.dumps(case)}'"
        if hide:  # the message and the exit code of the simulation are both lost
            test = f"! grep -q 'deliberate error' d.v && {{ {test} > sim.log; ! grep -q FAIL sim.log; }}"
        code = cli.main(["--project", str(project), "--file", "d.v", "--test", test, *options])
        printed = capsys.readouterr()
        return code, printed.out, printed.err
    return run


def row(out):
    return " ".join(next(line for line in out.splitlines() if line.startswith("  top")).split())


def test_with_all_notes(run):
    code, out, _ = run(notes=ALL)
    assert code == 1 and row(out) == "top NOT CHECKED passed passed passed"
    code, out, _ = run(notes=WITHOUT_1, hide=True, looks=True)
    assert code == 0 and row(out) == "top CHECKED failed no change failed"


def test_a_lost_note_that_the_command_hides(run):
    code, out, errors = run(notes=[*WITHOUT_1, "lost"], hide=True, looks=True, lost=True)
    assert code == 2 and not out and "could not write down what it saw" in errors


def test_the_length_of_the_good_run_comes_from_the_last_note(run):
    """With a limit under 1000, every break would look stuck."""
    code, out, _ = run(notes=["has-0-0", "has-1-0", "clock-20", "clock-950", "clock-3"])
    assert code == 1 and row(out) == "top NOT CHECKED passed passed passed"


def test_a_bench_that_ends_only_because_nothing_is_left_to_do(run):
    """Our clock must not keep it alive, and its last time says nothing about the length of the tests."""
    code, out, errors = run(notes=[*ALL, "clock-3000000000000000"], no_finish=True)
    assert code == 1 and row(out) == "top NOT CHECKED passed passed passed", errors
    code, out, _ = run(notes=ALL, no_finish=True, fails="top is wrong")
    assert code == 0 and row(out) == "top CHECKED failed failed failed"


def test_our_clock_stops_long_after_every_real_test(tmp_path):
    good = watch_good_run(tmp_path, verilog.read_module(DESIGN).outputs)
    time = 0
    for _ in range(int(re.search(r"repeat \((\d+)\)", good)[1])):
        time += time // 10 + 1
    assert 10**15 < time < 2**64 / 1000  # with 1ns/1ps it still fits into 64 bits. See MOST_CLOCK_NOTES


def test_our_own_line_in_the_log_is_no_lost_note(run):
    code, out, _ = run(notes=ALL, print="%Warning: d.v:3\n 3 | DESIGN")
    assert code == 1 and row(out) == "top NOT CHECKED passed passed passed"


def test_the_message_of_a_lost_note(run):
    code, out, errors = run(notes=WITHOUT_1, print=LOST_NOTE)
    assert code == 2 and not out and "could not write down what it saw" in errors and "in a container" in errors


def test_the_lines_in_the_design(tmp_path):
    module = verilog.read_module(DESIGN)
    good, broken = watch_good_run(tmp_path, module.outputs), watch_broken_run(tmp_path, module, module.outputs[0], 800)
    assert LOST_NOTE not in good + broken and "$fatal" in good
    # The time is in the name of an empty file. A full disk can lose a line of a file, but not half of a name.
    assert f'"{tmp_path}/clock-%0d", $time' in good and "$fdisplay" not in good + broken
    # Only the good run says that a note is lost, and only where that happens
    assert good.count('/lost"') == good.count("$fatal") and "/lost" not in broken


def test_a_strange_folder_is_only_a_name(tmp_path):
    folder = tmp_path / '100% "sure"'
    good = watch_good_run(folder, verilog.read_module(DESIGN).outputs)
    assert '/100%% \\"sure\\"/clock-%0d", $time' in good and '/100% \\"sure\\"/started"' in good


@pytest.mark.parametrize("step", ["shutil.copy2", "pathlib.Path.write_text"])
def test_a_full_disk_is_no_crash(run, monkeypatch, step):
    def full(*_, **more):
        raise OSError(errno.ENOSPC, "No space left on device")
    monkeypatch.setattr(step, full)
    code, out, errors = run(notes=ALL)
    assert code == 2 and not out and "bugcheck: the disk is full" in errors and "Traceback" not in errors


@pytest.mark.parametrize("said", ["sim.vcd: No space left on device", "the test failed"])
def test_tests_that_fail_because_the_disk_is_full_noticed_nothing(run, monkeypatch, said):
    """Nothing is copied any more when it gets full, so only the tests see it. They may also say nothing about it."""
    make = tempfile.TemporaryFile

    def full(*words, dir, **more):
        if dir.name[0].isdigit() and "space" not in said:
            raise OSError(errno.ENOSPC, "No space left on device")
        return make(*words, dir=dir, **more)
    monkeypatch.setattr("tempfile.TemporaryFile", full)
    code, out, errors = run(notes=ALL, fails=said)
    assert code == 2 and not out and "bugcheck: the disk is full" in errors and "Traceback" not in errors


def test_a_full_disk_between_two_steps_is_no_crash(run, monkeypatch):
    mkdir = Path.mkdir

    def full(path, *words, **more):
        if path.name == "github":
            raise OSError(errno.ENOSPC, "No space left on device")
        return mkdir(path, *words, **more)
    monkeypatch.setattr(Path, "mkdir", full)
    code, _, errors = run(notes=ALL)
    assert code == 2 and "bugcheck: the disk is full" in errors


def test_another_error_while_copying_is_still_shown(run, monkeypatch):
    def broken(source, target):
        raise OSError(errno.EIO, "Input/output error")
    monkeypatch.setattr("shutil.copy2", broken)
    code, _, errors = run(notes=ALL)
    assert code == 3 and "Input/output error" in errors and "bugcheck itself failed" in errors


# cocotb's last table. The first two lines are from real runs with a fast clock.
TABLES = ["** TESTS=1 PASS=1 FAIL=0 SKIP=0                603.00           0.68        883.06  **",
          "** TESTS=1 PASS=1 FAIL=0 SKIP=0                603.00           0.59       1014.56  **"]
# With pytest, the time of a line is not at its start
TIMES = [f"INFO     cocotb:simulator.py:305 {time:>11}ns INFO     cocotb.regression   finds_an_error passed"
         for time in ("95.00", "3020.00")]


@pytest.mark.parametrize("good, broken", [TABLES, TIMES])
def test_other_spaces_make_no_new_error(good, broken):
    assert cli.error_lines(good) == cli.error_lines(broken) != set()


def test_a_failure_in_the_table_is_still_new():
    assert cli.error_lines(TABLES[1].replace("PASS=1 FAIL=0", "PASS=0 FAIL=1")) - cli.error_lines(TABLES[0])
    assert cli.error_lines("error: full is 1") - cli.error_lines("error:  full is 0")


# The copies. Each one can be big, so only the ones that run now may be on the disk.

@pytest.fixture
def copies(tmp_path, monkeypatch):
    """The names of the copies that are there after each run."""
    seen = []

    class Watched(cli.Runner):
        def run(self, name, *words, **more):
            result = super().run(name, *words, **more)
            seen.append((name, sorted(path.name for path in self.work.iterdir())))
            return result
    monkeypatch.setattr(cli, "Runner", Watched)
    return seen


def test_each_copy_is_removed_after_its_run(run, copies):
    code, out, _ = run(notes=ALL)
    assert code == 1 and row(out) == "top NOT CHECKED passed passed passed" and len(copies) >= 6
    for name, there in copies:
        assert name not in there and len(there) <= 1  # another one can still run


def test_with_keep_all_copies_stay(run, copies, tmp_path):
    code, _, errors = run("--keep", notes=ALL)
    assert code == 1 and copies[-1][1] == sorted(name for name, _ in copies)
    work = re.search(r"Copies and logs are in (.+)", errors)[1]
    assert all((Path(work) / name / "log").exists() and (Path(work) / name / "project" / "d.v").exists() for name, _ in copies)


def test_who_wrote_the_design_is_still_seen(run):
    """This is read from the copy after its run, so it must be taken out before the copy goes."""
    code, out, errors = run(notes=ALL, writes=DESIGN)
    assert code == 2 and not out and "the tests write d.v themselves" in errors
    code, out, errors = run(notes=ALL, unused=True)
    assert code == 1 and out.startswith("NOT USED BY THIS TEST: d.v"), errors


def test_a_copy_that_cannot_be_removed_stops_nothing(run, tmp_path):
    code, out, errors = run(notes=ALL, locks=True)
    left = list((tmp_path / "temp").rglob("locked"))
    for folder in left:
        folder.chmod(0o700)  # so that pytest can remove it
    assert left and code == 1 and row(out) == "top NOT CHECKED passed passed passed" and "Traceback" not in errors


# A mount shows a folder at a second place. If a test leaves one in its copy, the files behind it belong to the user.

PRIVATE = ["unshare", "--user", "--map-root-user", "--mount"]  # a private corner of Linux, where a mount needs no root


@pytest.fixture
def user_files(tmp_path):
    """Made-up files. The name has a space, because Linux's list of mounts writes it in another way."""
    if not shutil.which("unshare") or subprocess.run([*PRIVATE, "true"], capture_output=True).returncode:
        pytest.skip("no mount is allowed here")
    files = tmp_path / "user files"
    (files / "deep").mkdir(parents=True)
    (files / "file").write_text("mine")
    (files / "deep" / "file").write_text("mine")
    yield files
    assert sorted(path.name for path in files.rglob("*")) == ["deep", "file", "file"]


def in_private(project, code, *words):
    env = {**os.environ, "PYTHONPATH": str(Path(cli.__file__).parent.parent), "TMPDIR": str(project.parent / "temp dir")}
    (project.parent / "temp dir").mkdir()
    return subprocess.run([*PRIVATE, sys.executable, "-c", code, *map(str, words)], env=env, capture_output=True, text=True)


MAIN = "import sys; from bugcheck.{} import main; sys.exit(main())"


@pytest.mark.parametrize("program, then, options, code", [
    ("cli", "PLAY", [], 1), ("cli", "PLAY", ["--jobs", "1"], 1), ("cli", "sleep 60", ["--minutes", "0.02"], 2),
    ("cli", "kill -INT $PPID; sleep 60", [], 130), ("record", "PLAY", [], None), ("record", "kill -INT $PPID; sleep 60", [], 130)])
def test_a_mount_that_a_test_leaves_behind(run, tmp_path, user_files, program, then, options, code):
    then = then.replace("PLAY", f"{sys.executable} play.py '{json.dumps({'notes': ALL})}'")
    test = f"mkdir data && mount --bind '{user_files}' data && {{ {then}; }}"
    done = in_private(tmp_path / "project", MAIN.format(program), "--project", tmp_path / "project", "--file", "d.v",
                      "--test", test, *options)
    assert done.returncode == code or code is None, done.stderr
    assert "left a mount" in done.stderr and f"{tmp_path}/temp dir/bugcheck-" in done.stderr and "Traceback" not in done.stderr
    if code == 1:
        assert row(done.stdout) == "top NOT CHECKED passed passed passed"


RUN_TWICE = """import sys
from bugcheck.runner import Runner
runner = Runner(sys.argv[1], "d.v", sys.argv[2], 1, sys.argv[3], keep=False)
print(runner.run("good").passed, runner.run("good").passed)"""


def test_a_second_run_with_the_same_name_writes_nothing_there(run, tmp_path, user_files):
    test = f"mkdir data && mount --bind '{user_files}' data"
    done = in_private(tmp_path / "project", RUN_TWICE, tmp_path / "project", test, tmp_path / "work")
    assert done.stdout == "True True\n", done.stderr


REMOVE = """import subprocess, sys
from pathlib import Path
from bugcheck import runner
work, user, runner.sys.platform = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
(work / "deep" / "data").mkdir(parents=True)
mount = ["--bind", user] if sys.argv[3] == "linux" else ["-t", "tmpfs", "made-up"]
subprocess.run(["mount", *mount, work / "deep" / "data"], check=True)
if sys.argv[3] != "linux":
    (work / "deep" / "data" / "file").touch()
print(runner.remove(work), any((work / "deep" / "data").iterdir()))
subprocess.run(["umount", work / "deep" / "data"], check=True)
print(runner.remove(work), work.exists())"""


@pytest.mark.parametrize("name", ["work", "a b\\c\u00a0d\re"])
@pytest.mark.parametrize("system", ["linux", "darwin"])
def test_the_function_that_removes(tmp_path, run, user_files, name, system):
    done = in_private(tmp_path / "project", REMOVE, tmp_path / name, user_files, system)
    assert done.stdout == "False True\nTrue False\n", done.stderr


TINY_DISK = """import subprocess, sys
from pathlib import Path
from bugcheck.runner import CopyError, Runner
for size in ("900k", "3m"):
    work = Path(sys.argv[2], size)
    work.mkdir(parents=True)
    subprocess.run(["mount", "-t", "tmpfs", "-o", f"size={size}", "made-up", work], check=True)
    try:
        print(Runner(sys.argv[1], "d.v", "true", 1, work).run("good").passed)
    except CopyError as error:
        print(str(error)[:16])"""


def test_a_disk_with_a_little_room_is_full_too(tmp_path, run, user_files):
    """Writing can end early without an error if some of the 1 MB still fits."""
    done = in_private(tmp_path / "project", TINY_DISK, tmp_path / "project", tmp_path / "disks")
    assert done.stdout == "the disk is full\nTrue\n", done.stderr


def test_without_the_list_of_mounts_nothing_is_removed(tmp_path, monkeypatch):
    (tmp_path / "work").mkdir()
    for wrong in ("no such file", "work"):
        monkeypatch.setattr(runner, "MOUNTS", str(tmp_path / wrong))
        assert not runner.remove(tmp_path / "work") and runner.remove(tmp_path / "gone")  # this one was never there


class Clock:
    """It goes on only while bugcheck waits. So these tests give the same answer on a fast and on a slow computer."""

    def __init__(self):
        self.now, self.waits = 0.0, []

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.waits.append(seconds)
        self.now += seconds


@pytest.fixture
def clock(monkeypatch):
    """The clock of the clean-up at the end. The program before this repair had none there."""
    clock = Clock()
    monkeypatch.setattr(cli, "time", clock, raising=False)
    return clock


@pytest.fixture
def late_files(tmp_path, monkeypatch):
    """Plays a program of the tests that is just ending: while bugcheck removes the file 0, it writes the file 1, and so on up to the last one."""
    deep, unlink = tmp_path / "work" / "deep", os.unlink
    deep.mkdir(parents=True)
    (deep / "0").touch()

    def write_until(last):
        def remove_and_write(path, *args, **options):
            unlink(path, *args, **options)
            if (number := int(os.path.basename(path))) < last:
                (deep / str(number + 1)).touch()
        monkeypatch.setattr(os, "unlink", remove_and_write)
        return deep
    return write_until


@pytest.mark.parametrize("last", [1, 3])
def test_a_file_that_comes_during_the_clean_up(tmp_path, clock, late_files, capsys, last):
    late_files(last)
    cli.clean_up(tmp_path / "work")
    assert not (tmp_path / "work").exists() and len(clock.waits) == last and capsys.readouterr().err == ""


def test_a_folder_that_never_goes_away(tmp_path, clock, late_files, capsys):
    late_files(1_000_000)
    cli.clean_up(tmp_path / "work")
    assert (tmp_path / "work").exists() and capsys.readouterr().err.count("could not remove all of its folder") == 1
    assert 0.4 < sum(clock.waits) <= 0.5


def test_a_mount_that_comes_during_the_wait(tmp_path, clock, late_files, monkeypatch, capsys):
    """The second try must look for a mount too, or it removes the files behind it. Here the file 1 plays such a file."""
    deep = late_files(1_000_000)
    for module in cli, runner:
        monkeypatch.setattr(module, "may_have_mount", lambda folder: clock.waits != [])
    cli.clean_up(tmp_path / "work")
    assert [path.name for path in deep.iterdir()] == ["1"] and len(clock.waits) == 1
    assert "left a mount" in capsys.readouterr().err


def test_the_clean_up_waits_only_if_something_is_left(tmp_path, clock, monkeypatch, capsys):
    for name in "one", "two":
        (tmp_path / name / "deep").mkdir(parents=True)
        (tmp_path / name / "deep" / "file").touch()
    cli.clean_up(tmp_path / "one")
    cli.clean_up(tmp_path / "gone")
    assert not (tmp_path / "one").exists() and clock.waits == [] and capsys.readouterr().err == ""
    monkeypatch.setattr(runner, "MOUNTS", str(tmp_path / "no such file"))
    cli.clean_up(tmp_path / "two")
    assert (tmp_path / "two" / "deep" / "file").exists() and clock.waits == [] and "left a mount" in capsys.readouterr().err


def test_after_a_single_run_nothing_waits(tmp_path, clock, late_files, monkeypatch):
    """There the time of --minutes goes on. If each run took longer, a check could end without an answer."""
    late_files(1_000_000)
    monkeypatch.setattr(runner, "time", clock)
    assert not runner.remove(tmp_path / "work") and clock.waits == []


def test_only_one_function_removes_folders():
    source = Path(cli.__file__).parent
    found = [path.name for path in source.rglob("*.py") for line in path.read_text().splitlines()
             if re.search(r"rmtree|removedirs|rmdir|TemporaryDirectory|\brm -r", line)]
    assert found == ["runner.py"]


@pytest.mark.parametrize("name", ["d.v", "."])
def test_a_design_that_the_test_made_unreadable_is_no_crash(tmp_path, run, name):
    code, out, errors = run(notes=ALL, hides=name)
    for folder in (tmp_path / "temp").rglob("project"):
        folder.chmod(0o700)
    assert code == 1 and row(out) == "top NOT CHECKED passed passed passed", errors


@pytest.mark.parametrize("program, code", [(cli, 4), (record, 2)])  # the recorder has only one code for all of this
def test_a_temporary_folder_inside_the_project_is_refused(tmp_path, run, monkeypatch, capsys, program, code):
    """bugcheck would copy its own copies, and the tests in a copy could find the good design around it."""
    (tmp_path / "project" / "temp").mkdir()
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path / "project" / "temp"))
    with pytest.raises(SystemExit) as end:
        program.main(["--project", str(tmp_path / "project"), "--file", "d.v", "--test", "true"])
    assert end.value.code == code and "TMPDIR" in capsys.readouterr().err and not list((tmp_path / "project" / "temp").iterdir())
