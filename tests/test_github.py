"""The GitHub check, started exactly like action.yml starts it. A small script says what the tests do.

Only the tests with "real_fifo" or "real_example" in their name need a simulator. test_container.py has one more.
"""

import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from bugcheck import github, report_page, saved, verilog

ROOT = Path(__file__).parent.parent
ACTION = (ROOT / "action.yml").read_text()
EXAMPLE = ROOT / "docs" / "github-check-example.md"
SETUP = ROOT / "docs" / "github-check-setup.md"
WORKFLOWS = ROOT / ".github" / "workflows"
OWN = (WORKFLOWS / "bugcheck.yml").read_text()  # our own check of friend/example, on GitHub
OWN_INPUTS = dict(re.findall(r"^          (\w+): (.*)$", re.split(r"uses: \S+/bugcheck@.*\n", OWN)[1], re.M))
FIFO = ROOT / "tests" / "projects" / "fifo"

DESIGN = "module d(input clk, output reg q, output wire top, output wire half);\nendmodule\n"
# Stands in for a simulator and the tests. It writes the notes that the edited design would write.
STAND_IN = """import pathlib, re, sys
text = pathlib.Path("d.v").read_text()
if text.startswith(") this is a deliberate error"):
    sys.exit(0 if "blind" in sys.argv else 1)
if "fails" in sys.argv:
    print("::error::made-up\\n<b>q | is wrong</b> `x` [a](http://example.com)\\n\\nlast line")
    sys.exit(1)
notes = [pathlib.Path(path) for path in re.findall(r'\\$fopen\\("([^"]+)"', text)]
for path in notes:
    if path.name not in ("limit", "lost") and not path.name.startswith("unknown"):  # these outputs have only one bit
        path.write_text("")
name = notes[0].parent.name if notes else ""
print("::error::a line that GitHub must not obey")
missed = name.startswith("1-") or name.startswith("2-half-stuck-at-1")
if re.match(r"\\d-", name) and not missed and "all" not in sys.argv:
    sys.exit(1)
"""
ONLY_INSIDE = "the tests pass if only the pin is wrong. If the design uses the wrong value too, a test fails"
FIFO_ROWS = [
    ("dout", "CHECKED", ["failed"] * 3, ""),
    ("full", "PIN NOT CHECKED", ["pin missed"] * 3, ONLY_INSIDE),
    ("empty", "PIN NOT CHECKED", ["pin missed"] * 3, ONLY_INSIDE),
    ("nearly_full", "NOT CHECKED", ["passed"] * 3, ""),
    ("count", "CHECKED", ["failed"] * 3, ""),
]


@pytest.fixture
def project(tmp_path):
    folder = tmp_path / "small"
    folder.mkdir()
    (folder / "d.v").write_text(DESIGN)
    (folder / "stand_in.py").write_text(STAND_IN)
    (tmp_path / "temp").mkdir()
    yield folder
    assert list((tmp_path / "temp").iterdir()) == [], "something is left over"


def environment(project, **inputs):
    """What GitHub gives to the step, by our action.yml."""
    part = ACTION.split("\ninputs:\n")[1].split("\nruns:\n")[0]
    given = {each[0]: (re.findall(r'^    default: "(.*)"$', each[1], re.M) or [""])[0]
             for each in re.findall(r"^  (\w+):\n((?:    .*(?:\n|$))+)", part, re.M)}
    assert list(given) == ["file", "test", "module", "minutes", "comment"]
    given.update({"file": "d.v", "test": f"{shlex.quote(sys.executable)} stand_in.py"})
    given.update(inputs)
    names = dict(re.findall(r"^        (\w+): \$\{\{ inputs\.(\w+) \}\}$", ACTION, re.M))
    assert sorted(names.values()) == sorted(given)
    keep = {name: value for name, value in os.environ.items() if not name.startswith("GITHUB_") and name != "PYTHONPATH"}
    return {**keep, **{name: given[wanted] for name, wanted in names.items()}, "GITHUB_ACTION_PATH": str(ROOT),
            "GITHUB_WORKSPACE": str(project),
            "GITHUB_STEP_SUMMARY": str(project.parent / "summary.md"), "TMPDIR": str(project.parent / "temp"),
            "PATH": f"{Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}", "PYTHONDONTWRITEBYTECODE": "1"}


