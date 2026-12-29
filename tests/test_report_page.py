"""Tests for the report page. They need no simulator."""

import copy
import itertools
import json
import os
import re
import resource
import types
from html.parser import HTMLParser

import pytest

from bugcheck import cli, report_page

NO_DESCRIPTION = "There is no description of this signal."
GOOD = {
    "format": "bugcheck result 1",
    "project": {"name": "small", "version": "1"},
    "run": {"date": "2026-12-25", "bugcheck": "abc", "simulator": "none", "seed": 1, "source": "made up for this test"},
    "designs": [{"file": "rtl/d.v", "module": "d", "test": "pytest", "outputs": [
        {"name": "q", "result": "CHECKED", "breaks": {"flipped": "failed", "stuck at 0": "failed", "stuck at 1": "got stuck"}},
        {"name": "top", "result": "NOT CHECKED", "breaks": {"flipped": "passed", "stuck at 0": "no change", "stuck at 1": "passed"}},
        {"name": "half", "result": "PARTLY CHECKED", "breaks": {"flipped": "passed", "stuck at 0": "failed", "stuck at 1": "can't tell"}},
        {"name": "io", "result": "CAN'T TELL", "reason": "it works in both directions",
         "breaks": {"flipped": "-", "stuck at 0": "-", "stuck at 1": "-"}},
    ]}],
}
# Two designs in one file, as if bugcheck itself had saved them
TWO = {
    "format": "bugcheck result 1",
    "label": "Made up",
    "project": {"name": "pair", "version": "a" * 40},
    "run": {"date": "2026-12-26", "bugcheck": "b" * 40, "seed": 1, "source": "saved by bugcheck itself, with --json"},
    "designs": [
        {"file": "rtl/reader.v", "module": "reader", "test": "pytest tb/reader", "outputs": [
            {"name": "data", "result": "NOT CHECKED", "breaks": {"flipped": "passed", "stuck at 0": "passed", "stuck at 1": "passed"}},
            {"name": "ready", "result": "PARTLY CHECKED", "reason": "noticed only when the design itself also saw the wrong value",
             "breaks": {"flipped": "can't tell", "stuck at 0": "got stuck", "stuck at 1": "passed"}},
            {"name": "error", "result": "NOT CHECKED", "breaks": {"flipped": "passed", "stuck at 0": "no change", "stuck at 1": "passed"}},
        ]},
        {"file": "rtl/writer.v", "module": "writer", "test": "pytest tb/writer", "outputs": [
            {"name": "line", "result": "CHECKED", "breaks": {"flipped": "failed", "stuck at 0": "got stuck", "stuck at 1": "failed"}},
            {"name": "busy", "result": "NOT CHECKED", "breaks": {"flipped": "passed", "stuck at 0": "passed", "stuck at 1": "passed"}},
        ]},
    ],
    "notes": [],
}
TWO_TEXTS = {
    "format": "bugcheck texts 1",
    "most serious": {"module": "reader", "output": "data", "text": "Wrong data can get through.", "only while": "NOT CHECKED"},
    "signals": {"reader": {"data": {"what it does": "What came in.", "how to fix it": "Compare it.", "only while": "NOT CHECKED"}},
                "writer": {"line": {"what it does": "What goes out."}}},
}


class Page(HTMLParser):
    """Reads the tables, the visible text and everything that a browser would load."""

    def __init__(self, html):
        super().__init__()
        self.rows, self.loads, self.cell, self.words = [], [], None, []
        self.feed(html)

    def handle_starttag(self, tag, attributes):
        self.loads += [value for name, value in attributes if name in ("src", "href", "srcset", "data", "action")]
        if tag == "tr":
            self.rows.append([])
        if tag in ("td", "th"):
            self.cell = []

    def handle_endtag(self, tag):
        if tag in ("td", "th"):
            self.rows[-1].append(" ".join("".join(self.cell).split()))
            self.cell = None

    def handle_data(self, data):
        self.words.append(data)
        if self.cell is not None:
            self.cell.append(" " + data)


def make(tmp_path, data, texts=None):
    """Runs the program like a user does. Returns its exit code and the page, if there is one."""
    source, target, more = tmp_path / "results.json", tmp_path / "page.html", []
    source.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
    if texts is not None:
        (tmp_path / "texts.json").write_text(texts if isinstance(texts, str) else json.dumps(texts), encoding="utf-8")
        more = ["--texts", str(tmp_path / "texts.json")]
    code = report_page.main([str(source), str(target), *more])
    return code, target.read_text(encoding="utf-8") if target.exists() else None


def counts(html):
    """The big numbers on the first screen."""
    found = re.search(r'<ul class="counts">(.*?)</ul>', html, re.S)[1]
    return {result: int(count) for count, result in re.findall(r"<b>(\d+)</b> (.*?)</li>", found)}


def test_page_shows_every_result(tmp_path):
    code, html = make(tmp_path, TWO)
    assert code == 0 and [row for row in Page(html).rows if len(row) == 4 and row[0] != "Output"] == [
        ["data ✕ NOT CHECKED", "not noticed", "not noticed", "not noticed"],
        ["ready ~ PARTLY CHECKED", "can't tell", "noticed (test got stuck)", "not noticed"],
        ["error ✕ NOT CHECKED", "not noticed", "no change", "not noticed"],
        ["line ✓ CHECKED", "noticed (a test failed)", "noticed (test got stuck)", "noticed (a test failed)"],
        ["busy ✕ NOT CHECKED", "not noticed", "not noticed", "not noticed"]]
    assert counts(html) == {"NOT CHECKED": 3, "PARTLY CHECKED": 1, "CHECKED": 1}
    assert html.count("<p class=\"soft\">“No change” means: ") == 1  # only below the table that has it


