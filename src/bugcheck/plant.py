"""Plants one small bug at a time in a Verilog module, runs the project's own tests, and says what it saw.

It never says that the tests have a gap. It says "with this bug, this output was different, and this test command still
passed". Only a person can say if that matters. If a rule is in doubt, the answer is "can't tell".

The rules 1 to 10. The first one that fits decides. "Changed" means: before the last moment, an output was not the same as in
the good design.

 1. The tests failed, and no simulation started: "does not build". If the real time ran out first, it is "can't tell".
 2. The tests passed, but other simulations ran than with the good design, or it is not certain which ones belong together:
    "can't tell".
 3. A signal ended a simulation, or bugcheck did not see how it ended, or the real time ran out: "can't tell".
 4. The tests failed, and an output had changed: "caught". A failure after our own time limit must come again without this limit,
    see first_look(). If bugcheck had to stop a simulation at this limit, the bug "got stuck". That is not "caught", because no
    failed test was seen.
 5. The same, but no output had changed, or it is not certain which simulations belong together: "can't tell".
 6. The tests passed, but there is a sign of a hidden failure, see hidden_failure(): "can't tell".
 7. The tests passed, and at least one bit was 0 in one run and 1 in the other: "changed, but not noticed". More runs must show
    the same, also without our recording lines.
 8. The same, but one of these runs does not fit: "can't tell".
 9. The tests passed, and only unknown bits changed, or the record is not complete: "can't tell".
10. The tests passed, and every recorded output stayed the same, also at the end: "never showed".

It works only with Icarus Verilog, because it needs the simulated time.

    python -m bugcheck.plant --project DIR --file rtl/fifo.v --test "make test"
"""

import json
import math
import re
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from bugcheck import record, verilog
from bugcheck.cli import (ERROR_WORDS, WRONG_SETUP, NoAnswer, Parser, good_runs, know_files, last_lines, more_outputs,
                          must_use_file, new_in_files, say)
from bugcheck.crash import own_exit_code
from bugcheck.places import KINDS, before_and_after, find_places, plant, why_none
from bugcheck.runner import remove, stop_late

CHANGED, CAUGHT, STUCK, NEVER, NO_BUILD, UNCLEAR = GROUPS = (
    "Changed, but not noticed", "Caught", "Got stuck", "Never showed", "Does not build", "Can't tell")
PASSED_WORDS = "pass|success|complete"
ANSWERED = 0  # the exit code whenever there is a report. It is not our job to say if a bug that nobody noticed matters


# What the tests printed

def shortened(line):
    """For lines that say "passed": without numbers of seconds. pytest adds a time in brackets after 60 seconds, such as
    "in 75.30s (0:01:15)", and fills its line with "=", so a row of them is one sign."""
    return re.sub("=+", "=", re.sub(r"\d+\.\d+(\s?(?:s|sec|seconds)\b)(?: \(\d+:\d\d:\d\d\))?", r"#\1", line))


def printed_lines(log, words, change=str):
    """The lines with one of these words, in groups: lines that differ only in decimal numbers are in the same group."""
    groups = {}
    for line in log.splitlines():
        if re.search(words, line, re.I):
            line = change(" ".join(line.split()))
            groups.setdefault(re.sub(r"\d+\.\d+", "#", line), Counter())[line] += 1
    return groups


def compare_lines(good_logs, log, words, change=str):
    """How often each line was printed: {line: (fewest times in a good run, most times in a good run, times in this run)}.

    Decimal numbers are often times. They are ignored only in a line where the good runs themselves print different ones.
    """
    good, this = [printed_lines(each, words, change) for each in good_logs], printed_lines(log, words, change)
    found = {}
    for group in {name for each in [*good, this] for name in each}:
        counts, count = [each.get(group, Counter()) for each in good], this.get(group, Counter())
        if any(each != counts[0] for each in counts):
            counts, count = [Counter({group: each.total()}) for each in counts], Counter({group: count.total()})
        for line in {line for each in [*counts, count] for line in each}:
            times = [each[line] for each in counts]
            found[line] = min(times), max(times), count[line]
    return found


