"""The bugcheck command."""

import argparse
import contextlib
import os
import re
import signal
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from bugcheck import saved, uses, verilog
from bugcheck.crash import own_exit_code
from bugcheck.report_page import (FAILS_INSIDE, IF_IT_COUNTS, ONLY_NO_END, PIN_MEANS, PIN_WORD, RIGHT_VALUE, THIRD_RUN, BadFile, needs_a_check,
                                  never_moved, pin_advice, seed_advice, shows_a_failure)
from bugcheck.runner import (DELIBERATE_ERROR, ERROR_WORDS, LOST_NOTE, CopyError, LinkError, Runner, in_files, may_have_mount,
                             note_start, remove, watch_broken_run, watch_good_run)

ALL_CHECKED, SOME_UNCHECKED, NO_ANSWER, WRONG_SETUP = 0, 1, 2, 4  # 3 is in crash.py

# What the tests did with one broken output.
PASSED, FAILED, NO_END, NO_CHANGE, UNCLEAR = "passed", "failed", "did not end", "no change", "can't tell"
PIN = "pin missed"  # they passed while only the pin was wrong. With the wrong value inside the design too, they did not
ONLY_PIN = "the tests pass if only the pin is wrong. If the design uses the wrong value too, "
INSIDE = {FAILED: ONLY_PIN + "a test fails", NO_END: ONLY_PIN + "the simulation does not end"}
NOT_NORMAL = ("the tests ended without an error, but not in their normal way: nothing was left to do, or they took more than three times "
              "as long")
STUCK = "got stuck"  # the word of the older rules, after twice the normal time. Only in old results
LIMIT = 3  # so many times the normal simulated time may pass. Decided on 26 December 2026

# The third run of a miss at the pin gets the seed of the user plus 1, 2 or 3 times this. It is 1 more than a multiple of 60, so a test that
# uses "seed % 2" to "seed % 5" gets other values. And it moves the first $random of Verilog (69069 * seed + 1, 32 bits) by about a
# quarter of the range: seeds side by side would give nearly the same number. It is the smallest one above 100,000 with both.
SEED_STEP = 139321

SPARE_SECONDS = 30  # added to the real time limit. A break that reaches it has no answer


class NoAnswer(Exception):
    """bugcheck cannot say anything reliable about this project."""


class WrongSetup(Exception):
    """bugcheck cannot start before the user changes something."""


class NeedsEverything(Exception):
    """The tests fail on the good design, maybe because bugcheck left something out."""


class NotUsed(Exception):
    """The tests pass even if no tool can read the file."""


def say(text=""):
    """Progress goes to stderr, so stdout holds only the result."""
    try:
        print(text, file=sys.stderr, flush=True)
    except OSError:  # nobody can read it, for example because the terminal is closed. The clean-up must go on
        sys.stderr = open(os.devnull, "w")


def last_lines(log, count=15):
    return "\n".join("    " + line for line in log.rstrip().splitlines()[-count:])


def some(names):
    names = sorted(names)
    return ", ".join(names[:3]) + ", ..." * (len(names) > 3)


def error_lines(log):
    """Lines that look like an error, without decimal numbers: those are often times, and always differ.

    Several spaces count as one. In a table, their number depends on how long the times are.
    """
    lines = [" ".join(line.split()) for line in log.splitlines()]
    return {re.sub(r"\d+\.\d+", "#", line) for line in lines
            if re.search(ERROR_WORDS, line, re.I)}


def know_files(runner, *results):
    """Remembers what these good runs printed and wrote into files."""
    for result in results:
        runner.usual_in_files |= {*result.messages, *map(in_files, result.log.splitlines())}


def new_in_files(runner, result):
    """If the tests passed, but a file has a line that looks like an error and that no good run has: a remark. Else ""."""
    for name in sorted(set(result.too_big) - runner.not_read):
        runner.not_read.add(name)
        say(f"  {name}: not read, because it is too big. bugcheck looks for errors in files that the tests write")
    for known, (name, line) in result.messages.items():
        if known not in runner.usual_in_files:
            say(f"  a new line in {name}: {line[:200]}")
            return f"the tests ended without an error, but a file has a new line that looks like an error: {name}"
    return ""


def shared_files():
    """What is in the folders for temporary files. All copies of the tests share these folders.

    Folders in there only count when they are new, because other programs use theirs all the time.
    """
    found = {}
    for folder in {Path(tempfile.gettempdir()).resolve(), Path("/tmp").resolve()}:
        for path in folder.iterdir():
            with contextlib.suppress(OSError):  # it is already gone
                info = path.lstat()
                found[str(path)] = info.st_ino, *(() if path.is_dir() else (info.st_size, info.st_mtime_ns))
    return found


