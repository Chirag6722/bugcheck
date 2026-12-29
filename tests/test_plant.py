"""Planted bugs. Most tests here try to make bugcheck blame the tests wrongly, or call a bug "caught" that nobody caught.

The tests with "project" need Icarus Verilog.
"""

import json
import re
import shlex
import sys
from pathlib import Path

import pytest

from bugcheck import cli, plant, record, runner, verilog
from bugcheck.plant import CAUGHT, CHANGED, NEVER, NO_BUILD, UNCLEAR, Compared, Seen, decide, hidden_failure
from bugcheck.places import find_places
from test_command import private_temp  # noqa: F401
from test_record import lines, make_run

FIFO = Path(__file__).parent / "projects" / "fifo"
STUCK = "Got stuck"  # not taken from plant.py, so that these tests also run with the code before it had this group
SAME, REAL, ONLY_X = Compared(), Compared(real="a changed.", changed=True), Compared(changed=True)
AT_THE_END, OTHER_ONES = Compared(incomplete="it ended later"), Compared(not_same="other simulations", changed=True)


# The rules 1 to 10. The first one that fits decides

@pytest.mark.parametrize("seen, group, why", [
    (Seen(False, started=False, problem="no record"), NO_BUILD, ""),  # 1
    (Seen(False, started=False, too_slow=True, problem="no record"), UNCLEAR, "before a simulation started"),
    (Seen(True, started=False, problem="no record"), UNCLEAR, "no record"),  # 2
    (Seen(True, compared=OTHER_ONES), UNCLEAR, "other simulations"),
    (Seen(True, compared=REAL, bad_end="a signal"), UNCLEAR, "a signal"),  # 3
    (Seen(False, compared=REAL, bad_end="a signal"), UNCLEAR, "a signal"),
    (Seen(False, stuck=True, compared=REAL, bad_end="a signal"), UNCLEAR, "a signal"),
    (Seen(False, too_slow=True, compared=REAL), UNCLEAR, "the real time ran out"),
    (Seen(False, compared=REAL), CAUGHT, "failed"),  # 4
    (Seen(False, compared=ONLY_X), CAUGHT, "failed"),
    (Seen(False, compared=OTHER_ONES), CAUGHT, "failed"),  # it changed in a pair that is certain
    (Seen(False, stuck=True, compared=REAL), STUCK, ""),
    (Seen(False, stuck=True, too_slow=True, compared=REAL), STUCK, ""),
    (Seen(False, compared=SAME), UNCLEAR, "the tests failed, but no recorded output had changed before the last moment"),  # 5
    (Seen(False, compared=AT_THE_END), UNCLEAR, "no recorded output had changed before the last moment"),
    (Seen(False, stuck=True, compared=SAME), UNCLEAR, "did not end within the limit"),
    (Seen(False, problem="no pair"), UNCLEAR, "no pair"),
    (Seen(True, compared=REAL, hidden="a new error line"), UNCLEAR, "a new error line"),  # 6
    (Seen(True, compared=SAME, hidden="a new error line"), UNCLEAR, "a new error line"),
    (Seen(True, compared=REAL), CHANGED, ""),  # 7
    (Seen(True, compared=ONLY_X), UNCLEAR, "unknown values"),  # 9
    (Seen(True, compared=AT_THE_END), UNCLEAR, "it ended later"),
    (Seen(True, compared=SAME), NEVER, ""),  # 10
])
def test_the_rules(seen, group, why):
    answer = decide(seen)
    assert answer[0] == group and why in answer[1] and bool(why) == bool(answer[1])


# Rule 6: signs of a hidden failure

@pytest.mark.parametrize("good, now, sign", [
    (["ok"], "ok", ""),
    (["ok"], "ok\nTIMEOUT", "looks like an error"),  # as in a real project
    (["1 error expected"], "1 error expected", ""),
    (["1 error expected"], "1 error expected\n1 error expected", "looks like an error"),
    (["largest error: 0.1"], "largest error: 900.5", "looks like an error"),
    (["error rate 0.1 after 5.0 s", "error rate 0.1 after 6.0 s"], "error rate 0.1 after 7.0 s", ""),
    (["PASS"], "done", "is missing"),
    (["PASS\n" * 5], "PASS\n" * 5, ""),
    (["PASS\n" * 5], "PASS\n" * 4, "fewer times"),
    (["PASS\n" * 4, "PASS\n" * 5], "PASS\n" * 4, ""),
    (["==== 1 passed in 9.99s ===="], "=== 1 passed in 10.05s ===", ""),  # pytest. The good runs can be equal by chance
    (["1 passed in 0.62s"], "1 passed in 0.63s", ""),
    (["complete after 0.62 seconds"], "complete after 0.63 seconds", ""),
    (["1 passed in 0.62s"], "2 passed in 0.62s", "is missing"),
    (["success rate 100.0%"], "success rate 12.5%", "is missing"),
    (["=== 1 passed in 59.98s ==="], "== 1 passed in 60.12s (0:01:00) ==", ""),
    (["1 passed (0:01:00)"], "1 passed (0:01:01)", "is missing"),
    (["passed 1.5 sets"], "passed 2.5 sets", "is missing"),  # "s" is only the start of a word
])
def test_signs_of_a_hidden_failure(good, now, sign):
    answer = hidden_failure(good, now)
    assert sign in answer and bool(sign) == bool(answer)


