"""Writes one comment under a pull request: which outputs its test command did not notice.

This belongs to a second workflow, which starts when the first one has ended. The first one runs the code of the pull request
and may only read. This one may write, so it runs nothing of the pull request, and it trusts nothing that comes from there:
- The result file can say anything. Only known words, numbers and simple names of outputs get into the comment.
- The name of a branch can be anything. It is only part of a question to GitHub.
- GitHub obeys some printed lines. So nothing is printed here, and handle() gives back only one of OUTCOMES.

What we cannot prevent: somebody can fake the result of their own pull request. The comment says so. And a name of an output can be a
short message of a stranger, for example MERGE_THIS. So a name in the comment has at most 40 letters.
"""

import io
import json
import re
import warnings
import zipfile
from urllib.parse import urlencode

from bugcheck import report_page
from bugcheck.cli import judge
from bugcheck.github import COUNTED

SERVER = "https://github.com"
MARK = "<!-- bugcheck comment 1 -->"  # the first line of our comment. Nobody sees it on the page
AUTHOR = {"login": "github-actions[bot]", "type": "Bot"}
ARTIFACT, FILE = "bugcheck-result", "bugcheck-result.json"  # what the first workflow saves, and the only file in it
MOST_BYTES, MOST_OUTPUTS, MOST_ROWS = 1_000_000, 500, 20
MOST_PAGES = 30  # with 100 comments each
PER_PAGE = 100
RULES = (3, 4)  # the check on GitHub never used older ones
NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_$]*")
LONGEST_NAME = 40
RUN_AGAIN_FAILED = re.compile("in a second run alone(?: and with the flip written in another way)?: failed")  # a part of a reason, see cli.py

ROWS = {
    "NOT CHECKED": "**not noticed**: the command noticed none of the breaks that changed this output",
    "PARTLY CHECKED": "**partly noticed**: the command still passed with at least one break, but not with all",
    report_page.PIN_WORD: "**not noticed on the pin**: the command still passed while only the pin of this output was wrong",
    "CAN'T TELL": "**can't tell**, but the command still passed with at least one break",
}
NOT_ONLY_THE_PIN = ". With at least one break, it also passed while the design used the wrong value too"
# From report_page.ENDINGS. The first one: the command passes with a deliberate error in this file, but not with one in every design file
NOT_USED, NO_ANSWER = "not used", "no answer"

NEW = "wrote a new comment"
CHANGED = "changed our old comment"
NOT_NEEDED = "no comment: there is no result that needs one"
NOT_FROM_PULL = "no comment: the first run was not started by a pull request"
NOT_RUN = "no comment: the first run has not ended, or somebody stopped it, or it did not start"
NO_RESULT = "no comment: the first run saved no result that we can load"
NOT_READ = "no comment: the result that the first run saved is not right"
NO_PULL = "no comment: there is not exactly one open pull request with this branch and this commit"
TOO_MANY = "no comment: there are too many comments to look for our old one"
BAD_EVENT = "no comment: what GitHub says about the first run is not as expected"
BAD_ANSWER = "stopped: GitHub gave an answer that is not as expected"
OUTCOMES = (NEW, CHANGED, NOT_NEEDED, NOT_FROM_PULL, NOT_RUN, NO_RESULT, NOT_READ, NO_PULL, TOO_MANY, BAD_EVENT, BAD_ANSWER)


class Stop(Exception):
    """Nothing more is written. It holds one of OUTCOMES."""


# From the archive to the result

