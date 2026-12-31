"""The form "bugcheck said something wrong or unclear", for an issue on GitHub. Only GitHub can say if it accepts the file.

The rules in mistakes() are from GitHub's own help, read on 31 December 2026 and not tried on GitHub: the pages "Syntax for issue forms",
"Syntax for GitHub's form schema", "Common validation errors when creating issue forms" and "Configuring issue templates for your
repository". In one place this test is narrower than the help: under "validations" GitHub also knows min_length, and our form does not use it.
The tests have no package that reads YAML. So the form uses only a small part of YAML, and read() stops at everything else.
"""

import json
import re

import pytest

from check_numbers import ADDRESSES
from test_github import ROOT

FOLDER = ROOT / ".github" / "ISSUE_TEMPLATE"
FORM = FOLDER / "wrong-or-unclear.yml"
TOP = {"name", "description", "body", "assignees", "labels", "title", "type", "projects"}  # all that GitHub allows at the beginning of a line
ATTRIBUTES = {"markdown": {"value"}, "textarea": {"label", "description", "placeholder", "value", "render"},
              "input": {"label", "description", "placeholder", "value"}}  # the three kinds of field that this form may use
BOOLEANS = "y yes n no true false on off null".split()  # YAML reads these words as something else than a text


class NotRead(Exception):
    """The file is not in the small part of YAML that read() knows."""


def need(right, line):
    if not right:
        raise NotRead(line)


def read(text):
    """The form as Python values. A map has a line "key: value" for each key, a list has a line "- key: value" for each of its maps,
    two spaces more go one step deeper, and "key: |" begins a text of whole lines. A value is true, false, a text in double quotes
    without a backslash, or a plain text that begins with a letter and that YAML cannot read as anything else. A text with a ' must stand
    in double quotes: GitHub's page about mistakes wants that."""
    need(text.endswith("\n") and not re.search(r"[\t\r]| $|^$|^ *#|^---", text[:-1], re.M), "tabs, spaces at an end, empty lines or comments")
    lines, at = text.splitlines(), 0

    def deep(line):
        return len(line) - len(line.lstrip(" "))

    def value(words):
        if words in ("true", "false"):
            return words == "true"
        if words.startswith('"'):
            need(re.fullmatch(r'"[^"\\]*"', words), words)
            return json.loads(words)
        need(words[:1].isalpha() and ": " not in words and " #" not in words and "'" not in words and not words.endswith(":"), words)
        need(words.lower() not in BOOLEANS, words)
        return words

    def a_map(indent, first=None):
        nonlocal at
        found = {}
        while first is not None or at < len(lines) and deep(lines[at]) == indent and not lines[at][indent:].startswith("- "):
            line, first = (lines[at][indent:] if first is None else first), None
            at += 1
            key, colon, rest = line.partition(":")
            need(colon and re.fullmatch(r"[a-z_]+", key) and key not in found and key not in BOOLEANS, line)
            if rest == " |":
                whole = []
                while at < len(lines) and deep(lines[at]) >= indent + 2:
                    whole.append(lines[at][indent + 2:])
                    at += 1
                need(whole, line)
                found[key] = "\n".join(whole) + "\n"
            elif rest:
                need(rest.startswith(" ") and not rest.startswith("  "), line)
                found[key] = value(rest[1:])
            else:
                need(at < len(lines) and deep(lines[at]) == indent + 2, line)
                found[key] = a_list(indent + 2) if lines[at][indent + 2:].startswith("- ") else a_map(indent + 2)
        return found

    def a_list(indent):
        maps = []
        while at < len(lines) and deep(lines[at]) == indent and lines[at][indent:].startswith("- "):
            maps.append(a_map(indent + 2, first=lines[at][indent + 2:]))
        return maps

    form = a_map(0)
    need(at == len(lines), f"line {at + 1} is not at a place where a line can be")
    return form


def a_text(value):
    return isinstance(value, str) and bool(value.strip())