def test_the_rule_of_the_user():
    assert hidden_failure(["all good"], "all good", "all good") == ""
    assert "did not print 'all good'" in hidden_failure(["all good"], "nothing", "all good")


# Comparing records

def runs(tmp_path, good, bug, **more):
    """The records of two runs. Each has a list of simulations: their words, and their records."""
    return [make_run(tmp_path, name, run, unit=-9, **more) for name, run in (("good", good), ("bug", bug))]


def one(*changes, words="sim.vvp", copy="tb.dut", **more):
    return [words], {copy: lines(*changes, **more)}


def test_the_sentence_says_what_changed_first(tmp_path):
    good = [one((0, "0 1111"), (5, "1 0000"), (9, "0 0000"))]
    bug = [one((0, "0 1111"), (5, "1 0100"), (9, "1 0000"))]
    found = plant.compare(*runs(tmp_path, good, bug), ["busy ", "data"])
    assert found == Compared(output="data", real="`data` of `tb.dut` was 0100 at 5 ns. In the good design it was 0000.", changed=True)


def test_an_unknown_value_before_the_real_difference_comes_first(tmp_path):
    good, bug = [one((0, "0 1"), (200, "1 1"), end=300)], [one((0, "0 1"), (100, "x 1"), (200, "1 0"), end=300)]
    found = plant.compare(*runs(tmp_path, good, bug), ["full", "busy"])
    text = plant.sentence(CHANGED, "", Seen(True, compared=found), "")
    assert text == ("With this bug, `full` was unknown (`x`) in one of the two runs at 100 ns, and the tests may have reacted to "
                    "that. Later, `busy` of `tb.dut` was 0 at 200 ns. In the good design it was 1. This test command still passed.")


@pytest.mark.parametrize("bug, changed, incomplete", [
    ([one((0, "0 0"), (5, "x 0"))], True, ""), ([one((0, "0 0"), (5, "z 0"))], True, ""),
    ([one((0, "0 0"), (5, "1 0"), end=90)], False, "did not end at the same time"),
    ([one((0, "0 0"), (5, "1 0"), last="1 x")], False, "only when the simulation ended"),
    ([one((0, "0 0"), (5, "1 0"), (100, "1 1"))], False, "only when the simulation ended"),
    ([one((0, "0 0"), end=0)], False, "took no simulated time"),
])
def test_what_is_never_a_real_difference(tmp_path, bug, changed, incomplete):
    found = plant.compare(*runs(tmp_path, [one((0, "0 0"), (5, "1 0"))], bug), ["a", "b"])
    assert not found.real and found.changed == changed and incomplete in found.incomplete and bool(incomplete) == bool(found.incomplete)


def test_simulations_that_can_be_mixed_up_are_never_compared(tmp_path):
    """The example of the plan: the project starts the same command twice, and with the bug in another order."""
    small, big, other = one((0, "1 0")), one((0, "0 0")), one((0, "0 0"), words="other.vvp")
    found = plant.compare(*runs(tmp_path, [small, big, other], [big, small, other]), ["a", "b"])
    assert "does not know which one belongs to which" in found.not_same and not found.changed
    # A pair that is certain still counts
    (tmp_path / "more").mkdir()
    changed = one((0, "0 1"), words="other.vvp")
    found = plant.compare(*runs(tmp_path / "more", [small, big, other], [big, small, changed]), ["a", "b"])
    assert found.not_same and found.where == "in simulation 1 of 3, " and found.real.startswith("`b` of `tb.dut` was 1 at 0 ns")


def test_the_order_does_not_matter_if_all_good_records_are_the_same(tmp_path):
    good, bug = one((0, "0 0")), one((0, "1 0"))
    found = plant.compare(*runs(tmp_path, [good, good], [good, bug]), ["a", "b"])
    assert not found.not_same and found.where == "in simulation 2 of 2, " and found.real


