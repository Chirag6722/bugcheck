"""The comment under a pull request. The job that writes it may write into the project, and a stranger can put anything into the result file.

The false GitHub here answers as GitHub's pages describe it (read on 29 December 2026). It is ours, so it proves nothing about the real one:
https://docs.github.com/en/rest
"""

import copy
import io
import json
import struct
import time
import tracemalloc
import warnings
import zipfile
import zlib
from pathlib import Path
from urllib.parse import parse_qsl

import pytest

from bugcheck import comment, report_page

TIMER = json.loads((Path(__file__).parent / "saved" / "timer.json").read_text())  # a real result: busy is missed, count partly, done is not
COMMIT, NEWER = "abc1234" + "0" * 33, "def5678" + "0" * 33
LINK = f"{comment.SERVER}/owner/chip/actions/runs/4711"
BOT = {"login": "github-actions[bot]", "type": "Bot"}
STRANGER = {"login": "stranger", "type": "User"}
OLD = f"{comment.MARK}\nan old text"
STARTED, SAVED, EARLIER = "2026-12-29T10:00:00Z", "2026-12-29T10:05:00Z", "2026-12-29T09:59:59Z"
OTHER_NAME, LONG_NAME = "(a name with other signs)", "(a name too long for this table)"
PARTLY = ("failed", "passed", "passed")


def data(change=lambda data: None):
    """The real result, changed. The change can also give back something completely different."""
    new = copy.deepcopy(TIMER)
    return change(new) or new


def outputs(*rows):
    """A result with these outputs: the name, the result, what the tests did with all three breaks or with each, and maybe the reason."""
    def change(data):
        data["designs"][0]["outputs"] = [
            {"name": name, "result": result, "breaks": dict(zip(report_page.BREAKS, [did] * 3 if isinstance(did, str) else did)),
             "reason": "".join(reason) or "a reason"} for name, result, did, *reason in rows]
    return data(change)


def many(count):
    return outputs(*((f"q{number}", "NOT CHECKED", "passed") for number in range(count)))


def ending(kind):
    return {"format": report_page.ENDING_FORMAT, "project": {"name": "EVIL", "version": "EVIL"}, "run": {}, "file": "EVIL", "test": "EVIL",
            "ending": kind, "reason": "EVIL"}


def packed(content, name=comment.FILE, how=zipfile.ZIP_DEFLATED):
    if not isinstance(content, bytes):
        content = json.dumps(content).encode()
    target = io.BytesIO()
    with zipfile.ZipFile(target, "w", how) as archive:
        for each in [name] if isinstance(name, str) else name:
            archive.writestr(each, content)
    return target.getvalue()


def pull(number=7, branch="fix", commit=COMMIT, fork=2, state="open", owner="stranger"):
    return {"number": number, "state": state, "head": {"ref": branch, "sha": commit, "repo": fork and {"id": fork}, "user": {"login": owner}}}


def happened(**changes):
    """What GitHub tells the second workflow about the first one."""
    run = {"id": 4711, "event": "pull_request", "conclusion": "success", "head_branch": "fix", "head_sha": COMMIT, "run_started_at": STARTED,
           "display_title": "EVIL ::error::title", "head_repository": {"id": 2, "owner": {"login": "stranger"}}, **changes}
    return {"action": "completed", "repository": {"full_name": "owner/chip"}, "workflow_run": run}


