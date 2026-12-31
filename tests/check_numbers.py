"""Checks every number on our pages: README.md and everything in website/ that a reader can see.

    python3 tests/check_numbers.py

It does not only look if the right numbers are there. It goes the other way: it finds every number on the pages, also words such
as "three" or "half" and times such as "a few seconds". Each one must be

1. calculated again from a saved file, and equal (CLAIMS and the blocks below), or
2. in the list NOT_A_RESULT, with the reason.

A number that is in neither of them is a mistake, so a new sentence with a new number cannot slip in. The sample report is made
again from its saved results, and must be the same file.

It cannot see a number in a picture, a number that a script calculates, or words such as "most", "every" and "nobody".

The saved files are in tests/saved/. timer*.log and timer*.json come from real runs of bugcheck with friend/example.
recorded.json was read by a script from the logs of our other real runs. They name other projects, so they are not public.
Nothing here starts a simulator.
"""

import contextlib
import copy
import difflib
import functools
import html
import io
import json
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SAVED = ROOT / "tests" / "saved"
sys.path.insert(0, str(ROOT / "src"))

from bugcheck import report_page  # noqa: E402

UNITS = ("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen "
         "eighteen nineteen twenty").split()
MORE = ("thirty forty fifty sixty seventy eighty ninety hundreds? thousands? millions? billions? dozens? half halves thirds? "
        "quarters? first second fourth fifth sixth seventh eighth ninth tenth eleventh twelfth \\w+teenth \\w+tieth once twice both "
        "\\w+fold double triple single pair couple none percent").split()
TIME = "(?:minute|hour|day|week|month|year)"  # "second" is a number word too, so it is in MORE
NUMBER = re.compile(rf"\d+(?:[.,]\d+)*%?|[^\W\d_]*[½¼¾⅓⅔⅛²³¹⁰⁴-⁹①-⑳]|\b(?:{'|'.join(UNITS + MORE)})\b|\ba few (?:second|{TIME})s\b|\ban? {TIME}\b"
                    # Times without a number in front ("it takes hours", "a whole minute"), and changes ("doubles the time")
                    rf"|(?<![\d}}] )\b(?:second|{TIME})s\b|\ban? (?:whole|full|entire) (?:second|{TIME})\b"
                    r"|\b(?:tens|doubl(?:es|ed|ing)|halv(?:es|ed|ing)|tripl(?:es|ed|ing))\b", re.I)
CONTENT = re.compile(r"content:\s*([\"'])(.*?)\1")  # a text that a style sheet writes on the page
SAMPLE = "website/sample-report.html"
INDEX, BOARD, README = "website/index.html", "website/board.html", "README.md"


# What a reader can see

def keep(raw, spans):
    """The same text, but with spaces in place of everything outside the spans. So each place keeps its line."""
    out = list(re.sub(r"[^\n]", " ", raw))
    for start, end in spans:
        out[start:end] = raw[start:end]
    return "".join(out)


def strings(raw, at, end):
    """Each text in quotes in a script, without texts that only draw: colours, fonts and programs for the 3D card.

    In a text such as `${n} of 5`, the part in ${} is program again.
    """
    drawing = (r"#[0-9a-f]{3,8}|rgba?\([\d.,${}k]*\)|\d+ [^ ]*(?: [^a-z]+)*px (?:Archivo|\"JetBrains Mono\")[^.!?]*|2d"
               r"|\d+ \$\{[^{}]*\}px Archivo[^.!?]*|translate\(\$[^ ]*\)|(?:attribute|varying) vec2 .*")
    while at < end:
        if raw.startswith("//", at):
            at = raw.index("\n", at)
        elif raw[at] in "'\"`":
            quote, start, programs = raw[at], at + 1, []
            at = start
            while raw[at] != quote:
                if quote == "`" and raw.startswith("${", at):
                    first, deep = at, 1
                    at += 2
                    while deep:
                        deep += {"{": 1, "}": -1}.get(raw[at], 0)
                        at += 1
                    programs.append((first, at))
                else:
                    at += 2 if raw[at] == "\\" else 1
            if not re.fullmatch(drawing, raw[start:at], re.S):
                yield from zip([start, *(last for _, last in programs)], [*(first for first, _ in programs), at])
                for first, last in programs:
                    yield from strings(raw, first + 2, last - 1)
        at += 1