@pytest.mark.parametrize("bug", [[], [one((0, "0 0"), words="new.vvp")], [one((0, "0 0"), copy="tb.other")]])
def test_other_simulations(tmp_path, bug):
    good = [one((0, "0 0")), one((0, "0 0"), words="second.vvp")]
    assert plant.compare(*runs(tmp_path, good, [good[0], *bug]), ["a", "b"]).not_same


def test_same_records(tmp_path):
    good = make_run(tmp_path, "good", [one((0, "0 0"), (5, "1 0"))])
    for number, (other, equal) in enumerate([
            (one((0, "0 0"), (5, "1 0")), True), (one((0, "0 0"), (5, "1 0"), (100, "1 1"), last="1 0"), True),
            (one((0, "0 0"), (6, "1 0")), False), (one((0, "0 0"), (5, "1 0"), last="1 1"), False),
            (one((0, "0 0"), (5, "1 0"), end=101), False), (one((0, "0 0"), (5, "1 0"), end=None), False)]):
        assert plant.same(good, make_run(tmp_path, f"other-{number}", [other])) == equal
    stopped = make_run(tmp_path, "stopped", [one((0, "0 0"), end=None)])
    assert not plant.same(stopped, stopped)


# How the simulations ended

def test_every_simulation_of_the_run_counts(tmp_path):
    simulations = tmp_path / "simulations"
    simulations.mkdir()

    def simulation(number, folder, end, mark=None):
        (simulations / f"{number}.json").write_text(json.dumps({"folder": str(folder), "words": ["x"]}))
        if end:
            (simulations / f"{number}.end").write_text(json.dumps(end))
        if mark:
            (tmp_path / mark).mkdir(exist_ok=True)
            (tmp_path / mark / f"simulation-{number}").touch()

    good, stopped = {"code": 0, "signals": []}, {"code": 0, "signals": ["SIGTERM"]}
    ours = tmp_path / "bug-1"
    ours.mkdir()
    simulation(1, ours / "project", stopped)  # it was there before
    simulation(2, "/tmp/pytest-7", good, "bug-1")
    simulation(3, tmp_path / "bug-12" / "project", stopped)  # surely another run
    simulation(4, "/tmp/pytest-7", stopped, "bug-12")
    assert plant.own_simulations(ours, simulations, {1}) == {2: good}
    assert plant.bad_end({2: good}) == ""
    simulation(5, ours / "project" / "tb", {"code": -11, "signals": []})  # without the chosen module, so without a mark
    simulation(6, "/tmp/nobody-knows", stopped)
    simulation(7, ours / "project", None)
    found = plant.own_simulations(ours, simulations, {1})
    assert found.keys() == {2, 5, 6, 7}
    assert "did not see how" in plant.bad_end(found)
    assert all("a signal ended" in plant.bad_end({number: found[number]}) for number in (5, 6))
    assert plant.bad_end({1: {"code": 7, "signals": []}}) == ""  # an exit code alone is no crash


# The Verilog of the output check did not change

def test_the_limit_is_the_same_verilog_as_in_the_output_check():
    module = verilog.read_module("module d(input clk, output reg a, output b); endmodule")
    code = runner.watch_broken_run("/f", module, module.outputs[0], 50)
    assert code.endswith(runner.stop_late("/f", ["clk", module.outputs[0].inner, "b"], 50))
    assert "@(clk or a__bugcheck or b );" in code and runner.stop_late("/f", ["clk"], 0) == ""


# Real simulations. "q" counts, and "wide" is 1 from 3 on. "wide" has the only place for a bug: >= becomes <

COUNT = """`timescale 1ns/1ps
module d(input clk, output reg [3:0] q = 0, output wire wide);
always @(posedge clk) q = q + 1;
assign wide = q >= 3;
endmodule
"""
BENCH = """`timescale 1ns/1ps
module tb; reg clk = 0; wire [3:0] q; wire wide; integer i; d dut(.clk(clk), .q(q), .wide(wide));
always #5 clk = ~clk;
initial begin
  for (i = 1; i < 12; i = i + 1) begin
    @(negedge clk); CHECK
  end
  $display("all done"); #2 $finish;
end
endmodule
"""
RUN = "iverilog -g2012 -o sim.vvp rtl/d.v tb.v && vvp -n sim.vvp"
CHECKS = 'if (wide !== (q >= 3)) $fatal(1, "wide is wrong");'
BUG = "grep -q 'q < 3' rtl/d.v"  # in a test command: is this the copy with the bug?