COMMAND = ["bash", "-e", "-c", re.search(r"^      run: (.*)$", ACTION, re.M)[1]]


def check(project, more=None, **inputs):
    """Returns the exit code, the summary and the log."""
    page = project.parent / "summary.md"
    page.unlink(missing_ok=True)
    before = {path: path.read_bytes() for path in project.rglob("*") if path.is_file()}
    done = subprocess.run(COMMAND, cwd=project, env={**environment(project, **inputs), **(more or {})}, text=True,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=600)
    assert {path: path.read_bytes() for path in project.rglob("*") if path.is_file()} == before
    return done.returncode, plain(page.read_text()), done.stdout


def plain(summary):
    """The summary as a person sees it, only without the signs that become a table or bold letters."""
    return re.sub(r"</?code>", "`", re.sub(r"&#(\d+);", lambda sign: chr(int(sign[1])), summary))


def test_the_setup_page_fits_the_action():
    """Only GitHub can say if it accepts this file. But the names, the limits and the words must be the ones we have."""
    page = SETUP.read_text()
    example, = re.findall(r"```yaml\n(.*?)```", page, re.S)
    wanted = dict(re.findall(r"^  (\w+):\n    description: .*\n    (required: true|default: .*)$", ACTION, re.M))
    given = dict(re.findall(r"^          (\w+): (.*)$", example.split("uses: Chirag6722/bugcheck@FULL_COMMIT\n")[1], re.M))
    assert len(wanted) == 5 and {name for name, how in wanted.items() if how == "required: true"} <= given.keys() <= wanted.keys()
    assert (FIFO / given["file"]).is_file() and (FIFO / given["test"].split()[-1]).is_dir()
    assert int(re.search(r"timeout-minutes: (\d+)", example)[1]) > int(given["minutes"]) + github.SPARE_SECONDS / 60
    assert re.search(r"^permissions:\n  contents: read\njobs:$", example, re.M) and "persist-credentials: false" in example
    assert "pull_request" not in example and "secrets" not in example and "\t" not in example
    assert set(re.findall(r"uses: \S+@(\S+)", example)) == {"FULL_COMMIT"}
    table = page.split("| Word | Meaning |")[1].split("\n\n")[0]
    assert set(re.findall(r"^\| (.+?) \|", table, re.M)) == set(github.WORDS.values())
    assert set(re.findall(r"^\| `(\w+)` \|", page, re.M)) == {*wanted, "FULL_COMMIT"} - {"comment"}
    # Until we have tried the comment on GitHub, no page speaks about it, and the input says so
    assert ACTION.split("\n  comment:\n    description: ")[1].startswith("Not tried on GitHub yet, please leave it out.") and "comment:" not in page
    assert "We have tried this on GitHub only once" in page.split("\n## ")[0]  # this must be changed when it is not true any more


def test_our_own_workflow_can_only_read():
    lines = [line for line in OWN.splitlines() if not line.startswith("#")]
    assert lines[:5] == ["name: bugcheck", "on: workflow_dispatch", "permissions:", "  contents: read", "jobs:"]
    text = "\n".join(lines)
    assert text.count("permissions") == 1 and "write" not in text and "secrets" not in text and "${{" not in text and "\t" not in text
    steps = re.findall(r"uses: \S+?/(\S+?)@(\S+)", text)
    assert [name for name, _ in steps] == ["checkout", "bugcheck"] and all(re.fullmatch("[0-9a-f]{40}", commit) for _, commit in steps)
    assert f"checkout@{steps[0][1]} #" in (WORKFLOWS / "pages.yml").read_text() and "persist-credentials: false" in text
    assert OWN_INPUTS.keys() == {"file", "test", "minutes"} and (ROOT / OWN_INPUTS["file"]).is_file()
    assert int(re.search(r"timeout-minutes: (\d+)", text)[1]) > int(OWN_INPUTS["minutes"]) + github.SPARE_SECONDS / 60