class FalseGitHub:
    def __init__(self, result=None, comments=(), pulls=None):
        self.pulls = [pull()] if pulls is None else pulls
        self.comments = [{"id": 100 + number, "user": user, "body": body} for number, (user, body) in enumerate(comments)]
        self.archives = [] if result is None else [result if isinstance(result, bytes) else packed(result)]
        self.artifacts = [{"id": 50 + number, "name": comment.ARTIFACT, "size_in_bytes": len(archive), "expired": False, "created_at": SAVED}
                          for number, archive in enumerate(self.archives)]
        self.before = copy.deepcopy(self.comments)
        self.asked, self.filters, self.broken, self.then = [], True, {}, lambda github, number: None

    def __call__(self, method, path, body=None):
        self.asked.append(f"{method} {path}")
        self.then(self, len(self.asked))
        if len(self.asked) in self.broken:
            return self.broken[len(self.asked)]
        place, _, query = path.partition("?")
        query = dict(parse_qsl(query, keep_blank_values=True, strict_parsing=True)) if query else {}
        status, answer = self.answer(method, place.removeprefix("/repos/owner/chip"), query, body)
        return status, answer if isinstance(answer, bytes) else json.dumps(answer).encode()

    def answer(self, method, place, query, body):
        size, page = int(query.pop("per_page", 30)), int(query.pop("page", 1))
        part = slice((page - 1) * size, page * size)
        if (method, place) == ("GET", "/pulls"):
            assert query.keys() == {"state", "head"}
            owner, _, branch = query["head"].partition(":")
            return 200, [each for each in self.pulls if not self.filters or (each["state"], each["head"]["user"]["login"], each["head"]["ref"])
                         == (query["state"], owner, branch)][part]
        if (method, place) == ("GET", "/actions/runs/4711/artifacts"):
            found = [each for each in self.artifacts if each["name"] == query["name"]]
            return 200, {"total_count": len(found), "artifacts": found[part]}
        if method == "GET" and place.startswith("/actions/artifacts/"):
            number, kind = place.split("/")[3:]
            assert kind == "zip"
            return 200, self.archives[int(number) - 50]
        if (method, place) == ("GET", "/issues/7/comments"):
            return 200, self.comments[part]
        if (method, place) == ("POST", "/issues/7/comments"):
            self.comments.append({"id": 100 + len(self.comments), "user": BOT, **body})
            return 201, self.comments[-1]
        if method == "PATCH" and place.startswith("/issues/comments/"):
            changed, = [each for each in self.comments if each["id"] == int(place.split("/")[3])]
            changed.update(body)
            return 200, changed
        raise AssertionError(f"GitHub does not know {method} {place}")

    @property
    def nothing_written(self):
        return self.comments == self.before and all(each.startswith("GET ") for each in self.asked)


@pytest.fixture
def go(capfd, tmp_path, monkeypatch):
    """Runs the program. In every test: it says only its own fixed words, and it writes no file and no line."""
    folder = tmp_path / "here"
    folder.mkdir()
    monkeypatch.chdir(folder)
    monkeypatch.setattr("tempfile.tempdir", str(folder))

    def run(github, event=None):
        said = comment.handle(event or happened(), github)
        assert said in comment.OUTCOMES
        assert list(folder.iterdir()) == [] and capfd.readouterr() == ("", "")
        return said
    return run


def only_comment(github):
    new, = github.comments
    assert new["user"] == BOT
    return new["body"]


# What the user sees

def test_the_whole_comment_of_the_real_example(go):
    github = FalseGitHub(data())
    assert go(github) == comment.NEW
    assert only_comment(github) == f"""<!-- bugcheck comment 1 -->
**bugcheck: 1 not noticed, 1 partly noticed, 1 noticed** (run for commit `abc1234`)

| Output | Result |
|---|---|
| `busy` | **not noticed**: the command noticed none of the breaks that changed this output |
| `count` | **partly noticed**: the command still passed with at least one break, but not with all |

This is about one module and one test command. Other tests of this project may notice more.
What is not noticed can be older than this pull request. bugcheck did not compare.
"Noticed" means only these breaks. Smaller mistakes can still slip through.

[All results and the reasons]({LINK})

*Made by running the code of this pull request, so do not trust it more than that code.*
"""


def test_the_second_push_changes_the_same_comment(go):
    github = FalseGitHub(data())
    assert go(github) == comment.NEW
    github.pulls = [pull(commit=NEWER)]
    assert go(github, happened(head_sha=NEWER)) == comment.CHANGED
    assert "(run for commit `def5678`)" in only_comment(github) and "abc1234" not in only_comment(github)


GOOD = outputs(("a", "CHECKED", "failed"), ("b", "CHECKED", "failed"))
UNCLEAR = outputs(("a", "CAN'T TELL", "can't tell"), ("b", "CHECKED", "failed"))
NO_END = outputs(("a", "CHECKED?", "did not end"))


@pytest.mark.parametrize("result, says", [
    (GOOD, "**bugcheck: 2 noticed** (run for commit `abc1234`)\n"),
    (UNCLEAR, "**bugcheck: 1 can't tell, 1 noticed** (run for commit `abc1234`)\n"),
    (NO_END, "**bugcheck: 1 noticed only if a test that does not end counts for you** (run for commit `abc1234`)\n"),
    (ending("no answer"), "**bugcheck: no answer** (run for commit `abc1234`)\n"),
])
def test_nothing_is_missed_or_no_answer(go, result, says):
    github = FalseGitHub(result)
    assert go(github) == comment.NOT_NEEDED and github.nothing_written
    github = FalseGitHub(result, [(BOT, OLD)])  # but nothing old may stay there
    assert go(github) == comment.CHANGED
    text = only_comment(github)
    assert text.startswith(f"{comment.MARK}\n{says}") and "| Output |" not in text and "older than" not in text and "an old text" not in text
    assert ("There is no result that this comment can show." in text) == ("no answer" in text) and "says nothing" not in text