@pytest.fixture
def project(tmp_path, capsys, monkeypatch):
    """Plants all bugs of a small design. Returns the exit code, the groups that are not empty, and all that was printed."""
    monkeypatch.setattr(cli, "SPARE_SECONDS", 3)

    def run(check="", test=RUN, design=COUNT, bench=BENCH, options=()):
        folder = tmp_path / "project"
        (folder / "rtl").mkdir(parents=True)
        (folder / "rtl" / "d.v").write_text(design)
        (folder / "tb.v").write_text(bench.replace("CHECK", check))
        before = {path: path.read_bytes() for path in folder.rglob("*") if path.is_file()}
        code = plant.main(["--project", str(folder), "--file", "rtl/d.v", "--test", test, "--jobs", "1", *options])
        assert before == {path: path.read_bytes() for path in folder.rglob("*") if path.is_file()}
        printed = capsys.readouterr()
        return code, groups(printed.out), printed.out + printed.err
    return run


def groups(report):
    found = {group: int(re.search(rf"^{group}: (\d+)$", report, re.M)[1]) for group in plant.GROUPS} if report else {}
    assert not report or sum(found.values()) == int(re.search(r": (\d+) planted bugs, one at a time$", report, re.M)[1]), report
    return {group: count for group, count in found.items() if count}


def test_a_bug_that_nobody_noticed(project):
    code, found, text = project()
    assert code == 0 and found == {CHANGED: 1}, text
    assert ("With this bug, `wide` of `tb.dut` was 1 at 0 ns. In the good design it was 0. This test command still passed.") in text
    assert "    - assign wide = q >= 3;\n    + assign wide = q < 3;\n" in text
    assert "WARNING: none of these bugs made a test fail" in text and "not marked, so nobody has decided if it matters: 1" in text
    report = text.split("Running the tests")[0].lower()
    assert not any(word in report for word in ("gap", "not checked", "your tests are bad", "harmless", "%"))


def test_a_bug_that_the_tests_catch(project):
    code, found, text = project(CHECKS)
    assert code == 0 and found == {CAUGHT: 1} and "With this bug, the tests failed.\n" in text and "WARNING" not in text, text


def test_a_bug_that_only_makes_a_test_run_for_ever_is_not_caught(project):
    """Since 28 December 2026, "Got stuck" has its own number, and is not a part of "Caught"."""
    code, found, text = project("if (q == 3 && !wide) forever @(negedge clk);")
    assert code == 0 and found == {STUCK: 1}, text
    assert "\nCaught: 0\n  the tests failed: 0\nGot stuck: 1\nNever showed: 0\n" in text and "\nGOT STUCK\n1. line 4" in text, text
    assert "WARNING: none of these bugs made a test fail" in text
    assert ('With this bug, bugcheck did not see a test that said "this is wrong": a simulation was still running at the limit of '
            "224 ns in simulated time, and bugcheck stopped it.") in text


def test_one_bug_is_caught_and_one_gets_stuck(project):
    design = COUNT.replace("output wire wide", "output wire wide, output wire top").replace("endmodule", "assign top = q >= 5;\nendmodule")
    code, found, text = project(CHECKS + " if (q == 5 && !dut.top) forever @(negedge clk);", design=design)
    assert code == 0 and found == {CAUGHT: 1, STUCK: 1} and "WARNING" not in text, text
    assert "\nCaught: 1\n  the tests failed: 1\nGot stuck: 1\n" in text
    assert 0 < text.index("\nCAUGHT\n1. line 4") < text.index("\nGOT STUCK\n2. line 5")


def test_a_test_that_gets_stuck_without_a_different_output_is_no_answer(project):
    design = COUNT.replace("assign wide = q >= 3;", "wire hidden;\nassign hidden = q >= 3;\nassign wide = 0;")
    code, found, text = project("if (q == 3 && !dut.hidden) forever @(negedge clk);", design=design)
    assert code == 0 and found == {UNCLEAR: 1}, text
    assert "the tests did not end within the limit in simulated time, but no recorded output had changed" in text


def test_a_person_marks_an_allowed_difference(project, tmp_path):
    mark = {"line": 4, "before": "assign wide = q >= 3;", "after": "assign wide = q < 3;", "output": "wide", "reason": "nobody reads it"}
    (tmp_path / "marks").write_text(json.dumps([{**mark, "output": "q"}, mark, {**mark, "line": 5}]))
    code, found, text = project(options=["--allowed", str(tmp_path / "marks")])
    assert found == {CHANGED: 1} and "\n  a person marked as an allowed difference: 1\n" in text, text
    assert "A person marked this as an allowed difference: nobody reads it" in text
    assert text.count("This mark does not count, because no such bug changed this output unnoticed: line") == 2


