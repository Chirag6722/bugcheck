"""The page for beginners (friend/README.md): its commands must do what the page says. With real Icarus Verilog."""

import re
import shlex
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
README = (ROOT / "friend" / "README.md").read_text()
COMMANDS = [line for block in re.findall(r"^```bash\n(.*?)^```", README, re.M | re.S) for line in block.splitlines() if line.startswith("./")]


@pytest.fixture
def folder(tmp_path, monkeypatch):
    """The same places as after "git clone", with no other file of ours around it."""
    shutil.copytree(ROOT / "friend", tmp_path / "bugcheck" / "friend", ignore=shutil.ignore_patterns("make.sh"))
    shutil.copytree(ROOT / "src", tmp_path / "bugcheck" / "src", ignore=shutil.ignore_patterns("__pycache__", "*.egg-info"))
    (tmp_path / "temp").mkdir()
    monkeypatch.setenv("TMPDIR", str(tmp_path / "temp"))
    monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", "1")
    monkeypatch.delenv("PYTHONPATH", raising=False)
    yield tmp_path / "bugcheck" / "friend"
    assert list((tmp_path / "temp").iterdir()) == []


def run(folder, command):
    done = subprocess.run(command, shell=True, cwd=folder, capture_output=True, text=True)
    return done.returncode, done.stdout + done.stderr


def test_from_the_readme_to_a_repaired_test(folder):
    assert len(COMMANDS) == 3 and COMMANDS[2].startswith("./bugcheck-report ")
    table = re.search(r"^```text\n(.*?)^```", README, re.M | re.S)[1]
    code, text = run(folder, COMMANDS[0])
    assert code == 1 and table in text, text

    busy, count = (line.strip() for line in re.findall(r"^   ```verilog\n(.*?)\n   ```", README, re.M | re.S))
    bench = folder / "example" / "test.v"
    lines = bench.read_text().splitlines()
    first = next(i for i, line in enumerate(lines) if "if (done) pulses = pulses + 1;" in line)
    lines.insert(first + 1, " " * 8 + busy)
    second = next(i for i, line in enumerate(lines) if "if (count == 0)" in line)
    lines[second] = " " * 4 + count
    bench.write_text("\n".join(lines) + "\n")
    assert lines[1:] == (folder / "example" / "better_test.v").read_text().splitlines()[1:]
    code, text = run(folder, COMMANDS[0])
    assert code == 0 and re.findall(r"^  (\w+) +CHECKED  +failed  +failed  +failed$", text, re.M) == ["busy", "done", "count"], text


def test_the_page(folder):
    for command in COMMANDS[1:]:
        code, text = run(folder, command)
        assert code == 0, text
    assert "busy" in (folder / "report.html").read_text() and (folder / "result.json").exists()


def test_it_also_starts_with_the_program_right_here(folder):
    """Then the folder works alone, without the rest of bugcheck."""
    (folder.parent / "src").rename(folder / "src")
    for name in "bugcheck", "bugcheck-report":
        code, text = run(folder, f"./{name} --help")
        assert code == 0 and text.startswith("usage: "), text


def test_the_page_is_right_about_the_folder(folder):
    """The names that "ls" shows, and no program that is not there."""
    names = re.search(r"^You should see these names: `(.*)`$", README, re.M)[1].split()
    assert sorted(names) == sorted(path.name for path in folder.iterdir())
    assert not re.findall(r"\]\((?!http)", README)
    for command in COMMANDS:
        assert shlex.split(command)[0][2:] in ("bugcheck", "bugcheck-report")


OWN = re.compile(r"^```bash\n(~/bugcheck/friend/bugcheck .*?)^```", re.M | re.S)
DESIGN = "module mydesign(input clk, output reg [3:0] n = 0);\n  always @(posedge clk) n <= n + 1;\nendmodule\n"
BENCH = """module mytest;
  reg clk = 0;
  wire [3:0] n;
  mydesign d(clk, n);
  initial begin
    repeat (5) begin #1 clk = 1; #1 clk = 0; end
    if (n !== 5) %s
    $finish;
  end
endmodule
"""


@pytest.mark.parametrize("words, answer, code", [('$fatal(1, "what is wrong");', "CHECKED", 0), ('$display("FAIL");', None, 2)])
def test_the_example_for_an_own_project(folder, monkeypatch, words, answer, code):
    """README.md and this page give the same two commands. They work as they stand there, if the files have these names.

    Both pages also say that a test that only prints "FAIL" is not enough.
    """
    [own], [same] = (OWN.findall(page) for page in (README, (ROOT / "README.md").read_text()))
    assert own == same
    home = folder.parent.parent
    monkeypatch.setenv("HOME", str(home))
    (home / "mychip").mkdir()
    (home / "mychip/mydesign.v").write_text(DESIGN)
    (home / "mychip/mytest.v").write_text(BENCH % words)
    check, page = own.splitlines()
    got, text = run(home / "mychip", check)
    assert got == code, text
    if answer:
        assert re.search(rf"^  n +{answer} ", text, re.M), text
        got, text = run(home / "mychip", page)
        assert got == 0 and (home / "report.html").exists(), text
    else:
        assert not re.search(r"^  n +CHECKED ", text, re.M), text


def test_the_first_report_in_the_readme(folder):
    """The commands of README.md, from the folder in which its "Install" ends."""
    text = (ROOT / "README.md").read_text()
    assert "\ncd bugcheck/friend\n```" in text
    [check, page] = [line for line in text.splitlines() if line.startswith("./")]
    code, shown = run(folder, check)
    assert code == 1 and "1 NOT CHECKED, 1 PARTLY CHECKED, 1 CHECKED" in text and [
        len(re.findall(rf"^  \w+ +{answer} ", shown, re.M)) for answer in ("NOT CHECKED", "PARTLY CHECKED", "CHECKED")] == [1, 1, 1], shown
    code, shown = run(folder, page)
    assert code == 0 and (folder / "report.html").exists(), shown