def from_the_start(runner, check):
    """Gives the design file to check(). If the tests need a file that was left out, then again, all from a new copy."""
    try:
        return check(runner.design())
    except NeedsEverything:
        say(f"They fail without {some(runner.left_out)}. Trying again with everything in the project folder...")
        runner.clean = False
        return check(runner.design())


def good_runs(runner, name, edited, recorded=False):
    """Runs the unchanged project, and a copy with an edit that breaks nothing. Both must pass.

    Only the second one may use our "vvp" (recorded=True). The first runs as the user would start it, so only the first can
    show that the user's tests fail.
    Returns the second run, a time limit for the next ones, and the error lines that good runs print.
    """
    def run_both():
        before = shared_files()
        with ThreadPoolExecutor(runner.jobs) as pool:
            both = pool.submit(runner.run, "good"), pool.submit(runner.run, name, edited, recorded=recorded)
            results = [run.result() for run in both]
        changed = {path for path, info in shared_files().items() if before.get(path) != info}
        if changed and runner.jobs > 1:
            say(f"While they ran, something wrote {some(changed)}. If it was these tests, two copies could disturb "
                "each other there. So everything runs one at a time now, and the good design again...")
            runner.jobs = 1
            return run_both()
        return results

    say("Running the tests on the good design...")
    good, control = run_both()
    if not good.passed and runner.left_out and runner.clean:
        raise NeedsEverything
    if not good.passed:  # chance can be the reason, or the other copy, for example with a short time limit
        say("They fail. Now the good design once more, alone, to be sure...")
        alone = runner.run("good-alone")
        if not alone.passed:
            raise NoAnswer("the tests fail on a copy of the unchanged design. A test, the command or the design itself can be "
                           "wrong. First find out which one.\n" + last_lines(alone.log))
        if runner.jobs > 1:
            raise NoAnswer("your tests pass on a copy of the unchanged design when they run alone, but they failed when two copies "
                           "ran at the same time, or they sometimes fail by chance. Try again with --jobs 1.\n" + last_lines(good.log))
        raise NoAnswer("your tests failed on a copy of the unchanged design, and then passed on a new one. So they sometimes fail "
                       "by chance, and bugcheck cannot trust its answers here.\n" + last_lines(good.log))
    if LOST_NOTE in control.log or "lost" in control.notes:
        raise NoAnswer("the simulator could not open a file, so bugcheck could not write down what it saw. Maybe about "
                       f"1,000 files were open already, or the name of the folder {tempfile.gettempdir()} has a letter that "
                       "the simulator does not know, or the simulator runs in a container that cannot write to this folder")
    if not control.passed and recorded:
        raise NoAnswer("your tests passed without the recorder, but not while bugcheck recorded the simulations. Either the "
                       "recording disturbs them, or they sometimes fail by chance.\n" + last_lines(control.log))
    if not control.passed:
        raise NoAnswer("the tests fail even when bugcheck edits the file without breaking anything, "
                       "so its answers would be wrong here."
                       + " One known reason: your test bench writes to an output of this module itself." * (name == "harmless")
                       + "\n" + last_lines(control.log))
    know_files(runner, good, control)
    say(f"They pass ({good.seconds:.0f} s). Now with a deliberate error in {runner.file}...")
    seconds = SPARE_SECONDS + 6 * max(good.seconds, control.seconds)
    return control, seconds, error_lines(good.log) | error_lines(control.log)