@functools.lru_cache(maxsize=100)
def numbers_in(name, raw):
    return tuple(NUMBER.finditer(visible(name, raw)))


def visible(name, raw):
    if name.endswith(".md"):
        return raw  # all of it, also links and commands
    if name.endswith(".js"):
        return keep(raw, strings(raw, 0, len(raw)))
    if name.endswith(".css"):
        return keep(raw, [found.span(2) for found in CONTENT.finditer(raw)])
    spans, at = [], 0
    for tag in re.finditer(r"(?si)<!--.*?-->|<(script|style)\b[^>]*>(.*?)</\1>|<[a-z/!][^>]*>", raw):
        spans.append((at, tag.start()))
        at = tag.end()
        if (tag[1] or "").lower() == "script":
            spans += strings(raw, *tag.span(2))
        elif tag[1]:
            spans += [found.span(2) for found in CONTENT.finditer(raw, *tag.span(2))]
        elif not tag[0].startswith("<!--"):
            names = "aria-[a-z]+|title|alt|placeholder|label|value" + "|content" * ("viewport" not in tag[0])
            spans += [(tag.start() + found.start(1), tag.start() + found.end(1))
                      for found in re.finditer(rf"""(?i)\s(?:{names})\s*=\s*("[^"]*"|'[^']*'|[^\s"'>]+)""", tag[0])]
    return keep(raw, spans + [(at, len(raw))])


def read_pages():
    website = ROOT / "website"
    names = [README, *(str(path.relative_to(ROOT)) for path in sorted(website.rglob("*"))
                       if path.suffix in (".html", ".js", ".css") and path.parent != website / "three")]
    return {name: (ROOT / name).read_text(encoding="utf-8") for name in names}


# What the saved files say

class Broken(Exception):
    """A saved file does not say what it should."""


def word(number):
    return UNITS[number] if number < len(UNITS) else str(number)


def one(found, what):
    found = list(found)
    if len(found) != 1:
        raise Broken(f"{what}: there must be exactly one, not {len(found)}")
    return found[0]


def find(pattern, file):
    return one(re.findall(pattern, (ROOT / file).read_text(encoding="utf-8"), re.M), f"{file}, {pattern}")


class Run:
    """One saved run of bugcheck with the timer. The table in the log and the saved results must be the same."""

    def __init__(self, name):
        lines = (SAVED / f"{name}.log").read_text(encoding="utf-8").split("\n")
        start = one((i for i, line in enumerate(lines) if line.startswith("  output ")), f"{name}.log, the table")
        self.table = lines[start:lines.index("", start)]
        self.data = json.loads((SAVED / f"{name}.json").read_text(encoding="utf-8"))
        design = one(self.data["designs"], f"{name}.json, designs")
        self.command, self.outputs = design["test"], design["outputs"]
        # The command of this run, and everything that bugcheck printed. After that come two lines of the script that made the log
        log = "\n".join(lines)
        saved = one(re.findall(r"^Saved the results in (\S+)$", log, re.M), f"{name}.log, the saved file")
        self.terminal = (f'$ ./bugcheck --project example --file {design["file"]} --test "{design["test"]}" --json {saved}\n'
                         + log[:log.index("\nexit code ")])
        rows = [[each["name"], each["result"], *(each["breaks"][name] for name in report_page.BREAKS)] for each in self.outputs]
        if [re.split(r"\s{2,}", line.strip()) for line in self.table] != [["output", "result", *report_page.BREAKS], *rows]:
            raise Broken(f"tests/saved/{name}.json and {name}.log are not the same results")

    def names(self, result):
        return [output["name"] for output in self.outputs if output["result"] == result]


