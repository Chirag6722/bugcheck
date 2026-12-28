"""The limit is three times the normal time, and an output that was noticed only by a test without an end is "CHECKED?"."""

import copy
import types

import pytest

from bugcheck import cli, github, report_page
from test_command import NOT_CHECKED, bugcheck, make_project, private_temp  # noqa: F401
from test_github import made_up
from test_report_page import GOOD, counts, make

PASSED, FAILED, NO_END, SAME, UNCLEAR = "passed", "failed", "did not end", "no change", "can't tell"
MEANS = "CHECKED, but only if a test that does not end counts for you."
ONLY = "apart from the miss, there is only a test that did not end"


@pytest.mark.parametrize("did, result, code", [
    ([FAILED] * 3, "CHECKED", 0), ([FAILED, NO_END, FAILED], "CHECKED?", 2), ([NO_END] * 3, "CHECKED?", 2),
    ([NO_END, SAME, NO_END], "CHECKED?", 2), ([NO_END, UNCLEAR, FAILED], "CAN'T TELL", 2), ([NO_END, NO_END, PASSED], "PARTLY CHECKED", 1),
    ([FAILED, NO_END, PASSED], "PARTLY CHECKED", 1), ([NO_END, UNCLEAR, PASSED], "PARTLY CHECKED", 1)])
def test_the_table_of_the_rule(did, result, code):
    assert cli.judge(did) == result
    text, found = cli.report("d.v", types.SimpleNamespace(name="d", hidden=[]), [("q", result, did, "")])
    assert found == code and (f'"CHECKED?" means: {MEANS}' in text) == (result == "CHECKED?")
    assert f"\n{result}: 1 of 1 (q)" in text and "stuck:" not in text


# A good run takes about 100 ns. If "done" never comes, the bench gives up after some clocks. With real Icarus

DESIGN = """`timescale 1ns/1ps
module d(input clk, output wire done);
reg [3:0] n = 0; always @(posedge clk) if (n < 9) n <= n + 1;
assign done = n == 9;
endmodule
"""
BENCH = """`timescale 1ns/1ps
module tb; reg clk = 0; wire done; integer n; d one(.clk(clk), .done(done)); always #5 clk = ~clk;
initial begin @(negedge clk); for (n = 0; n < {most} && done !== 1; n = n + 1) @(negedge clk);
  if (done !== 1) begin {says} end @(negedge clk); $finish; end
endmodule
"""


@pytest.mark.parametrize("most, says, row", [
    ("20", "", NOT_CHECKED),  # about 2.1 times, as in a real project
    ("20", '$display("TIMEOUT");', ["CAN'T TELL", PASSED, UNCLEAR, PASSED, "the tests printed an error but did not fail"]),
    ("20", '$fatal(1, "too late");', ["PARTLY CHECKED", PASSED, FAILED, PASSED]),
    ("50", "", ["PARTLY CHECKED", PASSED, NO_END, PASSED, ONLY]),
    ("2000000000", "", ["PARTLY CHECKED", PASSED, NO_END, PASSED, ONLY])])
def test_a_bench_that_gives_up(tmp_path, capsys, most, says, row):
    project = make_project(tmp_path, "", DESIGN)
    (project / "tb.v").write_text(BENCH.replace("{most}", most).replace("{says}", says))
    code, rows, text = bugcheck(capsys, project)
    assert rows["done"] == row, text


# The saved file, the page and the GitHub check

def with_breaks(rules, *outputs):
    data = copy.deepcopy(GOOD)
    data["run"]["rules"] = rules
    data["designs"][0]["outputs"] = [{"name": name, "result": result, "breaks": dict(zip(report_page.BREAKS, did))}
                                     for name, result, did in outputs]
    return data


def test_the_page(tmp_path):
    html = make(tmp_path, with_breaks(3, ("a", "CHECKED", [FAILED] * 3), ("b", "CHECKED?", [FAILED, NO_END, FAILED])))[1]
    assert counts(html) == {"CHECKED?": 1, "CHECKED": 1}
    assert "but for 1 of 2 outputs only if a test that does not end counts for you.</h1>" in html
    assert f"{MEANS} When it is stuck at 0, the tests did not end." in html and f"“CHECKED?” means: {MEANS}" in html
    assert '<p class="result part">' in html and "<td>did not end</td>" in html and "got stuck" not in html


def test_the_advice_for_a_miss_without_a_failure():
    output = {"breaks": dict(zip(report_page.BREAKS, [PASSED, NO_END, PASSED])), "reason": ONLY}
    said = report_page.how_to_fix(output)
    assert "When it is stuck at 0, the tests do not end, and no test fails." in said and "In at least one run" not in said
    assert "In at least one run" not in github.what_happened({**output, "result": "PARTLY CHECKED"})


@pytest.mark.parametrize("rules, result, did, word", [
    (3, "CHECKED", "got stuck", "got stuck"), (2, "CHECKED", NO_END, NO_END), (2, "CHECKED?", "failed", "CHECKED?"), (1, "CHECKED", NO_END, NO_END)])
def test_old_and_new_words_are_never_mixed(tmp_path, capsys, rules, result, did, word):
    code, html = make(tmp_path, with_breaks(rules, ("q", result, [did, FAILED, FAILED])))
    assert code == 2 and html is None and f'"{word}" does not belong to the rules {rules}' in capsys.readouterr().err


@pytest.mark.parametrize("rules", [1, 2])
def test_an_old_file_keeps_its_word_and_its_meaning(tmp_path, rules):
    html = make(tmp_path, with_breaks(rules, ("q", "CHECKED", ["got stuck"] * 3)))[1]
    assert counts(html) == {"CHECKED": 1} and "noticed (test got stuck)" in html and "CHECKED?" not in html


def test_the_github_check(tmp_path):
    page, colour = made_up(tmp_path, [("a", "CHECKED", [FAILED] * 3, ""), ("b", "CHECKED?", [NO_END] * 3, "")])
    assert colour == github.GREEN and page.startswith("## bugcheck: 1 noticed, 1 noticed only if a test that does not end counts for you\n")
    assert "The tests did not end, and the command did not fail: flipped, stuck at 0, stuck at 1" in page
    assert "in 2 of 2 outputs" not in page