def test_old_words_are_gone(tmp_path):
    for data in (GOOD, TWO):
        page = Page(make(tmp_path, data)[1])
        cells = {cell for row in page.rows if len(row) == 4 and row[0] != "Output" for cell in row[1:]}
        assert cells <= {"not noticed", "noticed (a test failed)", "noticed (test got stuck)", "no change", "can't tell", "-"}
        assert not re.search("[“\"][Pp]assed[”\"]|every break", " ".join(page.words), re.I)


def test_all_four_results_and_the_reason(tmp_path):
    code, html = make(tmp_path, GOOD)
    rows = [row[0] for row in Page(html).rows[1:]]
    assert code == 0
    assert rows == ["q ✓ CHECKED", "top ✕ NOT CHECKED", "half ~ PARTLY CHECKED", "io ? CAN'T TELL", "it works in both directions"]
    rows = [row[0] for row in Page(make(tmp_path, GOOD, texts())[1]).rows[1:]]  # one description is there, so the others are missing
    assert rows[1::2] == ["The number.", "The highest bit.", NO_DESCRIPTION, f"{NO_DESCRIPTION} it works in both directions"]


@pytest.mark.parametrize("result", report_page.RESULTS)
def test_page_never_works_out_a_result(tmp_path, result):
    # The breaks do not fit to most of these results. The page must still show what the file says.
    data = copy.deepcopy(GOOD)
    data["run"]["rules"] = report_page.NEWEST_RULES  # they know every result
    data["designs"][0]["outputs"] = [{**GOOD["designs"][0]["outputs"][1], "result": result, "reason": "a reason"}]
    code, html = make(tmp_path, data)
    assert code == 0 and Page(html).rows[1][0] == f"top {report_page.RESULTS[result][1]} {result}"
    assert counts(html) == {result: 1}


def test_page_loads_nothing(tmp_path):
    for data in (GOOD, TWO):
        html = make(tmp_path, data)[1]
        assert Page(html).loads == []
        assert not re.search(r"https?:|//|url\(|@import|<script|<link|<iframe", html)
        assert 'name="viewport" content="width=device-width' in html


def test_text_from_the_file_cannot_change_the_page(tmp_path):
    data, bad = copy.deepcopy(GOOD), '<script>alert("x")</script>&'
    data["label"], data["notes"] = bad, [bad]
    data["project"] = dict.fromkeys(data["project"], bad)
    data["run"] = {name: bad if name != "seed" else 1 for name in data["run"]}
    design = data["designs"][0]
    design["file"] = design["module"] = design["test"] = design["outputs"][3]["name"] = design["outputs"][3]["reason"] = bad
    code, html = make(tmp_path, data)
    assert code == 0 and "<script" not in html and bad in "".join(Page(html).words)


def broken(change):
    data = copy.deepcopy(GOOD)
    change(data, data["designs"][0], data["designs"][0]["outputs"][1])
    return data


BAD_FILES = {
    "missing result": (lambda d, m, o: o.pop("result"), 'd, output 2 ("top"): "result" is missing'),
    "unknown result": (lambda d, m, o: o.update(result="MAYBE"), 'd, output 2 ("top"): "result" is "MAYBE", but it must be one of'),
    "small letters": (lambda d, m, o: o.update(result="checked"), '"result" is "checked"'),
    "empty result": (lambda d, m, o: o.update(result=""), '"result" is ""'),
    "result is null": (lambda d, m, o: o.update(result=None), '"result" is null'),
    "result is a list": (lambda d, m, o: o.update(result=["CHECKED"]), '"result" is ["CHECKED"]'),
    "missing break": (lambda d, m, o: o["breaks"].pop("stuck at 0"), 'output 2 ("top"), breaks: "stuck at 0" is missing'),
    "unknown break": (lambda d, m, o: o["breaks"].update({"stuck at 0": "ok"}), '"stuck at 0" is "ok"'),
    "extra break": (lambda d, m, o: o["breaks"].update(slow="passed"), '"slow" is not a known field'),
    "no breaks": (lambda d, m, o: o.pop("breaks"), '"breaks" is missing'),
    "can't tell without a reason": (lambda d, m, o: o.update(result="CAN'T TELL"), 'CAN\'T TELL needs a "reason"'),
    "mistyped field": (lambda d, m, o: o.update(reasn="x"), '"reasn" is not a known field'),
    "no name": (lambda d, m, o: o.pop("name"), 'd, output 2: "name" is missing'),
    "output twice": (lambda d, m, o: o.update(name="q"), "this output is there twice"),
    "output is a text": (lambda d, m, o: m["outputs"].append("q"), "d, output 5 must be an object"),
    "no outputs": (lambda d, m, o: m.update(outputs=[]), '"outputs" must be a list with at least one entry'),
    "no designs": (lambda d, m, o: d.update(designs=[]), '"designs" must be a list with at least one entry'),
    "design twice": (lambda d, m, o: d["designs"].append(m), 'design 2: "d" in rtl/d.v is there twice'),
    "no version": (lambda d, m, o: d["run"].pop("bugcheck"), 'run: "bugcheck" is missing'),
    "empty version": (lambda d, m, o: d["run"].update(bugcheck=" "), '"bugcheck" must be a text, and not empty'),
    "unknown rules": (lambda d, m, o: d["run"].update(rules=5), 'run: "rules" must be one of: 1, 2, 3, 4'),
    "rules are a text": (lambda d, m, o: d["run"].update(rules="2"), 'run: "rules" must be one of: 1, 2, 3, 4'),
    "seed is a text": (lambda d, m, o: d["run"].update(seed="1"), '"seed" must be a whole number'),
    "other format": (lambda d, m, o: d.update(format="bugcheck result 2"), '"format" is "bugcheck result 2"'),
    "notes is a text": (lambda d, m, o: d.update(notes="x"), '"notes" must be a list of texts'),
}