def hidden_failure(good_logs, log, must_print=""):
    """Rule 6: what the run printed or did not print, if that is a sign of a failure that the exit code hides, or ""."""
    if must_print and must_print not in log:
        return f"the test command ended without an error, but did not print {must_print!r}"
    more = sorted(line for line, (_, most, now) in compare_lines(good_logs, log, ERROR_WORDS).items() if now > most)
    if more:
        say(f"    a new line: {more[0][:200]}")
        return "the test command ended without an error, but printed a line that looks like an error, and the good design did not"
    fewer = sorted(line for line, (least, _, now) in compare_lines(good_logs, log, PASSED_WORDS, shortened).items() if now < least)
    if fewer:
        say(f"    a missing line: {fewer[0][:200]}")
        return ('the test command ended without an error, but a line with a word such as "passed" is missing, or it is there '
                "fewer times than with the good design")
    return ""


# What the outputs did

@dataclass
class Compared:
    where: str = ""  # which simulation "real" and "unknown" are about, if there are several
    output: str = ""  # which output "real" is about
    real: str = ""  # the first time that a bit was 0 in one run and 1 in the other, in words
    unknown: str = ""  # an earlier difference that is only from or to an unknown value, in words
    changed: bool = False  # any difference before the last moment
    incomplete: str = ""  # why the records do not show everything
    not_same: str = ""  # why these are not the same simulations, or why it is not certain which ones belong together


def is_real(one, other):
    return any({a, b} == {"0", "1"} for a, b in zip(one or "", other or ""))


def differences(good, bug, names):
    """All differences of one copy before the last moment of the shorter run: (time, output, good value, value with the bug)."""
    end, values = min(good.end, bug.end), [[None] * len(names)] * 2
    changes = [dict(each.before(end)) for each in (good, bug)]
    for moment in sorted(changes[0].keys() | changes[1].keys()):
        values = [each.get(moment, before) for each, before in zip(changes, values)]
        for name, *both in zip(names, *values):
            if both[0] != both[1]:
                yield moment, name, *both


def in_words(name):
    return f"`{name.strip()}`"


def compare(good, bug, names):
    """Compares the records of the good design with those of a planted bug. Pairs that are not certain are never compared."""
    result, not_certain = Compared(), record.uncertain(good)
    if good.keys() != bug.keys():
        result.not_same = "it did not start the same simulations as with the good design"
    elif not_certain:
        result.not_same = ("several simulations have the same command and folder but different records, so bugcheck does not know "
                           "which one belongs to which")
    order = sorted(good)  # not the order of their start, because that can change
    for number, key in enumerate(order, 1):
        if key not in bug or key in not_certain:
            continue
        if good[key].keys() != bug[key].keys() or any(one.unit != bug[key][copy].unit for copy, one in good[key].items()):
            result.not_same = result.not_same or "a simulation does not have the same copies of the module"
            continue
        found = []
        for copy, one in good[key].items():
            other = bug[key][copy]
            if one.end is None or other.end is None:
                result.incomplete = result.incomplete or "a simulation did not end normally"
                continue
            here = [(moment, copy, *more) for moment, *more in differences(one, other, names)]
            found += here
            if here:
                why = ""  # the end says nothing more
            elif min(one.end, other.end) == 0:
                why = "the simulation took no simulated time, so bugcheck sees only its last values"
            elif one.end != other.end:
                why = "the simulation did not end at the same time as with the good design"
            elif one.last != other.last:
                why = "an output was different only when the simulation ended, and that moment may not be settled"
            else:
                why = ""
            result.incomplete = result.incomplete or why
        result.changed = result.changed or bool(found)
        found.sort(key=lambda each: each[0])
        real = next((each for each in found if is_real(*each[3:])), None)
        if real and not result.real:
            moment, copy, name, was, now = real
            unit = good[key][copy].unit
            result.output = name.strip()
            result.where = f"in simulation {number} of {len(order)}, " * (len(order) > 1)
            result.real = (f"{in_words(name)} of {in_words(copy)} was {now} at {record.show_time(moment, unit)}. In the "
                           f"good design it was {was}.")
            if found[0][0] < moment:  # everything before the first real difference is only from or to an unknown value
                moment, copy, name, was, now = found[0]
                sign = "x" if "x" in f"{was}{now}" else "z"
                result.unknown = (f"{in_words(name)}{f' of {in_words(copy)}' * (len(good[key]) > 1)} was unknown (`{sign}`) in one "
                                  f"of the two runs at {record.show_time(moment, unit)}, and the tests may have reacted to that.")
    return result


def same(first, second):
    """If two runs have the same records, also at the end. The lines of the last moment can be missing, so they do not count."""
    def content(run):
        return {(key, copy): (each.end, each.unit, each.last, each.end is None or each.before(each.end))
                for key, copies in run.items() for copy, each in copies.items()}
    return content(first) == content(second) and all(each.end is not None for copies in first.values() for each in copies.values())