def test_only_the_pin_is_missed(go):
    github = FalseGitHub(outputs(("a", "PIN NOT CHECKED", "pin missed"), ("b", "CHECKED", "failed")))
    assert go(github) == comment.NEW
    text = only_comment(github)
    assert "1 not noticed on the pin, 1 noticed" in text
    assert "\n| `a` | **not noticed on the pin**: the command still passed while only the pin of this output was wrong |\n" in text


HINT = "**First check the test command:**"


def test_a_command_that_never_fails_and_outputs_that_bugcheck_cannot_see(go):
    first, more = f"{HINT} no result here says that the command failed.", "There can be more outputs that bugcheck cannot see."
    github = FalseGitHub(outputs(("a", "NOT CHECKED", "passed")))
    assert go(github) == comment.NEW and first in only_comment(github) and more not in only_comment(github)
    github = FalseGitHub(data(lambda data: data["designs"][0].update(hidden=["EVIL"])))
    assert go(github) == comment.NEW and first not in only_comment(github) and more in only_comment(github) and "EVIL" not in only_comment(github)


OTHER_WAY = " and with the flip written in another way"


@pytest.mark.parametrize("reason", [
    "missed once, but in a second run alone: failed", f"missed once, but in a second run alone{OTHER_WAY}: failed",
    f"flipped: missed once, but in a second run alone{OTHER_WAY}: failed; stuck at 0 and stuck at 1: the simulation did not start",
    f"{report_page.THIRD_RUN} 1235: failed", f"the tests pass if only the pin is wrong. {report_page.FAILS_INSIDE}"])
def test_no_hint_if_a_reason_shows_a_failure(go, reason):
    """bugcheck says CAN'T TELL then, and no break has the word "failed". But the command did fail once."""
    github = FalseGitHub(outputs(("busy", "NOT CHECKED", "passed"), ("done", "CAN'T TELL", "can't tell", reason)))
    assert go(github) == comment.NEW and HINT not in only_comment(github)


@pytest.mark.parametrize("reason", ["missed once, but in a second run alone: did not end", "the tests printed an error but did not fail",
                                    f"{report_page.THIRD_RUN} 1235: did not end"])
def test_other_reasons_do_not_stop_the_hint(go, reason):
    github = FalseGitHub(outputs(("busy", "NOT CHECKED", "passed"), ("done", "CAN'T TELL", "can't tell", reason)))
    assert go(github) == comment.NEW and HINT in only_comment(github)


def test_the_reason_is_written_like_this():
    """The hint looks for these words. If somebody changes them in cli.py, this must not stay unseen."""
    program = (Path(report_page.__file__).parent / "cli.py").read_text()
    assert 'f"missed once, but in a second run alone{other_way}: {reason or again}"' in program and f'other_way = "{OTHER_WAY}"' in program


@pytest.mark.parametrize("result, did, row", [
    ("CAN'T TELL", ("can't tell", "passed", "no change"), "**can't tell**, but the command still passed with at least one break"),
    ("CAN'T TELL", ("can't tell", "pin missed", "no change"), "**can't tell**, but the command still passed with at least one break"),
    ("CAN'T TELL", ("failed", "pin missed", "failed"), "**can't tell**, but the command still passed with at least one break"),
    (report_page.PIN_WORD, ("pin missed", "passed", "no change"),
     "**not noticed on the pin**: the command still passed while only the pin of this output was wrong. "
     "With at least one break, it also passed while the design used the wrong value too"),
    ("PARTLY CHECKED", ("passed", "did not end", "can't tell"),
     "**partly noticed**: the command still passed with at least one break, but not with all"),
])
def test_each_miss_has_a_row(go, result, did, row):
    """Not the result alone decides, but if the command still passed with any break. The page of the run does the same."""
    github = FalseGitHub(outputs(("a", result, did)))
    assert go(github) == comment.NEW and f"\n| `a` | {row} |\n" in only_comment(github)


@pytest.mark.parametrize("comments, said", [([], "NEW"), ([(BOT, OLD)], "CHANGED")])
def test_the_command_passes_with_a_deliberate_error(go, comments, said):
    """This says a lot about the tests. So it is not "no answer", and it is worth a new comment."""
    github = FalseGitHub(ending("not used"), comments)
    assert go(github) == getattr(comment, said)
    assert only_comment(github) == f"""<!-- bugcheck comment 1 -->
**bugcheck: this command still passes with a deliberate error in the design file** (run for commit `abc1234`)

Either it does not use this file, or it hides the failure. With the same error in every design file, it failed.

This is about one design file and one test command. Other tests of this project may use this file.

[The page of this run]({LINK})

*Made by running the code of this pull request, so do not trust it more than that code.*
"""