@pytest.mark.parametrize("change, message", BAD_FILES.values(), ids=BAD_FILES)
def test_bad_file_gives_an_error_and_no_page(tmp_path, capsys, change, message):
    code, html = make(tmp_path, broken(change))
    printed = capsys.readouterr()
    assert code == 2 and html is None and printed.out == ""
    assert message in printed.err and "No page was written." in printed.err and "Traceback" not in printed.err


@pytest.mark.parametrize("text, message", [
    ("", "not a JSON file"), ("{", "not a JSON file"), ("[]", "must be an object"), ("null", "must be an object"),
    ('{"format": "bugcheck result 1", "format": "bugcheck result 1"}', '"format" is there twice'),
    (json.dumps(GOOD).replace('"result": "CHECKED"', '"result": "NOT CHECKED", "result": "CHECKED"'), '"result" is there twice'),
])
def test_file_that_is_not_right_at_all(tmp_path, capsys, text, message):
    code, html = make(tmp_path, text)
    assert code == 2 and html is None and message in capsys.readouterr().err


def test_missing_file(tmp_path, capsys):
    assert report_page.main([str(tmp_path / "nothing.json"), str(tmp_path / "page.html")]) == 2
    assert "cannot read it" in capsys.readouterr().err and not (tmp_path / "page.html").exists()


def test_older_page_is_kept_and_named(tmp_path, capsys):
    old = make(tmp_path, GOOD)[1]
    code, html = make(tmp_path, broken(BAD_FILES["missing result"][0]))
    assert code == 2 and html == old and "is an older page" in capsys.readouterr().err


def files_in(folder):
    return sorted(path.name for path in folder.iterdir())


def test_a_full_disk_keeps_the_older_page(tmp_path, capsys):
    """Before, the old page was emptied first, and the message still called it an older page."""
    old = make(tmp_path, GOOD)[1]
    before = resource.getrlimit(resource.RLIMIT_FSIZE)
    source, target = tmp_path / "results.json", tmp_path / "page.html"
    resource.setrlimit(resource.RLIMIT_FSIZE, (1000, before[1]))  # no file can get longer, like on a full disk
    try:
        code = report_page.main([str(source), str(target)])
    finally:
        resource.setrlimit(resource.RLIMIT_FSIZE, before)
    said = capsys.readouterr().err
    assert code == 2 and target.read_text(encoding="utf-8") == old, said
    assert "page.html: " in said and "No page was written." in said and "is an older page" in said
    assert files_in(tmp_path) == ["page.html", "results.json"]


def test_a_full_disk_and_no_older_page(tmp_path, capsys):
    source, target = tmp_path / "results.json", tmp_path / "page.html"
    source.write_text(json.dumps(GOOD), encoding="utf-8")
    before = resource.getrlimit(resource.RLIMIT_FSIZE)
    resource.setrlimit(resource.RLIMIT_FSIZE, (1000, before[1]))
    try:
        code = report_page.main([str(source), str(target)])
    finally:
        resource.setrlimit(resource.RLIMIT_FSIZE, before)
    said = capsys.readouterr().err
    assert code == 2 and "No page was written." in said and "older page" not in said
    assert files_in(tmp_path) == ["results.json"]


def test_half_an_emoji_does_not_destroy_the_page(tmp_path):
    """A person can write such a file. Before, the exit code was 3, and the old page had 0 bytes."""
    make(tmp_path, GOOD)
    data = copy.deepcopy(GOOD)
    data["project"]["name"] = "small \ud83d chip"
    code, html = make(tmp_path, data)
    assert code == 0 and "small ? chip" in html and files_in(tmp_path) == ["page.html", "results.json"]


def test_a_write_protected_page_stays(tmp_path, capsys):
    """To replace a file, Linux asks only if the folder can be written."""
    old = make(tmp_path, GOOD)[1]
    (tmp_path / "page.html").chmod(0o444)
    if os.access(tmp_path / "page.html", os.W_OK):
        pytest.skip("root can write to a protected file too")
    data = copy.deepcopy(GOOD)
    data["project"]["name"] = "newer"
    code, html = make(tmp_path, data)
    said = capsys.readouterr().err
    assert code == 2 and html == old and "Permission denied" in said and "No page was written." in said
    assert files_in(tmp_path) == ["page.html", "results.json"]


def test_a_newer_page_replaces_the_older_one(tmp_path):
    """Also behind a link, and a page that only its owner can read stays like that. Both worked before too."""
    make(tmp_path, GOOD)
    (tmp_path / "real").mkdir()
    real, target = tmp_path / "real" / "private.html", tmp_path / "page.html"
    target.rename(real)
    real.chmod(0o600)
    target.symlink_to(real)
    data = copy.deepcopy(GOOD)
    data["project"]["name"] = "newer"
    code, html = make(tmp_path, data)
    assert code == 0 and "report for newer" in html and target.is_symlink()
    assert real.stat().st_mode & 0o777 == 0o600 and files_in(tmp_path / "real") == ["private.html"]


