"""Writes down every output of one module while the project's own tests run, and compares two good runs.

This is a step on the way to planted bugs. It plants nothing. The design only looks at its outputs: they are not
routed through other signals. It works only with Icarus Verilog, because it needs the simulated time.

Limit: the numbers of the simulations follow the order of their start. If a test command starts several at the same time,
"simulation 2" can be another one the next time you use the recorder.

    python -m bugcheck.record --project DIR --file rtl/fifo.v --test "make test"
"""

import argparse
import json
import os
import re
import shlex
import shutil
import signal
import struct
import sys
import tempfile
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

from bugcheck import verilog
from bugcheck.cli import (ALL_CHECKED, NO_ANSWER, WRONG_SETUP, NoAnswer, NotUsed, check_temporary_folder, clean_up, from_the_start,
                          good_runs, last_lines, more_outputs, must_use_file, on_stop, please_wait, say,
                          still_passed)
from bugcheck.crash import own_exit_code
from bugcheck.runner import CopyError, LinkError, Runner, create, note_start

UNITS = {0: "s", -3: "ms", -6: "us", -9: "ns", -12: "ps", -15: "fs"}

# Names of files that the design writes next to its records. Our "vvp" adds "simulation-1" for simulation 1.
OTHER_SIMULATOR, NOT_FOLLOWED, NOT_OPENED = "other-simulator", "not-followed", "not-opened"

MOST_COPIES = 500  # Icarus can have about 1,000 files open, and the tests may need some

# Why a later good run can fail while bugcheck records. This must not sound as if the user's tests were wrong.
NOT_AGAIN = "Either the recording disturbs them, or they sometimes fail by chance."

# bugcheck's own "vvp". It gives each simulation a number, starts the real one, and waits until that has ended. The tests
# see the same output, exit code and signals. The lock stays with the simulation until it ends, however it ends.
FOLLOW = '''import fcntl, hashlib, json, os, re, resource, signal, sys, time
simulations, real, module, most = {simulations!r}, {real!r}, {module!r}, {most!r}
about = {{"folder": os.getcwd(), "words": sys.argv[1:]}}
name = hashlib.sha256(json.dumps(about).encode()).hexdigest()
lock = os.open(os.path.join(simulations, name + ".lock"), os.O_RDWR | os.O_CREAT, 0o600)
try:
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    about["alone"] = True
except BlockingIOError:
    about["alone"] = False
os.set_inheritable(lock, True)
# The compiled file has every copy of the module, and in which unit it counts its time: -9 means 1 ns.
# And our lines in the design have the private folder of their run in it. The tests can start vvp anywhere, for example in
# a new folder in /tmp, so its own folder does not say to which run it belongs.
units, copies, ours, run = set(), 0, False, None
work = os.path.dirname(simulations)
private = b"/" + os.fsencode(os.path.basename(work)) + b"/"
for word in sys.argv[1:]:
    if os.path.isfile(word):
        with open(word, "rb") as compiled:
            if compiled.readline()[:2] == b"#!" and compiled.readline().startswith(b":ivl_version"):
                for line in compiled:
                    if run is None and private in line:
                        name = re.match(b'[^/"]+', line.split(private, 1)[1])
                        run = name and os.fsdecode(name[0])
                    if b" .scope module, " in line:
                        ours = b'" "' + module + b'" ' in line
                        copies += ours
                    elif ours and line.startswith(b" .timescale "):
                        units.add(int(line.split()[1]))
                        ours = False
about["unit"] = units.pop() if len(units) == 1 else None
about["copies"] = copies
number = 1
while True:
    try:
        with open(os.path.join(simulations, f"{{number}}.json"), "x") as file:
            json.dump(about, file)
        break
    except FileExistsError:
        number += 1
if run and os.path.isdir(os.path.join(work, run)):  # if this run is repeated, its folder is new and the mark is gone
    with open(os.path.join(work, run, f"simulation-{{number}}"), "x"):
        pass
words = ["vvp", *sys.argv[1:]]
if copies <= most:  # the name starts with "__", because a design that asks for "+bug" would also get "+bugcheck"
    words.append(f"+__bugcheck={{number}}")

passed_on = {{signal.SIGTERM, signal.SIGINT, signal.SIGHUP, signal.SIGQUIT, signal.SIGUSR1, signal.SIGUSR2, signal.SIGALRM}}
before = signal.pthread_sigmask(signal.SIG_BLOCK, passed_on | {{signal.SIGCHLD}})
signal.signal(signal.SIGCHLD, signal.SIG_DFL)  # or, if we should ignore it, nobody tells us that the child ended
us = os.getpid()
child = os.fork()
if child == 0:
    try:
        try:
            import ctypes
            ctypes.CDLL(None).prctl(1, signal.SIGKILL)  # only on Linux: if something kills us, the simulation ends too
        except (ImportError, OSError, AttributeError):
            pass
        os.setpgid(0, 0)  # a signal to our whole group reaches it only through us. Two at once can cost its last output
        if os.getppid() == us:
            for each in (signal.SIGPIPE, signal.SIGXFSZ):  # Python ignores these two
                signal.signal(each, signal.SIG_DFL)
            signal.pthread_sigmask(signal.SIG_SETMASK, before)
            os.execv(real, words)
    except OSError as error:
        print(f"vvp: {{error}}", file=sys.stderr, flush=True)
    finally:
        os._exit(127)
signals = []
# All signals stay blocked, and we fetch them one by one. With a handler, one that comes just before we wait would be lost.
# This also fetches a signal that we should ignore: vvp may not do that, and it was started with the same settings.
while not os.waitid(os.P_PID, child, os.WEXITED | os.WNOWAIT | os.WNOHANG):
    first = signal.sigwait(passed_on | {{signal.SIGCHLD}})
    if first != signal.SIGCHLD:
        # Often a second one comes directly after it. If vvp gets that one a little later, while it ends, it can lose its last
        # output. So we wait a moment, and pass on all that came together. Each kind goes once, and the first one first.
        time.sleep(0.002)
        others = sorted(signal.sigpending() & passed_on)
        for each in others:
            signal.sigwait({{each}})
        came = list(dict.fromkeys([first, *others]))
        for each in came:
            os.kill(child, each)
        signals += [signal.Signals(each).name for each in came]
code = os.waitstatus_to_exitcode(os.waitpid(child, 0)[1])
with open(os.path.join(simulations, f"{{number}}.part"), "x") as file:
    json.dump({{"code": code, "signals": signals}}, file)
os.rename(os.path.join(simulations, f"{{number}}.part"), os.path.join(simulations, f"{{number}}.end"))
if code < 0:  # end in the same way
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    if -code != signal.SIGKILL:
        signal.signal(-code, signal.SIG_DFL)
    signal.pthread_sigmask(signal.SIG_UNBLOCK, {{-code}})
    os.kill(us, -code)
os._exit(max(code, 1) if code else 0)
'''