# How the simulations ended

def own_simulations(folder, simulations, before):
    """The simulations that started during this run, except those that surely belong to another one: {number: how it ended}.

    One without the chosen module leaves no mark in the folder of its run. Then its own folder and its words can tell.
    """
    work, found = folder.parent, {}
    for path in simulations.glob("*.json"):
        number = int(path.stem)
        if number in before:
            continue
        if not (folder / f"simulation-{number}").exists():
            if any(work.glob(f"*/simulation-{number}")):
                continue
            for _ in range(20):
                about = path.read_text(errors="replace")
                if about.endswith("}"):
                    break
                time.sleep(0.05)  # another run writes it just now
            places = set(re.findall(re.escape(json.dumps(str(work))[1:-1]) + r'/([^/"\\]+)', about))
            if places and folder.name not in places:
                continue
        ended = simulations / f"{number}.end"
        found[number] = json.loads(ended.read_text()) if ended.exists() else None
    return found


def bad_end(ends):
    """Rule 3: why we do not trust how the simulations ended, or ""."""
    if None in ends.values():
        return "bugcheck did not see how a simulation ended"
    if any(end["code"] < 0 or end["signals"] for end in ends.values()):
        return "a signal ended a simulation: it crashed, or something stopped it from outside"
    return ""


# One run, and the group of one bug

@dataclass
class Seen:
    """What one run with the tests showed."""
    passed: bool
    stuck: bool = False  # it reached the limit in simulated time
    too_slow: bool = False  # the real time ran out
    late: bool = False  # it went on after the limit, until nothing was left to do
    started: bool = True  # any simulation
    bad_end: str = ""
    problem: str = ""  # why there are no records that can be compared
    hidden: str = ""  # the sign of a hidden failure
    records: dict | None = None
    compared: Compared | None = None


def decide(seen):
    """The group of a bug, and why, by the rules 1 to 10. For CHANGED, two more runs must still agree (rules 7 and 8)."""
    compared = seen.compared or Compared(not_same=seen.problem)
    if not seen.passed and not seen.started:
        if seen.too_slow:
            return UNCLEAR, "the real time ran out before a simulation started"
        return NO_BUILD, ""  # 1
    if seen.passed and compared.not_same:
        return UNCLEAR, compared.not_same  # 2
    if seen.bad_end:
        return UNCLEAR, seen.bad_end  # 3
    if seen.too_slow and not seen.stuck:
        return UNCLEAR, "the real time ran out"  # 3
    if not seen.passed:
        if compared.changed:
            return (STUCK, "") if seen.stuck else (CAUGHT, "failed")  # 4
        what = "the tests did not end within the limit in simulated time" if seen.stuck else "the tests failed"
        return UNCLEAR, f"{what}, but " + (compared.not_same or "no recorded output had changed before the last moment")  # 5
    if seen.hidden:
        return UNCLEAR, seen.hidden  # 6
    if compared.real:
        return CHANGED, ""  # 7
    if compared.changed:
        return UNCLEAR, "the tests passed, and an output was only different by unknown values"  # 9
    if compared.incomplete:
        return UNCLEAR, f"the tests passed, but {compared.incomplete}"  # 9
    return NEVER, ""  # 10