def test_results_file_is_never_overwritten(tmp_path):
    source = tmp_path / "results.json"
    source.write_text(json.dumps(GOOD))
    assert report_page.main([str(source), str(source)]) == 2
    assert json.loads(source.read_text()) == GOOD


# Several files on one page

def two_files(change=lambda second: None):
    """The two designs of TWO, each in its own file, like two runs of bugcheck save them."""
    files = [{**copy.deepcopy(TWO), "designs": [copy.deepcopy(design)]} for design in TWO["designs"]]
    change(files[1])
    return files


def make_together(tmp_path, files, texts=TWO_TEXTS):
    (tmp_path / "texts.json").write_text(json.dumps(texts), encoding="utf-8")
    sources = [tmp_path / f"{number}.json" for number in range(len(files))]
    for source, data in zip(sources, files):
        source.write_text(json.dumps(data), encoding="utf-8")
    target = tmp_path / "page.html"
    code = report_page.main([*map(str, sources), str(target), "--texts", str(tmp_path / "texts.json")])
    return code, target.read_text(encoding="utf-8") if target.exists() else None


def test_two_files_give_the_same_page_as_one(tmp_path):
    code, html = make(tmp_path, TWO, TWO_TEXTS)
    assert code == 0 and "<h1>Wrong data can get through.</h1>" in html
    assert make_together(tmp_path, two_files()) == (0, html)


def test_two_dates_are_both_shown(tmp_path):
    code, html = make_together(tmp_path, two_files(lambda second: second["run"].update(date="2026-12-27")))
    assert code == 0 and "<dd>2026-12-26, 2026-12-27</dd>" in html


@pytest.mark.parametrize("part, name, value", [
    ("project", "name", "other"), ("project", "version", "d" * 40), ("run", "bugcheck", "c" * 40), ("run", "seed", 2),
    ("run", "simulator", "Verilator 5.020"), ("run", "source", "somewhere else"), ("run", "rules", 2),
])
def test_different_runs_are_never_mixed(tmp_path, capsys, part, name, value):
    code, html = make_together(tmp_path, two_files(lambda second: second[part].update({name: value})))
    printed = capsys.readouterr().err
    assert code == 2 and html is None and "do not belong on one page" in printed and f'{part} "{name}"' in printed


def test_simulator_in_only_one_file_is_not_mixed(tmp_path, capsys):
    code, html = make_together(tmp_path, two_files(lambda second: second["run"].update(simulator="Icarus Verilog 12")))
    assert code == 2 and html is None and "not recorded" in capsys.readouterr().err


def test_a_label_cannot_get_lost(tmp_path, capsys):
    code, html = make_together(tmp_path, two_files(lambda second: second.pop("label")))
    assert code == 2 and html is None and '"label" is not the same' in capsys.readouterr().err


@pytest.mark.parametrize("part, name", [("project", "version"), ("run", "bugcheck")])
@pytest.mark.parametrize("version", ["a" * 40 + ", with changes that are not committed", "unknown, because git is not installed"])
def test_versions_that_only_look_the_same_are_not_mixed(tmp_path, capsys, part, name, version):
    files = two_files()
    for data in files:
        data[part][name] = version
    code, html = make_together(tmp_path, files)
    assert code == 2 and html is None and "not one exact commit" in capsys.readouterr().err
    assert make(tmp_path, files[0])[0] == 0  # alone it is fine


def test_same_design_twice_is_not_shown(tmp_path, capsys):
    first = two_files()[0]
    code, html = make_together(tmp_path, [first, first])
    assert code == 2 and html is None and "is there twice" in capsys.readouterr().err


def test_mistake_in_the_second_file_is_named(tmp_path, capsys):
    code, html = make_together(tmp_path, two_files(lambda second: second["designs"][0]["outputs"][0].pop("result")))
    assert code == 2 and html is None and re.search(r'1\.json: .*"result" is missing', capsys.readouterr().err)


# The texts that a user adds

def texts(**change):
    return {"format": "bugcheck texts 1", "most serious": {"module": "d", "output": "half", "text": "Half of it is wrong.", "only while": "PARTLY CHECKED"},
            "signals": {"d": {"top": {"what it does": "The highest bit.", "how to fix it": "Count to 8.", "only while": "NOT CHECKED"},
                              "q": {"what it does": "The number."}}}, **change}


def listed(html):
    """The outputs in the lists above the tables: name, description, and the rest."""
    found = re.findall(r"<li><h3><code>(.*?)</code>.*?</h3>(?:<p class=\"does\">(.*?)</p>)?(.*?)</li>", html, re.S)
    return [[re.sub("<.*?>", "", part) for part in each] for each in found]


def test_texts_are_on_the_page(tmp_path):
    code, html = make(tmp_path, GOOD, texts())
    assert code == 0 and "<h1>Half of it is wrong.</h1>" in html
    outputs = listed(html)
    assert [each[:2] for each in outputs] == [["half", NO_DESCRIPTION], ["top", "The highest bit."], ["io", NO_DESCRIPTION],
                                              ["q", "The number."]]
    assert outputs[1][2].endswith("a test must make that happen. Count to 8.")
    rows = [row[0] for row in Page(html).rows[1:]]
    assert rows[1] == "The number." and rows[3] == "The highest bit." and rows[5] == NO_DESCRIPTION