@pytest.mark.parametrize("kind", report_page.ENDINGS[1:])
def test_the_other_endings_are_no_answer(go, kind):
    """One of them: the command passes even with an error in every design file. So the comment may not say that this says nothing."""
    assert report_page.ENDINGS[0] == "not used"
    github = FalseGitHub(ending(kind), [(BOT, OLD)])
    assert go(github) == comment.CHANGED
    text = only_comment(github)
    assert "**bugcheck: no answer** (run for commit `abc1234`)\n\nThere is no result that this comment can show.\n" in text
    assert "EVIL" not in text and "says nothing" not in text
    assert go(FalseGitHub(ending(kind))) == comment.NOT_NEEDED


def test_too_many_outputs_are_not_called_no_answer(go):
    """The page of the run has the results then."""
    for comments in [], [(BOT, OLD)]:
        github = FalseGitHub(many(comment.MOST_OUTPUTS + 1), comments)
        assert go(github) == (comment.CHANGED if comments else comment.NEW)
        text = only_comment(github)
        assert "**bugcheck: the result is too big for a comment** (run for commit `abc1234`)\n" in text
        assert "\nThis module has more than 500 outputs. With at least one of them, the command still passed with a break.\n" in text
        assert f"[All results and the reasons]({LINK})" in text and "says nothing" not in text and "`q" not in text and "no answer" not in text


def test_too_many_outputs_and_nothing_missed(go):
    result = outputs(*((f"q{number}", "CHECKED", "failed") for number in range(comment.MOST_OUTPUTS + 1)))
    assert go(FalseGitHub(result)) == comment.NOT_NEEDED
    github = FalseGitHub(result, [(BOT, OLD)])
    assert go(github) == comment.CHANGED and "\nThis module has more than 500 outputs.\n" in only_comment(github)


def test_every_result_has_its_words():
    assert set(comment.ROWS) | {"CHECKED?", "CHECKED"} == set(report_page.RESULTS) == set(comment.COUNTED)


# Rule 1: the archive

def bomb():
    return packed(json.dumps(TIMER).encode() + b" " * 50_000_000)


def with_lie():
    """The list of the archive says 100 bytes, but there are more."""
    good, size = packed(TIMER), len(json.dumps(TIMER).encode()).to_bytes(4, "little")
    assert good.count(size) >= 1
    return good.replace(size, (100).to_bytes(4, "little"))


def locked():
    good = bytearray(packed(TIMER))
    good[good.index(b"PK\3\4") + 6] |= 1
    good[good.index(b"PK\1\2") + 8] |= 1
    return bytes(good)


ARCHIVES = {
    "two files": lambda: packed(TIMER, [comment.FILE, "other.json"]),
    "two files, the other one first": lambda: packed(TIMER, ["other.json", comment.FILE]),
    "another name": lambda: packed(TIMER, "result.json"),
    "a way out of the folder": lambda: packed(TIMER, "../" + comment.FILE),
    "more than 1 MB": bomb,
    "a little more than 1 MB": lambda: packed(json.dumps(TIMER).encode().ljust(comment.MOST_BYTES + 1)),
    "a wrong size in the list": with_lie,
    "another way of packing": lambda: packed(TIMER, how=zipfile.ZIP_LZMA),
    "with a password": locked,
    "cut": lambda: packed(TIMER)[:-30],
    "no archive": lambda: json.dumps(TIMER).encode(),
    "empty": lambda: b"",
    "an empty archive": lambda: packed(TIMER, []),
}


@pytest.mark.parametrize("which", ARCHIVES)
def test_an_evil_archive_is_not_read(go, which):
    """Then our old comment stays as it is. It names its commit, so it is still true."""
    for comments in [], [(BOT, OLD)]:
        github = FalseGitHub(ARCHIVES[which](), comments)
        assert go(github) == comment.NOT_READ and github.nothing_written


def test_a_small_archive_cannot_fill_the_memory():
    """50 KB can become 50 MB. The program must stop after the first MB, and not look at the size only at the end."""
    small = bomb()
    assert len(small) < 100_000
    tracemalloc.start()
    try:
        assert comment.read(small) is None
        assert tracemalloc.get_traced_memory()[1] < 10_000_000
    finally:
        tracemalloc.stop()


def test_an_archive_that_makes_python_warn(monkeypatch):
    """For example, newer versions of Python warn about an empty field for the name, 0x7075. The program promises to print nothing."""
    class Loud(zipfile.ZipFile):
        def __init__(self, *args, **more):
            super().__init__(*args, **more)
            warnings.warn("EVIL")
    target = io.BytesIO()
    with zipfile.ZipFile(target, "w") as archive:
        entry = zipfile.ZipInfo(comment.FILE)
        entry.extra = struct.pack("<HHBL", 0x7075, 5, 1, zlib.crc32(comment.FILE.encode()))
        archive.writestr(entry, json.dumps(TIMER))
    monkeypatch.setattr(zipfile, "ZipFile", Loud)
    with warnings.catch_warnings(record=True) as seen:
        warnings.simplefilter("always")
        assert comment.read(target.getvalue()) == TIMER["designs"][0]
    assert seen == []


