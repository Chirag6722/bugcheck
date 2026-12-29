"""Tests for --json. No simulator starts here: a made-up runner says what the tests of a project did."""

import os
import re
import signal
import subprocess

import pytest

from bugcheck import cli, report_page, saved, verilog
from bugcheck.runner import DELIBERATE_ERROR, CopyError, Result, Runner

DESIGN = """module d(input clk, output reg [3:0] q, output wire top, half, stuck, flat, inout pad);
endmodule
"""
# What the tests do with each break. For "strange" the output was never wrong, so there is no answer.
DID = {
    "q": ["failed", "failed", "failed"], "top": ["passed", "passed", "passed"], "half": ["passed", "failed", "strange"],
    "stuck": ["did not end"] * 3, "flat": ["passed", "no change", "passed"],
}
RUNS = sum({"no change": 0, "passed": 2}.get(did, 1) for each in DID.values() for did in each)  # a miss runs twice
WANTED = [
    ("q", "CHECKED", DID["q"], ""),
    ("top", "NOT CHECKED", DID["top"], ""),
    ("half", "PARTLY CHECKED", ["passed", "failed", "can't tell"], "the output was never wrong in that run"),
    ("stuck", "CHECKED?", DID["stuck"], ""),
    ("flat", "NOT CHECKED", DID["flat"], ""),
    ("pad", "CAN'T TELL", ["-", "-", "-"], "it works in both directions (inout)"),
]


class MadeUp(Runner):
    """Answers at once, and never starts a test command."""

    good = True
    uses_file = True
    problem = None  # raised while the outputs are broken
    good_at_the_end = True

    def run(self, name, text=None, seconds=None, error_everywhere=False, recorded=False, seed=None):
        outputs = list(DID)
        if name in ("good", "harmless", "good-alone"):
            notes = {"started"} | {f"has-{bit}-{number}" for number in range(len(outputs)) for bit in (0, 1)}
            notes.discard(f"has-1-{outputs.index('flat')}")  # it is always 0
            return Result(self.good, False, notes if self.uses_file else set(), 0.1, 10, "")
        if name == "good-again":  # it comes when all breaks are ready
            assert text is None and self.broken == RUNS
            return Result(self.good_at_the_end, False, {"started"}, 0.1, 10, "the last line")
        if "unreadable" in name:
            # bugcheck looks if the error is really in the copy
            return Result(not self.uses_file and not error_everywhere, False, set(), 0.1, 0, "", DELIBERATE_ERROR.encode())
        if self.problem:
            raise self.problem
        self.broken = getattr(self, "broken", 0) + 1
        output, how = re.fullmatch(r"\d+-(\w+?)-(flipped|stuck-at-0|stuck-at-1)(?:-once-more)?", name).groups()
        did = DID[output][["flipped", "stuck-at-0", "stuck-at-1"].index(how)]
        notes = {"started"} if did == "strange" else {"started", "wrong"}
        return Result(did in ("passed", "strange"), did == "did not end", notes, 0.1, 10, "")


@pytest.fixture(autouse=True)
def no_simulator(monkeypatch, tmp_path):
    monkeypatch.setattr(cli, "Runner", MadeUp)
    (tmp_path / "temp").mkdir()
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path / "temp"))
    before = signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGTERM)
    yield
    signal.signal(signal.SIGINT, before[0])
    signal.signal(signal.SIGTERM, before[1])


@pytest.fixture
def project(tmp_path):
    folder = tmp_path / "small"
    (folder / "rtl").mkdir(parents=True)
    (folder / "rtl" / "d.v").write_text(DESIGN)
    return folder


def run(project, *more):
    return cli.main(["--project", str(project), "--file", "rtl/d.v", "--test", "make test", *map(str, more)])


def left_over(tmp_path):
    return sorted(path.name for path in tmp_path.iterdir() if path.name not in ("small", "temp"))


