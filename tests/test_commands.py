"""The run with a printed command. It goes away together with commands.yml, after its one run."""

import re

from test_github import ROOT, check, project  # noqa: F401
from test_workflows import part, used

COMMANDS = (ROOT / ".github" / "workflows" / "commands.yml").read_text()


def test_the_run_with_a_printed_command(project):  # noqa: F811
    """The line gets into the log, but only while GitHub's commands are off. The control in the last step has the same form."""
    assert part(COMMANDS, "permissions") == ["", "contents: read"] and part(COMMANDS, "on") == ["workflow_dispatch"]
    command, = re.findall(r"^          test: (.*)$", COMMANDS, re.M)
    code, page, log = check(project, test=command)
    word = re.match(r"::stop-commands::(\w{32})\n", log)[1]
    line = "\n    ::error::this must not become a mark\n"
    assert code == 0 and page.startswith("## bugcheck: no answer\n") and log.count(line) == 1
    assert log.index(line) < log.index(f"\n::{word}::\n") and "::" not in log.split(f"\n::{word}::\n")[1]
    control, = re.findall(r'^      - run: echo "(.*)"$', COMMANDS, re.M)
    assert re.match(r" *::", control)[0] == re.match(r" *::", line.strip("\n"))[0]


def test_everything_in_it_has_a_full_commit():
    assert len(used(COMMANDS)) == 2 and all(re.fullmatch("[0-9a-f]{40}", commit) for _, commit in used(COMMANDS))