def changes():
    """The lines that better_test.v changes in test.v (not the comment on top), and the new ones."""
    old, new = ((ROOT / "friend/example" / name).read_text(encoding="utf-8").split("\n")[1:] for name in ("test.v", "better_test.v"))
    parts, added = [], []
    for what, a, b, c, d in difflib.SequenceMatcher(None, old, new, autojunk=False).get_opcodes():
        if what != "equal":
            added += new[c:d]
            parts.append("\n".join([f"  {old[a - 1].strip()}"] * (what == "insert") + [f"- {line.strip()}" for line in old[a:b]]
                                   + [f"+ {line.strip()}" for line in new[c:d]]))
    return "\n\n".join(parts), added


def sample_report():
    """The sample report, made again. Its label, the simulator and the texts in timer-texts.json are ours."""
    data = copy.deepcopy(Run("timer").data)
    data["label"] = "Sample report"
    data["run"]["simulator"] = (SAVED / "timer-simulator.txt").read_text(encoding="utf-8").strip()
    with tempfile.TemporaryDirectory() as folder:
        source, target = Path(folder) / "sample.json", Path(folder) / "page.html"
        source.write_text(json.dumps(data), encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()):
            code = report_page.main([str(source), str(target), "--texts", str(SAVED / "timer-texts.json")])
        if code:
            raise Broken("bugcheck-report cannot make the sample report from tests/saved/timer.json")
        return target.read_text(encoding="utf-8")


def a_few_seconds(times):
    return "a few seconds" if 0 < max(times) < 10 else f"{max(times):.0f} seconds"


def less_than_a_minute(times):
    return "less than a minute" if 0 < max(times) < 60 else f"{max(times) / 60:.1f} minutes"


# 1. Numbers that are calculated again