def must_use_file(runner, text, modules, simulated, seconds, usual, only_this=False):
    """Puts a deliberate error in the file. If the tests still pass, they do not use it, or they hide the failure.

    The first is an accusation, so we rule out all other reasons that we can find. One stays: with "a; b", the shell
    says nothing if only a fails. So the text must always name both.
    simulated is None if we cannot know that, because the file has no module.
    If only the real time ran out, the computer can be slow, so that says nothing. With only_this=False, it goes on then, and
    returns False: nothing has shown yet that this test command can report a failure.
    """
    file = runner.file
    run = runner.run("unreadable", DELIBERATE_ERROR + text, seconds)
    if run.too_slow and only_this:
        raise NoAnswer(f"the time ran out with a deliberate error in {file}, so bugcheck does not know if the tests fail then")
    if not run.passed:
        if simulated is False:
            what = "run out of time" if run.too_slow else "fail"
            reads = "" if run.too_slow else ", so something reads it"
            raise NoAnswer(f"the tests {what} with a deliberate error in {file}{reads}. But bugcheck "
                           f"never saw a simulation with {modules}. Maybe one step only compiles or checks the file.")
        return not run.too_slow
    if simulated or error_lines(run.log) - usual or new_in_files(runner, run):
        raise NoAnswer(f"the tests pass even if no tool can read {file}. The test command must end with an error "
                       "when something goes wrong.")
    if real := runner.linked_to():  # we put our own file in place of the link, so the other file is still good
        raise NoAnswer(f"the tests pass even with a deliberate error in {file}. But this file is a link to {real}, and bugcheck "
                       f"changes only its copy of {file}. If your tests read {real}, try again with that name.")
    not_sure = runner.not_sure - {str(Path(file))}
    if not_sure:
        raise NoAnswer(f"the tests pass even with a deliberate error in {file}. But git does not know {some(not_sure)}, "
                       "so there could be an old build that hides the error. Delete old builds, add all other files "
                       "to git, and try again.")
    if run.design != DELIBERATE_ERROR.encode():
        raise NoAnswer(f"the tests write {file} themselves, so any change in it is lost.")
    everywhere = runner.run("all-unreadable", None, seconds, error_everywhere=True)
    if everywhere.too_slow:
        raise NoAnswer(f"the tests pass even with a deliberate error in {file}. bugcheck then tried the same error in every "
                       "design file, and the time ran out. So it does not know if the tests do not use this file, or never fail")
    if everywhere.passed:
        raise NoAnswer("the tests pass even with a deliberate error in every design file. Maybe they use an old "
                       "build or files outside this project, or they simulate a design written in Python, or the test command hides errors.")
    raise NotUsed


def check_use(runner, text):
    """Answers only one question: do the tests use this file?"""
    marked = verilog.add_to_modules(text, note_start(runner.folder("marked")))
    control, seconds, usual = good_runs(runner, "marked", marked)
    simulated = "started" in control.notes if marked != text else None
    must_use_file(runner, text, "one of its modules", simulated, seconds, usual, only_this=True)
    seen = "It is in the simulation." if simulated else "It has no module, so bugcheck cannot see it in a simulation."
    lines = [f"USED BY THIS TEST: {runner.file}", "", f"The tests fail with a deliberate error in this file. {seen}"]
    return "\n".join(lines), ALL_CHECKED


def still_passed(file):
    """What we saw, and what it can mean."""
    return [f"bugcheck put a deliberate error in {file}, and this test command still passed.",
            "Either the command does not use this file, or it hides the failure of one of its steps, for example",
            'with "a; b". With the same error in every design file, it failed.']


def report_not_used(runner):
    lines = [f"NOT USED BY THIS TEST: {runner.file}", "", *still_passed(runner.file),
             "Is this a surprise? Then check the file name, the switches in the build, if the tests use another",
             "copy of this file, and if the command ends with an error when any step fails."]
    if runner.left_out:
        lines.append(f"Not in the copy, because it may be an old build: {some(runner.left_out)}")
    return "\n".join(lines)