def test_file_has_exactly_what_bugcheck_decided(project, tmp_path, capsys):
    target = tmp_path / "results.json"
    assert run(project, "--json", target, "--seed", 7) == 1
    data = report_page.read(target)
    design, = data["designs"]
    assert (design["file"], design["module"], design["test"]) == ("rtl/d.v", "d", "make test")
    assert [(output["name"], output["result"], [output["breaks"][how] for how in verilog.BREAKS], output.get("reason", ""))
            for output in design["outputs"]] == WANTED
    assert "label" not in data  # only a person writes one
    assert data["run"]["rules"] == 4
    assert data["project"]["name"] == "small" and data["run"]["seed"] == 7 and "simulator" not in data["run"]
    assert re.fullmatch(r"\d{4}-\d\d-\d\d", data["run"]["date"])
    assert f"Saved the results in {target}" in capsys.readouterr().err
    assert left_over(tmp_path) == ["results.json"]


def test_saved_file_and_screen_and_page_say_the_same(project, tmp_path, capsys):
    source, page = tmp_path / "results.json", tmp_path / "page.html"
    run(project, "--json", source)
    screen = [re.split(r"\s{2,}", line.strip()) for line in capsys.readouterr().out.splitlines() if line.startswith("  ")][1:]
    assert report_page.main([str(source), str(page)]) == 0
    html = page.read_text(encoding="utf-8").replace("&#x27;", "'")
    assert len(screen) == len(WANTED)
    for name, result, *did in screen:
        row = re.search(rf"<tr><th scope=\"row\"><code>{name}</code>(.*?)</tr>", html, re.S)[1]
        assert f"</i> {result}</span>" in row and re.findall(r"<td.*?>(.*?)</td>", row) == [report_page.DID[each][0] for each in did[:3]]
        assert all(remark in html for remark in did[3:])
    assert "<h1>3 of 6 outputs can be wrong, and the tests still pass.</h1>" in html and "<dt>Simulator</dt>" not in html


def test_screen_and_exit_code_stay_the_same(project, tmp_path, capsys):
    plain = run(project), capsys.readouterr()
    saving = run(project, "--json", tmp_path / "results.json"), capsys.readouterr()
    assert saving[0] == plain[0] and saving[1].out == plain[1].out
    assert "aved" not in plain[1].err  # nothing new without the option
    # The copies run side by side, so the order of the progress lines can differ.
    assert sorted(saving[1].err.splitlines()[:-1]) == sorted(plain[1].err.splitlines())


def test_breaks_and_results_have_the_same_names_everywhere():
    assert tuple(verilog.BREAKS) == report_page.BREAKS
    assert {cli.PASSED, cli.FAILED, cli.NO_END, cli.STUCK, cli.NO_CHANGE, cli.UNCLEAR, cli.PIN, "-"} == set(report_page.DID)
    judged = {cli.judge(did) for did in ([cli.PASSED], [cli.FAILED], [cli.PASSED, cli.NO_END], [cli.NO_END], [cli.PIN], [cli.UNCLEAR])}
    assert judged == set(report_page.RESULTS)


@pytest.mark.parametrize("change, code, ending, reason", [
    ({"good": False}, 2, "no answer", "the tests fail on a copy of the unchanged design. A test, the command or the design itself can be wrong. First find out which one."),
    ({"uses_file": False}, 1, "not used", "bugcheck put a deliberate error in rtl/d.v, and this test command still passed."),
    ({"problem": CopyError("a made-up problem")}, 2, "no answer", "a made-up problem"),
    ({"good_at_the_end": False}, 2, "no answer", "at the end, the tests failed on the good design too."),
    ({"problem": KeyboardInterrupt()}, 130, "stopped", "something stopped it before the end"),
    ({"problem": RuntimeError("a bug in bugcheck")}, 3, "failed", "bugcheck itself failed"),
], ids=["the good design fails", "the file is not used", "an error half way", "the last good run fails", "stopped half way", "a crash half way"])
def test_without_results_the_file_says_why(project, tmp_path, capsys, monkeypatch, change, code, ending, reason):
    for name, value in change.items():
        monkeypatch.setattr(MadeUp, name, value)
    target = tmp_path / "results.json"
    assert run(project, "--json", target) == code
    printed = capsys.readouterr()
    assert left_over(tmp_path) == ["results.json"] and "No results were saved" in printed.err
    assert printed.out.startswith("NOT USED BY THIS TEST") == (code == 1)
    data = report_page.read_ending(target)
    assert data["ending"] == ending and reason in data["reason"]
    assert (data["file"], data["test"], data["project"]["name"]) == ("rtl/d.v", "make test", "small")
    assert report_page.main([str(target), str(tmp_path / "page.html")]) == 2  # nobody can take it for results
    assert "there are no results in this file" in capsys.readouterr().err and not (tmp_path / "page.html").exists()