@pytest.mark.parametrize("marks", ["{", "{}", '[{"line": 4}]', '[{"line": 4, "before": "a", "after": "b", "output": "q", "reason": " "}]'])
def test_a_mark_without_a_reason_is_not_accepted(tmp_path, marks, capsys):
    (tmp_path / "marks").write_text(marks)
    assert plant.main(["--project", str(FIFO), "--file", "rtl/fifo.v", "--test", "true", "--allowed", str(tmp_path / "marks")]) == 4


@pytest.mark.parametrize("program", [plant, record])
def test_a_wrong_module_name_is_a_wrong_setup(program, capsys):
    """The help says 4 for this. Until version 0.1 it was 2."""
    words = ["--project", str(FIFO), "--file", "rtl/fifo.v", "--test", "true", "--module", "nobody"]
    assert program.main(words) == 4 and "there is no module nobody in this file, only fifo" in capsys.readouterr().err


# The dangers of the plan. None of them may give "changed, but not noticed" or "caught"

def test_an_edit_that_changes_nothing(project):
    # "q > 3" to "q <= 3" changes nothing here. "&&" to "||" does
    code, found, text = project(design=COUNT.replace("q >= 3", "q > 3 && 1'b0"))
    assert found == {CHANGED: 1, NEVER: 1} and "bugcheck saw no change in the recorded outputs" in text, text


def test_an_output_that_changes_only_in_the_last_moment(project):
    design = """`timescale 1ns/1ps
module d(input clk, output reg [3:0] q = 0, output reg wide = 0);
always @(posedge clk) begin case (q) 4'd10: wide <= 1; endcase q = q + 1; end
endmodule
"""
    bench = BENCH.replace("always #5", "reg stop = 0; always @(q) if (q == 11) stop <= 1; always @(posedge stop) $finish;\nalways #5")
    code, found, text = project(design=design, bench=bench)
    assert found == {UNCLEAR: 1} and "an output was different only when the simulation ended" in text, text


def test_a_test_without_simulated_time(project):
    bench = """module tb; reg clk = 0; wire [3:0] q; wire wide; d dut(clk, q, wide);
    initial begin #0 $display("wide is %b", wide); $finish; end endmodule"""
    code, found, text = project(bench=bench)
    assert found == {UNCLEAR: 1} and "took no simulated time" in text, text


@pytest.mark.parametrize("words, reason", [
    ('$display("TIMEOUT");', "printed a line that looks like an error"), ("$finish;", 'a line with a word such as "passed" is missing')])
def test_a_hidden_failure(project, words, reason):
    bench = BENCH.replace("all done", "ALL TESTS PASSED")
    code, found, text = project(CHECKS.replace('$fatal(1, "wide is wrong");', words), bench=bench)
    assert found == {UNCLEAR: 1} and reason in text, text


def test_a_check_inside_the_design_that_only_prints(project):
    design = COUNT.replace("assign", 'always @(negedge clk) if (q > 5 & !wide) $display("Error: not wide");\nassign')
    code, found, text = project(design=design)
    assert found == {UNCLEAR: 3} and "looks like an error" in text, text


def test_the_rule_of_the_user_decides(project):
    words = CHECKS.replace('$fatal(1, "wide is wrong")', '$finish')
    code, found, text = project(words, options=["--must-print", "all done"])
    assert found == {UNCLEAR: 1} and "did not print 'all done'" in text, text


def test_a_quiet_end_after_the_limit(project):
    """The bench waits for ever, and nothing is left to do."""
    bench = BENCH.replace("always #5 clk = ~clk;", "initial repeat (40) #5 clk = ~clk;")
    code, found, text = project("if (q == 3 && !wide) wait (0);", bench=bench)
    assert found == {UNCLEAR: 1} and "only after twice the normal simulated time" in text, text


QUIET = BENCH.replace("always #5 clk = ~clk;", "initial repeat (40) #5 clk = ~clk;")  # nothing is left to do after 200 ns
WAITS = "if (q == 3 && !wide) wait (0);"  # with the bug, the bench waits for ever. bugcheck's limit is at 224 ns