def test_without_texts_nothing_is_invented(tmp_path):
    code, html = make(tmp_path, GOOD)
    assert code == 0 and "<h1>2 of 4 outputs can be wrong, and the tests still pass.</h1>" in html
    assert NO_DESCRIPTION not in html and [does for _, does, _ in listed(html)] == [""] * 4
    assert "serious" not in html and "Not from bugcheck" not in html and "bugcheck-report --help" in html


def outputs_with(*breaks, reason="a reason"):
    """A result file with one output for each tuple of breaks. bugcheck's own code decides the results."""
    data = copy.deepcopy(GOOD)
    data["designs"][0]["outputs"] = [
        {"name": f"out{number}", "result": cli.judge(did), "breaks": dict(zip(report_page.BREAKS, did)),
         **({"reason": reason} if UNCLEAR in did or cli.judge(did) == "CAN'T TELL" else {})}
        for number, did in enumerate(breaks)]
    return data


PASSED, FAILED, STUCK, SAME, UNCLEAR = "passed", "failed", "got stuck", "no change", "can't tell"
ALL_FAILED = (FAILED,) * 3


@pytest.mark.parametrize("breaks, sentence", [
    ([ALL_FAILED] * 2, "The tests noticed every mistake that changed an output."),
    ([(FAILED, SAME, FAILED)] * 2, "The tests noticed every mistake that changed an output."),
    ([ALL_FAILED, (UNCLEAR,) * 3], "bugcheck found no gap, but it cannot tell for 1 of 2 outputs."),
    ([(UNCLEAR,) * 3, (FAILED, PASSED, FAILED)], "1 of 2 outputs can be wrong in some ways, and the tests still pass."),
    ([(PASSED,) * 3, ALL_FAILED], "1 of 2 outputs can be wrong, and the tests still pass."),
    ([(FAILED, PASSED, FAILED), (PASSED,) * 3], "2 of 2 outputs can be wrong, and the tests still pass."),
    ([(STUCK,) * 3, ALL_FAILED], "The tests noticed every mistake that changed an output, but 1 of 2 outputs only because the "
                                 "tests got stuck."),
])
def test_plain_sentence(tmp_path, breaks, sentence):
    assert f"<h1>{sentence}</h1>" in make(tmp_path, outputs_with(*breaks))[1]


def test_the_first_sentence_counts_partly_checked_outputs_too(tmp_path):
    """Since 28 December 2026: beside NOT CHECKED it counts PARTLY CHECKED, and nothing else."""
    data = outputs_with((PASSED,) * 3, (FAILED, PASSED, PASSED), (PASSED, FAILED, FAILED), (UNCLEAR, PASSED, PASSED), (UNCLEAR,) * 3,
                        (FAILED, FAILED, "did not end"), ALL_FAILED)
    data["run"]["rules"] = report_page.NEWEST_RULES
    html = make(tmp_path, data)[1]
    assert counts(html) == {"NOT CHECKED": 1, "PARTLY CHECKED": 2, "CAN'T TELL": 2, "CHECKED?": 1, "CHECKED": 1}
    assert "<h1>3 of 7 outputs can be wrong, and the tests still pass.</h1>" in html


@pytest.mark.parametrize("breaks, title", [([ALL_FAILED] * 2, "The outputs"), ([ALL_FAILED, (UNCLEAR,) * 3], "The other outputs"),
                                           ([ALL_FAILED, (PASSED,) * 3], "The other outputs")])
def test_other_outputs_only_after_a_problem(tmp_path, breaks, title):
    html = make(tmp_path, outputs_with(*breaks))[1]
    assert re.findall(r"<h2>(The .*outputs)</h2>", html) == [title]


# Problems that a review found. Each of these tests failed before.

@pytest.mark.parametrize("did", itertools.product([PASSED, FAILED, STUCK, SAME, UNCLEAR], repeat=3), ids="-".join)
def test_page_and_exit_code_agree(tmp_path, did):
    data = outputs_with(did, ALL_FAILED)
    html = make(tmp_path, data)[1]
    rows = [(output["name"], output["result"], list(output["breaks"].values()), "") for output in data["designs"][0]["outputs"]]
    missed = cli.report("rtl/d.v", types.SimpleNamespace(name="d", hidden=[]), rows)[1] == cli.SOME_UNCHECKED
    assert missed == (PASSED in did) == ("What is wrong, and how to fix it" in html) == ("How to fix it:" in html)
    assert missed == ("the tests still pass.</h1>" in html)
    assert not (missed and "found no gap" in html)


def test_gap_in_an_output_that_it_cannot_judge(tmp_path):
    html = make(tmp_path, outputs_with(ALL_FAILED, (UNCLEAR, PASSED, PASSED)))[1]
    assert counts(html) == {"CAN'T TELL": 1, "CHECKED": 1}
    assert html.index("What is wrong") < html.index("<code>out1</code>") < html.index("The other outputs")
    assert "When it is stuck at 0 or stuck at 1, the tests notice nothing." in html


