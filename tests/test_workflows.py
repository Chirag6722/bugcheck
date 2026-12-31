"""What our two workflow files may do, and if their names fit together. Only GitHub can say if it accepts them.

File A runs the code of a pull request, so it may only read. File B may write, so it never gets that code.
"""

import re

import pytest

from bugcheck import github
from test_github import ROOT
from test_saved_for_comment import lines

A, B = ((ROOT / ".github" / "workflows" / f"{name}.yml").read_text() for name in ("bugcheck", "bugcheck-comment"))


def part(text, name):
    """The lines that belong to a word at the beginning of a line."""
    all_lines = lines(text)
    start = [number for number, line in enumerate(all_lines) if line.startswith(f"{name}:")]
    assert len(start) == 1, f"{name} must be there once"
    inside = []
    for line in all_lines[start[0] + 1:]:
        if not line.startswith(" "):
            break
        inside.append(line.strip())
    return [all_lines[start[0]].removeprefix(f"{name}:").strip(), *inside]


def used(text):
    return re.findall(r"uses: (\S+)@(\S+)", text)


def steps(text):
    """Each step that is not written here, as it stands in the file, with a word in the place of its commit."""
    return [f"uses: {name}@COMMIT" for name, _ in used(text)]


def test_file_a_may_only_read():
    assert part(A, "permissions") == ["", "contents: read"] and A.count("permissions:") == 1
    assert part(A, "on")[:3] == ["", "workflow_dispatch:", "pull_request:"] and len(part(A, "on")) == 4
    text = "\n".join(lines(A))
    assert not any(word in text for word in ("pull_request_target", "workflow_run", "secrets", "token", "write", "continue-on-error"))
    assert steps(A) == ["uses: actions/checkout@COMMIT", "uses: Chirag6722/bugcheck@COMMIT"] and "persist-credentials: false" in A
    # A name from a pull request must not become a part of a command. Only these two stand here, and both are numbers
    assert set(re.findall(r"\$\{\{ (.*?) \}\}", text)) == {"github.event.pull_request.number || github.run_id"}
    given = dict(re.findall(r"^          (\w+): (.*)$", re.split(r"uses: \S+/bugcheck@.*\n", text)[1], re.M))
    assert given.keys() == {"file", "test", "minutes", "comment"} and given["comment"] == "true" and (ROOT / given["file"]).is_file()
    assert int(re.search(r"timeout-minutes: (\d+)", text)[1]) > int(given["minutes"]) + github.SPARE_SECONDS / 60
    assert used(A)[0] == used((ROOT / ".github/workflows/pages.yml").read_text())[0]  # one commit of the checkout for all


def test_file_b_never_gets_the_code_of_the_pull_request():
    text = "\n".join(lines(B))
    assert part(B, "permissions") == ["", "actions: read", "pull-requests: write"] and text.count("permissions:") == 1
    assert part(B, "on") == ["", "workflow_run:", "workflows: [bugcheck]", "types: [completed]"]
    # The one step of B is the folder "comment" of the project that A uses, and the test above says which project that is
    assert [name for name, _ in used(B)] == [used(A)[1][0] + "/comment"] and text.count("- ") == 1
    assert not any(word in text for word in ("checkout", "run: ", "secrets", "download", "contents", "with:", "env:", "container", "services"))
    assert "\n    if: github.event.workflow_run.event == 'pull_request'\n" in text and "\n    timeout-minutes: 5\n" in text
    # The name of the branch is chosen by a stranger. It stands only in the name of the group, where nothing is started
    assert [line.split(":")[0].strip() for line in lines(B) if "${{" in line] == ["group"]
    # Without the queue, a run that writes nothing could take the place of one that waits
    assert part(B, "concurrency")[2:] == ["queue: max"] and "cancel" not in text


def test_the_names_fit_together():
    name, = part(A, "name")
    assert f"workflows: [{name}]" in B


@pytest.mark.parametrize("text", [A, B])
def test_everything_has_a_full_commit(text):
    assert used(text) and all(re.fullmatch("[0-9a-f]{40}", commit) for _, commit in used(text)) and "\t" not in text


def test_both_files_use_the_same_bugcheck():
    """An older one for the comment does not know the new words of the other one."""
    (_, one), (_, other) = used(A)[1], used(B)[0]
    assert one == other