def test_our_own_workflow_with_the_real_example(tmp_path):
    """The same step as on GitHub, with the inputs of the file. So we know the right summary before it runs there."""
    shutil.copytree(ROOT / "friend", tmp_path / "project" / "friend")
    (tmp_path / "temp").mkdir()
    code, page, log = check(tmp_path / "project", **OWN_INPUTS)
    assert code == 0 and page.startswith("## bugcheck: 1 noticed, 1 partly noticed, 1 not noticed\n")
    assert [line for line in page.splitlines() if line.startswith("| `")] == [
        "| `busy` | **not noticed by this command** | bugcheck changed it, and the command still passed: flipped, stuck at 0, stuck at 1 |",
        "| `count` | **partly noticed by this command** | bugcheck changed it, and the command still passed: flipped, stuck at 1. "
        "The command failed, as it should: stuck at 0 |",
        "| `done` | noticed | The command failed, as it should: flipped, stuck at 0, stuck at 1 |"]
    assert "bugcheck: 1 noticed, 1 partly noticed, 1 not noticed. See the summary of this run.\n" in log
    assert list((tmp_path / "temp").iterdir()) == []


def test_results(project):
    code, page, log = check(project)
    assert code == 0 and page.startswith("## bugcheck: 1 noticed, 1 partly noticed, 1 not noticed\n")
    rows = [line for line in page.splitlines() if line.startswith("| `")]
    assert rows == [
        "| `top` | **not noticed by this command** | bugcheck changed it, and the command still passed: flipped, stuck at 0, stuck at 1 |",
        "| `half` | **partly noticed by this command** | bugcheck changed it, and the command still passed: stuck at 1. "
        "The command failed, as it should: flipped, stuck at 0 |",
        "| `q` | noticed | The command failed, as it should: flipped, stuck at 0, stuck at 1 |"]
    assert "NOT CHECKED" not in page and "wrong" not in page
    assert page.index("Other tests of this project may notice more") < page.index("| Output |")
    assert "\nThis can be older than this change. bugcheck did not compare.\n" in page and "gap" not in page


def test_command_that_never_fails_because_of_a_break_gets_a_hint(project):
    code, page, _ = check(project, test=f"{shlex.quote(sys.executable)} stand_in.py all")
    assert code == 0 and page.startswith("## bugcheck: 3 not noticed\n")
    assert page.index("First check your test command") < page.index("| Output |")


def test_not_used_is_an_answer_and_no_crash(project):
    (project / "other.v").write_text("module other; endmodule\n")
    subprocess.run("git init -q && git add .", shell=True, cwd=project, check=True)  # or it could be an old build
    test = "! grep -q 'deliberate error' other.v"  # it reads only the other file
    code, page, _ = check(project, test=test)
    assert code == 0 and page.startswith("## bugcheck: this command passes with a deliberate error in the design file\n")
    # It cannot know which of the two it is
    assert "bugcheck put a deliberate error into `d.v`, and the command " in page
    assert "Either it does not use this file, or it hides the failure." in page
    assert "no answer" not in page and "cannot notice" not in page


def test_a_design_that_is_read_through_the_workspace(project):
    (project / "other.v").write_text("module other; endmodule\n")
    subprocess.run("git init -q && git add .", shell=True, cwd=project, check=True)
    quiet = "! grep -q 'deliberate error'"
    _, page, _ = check(project, test=f'{quiet} "$GITHUB_WORKSPACE/d.v" && {quiet} other.v')
    assert page.startswith("## bugcheck: no answer\n")  # these tests use the file, but they never simulate it


def test_several_lines_are_never_run(project):
    """The shell would only look at the last line, but on GitHub people expect that the first error counts."""
    test = f"{shlex.quote(sys.executable)} stand_in.py"
    code, page, _ = check(project, test=f"{test}\n{test} all")
    assert code == 1 and page.startswith("## bugcheck could not start\n")
    assert "The input `test` has several lines. Write one command, or put the lines in a script." in page
    code, page, _ = check(project, test=f"{test}\n")  # one line, as "test: |" gives it
    assert code == 0 and page.startswith("## bugcheck: 1 noticed")


def test_tests_that_fail_without_a_break(project):
    code, page, _ = check(project, test=f"{shlex.quote(sys.executable)} stand_in.py fails")
    assert code == 0 and page.startswith("## bugcheck: no answer\n") and "This says nothing about your tests." in page
    raw = (project.parent / "summary.md").read_text()
    assert "&lt;b&gt;q | is wrong&lt;/b&gt;" in raw and "<b>" not in raw  # inside <pre>, only < and & mean something