@pytest.mark.parametrize("breaks, warned", [
    ([(PASSED,) * 3], True), ([(PASSED, STUCK, PASSED), (STUCK,) * 3], True), ([(UNCLEAR, PASSED, SAME)], True),
    ([(PASSED,) * 3, ALL_FAILED], False), ([(STUCK,) * 3], False), ([(UNCLEAR,) * 3], False),
])
def test_warning_about_the_test_command(tmp_path, breaks, warned):
    data = outputs_with(*breaks)
    html = make(tmp_path, data)[1]
    rows = [(output["name"], output["result"], list(output["breaks"].values()), "") for output in data["designs"][0]["outputs"]]
    screen = cli.report("rtl/d.v", types.SimpleNamespace(name="d", hidden=[]), rows)[0]
    assert ("make sure that the test command ends with an error when a test fails" in html) == warned
    assert ("make sure that the test command ends with an error when a test fails" in screen) == warned
    if warned:
        assert html.index("First check your test command.") < html.index("What is wrong")


def test_warning_names_only_the_command_that_never_failed(tmp_path):
    data = outputs_with((PASSED,) * 3)
    other = outputs_with(ALL_FAILED, (PASSED,) * 3)["designs"][0]
    data["designs"].append({**other, "module": "e", "test": "make other"})
    warning = re.search(r'<p class="warning">.*?</p>', make(tmp_path, data)[1])[0]
    assert "<code>pytest</code>" in warning and "make other" not in warning


# Problems that a second review found.

@pytest.mark.parametrize("reason", [
    "noticed only when the design itself also saw the wrong value",
    "the simulation did not start", "the output was never wrong in that run", "the tests printed an error but did not fail",
])
def test_page_does_not_guess_what_a_reason_means(tmp_path, reason):
    html = make(tmp_path, outputs_with((UNCLEAR, STUCK, PASSED), ALL_FAILED, reason=reason))[1]
    advice = listed(html)[0][2]
    assert f"The reason that bugcheck gives: {reason}." in advice
    assert not re.search("already|exist|end with an error|No test fails|Add a check", advice)


@pytest.mark.parametrize("did", [(UNCLEAR, PASSED, PASSED), (STUCK, STUCK, UNCLEAR)])
def test_page_does_not_say_that_no_test_failed(tmp_path, did):
    """A test can fail with the wrong value also inside the design. Then the file only says "can't tell"."""
    html = make(tmp_path, outputs_with(did, reason="noticed only when the design itself also saw the wrong value"))[1]
    assert "No test failed" not in html and "no test failed" not in html


@pytest.mark.parametrize("did, never", [([SAME] * 3, True), ([FAILED, FAILED, SAME], False)])
def test_no_change_is_explained_without_a_false_word(did, never):
    """An output that never has a value does not have "this value all the time"."""
    reason = "it never has a value in these tests" if never else ""
    rows = [("q", cli.judge(did), did, reason)]
    screen, _ = cli.report("rtl/d.v", types.SimpleNamespace(name="d", hidden=[]), rows)
    assert ("all the time anyway, or it never has a value." in screen) == never and '"no change" means: ' in screen
    data = {**GOOD}
    data["designs"] = [{"file": "rtl/d.v", "module": "d", "test": "make", "outputs": [
        {"name": "q", "result": rows[0][1], "reason": reason, "breaks": dict(zip(report_page.BREAKS, did))}]}]
    page = report_page.page(data)
    assert page.count("all the time anyway, or it never has a value, so this break changes nothing.") == 2 * never
    assert page.count("all the time anyway, so this break changes nothing.") == 2 * (not never)


def test_terminal_does_not_say_that_no_test_failed():
    """The same as on the page. The advice stays, and so do the table and the exit code."""
    rows = [("valid", "CAN'T TELL", [UNCLEAR, PASSED, PASSED], "noticed only when the design itself also saw the wrong value")]
    screen, code = cli.report("rtl/d.v", types.SimpleNamespace(name="d", hidden=[]), rows)
    assert code == cli.SOME_UNCHECKED and "No test failed" not in screen
    assert screen.endswith('The table above never says "failed". If your tests do check outputs, make sure that the test command '
                           "ends with an error when a test fails.")


def test_warning_is_about_one_design_if_the_command_is_the_same(tmp_path):
    data = outputs_with(ALL_FAILED)
    data["designs"].append({**outputs_with((PASSED,) * 3)["designs"][0], "module": "e"})
    warning = re.search(r'<p class="warning">.*?</p>', make(tmp_path, data)[1])[0]
    assert 'No result below says "a test failed" for <code>e</code> with <code>pytest</code>. If' in warning


@pytest.mark.parametrize("did, shown", [((UNCLEAR, PASSED, PASSED), True), ((UNCLEAR, FAILED, FAILED), False)])
def test_texts_about_a_problem_need_a_missed_break(tmp_path, capsys, did, shown):
    about = {"how to fix it": "Look at it.", "only while": "CAN'T TELL"}
    words = texts(signals={"d": {"out0": about}}, **{"most serious": {
        "module": "d", "output": "out0", "text": "Data can get lost.", "only while": "CAN'T TELL"}})
    html = make(tmp_path, outputs_with(did, (PASSED,) * 3), words)[1]
    printed = capsys.readouterr().err
    assert ("Data can get lost." in html) == ("Look at it." in html) == shown
    assert printed.count("bugcheck found no missed break of out0 of d") == (0 if shown else 2)
    if shown:
        assert listed(html)[0][0] == "out0"  # the page says that it is the first one