class Planter:
    """Runs the good design and the bugs."""

    def __init__(self, runner, text, module_name, must_print="", keep=False):
        self.runner, self.text, self.wanted, self.must_print, self.keep = runner, text, module_name, must_print, keep
        self.module = verilog.read_module(text, module_name)
        self.names = [output.name for output in self.module.outputs if not output.problem]
        if not self.names:
            raise NoAnswer("this module has no output that bugcheck can record")
        self.simulations = record.follow_simulations(runner, self.module)
        self.limit = 0

    def with_lines(self, name, text):
        """The text with our recording lines, and with the limit as soon as we know it."""
        module = verilog.read_module(text, self.wanted)
        usable = [output for output in module.outputs if not output.problem]
        folder = self.runner.folder(name)
        ports = module.inputs + [output.name for output in usable]
        return record.add_recording(text, module, usable, folder, stop_late(folder, ports, self.limit))

    def good(self):
        """The good design. Everything here must be right, or there is no answer for the whole file."""
        before = self.numbers()
        control, self.seconds, usual = good_runs(self.runner, "first", self.with_lines("first", self.text), recorded=True)
        self.first = self.good_records("first", before)
        must_use_file(self.runner, self.text, f"its module {self.module.name}", "started" in control.notes, self.seconds, usual,
                      only_this=True)
        say("They fail, as they should: so they use this file. Now a second good run, to compare the records...")
        self.limit = 2 * math.ceil(max(each.end for copies in self.first.values() for each in copies.values()))
        self.good_again("second")
        names = "good", "first", "second"
        self.logs = [self.log(name) for name in names]
        if self.must_print not in self.logs[0]:  # "" is in every log
            raise NoAnswer(f"the tests passed with the good design, but did not print {self.must_print!r}")
        if not all(self.must_print in log for log in self.logs):
            raise NoAnswer(f"with the good design, the tests printed {self.must_print!r} without the recorder, but not each time "
                           "while bugcheck recorded the simulations")
        self.results = set.intersection(*(self.results_files(name) for name in names))
        for name in names:
            self.forget(name)

    def numbers(self):
        return {int(path.stem) for path in self.simulations.glob("*.json")}

    def log(self, name):
        folder = self.runner.folder(name)
        return (folder / "log").read_text(errors="replace").replace(str(folder), "")

    def results_files(self, name):
        copy = self.runner.folder(name) / "project"
        return {str(path.relative_to(copy)) for path in copy.rglob("*results*.xml")}

    def forget(self, name):
        if not self.keep:
            remove(self.runner.folder(name))  # what is left stops nothing

    def good_records(self, name, before):
        why = bad_end(own_simulations(self.runner.folder(name), self.simulations, before))
        if why:
            raise NoAnswer(f"with the good design, {why}")
        return record.read_run(self.runner.folder(name), self.simulations)

    def good_again(self, name):
        before = self.numbers()
        result = self.runner.run(name, self.with_lines(name, self.text), self.seconds, recorded=True)
        if not result.passed:
            raise NoAnswer(f"the tests passed with the good design before, but not this time. {record.NOT_AGAIN}\n" + last_lines(result.log))
        know_files(self.runner, result)
        records = self.good_records(name, before)
        if not same(self.first, records):
            raise NoAnswer("two runs with the good design did not give the same records, so bugcheck cannot trust any "
                           f"difference: {record.difference(self.first, records, self.names) or 'their values are not the same'}")

    def look(self, name, text, lines=True, recorded=True):
        """One run with a bug. Without lines and not recorded, it is what the user would run."""
        before = self.numbers()
        folder = self.runner.folder(name)
        result = self.runner.run(name, self.with_lines(name, text) if lines else text, self.seconds, recorded=recorded)
        ends = own_simulations(folder, self.simulations, before)
        seen = Seen(result.passed, result.stuck, result.too_slow, "late" in result.notes, bool(ends) or "started" in result.notes,
                    bad_end(ends))
        if lines:
            try:
                seen.records = record.read_run(folder, self.simulations)
                seen.compared = compare(self.first, seen.records, self.names)
            except NoAnswer as error:
                seen.problem = str(error)
        missing = sorted(self.results - self.results_files(name))
        if result.passed:
            seen.hidden = hidden_failure(self.logs, result.log, self.must_print)
            if not seen.hidden and seen.late:
                seen.hidden = ("the test command ended without an error, but only after twice the normal simulated time: nothing "
                               "was left to do, or it took more than twice as long")
            if not seen.hidden and missing:
                seen.hidden = f"the test command ended without an error, but the results file {missing[0]} is missing"
            seen.hidden = seen.hidden or new_in_files(self.runner, result)
        elif missing and seen.started:
            say(f"    {name}: the tests failed, and the results file {missing[0]} is missing. Please look at this log:\n"
                + last_lines(result.log))
        self.forget(name)
        return seen, result.seconds

    def first_look(self, job):
        number, place = job
        text = plant(self.text, place)
        seen, seconds = self.look(f"bug-{number}", text)
        group, why = decide(seen)
        if group == CAUGHT and seen.late:
            # Our limit is a delay. It keeps a simulation alive that has nothing left to do, and a test can fail because of this late
            # end. So only a run without the limit shows if the tests catch the bug
            say(f"  bug {number}, line {place.line}: the tests failed after bugcheck's own time limit, so the same comes once more "
                f"without it ({seconds:.0f} s)")
            free, seconds = self.look(f"bug-{number}-own-end", text, lines=False)
            other = ("the real time ran out" if free.too_slow else  # first, because then the simulation has no end that we could see
                     "no simulation started" if not free.started else
                     free.bad_end or "the test command ended without an error" * free.passed)
            if other:  # if not, the tests fail also without our limit. That an output was different is known from the first run
                group = UNCLEAR
                why = ("the tests failed, but maybe only because bugcheck's own time limit made a simulation end later. Without this "
                       f"limit, {other}")
        say(f"  bug {number}, line {place.line}: {group.lower()}{f' ({why})' * bool(why)} ({seconds:.0f} s)")
        return group, why, seen

    def look_again(self, number, place, seen):
        """Rules 7 and 8: a miss counts only if a second run gives the same, also without our lines, and also without any part of
        bugcheck. All of them run alone."""
        say(f"  bug {number} once more, once without our recording lines, and once without any part of bugcheck...")
        text = plant(self.text, place)
        again, _ = self.look(f"bug-{number}-again", text)
        group, why = decide(again)
        if group != CHANGED:
            return UNCLEAR, f"in a second run the answer was not the same: {group.lower()}{f', because {why}' * bool(why)}"
        if not same(seen.records, again.records):
            return UNCLEAR, "a second run did not give the same record"
        without, _ = self.look(f"bug-{number}-without-lines", text, lines=False)
        if not without.passed:
            return UNCLEAR, "the tests passed with this bug, but not without our recording lines"
        if without.bad_end or without.hidden:
            return UNCLEAR, f"without our recording lines, {without.bad_end or without.hidden}"
        alone, _ = self.look(f"bug-{number}-without-bugcheck", text, lines=False, recorded=False)
        if alone.too_slow:
            return UNCLEAR, "without any part of bugcheck, the time ran out"
        if not alone.passed:
            return UNCLEAR, "the tests passed with this bug while bugcheck recorded, but not without bugcheck"
        if alone.hidden:
            return UNCLEAR, f"without any part of bugcheck, {alone.hidden}"
        return CHANGED, ""

    def all_bugs(self, places):
        """Returns for each place its group, why, and what the first run showed."""
        self.good()
        jobs = list(enumerate(places, 1))
        say(f"Both good runs gave the same records. Now {len(jobs)} copies, each with one planted bug...")
        with ThreadPoolExecutor(self.runner.jobs) as pool:
            answers = list(pool.map(self.first_look, jobs))
        for number, place in jobs:
            group, _, seen = answers[number - 1]
            if group == CHANGED:
                answers[number - 1] = *self.look_again(number, place, seen), seen
        say("Now the good design once more, to be sure...")
        self.good_again("good-at-the-end")
        return answers