@pytest.mark.parametrize("words, reason", [(["--file", "rtl/x.v"], "there is no file rtl/x.v"), (["--module", "x"], "no module x")])
def test_a_wrong_setup_is_in_the_file(project, tmp_path, words, reason):
    assert run(project, "--json", tmp_path / "results.json", *words) == 4
    data = report_page.read_ending(tmp_path / "results.json")
    assert data["ending"] == "wrong setup" and reason in data["reason"]


def test_too_late_is_in_the_file(project, tmp_path, monkeypatch):
    def slow(self, *_, **__):
        while not self.stopped:
            pass
        raise KeyboardInterrupt

    monkeypatch.setattr(MadeUp, "run", slow)
    assert run(project, "--json", tmp_path / "results.json", "--minutes", "0.002") == 2
    data = report_page.read_ending(tmp_path / "results.json")
    assert (data["ending"], data["reason"]) == ("no answer", "it was not finished after 0.002 minutes")


def test_no_results_after_a_crash(project, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(MadeUp, "problem", RuntimeError("a bug in bugcheck"))
    assert run(project, "--json", tmp_path / "results.json") == 3
    printed = capsys.readouterr().err
    assert "No results were saved" in printed
    assert "RuntimeError: a bug in bugcheck" in printed


@pytest.mark.parametrize("error, code", [(OSError("the disk is full"), 2), (KeyboardInterrupt(), 130)])
def test_no_half_finished_file(project, tmp_path, monkeypatch, capsys, error, code):
    tried = []

    def open_half(path, *words, **more):
        file = open(path, *words, **more)
        write = file.write

        def write_half(text):
            write(text[:len(text) // 2])
            file.flush()
            tried.append(left_over(tmp_path))
            raise error
        file.write = write_half
        return file

    monkeypatch.setattr(saved, "open", open_half, raising=False)
    assert run(project, "--json", tmp_path / "results.json") == code
    printed = capsys.readouterr()
    assert tried == [[f"results.json.{os.getpid()}.part"]] * 2  # the results, and then why there are none. Only this name is ever half finished
    assert left_over(tmp_path) == [] and "No results were saved" in printed.err and "CAN'T TELL: 1 of 6" in printed.out


@pytest.mark.parametrize("link", [False, True])
def test_a_file_that_has_the_name_of_our_unfinished_file_stays(project, tmp_path, capsys, link):
    mine, part = tmp_path / "mine", tmp_path / f"results.json.{os.getpid()}.part"
    mine.write_text("mine")
    part.symlink_to(mine) if link else part.write_text("mine")
    assert run(project, "--json", tmp_path / "results.json") == cli.NO_ANSWER
    assert mine.read_text() == part.read_text() == "mine" and part.is_symlink() == link
    assert not (tmp_path / "results.json").exists() and "could not be saved" in capsys.readouterr().err


@pytest.mark.parametrize("rows", [
    [("q", "MAYBE", ["passed"] * 3, "")], [("q", "CHECKED", ["passed", "ok", "passed"], "")],
    [("q", "CAN'T TELL", ["can't tell"] * 3, "")], [],
], ids=["unknown result", "unknown break", "no reason", "no outputs"])
def test_results_that_the_page_cannot_show_are_not_saved(project, tmp_path, rows):
    with pytest.raises(report_page.BadFile):
        saved.save(tmp_path / "results.json", saved.about(project, "rtl/d.v", 1), "rtl/d.v", "d", "make", verilog.BREAKS, rows)
    assert left_over(tmp_path) == []


def test_a_missing_break_is_not_saved(project, tmp_path):
    with pytest.raises(ValueError):
        saved.save(tmp_path / "results.json", saved.about(project, "rtl/d.v", 1), "rtl/d.v", "d", "make", verilog.BREAKS,
                   [("q", "CHECKED", ["failed", "failed"], "")])
    assert left_over(tmp_path) == []


def test_older_results_are_never_overwritten(project, tmp_path, capsys):
    target = tmp_path / "results.json"
    target.write_text("older results")
    with pytest.raises(SystemExit) as stop:
        run(project, "--json", target)
    assert stop.value.code == 4 and "already there" in capsys.readouterr().err
    with pytest.raises(FileExistsError):  # it can also appear during the run
        saved.save(target, saved.about(project, "rtl/d.v", 1), "rtl/d.v", "d", "make", verilog.BREAKS, WANTED)
    assert target.read_text() == "older results" and left_over(tmp_path) == ["results.json"]


@pytest.mark.parametrize("more, message", [
    (["--json", "{project}/results.json"], "outside the project"),
    (["--json", "{project}/../small/rtl/new.json"], "outside the project"),
    (["--json", "{project}/../missing/results.json"], "cannot write in the folder"),
    (["--json", "{project}/../results.json", "--used-only"], "--used-only does not find that out"),
])
def test_wrong_use_stops_before_the_long_run(project, tmp_path, capsys, monkeypatch, more, message):
    monkeypatch.setattr(MadeUp, "run", lambda *_, **__: pytest.fail("it started a run"))
    with pytest.raises(SystemExit) as stop:
        run(project, *(word.format(project=project) for word in more))
    assert stop.value.code == 4 and message in capsys.readouterr().err
    assert left_over(tmp_path) == [] and [path.name for path in project.rglob("*")] == ["rtl", "d.v"]


def test_versions(project, tmp_path):
    def git(*command):
        identity = ["-c", "user.name=test", "-c", "user.email=test@localhost", "-c", "commit.gpgsign=false"]
        done = subprocess.run(["git", *identity, *command], cwd=project, check=True, capture_output=True, text=True)
        return done.stdout.strip()

    unknown = "unknown, because git does not know this file"
    assert saved.version(project, "rtl/d.v") == unknown
    git("init", "-q")
    assert saved.version(project, "rtl/d.v") == unknown
    git("add", ".")
    assert saved.version(project, "rtl/d.v") == "unknown, because nothing is committed yet"
    git("commit", "-q", "-m", "first")
    commit = git("rev-parse", "HEAD")
    assert len(commit) >= 40 and saved.version(project, "rtl/d.v") == commit
    (project / "new.v").write_text("")
    index = (project / ".git" / "index").stat().st_mtime_ns
    assert saved.version(project, "rtl/d.v") == f"{commit}, with changes that are not committed"
    assert saved.version(project, "new.v") == unknown  # like bugcheck installed inside someone's project
    os.utime(project / "rtl" / "d.v")
    saved.version(project, "rtl/d.v")
    assert (project / ".git" / "index").stat().st_mtime_ns == index  # it only looks


CHANGED = ", with changes that are not committed"
NOT_ASKED = "unknown, because git could not look for changes that are not committed"


@pytest.fixture
def chip(tmp_path):
    """A project folder inside a bigger git folder, with a part (submodule) of its own. Everything is committed."""
    folder = tmp_path / "all" / "chip"
    (folder / "rtl").mkdir(parents=True)
    (folder / "lib").mkdir()
    (folder / "rtl" / "d.v").write_text(DESIGN)
    (folder / "lib" / "part.v").write_text("")
    (folder.parent / ".gitmodules").write_text('[submodule "part"]\n path = chip/lib\n url = ./nowhere\n ignore = all\n')
    for where in (folder / "lib", folder.parent):
        commit_all(where, "init", "-q")
    return folder


def commit_all(where, *first):
    identity = ["-c", "user.name=test", "-c", "user.email=test@localhost", "-c", "commit.gpgsign=false"]
    for command in (first, ["add", "."], ["commit", "-q", "-m", "all"]):
        if command:
            subprocess.run(["git", *identity, *command], cwd=where, check=True, capture_output=True)


def clean_version(folder):
    """The version, which must be one exact commit."""
    version = saved.version(folder, "rtl/d.v")
    assert re.fullmatch("[0-9a-f]{40,64}", version)
    return version


# Each of these was called a clean commit

def test_a_git_setting_cannot_hide_a_new_test_bench(chip):
    subprocess.run(["git", "config", "status.showUntrackedFiles", "no"], cwd=chip, check=True)
    commit = clean_version(chip)
    (chip / "tb.v").write_text("")
    assert saved.version(chip, "rtl/d.v") == commit + CHANGED


@pytest.mark.parametrize("name", ["part.v", "new.v"])
def test_a_git_setting_cannot_hide_a_change_in_a_submodule(chip, name):
    subprocess.run(["git", "config", "status.showUntrackedFiles", "no"], cwd=chip / "lib", check=True)
    commit = clean_version(chip)  # .gitmodules says "ignore = all"
    (chip / "lib" / name).write_text("// changed\n")
    assert saved.version(chip, "rtl/d.v") == commit + CHANGED


def test_an_error_of_git_is_not_a_clean_commit(chip):
    settings = chip.parent / ".gitmodules"  # with "ignore = all", an older bugcheck did not even get the error
    settings.write_text(settings.read_text().replace(" ignore = all\n", ""))
    commit_all(chip.parent)
    clean_version(chip)
    (chip / "lib" / ".git").rename(chip.parent.parent / "away")
    (chip / "lib" / ".git").write_text("gitdir: ../nowhere\n")
    (chip / "rtl" / "d.v").write_text("// changed\n" + DESIGN)
    assert saved.version(chip, "rtl/d.v") == NOT_ASKED


def test_a_submodule_that_somebody_unpacked_by_hand(chip):
    (chip / "lib" / ".git").rename(chip.parent.parent / "away")
    assert saved.version(chip, "rtl/d.v") == "unknown, because a submodule has files, but git does not know from which commit"
    (chip / "lib" / "part.v").unlink()
    clean_version(chip)  # an empty folder: the user never loaded this submodule, so the tests do not use it


def test_a_design_file_that_is_a_link(chip, tmp_path):
    design, shared = chip / "rtl" / "d.v", chip.parent / "shared.v"
    design.rename(shared)
    design.symlink_to("../../shared.v")
    commit_all(chip.parent)
    commit = clean_version(chip)
    shared.write_text("// changed\n" + DESIGN)
    assert saved.version(chip, "rtl/d.v") == commit + CHANGED
    design.unlink()
    design.symlink_to(tmp_path / "outside.v")
    (tmp_path / "outside.v").write_text(DESIGN)
    commit_all(chip.parent)
    assert saved.version(chip, "rtl/d.v") == "unknown, because the design file is a link to a file that this git does not know"


def test_a_change_beside_the_project_folder_does_not_count(chip):
    commit = clean_version(chip)
    (chip.parent / "another.v").write_text("")
    assert saved.version(chip, "rtl/d.v") == commit


def test_version_without_git(project, monkeypatch):
    monkeypatch.setenv("PATH", "")
    assert saved.version(project, "rtl/d.v") == "unknown, because git is not installed"


def test_letters_that_are_not_utf8(project, tmp_path):
    target = tmp_path / "results.json"
    assert run(project, "--json", target, "--test", "make \udcff é") == 1
    assert report_page.read(target)["designs"][0]["test"] == "make ? é"
    assert report_page.main([str(target), str(tmp_path / "page.html")]) == 0