def mistakes(form):
    """What GitHub's help calls a mistake in a form, as far as this form can make it: it has no dropdown, checkboxes or upload. And one rule of
    our own: under "validations" stands only which field is required."""
    found = [f"required top level key {key} is missing" for key in ("name", "description", "body") if key not in form]
    found += [f"{key} is not a permitted key" for key in form if key not in TOP]
    found += [f"{key} must be a text" for key in ("name", "description", "title") if key in form and not a_text(form[key])]
    if a_text(form.get("name")) and len(form["name"]) <= 3:
        found.append("the name must be more than 3 characters")
    body = form.get("body", [])
    if not isinstance(body, list) or not body:
        return [*found, "body cannot be empty"]
    if all(block.get("type") == "markdown" for block in body):
        found.append("body must contain at least one non-markdown field")
    for number, block in enumerate(body):
        where, kind = f"body[{number}]", block.get("type")
        if kind not in ATTRIBUTES:
            found.append(f"{where}: required key type is missing" if kind is None else f"{where}: {kind} is not a valid input type in this form")
            continue
        allowed = {"type", "attributes"} if kind == "markdown" else {"type", "id", "attributes", "validations"}
        found += [f"{where}: {key} is not a permitted key" for key in block if key not in allowed]
        attributes = block["attributes"] if isinstance(block.get("attributes"), dict) else {}
        found += [f"{where}: {key} is not a permitted attribute" for key in attributes if key not in ATTRIBUTES[kind]]
        must = "value" if kind == "markdown" else "label"
        found += [f"{where}: {key} must be a text" for key in sorted(ATTRIBUTES[kind])
                  if not a_text(attributes.get(key, None if key == must else "-"))]
        if "id" in block and not (isinstance(block["id"], str) and re.fullmatch(r"[A-Za-z0-9_-]+", block["id"])):
            found.append(f"{where}: id can only contain numbers, letters, -, _")
        validations = block.get("validations", {})
        if not isinstance(validations, dict) or any(key != "required" or not isinstance(value, bool) for key, value in validations.items()):
            found.append(f"{where}: validations may only say if the field is required, with true or false")
        if kind != "markdown" and re.search("password", str(attributes.get("label")), re.I):
            found.append(f"{where}: label contains forbidden word")
    fields = [block for block in body if block.get("type") in ("textarea", "input")]
    ids = [block["id"] for block in fields if "id" in block]
    labels = [re.sub(r"[^a-z0-9]+", "-", str(block.get("attributes", {}).get("label")).lower()).strip("-") for block in fields]
    if len(set(map(str, ids))) != len(ids):
        found.append("body must have unique ids")
    if len(set(labels)) != len(labels):
        found.append("body must have unique labels")
    return found


@pytest.fixture(scope="module")
def text():
    return FORM.read_text(encoding="utf-8")


def test_the_form_is_the_only_file_in_its_folder():
    """GitHub's help asks for no second file. Without config.yml everybody can still write an issue without the form."""
    assert [path.name for path in FOLDER.iterdir()] == [FORM.name]


def test_no_mistake_that_we_can_see(text):
    assert mistakes(read(text)) == []


def test_the_form_asks_for_what_we_need(text):
    form = read(text)
    assert form["name"] == "bugcheck said something wrong or unclear" and set(form) == {"name", "description", "body"}
    asked = [(block["type"], block.get("id"), block.get("validations", {}).get("required", False)) for block in form["body"]]
    assert asked == [("markdown", None, False), ("textarea", "command", True), ("textarea", "said", True), ("textarea", "unclear", True),
                     ("input", "version", False), ("input", "simulator", False), ("input", "system", False)]
    labels = [block["attributes"]["label"] for block in form["body"][1:]]
    assert labels == ["The command that you ran", "What bugcheck said", "What is wrong or unclear about it", "Version of bugcheck", "Simulator",
                      "System"]
    # GitHub makes a block of code from these two, so that nothing in the pasted lines is read as Markdown
    assert [block["attributes"].get("render") for block in form["body"][1:]] == ["shell", "shell", None, None, None, None]
    assert "Everybody can read what you write here. Please paste no code that you may not share." in form["body"][0]["attributes"]["value"]