def test_slow_tests(project):
    marker, began = f"sleep 64.{os.getpid()}", time.monotonic()
    code, page, _ = check(project, test=marker, minutes="0.02")
    assert code == 0 and page.startswith("## bugcheck: no answer\n") and "not finished after 0.02 minutes" in page
    assert time.monotonic() - began < 20
    assert subprocess.run(["pgrep", "-f", f"^{marker}"], capture_output=True).returncode == 1


@pytest.mark.parametrize("how", [signal.SIGINT, signal.SIGTERM])
def test_a_cancelled_run(project, how):
    marker = f"sleep 65.{os.getpid()}"
    process = subprocess.Popen(COMMAND, cwd=project, env=environment(project, test=marker), stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL)
    while subprocess.run(["pgrep", "-f", f"^{marker}"], capture_output=True).returncode:
        time.sleep(0.05)
    process.send_signal(how)
    assert process.wait(timeout=10) == 0
    assert (project.parent / "summary.md").read_text().startswith("## bugcheck: no answer\n")
    assert subprocess.run(["pgrep", "-f", f"^{marker}"], capture_output=True).returncode == 1


@pytest.mark.parametrize("inputs, message", [
    ({"file": "rtl/fifo.v"}, "there is no file rtl/fifo.v"), ({"file": ""}, "The input `file` is missing"),
    ({"test": " "}, "The input `test` is missing"), ({"module": "x"}, "there is no module x"),
    ({"file": "../small/d.v"}, "inside the project folder"), ({"file": "--help"}, "there is no file --help"),
    ({"minutes": "soon"}, "The input `minutes` must be a number above 0, and not `soon`"), ({"minutes": "0"}, "above 0"),
])
def test_only_a_wrong_setup_is_red(project, inputs, message):
    code, page, _ = check(project, **inputs)
    assert code == 1 and page.startswith("## bugcheck could not start\n") and message in page
    assert "Change it in the workflow file" in page and "This says nothing about your tests." in page


def test_a_project_with_its_own_json_file(project):
    """Without -I, Python loads this file instead of its own."""
    for name in "json.py", "re.py", "bugcheck.py":
        (project / name).write_text("raise SystemExit(1)\n")
    test = f"{shlex.quote(sys.executable)} -I stand_in.py"
    code, page, _ = check(project, test=test, more={"PYTHONPATH": str(project)})
    assert code == 0 and page.startswith("## bugcheck: 1 noticed")


def test_the_tests_keep_their_python_path(project):
    code, page, _ = check(project, test='test "$PYTHONPATH" = kept && exit 7; exit 8', more={"PYTHONPATH": "kept"})
    assert code == 0 and "the tests fail on a copy" in page


def test_the_tests_cannot_write_into_the_summary(project):
    test = f'echo FAILED >> "$GITHUB_STEP_SUMMARY"; {shlex.quote(sys.executable)} stand_in.py'
    code, page, _ = check(project, test=test)
    assert code == 0 and page.startswith("## bugcheck: 1 noticed") and "\nFAILED" not in page


def test_github_does_not_obey_what_is_printed(project):
    test = f"{shlex.quote(sys.executable)} stand_in.py fails"
    logs = [check(project, test=test)[2] for _ in range(2)]
    words = []
    for log in logs:
        word = re.match(r"::stop-commands::(\w{32})\n", log)[1]
        assert log.count(word) == 2 and log.index("::error::made-up") < log.index(f"\n::{word}::\n")
        assert "::" not in log.split(f"\n::{word}::\n")[1]
        words.append(word)
    assert words[0] != words[1]


def test_without_a_summary_file_it_prints(project):
    done = subprocess.run(COMMAND, cwd=project, env={**environment(project), "GITHUB_STEP_SUMMARY": ""}, text=True,
                          capture_output=True)
    assert done.returncode == 0 and "| Output | Result | What happened |" in done.stdout


def test_a_printed_summary_cannot_give_commands_either(project):
    inputs = environment(project, test=f"{shlex.quote(sys.executable)} stand_in.py fails")
    done = subprocess.run(COMMAND, cwd=project, env={**inputs, "GITHUB_STEP_SUMMARY": ""}, text=True, capture_output=True)
    first, second = re.findall(r"^::stop-commands::(\w{32})$", done.stdout, re.M)
    assert first != second and done.stdout.endswith(f"\n::{second}::\n")
    assert "::error::made-up" in done.stdout.split(f"::stop-commands::{second}\n")[1]