def check_outputs(runner, text, module):
    """Returns for each output its name, its result, what the tests did with each break, and a remark."""
    usable = [output for output in module.outputs if not output.problem]
    if not usable:
        raise NoAnswer("this module has no output that bugcheck can break"
                       + (f". It can have more, in: {', '.join(module.hidden)}" if module.hidden else ""))

    # In this copy every output goes through our extra signal but is still right. It shows that our
    # edit is harmless, that the tests simulate this module, and how long a good run takes.
    harmless = verilog.rewrite(text, module, usable, extra=watch_good_run(runner.folder("harmless"), usable))
    control, seconds, usual = good_runs(runner, "harmless", harmless)
    can_fail = must_use_file(runner, text, f"its module {module.name}", "started" in control.notes, seconds, usual)

    # A good run may end up to 10% after its last clock note, so this allows about three times its time.
    limit = LIMIT * control.clock
    moved = []  # the seconds of each run that does not count, because our limit may have moved the end of its simulation
    quiet = set()  # the outputs with a missed break after which the tests did not end in their normal way

    def needs_no_run(job):
        """The answer for a break that would change nothing in these tests, or that bugcheck cannot test. None for all others."""
        number, _, how = job
        has_1, has_0 = f"has-1-{number}" in control.notes, f"has-0-{number}" in control.notes
        if {"flipped": has_1 or has_0, "stuck at 0": has_1, "stuck at 1": has_0}[how]:
            return None
        if f"released-{number}" in control.notes and (has_1 or has_0):
            # It had only one value in here. But outside, a pull-up can make the other one, and then this break changes it.
            return UNCLEAR, "the output was released (Z) at times, and bugcheck cannot test that yet"
        return NO_CHANGE, ""

    def try_break(job, more=""):
        """Returns what the tests did, and a remark if that is not clear. "more" is for the names of a second run.

        A second run has no limit in simulated time, so that it ends as without us.
        """
        number, output, how = job
        if answer := needs_no_run(job):
            return answer
        did, remark = look(number, output, how, more)
        if remark == NOT_NORMAL:
            quiet.add(output.name)
        if did == PASSED and output.unsure:
            return UNCLEAR, "the tests passed, but it is not clear what the design itself does with this output"
        if did == PASSED and (output.read or output.copies):
            # The design reads this output, and until now it got the right value. A check may depend on that.
            # So a miss counts only if the tests also miss it when all of the design sees the wrong value. If not, they miss only the pin.
            again, reason = look(number, output, how, more, inside=True)
            if again in INSIDE:
                return PIN, INSIDE[again]
            if again != PASSED:
                return UNCLEAR, f"with the wrong value inside the design too, {reason}"
        return did, remark

    def look(number, output, how, more, inside=False, seed=None):
        """The same as try_break for one copy. Only "flipped" can need two.

        There are two ways to write "flipped". A miss counts only if the tests miss both: AT_ONCE first, and "~" in the second
        run. But one unknown bit makes all bits unknown with AT_ONCE. Then the tests can fail, or pass, only because of that.
        So if some bits were unknown, in the good copy or in this one, only "~" can show that the tests notice it. And a miss is
        not clear, because "~" can come too late.
        """
        name = f"{output.name} {how}" + ", also inside the design" * inside + more
        if how != "flipped":
            return run_copy(number, output, name, verilog.BREAKS[how], more, inside, seed)[:2]
        unknown = f"unknown-{number}" in control.notes
        shown = verilog.BREAKS[how] if more or unknown else verilog.AT_ONCE
        did, remark, unknown_here = run_copy(number, output, name, shown, more, inside, seed)
        if unknown_here and shown == verilog.AT_ONCE and did in (FAILED, NO_END):
            say(f"  {name}: some bits had no value (X), so this run does not count, and the same comes again, written in another "
                "way")
            did, remark, _ = run_copy(number, output, name + ", written in another way", verilog.BREAKS[how], more, inside, seed)
        if (unknown or unknown_here) and did == PASSED:
            return UNCLEAR, "the tests passed, but some bits had no value (X) at times, and then bugcheck cannot trust a miss"
        return did, remark

    def run_copy(number, output, name, shown, more, inside, seed):
        """Returns what the tests did, a remark if that is not clear, and if some bits of the output were unknown."""
        folder = re.sub(r"\W+", "-", f"{number} {name.replace(output.name, output.name[:40], 1)}")  # a name can be very long

        def run(folder, limit):
            watch = watch_broken_run(runner.folder(folder), module, output, limit)
            return runner.run(folder, verilog.rewrite(text, module, [output], shown, watch, inside), seconds, seed=seed)
        result = run(folder, 0 if more else limit)
        late = "late" in result.notes
        if late and not result.stuck and not result.too_slow:
            # Our limit is a delay. It keeps a simulation alive that has nothing left to do, so this one ended later than without
            # us. A test can look at that time and fail, or pass. So only a run without the limit shows what the tests do.
            say(f"  {name}: the simulation went past three times its normal time, maybe only because of bugcheck. So this run does not "
                f"count, and the same comes again without our time limit ({result.seconds:.0f} s)")
            moved.append(result.seconds)
            result = run(folder + "-own-end", 0)
        printed = sorted(error_lines(result.log) - usual)
        remark = ""
        if "started" not in result.notes:
            did, remark = UNCLEAR, "the simulation did not start"
        elif "wrong" not in result.notes:
            did, remark = UNCLEAR, "the output was never wrong in that run"
        elif result.stuck:
            did = NO_END
        elif result.too_slow and "late" in result.notes:
            did, remark = UNCLEAR, ("the simulation went past three times its normal time, but bugcheck did not see this module move "
                                    "after that, and then the real time ran out")
        elif result.too_slow:
            did, remark = UNCLEAR, "the time ran out, and bugcheck does not know if the tests were stuck or only slow"
            if "timescale" not in text:  # also not in the name of an included file
                remark += TIMESCALE
        elif not result.passed:
            did = FAILED
        elif printed:
            did, remark = UNCLEAR, "the tests printed an error but did not fail"
            say(f"  {name}: the tests printed: {printed[0][:200]}")
        elif in_a_file := new_in_files(runner, result):
            did, remark = UNCLEAR, in_a_file
        else:
            did = PASSED
            if late:
                remark = NOT_NORMAL
        only = " with only the pin wrong" * (did == PASSED and not inside and bool(output.read or output.copies))
        say(f"  {name}: {did}{only} ({result.seconds:.0f} s)")
        return did, remark, "unknown" in result.notes

    tries = [(number, output, how) for number, output in enumerate(usable) for how in verilog.BREAKS]
    same = [needs_no_run(job) for job in tries].count((NO_CHANGE, ""))
    nothing = f"{same} break{'s change' if same > 1 else ' changes'} nothing in these tests, so {'they need' if same > 1 else 'it needs'} no run"
    say(("They fail, as they should: so they use this file." if can_fail else
         "The time ran out, so bugcheck does not know yet if they can fail.")
        + (f" All {nothing}." if same == len(tries) else f" Now about {len(tries) - same} copies, each with one output broken in one way"
           + f". {nothing}" * bool(same) + "..."))
    with ThreadPoolExecutor(runner.jobs) as pool:
        answers = list(pool.map(try_break, tries))
    if moved:
        say(f"Runs that did not count, because our time limit may have moved their end: {len(moved)}. Together they took "
            f"{sum(moved):.0f} s.")
    done, ends = {did for did, _ in answers}, {remark for did, remark in answers if did == PIN}
    # "did not end" shows nothing here: we ended those runs. But a test that failed with the wrong value inside shows it too
    if not can_fail and FAILED not in done and INSIDE[FAILED] not in ends and (PASSED in done or ends):
        raise NoAnswer(f"the time ran out with a deliberate error in {runner.file}, and later no break got the answer "
                       f"\"{FAILED}\". So bugcheck does not know if this test command can report a failure at all. Make sure "
                       "that it ends with an error when a test fails.")
    noticed = bool(done & {FAILED, NO_END} or INSIDE[FAILED] in ends)

    # Two copies can disturb each other, and a test can be random. So a miss counts only if it comes again, alone.
    # And a test can look at a pin only with some random seeds. So a miss only at the pin must come a third time, with another seed.
    missed = [place for place, (did, _) in enumerate(answers) if did in (PASSED, PIN)]
    if missed:
        runs = sum(2 if tries[place][1].read or tries[place][1].copies else 1 for place in missed)
        third = ", and a miss only at the pin a third time, with another random seed" * bool(ends)
        say(f"The tests missed something. Now each miss once more, alone, to be sure{third}: up to {runs} more runs...")
    for place in missed:
        if answers[place][0] == PIN:  # only the pin again. A test that looks at it by chance must not get this answer
            again, reason = look(*tries[place], ", once more")
        else:
            again, reason = try_break(tries[place], ", once more")
        noticed = noticed or again in (FAILED, NO_END) or reason == INSIDE[FAILED]
        if again != PASSED:
            # Not only chance can be the reason. The second run flips in another way, see look()
            other_way = " and with the flip written in another way" * (tries[place][2] == "flipped")
            answers[place] = UNCLEAR, f"missed once, but in a second run alone{other_way}: {reason or again}"
        elif answers[place][0] == PIN:
            seed = runner.seed + SEED_STEP * (1 + list(verilog.BREAKS).index(tries[place][2]))
            again, reason = look(*tries[place], f", random seed {seed}", seed=seed)
            if again != PASSED:  # maybe the tests fail with this seed also without the break. So this does not count as noticed
                answers[place] = UNCLEAR, f"{THIRD_RUN} {seed}: {reason or again}"
    if noticed or ends:
        say(("The tests noticed something" if noticed else "With the wrong value inside the design, the simulation did not end")
            + ". Now the good design once more, to be sure...")
        still_good(runner, seconds)

    found = {}
    for (_, output, _), answer in zip(tries, answers):
        found.setdefault(output.name, []).append(answer)

    rows = []
    for output in module.outputs:
        if output.problem:
            rows.append((output.name, "CAN'T TELL", ["-"] * len(verilog.BREAKS), output.problem))
            continue
        did = [each for each, _ in found[output.name]]
        remark = reasons(found[output.name])
        if PIN in did and UNCLEAR not in did:
            remark = about_the_pin(found[output.name], output.name in quiet)
        if set(did) == {NO_CHANGE}:
            remark = "it never has a value in these tests"
        if not remark and judge(did) == "PARTLY CHECKED" and FAILED not in did:
            remark = ONLY_NO_END
        rows.append((output.name, judge(did), did, remark))
    return rows