@dataclass
class Record:
    """The outputs of one copy of the module in one simulation."""
    changes: list = field(default_factory=list)  # (time, values) at the end of each moment in which one changed
    end: float | None = None  # None: the simulation did not end normally, so the record is not complete
    unit: int | None = None  # the unit of all times here: -9 means 1 ns. None: it is not known
    last: list | None = None  # the values when the simulation ended. That moment may not be settled

    def before(self, end):
        """The changes before this time. The last moment of a simulation is not settled, so it is not one of them."""
        return [change for change in self.changes if change[0] < end]


def follow_simulations(runner, module):
    """Makes our "vvp" for the runs with recorded=True. Returns the folder with what it writes about each simulation."""
    programs, simulations = runner.work / "programs", runner.work / "simulations"
    programs.mkdir(exist_ok=True)  # the second try uses them again
    simulations.mkdir(exist_ok=True)
    # The Makefiles of cocotb look for vvp in the folder where they find iverilog.
    for name in ("iverilog", "vvp"):
        real = shutil.which(name, path=runner.env.get("PATH"))
        if real is None:
            continue
        # Small shell scripts and no links: the real program can be a script that looks for files next to itself. And
        # the first line of a script cannot name a Python in a folder with a space.
        start = [os.path.abspath(real)]
        if name == "vvp":
            follow = programs / "follow.py"
            follow.write_text(FOLLOW.format(simulations=str(simulations), real=start[0], most=MOST_COPIES,
                                            module=os.fsencode(module.name.removeprefix("\\"))), encoding="utf-8")
            start = [sys.executable, "-IS", str(follow)]
        (programs / name).write_bytes(os.fsencode(f'#!/bin/sh\nexec {shlex.join(start)} "$@"\n'))
        (programs / name).chmod(0o700)
    runner.recorder = programs
    return simulations