# The report

def sentence(group, why, seen, limit):
    if group == CAUGHT:
        return "With this bug, the tests failed."
    if group == STUCK:
        return ('With this bug, bugcheck did not see a test that said "this is wrong": a simulation was still running at the limit of '
                f"{limit} in simulated time, and bugcheck stopped it.")
    if group == CHANGED:
        first = f"{seen.compared.unknown} Later, " if seen.compared.unknown else ""
        return f"With this bug, {seen.compared.where}{first}{seen.compared.real} This test command still passed."
    if group == NEVER:
        return ("With this bug, bugcheck saw no change in the recorded outputs, and the test command passed. It looks at the end "
                "of each moment.")
    if group == NO_BUILD:
        return "With this edit, no simulation started. It says nothing about the tests."
    return f"bugcheck has no reliable answer for this bug: {why}."


def read_allowed(path):
    """The list of bugs that a person looked at: a difference that can hurt nobody, with the reason."""
    marks = json.loads(path.read_text(encoding="utf-8"))
    words = {"line", "before", "after", "output", "reason"}
    if not isinstance(marks, list) or not all(isinstance(mark, dict) and mark.keys() == words and str(mark["reason"]).strip()
                                              for mark in marks):
        raise ValueError('it must be a list, and each entry needs "line", "before", "after", "output" and a "reason"')
    return marks


