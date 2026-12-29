"""The answer PIN NOT CHECKED, new in the rules number 4.

The tests still passed while an output was wrong on its pin. Only when the design itself used the wrong value too, a test failed or
the simulation did not end. These tests were written before the code.
"""

import copy
import itertools
import json
import re
import subprocess
import sys
import types

import pytest

from bugcheck import cli, github, report_page
from test_command import CHECKED, NOT_CHECKED, RUN, bugcheck, make_project, private_temp  # noqa: F401
from test_github import made_up, plain
from test_report_page import GOOD, counts, listed, make

PASSED, FAILED, NO_END, PIN, SAME, UNCLEAR = "passed", "failed", "did not end", "pin missed", "no change", "can't tell"
FAILS = "the tests pass if only the pin is wrong. If the design uses the wrong value too, a test fails"
ENDLESS = "the tests pass if only the pin is wrong. If the design uses the wrong value too, the simulation does not end"
BOTH = ("the tests pass if only the pin is wrong. If the design uses the wrong value too, a test fails with one break, and the "
        "simulation does not end with another one")
ONE_OF_THEM = "with at least one break, "  # because the others ended in another way
QUIET = (". At least once, the tests ended without an error, but not in their normal way: nothing was left to do, or they took more than "
         "three times as long")
MEANS = ("The tests still passed while this output was wrong on its pin, where tests and other modules see it. Only when the design itself "
         "used the wrong value too, a test failed or the simulation did not end.")
FIX = "Let a test read this pin and compare it with the right value."
NEXT = f"{FIX} If the design checks this signal itself, or if nobody uses this pin, you can leave it."

# The rule, written by hand. F failed, E did not end, P passed, M pin missed, N no change, U can't tell. The order of the three breaks
# and how often a word comes do not matter, so 41 lines are all 216 mixes.
RULE = """
F   CHECKED 0          FE  CHECKED? 2         FEP PARTLY CHECKED 1   FNU CAN'T TELL 2
E   CHECKED? 2         FP  PARTLY CHECKED 1   FEM CAN'T TELL 2       EPM PARTLY CHECKED 1
P   NOT CHECKED 1      FM  CAN'T TELL 2       FEN CHECKED? 2         EPN PARTLY CHECKED 1
M   PIN NOT CHECKED 2  FN  CHECKED 0          FEU CAN'T TELL 2       EPU PARTLY CHECKED 1
N   CAN'T TELL 2       FU  CAN'T TELL 2       FPM PARTLY CHECKED 1   EMN CAN'T TELL 2
U   CAN'T TELL 2       EP  PARTLY CHECKED 1   FPN PARTLY CHECKED 1   EMU CAN'T TELL 2
EM  CAN'T TELL 2       PN  NOT CHECKED 1      FPU PARTLY CHECKED 1   ENU CAN'T TELL 2
EN  CHECKED? 2         PU  CAN'T TELL 1       FMN CAN'T TELL 2       PMN PIN NOT CHECKED 1
EU  CAN'T TELL 2       MN  PIN NOT CHECKED 2  FMU CAN'T TELL 2       PMU CAN'T TELL 1
PM  PIN NOT CHECKED 1  MU  CAN'T TELL 2       PNU CAN'T TELL 1       MNU CAN'T TELL 2
NU  CAN'T TELL 2
"""
LETTERS = {FAILED: "F", NO_END: "E", PASSED: "P", PIN: "M", SAME: "N", UNCLEAR: "U"}
TABLE = {frozenset(letters): (result, int(code)) for letters, result, code in re.findall(r"\b([FEPMNU]{1,3}) +([A-Z' ]+\??) (\d)", RULE)}


# The rule alone

def test_the_table_has_every_mix():
    assert len(TABLE) == 6 + 15 + 20
    assert {frozenset(mix) for mix in itertools.product("FEPMNU", repeat=3)} == set(TABLE)


@pytest.mark.parametrize("did", itertools.product(LETTERS, repeat=3), ids=lambda did: "".join(LETTERS[each] for each in did))
def test_the_rule(did):
    result, code = TABLE[frozenset(LETTERS[each] for each in did)]
    assert cli.judge(list(did)) == result
    screen, found = cli.report("d.v", types.SimpleNamespace(name="d", hidden=[]), [("q", result, list(did), "")])
    assert found == code and f"\n{result}: 1 of 1 (q)" in screen


# The whole command. A small script plays the simulator: it ends as the name of its folder says. "top" is read by the design.