class Facts:
    def __init__(self):
        timer, repaired = Run("timer"), Run("timer-repaired")
        saved = json.loads((SAVED / "recorded.json").read_text(encoding="utf-8"))
        board, install = saved["board"], saved["install"]
        version = ".".join(find(r'^version = "([\d.]+)"$', "pyproject.toml").split(".")[:2])
        python = find(r'^requires-python = ">=([\d.]+)"$', "pyproject.toml")
        jobs = int(find(r'^    parser\.add_argument\("--jobs", type=int, default=(\d+),', "src/bugcheck/cli.py"))
        breaks = report_page.BREAKS
        icarus, verilator = saved["tools"]["Icarus Verilog"].removesuffix(".0"), saved["tools"]["Verilator"]
        outputs = word(len(timer.outputs))
        not_checked, partly = one(timer.names("NOT CHECKED"), "timer.json, NOT CHECKED"), one(timer.names("PARTLY CHECKED"), "PARTLY CHECKED")
        checked, missed = one(timer.names("CHECKED"), "CHECKED"), str(len(timer.names("NOT CHECKED")) + len(timer.names("PARTLY CHECKED")))
        counts = [str(len(timer.names(result))) for result in ("NOT CHECKED", "PARTLY CHECKED", "CHECKED")]
        diff, added = changes()
        picture = (ROOT / "website/preview.png").read_bytes()  # a PNG file has its width and height near the beginning
        wide, high = (str(int.from_bytes(picture[at:at + 4], "big")) for at in (16, 20))
        self.diff, self.before, self.after = diff, "\n".join(timer.table), "\n".join(repaired.table)
        self.terminal = timer.terminal
        self.command = find(r'^(\./bugcheck --project example .*" *)$', "friend/README.md")
        self.own = find(r"^(~/bugcheck/friend/bugcheck .*\n~/bugcheck/friend/bugcheck-report .*)$", README)
        self.sample = sample_report()
        self.install = find(r"^(sudo apt update\nsudo apt install python3 iverilog)$", "friend/README.md")
        self.clone = find(r"^(sudo apt install git\ngit clone .*\ncd bugcheck/friend)$", "friend/README.md")
        licence = find(r"^ +Version ([\d.]+), January 2004$", "LICENSE")
        programs = len(self.install.split("install ")[1].split())
        letter = {"missed": "m", "caught": "c", "got stuck": "s", "no change": "n"}
        results = ["".join(letter[did[each]] for each in breaks) for test in ("own test", "better test") for did in board[test].values()]
        quiet = {name for did in board["own test"].values() for name in breaks if did[name] == "no change"}
        pins, self.results = len(board["own test"]), sum(map(len, results))

        def minutes(got):
            """The time in the example, from the other numbers in the same sentence."""
            seconds, count = (int(each) if each.isdigit() else -1 for each in (got[3], got[4]))
            first = seconds * count * len(breaks) / jobs / 60  # all breaks, some at a time
            again = seconds * count * len(breaks) / 60  # if the tests miss them all: each one once more, alone
            return [word(len(breaks)), word(jobs), "one", *got[3:5], f"{first:g}", f"{first + again:g}"]

        timer_log, from_logs, parts = "tests/saved/timer.json", "tests/saved/recorded.json", "report_page.py, BREAKS"
        # Page, sentence, the right words for the places {}, and where they come from. The sentence itself has no number in it.
        # Each space stands for any space, line end or tag. If the sentence itself has a tag or a
        # sign ", it is compared with the tags
        self.claims = [
            (README, "**This is an early version, {}.** The [website]", [version], "pyproject.toml"),
            # The text for everybody who cannot see the moving picture
            (README, "and prints a table: {} is NOT CHECKED, {} is CHECKED, {} is PARTLY CHECKED.", [not_checked, checked, partly], timer_log),
            (README, "the report page of that run: {} of {} outputs can be wrong, and the tests still pass.]", [missed, str(len(timer.outputs))],
             timer_log),
            (README, "It does this in {} ways: every bit {} ({} becomes {}, and {} becomes {}), always {}, and always {}. bugcheck calls the last {} \"{}\" and "
             "\"{}\". If the tests", [word(len(breaks)), breaks[0], "0", "1", "1", "0", breaks[1][-1], breaks[2][-1], word(len(breaks) - 1), *breaks[1:]], parts),
            (README, "You need Linux, Python {} or newer, git", [python], "pyproject.toml"),
            (README, "It needs Python {} or newer.", [python], "pyproject.toml"),
            (README, "It has {} outputs, and its test passes.", [outputs], timer_log),
            (README, "--file timer.v --test \"{}\" --json result.json", [timer.command], timer_log),
            (README, "It should say **{} NOT CHECKED, {} PARTLY CHECKED, {} CHECKED**: nobody", counts, timer_log),
            (README, "nobody looks at the output `{}`, and `{}` is only partly checked.", [not_checked, partly], timer_log),
            (README, "friend/README.md#step-{}-repair-the-test)", [find(r"^## Step (\d+): repair the test$", "friend/README.md")],
             "friend/README.md"),
            (README, "shows how {} new lines repair the test", [word(len(added))], "test.v and better_test.v"),
            (README, "## The {} answers", [word(len(report_page.RESULTS))], "report_page.py, RESULTS"),
            (README, "such as a network port. {} copies run at the same time.", [word(jobs).capitalize()], "cli.py, --jobs"),
            (README, "It has been tried only with Icarus Verilog {} and Verilator {}.\n", [icarus, verilator], from_logs),
            (README, "[Apache License {}](https://", [licence], "LICENSE"),

            (INDEX, "It has {} outputs, and its test passes. bugcheck found that nobody checks {} of them, and that another {} is only partly "
             "checked.", [outputs, word(int(counts[0])), word(int(counts[1]))], timer_log),
            (INDEX, "<h3>{} new lines repair the test</h3>", [word(len(added)).capitalize()], "test.v and better_test.v"),
            (INDEX, "We added {} check for {} and {} for {} . They look in every step",
             [part for name in (not_checked, partly) for part in (word(sum(f"if ({name} " in line for line in added)), name)],
             "test.v and better_test.v"),
            (INDEX, "the test noticed it. {} results are copied from real runs.", ["Both" if self.before != self.after else "The"], "the logs of the timer"),
            (INDEX, "It runs your tests about {} times for each output, {} at a time. If {} test run takes {} seconds, {} outputs need "
             "about {} minutes. If your tests miss a lot, it can be {} minutes or more.", minutes, "cli.py, --jobs, and the other numbers in this sentence"),
            (INDEX, "We tried it only on Linux, with Icarus Verilog {} and Verilator {}. With Verilator,", [icarus, verilator], from_logs),
            (INDEX, "<meta property=\"og:image:width\" content=\"{}\"> <meta property=\"og:image:height\" content=\"{}\">", [wide, high], "preview.png"),
            (INDEX, "<footer><p>This is an early version, {}. The program,", [version], "pyproject.toml"),
            (INDEX, "LICENSE\">Apache License {}</a>. The fonts", [licence], "LICENSE"),
            (INDEX, "LICENSE\">Apache License {}</a>.</p></details>", [licence], "LICENSE"),
            (INDEX, "<div class=\"state before\"> <p class=\"count\"><b>{} of {}</b> outputs checked</p>", [counts[2], str(len(timer.outputs))], timer_log),
            (INDEX, "<div class=\"state after\"> <p class=\"count\"><b>{} of {}</b> outputs checked</p>",
             [str(len(repaired.names("CHECKED"))), str(len(repaired.outputs))], "tests/saved/timer-repaired.json"),
            (INDEX, "breaks each output in {} ways: every bit {}, {}, and {}. Stuck at {} means: every bit is {}.</p>",
             [word(len(breaks)), *breaks, *breaks[2][-1] * 2], parts),
            (INDEX, "of {} answers.</p>", [word(len(report_page.RESULTS))], "report_page.py, RESULTS"),
            (INDEX, "We have tried Icarus Verilog {} and Verilator {}, and no other.", [icarus, verilator], from_logs),
            (INDEX, "Install {} programs", [word(programs)], "friend/README.md"),
            (INDEX, "\"The {} commands that install the programs\"", [word(len(self.install.split("\n")))], "friend/README.md"),
            (INDEX, "You need Linux, Python {} or newer, and", [python], "pyproject.toml"),
            (INDEX, "new, empty systems of Ubuntu {} and {}, but not on a real new computer. It took {}.</p>",
             [*install, less_than_a_minute([sum(each["seconds for each install line"]) for each in install.values()])], from_logs),
            (INDEX, "After {} you see", [a_few_seconds([each["seconds for the first check"] for each in install.values()])], from_logs),

            (BOARD, "This takes {} the", [a_few_seconds([each / 1000 for each in saved["first picture of the board, milliseconds"]])], from_logs),
            (BOARD, "Run all {} Pause", [str(pins * len(breaks))], from_logs),
            (BOARD, "<th>Flip</th><th>{}</th><th>{}</th></tr></thead>", [name.capitalize() for name in breaks[1:]], parts),
            (BOARD, "MODES=['{}','{}','{}'];", breaks, parts),
            # The results below stand in this order, so the names must too: in the table, and printed on the board
            (BOARD, "PINS=[['Letter','{}'],['Letter is here','{}'],['Busy','{}'],['Letter lost','{}'],['Bad letter','{}']]", [*board["own test"]],
             from_logs),
            (BOARD, "['{}', '{}', '{}', '{}', '{}'].forEach((s, i) => ink(", [*board["better test"]], from_logs),
            (BOARD, "const REC=[['{}','{}','{}','{}','{}'],['{}','{}','{}','{}','{}']];", results, from_logs),
            (BOARD, "const NAME={m:['missed','{}'],c:['caught','{}'],s:['stuck','{}'],n:['same','{}']};",
             ["Missed", "Caught", "Stuck", "No change"], from_logs),
            (BOARD, "This output stayed at {} the whole time anyway", [one(quiet, "breaks without a change").removeprefix("stuck at ")], from_logs),
            (BOARD, "${v.length} of {} bugs tried: ", [str(pins * len(breaks))], from_logs),
        ]
        # The board plays the runs with a word that stands on the board itself
        self.from_the_word = [("s.n + ' of {}'", str), ("The test counted {} letters and was happy.", word),
                              ("'All {} letters were sent.", word)]