@pytest.mark.parametrize("final, more", [
    ('final if ($time > 210) $fatal(1, "this took too long");', ""),
    ('final $display("the end is at %0d ns", $time);', " > log.txt && ! grep 'at 224 ns' log.txt"),
], ids=["in the bench", "in a script"])
def test_our_own_limit_never_catches_a_bug(project, tmp_path, final, more):
    """By hand, this test passes with the bug: the simulation ends at 200 ns."""
    bench = QUIET.replace("endmodule", final + "\nendmodule")
    code, found, text = project(WAITS, test=f"if {BUG}; then echo >> {tmp_path}/runs; fi; {RUN}{more}", bench=bench)
    assert found == {UNCLEAR: 1} and "Without this limit, the test command ended without an error." in text, text
    assert (tmp_path / "runs").read_text() == "\n\n"


def test_a_test_with_a_later_limit_of_its_own_catches_the_bug(project, tmp_path):
    """It fails after our limit, but not because of it."""
    bench = QUIET.replace("endmodule", 'initial #300 $fatal(1, "the test gives up");\nendmodule')
    code, found, text = project(WAITS, test=f"if {BUG}; then echo >> {tmp_path}/runs; fi; {RUN}", bench=bench)
    assert found == {CAUGHT: 1} and "\n  the tests failed: 1\n" in text, text
    assert (tmp_path / "runs").read_text() == "\n\n"


def test_a_catch_in_the_last_moment_stays(project, tmp_path):
    """By hand, the simulation ends at 5 ns without "all done", so the script fails."""
    design = """`timescale 1ns/1ps
module d(input clk, input [3:0] q, output reg hit = 0);
always @(posedge clk) if (q >= 3) hit = 1;
endmodule
"""
    bench = """`timescale 1ns/1ps
module tb; reg clk = 0; reg [3:0] q = 3; wire hit; d dut(.clk(clk), .q(q), .hit(hit));
initial begin #5 clk = 1; wait (hit); #95 $display("all done"); $finish; end
endmodule
"""
    test = f"if {BUG}; then echo >> {tmp_path}/runs; fi; {RUN} > log.txt && grep 'all done' log.txt"
    code, found, text = project(test=test, design=design, bench=bench)
    assert found == {CAUGHT: 1} and "\n  the tests failed: 1\n" in text, text
    assert (tmp_path / "runs").read_text() == "\n\n"


@pytest.mark.parametrize("own_end, reason", [
    (Seen(True), "the test command ended without an error"), (Seen(False, too_slow=True), "the real time ran out"),
    (Seen(False, too_slow=True, bad_end="bugcheck did not see how a simulation ended"), "the real time ran out"),
    (Seen(False, bad_end="a signal ended a simulation"), "a signal ended a simulation"),
    (Seen(False, started=False), "no simulation started"), (Seen(True, bad_end="a signal ended a simulation"), "a signal ended a simulation"),
    (Seen(False), ""),
])
def test_the_run_without_our_limit_decides(own_end, reason):
    """Without a simulator: a made-up first run that failed after our limit, and different second runs."""
    planter = plant.Planter.__new__(plant.Planter)
    planter.text, asked = COUNT, []

    def look(name, text, lines=True):
        asked.append((name, lines))
        return (Seen(False, late=True, compared=REAL) if lines else own_end), 1
    planter.look = look
    place = find_places(COUNT).places[0]
    group, why, seen = planter.first_look((1, place))
    assert asked == [("bug-1", True), ("bug-1-own-end", False)] and seen.late
    assert (group, why) == (CAUGHT, "failed") if not reason else group == UNCLEAR and why.endswith(f"Without this limit, {reason}")


@pytest.mark.parametrize("after, reason", [
    ("; true", "a signal ended a simulation"), ("; false", "a signal ended a simulation")])
def test_a_simulation_that_is_stopped_from_outside(project, after, reason):
    """vvp ends with exit code 0 after SIGTERM."""
    bench = BENCH.replace("CHECK\n", "if (i == 6 && !wide) begin $display(\"stop me\"); $fflush; forever #0; end\n")
    wait = "until grep -q 'stop me' out; do sleep 0.05; done"
    test = (f"iverilog -g2012 -o sim.vvp rtl/d.v tb.v && if {BUG}; then vvp -n sim.vvp > out & {wait}; kill $!; wait $!{after}; "
            "else vvp -n sim.vvp; fi")
    code, found, text = project(bench=bench, test=test)
    assert found == {UNCLEAR: 1} and reason in text, text


def test_a_simulation_that_crashes_is_not_caught(project):
    test = (f"iverilog -g2012 -o sim.vvp rtl/d.v tb.v && if {BUG}; then ulimit -t 1; "
            "vvp -n sim.vvp +forever; else vvp -n sim.vvp; fi")
    bench = BENCH.replace("  $display", '  while ($test$plusargs("forever")) i = i + 1;\n  $display')
    code, found, text = project(CHECKS.replace("$fatal(1, ", "$display("), bench=bench, test=test)
    assert found == {UNCLEAR: 1} and "a signal ended a simulation" in text, text