def reasons(answers):
    """The remark for one output. If its breaks have different reasons, all of them, each with the names of its breaks.

    If something is not clear, only the reasons for that count. The other remarks say how a test passed.
    """
    named = [(how, did, remark) for how, (did, remark) in zip(verilog.BREAKS, answers) if remark]
    named = [each for each in named if each[1] == UNCLEAR] or named
    each_one = {}
    for how, _, remark in named:
        each_one.setdefault(remark, []).append(how)
    if len(each_one) < 2:
        return "".join(each_one)
    return "; ".join(f"{' and '.join(names)}: {remark}" for remark, names in each_one.items())


def about_the_pin(answers, quiet):
    """The remark for an output with a break that was missed only at the pin. It must be true for all of its breaks.

    quiet: at least one missed break ended in another way than usual. Then a test may look at the pin, and only never finish.
    """
    ends = {remark for did, remark in answers if did == PIN}
    remark = ends.pop() if len(ends) == 1 else (f"{ONLY_PIN}a test fails with one break, and the simulation does not end with "
                                                "another one")
    return ("with at least one break, " * any(did not in (PIN, NO_CHANGE) for did, _ in answers) + remark
            + f". At least once, {NOT_NORMAL}" * quiet)


def still_good(runner, seconds):
    """Runs the good design once more, after all breaks. If it fails now, the tests did not fail because of the breaks."""
    again = runner.run("good-again", None, seconds)
    if not again.passed:
        raise NoAnswer("at the end, the tests failed on the good design too. Either they sometimes fail by chance, or "
                       "something outside the copy changed, for example a file that your tests load by the full path of the "
                       "real project. So bugcheck cannot trust its results.\n" + last_lines(again.log))