# 2. Numbers that are not a result, and why
# A number in our own two addresses is no result
ADDRESSES = ["https://github.com/Chirag6722/bugcheck", "https://chirag6722.github.io/bugcheck/", "https://chirag6722.github.io/bugcheck/preview.png"]
HOW = "says how bugcheck works, and not what came out"
SPEECH = "a word of normal speech and not a count"
NAME_3D = "3D is a word, and not a count"
DRAWN = "printed on the drawn board, only a picture"
NOT_A_RESULT = [
    (README, "breaks one output in the copy", HOW),
    (README, "sudo apt install python3 git iverilog", "the name of the program is python3"),
    (README, "## Your first report", SPEECH),
    (README, "first activate the Python environment", SPEECH),
    (README, "`--file` is one design file, for example", HOW),
    (README, "start bugcheck once for each, with the same", HOW),
    (README, "such as `result2.json`.", "a file name that the reader types"),
    (README, "or make a new one each time", SPEECH),
    (INDEX, "The second line makes", SPEECH),
    (INDEX, "\"The two commands for your own design\"", SPEECH),
    (INDEX, "start bugcheck once for each, with the same", HOW),
    (README, "iverilog -g2012 -o sim mydesign.v", "an example that the reader changes"),
    (README, "`$fatal(1, \"what is wrong\")`", "a line of Verilog that the reader types"),
    (README, "after about twice the normal time.", HOW),
    (README, "also in a second run.", HOW),
    (README, "at least one only made the tests run without an end", HOW),
    (README, "add `--jobs 1`.", "an option that the reader types"),
    (README, "cocotb before version 2, started with `make`", "a fact about another program"),
    (README, "a test bench that has one.", SPEECH),
    (README, "The fonts and the 3D library of the website", NAME_3D),
    (README, "`website/three`", "the name of the library is three.js"),
    (INDEX, "<a href=\"three/LICENSE.txt\">three.js</a>.", "the name of the library is three.js"),
    (INDEX, "\"A 3D circuit board that shows what bugcheck found\"", NAME_3D),
    (INDEX, "<h3>Once more, alone</h3>", HOW),
    (INDEX, "If the second run says something else", HOW),
    (INDEX, "Each output gets one of", HOW),
    (INDEX, "at least one <code>did not end</code>", HOW),
    (INDEX, "changed something, also in a second run.", HOW),
    (INDEX, "<p>One run checks one module in one file.", HOW),
    (INDEX, "<h3>A whole chip at once</h3>", SPEECH),
    (INDEX, "or one that comes only now and then", SPEECH),
    (INDEX, "\"What bugcheck printed for the first test\"", "the name of the first table"),
    (BOARD, "\"3D circuit board. Letters go from", NAME_3D),
    (BOARD, "the first time.</p>", SPEECH),
    (BOARD, "one planted bug at a time.", HOW),
    (BOARD, "compares every letter with the one that was sent.", SPEECH),
    (BOARD, "The test has none of them.", "the test got stuck, so no letter came. The result itself is checked above"),
    (BOARD, "padStart(2,'0')", "fills a letter's number up to two signs"),
    (BOARD, "c.fillText('0', .65", DRAWN), (BOARD, "'472'", DRAWN), (BOARD, "c.fillText('100', 3.6", DRAWN), (BOARD, "'16V'", DRAWN),
    (BOARD, "'16.000'", DRAWN), (BOARD, "'4R7'", DRAWN), (BOARD, "'U1'", DRAWN), (BOARD, "'U2'", DRAWN), (BOARD, "'U3'", DRAWN),
    (BOARD, "'U4'", DRAWN), (BOARD, "'U5'", DRAWN), (BOARD, "'Y1'", DRAWN), (BOARD, "'C31'", DRAWN), (BOARD, "'C32'", DRAWN),
    (BOARD, "'J1 USB'", DRAWN), (BOARD, "'J2 GPIO'", DRAWN), (BOARD, "'SW1 RESET'", DRAWN), (BOARD, "'SW2 RUN'", DRAWN),
    (BOARD, "'DS1 WHAT THE TEST SEES'", DRAWN), (BOARD, "'demo board, rev 0.1'", DRAWN),
    ("website/fonts/board.css", "3D does not work in this browser.", NAME_3D),
]