def test_the_real_fifo_gives_the_example_in_the_docs(project):
    fifo = project.parent / "fifo"
    shutil.copytree(ROOT / "tests" / "projects" / "fifo", fifo)
    code, page, _ = check(fifo, file="rtl/fifo.v", test="pytest tb/weak")
    assert code == 0 and page == plain(EXAMPLE.read_text().split("\n---\n\n")[1])


def test_the_real_fifo_with_good_tests(project):
    fifo = project.parent / "fifo"
    shutil.copytree(ROOT / "tests" / "projects" / "fifo", fifo)
    code, page, _ = check(fifo, file="rtl/fifo.v", test="pytest tb/good")
    assert code == 0 and page.startswith("## bugcheck: 5 noticed\n")
    assert "This command noticed all three kinds of breaks in 5 of 5 outputs. Smaller mistakes can still slip through." in page


# The program alone, for what cannot happen on purpose

@pytest.fixture
def broken(project, monkeypatch, capfd):
    """Starts something else instead of bugcheck."""
    def run(code):
        monkeypatch.setattr(github, "START", code)
        monkeypatch.setattr("tempfile.tempdir", str(project.parent / "temp"))
        monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(project.parent / "summary.md"))
        for name, value in {"FILE": "d.v", "TEST": "true", "MODULE": "", "MINUTES": "1"}.items():
            monkeypatch.setenv(f"BUGCHECK_{name}", value)
        monkeypatch.chdir(project)
        before = signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGTERM)
        code = github.main()
        signal.signal(signal.SIGINT, before[0])
        signal.signal(signal.SIGTERM, before[1])
        return code, plain((project.parent / "summary.md").read_text())
    return run


WRITE = "import sys; open(sys.argv[-1].split('=', 1)[1], 'w').write({!r}); sys.exit({})"


@pytest.mark.parametrize("code", [
    "raise SystemExit(1)", "raise SystemExit(0)", "raise SystemExit(4)", "import os; os.kill(os.getpid(), 9)",
    "raise RuntimeError", WRITE.format("", 1), WRITE.format("{}", 1), WRITE.format('{"format": "bugcheck result 1"}', 0),
    WRITE.format('{"format": "bugcheck ending 1", "ending": "not used"}', 1),
])
def test_without_a_complete_file_there_is_no_answer(broken, code):
    """Above all exit code 1: it must never look like "not noticed"."""
    code, page = broken(code)
    assert code == 0 and page.startswith("## bugcheck: no answer\n") and "This says nothing about your tests." in page


def test_a_crash_of_bugcheck(broken):
    crash = github.START.replace("sys.exit(main())", "import bugcheck.cli as c; c.verilog.read_module = None; sys.exit(main())")
    code, page = broken(crash)
    assert code == 0 and page.startswith("## bugcheck: no answer\n") and "bugcheck itself failed" in page


def test_a_bugcheck_that_does_not_stop(broken, monkeypatch):
    monkeypatch.setattr(github, "SPARE_SECONDS", -59.5)
    code, page = broken("import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)")
    assert code == 0 and page.startswith("## bugcheck: no answer\n")


# The text of the summary

def made_up(tmp_path, rows, file="rtl/fifo.v", module="fifo", test="pytest tb/weak"):
    target = tmp_path / "made-up.json"
    target.unlink(missing_ok=True)
    saved.save(target, saved.about(tmp_path, file, 1), file, module, test, verilog.BREAKS, rows)
    return github.summary(target)


def test_a_remark_about_a_missed_break_is_not_lost():
    output = {"name": "top", "result": "NOT CHECKED", "breaks": dict.fromkeys(report_page.BREAKS, "passed"), "reason": ""}
    missed = "bugcheck changed it, and the command still passed: flipped, stuck at 0, stuck at 1"
    assert github.what_happened(output) == missed
    output["reason"] = "the tests ended in another way"
    assert github.what_happened(output) == f"{missed}. In at least one run: <code>the tests ended in another way</code>"


def test_the_example_in_the_docs(tmp_path):
    """tests/test_command.py finds these results with the real FIFO."""
    page, colour = made_up(tmp_path, FIFO_ROWS)
    assert colour == github.GREEN and EXAMPLE.read_text().split("\n---\n\n")[1] == page + "\n"


