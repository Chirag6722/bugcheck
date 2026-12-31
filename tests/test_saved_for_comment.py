"""The two actions for the comment under a pull request: what they may do, if their names fit together, and what one saves for the other.

A is the first workflow. It runs the code of a pull request, so it may only read. B is the second one, and it writes the comment.
"""

import json
import re
import subprocess

import pytest

from bugcheck import comment, github, report_page
from test_comment import COMMIT, packed
from test_github import ACTION, ROOT, check, project  # noqa: F401

ACTION_B = (ROOT / "comment" / "action.yml").read_text()
UPLOAD = "actions/upload-artifact@"


def lines(text):
    return [line for line in text.splitlines() if line.strip() and not line.lstrip().startswith("#")]


def test_the_action_of_b_starts_only_our_program():
    text = "\n".join(lines(ACTION_B))
    assert "uses" not in text and "inputs" not in text and text.count("run: ") == 1 and text.count("- ") == 1
    program, = re.findall(r'^      run: python3 -I "\$GITHUB_ACTION_PATH/(.*)"$', text, re.M)
    assert (ROOT / "comment" / program).resolve() == (ROOT / "src/bugcheck/talk.py").resolve() and (ROOT / "comment" / program).is_file()
    assert re.findall(r"^        (\w+): (.*)$", text, re.M) == [("BUGCHECK_TOKEN", "${{ github.token }}")] and text.count("${{") == 1


def test_the_names_fit_together():
    upload = ACTION.split(f"uses: {UPLOAD}")[1]
    saved = dict(re.findall(r"^        ([\w-]+): (.*)$", upload, re.M))
    assert saved == {"name": comment.ARTIFACT, "path": "${{ runner.temp }}/" + github.KEPT, "if-no-files-found": "warn", "retention-days": "1"}
    assert github.KEPT == f"{comment.ARTIFACT}/{comment.FILE}"
    # If GitHub cannot save the file, the job must stay green. It is only for information
    assert f"\n    - if: inputs.comment == 'true'\n      continue-on-error: true\n      uses: {UPLOAD}" in ACTION


def test_the_upload_has_a_full_commit():
    commit, = re.findall(rf"uses: {UPLOAD}(\S+)", ACTION)
    assert re.fullmatch("[0-9a-f]{40}", commit) and "uses: " not in ACTION_B


# What A saves, and what B makes of it

NOT_SAVED = "bugcheck: the result could not be saved for the comment\n"


def saved(project, **inputs):  # noqa: F811
    place = project.parent / "runner"
    place.mkdir(exist_ok=True)
    code, page, log = check(project, more={"RUNNER_TEMP": str(place)}, **inputs)
    assert NOT_SAVED not in log
    return code, page, place / github.KEPT


def test_from_a_to_b(project):  # noqa: F811
    code, page, file = saved(project, comment="true")
    assert code == 0 and page.startswith("## bugcheck: 1 noticed, 1 partly noticed, 1 not noticed\n")
    text = comment.text(comment.read(packed(file.read_bytes())), COMMIT, "LINK")
    assert "**bugcheck: 1 not noticed, 1 partly noticed, 1 noticed**" in text and "\n| `top` | **not noticed**: " in text
    assert "\n| `half` | **partly noticed**: " in text and "`q`" not in text


@pytest.mark.parametrize("inputs", [{}, {"comment": "false"}])
def test_nothing_is_saved_if_nobody_asked(project, inputs):  # noqa: F811
    code, _, file = saved(project, **inputs)
    assert code == 0 and not file.parent.exists()


def test_a_wrong_word_is_a_wrong_setup(project):  # noqa: F811
    code, page, file = saved(project, comment="yes")
    assert code == 1 and "The input `comment` must be true or false, and not `yes`." in page and not file.parent.exists()


def test_no_answer_is_saved_and_b_says_so(project):  # noqa: F811
    code, page, file = saved(project, comment="true", test="false")
    assert code == 0 and page.startswith("## bugcheck: no answer\n")
    assert json.loads(file.read_text())["format"] == report_page.ENDING_FORMAT and comment.read(packed(file.read_bytes())) == comment.NO_ANSWER


def test_not_used_from_a_to_b(project):  # noqa: F811
    """This command looks only at another design file."""
    (project / "other.v").write_text("module other; endmodule\n")
    subprocess.run("git init -q && git add .", shell=True, cwd=project, check=True)  # or it could be an old build
    code, _, file = saved(project, comment="true", test="! grep -q 'deliberate error' other.v")
    assert code == 0 and comment.read(packed(file.read_bytes())) == comment.NOT_USED
    # And one that notices no error anywhere. Then bugcheck does not know why, so the comment must not say it
    code, _, file = saved(project, comment="true", test="true")
    assert code == 0 and json.loads(file.read_text())["ending"] == "no answer" and "in every design file" in file.read_text()
    assert comment.read(packed(file.read_bytes())) == comment.NO_ANSWER


@pytest.mark.parametrize("place", ["missing", "a file", "not set", ""])
def test_if_it_cannot_be_saved_there_is_still_a_summary(project, place):  # noqa: F811
    (project.parent / "a file").write_text("")
    more = {} if place == "not set" else {"RUNNER_TEMP": place and str(project.parent / place)}
    code, page, log = check(project, more=more, comment="true")
    assert code == 0 and log.count(NOT_SAVED) == 1 and not (project / "bugcheck-result").exists()
    assert page.startswith("## bugcheck: 1 noticed, 1 partly noticed, 1 not noticed\n")


TRIED = ROOT / "docs" / "github-comment-tried.md"
HOW_FAR = ("ried on GitHub on one day only, 31 December 2026, in our own project, under one pull request of our own, never from a fork "
           "(the full list is in docs/github-comment-tried.md). It does not compare with the base branch, so it can name gaps that are older "
           "than the pull request")


def test_both_actions_say_what_was_tried_and_what_not():
    """Until the first try on GitHub, on 31 December 2026, both began with "Not tried on GitHub yet". Now they say how far that try went.
    To change when more has been tried, or when the comment compares with the base branch."""
    first, = re.findall(r"^  comment:\n    description: (.*)$", ACTION, re.M)
    second, = re.findall(r"^description: (.*)$", ACTION_B, re.M)
    assert first == "Please leave it out for now. It saves the result, so that a second workflow can write a comment. That comment was t" + HOW_FAR
    assert second == "Please do not use it yet. Writes a comment, in a workflow that never gets the code of the pull request. T" + HOW_FAR
    for each in first, second:  # so that each stays one plain text for YAML
        assert ": " not in each and " #" not in each and each[0].isalpha()


def test_the_page_about_the_try_is_there():
    """Both actions name this page. What it says that the comment writes about itself must be a sentence of the program."""
    page = TRIED.read_text(encoding="utf-8")
    title = "# The comment under a pull request: what we have tried on GitHub, and what not\n\n"
    assert page.startswith(title + "**Please do not use the comment yet.** ")
    assert re.findall(r"^## (.*)$", page, re.M) == ["What we tried, on 31 December 2026", "What we have not tried", "What we know is not right"]
    assert re.findall(r"^\| (\d) \|", page, re.M) == list("123456")
    said, = re.findall(r'It says so itself: "(.*)"$', page, re.M)
    assert f'["{said}"]' in (ROOT / "src" / "bugcheck" / "comment.py").read_text(encoding="utf-8")
    links = re.findall(r"\]\((?!https://)([^)#]+)", page)
    assert links and all((TRIED.parent / name).is_file() for name in links)
