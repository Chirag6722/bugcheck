"""Every number on our pages comes from a saved file or has a reason: see check_numbers.py. Here each number is changed once, and the
check must notice it. Only the last test needs Icarus Verilog."""

import copy
import json
import re
import subprocess
import sys

import pytest

import check_numbers
from check_numbers import BOARD, INDEX, README, SAMPLE, UNITS, Broken, Check, Facts

PAGES = check_numbers.read_pages()
FACTS = Facts()
NEXT = {"half": "third", "both": "three", "once": "twice", "twice": "once", "first": "second", "second": "third", "third": "fourth", "none": "one",
        "a few seconds": "a few minutes", "a minute": "an hour"}
NUMBERS = [(page, number) for page in PAGES for number in Check(PAGES, FACTS).numbers[page]]


def problems(page, raw):
    return Check({**PAGES, page: raw}, FACTS).run()


def others(number):
    """Wrong numbers of the same kind."""
    if number[-1].isdigit():
        last = int(number[-1])
        return {number[:-1] + str((last + 1) % 10), number[:-1] + str((last - 1) % 10), "7" if number != "7" else "8", number + "0"}
    small = number.lower()
    found = {UNITS[max(0, UNITS.index(small) + step)] for step in (-1, 1, 2)} if small in UNITS else {NEXT[small]}
    return {each.capitalize() if number[0].isupper() else each for each in found}


def test_all_numbers_are_right(capsys):
    assert check_numbers.main() == 0, capsys.readouterr().out
    assert re.search(r"^ok: \d+ numbers", capsys.readouterr().out, re.M)


@pytest.mark.parametrize("page, number", NUMBERS, ids=lambda each: each if isinstance(each, str) else f"{each.start()}-{each[0]}")
def test_each_number_changed_once(page, number):
    """The answer must also name the page and the line."""
    raw = PAGES[page]
    line = raw.count("\n", 0, number.start()) + 1
    for other in others(number[0]):
        found = problems(page, raw[:number.start()] + other + raw[number.end():])
        assert any(each.startswith(f"{page}:{line}: ") for each in found), (other, found)


def test_each_result_of_the_board_changed_once():
    raw = PAGES[BOARD]
    start = raw.index("const REC=")
    places = [start + found.start() for found in re.finditer(r"[a-z](?=[a-z]*')", raw[start:raw.index(";", start)])]
    assert len(places) == 30 == FACTS.results
    line = raw.count("\n", 0, start) + 1
    for at in places:
        for other in set("mcsn") - {raw[at]}:
            found = problems(BOARD, raw[:at] + other + raw[at + 1:])
            assert any(each.startswith(f"{BOARD}:{line}: ") for each in found), (at, other)


def test_two_names_of_the_board_changed_places():
    """Then a result would stand beside the wrong output."""
    for old, new in (("['Letter lost','LOST'],['Bad letter','BAD BYTE']", "['Letter lost','BAD BYTE'],['Bad letter','LOST']"),
                     ("'LOST', 'BAD BYTE'", "'BAD BYTE', 'LOST'")):
        assert PAGES[BOARD].count(old) == 1
        assert len(problems(BOARD, PAGES[BOARD].replace(old, new))) == 2


@pytest.mark.parametrize("page, before", [
    (README, "\n## Licence"), (INDEX, "</main>"), (INDEX, "</footer>"), (BOARD, "</section>\n</main>"), (SAMPLE, "</body>"),
])
@pytest.mark.parametrize("sentence", [
    "It finds 98 gaps.", "It finds ninety gaps.", "It finds half of all gaps.", "It is twice as good.", "It takes a few hours.",
    "It has four outputs, and its test passes.", "It has three outputs, and its test passes.", "It finds ½ of them.", "It finds 99% of them.",
    "It is tenfold better.", "It is the fifteenth try.", "It finds a couple of bugs.", "It takes an hour.",
    "It takes hours.", "It ends in seconds.", "It needs some minutes.", "It takes a whole minute.", "It doubles the time.",
    "The time is halved.", "The time is tripled.", "It finds tens of gaps.",
    "It needs hours for big designs.", "It runs for several hours.", "It saves hours of work.", "Minutes, not hours.",
])
def test_a_new_sentence_with_a_number(page, before, sentence):
    """Also a right number a second time: then nobody knows which of the two is meant."""
    assert PAGES[page].count(before) == 1
    assert problems(page, PAGES[page].replace(before, f"\n<p>{sentence}</p>{before}"))