@pytest.mark.parametrize("change, said", [
    ({"notes": ["x"], "signals": {}}, "the notes from the author"), ({"signals": {"d": {"q": {"what it does": "x"}}}}, "what the signals do"),
    ({"signals": {"d": {"top": {"how to fix it": "x", "only while": "NOT CHECKED"}}}}, "some of the advice on how to fix it"),
])
def test_page_says_what_is_not_from_bugcheck(tmp_path, change, said):
    html = make(tmp_path, GOOD, {"format": "bugcheck texts 1", **change})[1]
    assert f"<dt>Not from bugcheck</dt><dd>The author of this report added: {said}.</dd>" in html


@pytest.mark.parametrize("did, result", [((UNCLEAR,) * 3, "CAN'T TELL"), ((FAILED, PASSED, FAILED), "PARTLY CHECKED")])
def test_big_numbers_do_not_look_like_good_news(tmp_path, did, result):
    html = make(tmp_path, outputs_with(did, did))[1]
    assert counts(html) == {result: 2} and "0 of 2" not in html


def test_noticed_only_because_the_tests_got_stuck(tmp_path):
    html = make(tmp_path, outputs_with((STUCK,) * 3, ALL_FAILED, (FAILED, STUCK, STUCK)))[1]
    lists = {name: rest for name, _, rest in listed(html)}
    assert "noticed it only because they got stuck." in lists["out0"]
    assert "stuck" not in lists["out1"] + lists["out2"]


@pytest.mark.parametrize("module_names, clear", [(("d", "d"), False), (("d", "e"), True)])
def test_modules_with_the_same_name(tmp_path, capsys, module_names, clear):
    data = copy.deepcopy(GOOD)
    data["designs"].append({**copy.deepcopy(data["designs"][0]), "file": "rtl/other/d.v"})
    for design, name in zip(data["designs"], module_names):
        design["module"] = name
    html = make(tmp_path, data)[1]
    assert (html.count("in d (rtl/other/d.v)</span>") == 4) == (not clear)
    (tmp_path / "page.html").unlink()
    code, html = make(tmp_path, data, texts())
    if clear:
        assert code == 0
    else:
        assert code == 2 and html is None and 'two files on this page have a module "d"' in capsys.readouterr().err


@pytest.mark.parametrize("did", [(FAILED, FAILED, PASSED), (UNCLEAR, PASSED, PASSED), ALL_FAILED])
def test_old_texts_go_away_when_the_result_changes(tmp_path, capsys, did):
    about = {"what it does": "Something.", "how to fix it": "It is never compared.", "only while": "NOT CHECKED"}
    words = texts(signals={"d": {"out0": about}}, **{"most serious": {
        "module": "d", "output": "out0", "text": "Wrong data gets through.", "only while": "NOT CHECKED"}})
    html = make(tmp_path, outputs_with((PASSED,) * 3), words)[1]
    assert "Wrong data gets through." in html and "It is never compared." in html and "Something." in html
    capsys.readouterr()
    html = make(tmp_path, outputs_with(did), words)[1]
    printed = capsys.readouterr().err
    assert "Wrong data gets through." not in html and "It is never compared." not in html and "Something." in html
    assert "the most serious sentence is not on this page" in printed and '"how to fix it" is not on this page' in printed


def test_notes_from_the_texts(tmp_path):
    html = make(tmp_path, {**GOOD, "notes": ["From the results."]}, texts(notes=["There are older tests, too."]))[1]
    assert '<h2>Please know</h2><ul class="notes"><li>From the results.</li></ul>' in html
    assert '<h2>Notes from the author of this report</h2><ul class="notes"><li>There are older tests, too.</li></ul>' in html


FIX = "No test fails when this output is wrong. Add a check that compares it with the right value, in every step."
ALWAYS = "In these tests this output is always {} (all of its bits). If it can have another value, a test must make that happen."


@pytest.mark.parametrize("did, advice", [
    ([PASSED, PASSED, PASSED], FIX),
    # It could be fixed to this value in the design, so the page must not say that a test has to change it.
    ([PASSED, SAME, PASSED], f"{FIX} {ALWAYS.format(0)}"),
    ([PASSED, PASSED, SAME], f"{FIX} {ALWAYS.format(1)}"),
    ([PASSED, STUCK, PASSED], f"{FIX} When it is stuck at 0, the tests only get stuck. When it is flipped or stuck at 1, the "
                              "tests notice nothing."),
    ([FAILED, PASSED, FAILED], "A test fails when this output is flipped or stuck at 1. When it is stuck at 0, the tests notice "
                               "nothing. A test should fail then, too."),
    ([UNCLEAR, STUCK, PASSED], "A test should fail when this output is wrong. When it is stuck at 0, the tests only get stuck. "
                               "When it is stuck at 1, the tests notice nothing. It is not clear if the tests notice when it is "
                               "flipped. The reason that bugcheck gives: some reason."),
    ([UNCLEAR, UNCLEAR, PASSED], "A test should fail when this output is wrong. When it is stuck at 1, the tests notice nothing. "
                                 "It is not clear if the tests notice when it is flipped or stuck at 0. The first reason that "
                                 "bugcheck gives: some reason."),
    ([UNCLEAR, FAILED, PASSED], "A test fails when this output is stuck at 0. When it is stuck at 1, the tests notice nothing. "
                                "A test should fail then, too. It is not clear if the tests notice when it is flipped. The "
                                "reason that bugcheck gives: some reason."),
])
def test_how_to_fix_follows_from_the_results(did, advice):
    output = {"breaks": dict(zip(report_page.BREAKS, did)), "reason": "some reason" if UNCLEAR in did else ""}
    assert report_page.how_to_fix(output) == advice