def report(file, planter, found, answers, allowed=()):
    text, module, places = planter.text, planter.module, found.places
    units = {each.unit for copies in planter.first.values() for each in copies.values()}
    limit = record.show_time(planter.limit, units.pop() if len(units) == 1 else None)
    groups = {group: [] for group in GROUPS}
    marks, reasons = list(allowed), {}
    for number, (place, (group, why, seen)) in enumerate(zip(places, answers), 1):
        groups[group].append((number, place, sentence(group, why, seen, limit)))
        before, after = before_and_after(text, place)
        for mark in marks:
            if group == CHANGED and [mark[each] for each in ("line", "before", "after", "output")] == [
                    place.line, before, after, seen.compared.output]:  # or an old mark could hide a new bug
                reasons[number] = mark["reason"]
                marks.remove(mark)
                break

    lines = [f"{file}, module {module.name}: {len(places)} planted bugs, one at a time", ""]
    if not groups[CAUGHT]:
        lines += ["WARNING: none of these bugs made a test fail. If your tests do check outputs, make sure that the test command "
                  "ends with an error when a test fails.", ""]
    lines += [f"{CHANGED}: {len(groups[CHANGED])}",
              f"  a person marked as an allowed difference: {len(reasons)}",
              f"  not marked, so nobody has decided if it matters: {len(groups[CHANGED]) - len(reasons)}",
              f"{CAUGHT}: {len(groups[CAUGHT])}", f"  the tests failed: {len(groups[CAUGHT])}",
              *(f"{group}: {len(groups[group])}" for group in (STUCK, NEVER, NO_BUILD, UNCLEAR))]
    skipped = Counter(each.kind for each in found.skipped)
    lines += ["", f"Skipped, because bugcheck may not edit there: {len(found.skipped)}"
              + f" ({', '.join(f'{skipped[kind]} x {kind}' for kind in KINDS if skipped[kind])})" * bool(skipped)]
    for group in GROUPS:
        if groups[group]:
            lines += ["", group.upper()]
        for number, place, words in groups[group]:
            before, after = before_and_after(text, place)
            lines += [f"{number}. line {place.line}, {place.kind}", *(f"    - {line}" for line in before.split("\n")),
                      *(f"    + {line}" for line in after.split("\n")), f"    {words}"]
            if number in reasons:
                lines.append(f"    A person marked this as an allowed difference: {reasons[number]}")
    lines += [f"This mark does not count, because no such bug changed this output unnoticed: line {mark['line']}, {mark['after']!r}, "
              f"output {mark['output']}" for mark in marks]
    order = sorted(planter.first)
    if len(order) > 1:
        lines += ["", "The simulations with this module:"]
        lines += [f"  {number}. vvp {' '.join(words[1:])} in {words[0]}, start {place}" for number, (words, place) in enumerate(order, 1)]
    lines += ["", f"Recorded: {', '.join(name.strip() for name in planter.names)}"]
    lines += [f"Not recorded: {output.name.strip()}, {output.problem}" for output in module.outputs if output.problem]
    lines += more_outputs(module)
    lines += ["", "These are big, easy bugs. So a bug that nobody noticed says a lot, and many caught bugs say little.",
              "This is only about this test command. Other tests of this project may notice more."]
    return "\n".join(lines)


@own_exit_code
def main(argv=None):
    parser = Parser(prog="python -m bugcheck.plant", description=__doc__.split("\n\n")[0],
                    epilog="Exit code: 0 there is a report. It does not mean that the tests are good, so read the report. 2 no reliable "
                           "answer, or no place for a bug, 3 bugcheck itself failed, 4 wrong setup. bugcheck reads what your test command prints "
                           "and the files that it writes inside the project. If the command ends without an error, bugcheck does not see "
                           "a failure in unusual words, such as BAD.")
    parser.add_argument("--must-print", default="", metavar="TEXT",
                        help='a text that your tests always print if they pass, such as "ALL TESTS PASSED"')
    parser.add_argument("--allowed", type=Path, metavar="FILE",
                        help="a JSON list of differences that can hurt nobody: line, before, after, output, reason. They stay in the report")
    args = record.read_arguments(parser, argv)
    try:
        allowed = read_allowed(args.allowed) if args.allowed else []
    except (OSError, ValueError) as error:
        say(f"bugcheck: cannot use {args.allowed}: {error}")
        return WRONG_SETUP

    def check(runner, text):
        found = find_places(text, args.module)
        if not found.places:
            raise NoAnswer(f"module {found.module} has no place for a planted bug. {why_none(found)}")
        planter = Planter(runner, text, args.module, args.must_print, args.keep)
        return report(args.file, planter, found, planter.all_bugs(found.places), allowed), ANSWERED

    return record.answer(args, check, "there is nothing to plant")


if __name__ == "__main__":
    sys.exit(main())