# The comparison

def pattern(sentence):
    """The sentence as a search pattern. Each {} finds whatever stands there."""
    parts = [r"\s+".join(map(re.escape, re.split(r"\s+", part))) for part in sentence.split("{}")]
    return re.compile(r"([^\n]{1,120}?)".join(parts))


def without_tags(raw):
    """The same length, with spaces in place of tags, but with everything else, also scripts."""
    return re.sub(r"<[a-zA-Z/][^<>]*>", lambda tag: re.sub(r"[^\n]", " ", tag[0]), raw)


class Check:
    def __init__(self, pages, facts=None):
        self.pages, self.problems, self.proven, self.listed = pages, [], {name: set() for name in pages}, {name: set() for name in pages}
        self.numbers = {name: numbers_in(name, raw) for name, raw in pages.items()}
        self.facts = facts or Facts()

    def wrong(self, page, at, words):
        self.problems.append(f"{page}:{self.pages[page].count(chr(10), 0, at) + 1}: {words}")

    def places(self, page, sentence):
        """Where the sentence is. It must be there exactly one time, or nobody knows which one is meant."""
        raw = self.pages[page]
        found = list(pattern(sentence).finditer(raw if re.search("[<\"]", sentence) or page == README else without_tags(raw)))
        if len(found) != 1:
            self.problems.append(f"{page}: this sentence is there {len(found)} times and not one time: {sentence}")
        return found[0] if len(found) == 1 else None

    def cover(self, group, page, start, end):
        group[page].update(number.start() for number in self.numbers[page] if start <= number.start() and number.end() <= end)

    def claim(self, page, sentence, wanted, source):
        if NUMBER.search(without_tags(sentence)):
            raise Broken(f"this sentence has a number that is not calculated: {sentence}")
        if place := self.places(page, sentence):
            got = place.groups()
            for number, (says, right) in enumerate(zip(got, wanted(got) if callable(wanted) else wanted, strict=True), 1):
                if says == right:
                    self.cover(self.proven, page, *place.span(number))
                else:
                    self.wrong(page, place.start(number), f'"{says}" is wrong. {source} gives "{right}"')
                    self.cover(self.proven, page, *place.span(number))  # one message is enough

    def block(self, page, what, right, source):
        """A part of a page that must be copied letter for letter."""
        found = re.search(what, self.pages[page], re.S)
        if not found:
            self.problems.append(f"{page}: this part is not there any more: {what}")
            return
        says = html.unescape(re.sub(r"<[^>]*>", "", found[1])).split("\n")
        for number, (a, b) in enumerate(zip(says + [""] * len(right.split("\n")), right.split("\n") + [""] * len(says))):
            if a != b:
                line = self.pages[page].count("\n", 0, found.start(1)) + 1 + min(number, len(says) - 1)
                self.problems.append(f'{page}:{line}: "{a.strip()}" is wrong. {source} gives "{b.strip()}"')
                break
        self.cover(self.proven, page, *found.span(1))

    def sample(self):
        says, right = self.pages[SAMPLE].split("\n"), self.facts.sample.split("\n")
        if says != right:
            line = next(i for i, (a, b) in enumerate(zip(says + [None], right + [None])) if a != b)
            a, b = (lines[line] if line < len(lines) else "" for lines in (says, right))
            at = next((i for i, (x, y) in enumerate(zip(a, b)) if x != y), 0)
            start = max(0, at - 30)
            self.problems.append(f'{SAMPLE}:{line + 1}: "{a[start:at + 30]}" is wrong. tests/saved/timer.json gives "{b[start:at + 30]}"')
        self.cover(self.proven, SAMPLE, 0, len(self.pages[SAMPLE]))

    def run(self):
        facts = self.facts
        for each in facts.claims:
            self.claim(*each)
        played = one(re.findall(r"with the word ([A-Z]+)\.", self.pages[BOARD]), "the word on the board")
        self.claim(BOARD, "$=i=>document.getElementById(i), WORD='{}',", [played], "the text on the board")
        for sentence, form in facts.from_the_word:
            self.claim(BOARD, sentence, [form(len(played))], "the length of the word on the board")
        steps = re.search(r'(?s)<ol class="steps">(.*?)</ol>', self.pages[INDEX])
        self.claim(INDEX, "<h2>Start in {} steps</h2>", [word(steps[1].count("<li>") if steps else 0)], "the list below it")
        self.block(INDEX, r'<code id="terminal">(.*?)</code>', facts.terminal, "tests/saved/timer.log")
        self.block(INDEX, r'<code id="diff">(.*?)</code>', facts.diff, "friend/example")
        self.block(INDEX, r'<code id="before">(.*?)</code>', facts.before, "tests/saved/timer.log")
        self.block(INDEX, r'<code id="after">(.*?)</code>', facts.after, "tests/saved/timer-repaired.log")
        self.block(INDEX, r'<code id="command">(.*?)</code>', facts.command, "friend/README.md")
        self.block(INDEX, r'<code id="own">(.*?)</code>', facts.own, "README.md")
        self.block(INDEX, r"<code>(sudo apt .*?)</code>", facts.install, "friend/README.md")
        self.block(INDEX, r"<code>(sudo apt install git\b.*?)</code>", facts.clone, "friend/README.md")
        self.sample()
        for page in self.pages:
            for address in ADDRESSES:
                for found in re.finditer(re.escape(address) + r"(?![\w-])", self.pages[page]):
                    self.cover(self.listed, page, *found.span())
        for page, sentence, why in NOT_A_RESULT:
            if place := self.places(page, sentence):
                self.cover(self.listed, page, *place.span())
        for page, raw in self.pages.items():
            if page != SAMPLE and (hidden := re.search(r"&#x?\w+;", raw)):
                self.wrong(page, hidden.start(), f'please write "{hidden[0]}" as a normal sign. A number could hide in it')
            for number in self.numbers[page]:
                if number.start() not in self.proven[page] | self.listed[page]:
                    line = raw[raw.rfind("\n", 0, number.start()) + 1:].split("\n")[0]
                    at = number.start() - raw.rfind("\n", 0, number.start()) - 1
                    self.wrong(page, number.start(), f'nothing proves the number "{number[0]}" in "{line[max(0, at - 40):at + 40].strip()}"')
        return self.problems


def main():
    pages = read_pages()
    try:
        check = Check(pages)
        problems = check.run()
    except (Broken, OSError, KeyError, ValueError) as error:
        problems = [f"a saved file is missing or wrong: {error}"]
    if problems:
        print("\n".join(problems))
        print(f"NOT OK: {len(problems)} problem{'s' * (len(problems) != 1)}")
        return 1
    for name in pages:
        print(f"{name}: {len(check.numbers[name])} numbers, {len(check.proven[name])} calculated again, "
              f"{len(check.listed[name] - check.proven[name])} not a result")
    print(f"ok: {sum(map(len, check.numbers.values()))} numbers, and the {check.facts.results} results of the board")
    return 0


if __name__ == "__main__":
    sys.exit(main())