def test_a_simulation_without_the_module_counts_too(project):
    other = "module other; initial begin #1 ; while (1) ; end endmodule"
    test = (f"{RUN} && if {BUG}; then echo '{other}' > other.v; iverilog -o other.vvp other.v; vvp -n other.vvp & sleep 0.3; "
            "kill -KILL $!; true; fi")
    code, found, text = project(test=test)
    assert found == {UNCLEAR: 1} and "how a simulation ended" in text, text


def test_only_the_real_time_ran_out(project):
    code, found, text = project(test=f"{RUN} && if {BUG}; then sleep 60; fi")
    assert found == {UNCLEAR: 1} and "the real time ran out" in text, text


@pytest.mark.parametrize("command, group, words", [
    ("exit 1", NO_BUILD, "With this edit, no simulation started. It says nothing about the tests."),
    ("sleep 60", UNCLEAR, "the real time ran out before a simulation started"),
    ("exit 0", UNCLEAR, "bugcheck has no record of a simulation")])  # an old build, or another copy of the file
def test_no_simulation(project, command, group, words):
    code, found, text = project(test=f"if {BUG}; then {command}; fi; {RUN}")
    assert found == {group: 1} and words in text, text


def test_simulations_in_another_order(project):
    """The example of the plan, with a real project."""
    bench = BENCH.replace("CHECK\n", "if (i > most) $finish;\n").replace(
        "integer i;", 'integer i, most; initial begin most = $fopen("short", "r"); most = most ? 4 : 9; end')
    first, second = "touch short; vvp -n sim.vvp; rm short", "vvp -n sim.vvp"
    test = f"iverilog -g2012 -o sim.vvp rtl/d.v tb.v && if {BUG}; then {second} && {first}; else {first}; {second}; fi"
    code, found, text = project(bench=bench, test=test)
    assert found == {UNCLEAR: 1} and "does not know which one belongs to which" in text, text


def test_only_unknown_values(project):
    design = """`timescale 1ns/1ps
module d(input clk, output reg [3:0] q = 0, output reg wide = 0);
reg never_set;
always @(posedge clk) begin if (q == 5) wide <= never_set; q = q + 1; end
endmodule
"""
    code, found, text = project(design=design)
    assert found == {UNCLEAR: 2} and "only different by unknown values" in text, text


def test_two_runs_that_disturb_each_other(project, tmp_path):
    """Both copies build into the same file outside, so one could simulate the bug of the other."""
    shared = tmp_path / "temp" / "sim.vvp"
    test = f"iverilog -g2012 -o {shared} rtl/d.v tb.v && sleep 0.3 && vvp -n {shared}"
    check = 'if (wide) $fatal(1, "wide is wrong");'
    # Of the two bugs, only "&&" to "||" changes something
    code, found, text = project(check, test=test, design=COUNT.replace("q >= 3", "q > 3 && 1'b0"), options=["--jobs", "2"])
    shared.unlink()
    assert "So everything runs one at a time now" in text and found == {CAUGHT: 1, NEVER: 1}, text


def test_an_output_of_a_part_that_is_switched_off(project):
    code, found, text = project(design=COUNT.replace("q >= 3;", "ON ? q >= 3 : 1'b0;").replace(
        "module d(", "module d #(parameter ON = 0) ("))
    assert found == {NEVER: 1}, text


def test_an_output_that_is_not_connected(project):
    """It really changes, and bugcheck cannot know that nobody needs it. So it only says what it saw."""
    code, found, text = project(bench=BENCH.replace(".wide(wide)", ".wide()"))
    assert found == {CHANGED: 1} and "not marked, so nobody has decided if it matters: 1" in text, text
    assert "`wide` of `tb.dut` was 1 at 0 ns. In the good design it was 0. This test command still passed." in text


def test_our_own_lines_must_not_decide(project):
    """These tests pass only with our recording lines in the design."""
    code, found, text = project(test=f"{RUN} && {{ grep -q bugcheck__record rtl/d.v || ! {BUG}; }}")
    assert found == {UNCLEAR: 1} and "the tests passed with this bug, but not without our recording lines" in text, text


OURS = "grep -q follow.py $(command -v vvp)"  # in a test command: is this vvp the one of bugcheck?