def test_a_remark_about_a_missed_break_is_not_lost():
    output = {"breaks": dict(zip(report_page.BREAKS, [PASSED] * 3)), "reason": "the tests ended in another way"}
    assert report_page.how_to_fix(output) == f"{FIX} In at least one run, the tests ended in another way."


def test_texts_can_be_about_more_designs_than_the_page(tmp_path, capsys):
    more = texts(signals={"other": {"x": {"what it does": "Something else."}}},
                 **{"most serious": {"module": "other", "output": "x", "text": "Something else is wrong.",
                                     "only while": "NOT CHECKED"}})
    code, html = make(tmp_path, GOOD, more)
    printed = capsys.readouterr().err
    assert code == 0 and "omething else" not in html and "the texts about other" in printed and "other is not" in printed


@pytest.mark.parametrize("bad, message", [
    (texts(signals={"d": {"tpo": {"what it does": "x"}}}), 'signals: d has no output "tpo"'),
    (texts(**{"most serious": {"module": "d", "output": "tpo", "text": "x", "only while": "NOT CHECKED"}}), 'the most serious sentence: d has no output "tpo"'),
    (texts(**{"most serious": {"module": "d", "output": "top", "text": "x"}}), 'most serious: "only while" is missing'),
    (texts(signals={"d": {"top": {"how to fix it": "x"}}}), 'd, top: "only while" is missing'),
    (texts(signals={"d": {"top": {"what it does": "x", "only while": "NOT CHECKED"}}}), '"only while" is not a known field'),
    (texts(signals={"d": {"top": {"how to fix it": "x", "only while": "CHECKED"}}}), '"only while" is "CHECKED"'),
    (texts(notes="x"), '"notes" must be a list of texts'),
    (texts(**{"most serious": {"module": "d", "text": "x", "only while": "NOT CHECKED"}}), 'most serious: "output" is missing'),
    (texts(signals={"d": {"top": {"what it dose": "x"}}}), 'd, top: "what it dose" is not a known field'),
    (texts(signals={"d": {"top": {"what it does": " "}}}), '"what it does" must be a text, and not empty'),
    (texts(signals={"d": {"top": "x"}}), "d, top must be an object"), (texts(signals=[]), "signals must be an object"),
    (texts(format="bugcheck result 1"), '"format" is "bugcheck result 1"'), ("{", "not a JSON file"),
])
def test_mistake_in_the_texts_gives_no_page(tmp_path, capsys, bad, message):
    code, html = make(tmp_path, GOOD, bad)
    printed = capsys.readouterr().err
    assert code == 2 and html is None and message in printed and "texts.json: " in printed


def test_texts_cannot_change_the_page(tmp_path):
    bad = "<script>alert(1)</script>&"
    serious = {"module": "d", "output": "top", "text": bad, "only while": "NOT CHECKED"}
    about = {"what it does": bad, "how to fix it": bad, "only while": "NOT CHECKED"}
    code, html = make(tmp_path, GOOD, texts(notes=[bad], signals={"d": {"top": about}}, **{"most serious": serious}))
    assert code == 0 and "<script" not in html and "".join(Page(html).words).count(bad) == 5


def test_texts_file_stays_the_same_after_a_new_run(tmp_path):
    make(tmp_path, GOOD, texts())
    before = (tmp_path / "texts.json").read_bytes()
    (tmp_path / "results.json").write_text(json.dumps({**GOOD, "run": {**GOOD["run"], "date": "2027-01-01"}}))
    code = report_page.main([str(tmp_path / "results.json"), str(tmp_path / "page.html"), "--texts", str(tmp_path / "texts.json")])
    assert code == 0 and (tmp_path / "texts.json").read_bytes() == before
    assert "<h1>Half of it is wrong.</h1>" in (tmp_path / "page.html").read_text(encoding="utf-8")


def test_an_old_file_keeps_its_rules(tmp_path):
    """The rules changed on 26 December 2026. Results from before stay as they are, and the page says which rules they used."""
    old = make(tmp_path, GOOD)[1]
    new = make(tmp_path, {**GOOD, "run": {**GOOD["run"], "rules": 2}})[1]
    assert "Each break ran once." in old and "(Version 1 of these rules.)" in old and "(Version 2" not in old
    assert "A missed break ran once more, alone" in new and "(Version 2 of these rules.)" in new and "Each break ran once" not in new


def test_an_unclear_output_gets_advice_and_does_not_stand_beside_the_good_ones(tmp_path):
    """A beginner saw CAN'T TELL between the good outputs, without a word on what to do."""
    data = outputs_with(ALL_FAILED, (UNCLEAR,) * 3, ("-",) * 3)
    html = make(tmp_path, data)[1]
    assert re.findall(r"<h2>(.*outputs|Look.*)</h2>", html) == ["Look at these yourself", "The other outputs"]
    assert html.index("Look at these yourself") < html.index("<code>out1</code>") < html.index("The other outputs") < html.index("<code>out0</code>")
    advice = {name: rest for name, _, rest in listed(html)}
    assert advice["out1"].endswith("First look at the reason. Then let a test compare this output with the right value, in every step, and run bugcheck again.")
    assert advice["out2"].endswith("bugcheck could not break this output. So look yourself if a test compares it with the right value.")
    assert "What to do next" not in advice["out0"]
