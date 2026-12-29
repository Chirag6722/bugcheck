"""Words on the screen and in the report that two beginners read wrongly."""

import copy
import json
from pathlib import Path

import pytest

from bugcheck import report_page
from test_command import private_temp  # noqa: F401
from test_never import seen
from test_pin_not_checked import NOTES, play  # noqa: F401
from test_report_page import GOOD, make

UNKNOWN = "unknown, because git does not know this file"
ALWAYS_0 = [note for note in NOTES if note != "has-1-0"]
NEVER = [note for note in NOTES if not note.startswith("has-")]


def test_the_failure_after_the_deliberate_error_is_good_news(play):  # noqa: F811
    text = play(["0-top-.*", "fail"])[4]
    assert "They fail, as they should: so they use this file. Now about 3 copies" in text and "so they use it" not in text


@pytest.mark.parametrize("notes, said, runs", [
    (NOTES, "so they use this file. Now about 3 copies, each with one output broken in one way...\n", 3),
    (ALWAYS_0, "so they use this file. Now about 2 copies, each with one output broken in one way. 1 break changes nothing in these tests, "
               "so it needs no run...\n", 2),
    (NEVER, "so they use this file. All 3 breaks change nothing in these tests, so they need no run.\n", 0),
])
def test_the_number_of_copies_is_the_number_of_runs(play, notes, said, runs):  # noqa: F811
    """A beginner read "about 15 copies", counted 13 lines and looked for the other two."""
    _, _, _, names, text = play(["0-top-.*", "fail"], notes=notes)
    assert said in text and len([name for name in names if name.startswith("0-top-")]) == runs, text


def facts(tmp_path, **run):
    data = copy.deepcopy(GOOD)
    data["project"]["version"] = run.pop("version", "1")
    data["run"].update(run)
    text = seen(make(tmp_path, {**data, "run": {name: value for name, value in data["run"].items() if value is not None}})[1])
    return text[text.index("Where do these results come from?"):]


def test_an_unknown_version_does_not_look_like_a_mistake(tmp_path):
    text = facts(tmp_path, version=UNKNOWN, bugcheck=UNKNOWN)
    assert "small. Version not known, because git does not know this file. This changes nothing in the results." in text
    assert "bugcheck version" in text and "not known, because git does not know this file" in text.split("bugcheck version")[1]
    assert "unknown" not in text and "small, version 1" in facts(tmp_path)


def test_no_line_without_a_value(tmp_path):
    assert "Simulator" not in facts(tmp_path, simulator=None) and "Simulatornone" in facts(tmp_path)


def test_the_seed_says_for_what_it_is(tmp_path):
    assert "Random seed for cocotb1" in facts(tmp_path)


SAVED = [path for path in sorted((Path(__file__).parent / "saved").glob("*.json")) if json.loads(path.read_text()).get("format") == report_page.FORMAT]


def test_there_are_saved_files():
    """Without a file, pytest would only skip the next test."""
    assert {"timer.json", "timer-repaired.json"} <= {path.name for path in SAVED}


@pytest.mark.parametrize("saved", SAVED, ids=lambda path: path.name)
def test_a_page_from_a_file_that_bugcheck_saved_itself(tmp_path, saved):
    """The other tests use a made-up file. It names a simulator, and a real one never does. So this page crashed, and nobody saw it."""
    assert report_page.main([str(saved), str(tmp_path / "page.html")]) == 0
    text = seen((tmp_path / "page.html").read_text(encoding="utf-8"))
    assert "Simulator" not in text and "All results of timer" in text