@pytest.mark.parametrize("page, old, new", [
    (INDEX, 'aria-label="On this page"', 'aria-label="On this page, 4 parts"'),
    (INDEX, 'aria-label="On this page"', "aria-label='On this page, 4 parts'"),
    (INDEX, "<main>", "<main title=4>"),
    (INDEX, "<main>", '<META property="og:title" CONTENT="30 bugs"><main>'),
    (INDEX, "<main>", "<main>5 < 6"),
    (BOARD, "</style>", "main::after{content:'4 parts'}</style>"),
    (INDEX, "<title>bugcheck:", "<title>bugcheck 7:"),
    (INDEX, 'content="bugcheck breaks', 'content="bugcheck finds 9 gaps and breaks'),
    (INDEX, "Your tests can read", "&#53; of your tests can read"),
    (BOARD, "'Still waiting'", "'Still waiting for 3 letters'"),
    (BOARD, "`${v.length} of 15 bugs tried: ", "`${v.length} of 15 bugs in 2 chips tried: "),
    ("website/copy.js", 'say("Copied")', 'say("Copied 2 lines")'),
    ("website/fonts/board.css", "The table and the signal lines", "The table and the 6 signal lines"),
])
def test_a_number_in_a_place_that_is_easy_to_forget(page, old, new):
    assert old in PAGES[page] and problems(page, PAGES[page].replace(old, new, 1))


def test_a_new_page_is_not_forgotten():
    assert Check({**PAGES, "website/new.html": "<p>It finds 5 gaps.</p>"}, FACTS).run() == [
        'website/new.html:1: nothing proves the number "5" in "<p>It finds 5 gaps.</p>"']


@pytest.mark.parametrize("page, sentence", [(README, "It has three outputs, and its test passes."), (BOARD, "The test counted five letters and was happy.")])
def test_a_sentence_that_is_gone(page, sentence):
    """Then the check must be changed too. It must not go on and look at less than before."""
    assert "this sentence is there 0 times" in problems(page, PAGES[page].replace(sentence, ""))[0]


def test_the_pages_follow_the_saved_files(tmp_path, monkeypatch):
    """The right numbers come from the files: with another result in a file, the same pages are wrong."""
    for path in check_numbers.SAVED.iterdir():
        (tmp_path / path.name).write_bytes(path.read_bytes())
    monkeypatch.setattr(check_numbers, "SAVED", tmp_path)
    file = tmp_path / "recorded.json"
    good = json.loads(file.read_text())
    for test, pins in good["board"].items():
        for pin, did in pins.items():
            for name in did:
                data = copy.deepcopy(good)
                data["board"][test][pin][name] = "caught" if did[name] != "caught" else "missed"
                file.write_text(json.dumps(data))
                assert Check(PAGES).run(), (test, pin, name)
    for change in ({"tools": {"Icarus Verilog": "13.0", "Verilator": "5.020"}}, {"first picture of the board, milliseconds": [70000]}):
        file.write_text(json.dumps({**good, **change}))
        assert Check(PAGES).run(), change
    file.write_text(json.dumps(good))
    assert Check(PAGES).run() == []
    timer = tmp_path / "timer.json"
    timer.write_text(timer.read_text().replace('"passed"', '"failed"', 1))
    with pytest.raises(Broken, match="are not the same results"):
        Check(PAGES)


@pytest.mark.parametrize("name", ["timer", "timer-repaired"])
def test_bugcheck_still_gives_the_saved_results(tmp_path, monkeypatch, name):
    """The saved runs are real, and today's program gives the same. With real Icarus Verilog."""
    monkeypatch.setenv("PYTHONPATH", str(check_numbers.ROOT / "src"))
    saved = json.loads((check_numbers.SAVED / f"{name}.json").read_text())
    done = subprocess.run([sys.executable, "-m", "bugcheck", "--project", check_numbers.ROOT / "friend/example", "--file", "timer.v", "--test",
                           saved["designs"][0]["test"], "--json", tmp_path / "result.json"], capture_output=True, text=True)
    assert (tmp_path / "result.json").exists(), done.stdout + done.stderr
    assert json.loads((tmp_path / "result.json").read_text())["designs"] == saved["designs"]
    assert "\n".join(check_numbers.Run(name).table) in done.stdout