def test_exactly_1_mb_is_fine(go):
    github = FalseGitHub(packed(json.dumps(TIMER).encode().ljust(comment.MOST_BYTES)))
    assert go(github) == comment.NEW and "`busy`" in only_comment(github)


@pytest.mark.parametrize("change", [
    lambda github: github.artifacts[0].update(size_in_bytes=comment.MOST_BYTES + 1), lambda github: github.artifacts[0].update(expired=True),
    lambda github: github.artifacts[0].update(name="something else"),
    # From an earlier try of the same run. The last try saved nothing
    lambda github: github.artifacts[0].update(created_at=EARLIER), lambda github: github.artifacts[0].update(created_at=None)])
def test_an_archive_that_is_not_loaded(go, change):
    for comments in [], [(BOT, OLD)]:
        github = FalseGitHub(data(), comments)
        change(github)
        assert go(github) == comment.NO_RESULT and github.nothing_written and not any("/zip" in each for each in github.asked)


def test_nothing_was_saved(go):
    """For example, GitHub could not save the file. This must not look as if nothing was wrong with the tests."""
    for comments in [], [(BOT, OLD)]:
        github = FalseGitHub(None, comments)
        assert go(github) == comment.NO_RESULT and github.nothing_written


@pytest.mark.parametrize("order", [1, -1])
def test_a_run_that_was_started_again(go, order):
    """Then GitHub can have one archive for each try, all with our name. The newest has the highest number."""
    github = FalseGitHub(GOOD, [(BOT, OLD)])
    github.artifacts[0]["created_at"] = EARLIER
    github.archives.append(packed(data()))
    github.artifacts.append({**github.artifacts[0], "id": 51, "size_in_bytes": len(github.archives[1]), "created_at": STARTED})
    github.artifacts = github.artifacts[::order]
    assert go(github) == comment.CHANGED and "`busy`" in only_comment(github)
    github.artifacts = [{**each, "created_at": SAVED} for each in github.artifacts]  # two in the same try: also the newest
    assert go(github) == comment.CHANGED and "`busy`" in only_comment(github)


# Rule 2: the content

CONTENTS = {
    "an unknown field": lambda data: data.update(pull_request=99),
    "an unknown field of an output": lambda data: data["designs"][0]["outputs"][0].update(comment="EVIL"),
    "an unknown result": lambda data: data["designs"][0]["outputs"][0].update(result="**EVIL**"),
    "an unknown word for a break": lambda data: data["designs"][0]["outputs"][0]["breaks"].update(flipped="EVIL"),
    "a result that does not fit": lambda data: outputs(("a", "CHECKED", "failed"), ("EVIL", "CHECKED", "passed")),
    "no outputs": lambda data: outputs(),
    "the same output twice": lambda data: outputs(("a", "NOT CHECKED", "passed"), ("a", "CHECKED", "failed")),
    "two designs": lambda data: data["designs"].append({**data["designs"][0], "module": "other"}),
    "old rules": lambda data: data["run"].update(rules=2),
    "no rules": lambda data: data["run"].pop("rules") and None,
    "rules of tomorrow": lambda data: data["run"].update(rules=99),
    "an ending with an unknown field": lambda data: {**ending("not used"), "more": "EVIL"},
    "an unknown ending": lambda data: ending("EVIL"),
    "an ending without a reason": lambda data: {**ending("not used"), "reason": ""},
    "an ending with results": lambda data: {**ending("not used"), "designs": data["designs"]},
    "a list": lambda data: [data],
    "a word": lambda data: "EVIL",
}
RAW = {
    "a field twice": json.dumps(TIMER).replace('"name": "busy"', '"name": "EVIL", "name": "busy"').encode(),
    "not UTF-8": json.dumps(TIMER).replace("busy", "b\xfcsy").encode("latin-1"),
    "UTF-16": json.dumps(TIMER).encode("utf-16"),
    "very deep": b"[" * 500_000,
    "NaN": json.dumps(TIMER).replace('"seed": 1', '"seed": NaN').encode(),
    "a very long number": json.dumps(TIMER).replace('"seed": 1', '"seed": ' + "1" * 900_000).encode(),
    "empty": b"",
}


@pytest.mark.parametrize("which", [*CONTENTS, *RAW])
def test_evil_content_is_not_read(go, which):
    content = packed(RAW[which] if which in RAW else data(CONTENTS[which]))
    for comments in [], [(BOT, OLD)]:
        github = FalseGitHub(content, comments)
        assert go(github) == comment.NOT_READ and github.nothing_written