# Without this line Icarus counts the time of the design in whole seconds, if it compiles the design before the test bench
TIMESCALE = (". This file has no `timescale line. If your tests use Icarus Verilog and your test bench has such a line, copy it "
             "into this file")


def judge(did):
    """The result for one output, from what the tests did with each of its breaks."""
    missed, noticed = PASSED in did, bool({FAILED, NO_END, STUCK} & set(did))
    if missed and noticed:
        return "PARTLY CHECKED"
    if UNCLEAR in did or PIN in did and noticed:  # then a test does look at this pin
        return "CAN'T TELL"
    if PIN in did:
        return PIN_WORD
    if missed:
        return "NOT CHECKED"
    if not noticed:
        return "CAN'T TELL"
    return "CHECKED?" if NO_END in did else "CHECKED"


def more_outputs(module):
    """Lines that say why the table can be incomplete."""
    if not module.hidden:
        return []
    return ["", "THERE CAN BE MORE OUTPUTS. bugcheck does not know what is in:", *(f"  {what}" for what in module.hidden),
            "So it cannot say that all outputs are checked."]


def report(file, module, rows):
    table = [["output", "result", *verilog.BREAKS, ""]]
    table += [[name, result, *did, remark] for name, result, did, remark in rows]
    widths = [max(map(len, column)) for column in zip(*table)]
    lines = [f"{file}, module {module.name}: what do the tests do when an output is broken?", ""]
    lines += [("  " + "  ".join(cell.ljust(width) for cell, width in zip(row, widths))).rstrip() for row in table]
    lines += ["", f'"{PASSED}" means: the output was wrong, and the tests still passed, also in a second run alone.']
    if any(NO_CHANGE in did for _, _, did, _ in rows):
        never = any(set(did) == {NO_CHANGE} for _, _, did, _ in rows)
        lines.append(f'"{NO_CHANGE}" means: in these tests the output has that value all the time anyway'
                     + ", or it never has a value" * never + ".")
    if any(PIN in did for _, _, did, _ in rows):
        lines.append(f'"{PIN}" means: the tests still passed while only the pin was wrong, also in a second run alone, and in a third '
                     "one after bugcheck gave them another random seed.")
    if pins := [did for _, result, did, _ in rows if result == PIN_WORD]:
        lines += [f'"{PIN_WORD}" means: {PIN_MEANS}', f"What to do next: {pin_advice(*pins)}"]
    if advice := seed_advice(*(why for *_, why in rows)):
        lines.append(f'About "in a third run": {advice}')
    if any(row[1] == "CHECKED?" for row in rows):
        lines.append(f'"CHECKED?" means: {IF_IT_COUNTS}')
    lines.append("")
    for result in ("NOT CHECKED", "PARTLY CHECKED", PIN_WORD, "CHECKED", "CHECKED?", "CAN'T TELL"):
        names = [row[0] for row in rows if row[1] == result]
        if names:
            seen = " that bugcheck can see" if module.hidden else ""
            lines.append(f"{result}: {len(names)} of {len(rows)}{seen} ({', '.join(names)})")
    outputs = [{"name": name, "result": result, "breaks": dict(zip(verilog.BREAKS, did))} for name, result, did, _ in rows]
    lines += never_moved(outputs) + [RIGHT_VALUE] * needs_a_check(outputs)
    lines += more_outputs(module)
    missed = any(PASSED in did for _, _, did, _ in rows)
    if any({PASSED, PIN} & set(did) for _, _, did, _ in rows) and not any(FAILED in did or shows_a_failure(why) for _, _, did, why in rows):
        lines.append("The table above never says \"failed\". If your tests do check outputs, make sure that the test "
                     "command ends with an error when a test fails.")
    unclear = module.hidden or any(row[1] in ("CAN'T TELL", "CHECKED?", PIN_WORD) for row in rows)  # 0 must be true without an "if"
    return "\n".join(lines), SOME_UNCHECKED if missed else NO_ANSWER if unclear else ALL_CHECKED


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        self.exit(WRONG_SETUP, f"{self.prog}: error: {message}\n")