@pytest.mark.parametrize("old, new, said", [
    ("name: bugcheck said", "nam: bugcheck said", "required top level key name is missing"),
    ("name: bugcheck said something wrong or unclear\n", "name: bug\n", "the name must be more than 3 characters"),
    ("name: bugcheck said something wrong or unclear\n", 'name: " "\n', "name must be a text"),
    ("\nbody:\n", "\nabout: something\nbody:\n", "about is not a permitted key"),
    ("\nbody:\n", "\nbody:\n  - type: markdown\n    attributes:\n      label: A text\n", "body[0]: label is not a permitted attribute"),
    ("\nbody:\n", "\nbody:\n  - type: dropdown\n    attributes:\n      label: A text\n", "body[0]: dropdown is not a valid input type"),
    ("\nbody:\n", "\nbody:\n  - attributes:\n      label: A text\n", "body[0]: required key type is missing"),
    ("\nbody:\n", "\nbody:\n  - type: markdown\n    id: first\n    attributes:\n      value: A text\n", "body[0]: id is not a permitted key"),
    ("\nbody:\n", "\nbody:\n  - type: input\n    attributes:\n      label: SYSTEM!\n", "body must have unique labels"),
    ("\nbody:\n", "\nbody:\n  - type: input\n    id: other\n    attributes:\n      label: Your password\n", "label contains forbidden word"),
    ("\nbody:\n", "\nbody:\n  - type: input\n    id: other\n    attributes:\n      description: A text\n", "body[0]: label must be a text"),
    ("\nbody:\n", "\nbody:\n  - type: input\n    id: other\n    validations:\n      required: true\n", "body[0]: label must be a text"),
    ("    id: said\n", "    id: command\n", "body must have unique ids"),
    ("    id: said\n", '    id: "what it said"\n', "body[2]: id can only contain numbers, letters, -, _"),
    ("    id: said\n", "    id: said\n    kind: text\n", "body[2]: kind is not a permitted key"),
    ("      label: Simulator\n", "      label: Simulator\n      options: none\n", "body[5]: options is not a permitted attribute"),
    ("      label: Simulator\n", '      label: " "\n', "body[5]: label must be a text"),
    ("      label: Simulator\n", "      label: true\n", "body[5]: label must be a text"),
    ("      label: Simulator\n", "      label: Simulator\n    validations:\n      required: sometimes\n", "body[5]: validations may only say"),
    ("      label: Simulator\n", "      label: Simulator\n    validations:\n      min: true\n", "body[5]: validations may only say"),
    ("      label: Simulator\n", "      label: yes\n", "cannot be read"),
    ("      label: Simulator\n", "      label: Simulator: which\n", "cannot be read"),
    ("      label: Simulator\n", "      label: Simulator #1\n", "cannot be read"),
    ("      label: Simulator\n", "      label: 12\n", "cannot be read"),
    ("      label: Simulator\n", "      label: Simulator\n      label: Simulator\n", "cannot be read"),
    ("      label: Simulator\n", "       label: Simulator\n", "cannot be read"),
    ("      label: Simulator\n", "\tlabel: Simulator\n", "cannot be read"),
    ("      label: Simulator\n", "      label: Simulator \n", "cannot be read"),
    ("      label: Simulator\n", "      label: Simulator\n\n", "cannot be read"),
    ("      label: Simulator\n", "      label: Simulator\n# which one\n", "cannot be read"),
    ("      label: Simulator\n", '      label: "Simu\\lator"\n', "cannot be read"),
    ("      label: Simulator\n", "      label:Simulator\n", "cannot be read"),
    ("      label: Simulator\n", "      label: The simulator's name\n", "cannot be read"),
    ("\nbody:\n", "\n---\nbody:\n", "cannot be read"),
])
def test_a_broken_form_is_seen(text, old, new, said):
    """One change each, most of them named in GitHub's help. Without these cases nobody would know if mistakes() looks at anything."""
    assert text.count(old) == 1
    try:
        found = mistakes(read(text.replace(old, new)))
    except NotRead as stopped:
        found = [f"cannot be read: {stopped}"]
    assert [each for each in found if each.startswith(said) or said in each], found


def test_a_form_with_only_a_text_is_seen(text):
    form = read(text)
    assert "body must contain at least one non-markdown field" in mistakes({**form, "body": form["body"][:1]})
    assert mistakes({**form, "body": []}) == ["body cannot be empty"]


def test_the_readme_leads_to_the_form():
    """The link names the file of the form. GitHub's help: a wrong name behind "template=" gives its page "404 Not Found"."""
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    link, = re.findall(r"\]\((https://\S+?/issues\S*?)\)", readme)
    assert link == f"{ADDRESSES[0]}/issues/new?template={FORM.name}" and FORM.is_file()
    assert f"**Did bugcheck say something wrong or unclear?** Please [tell us with this form]({link})." in readme