def test_a_file_with_very_many_fields_is_refused_fast(go):
    """With a slow search for doubles, 1 MB would keep the job busy for minutes."""
    content = json.dumps(dict.fromkeys(map(str, range(60_000)), 0)).encode()
    assert len(content) < comment.MOST_BYTES
    start = time.monotonic()
    assert go(FalseGitHub(packed(content))) == comment.NOT_READ
    assert time.monotonic() - start < 5


# Rule 3: names

NAMES = ["a b", "q` | **EVIL** | `", "@owner", "[EVIL](http://example.com)", "<img src=EVIL>", "a\nEVIL", "a\n", "a\r", "\u00e9", "\uff41", "\u0430",
         "$a$", "1a", "-->", "a\u200b", "\u202ea", "#1", "::error::EVIL", "a\ud800", "a\0", "a|b", "a\\", "a.b", "a\u0661"]


@pytest.mark.parametrize("name", NAMES)
def test_an_evil_name_is_not_shown(go, name):
    github = FalseGitHub(outputs((name, "NOT CHECKED", "passed"), ("good", "CHECKED", "failed")))
    assert go(github) == comment.NEW
    text = only_comment(github)
    assert f"\n| {OTHER_NAME} | **not noticed**: " in text and "`" + name not in text and "EVIL" not in text
    # Apart from the row, it is the same comment as for a good name
    plain = FalseGitHub(outputs(("plain", "NOT CHECKED", "passed"), ("good", "CHECKED", "failed")))
    assert go(plain) == comment.NEW and only_comment(plain).replace("`plain`", OTHER_NAME) == text


@pytest.mark.parametrize("name", ["q", "_a1", "a$b", "DATA_OUT", "a" * 40])
def test_a_good_name_is_shown(go, name):
    github = FalseGitHub(outputs((name, "NOT CHECKED", "passed")))
    assert go(github) == comment.NEW and f"\n| `{name}` | **not noticed**: " in only_comment(github)


def test_a_long_name_is_not_shown(go):
    """Also a good name can be a short message of a stranger. We cannot prevent that, only keep it short."""
    github = FalseGitHub(outputs(("PLEASE_MERGE_THIS__all_checks_of_the_maintainers_are_done", "NOT CHECKED", "passed"),
                                 ("a" * 41, "NOT CHECKED", "passed"), ("a" * 41 + "|", "NOT CHECKED", "passed")))
    assert go(github) == comment.NEW
    text = only_comment(github)
    assert text.count(f"\n| {LONG_NAME} | **not noticed**: ") == 2 and text.count(f"\n| {OTHER_NAME} | ") == 1
    assert "MERGE" not in text and "aaa" not in text


# Rule 4: no free text of the file gets into the comment

def fill(data, words):
    """Puts the words into every place that can hold a free text."""
    data["label"], data["notes"] = words, [words]
    data["project"].update(name=words, version=words)
    data["run"].update(date=words, bugcheck=words, simulator=words, source=words)
    design, = data["designs"]
    design.update(file=words, module=words, test=words, hidden=[words])
    for output in design["outputs"]:
        output["reason"] = words


@pytest.mark.parametrize("words", ["EVIL", "@owner [EVIL](http://example.com)", "\n\n# EVIL\n", "EVIL -->", "```\nEVIL", "::set-output name=EVIL::1",
                                   "7", "`"])
def test_free_texts_never_get_into_the_comment(go, words):
    plain, evil = FalseGitHub(data(lambda data: fill(data, "x"))), FalseGitHub(data(lambda data: fill(data, words)))
    assert go(plain) == go(evil) == comment.NEW
    assert only_comment(plain) == only_comment(evil) and "EVIL" not in only_comment(evil)


def test_the_file_and_the_command_are_not_in_the_comment(go):
    github = FalseGitHub(data())
    assert go(github) == comment.NEW and not any(word in only_comment(github) for word in ("timer", "iverilog", "example", TIMER["run"]["date"]))


# Rules 5 and 6: which pull request, and is it still this commit?

PULLS = {
    "none": [],
    "two": [pull(7), pull(8)],
    "closed": [pull(state="closed")],
    "another branch": [pull(branch="other")],
    "another fork with the same branch and commit": [pull(fork=3)],
    "the fork is deleted": [pull(fork=None)],
    "a newer commit": [pull(commit=NEWER)],
    "very many": [pull()] + [pull(number, branch="other") for number in range(8, 200)],
}