def read_arguments(argv):
    parser = Parser(
        prog="bugcheck",
        description="Breaks one output of a Verilog design at a time, in three ways, runs your own tests "
                    "on it, and shows which outputs they check. bugcheck itself never changes your project.",
        epilog="Exit code: 0 every break is noticed, 1 the tests missed a break or pass with a deliberate error in the "
               "file, 2 no reliable answer, or the tests missed only a pin, 3 bugcheck itself failed, 4 wrong setup, for example no such file.")
    parser.add_argument("--project", required=True, metavar="DIR", help="the project folder")
    parser.add_argument("--file", required=True, help="the design file, inside the project")
    parser.add_argument("--test", required=True, metavar="COMMAND",
                        help="your test command, run from the project folder. It must end with an error if a test fails")
    parser.add_argument("--module", help="which module to check, if the file has several")
    parser.add_argument("--used-only", action="store_true",
                        help="only find out if the tests use this file, and do not break any output")
    parser.add_argument("--jobs", type=int, default=2, metavar="N", help="tests to run at the same time (default 2)")
    parser.add_argument("--seed", type=int, default=1, metavar="N", help="random seed given to cocotb (default 1). "
                        "A break that is missed only at the pin also runs once with another random seed")
    parser.add_argument("--minutes", type=float, metavar="N",
                        help="stop everything after this time, without an answer (default: no limit)")
    parser.add_argument("--json", type=Path, metavar="FILE",
                        help="also save the results in this new file, outside the project. "
                             "bugcheck-report makes a page from it. Without results, the file says why")
    parser.add_argument("--keep", action="store_true", help="keep all copies and their logs. A big project needs much room")
    args = parser.parse_args(argv)
    args.project = Path(args.project).resolve()
    if not args.project.is_dir():
        parser.error(f"there is no folder {args.project}")
    check_temporary_folder(parser, args.project)
    if args.jobs < 1:
        parser.error("--jobs must be 1 or more")
    if args.minutes is not None and not 0 < args.minutes <= 10_000:  # also refuses "nan"
        parser.error("--minutes must be more than 0, and at most 10000")
    if args.json:
        args.json = args.json.resolve()
        if args.used_only:
            parser.error("--json saves what the tests do with each output, and --used-only does not find that out")
        if args.json.is_relative_to(args.project):  # the next run could take it for an old build
            parser.error("--json must be a file outside the project folder, because bugcheck never changes that")
        if args.json.exists():
            parser.error(f"{args.json} is already there. Choose a new name, so that no older results get lost")
        if not os.access(args.json.parent, os.W_OK | os.X_OK):
            parser.error(f"cannot write in the folder {args.json.parent}")
    return args


def check_temporary_folder(parser, project):
    """bugcheck would copy its own copies, and the tests in a copy could find the good design in a folder around it."""
    folder = Path(tempfile.gettempdir()).resolve()
    if folder.is_relative_to(project):
        parser.error(f"the folder for temporary files, {folder}, is inside the project. Set TMPDIR to a folder outside it")


def on_stop(do):
    """What Ctrl+C, a stop signal and a closed terminal do from now on."""
    signal.signal(signal.SIGINT, do)
    signal.signal(signal.SIGTERM, do)
    if signal.getsignal(signal.SIGHUP) != signal.SIG_IGN:  # "nohup" ignores it, so that a run goes on without the terminal
        signal.signal(signal.SIGHUP, do)


def please_wait(number, _):
    """For all stops after the first one. They must not disturb the clean-up, or copies stay on the disk."""
    if number == signal.SIGINT:
        with contextlib.suppress(OSError):  # not print(): this can come in the middle of another print()
            os.write(2, b"bugcheck is still cleaning up. Ctrl+\\ ends it at once, but then its copies stay on the disk.\n")