DESIGN = ("module d(input clk, output wire top);\nreg seen; always @(posedge clk) seen <= top;\nassign top = clk;\nendmodule\n")
PLAY = r'''
import json, os, re, sys, time
from pathlib import Path
plan, text, name = json.loads(sys.argv[1]), Path("d.v").read_text(), Path.cwd().parent.name
with open(plan["diary"], "a") as diary:
    print(name, file=diary)
seeds = os.environ["RANDOM_SEED"], os.environ["COCOTB_RANDOM_SEED"]
with open(plan["diary"] + "-seeds", "a") as diary:
    print(name, *seeds, file=diary)
# A third word is a random seed: then the test ends like this only with that seed
what = next((end for pattern, end, *seed in plan["ends"] if re.fullmatch(pattern, name) and seed in ([], [int(seeds[0])])), "pass")
if "deliberate error" in text:
    time.sleep(60 if plan.get("slow_error") else 0)
    sys.exit("d.v: syntax error")
found = re.search(r'"([^"]*)/started"', text)
if found:
    place = Path(found[1])
    (place / "started").touch()
    for note in plan["notes"] if name == "harmless" else ["wrong"]:
        (place / note).touch()
    if what == "endless":
        (place / "limit").touch()
if what == "quiet":  # nothing is left to do, and only the limit of bugcheck kept the simulation going
    (place / "late").touch()
if what == "slow":
    time.sleep(60)
if what == "fail":
    sys.exit("top is wrong")
if what == "error":
    print("ERROR: top is wrong")
print("PASS")
'''
NOTES = ["has-0-0", "has-1-0", "clock-1", "clock-400", "clock-950"]
INSIDE, AGAIN = ".*inside-the-design", ".*-once-more"