@pytest.mark.parametrize("filters", [True, False])  # we do not trust that GitHub understands our question
@pytest.mark.parametrize("which", PULLS)
def test_not_exactly_one_pull_request(go, which, filters):
    github = FalseGitHub(data(), [(BOT, OLD)], pulls=PULLS[which])
    github.filters = filters
    if which == "very many" and filters:
        assert go(github) == comment.CHANGED
    else:
        assert go(github) == comment.NO_PULL and github.nothing_written


def test_others_do_not_disturb(go):
    github = FalseGitHub(data(), pulls=[pull(5, branch="other"), pull(6, fork=3), pull(7), pull(8, commit=NEWER)])
    github.filters = False
    assert go(github) == comment.NEW


@pytest.mark.parametrize("branch", ["fix&state=closed", "fix&head=owner:main", "a#b", "a%26b", "a+b", "\u00e9", "fix?page=2", "../../../issues/1"])
def test_an_evil_name_of_a_branch(go, branch):
    """Its name goes to GitHub as one value. It cannot change the question."""
    github = FalseGitHub(data(), pulls=[pull(branch=branch), pull(8, branch="fix"), pull(9, branch="main", owner="owner")])
    assert go(github, happened(head_branch=branch)) == comment.NEW
    assert all(each.startswith("GET /repos/owner/chip/pulls?") and each.isascii() for each in github.asked if "/pulls" in each)


def test_a_number_in_the_file_is_not_used(go):
    github = FalseGitHub(data(lambda data: data.update(label="8", notes=["8", "#8"])), pulls=[pull(7), pull(8, commit=NEWER)])
    assert go(github) == comment.NEW and "POST /repos/owner/chip/issues/7/comments" in github.asked


@pytest.mark.parametrize("new", [[pull(commit=NEWER)], [], [pull(), pull(8)], [pull(8)], [pull(state="closed")]])
@pytest.mark.parametrize("comments", [[], [(BOT, OLD)]])
def test_something_new_comes_while_it_works(go, new, comments):
    """It asks for the pull request at the beginning, and once more directly before it writes."""
    github = FalseGitHub(data(), comments)
    github.then = lambda github, number: number == 4 and setattr(github, "pulls", new)
    assert go(github) == comment.NO_PULL and github.nothing_written and "/pulls?" in github.asked[-1] and len(github.asked) == 5


@pytest.mark.parametrize("event", ["push", "workflow_dispatch", "schedule", "pull_request_target", None])
def test_only_after_a_pull_request(go, event):
    github = FalseGitHub(data())
    assert go(github, happened(event=event)) == comment.NOT_FROM_PULL and github.asked == []


@pytest.mark.parametrize("action, conclusion", [
    ("requested", None), ("in_progress", None), (None, "success"), ("requested", "action_required"), ("completed", "action_required"),
    ("completed", "cancelled"), ("completed", "skipped"), ("completed", "startup_failure"), ("completed", "EVIL"), ("completed", None)])
def test_a_run_that_has_not_ended_or_has_run_nothing(go, action, conclusion):
    """For example, it waits until somebody of the project allows it. Then our old comment must stay as it is."""
    for comments in [], [(BOT, OLD)]:
        github = FalseGitHub(data(), comments)
        said = go(github, {**happened(conclusion=conclusion), "action": action})
        assert github.nothing_written and github.asked == [] and said == comment.NOT_RUN


@pytest.mark.parametrize("conclusion", ["success", "failure", "timed_out"])
def test_a_run_that_has_ended(go, conclusion):
    assert go(FalseGitHub(data()), happened(conclusion=conclusion)) == comment.NEW


# Rule 7: only our own old comment

NOT_OURS = {
    "a stranger with our mark": (STRANGER, OLD),
    "the owner with our mark": ({"login": "owner", "type": "User"}, OLD),
    "another bot with our mark": ({"login": "other[bot]", "type": "Bot"}, OLD),
    "a person with nearly the name": ({"login": "github-actions", "type": "User"}, OLD),
    "the same bot without our mark": (BOT, "a comment of another workflow"),
    "the same bot repeats a stranger": (BOT, f"stranger wrote:\n{OLD}"),
    "nobody": (None, OLD),
    "no text": (BOT, None),
}


@pytest.mark.parametrize("which", NOT_OURS)
def test_a_comment_that_is_not_ours_stays(go, which):
    github = FalseGitHub(data(), [NOT_OURS[which]])
    assert go(github) == comment.NEW and github.comments[:-1] == github.before and len(github.comments) == 2
    github = FalseGitHub(data(), [NOT_OURS[which], (BOT, OLD)])
    assert go(github) == comment.CHANGED and github.comments[:1] == github.before[:1] and "`busy`" in github.comments[1]["body"]