def test_everything_noticed_is_not_everything_checked(tmp_path):
    page, _ = made_up(tmp_path, [("a", "CHECKED", ["failed"] * 3, ""), ("b", "CHECKED", ["failed"] * 3, "")])
    assert "noticed all three kinds of breaks in 2 of 2 outputs. Smaller mistakes can still slip through." in page
    assert "all checked" not in page and "gap" not in page
    page, _ = made_up(tmp_path, [("a", "CHECKED", ["failed", "failed", "no change"], "")])
    assert "every break that changed something" in page and "all three" not in page


NEVER = ("q", "CAN'T TELL", ["no change"] * 3, "it never has a value in these tests")


def test_an_output_that_never_has_a_value(tmp_path):
    page, _ = made_up(tmp_path, [NEVER])
    assert "| can't tell | Not clear: `it never has a value in these tests` |" in plain(page) and "all the time" not in page
    page, _ = made_up(tmp_path, [("q", "CHECKED", ["failed", "failed", "no change"], "")])
    assert "No change, because it has this value all the time in these tests: stuck at 1" in page


def test_no_hint_about_the_command_if_it_failed_with_the_wrong_value_inside(tmp_path):
    """The command has then shown that it can fail."""
    inside, near = ("full", "PIN NOT CHECKED", ["pin missed"] * 3, ONLY_INSIDE), ("near", "NOT CHECKED", ["passed"] * 3, "")
    hint = '**First check your test command.** No result below says "The command failed".'
    page, _ = made_up(tmp_path, [inside, near])
    assert hint not in page and hint in made_up(tmp_path, [near])[0]
    assert "never failed" not in page and "The command failed," not in page


def test_a_missed_break_behind_cannot_tell_is_still_shown(tmp_path):
    page, _ = made_up(tmp_path, [("a", "CAN'T TELL", ["passed", "can't tell", "passed"], "it was never wrong")])
    assert "still passed: flipped, stuck at 1. Not clear (stuck at 0)" in page and "This can be older" in page


@pytest.mark.parametrize("name", ["a|b", "<b>x</b>", "`x`", "::error::x", "x\ny", "[a](http://e.com)", "@someone", "#1",
                                  "_x_", "**x**", "&#124;", "\\x", "https://e.com", "\x1b[31mred", "\u202eback"])
def test_names_are_harmless(tmp_path, name):
    rows = [(name, "NOT CHECKED", ["passed"] * 3, ""), ("b", "CAN'T TELL", ["can't tell"] * 3, name)]
    page, _ = made_up(tmp_path, rows, file=name, module=name, test=name)
    table = [line for line in page.splitlines() if line.startswith("|")]
    assert len(table) == 4 and all(row.count("|") == 4 for row in table)
    inside = re.findall(r"<code>(.*?)</code>", page)
    assert len(inside) == 6 and all(re.fullmatch(r"(?:[^\W_]| |&#\d+;)*", each) for each in inside)
    assert not re.search(r"\x1b|\u202e", page) and page.count("<") == 12


def test_a_very_long_summary_is_cut(tmp_path):
    rows = [(f"output_{number}_" + "[" * 300, "NOT CHECKED", ["passed"] * 3, "") for number in range(3000)]
    page, _ = made_up(tmp_path, rows)
    shown = sum(line.startswith("| <code>") for line in page.splitlines())
    assert len(page.encode()) < 2**20 and 0 < shown < 3000
    assert page.startswith("## bugcheck: 3000 not noticed\n") and f"**{3000 - shown} more outputs are not in this table,**" in page


def test_a_very_long_reason_is_cut(tmp_path):
    target = tmp_path / "ending.json"
    text = "\n".join(["the tests fail", *["&" * 10_000] * 5000, "last line"])
    saved.save_ending(target, saved.about(tmp_path, "d.v", 1), "d.v", "true", "no answer", text)
    page, colour = github.summary(target)
    assert colour == github.GREEN and len(page.encode()) < 2**20 and "the tests fail" in page and "last line</pre>" in page


def test_every_ending_has_a_summary(tmp_path):
    for ending in report_page.ENDINGS:
        target = tmp_path / f"{ending}.json"
        saved.save_ending(target, saved.about(tmp_path, "d.v", 1), "d.v", "true", ending, "because")
        page, colour = github.summary(target)
        assert colour == (github.RED if ending == "wrong setup" else github.GREEN) and page.startswith("## bugcheck")
        assert json.loads(target.read_text())["ending"] == ending