def add_recording(text, module, outputs, folder, more=""):
    """Adds lines at the end of the module that write its outputs into the folder, and change nothing.

    "more" is other Verilog that belongs there.
    """
    path = str(folder).replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%")
    names = [output.name + " " for output in outputs]  # the space ends a name such as "\a+b"
    # $fstrobe writes at the end of the moment, after all changes. It takes only plain signals, so not $realtime itself.
    write = f'$fstrobe(bugcheck__record, "%h{" %b" * len(names)}", bugcheck__now, {", ".join(names)});'
    other, other_note = create(folder, OTHER_SIMULATOR)
    not_followed, not_followed_note = create(folder, NOT_FOLLOWED)
    not_opened, not_opened_note = create(folder, NOT_OPENED)
    # Old Verilog does not know the word "final". There, a design can use it as a name, so only our line gets it.
    code = f"""{note_start(folder)}
        `ifdef __ICARUS__ {not_followed} {not_opened}
        integer bugcheck__record; reg [63:0] bugcheck__simulation, bugcheck__now;
        reg [{8 * (len(os.fsencode(path)) + 5000) - 1}:0] bugcheck__path;
        initial begin
            bugcheck__record = 0;
            if (!$value$plusargs("__bugcheck=%d", bugcheck__simulation)) begin {not_followed_note} end
            else begin
                $sformat(bugcheck__path, "{path}/record-%0d-%m", bugcheck__simulation);
                bugcheck__record = $fopen(bugcheck__path, "w");
                if (bugcheck__record == 0) begin {not_opened_note} end
                else begin
                    bugcheck__now = ~64'd0;
                    forever begin
                        if (bugcheck__now != $realtobits($realtime)) begin
                            bugcheck__now = $realtobits($realtime); {write}
                        end
                        @({" or ".join(names)});
                    end
                end
            end
        end
        `begin_keywords "1800-2012"
        final if (bugcheck__record != 0) $fdisplay(bugcheck__record, "end %h{" %b" * len(names)}", $realtobits($realtime), {", ".join(names)});
        `end_keywords
        `else {other} initial begin {other_note} end `endif"""
    # On one line, so that messages from the simulator still point to the right line. But a directive needs its own word.
    return f"{text[:module.end]} {' '.join(code.split())}{more} {text[module.end:]}"


def read_time(digits):
    return struct.unpack(">d", bytes.fromhex(digits))[0]


def read_record(path):
    """A line that was cut off at the end does not count. A killed simulation may leave an empty file."""
    record = Record()
    for line in path.read_text().split("\n")[:-1]:
        time, *values = line.split(" ")
        if time == "end":
            record.end, record.last = read_time(values[0]), values[1:]
        elif not record.changes or values != record.changes[-1][1]:
            record.changes.append((read_time(time), values))
    return record


def read_run(folder, simulations):
    """All records of one run: {simulation: {copy of the module: record}}.

    A simulation is known by its folder, its words, and its place in the order of those with the same folder and words.
    """
    notes = {path.name for path in folder.iterdir()}
    numbers = sorted(int(path.name.split("-")[1]) for path in folder.glob("simulation-*"))
    started = [(number, json.loads((simulations / f"{number}.json").read_text())) for number in numbers]
    most = max((about["copies"] for _, about in started), default=0)
    if most > MOST_COPIES:
        raise NoAnswer(f"one simulation has {most:,} copies of the module, and bugcheck can record at most {MOST_COPIES}")
    if OTHER_SIMULATOR in notes:
        raise NoAnswer("the tests use another simulator than Icarus Verilog. bugcheck cannot record outputs there yet")
    if NOT_FOLLOWED in notes:
        raise NoAnswer("bugcheck could not follow a simulation, because the tests did not start it with the vvp that "
                       "is first in the PATH. So it does not know which records belong together")
    if NOT_OPENED in notes:
        raise NoAnswer("one record could not be written. Maybe the name of a copy of the module is too long or has a "
                       "slash, or too many files were open")
    paths = {}
    for path in sorted(folder.glob("record-*")):  # or the disk chooses which copy a message names
        _, number, copy = path.name.split("-", 2)
        paths.setdefault(int(number), {})[copy] = path
    if paths.keys() - set(numbers):
        raise NoAnswer("bugcheck has records, but does not know their simulation")

    found, places = {}, {}
    for number, about in started:
        ended = simulations / f"{number}.end"
        ended = json.loads(ended.read_text()) if ended.exists() else None
        normal = ended is not None and ended["code"] >= 0 and not ended["signals"]
        recorded = paths.get(number, {})
        if normal and len(recorded) != about["copies"]:
            raise NoAnswer(f"one simulation has {about['copies']} copies of the module, but bugcheck has a record of "
                           f"{len(recorded)}. Maybe two copies have the same full name")
        if not about["copies"] and not recorded:  # the module is not in this simulation
            continue
        if not recorded:
            raise NoAnswer("one simulation ended before bugcheck could record its outputs")
        same = tuple(word.replace(str(folder), "") for word in (about["folder"], *about["words"]))
        if not about["alone"]:
            raise NoAnswer("two simulations with the same command ran in the same folder at the same time, so bugcheck "
                           f"cannot tell their records apart: vvp {' '.join(same[1:])}")
        records = {copy: read_record(path) for copy, path in recorded.items()}
        for record in records.values():
            record.unit = about["unit"]
            if not normal:  # Icarus also writes the last line if a signal stopped it
                record.end = record.last = None
        places[same] = places.get(same, 0) + 1
        found[same, places[same]] = records
    if not found:  # two runs without a record would look the same
        raise NoAnswer("bugcheck has no record of a simulation")
    return found