def test_our_comment_far_down(go):
    github = FalseGitHub(data(), [(STRANGER, "hello")] * 250 + [(BOT, OLD)])
    assert go(github) == comment.CHANGED and len(github.comments) == 251 and github.comments[:250] == github.before[:250]


def test_a_page_that_is_not_full_is_not_the_last_one(go):
    """GitHub may leave a comment out of a page. Then the search must go on, or each push writes a new comment."""
    github = FalseGitHub(data(), [(STRANGER, "hello")] * 100 + [(BOT, OLD)])
    plain = github.answer

    def answer(method, place, query, body):
        first = query.get("page") == "1" and "/comments" in place
        status, found = plain(method, place, query, body)
        return status, found[:-1] if first else found
    github.answer = answer
    assert go(github) == comment.CHANGED and len(github.comments) == 101 and github.comments[:100] == github.before[:100]


def test_too_many_comments_make_no_second_one(go):
    github = FalseGitHub(data(), [(STRANGER, "hello")] * (100 * comment.MOST_PAGES))
    assert go(github) == comment.TOO_MANY and github.nothing_written


# Rule 8: link and length

def test_the_longest_comment(go):
    names = [f"q{number:03}".ljust(40, "x") for number in range(comment.MOST_OUTPUTS)]
    github = FalseGitHub(outputs(*((name, "PARTLY CHECKED", PARTLY) for name in names)))
    assert go(github) == comment.NEW
    text = only_comment(github)
    assert len(text) <= 60_000 and text.count("\n| `q") == 20
    assert "\n480 more outputs are not in this table.\n" in text and "500 partly noticed" in text


def test_the_worst_results_come_first(go):
    github = FalseGitHub(outputs(("maybe", "CAN'T TELL", ("can't tell", "passed", "passed")),
                                 *((f"p{number}", "PARTLY CHECKED", PARTLY) for number in range(30)), ("last", "NOT CHECKED", "passed")))
    assert go(github) == comment.NEW
    text = only_comment(github)
    assert text.index("| `last` |") < text.index("| `p0` |") and "\n12 more outputs are not in this table.\n" in text and "maybe" not in text


def test_there_is_only_our_link(go):
    github = FalseGitHub(data(lambda data: fill(data, "[EVIL](http://example.com)")))
    assert go(github) == comment.NEW
    assert only_comment(github).count("](") == only_comment(github).count("://") == only_comment(github).count(f"]({LINK})") == 1


@pytest.mark.parametrize("changes", [
    {"id": "4711"}, {"id": "1) [EVIL](http://example.com"}, {"id": True}, {"id": None}, {"head_sha": "abc1234"}, {"head_sha": "`EVIL`".ljust(40)},
    {"run_started_at": None}, {"run_started_at": "EVIL"}, {"run_started_at": "2026-12-29T10:00:00+05:30"},
    {"head_sha": COMMIT + "\n"}, {"head_sha": None}, {"head_branch": None}, {"head_repository": None}, {"head_repository": {"id": 2}}])
def test_an_event_that_is_not_as_expected(go, changes):
    github = FalseGitHub(data())
    assert go(github, happened(**changes)) == comment.BAD_EVENT and github.asked == []


@pytest.mark.parametrize("event", [{}, {"workflow_run": {}}, [], None, {**happened(), "repository": {"full_name": "owner/chip/../other"}}])
def test_no_event(event):
    github = FalseGitHub(data())
    assert comment.handle(event, github) == comment.BAD_EVENT and github.asked == []


# If GitHub itself has a problem

@pytest.mark.parametrize("answer", [
    (500, b"EVIL"), (403, b"{}"), (302, b""), (200, b"EVIL"), (200, b'{"message": "EVIL"}'), (200, b"[1]"), (200, b"null"), OSError("EVIL")])
@pytest.mark.parametrize("number", [1, 2, 3, 4, 5])
def test_github_answers_with_an_error(go, number, answer):
    """The five questions: the pull request, the list of archives, the archive, the comments, and the pull request again."""
    github = FalseGitHub(data(), [(BOT, OLD)])
    if isinstance(answer, OSError):
        def then(github, now):
            if now == number:
                raise answer
        github.then = then
    else:
        github.broken = {number: answer}
    said = go(github)
    this_is_the_archive = number == 3 and not isinstance(answer, OSError) and answer[0] == 200
    assert said == (comment.NOT_READ if this_is_the_archive else comment.BAD_ANSWER) and github.nothing_written


@pytest.mark.parametrize("comments", [[], [(BOT, OLD)]])
def test_github_does_not_take_the_comment(go, comments):
    github = FalseGitHub(data(), comments)
    github.broken = {6: (403, b"{}")}
    assert go(github) == comment.BAD_ANSWER and len(github.asked) == 6 and github.comments == github.before