def clean_up(work):
    """Removes one of our folders at the very end. Everything is said and saved before, so a short wait here changes no answer.

    A program of the tests that is just ending can write one more file in there. So if something is left, this tries again,
    for half a second at most.
    """
    gone, stop = remove(work), time.monotonic() + 0.5
    while not gone and not may_have_mount(work) and time.monotonic() + 0.05 <= stop:
        time.sleep(0.05)
        gone = remove(work)
    if gone:
        return
    if may_have_mount(work):
        say(f"bugcheck did not remove its folder {work}. A program in your tests left a mount in there, or bugcheck could "
            "not find out if there is one. Removing the folder could delete the files behind the mount. Please unmount it "
            "first (the command \"mount\" lists it), and then remove the folder yourself.")
    else:
        say(f"bugcheck could not remove all of its folder {work}. Please remove it yourself.")


def check_file(args):
    if Path(args.file).is_absolute() or ".." in Path(args.file).parts:
        raise WrongSetup("--file must be a path inside the project folder")
    try:
        if not (args.project / args.file).is_file():
            raise WrongSetup(f"there is no file {args.file} in {args.project}")
        open(args.project / args.file).close()
    except OSError as error:
        raise WrongSetup(f"cannot open {args.file} ({error.strerror})") from None


def save(args, about, module, rows):
    """Returns None if the results are now in the file, or why not."""
    try:
        saved.save(args.json, about, args.file, module.name, args.test, verilog.BREAKS, rows, module.hidden)
    except (OSError, BadFile) as error:
        say(f"bugcheck: the results above are complete, but they could not be saved: {error}")
        return f"the results could not be saved: {error}"
    say(f"Saved the results in {args.json}")
    return None


def save_ending(args, about, ending, reason):
    try:
        saved.save_ending(args.json, about, args.file, args.test, ending, reason)
        say(f"No results were saved. {args.json} only says why")
    except (OSError, BadFile, KeyboardInterrupt) as error:
        say(f"No results were saved in {args.json}, and also not why ({type(error).__name__}: {error})")


@own_exit_code
def main(argv=None):
    args = read_arguments(argv)
    about = saved.about(args.project, args.file, args.seed) if args.json else None
    ending = "failed", "bugcheck itself failed"  # why there are no results, until we know better
    work = tempfile.mkdtemp(prefix="bugcheck-")
    runner = Runner(args.project, args.file, args.test, args.seed, work, args.jobs, args.keep)
    runner.start_place = Path(tempfile.mkdtemp(prefix="bugcheck-start-"))

    def interrupt(*_):
        on_stop(please_wait)
        runner.stop()  # first, or we would wait for the running tests to end
        raise KeyboardInterrupt

    too_late = threading.Event()

    def end_of_time():
        too_late.set()
        runner.stop()

    clock = threading.Timer((args.minutes or 0) * 60, end_of_time)
    clock.daemon = True
    if args.minutes:
        clock.start()
    on_stop(interrupt)
    try:
        check_file(args)

        def check(text):
            if args.json:
                about["project"]["version"] = runner.told
            if args.used_only:
                return check_use(runner, text)
            module = verilog.read_module(text, args.module)
            uses.sort_uses(module, uses.Parts(runner.start_copy() / "project").ports)
            return module, check_outputs(runner, text, module)

        if args.json:
            runner.also = lambda: saved.version(args.project, args.file)
        if args.used_only:
            lines, code = from_the_start(runner, check)
        else:
            module, rows = from_the_start(runner, check)
            clock.cancel()  # the answer is complete
            lines, code = report(args.file, module, rows)
        print(lines)
        if args.json:
            problem = save(args, about, module, rows)
            ending = problem and ("no answer", problem)
            return NO_ANSWER if problem else code
        return code
    except NotUsed:
        lines = report_not_used(runner)
        ending = "not used", lines
        print(lines)
        return SOME_UNCHECKED
    except (verilog.WrongModule, WrongSetup, LinkError) as error:
        ending = "wrong setup", str(error)
        say(f"bugcheck: {error}")
        return WRONG_SETUP
    except (verilog.VerilogError, NoAnswer, CopyError) as error:
        ending = "no answer", str(error)
        say(f"bugcheck: {error}")
        return NO_ANSWER
    except KeyboardInterrupt:
        if too_late.is_set():
            ending = "no answer", f"it was not finished after {args.minutes:g} minutes"
            say(f"bugcheck: {ending[1]}, so there is no answer")
            return NO_ANSWER
        ending = "stopped", "something stopped it before the end"
        say("Stopped.")
        return 130
    finally:
        on_stop(please_wait)
        clock.cancel()
        if args.json and ending:
            save_ending(args, about, *ending)
        if args.keep:
            say(f"Copies and logs are in {work}")
            say(f"The copy of the project from the start is in {runner.start_place}")
        else:
            clean_up(work)
            clean_up(runner.start_place)
        on_stop(signal.SIG_IGN)  # Python itself still needs a moment to end