def show_time(time, unit):
    """For example "1,250 ns". If the unit is not known, it says so, and never guesses."""
    if unit is None:
        return f"{time:.15g} time units of the design"
    known = min(unit // 3 * 3, 0)  # a unit of 10 ns is shown in ns
    number = Decimal(repr(time)).scaleb(unit - known).normalize()
    return f"{number:,f} {UNITS[known]}"


def uncertain(run):
    """The simulations whose partner in another run is not certain, by their keys in the run: (folder and words, place).

    Simulations with the same folder and the same command are only told apart by their order. If their records are
    different too, a mistake in the order would be a mistake in the result. Planted bugs must not use such a pair.
    """
    return {key for key, records in run.items()
            if any(records != other for (same, _), other in run.items() if same == key[0])}


def difference(first, second, names):
    """The first difference between two runs in words, or "" if their records are the same."""
    if first.keys() != second.keys():
        return "the two runs did not start the same simulations in the same folders"
    several = len(first) > 1
    for number, simulation in enumerate(first, 1):
        where = f"in simulation {number}, " * several
        if first[simulation].keys() != second[simulation].keys():
            return f"{where}the two runs do not have the same copies of the module"
        for copy, one in first[simulation].items():
            other = second[simulation][copy]
            if one.end is None or other.end is None:
                return f"{where}a simulation did not end normally, so the record of {copy} is not complete"
            if one.unit != other.unit:
                return f"{where}the two runs count the time of {copy} in different units"
            end = min(one.end, other.end)
            before, after = one.before(end), other.before(end)
            if end == 0:
                return f"{where}the simulation took no simulated time, so bugcheck sees only the last values of {copy}"
            if before != after:
                return f"{where}{first_difference(copy, before, after, names, one.unit)}"
            if one.end != other.end:
                ends = [show_time(record.end, record.unit) for record in (one, other)]
                return f"{where}one run ended at {ends[0]}, and the other at {ends[1]}"
            for name, *both in zip(names, one.last, other.last):
                if both[0] != both[1]:
                    return f"{where}{name} of {copy} was {both[0]} in one run and {both[1]} in the other when the simulation ended"
    return ""


def first_difference(copy, one, other, names, unit):
    """Says which output of this copy was the first with another value, and when."""
    before = [None] * len(names)
    values = [list(before), list(before)]
    changes = [dict(one), dict(other)]
    for time in sorted(changes[0].keys() | changes[1].keys()):
        for i in (0, 1):
            values[i] = changes[i].get(time, values[i])
        for name, *both in zip(names, *values):
            if both[0] != both[1]:
                return f"{name} of {copy} was {both[0]} in one run and {both[1]} in the other, at {show_time(time, unit)}"
    raise AssertionError("there is no difference")


def record_twice(runner, text, module):
    """Returns the records of two good runs."""
    usable = [output for output in module.outputs if not output.problem]
    if not usable:
        raise NoAnswer("this module has no output that bugcheck can record")
    simulations = follow_simulations(runner, module)

    def edited(name):
        return add_recording(text, module, usable, runner.folder(name))

    control, seconds, usual = good_runs(runner, "first", edited("first"), recorded=True)
    must_use_file(runner, text, f"its module {module.name}", "started" in control.notes, seconds, usual)
    first = read_run(runner.folder("first"), simulations)
    say("They fail, as they should: so they use this file. Now a second good run, to compare the records...")
    again = runner.run("second", edited("second"), seconds, recorded=True)
    if not again.passed:
        raise NoAnswer(f"the tests passed in the first good run, but not in the second. {NOT_AGAIN}\n" + last_lines(again.log))
    return first, read_run(runner.folder("second"), simulations)


def report(file, module, first, second):
    recorded = [output.name for output in module.outputs if not output.problem]
    lines = [f"{file}, module {module.name}: its outputs in two good runs", ""]
    for number, copies in enumerate(first.values(), 1):
        for copy, record in copies.items():
            end = "it did not end normally" if record.end is None else f"until {show_time(record.end, record.unit)}"
            lines.append(f"  simulation {number}, {copy}: {len(record.changes)} moments with a change, {end}")
    different = difference(first, second, recorded)
    either_run = uncertain(first) | uncertain(second)
    not_certain = [str(number) for number, key in enumerate(first, 1) if key in either_run]
    if not_certain:
        lines += ["", f"NOT CERTAIN: simulations {', '.join(not_certain)} have the same command and folder as another "
                  "one, but other records. bugcheck only knows from their order which one belongs to which in the other run."]
    lines += ["", f"Recorded: {', '.join(recorded)}"]
    lines += [f"Not recorded: {output.name}, {output.problem}" for output in module.outputs if output.problem]
    lines += more_outputs(module)
    if module.hidden and not different:
        different = "the recorded outputs are the same, but there can be more outputs"
    if len(recorded) < len(module.outputs) and not different:
        different = "the recorded outputs are the same, but bugcheck cannot record every output"
    lines.append(f"CAN'T TELL: {different}." if different else "SAME: both runs gave the same records.")
    return "\n".join(lines), NO_ANSWER if different else ALL_CHECKED


def read_arguments(parser, argv):
    """The options that are the same for recording and for planted bugs."""
    parser.add_argument("--project", required=True, type=Path, metavar="DIR", help="the project folder")
    parser.add_argument("--file", required=True, help="the design file, inside the project")
    parser.add_argument("--test", required=True, metavar="COMMAND", help="your test command, run from the project folder")
    parser.add_argument("--module", help="which module to record, if the file has several")
    parser.add_argument("--jobs", type=int, default=2, metavar="N", help="tests to run at the same time (default 2)")
    parser.add_argument("--seed", type=int, default=1, metavar="N", help="random seed given to cocotb (default 1)")
    parser.add_argument("--keep", action="store_true", help="keep the copies, with the records in them")
    args = parser.parse_args(argv)
    if Path(args.file).is_absolute() or ".." in Path(args.file).parts:
        parser.error("--file must be a path inside the project folder")
    if not (args.project / args.file).is_file():
        parser.error(f"there is no file {args.file} in {args.project}")
    if args.jobs < 1:
        parser.error("--jobs must be 1 or more")
    check_temporary_folder(parser, args.project.resolve())
    return args


def answer(args, check, not_used):
    """Gives a runner and the design file to check(), prints its answer, and cleans up. Returns the exit code."""
    work = tempfile.mkdtemp(prefix="bugcheck-")
    runner = Runner(args.project.resolve(), args.file, args.test, args.seed, work, args.jobs)
    runner.start_place = Path(tempfile.mkdtemp(prefix="bugcheck-start-"))

    def interrupt(*_):
        on_stop(please_wait)
        runner.stop()  # first, or we would wait for the running tests to end
        raise KeyboardInterrupt

    on_stop(interrupt)
    try:
        lines, code = from_the_start(runner, lambda text: check(runner, text))
        print(lines)
        return code
    except NotUsed:
        say("\n".join([f"bugcheck: {not_used}.", *still_passed(args.file)]))
        return NO_ANSWER
    except (verilog.WrongModule, LinkError) as error:  # as in cli.py
        say(f"bugcheck: {error}")
        return WRONG_SETUP
    except (verilog.VerilogError, NoAnswer, CopyError, OSError) as error:
        say(f"bugcheck: {error}")
        return NO_ANSWER
    except KeyboardInterrupt:
        say("Stopped.")
        return 130
    finally:
        on_stop(please_wait)
        if args.keep:
            say(f"Copies and records are in {work}")
            say(f"The copy of the project from the start is in {runner.start_place}")
        else:
            clean_up(work)
            clean_up(runner.start_place)
        on_stop(signal.SIG_IGN)  # Python itself still needs a moment to end


@own_exit_code
def main(argv=None):
    args = read_arguments(argparse.ArgumentParser(prog="python -m bugcheck.record", description=__doc__.split("\n\n")[0]), argv)

    def check(runner, text):
        module = verilog.read_module(text, args.module)
        return report(args.file, module, *record_twice(runner, text, module))

    return answer(args, check, "there is nothing to record")


if __name__ == "__main__":
    sys.exit(main())