def unpack(archive):
    """The content of the only file in it. It stays in memory, so no name in the archive can become a place on the disk."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # Python prints one for some strange archives, and nothing may be printed here
        with zipfile.ZipFile(io.BytesIO(archive)) as files:
            entry, = files.infolist()
            if entry.filename != FILE or entry.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                raise report_page.BadFile("not our file")
            with files.open(entry) as file:
                content = file.read(MOST_BYTES + 1)  # what the archive says about the size can be wrong
    if len(content) > MOST_BYTES:
        raise report_page.BadFile("too big")
    return content


def no_doubles(pairs):
    """report_page.no_doubles looks through all names for each name. A big file could keep this job busy for minutes."""
    if len(dict(pairs)) != len(pairs):
        raise report_page.BadFile("a field is there twice")
    return dict(pairs)


def read(archive):
    """The one design in the result file, or NOT_USED, or NO_ANSWER. If there is any mistake in the file: None, and not a part of it."""
    try:
        data = json.loads(unpack(archive).decode("utf-8"), object_pairs_hook=no_doubles)
        if data["format"] == report_page.ENDING_FORMAT:
            report_page.check_ending(data)
            return NOT_USED if data["ending"] == NOT_USED else NO_ANSWER
        report_page.check(data)
        design, = data["designs"]
        fits = all(judge(output["breaks"].values()) == output["result"] for output in design["outputs"])
        return design if fits and data["run"].get("rules") in RULES else None
    except Exception:  # a stranger made this file, and the ways in which it can be wrong have no end
        return None


# From the result to the text

def shown(name):
    if not NAME.fullmatch(name):
        return "(a name with other signs)"
    return f"`{name}`" if len(name) <= LONGEST_NAME else "(a name too long for this table)"


def missed_in(design):
    """The outputs with a break that the command did not notice, the worst first. The page of the run goes by the breaks too."""
    order = list(ROWS)
    return sorted((output for output in design["outputs"] if {"passed", "pin missed"} & set(output["breaks"].values())),
                  key=lambda output: order.index(output["result"]))


def row(output):
    more = NOT_ONLY_THE_PIN if output["result"] == report_page.PIN_WORD and "passed" in output["breaks"].values() else ""
    return f"| {shown(output['name'])} | {ROWS[output['result']]}{more} |"


def shows_a_failure(output):
    """A command can also fail in a second run. Then no break has the word "failed", but the reason says it."""
    reason = output.get("reason", "")
    return "failed" in output["breaks"].values() or report_page.shows_a_failure(reason) or bool(RUN_AGAIN_FAILED.search(reason))


def text(result, commit, link):
    """The whole comment. The result comes from read(), the rest from GitHub.

    A run for a pull request can test the commit alone, or the commit together with the main branch. So it says only "run for commit".
    """
    if result == NO_ANSWER:
        title, link_text = "no answer", "The page of this run may say why"
        lines = ["There is no result that this comment can show."]  # and not more: the command can also pass with an error in every file
    elif result == NOT_USED:
        title, link_text = "this command still passes with a deliberate error in the design file", "The page of this run"
        lines = ["Either it does not use this file, or it hides the failure. With the same error in every design file, it failed.", "",
                 "This is about one design file and one test command. Other tests of this project may use this file."]
    elif len(result["outputs"]) > MOST_OUTPUTS:
        title, link_text = "the result is too big for a comment", "All results and the reasons"
        lines = [f"This module has more than {MOST_OUTPUTS} outputs."
                 + " With at least one of them, the command still passed with a break." * bool(missed_in(result))]
    else:
        title, lines = about_outputs(result)
        link_text = "All results and the reasons"
    return "\n".join([MARK, f"**bugcheck: {title}** (run for commit `{commit[:7]}`)", "", *lines, "", f"[{link_text}]({link})", "",
                      "*Made by running the code of this pull request, so do not trust it more than that code.*", ""])


def about_outputs(design):
    """The title and the lines under it."""
    outputs, missed = design["outputs"], missed_in(design)
    counts = {result: sum(output["result"] == result for output in outputs) for result in report_page.RESULTS}
    title = ", ".join(f"{count} {COUNTED[result]}" for result, count in counts.items() if count)
    lines = []
    if missed:
        lines += ["| Output | Result |", "|---|---|", *map(row, missed[:MOST_ROWS]), ""]
    if len(missed) > MOST_ROWS:
        lines += [f"{len(missed) - MOST_ROWS} more outputs are not in this table.", ""]
    if missed and not any(map(shows_a_failure, outputs)):
        lines += ["**First check the test command:** no result here says that the command failed. Does it end with an error when a test "
                  "fails? If not, these results can be wrong.", ""]
    lines += ["This is about one module and one test command. Other tests of this project may notice more."]
    if design.get("hidden"):
        lines += ["There can be more outputs that bugcheck cannot see."]
    if missed:
        lines += ["What is not noticed can be older than this pull request. bugcheck did not compare."]
    if counts["CHECKED"]:
        lines += ['"Noticed" means only these breaks. Smaller mistakes can still slip through.']
    return title, lines


# GitHub. talk(method, path, body) is the only way to it. It gives back the status and the bytes of the answer

def ask(talk, method, path, body=None, wanted=200):
    status, content = talk(method, path, body)
    if status != wanted:
        raise Stop(BAD_ANSWER)
    return json.loads(content)


def about(event):
    """What we need from the event, each part looked at: the project, the run, when its last try began, the commit, the branch, and the fork."""
    try:
        run, project = event["workflow_run"], event["repository"]["full_name"]
        number, started, commit, branch = run["id"], run["run_started_at"], run["head_sha"], run["head_branch"]
        kind = run["event"]
        if kind != "pull_request":
            raise Stop(NOT_FROM_PULL)
        if event["action"] != "completed" or run["conclusion"] not in ("success", "failure", "timed_out"):  # it can wait for an approval
            raise Stop(NOT_RUN)
        fork, owner = run["head_repository"]["id"], run["head_repository"]["owner"]["login"]
        good = (type(number) is type(fork) is int and re.fullmatch("[0-9a-f]{40}", commit) and re.fullmatch(r"[\w.-]+/[\w.-]+", project, re.ASCII)
                and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", started, re.ASCII) and isinstance(branch, str) and isinstance(owner, str))
    except (KeyError, TypeError):
        good = False
    if not good:
        raise Stop(BAD_EVENT)
    return project, number, started, commit, branch, fork, owner


def find_pull(talk, project, commit, branch, fork, owner):
    """The number of the one open pull request from this branch of this fork that is still at this commit."""
    found = ask(talk, "GET", f"/repos/{project}/pulls?" + urlencode({"state": "open", "head": f"{owner}:{branch}", "per_page": PER_PAGE}))
    if len(found) >= PER_PAGE:  # then GitHub did not understand the question, and there can be more
        raise Stop(NO_PULL)
    numbers = [pull["number"] for pull in found if pull["state"] == "open" and pull["head"]["ref"] == branch and pull["head"]["sha"] == commit
               and (pull["head"]["repo"] or {}).get("id") == fork]
    if len(numbers) != 1 or type(numbers[0]) is not int:
        raise Stop(NO_PULL)
    return numbers[0]


def get_archive(talk, project, run, started):
    """The archive with the result of the last try of this run.

    If somebody starts a run again, GitHub can keep the archives of all tries, all with our name. The newest has the highest number.
    """
    answer = ask(talk, "GET", f"/repos/{project}/actions/runs/{run}/artifacts?" + urlencode({"name": ARTIFACT, "per_page": PER_PAGE}))
    found = [each for each in answer["artifacts"] if each["name"] == ARTIFACT and (each["created_at"] or "") >= started]
    newest = max(found, key=lambda each: each["id"], default=None)
    if newest is None or newest["expired"] or newest["size_in_bytes"] > MOST_BYTES:
        raise Stop(NO_RESULT)
    status, content = talk("GET", f"/repos/{project}/actions/artifacts/{int(newest['id'])}/zip", None)
    if status != 200:
        raise Stop(BAD_ANSWER)
    return content


def is_ours(comment):
    """The mark alone is not enough: everybody can write it. And the same bot also writes for other workflows of the project."""
    user = comment.get("user") or {}
    return all(user.get(name) == value for name, value in AUTHOR.items()) and (comment.get("body") or "").startswith(MARK)


def find_comment(talk, project, pull):
    """The number of our old comment, or None."""
    for page in range(1, MOST_PAGES + 1):
        comments = ask(talk, "GET", f"/repos/{project}/issues/{pull}/comments?" + urlencode({"per_page": PER_PAGE, "page": page}))
        for comment in comments:
            if is_ours(comment):
                return int(comment["id"])
        if not comments:  # a page with fewer than 100 may not be the last one: GitHub could leave one out
            return None
    raise Stop(TOO_MANY)  # a new one could be the second one


def write_comment(event, talk):
    """Without a new result that we can read, our old comment stays as it is. It names its commit, so it is still true."""
    project, run, started, commit, *place = about(event)
    pull = find_pull(talk, project, commit, *place)
    result = read(get_archive(talk, project, run, started))
    if result is None:
        return NOT_READ
    old = find_comment(talk, project, pull)
    if old is None and (result == NO_ANSWER or result != NOT_USED and not missed_in(result)):
        return NOT_NEEDED
    body = {"body": text(result, commit, f"{SERVER}/{project}/actions/runs/{run}")}
    if find_pull(talk, project, commit, *place) != pull:  # a newer commit can have come in the meantime
        return NO_PULL
    if old is None:
        ask(talk, "POST", f"/repos/{project}/issues/{pull}/comments", body, 201)
        return NEW
    ask(talk, "PATCH", f"/repos/{project}/issues/comments/{old}", body)
    return CHANGED


def handle(event, talk):
    """Does everything for one run of the first workflow, and gives back one of OUTCOMES. The event is what GitHub tells about that run."""
    try:
        return write_comment(event, talk)
    except Stop as stop:
        return str(stop)
    except (LookupError, TypeError, ValueError, AttributeError, OSError):  # an answer without the fields that we know, or no answer
        return BAD_ANSWER