@pytest.fixture
def play(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(cli, "SPARE_SECONDS", 1)
    project, diary = tmp_path / "project", tmp_path / "diary"
    project.mkdir()
    (project / "d.v").write_text(DESIGN)
    (project / "play.py").write_text(PLAY)
    subprocess.run("git init -q && git add .", shell=True, cwd=project, check=True)

    def play(*ends, notes=NOTES, more=(), **plan):
        """Returns the exit code, the words of the row, its reason, the names of all runs in their order, and all that was printed."""
        diary.write_text("")
        plan = json.dumps({"ends": ends, "notes": notes, "diary": str(diary), **plan})
        code = cli.main(["--project", str(project), "--file", "d.v", "--test", f"{sys.executable} play.py '{plan}'", "--jobs", "1", *more])
        printed = capsys.readouterr()
        rows = [re.split(r"\s{2,}", line.strip()) for line in printed.out.splitlines() if line.startswith("  top ")]
        row = rows[0] if rows else [None] * 5
        return code, row[1:5], (row[5:] or [""])[0], diary.read_text().split(), printed.out + printed.err
    return play


def test_only_the_pin_is_missed(play):
    code, row, reason, _, text = play([INSIDE, "fail"])
    assert row == ["PIN NOT CHECKED", PIN, PIN, PIN] and reason == FAILS and code == 2, text
    assert "\nPIN NOT CHECKED: 1 of 1 (top)" in text and "CAN'T TELL" not in text
    assert f'"PIN NOT CHECKED" means: {MEANS}\nWhat to do next: {NEXT}\n' in text


def test_the_screen_does_not_say_leave_it_beside_a_complete_miss(play):
    """With "stuck at 0" the tests also passed when all of the design saw the wrong value. That is a gap, and nobody should leave it."""
    code, row, _, _, text = play([".*stuck-at-0-also-inside.*", "pass"], [INSIDE, "fail"])
    assert row == ["PIN NOT CHECKED", PIN, PASSED, PIN] and code == 1, text
    assert f"\nWhat to do next: {FIX}\n" in text and "you can leave it" not in text


@pytest.mark.parametrize("breaks, leave", [
    ([[PIN] * 3], True), ([[PASSED, PIN, PASSED]], False), ([[PIN] * 3, [PASSED, PIN, PASSED]], False), ([[PIN] * 3, [PASSED] * 3], True),
    ([[PIN] * 3, [PASSED, PIN, "failed"]], True)])
def test_the_sentence_is_true_for_every_pin_of_the_table(breaks, leave):
    """It stands only once below the table. An output with another answer has its own word, so it does not count here."""
    rows = [(f"out{number}", cli.judge(did), did, "") for number, did in enumerate(breaks)]
    text, _ = cli.report("d.v", types.SimpleNamespace(name="d", hidden=[]), rows)
    assert f"\nWhat to do next: {NEXT if leave else FIX}\n" in text and ("you can leave it" in text) == leave


def test_only_the_pin_runs_two_more_times_and_alone(play):
    """The run with the wrong value inside does not come again. And at the end the good design runs once more, because a test failed."""
    _, _, _, names, text = play([INSIDE, "fail"])
    pins = ["0-top-flipped", "0-top-stuck-at-0", "0-top-stuck-at-1"]
    begin = names.index(pins[0])
    first = [name for pin in pins for name in (pin, f"{pin}-also-inside-the-design")]
    again = [name for pin, seed in zip(pins, (139322, 278643, 417964)) for name in (f"{pin}-once-more", f"{pin}-random-seed-{seed}")]
    assert names[begin:] == [*first, *again, "good-again"] and "up to 6 more runs..." in text


def test_a_simulation_that_did_not_end_is_not_a_test_that_failed(play):
    code, row, reason, names, text = play([INSIDE, "endless"])
    assert row == ["PIN NOT CHECKED", PIN, PIN, PIN] and reason == ENDLESS and code == 2, text
    assert "too, a test fails" not in text and "noticed" not in text and names[-1] == "good-again"


def test_two_kinds_of_ends_inside(play):
    code, row, reason, _, text = play([".*0-also-inside.*", "endless"], [INSIDE, "fail"])
    assert row == ["PIN NOT CHECKED", PIN, PIN, PIN] and reason == BOTH and code == 2, text


@pytest.mark.parametrize("second, why", [("fail", FAILED), ("endless", NO_END), ("slow", "the time ran out")])
def test_a_miss_at_the_pin_that_does_not_come_again(play, second, why):
    code, row, reason, _, text = play([INSIDE, "fail"], ["0-top-stuck-at-1-once-more", second])
    assert row == ["CAN'T TELL", PIN, PIN, UNCLEAR] and reason.startswith(f"missed once, but in a second run alone: {why}"), text
    assert code == 2


def test_the_flip_that_does_not_come_again(play):
    code, row, reason, _, text = play([INSIDE, "fail"], ["0-top-flipped-once-more", "fail"])
    assert row == ["CAN'T TELL", UNCLEAR, PIN, PIN] and code == 2, text
    assert reason == "missed once, but in a second run alone and with the flip written in another way: failed"


def test_a_complete_miss_that_is_only_a_miss_at_the_pin_the_second_time(play):
    """As before: the two runs do not agree, so there is no answer."""
    code, row, reason, _, text = play([".*inside-the-design-once-more", "fail"])
    assert row == ["CAN'T TELL", *[UNCLEAR] * 3] and code == 2, text
    assert reason == (f"flipped: missed once, but in a second run alone and with the flip written in another way: {FAILS}; "
                      f"stuck at 0 and stuck at 1: missed once, but in a second run alone: {FAILS}")


# A test can look at a pin only with some random seeds. So a miss at the pin comes a third time, with another seed.

FLIP, LOW, HIGH = 139321, 278642, 417963  # what bugcheck adds to the seed of the user for the third run
LOOKS_AT_THE_PIN = "0-top-(flipped|stuck-at-[01])(-once-more|-random-seed-.*)?"


def third(seed, what=FAILED):
    return f"missed two times, but in a third run with random seed {seed}: {what}"


def about(seed):
    return (f"Maybe your tests look at this pin only with some random seeds, or they fail with this seed also without the break. "
            f"To find out, run bugcheck again with --seed {seed}.")


@pytest.mark.parametrize("seed", [None, 5])
@pytest.mark.parametrize("more, did", [(FLIP, [UNCLEAR, PIN, PIN]), (LOW, [PIN, UNCLEAR, PIN]), (HIGH, [PIN, PIN, UNCLEAR]),
                                       (1, [PIN] * 3), (9, [PIN] * 3)])
def test_a_test_that_looks_at_the_pin_only_with_one_seed(play, seed, more, did):
    """The last two are the known limit: bugcheck tries only one other seed for each break."""
    options = () if seed is None else ("--seed", str(seed))
    looks = (seed or 1) + more
    code, row, reason, _, text = play([LOOKS_AT_THE_PIN, "fail", looks], [INSIDE, "fail"], more=options)
    found = UNCLEAR in did
    assert row == ["CAN'T TELL" if found else "PIN NOT CHECKED", *did] and code == 2, text
    assert reason == (third(looks) if found else FAILS), text
    assert (f'\nAbout "in a third run": {about(looks)}\n' in text) == found and ("Maybe your tests" in text) == found, text


@pytest.mark.parametrize("seed", [1, 5])
def test_only_the_third_run_gets_another_seed(play, tmp_path, seed):
    """The second run needs the old one. It finds two copies that disturbed each other, and it writes "flipped" in the other way."""
    play([INSIDE, "fail"], more=["--seed", str(seed)])
    given = {name: seeds for name, *seeds in map(str.split, (tmp_path / "diary-seeds").read_text().splitlines())}
    others = {f"0-top-{how}-random-seed-{seed + more}": [str(seed + more)] * 2
              for how, more in (("flipped", FLIP), ("stuck-at-0", LOW), ("stuck-at-1", HIGH))}
    assert given == {name: [str(seed)] * 2 for name in given} | others and set(others) < set(given)
    assert {"good", "harmless", "good-again", "0-top-flipped", "0-top-flipped-once-more"} < set(given)


@pytest.mark.parametrize("seed", [1, 5])
@pytest.mark.parametrize("run, did, why", [
    ("0-top-flipped-once-more", [UNCLEAR, PIN, PIN], "missed once, but in a second run alone and with the flip written in another way: failed"),
    ("0-top-stuck-at-0-once-more", [PIN, UNCLEAR, PIN], "missed once, but in a second run alone: failed")],
    ids=["it sees only the second way of flipped", "another copy disturbed the first run"])
def test_a_test_that_looks_only_with_the_seed_of_the_user(play, seed, run, did, why):
    """With another seed it would not look. So the second run must keep the seed, or these two get a new false answer."""
    code, row, reason, names, text = play([run, "fail", seed], [INSIDE, "fail"], more=["--seed", str(seed)])
    assert row == ["CAN'T TELL", *did] and reason == why and code == 2, text
    assert not any(name.startswith(run.removesuffix("once-more") + "random") for name in names) and "Maybe your tests" not in text


@pytest.mark.parametrize("end, why", [("fail", FAILED), ("endless", NO_END), ("slow", "the time ran out"),
                                      ("error", "the tests printed an error but did not fail")])
def test_the_third_run_ends_in_any_other_way(play, end, why):
    code, row, reason, names, text = play([".*-random-seed-278643", end], [INSIDE, "fail"])
    assert row == ["CAN'T TELL", PIN, UNCLEAR, PIN] and reason.startswith(third(278643, why)) and code == 2, text
    assert names[-1] == "good-again" and about(278643) in text


def test_the_third_run_ends_with_an_error_for_all_breaks(play):
    """For example if the tests fail with every other seed, also without a break. Then nobody knows if they look at the pin."""
    code, row, reason, _, text = play([".*-random-seed-.*", "fail"], [INSIDE, "fail"])
    assert row == ["CAN'T TELL", *[UNCLEAR] * 3] and code == 2, text
    assert reason == f"flipped: {third(139322)}; stuck at 0: {third(278643)}; stuck at 1: {third(417964)}"
    assert ("or they fail with these seeds also without the break. To find out, run bugcheck again with --seed 139322 and with --seed "
            "278643 and with --seed 417964.") in text


@pytest.mark.parametrize("end", ["fail", "endless"])
def test_no_hint_about_the_command_beside_a_third_run_that_failed(play, end):
    text = play([".*-random-seed-139322", end], [INSIDE, "endless"])[4]
    assert ('The table above never says "failed".' in text) == (end == "endless"), text


def test_a_complete_miss_gets_no_third_run(play):
    code, row, _, names, text = play()
    assert row == ["NOT CHECKED", *[PASSED] * 3] and code == 1 and not any("seed" in name for name in names), text
    assert "up to 6 more runs..." in text and "another random seed" not in text


def test_the_page_and_the_github_check_name_the_other_seed(tmp_path):
    rows = [("level", "CAN'T TELL", [UNCLEAR, PIN, PIN], third(139322)), GOOD_ONE]
    html = make(tmp_path, data_with(4, *rows))[1]
    assert f"<strong>What to do next:</strong> {about(139322)}</p>" in html
    assert "<dd>1. If the tests missed a break only at the pin, bugcheck gave them another one in a third run.</dd>" in html
    assert f"Not clear (flipped): `{third(139322)}`. {about(139322)} |" in plain(made_up(tmp_path, rows)[0])


def test_the_page_says_nothing_about_another_seed_if_there_was_none(tmp_path):
    rows = [GOOD_ONE, ("level", "CAN'T TELL", [UNCLEAR] * 3, "missed once, but in a second run alone: failed")]
    html = make(tmp_path, data_with(4, *rows))[1]
    assert "<dd>1</dd>" in html and "in a third run" not in html and "Maybe your tests" not in html + made_up(tmp_path, rows)[0]


# Mixes

@pytest.mark.parametrize("pin, word", [("fail", FAILED), ("endless", NO_END)])
@pytest.mark.parametrize("inside, why", [("fail", FAILS), ("endless", ENDLESS)])
def test_one_break_is_noticed_at_the_pin(play, pin, word, inside, why):
    """A test does look at this pin, so PIN NOT CHECKED would be false."""
    code, row, reason, _, text = play(["0-top-stuck-at-0", pin], [INSIDE, inside])
    assert row == ["CAN'T TELL", PIN, word, PIN] and reason == ONE_OF_THEM + why and code == 2, text


def test_one_break_is_missed_completely(play):
    code, row, reason, names, text = play([".*stuck-at-0-also-inside.*", "pass"], [INSIDE, "fail"])
    assert row == ["PIN NOT CHECKED", PIN, PASSED, PIN] and reason == ONE_OF_THEM + FAILS and code == 1, text
    assert "0-top-stuck-at-0-also-inside-the-design-once-more" in names  # a complete miss still comes again completely


def test_all_three_kinds(play):
    code, row, reason, _, text = play(["0-top-stuck-at-1", "fail"], [".*stuck-at-0-also-inside.*", "pass"], [INSIDE, "fail"])
    assert row == ["PARTLY CHECKED", PIN, PASSED, FAILED] and reason == ONE_OF_THEM + FAILS and code == 1, text


def test_a_break_that_changes_nothing(play):
    code, row, reason, _, text = play([INSIDE, "fail"], notes=[note for note in NOTES if note != "has-1-0"])
    assert row == ["PIN NOT CHECKED", PIN, SAME, PIN] and reason == FAILS and code == 2, text


# Any other doubt: no new answer

def test_the_time_runs_out_with_the_wrong_value_inside(play):
    code, row, reason, _, text = play([".*flipped-also-inside.*", "slow"], [INSIDE, "fail"])
    assert row == ["CAN'T TELL", UNCLEAR, PIN, PIN] and code == 2, text
    assert reason.startswith("with the wrong value inside the design too, the time ran out")


def test_bits_without_a_value(play):
    code, row, reason, _, text = play([INSIDE, "fail"], notes=[*NOTES, "unknown-0"])
    assert row == ["CAN'T TELL", UNCLEAR, PIN, PIN] and "some bits had no value (X)" in reason and code == 2, text


def test_the_good_design_fails_at_the_end(play):
    code, row, _, _, text = play([INSIDE, "fail"], ["good-again", "fail"])
    assert code == 2 and row == [None] * 4 and "at the end, the tests failed on the good design too" in text


def test_a_command_that_may_never_fail(play):
    """The time ran out with the deliberate error, so nothing shows that this command can report a failure. A miss then says nothing."""
    code, row, _, _, text = play([INSIDE, "endless"], slow_error=True)
    assert code == 2 and row == [None] * 4 and "does not know if this test command can report a failure" in text
    code, row, reason, _, text = play([INSIDE, "fail"], slow_error=True)  # here a test failed, so it can
    assert row[0] == "PIN NOT CHECKED" and reason == FAILS and code == 2, text


def test_a_command_that_failed_with_the_wrong_value_inside(play):
    """The time ran out with the deliberate error, and one break was missed completely. But a test failed inside, so the command can fail."""
    code, row, reason, _, text = play([".*stuck-at-0-also-inside.*", "pass"], [INSIDE, "fail"], slow_error=True)
    assert row == ["PIN NOT CHECKED", PIN, PASSED, PIN] and reason == ONE_OF_THEM + FAILS and code == 1, text
    code, row, _, _, text = play([".*stuck-at-0-also-inside.*", "pass"], [INSIDE, "endless"], slow_error=True)
    assert code == 2 and row == [None] * 4 and "does not know if this test command can report a failure" in text


def test_the_hint_about_the_command(play):
    """If no test failed, maybe the command hides it. But if a reason says that a test fails, bugcheck has seen that it does not."""
    hint = 'The table above never says "failed".'
    assert hint in play([INSIDE, "endless"])[4] and hint not in play([INSIDE, "fail"])[4]
    assert hint not in play([".*flipped-also-inside.*", "fail"], [INSIDE, "endless"])[4]
    assert hint not in play(["0-top-stuck-at-0", "fail"], [INSIDE, "fail"])[4]


@pytest.mark.parametrize("ends, did, start", [
    ([["0-top-stuck-at-0", "quiet"]], [PIN] * 3, ""),
    ([["0-top-stuck-at-0", "quiet"], [".*stuck-at-0-also-inside.*", "pass"]], [PIN, PASSED, PIN], ONE_OF_THEM),  # beside a complete miss
    ([["0-top-stuck-at-0", "quiet"], ["0-top-stuck-at-1", "fail"]], [PIN, PIN, FAILED], ONE_OF_THEM)])
def test_the_remark_about_a_quiet_end_is_not_lost(play, ends, did, start):
    """The test may look at the pin, and only never finish. So "let a test read this pin" alone would be the wrong advice."""
    code, row, reason, _, text = play(*ends, [INSIDE, "fail"])
    assert row[1:] == did and reason == start + FAILS + QUIET, text


# With real Icarus. The second module of a test bench compares nothing, or the pin

COPY = """`timescale 1ns/1ps
module d(input clk, output wire [3:0] count, output wire last);
reg [3:0] c = 0; assign count = c; assign last = count == 9;
always @(posedge clk) c <= last ? 0 : count + 1;
endmodule
"""
LOOKS = """`timescale 1ns/1ps
module bench; reg clk = 0; wire [3:0] count; wire last; integer i, n = 0; d dut(.clk(clk), .count(count), .last(last));
always #5 clk = ~clk;
initial begin for (i = 1; i < 40; i = i + 1) begin @(negedge clk); if (last !== (i % 10 == 9)) $fatal(1, "last is wrong"); {check} end
  $finish; end
endmodule
"""


@pytest.mark.parametrize("check, row, code", [
    ("", ["PIN NOT CHECKED", PIN, PIN, PIN, FAILS], 2),
    ('if (count !== i % 10) $fatal(1, "count is wrong");', CHECKED, 0),
    ('if (i == 10 && count !== 0) $fatal(1, "count is wrong");', ["CAN'T TELL", FAILED, PIN, FAILED, ONE_OF_THEM + FAILS], 2)],
    ids=["nobody looks", "a test compares it", "a test looks once"])
def test_a_counter_that_the_design_reads(tmp_path, capsys, check, row, code):
    project = make_project(tmp_path, "", COPY)
    (project / "tb.v").write_text(LOOKS.replace("{check}", check))
    found, rows, text = bugcheck(capsys, project)
    assert rows["count"] == row and rows["last"] == CHECKED and found == code, text


@pytest.mark.parametrize("looks, row", [
    (139322, ["CAN'T TELL", UNCLEAR, PIN, PIN, third(139322)]), (278643, ["CAN'T TELL", PIN, UNCLEAR, PIN, third(278643)]),
    (417964, ["CAN'T TELL", PIN, PIN, UNCLEAR, third(417964)]), (10, ["PIN NOT CHECKED", PIN, PIN, PIN, FAILS])])
def test_a_counter_and_a_test_with_random_seeds(tmp_path, capsys, looks, row):
    """The same with a simulator. The test bench gets its seed as many projects do it."""
    project = make_project(tmp_path, "", COPY)
    check = 'if (seed == LOOKS && count !== i % 10) $fatal(1, "count is wrong");'.replace("LOOKS", str(looks))
    bench = LOOKS.replace("{check}", check).replace("integer i,", "integer seed, i,")
    (project / "tb.v").write_text(bench.replace("initial begin", 'initial begin if (!$value$plusargs("seed=%d", seed)) $fatal; ', 1))
    found, rows, text = bugcheck(capsys, project, f"{RUN} +seed=$RANDOM_SEED")
    assert rows["count"] == row and rows["last"] == CHECKED and found == 2, text


def test_the_other_seeds_come_from_a_rule_and_not_from_trying():
    """The smallest number above 100,000 that is 1 more than a multiple of 60, and that moves the first $random by a quarter of its range."""
    first = (step for step in itertools.count(100_001) if step % 60 == 1 and abs(69069 * step % 2 ** 32 / 2 ** 32 - 0.25) <= 0.01)
    assert cli.SEED_STEP == next(first) == FLIP and (LOW, HIGH) == (2 * FLIP, 3 * FLIP)


@pytest.mark.parametrize("looks, did", [("$random(seed) > 0", [PIN, PIN, UNCLEAR]), ("seed % 2 == 0", [UNCLEAR, PIN, UNCLEAR])])
def test_a_test_that_decides_with_its_seed_if_it_looks(tmp_path, capsys, looks, did):
    """With seed 1 both do not look. Seeds side by side give nearly the same first $random, and an even step keeps every seed odd."""
    project = make_project(tmp_path, "", COPY)
    check = 'if (looks && count !== i % 10) $fatal(1, "count is wrong");'
    bench = LOOKS.replace("{check}", check).replace("integer i,", "reg looks; integer seed, i,")
    start = 'initial begin if (!$value$plusargs("seed=%d", seed)) $fatal; looks = LOOKS; '.replace("LOOKS", looks)
    (project / "tb.v").write_text(bench.replace("initial begin", start, 1))
    found, rows, text = bugcheck(capsys, project, f"{RUN} +seed=$RANDOM_SEED")
    assert rows["count"][:4] == ["CAN'T TELL", *did] and rows["last"] == CHECKED and found == 2, text


WAITS = """`timescale 1ns/1ps
module d(input clk, output wire done); reg r = 0; reg [3:0] n = 0; assign done = r;
always @(posedge clk) begin if (!done) n <= n + 1; if (n == 5) r <= 1; if (n > 8) $fatal(1, "the counter did not stop"); end
endmodule
"""
WAITS_BENCH = """`timescale 1ns/1ps
module bench; reg clk = 0; wire done; d dut(.clk(clk), .done(done)); initial repeat (24) #5 clk = ~clk;
initial begin wait (done === 1); $display("PASS"); $finish; end
endmodule
"""


def test_a_test_that_waits_for_the_pin_and_never_finishes(tmp_path, capsys):
    """The clock stops after 12 clocks, so the simulation ends without PASS and without an error."""
    project = make_project(tmp_path, "", WAITS)
    (project / "tb.v").write_text(WAITS_BENCH)
    code, rows, text = bugcheck(capsys, project)
    assert rows["done"] == ["PIN NOT CHECKED", PASSED, PIN, PASSED, ONE_OF_THEM + FAILS + QUIET] and code == 1, text


# The saved file, the page and the GitHub check

def data_with(rules, *outputs):
    data = copy.deepcopy(GOOD)
    data["run"]["rules"] = rules
    data["designs"][0]["outputs"] = [
        {"name": name, "result": result, "breaks": dict(zip(report_page.BREAKS, did)), **({"reason": reason} if reason else {})}
        for name, result, did, reason in outputs]
    return data


ONLY_PIN = ("level", "PIN NOT CHECKED", [PIN] * 3, FAILS)
ONLY_PIN_ENDLESS = ("level", "PIN NOT CHECKED", [PIN] * 3, ENDLESS)
GOOD_ONE = ("full", "CHECKED", [FAILED] * 3, "")


def test_the_page(tmp_path):
    code, html = make(tmp_path, data_with(4, GOOD_ONE, ONLY_PIN))
    assert code == 0 and counts(html) == {"PIN NOT CHECKED": 1, "CHECKED": 1}
    assert "<h1>1 of 2 outputs can be wrong on the pin, and the tests still pass.</h1>" in html
    assert "What is wrong, and how to fix it" not in html  # a hint, not an accusation, as the exit code
    assert '<p class="result part">' in html and '<td class="part">not noticed on the pin</td>' in html
    assert [name for name, _, _ in listed(html)] == ["level", "full"]
    assert f"{FAILS}" in listed(html)[0][2] and f"What to do next: {NEXT}" in listed(html)[0][2]
    assert f"“PIN NOT CHECKED” means: {MEANS}" in html


def test_the_order_and_the_first_sentence(tmp_path):
    rows = [("a", "CHECKED?", [NO_END] * 3, ""), ("b", "CAN'T TELL", [UNCLEAR] * 3, "a reason"), ONLY_PIN,
            ("c", "PARTLY CHECKED", [PASSED, FAILED, FAILED], ""), ("d", "NOT CHECKED", [PASSED] * 3, "")]
    html = make(tmp_path, data_with(4, *rows))[1]
    assert [name for name, _, _ in listed(html)] == ["d", "c", "level", "b", "a"]
    assert list(counts(html)) == ["NOT CHECKED", "PARTLY CHECKED", "PIN NOT CHECKED", "CAN'T TELL", "CHECKED?"]
    assert "<h1>2 of 5 outputs can be wrong, and the tests still pass.</h1>" in html
    html = make(tmp_path, data_with(4, *rows[:3]))[1]
    assert "<h1>1 of 3 outputs can be wrong on the pin, and the tests still pass.</h1>" in html


def test_a_complete_miss_beside_the_pin_is_a_problem(tmp_path):
    """The exit code is 1 then, so the page says it too."""
    html = make(tmp_path, data_with(4, ("level", "PIN NOT CHECKED", [PIN, PASSED, PIN], ONE_OF_THEM + FAILS)))[1]
    advice = listed(html)[0][2]
    assert "What is wrong, and how to fix it" in html and "How to fix it:" in advice
    assert "When it is stuck at 0, the tests notice nothing." in advice and FIX in advice
    assert "you can leave it" not in advice  # a complete miss is a gap, also if the design checks this signal
    assert "If only its pin is flipped or stuck at 1, the tests notice nothing either." in advice
    assert "No test fails when this output is wrong" not in advice and "In at least one run" not in advice


def test_no_text_says_that_a_test_failed_if_the_simulation_only_did_not_end(tmp_path):
    html = make(tmp_path, data_with(4, ONLY_PIN_ENDLESS))[1]
    page, _ = made_up(tmp_path, [ONLY_PIN_ENDLESS])
    for text in html, plain(page):
        assert ENDLESS in text and "too, a test fails" not in text and "tests noticed" not in text


@pytest.mark.parametrize("rules", [1, 2, 3])
@pytest.mark.parametrize("output, word", [(("q", "PIN NOT CHECKED", [FAILED] * 3, ""), "PIN NOT CHECKED"),
                                          (("q", "CAN'T TELL", [PIN, FAILED, FAILED], FAILS), PIN)], ids=["result", "break"])
def test_new_words_do_not_belong_to_old_rules(tmp_path, capsys, rules, output, word):
    code, html = make(tmp_path, data_with(rules, output))
    assert code == 2 and html is None and f'"{word}" does not belong to the rules {rules}' in capsys.readouterr().err


def test_a_file_of_version_0_1_keeps_its_answer(tmp_path):
    old = "noticed only when the design itself also saw the wrong value"
    html = make(tmp_path, data_with(3, ("full", "CAN'T TELL", [UNCLEAR] * 3, old), ("busy", "CHECKED?", [NO_END] * 3, "")))[1]
    assert counts(html) == {"CAN'T TELL": 1, "CHECKED?": 1} and old in html and "PIN NOT CHECKED" not in html
    assert "(Version 3 of these rules.)" in html and "only at the pin" not in html


def test_the_new_rules_are_explained(tmp_path):
    html = make(tmp_path, data_with(4, ONLY_PIN))[1]
    assert "(Version 4 of these rules.)" in html and "only at the pin" in html and report_page.NEWEST_RULES == 4


def test_own_advice_for_a_pin(tmp_path, capsys):
    texts = {"format": "bugcheck texts 1", "signals": {"d": {"level": {"how to fix it": "Read it after each write.",
                                                                       "only while": "PIN NOT CHECKED"}}}}
    html = make(tmp_path, data_with(4, ONLY_PIN), texts)[1]
    assert f"{NEXT} Read it after each write." in listed(html)[0][2] and "not on this page" not in capsys.readouterr().err
    texts["most serious"] = {"module": "d", "output": "level", "text": "This is bad.", "only while": "PIN NOT CHECKED"}
    html = make(tmp_path, data_with(4, ONLY_PIN), texts)[1]
    assert "This is bad." not in html  # it is a hint, and never the most serious problem
    assert "bugcheck found no missed break of level of d, only its pin was missed" in capsys.readouterr().err


def test_the_github_check(tmp_path):
    page, colour = made_up(tmp_path, [GOOD_ONE, ("near", "NOT CHECKED", [PASSED] * 3, ""), ONLY_PIN])
    assert colour == github.GREEN and page.startswith("## bugcheck: 1 noticed, 1 not noticed on the pin, 1 not noticed\n"), page
    said = plain(page)
    row = next(line for line in said.splitlines() if line.startswith("| `level`"))
    assert row == ("| `level` | **not noticed on the pin** | bugcheck changed only the pin, and the command still passed: flipped, stuck at 0, "
                   f"stuck at 1. `{FAILS}`. {NEXT} |")
    assert said.index("| `near`") < said.index("| `level`") < said.index("| `full`")


def test_the_github_check_does_not_say_leave_it_beside_a_complete_miss(tmp_path):
    said = plain(made_up(tmp_path, [("level", "PIN NOT CHECKED", [PIN, PASSED, PIN], ONE_OF_THEM + FAILS)])[0])
    assert "the command still passed: stuck at 0. bugcheck changed only the pin, and" in said and f"`{ONE_OF_THEM}{FAILS}`. {FIX} |" in said


@pytest.mark.parametrize("reason, warned", [(FAILS, False), (BOTH, False), (ONE_OF_THEM + FAILS, False), (ENDLESS, True)])
def test_the_pages_warn_about_the_command_only_if_no_test_failed(tmp_path, reason, warned):
    """A new person cannot understand "first check your test command" beside "a test fails"."""
    assert cli.INSIDE[FAILED] == FAILS and cli.INSIDE[NO_END] == ENDLESS
    rows = [("level", "PIN NOT CHECKED", [PIN] * 3, reason)]
    assert ("First check your test command." in make(tmp_path, data_with(4, *rows))[1]) == warned
    assert ("**First check your test command.**" in made_up(tmp_path, rows)[0]) == warned


def test_the_github_check_without_another_miss(tmp_path):
    page, _ = made_up(tmp_path, [ONLY_PIN])
    assert "This can be older than this change." in page
    assert "in 1 of 1 outputs" not in page


def test_the_words_of_a_mix_in_the_github_check(tmp_path):
    page, _ = made_up(tmp_path, [("a", "CAN'T TELL", [PIN, FAILED, PIN], ONE_OF_THEM + FAILS)])
    said = plain(page)
    assert "The command failed, as it should: stuck at 0" in said and f"Not clear: `{ONE_OF_THEM}{FAILS}`" in said
    assert "bugcheck changed only the pin, and the command still passed: flipped, stuck at 1" in said