@pytest.mark.parametrize("then, why", [
    ("false", "the tests passed with this bug while bugcheck recorded, but not without bugcheck"),
    ("sleep 100", "without any part of bugcheck, the time ran out"),
    ("echo TIMEOUT", "without any part of bugcheck, the test command ended without an error, but printed a line that looks like an error"),
    ("echo FAILED > result.txt", "without any part of bugcheck, the tests ended without an error, but a file has a new line")])
def test_a_miss_must_come_again_without_any_part_of_bugcheck(project, then, why):
    """These tests notice the bug only if they start the real vvp. In all other runs they miss it."""
    code, found, text = project(test=f"{RUN} && if {BUG} && ! {OURS}; then {then}; fi")
    assert found == {UNCLEAR: 1} and why in text, text


def test_the_run_without_bugcheck_comes_last(project, tmp_path):
    """Four runs for a bug that nobody notices. Only the last one has nothing of bugcheck in it."""
    test = f"{RUN} && if {BUG}; then {OURS}; echo $? $(grep -c bugcheck__ rtl/d.v) >> {tmp_path}/runs; fi"
    code, found, text = project(test=test)
    runs = [line.split() for line in (tmp_path / "runs").read_text().splitlines()]
    assert found == {CHANGED: 1} and [(ours, lines != "0") for ours, lines in runs] == [
        ("0", True), ("0", True), ("0", False), ("1", False)], text


def test_a_caught_bug_runs_once(project, tmp_path):
    code, found, text = project(CHECKS, test=f"if {BUG}; then echo >> {tmp_path}/runs; fi; {RUN}")
    assert found == {CAUGHT: 1} and (tmp_path / "runs").read_text() == "\n", text


def test_a_second_run_must_agree(project, tmp_path):
    """The tests find the bug only the second time."""
    test = f"{RUN} && if {BUG}; then echo >> {tmp_path}/runs; test $(wc -l < {tmp_path}/runs) != 2; fi"
    code, found, text = project(test=test)
    assert found == {UNCLEAR: 1} and "in a second run the answer was not the same: caught" in text, text


# No answer for the whole file

def test_random_tests_give_no_answer(project):
    bench = BENCH.replace("integer i;", "integer i; parameter SEED = 0;").replace("#2 $finish", "#(SEED) $finish")
    code, found, text = project(CHECKS, bench=bench, test=RUN.replace("-o", "-Ptb.SEED=$$ -o"))  # the number of the shell
    assert code == 2 and not found and "two runs with the good design did not give the same records" in text, text


def test_the_good_design_must_still_pass_at_the_end(project, tmp_path):
    test = f"{RUN} && if ! {BUG}; then echo >> {tmp_path}/good; test $(wc -l < {tmp_path}/good) -lt 4; fi"
    code, found, text = project(CHECKS, test=test)
    assert code == 2 and not found and "the tests passed with the good design before, but not this time" in text, text


def test_a_command_that_hides_errors_gets_no_answer(project):
    code, found, text = project(CHECKS, test=f"{RUN} || true")
    assert code == 2 and not found, text


def test_a_slow_run_with_the_deliberate_error_is_no_proof(project):
    code, found, text = project(CHECKS, test=f"grep -q deliberate rtl/d.v && sleep 60; {RUN}")
    assert code == 2 and "does not know if the tests fail then" in text, text


def test_a_module_without_a_place(project):
    code, found, text = project(design="module d(input clk, output [3:0] q, output wide); endmodule\n")
    assert code == 2 and "module d has no place for a planted bug" in text


def test_both_rounds_give_the_same_text(project, capsys, tmp_path):
    first = project()[2]
    capsys.readouterr()
    plant.main(["--project", str(tmp_path / "project"), "--file", "rtl/d.v", "--test", RUN, "--jobs", "1"])
    second = capsys.readouterr().out
    assert second and first.startswith(second)


# The FIFO of the plan. The two numbers were fixed before anything ran

@pytest.mark.parametrize("tests, unnoticed", [("good", 0), ("weak", 1)])
def test_the_fifo_of_the_plan(capsys, tests, unnoticed):
    test = f"{shlex.quote(sys.executable)} -m pytest -q -p no:cacheprovider tb/{tests}"
    code = plant.main(["--project", str(FIFO), "--file", "rtl/fifo.v", "--test", test, "--jobs", "1"])
    text = capsys.readouterr().out
    assert code == 0 and text.startswith("rtl/fifo.v, module fifo: 20 planted bugs, one at a time\n")
    assert groups(text).get(CHANGED, 0) == unnoticed, text
    if unnoticed:
        assert "27, turned comparison\n    - assign nearly_full = count >= 3;" in text.split(CHANGED.upper())[1], text
