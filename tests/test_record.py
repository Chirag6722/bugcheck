"""The record of the outputs. No test here needs a simulator, see test_record_runs.py for the others."""

import json
import os
import re
import shutil
import signal
import struct
import subprocess
import sys
import time
from pathlib import Path

import pytest

from bugcheck import record, verilog
from bugcheck.cli import NoAnswer
from bugcheck.record import Record
from bugcheck.runner import Runner, kill_group

FIFO = Path(__file__).parent / "projects" / "fifo"


OWN = "one run ended at {} time units of the design, and the other at {} time units of the design"


def bits(number):
    return struct.pack(">d", number).hex()


# Following the simulations, with a program that only says it is vvp

@pytest.fixture
def follow(tmp_path, monkeypatch):
    """Returns the environment of the tests, the folder with the notes, and a folder to work in."""
    real = tmp_path / "real"
    real.mkdir()
    (real / "vvp").write_text('#!/bin/sh\nprintf "%s\\n" "$*"\n[ "$1" = wait ] && sleep 30\n[ "$1" = die ] && kill -9 $$\n[ "$1" = term ] && { trap "echo got; exit 0" TERM; echo ready; while :; do sleep 0.05; done; }\nexit 7\n')
    (real / "iverilog").write_text("#!/bin/sh\necho build\n")
    for name in ("vvp", "iverilog"):
        (real / name).chmod(0o755)
    monkeypatch.setenv("PATH", f"{real}{os.pathsep}{os.environ['PATH']}")
    (tmp_path / "project").mkdir()
    (tmp_path / "work").mkdir()
    runner = Runner(tmp_path / "project", "d.v", "true", 1, tmp_path / "work")
    simulations = record.follow_simulations(runner, verilog.read_module("module d; endmodule"))
    return runner.environment(recorded=True), simulations, tmp_path / "project"


def notes(simulations):
    return [json.loads((simulations / f"{number}.json").read_text())
            for number in range(1, 1 + len(list(simulations.glob("*.json"))))]


def ends(simulations):
    return [json.loads(path.read_text()) for path in sorted(simulations.glob("*.end"))]


def test_our_vvp_becomes_the_real_one(follow):
    env, simulations, folder = follow
    result = subprocess.run(["vvp", "-n", "a b.vvp", "+x=1"], env=env, cwd=folder, capture_output=True, text=True)
    assert (result.returncode, result.stdout, result.stderr) == (7, "-n a b.vvp +x=1 +__bugcheck=1\n", "")
    assert notes(simulations) == [{"folder": str(folder), "words": ["-n", "a b.vvp", "+x=1"], "alone": True, "unit": None, "copies": 0}]
    assert ends(simulations) == [{"code": 7, "signals": []}]
    assert subprocess.run(["iverilog"], env=env, cwd=folder, capture_output=True, text=True).stdout == "build\n"


@pytest.mark.parametrize("scopes, unit", [
    ([("d", -9)], -9), ([("other", -9), ("d", 0), ("d", 0)], 0), ([("other", -9)], None), ([("d", -9), ("d", -12)], None), ([], None),
])
def test_the_unit_comes_from_the_compiled_file(follow, scopes, unit):
    env, simulations, folder = follow
    text = '#! /usr/bin/vvp\n:ivl_version "12.0 (stable)";\n:vpi_time_precision - 15;\n'
    for name, each in scopes:
        text += f'S_0x1 .scope module, "d" "{name}" 2 3;\n .timescale {each} -15;\nS_0x2 .scope begin, "d" "d" 2 3;\n .timescale -3 -3;\n'
    (folder / "sim.vvp").write_text(text)
    (folder / "d").write_bytes(b"\xff not compiled")
    subprocess.run(["vvp", "-l", "d", "sim.vvp"], env=env, cwd=folder, stdout=subprocess.DEVNULL)
    assert notes(simulations)[0]["unit"] == unit
    assert notes(simulations)[0]["copies"] == sum(name == "d" for name, _ in scopes)


def test_a_signal_still_reaches_the_simulation(follow):
    env, simulations, folder = follow
    assert subprocess.run(["vvp", "die"], env=env, cwd=folder, stdout=subprocess.DEVNULL).returncode == -9
    assert ends(simulations) == [{"code": -9, "signals": []}]


def test_a_signal_is_passed_on_and_noted(follow):
    """Icarus ends with code 0 after a SIGTERM, so only this note shows it."""
    env, simulations, folder = follow
    process = subprocess.Popen(["vvp", "term"], env=env, cwd=folder, stdout=subprocess.PIPE, text=True)
    process.stdout.readline(), process.stdout.readline()  # now it is ready
    process.send_signal(signal.SIGTERM)
    assert process.communicate(timeout=10)[0] == "got\n" and process.returncode == 0
    assert ends(simulations) == [{"code": 0, "signals": ["SIGTERM"]}]


@pytest.mark.skipif(sys.platform != "linux", reason="only Linux can do this")
def test_a_signal_that_the_shell_ignores_is_still_passed_on(follow, tmp_path):
    """A shell script starts a program with "&" so that it ignores SIGINT. Icarus sets its own handler, and stops."""
    env, simulations, folder = follow
    real = tmp_path / "real" / "vvp"
    real.write_text(f"#!{sys.executable}\nimport signal, sys, time\n"
                    "signal.signal(signal.SIGINT, lambda *_: sys.exit(0))\nprint('ready', flush=True)\ntime.sleep(20)\n")
    test = "vvp x > out & until grep -q ready out; do sleep 0.05; done; kill -INT $!; wait"
    subprocess.run(["sh", "-c", test], env=env, cwd=folder, timeout=10, start_new_session=True)
    assert ends(simulations) == [{"code": 0, "signals": ["SIGINT"]}]


def test_a_signal_that_the_simulation_ignores_does_not_stop_it(follow, tmp_path):
    env, simulations, folder = follow
    real = tmp_path / "real" / "vvp"
    real.write_text("#!/bin/sh\necho ready\nsleep 1\necho end\n")  # it leaves SIGHUP as nohup sets it
    test = "trap '' HUP; vvp x > out & until grep -q ready out; do sleep 0.05; done; kill -HUP $!; wait; cat out"
    result = subprocess.run(["sh", "-c", test], env=env, cwd=folder, timeout=10, start_new_session=True, capture_output=True)
    assert result.stdout == b"ready\nend\n" and ends(simulations) == [{"code": 0, "signals": ["SIGHUP"]}]


COUNTS = """#!{python}
import signal, sys
signal.pthread_sigmask(signal.SIG_BLOCK, [signal.SIGTERM])
print("ready", flush=True)
signal.sigwait([signal.SIGTERM])
number = 1
while signal.sigtimedwait([signal.SIGTERM], 0.2):
    number += 1
print(number)
"""


@pytest.mark.parametrize("stop", ["kill -TERM -$$", "timeout"])
def test_a_signal_to_the_whole_group_arrives_only_once(follow, tmp_path, stop):
    """The real vvp loses its output if a second SIGTERM comes while it ends. "timeout" sends it to the group, too.

    "timeout" itself always sends two: to its child, and then to the group. Linux nearly always makes one out of them, but
    not always. So with "timeout" two are right, if we really got two. The simulation may never get more than we got.
    If "timeout" gets a signal itself, it does the same as at its end. So nothing here depends on how fast the start is.
    """
    env, simulations, folder = follow
    (tmp_path / "real" / "vvp").write_text(COUNTS.format(python=sys.executable))
    test = ("timeout 20 vvp x > out & until grep -q ready out; do sleep 0.05; done; kill $!; wait" if stop == "timeout" else
            f"trap '' TERM; (trap - TERM; exec vvp x > out) & until grep -q ready out; do sleep 0.05; done; {stop}; wait")
    for number in range(1, 6):
        (folder / "out").unlink(missing_ok=True)  # an old "ready" would let the test send its signal too early
        subprocess.run(["sh", "-c", test], env=env, cwd=folder, timeout=10, start_new_session=True)
        end = json.loads((simulations / f"{number}.end").read_text())
        we_got, simulation_got = len(end["signals"]), (folder / "out").read_text()
        assert end == {"code": 0, "signals": ["SIGTERM"] * we_got} and we_got in ((1, 2) if stop == "timeout" else (1,))
        assert simulation_got in [f"ready\n{each}\n" for each in range(1, we_got + 1)], f"we got only {we_got}"
    assert len(ends(simulations)) == 5


SLOW_WAIT = """#define _GNU_SOURCE
#include <dlfcn.h>
#include <fcntl.h>
#include <stdlib.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>
int waitid(idtype_t type, id_t id, siginfo_t *info, int options) {
    int (*real)(idtype_t, id_t, siginfo_t *, int) = dlsym(RTLD_NEXT, "waitid");
    struct timespec left = {0, 500000000};
    close(open(getenv("WAITS"), O_CREAT | O_WRONLY, 0600));
    while (nanosleep(&left, &left));
    return real(type, id, info, options);
}
"""


def slow_wait(tmp_path, env):
    (tmp_path / "wait.c").write_text(SLOW_WAIT)
    subprocess.run(["gcc", "-shared", "-fPIC", "-o", "wait.so", "wait.c", "-ldl"], cwd=tmp_path, check=True)
    return {**env, "LD_PRELOAD": str(tmp_path / "wait.so"), "WAITS": str(tmp_path / "waits")}


@pytest.mark.skipif(sys.platform != "linux" or not shutil.which("gcc"), reason="needs Linux and gcc")
def test_a_signal_just_before_we_wait_is_not_lost(follow, tmp_path):
    """Normally this moment is very short. Here half a second passes between the decision to wait and the waiting itself."""
    env, simulations, folder = follow
    (tmp_path / "real" / "vvp").write_text(COUNTS.format(python=sys.executable))
    env = slow_wait(tmp_path, env)
    process = subprocess.Popen(["vvp", "x"], env=env, cwd=folder, stdout=subprocess.PIPE, text=True)
    try:
        assert process.stdout.readline() == "ready\n"
        while not (tmp_path / "waits").exists():
            time.sleep(0.01)
        process.send_signal(signal.SIGTERM)
        assert process.communicate(timeout=10)[0] == "1\n" and ends(simulations) == [{"code": 0, "signals": ["SIGTERM"]}]
    finally:
        process.kill()  # Linux then ends the simulation, too


DIES_AT_THE_END = """#!{python}
import signal, time
stops = [signal.SIGINT, signal.SIGTERM, signal.SIGHUP]
signal.pthread_sigmask(signal.SIG_BLOCK, stops)
print("ready", flush=True)
signal.sigwait(stops)
time.sleep(0.1)  # what comes until now came together with the first one
for each in stops:
    signal.signal(each, signal.SIG_IGN)  # this forgets it
    signal.signal(each, signal.SIG_DFL)
signal.pthread_sigmask(signal.SIG_UNBLOCK, stops)
time.sleep(1)  # what comes now kills us
print("last line")
"""


def longer_moment(simulations):
    """We wait for a second signal 0.3 seconds, not 0.002. So these tests do not depend on how busy the computer is."""
    follow = simulations.parent / "programs" / "follow.py"
    follow.write_text(follow.read_text().replace("time.sleep(0.002)", "time.sleep(0.3)"))


@pytest.mark.skipif(sys.platform != "linux" or not shutil.which("gcc"), reason="needs Linux and gcc")
@pytest.mark.parametrize("sent, noted", [("INT TERM", "INT TERM"), ("TERM INT", "TERM INT"), ("TERM INT HUP TERM", "TERM HUP INT")])
def test_signals_directly_after_each_other_are_passed_on_together(follow, tmp_path, sent, noted):
    """Seen with Icarus: SIGTERM directly after SIGINT, and the last line was lost, but only with our recorder.

    Here half a second passes each time before we wait again, so a signal that is passed on alone comes much too late.
    """
    env, simulations, folder = follow
    longer_moment(simulations)
    (tmp_path / "real" / "vvp").write_text(DIES_AT_THE_END.format(python=sys.executable))
    process = subprocess.Popen(["vvp", "x"], env=slow_wait(tmp_path, env), cwd=folder, stdout=subprocess.PIPE, text=True)
    try:
        assert process.stdout.readline() == "ready\n"
        while not (tmp_path / "waits").exists():
            time.sleep(0.01)
        time.sleep(1)  # now it waits for a signal
        for each in sent.split():
            process.send_signal(signal.Signals[f"SIG{each}"])
            time.sleep(0.05)  # if two are there before our program wakes up, Linux gives it the lowest number first
        assert process.communicate(timeout=10)[0] == "last line\n" and process.returncode == 0
        assert ends(simulations) == [{"code": 0, "signals": [f"SIG{each}" for each in noted.split()]}]
    finally:
        process.kill()


def test_a_simulation_that_ends_before_we_pass_the_signal_on(follow, tmp_path):
    """The signal came while it was running, so it is noted, and the record is not complete."""
    env, simulations, folder = follow
    longer_moment(simulations)
    (tmp_path / "real" / "vvp").write_text("#!/bin/sh\necho ready\nread line\necho end\nexit 7\n")
    process = subprocess.Popen(["vvp", "x"], env=env, cwd=folder, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        assert process.stdout.readline() == "ready\n"
        process.send_signal(signal.SIGTERM)
        assert process.communicate("go on\n", timeout=10)[0] == "end\n" and process.returncode == 7
        assert ends(simulations) == [{"code": 7, "signals": ["SIGTERM"]}]
    finally:
        process.kill()


def test_a_simulation_ends_also_if_nobody_wants_to_know_about_children(follow):
    env, simulations, folder = follow
    # Without the shell script "vvp", because some shells switch this back themselves, and then the test shows nothing.
    subprocess.run([sys.executable, "-IS", simulations.parent / "programs" / "follow.py", "x"], env=env, cwd=folder, timeout=10,
                   stdout=subprocess.DEVNULL, preexec_fn=lambda: signal.signal(signal.SIGCHLD, signal.SIG_IGN))
    assert ends(simulations) == [{"code": 7, "signals": []}]


def test_a_second_signal_is_passed_on_too(follow, tmp_path):
    env, simulations, folder = follow
    (tmp_path / "real" / "vvp").write_text(COUNTS.format(python=sys.executable))
    test = "vvp x > out & until grep -q ready out; do sleep 0.05; done; kill $!; sleep 0.1; kill $!; wait"
    subprocess.run(["sh", "-c", test], env=env, cwd=folder, timeout=10, start_new_session=True)
    assert (folder / "out").read_text() == "ready\n2\n" and ends(simulations) == [{"code": 0, "signals": ["SIGTERM"] * 2}]


def test_killing_the_whole_group_also_ends_the_simulation(follow):
    env, simulations, folder = follow
    process = subprocess.Popen(["vvp", "term"], env=env, cwd=folder, stdout=subprocess.PIPE, start_new_session=True)
    process.stdout.readline(), process.stdout.readline()
    kill_group(process.pid)
    process.communicate(timeout=10)  # this waits until the simulation has closed its output
    assert ends(simulations) == []


def test_a_simulation_can_read_from_a_pipe(follow, tmp_path):
    env, _, folder = follow
    (tmp_path / "real" / "vvp").write_text("#!/bin/sh\nread line; echo got $line\n")
    result = subprocess.run("echo words | vvp x", shell=True, env=env, cwd=folder, capture_output=True, text=True, timeout=10)
    assert result.stdout == "got words\n"


def test_the_simulation_does_not_go_on_alone(follow):
    env, simulations, folder = follow
    process = subprocess.Popen(["vvp", "term"], env=env, cwd=folder, stdout=subprocess.PIPE)
    process.stdout.readline(), process.stdout.readline()
    process.kill()
    process.communicate(timeout=10)  # this waits until the simulation has closed its output
    assert ends(simulations) == []


def test_the_real_program_can_look_for_files_next_to_itself(follow, tmp_path):
    env, _, folder = follow
    for name in "vvp", "iverilog":
        (tmp_path / "real" / name).write_text('#!/bin/sh\ncat "$(dirname "$0")/next to it"\n')
    (tmp_path / "real" / "next to it").write_text("found\n")
    for name in "vvp", "iverilog":
        assert subprocess.run([name], env=env, cwd=folder, capture_output=True, text=True).stdout == "found\n"


def test_python_in_a_folder_with_a_space(tmp_path, monkeypatch):
    place = tmp_path / "my projects"
    place.mkdir()
    (place / "python").write_text(f'#!/bin/sh\nexec {sys.executable} "$@"\n')
    for name in "python", "vvp":
        (place / name).write_text((place / "python").read_text() if name == "python" else "#!/bin/sh\necho real\n")
        (place / name).chmod(0o755)
    monkeypatch.setattr(sys, "executable", str(place / "python"))
    monkeypatch.setenv("PATH", f"{place}{os.pathsep}{os.environ['PATH']}")
    (tmp_path / "work").mkdir()
    runner = Runner(place, "d.v", "true", 1, tmp_path / "work")
    record.follow_simulations(runner, verilog.read_module("module d; endmodule"))
    result = subprocess.run(["vvp"], env=runner.environment(recorded=True), capture_output=True, text=True)
    assert (result.returncode, result.stdout, result.stderr) == (0, "real\n", "")


def compiled(path, run, scopes=""):
    """A compiled file, as Icarus writes it: the notes of our lines have the folder of the run in their names."""
    path.write_text(f'#! /usr/bin/vvp\n:ivl_version "12.0 (stable)";\n{scopes}'
                    f'    %vpi_func 2 4 "$fopen" 32, "{run}/started", "w" {{0 0 0}};\n')


def test_too_many_copies_are_not_recorded(follow):
    env, simulations, folder = follow
    scope = 'S_0x1 .scope module, "d" "d" 2 3;\n .timescale -9 -12;\n'
    (simulations.parent / "first").mkdir()
    compiled(folder / "sim.vvp", simulations.parent / "first", scope * (record.MOST_COPIES + 1))
    result = subprocess.run(["vvp", "sim.vvp"], env=env, cwd=folder, capture_output=True, text=True)
    assert result.stdout == "sim.vvp\n"  # without our word, the design does not record
    with pytest.raises(NoAnswer, match="one simulation has 501 copies of the module, and bugcheck can record at most 500"):
        record.read_run(simulations.parent / "first", simulations)


@pytest.mark.parametrize("outside", [False, True])
def test_a_simulation_leaves_a_mark_in_the_folder_of_its_run(follow, tmp_path, outside):
    env, simulations, folder = follow
    work = simulations.parent
    for name in ("bug-1", "bug-12"):  # one name is the start of the other
        (work / name / "project").mkdir(parents=True)
        place = tmp_path / f"outside-{name}" if outside else work / name / "project"
        place.mkdir(exist_ok=True)
        compiled(place / "sim.vvp", work / name)
        subprocess.run(["vvp", "sim.vvp"], env=env, cwd=place, stdout=subprocess.DEVNULL)
    marks = {name: [path.name for path in (work / name).glob("simulation-*")] for name in ("bug-1", "bug-12")}
    assert marks == {"bug-1": ["simulation-1"], "bug-12": ["simulation-2"]}


def test_simulations_get_their_own_numbers_and_know_if_they_are_alone(follow):
    env, simulations, folder = follow
    first = subprocess.Popen(["vvp", "wait"], env=env, cwd=folder, stdout=subprocess.PIPE, start_new_session=True)
    try:
        first.stdout.readline()  # now it runs
        for words in (["other"], ["other"], ["wait"]):
            again = subprocess.Popen(["vvp", *words], env=env, cwd=folder, stdout=subprocess.PIPE, start_new_session=True)
            again.stdout.readline()
            kill_group(again.pid) if words == ["wait"] else again.wait()
    finally:
        kill_group(first.pid)
    assert [about["alone"] for about in notes(simulations)] == [True, True, True, False]


# Reading the records

def make_run(tmp_path, name, simulations, ended={"code": 0, "signals": []}, place=None, **more):
    """simulations: for each one its words, and its records as {copy: lines}."""
    folder, notes = tmp_path / name, tmp_path / "simulations"
    folder.mkdir()
    notes.mkdir(exist_ok=True)
    for words, copies in simulations:
        number = 1 + len(list(notes.glob("*.json")))
        about = {"folder": place or f"{folder}/project", "words": words, "alone": True, "unit": None, "copies": len(copies), **more}
        (notes / f"{number}.json").write_text(json.dumps(about))
        (folder / f"simulation-{number}").touch()
        if ended:
            (notes / f"{number}.end").write_text(json.dumps(ended))
        for copy, lines in copies.items():
            (folder / f"record-{number}-{copy}").write_text("".join(line + "\n" for line in lines))
    return record.read_run(folder, notes)


def lines(*changes, end=100, last=None):
    return [f"{bits(at)} {values}" for at, values in changes] + ([f"end {bits(end)} {changes[-1][1] if last is None else last}"] if end is not None else [])


def compare(tmp_path, first, second):
    return record.difference(make_run(tmp_path, "first", first), make_run(tmp_path, "second", second), ["a", "b"])


def one(*changes, end=100, last=None):
    return [(["sim.vvp"], {"tb.dut": lines(*changes, end=end, last=last)})]


def test_record_has_the_value_at_the_end_of_each_moment(tmp_path):
    [[run]] = [make_run(tmp_path, "first", one((0, "x 0"), (5.5, "1 0"), (6, "1 0"), (7, "z 1"))).values()]
    assert run == {"tb.dut": Record([(0, ["x", "0"]), (5.5, ["1", "0"]), (7, ["z", "1"])], 100, None, ["z", "1"])}


def test_same_records(tmp_path):
    assert compare(tmp_path, one((0, "x z"), (5, "1 0")), one((0, "x z"), (5, "1 0"))) == ""


@pytest.mark.parametrize("other, words", [
    (one((0, "0 0"), (5, "1 1")), "b of tb.dut was 0 in one run and 1 in the other, at 5 time units of the design"),
    (one((0, "0 0"), (6, "1 0")), "a of tb.dut was 1 in one run and 0 in the other, at 5 time units of the design"),
    (one((0, "0 0"), (5, "x 0")), "a of tb.dut was 1 in one run and x in the other, at 5 time units of the design"),
    (one((0, "0 0"), (5, "1 0"), (50, "1 1")), "b of tb.dut was 0 in one run and 1 in the other, at 50 time units of the design"),
    (one((5, "1 0")), "a of tb.dut was 0 in one run and None in the other, at 0 time units of the design"),
    (one((0, "0 0"), (5, "1 0"), end=100.000001), OWN.format(100, 100.000001)),
    (one((0, "0 0"), (5, "1 0"), end=120), OWN.format(100, 120)),
    (one((0, "0 0"), (5, "1 0"), end=None), "a simulation did not end normally, so the record of tb.dut is not complete"),
    ([(["sim.vvp"], {"tb.other": lines((0, "0 0"))})], "the two runs do not have the same copies of the module"),
    ([(["sim.vvp", "+x"], {"tb.dut": lines((0, "0 0"))})], "the two runs did not start the same simulations in the same folders"),
])
def test_different_records(tmp_path, other, words):
    assert compare(tmp_path, one((0, "0 0"), (5, "1 0")), other) == words


@pytest.mark.parametrize("time, unit, words", [
    (1250.0, -9, "1,250 ns"), (3015.001, -9, "3,015.001 ns"), (12.0, -8, "120 ns"), (12.5, -10, "1,250 ps"), (0.0, -9, "0 ns"),
    (3.0, 0, "3 s"), (3.0, 2, "300 s"), (5.0, -15, "5 fs"), (1e16, -12, "10,000,000,000,000,000 ps"),
    (1250.0, None, "1250 time units of the design"),
])
def test_time_with_its_unit(time, unit, words):
    assert record.show_time(time, unit) == words


def test_runs_with_different_units_are_never_compared(tmp_path):
    runs = make_run(tmp_path, "first", one((0, "0 0")), unit=-9), make_run(tmp_path, "second", one((0, "0 0")), unit=-12)
    assert record.difference(*runs, ["a", "b"]) == "the two runs count the time of tb.dut in different units"


def test_the_last_moment_is_only_a_warning(tmp_path):
    # The lines of that moment may be missing. The values at the end are always there.
    at_the_end = "b of tb.dut was 0 in one run and x in the other when the simulation ended"
    assert compare(tmp_path, one((0, "0 0"), last="0 0"), one((0, "0 0"), last="0 x")) == at_the_end
    (tmp_path / "b").mkdir()
    assert compare(tmp_path / "b", one((0, "0 0"), (100, "0 1"), last="0 1"), one((0, "0 0"), last="0 1")) == ""


def test_without_simulated_time_there_is_nothing_to_compare(tmp_path):
    assert "took no simulated time" in compare(tmp_path, one((0, "0 0"), end=0), one((0, "0 0"), end=0))


@pytest.mark.parametrize("ended", [None, {"code": 0, "signals": ["SIGTERM"]}, {"code": -11, "signals": []}])
def test_a_stopped_simulation_is_never_complete(tmp_path, ended):
    run = make_run(tmp_path, "first", one((0, "0 0")), ended)
    assert "did not end normally" in record.difference(run, run, ["a", "b"])


@pytest.mark.parametrize("backwards", [False, True])
@pytest.mark.parametrize("end, words", [(None, "a simulation did not end normally, so the record of tb.one is not complete"),
                                        (100, "a of tb.one was 0 in one run and 1 in the other, at 0 time units of the design")])
def test_the_disk_does_not_choose_the_words(tmp_path, monkeypatch, backwards, end, words):
    """The disk lists files in any order. Before, the message named tb.two one time, and tb.one normally."""
    glob = Path.glob
    monkeypatch.setattr(Path, "glob", lambda path, pattern: iter(sorted(glob(path, pattern), reverse=backwards)))
    copies = [{name: lines((0, values), end=end) for name in ("tb.one", "tb.two", "tb.three")} for values in ("0 0", "1 0")]
    first, second = (make_run(tmp_path, name, [(["sim.vvp"], each)]) for name, each in zip(("first", "second"), copies))
    assert record.difference(first, second, ["a", "b"]) == words
    text, _ = record.report("d.v", verilog.read_module("module d(output a, output b); endmodule"), first, second)
    assert re.findall(r"simulation 1, (\S+):", text) == ["tb.one", "tb.three", "tb.two"]


@pytest.mark.parametrize("copies", [0, 2])
def test_a_lost_record_is_never_forgotten(tmp_path, copies):
    with pytest.raises(NoAnswer, match=f"has {copies} copies of the module, but bugcheck has a record of 1"):
        make_run(tmp_path, "first", one((0, "0 0")), copies=copies)


def test_a_simulation_of_another_run_does_not_matter(tmp_path):
    make_run(tmp_path, "first", one((0, "0 0")))
    (tmp_path / "simulations" / "9.json").write_text(json.dumps(
        {"folder": f"{tmp_path}/good/project", "words": [], "alone": True, "unit": None, "copies": 900}))
    assert len(record.read_run(tmp_path / "first", tmp_path / "simulations")) == 1


def test_a_simulation_outside_of_the_copy_counts(tmp_path):
    # pytest's tmp_path and "mktemp -d" are such folders
    runs = (make_run(tmp_path, name, one((0, "0 0"), (5, value)), place="/tmp/pytest-1/test_d0")
            for name, value in (("first", "1 0"), ("second", "1 1")))
    assert record.difference(*runs, ["a", "b"]).startswith("b of tb.dut was 0 in one run and 1 in the other")


def test_a_run_without_a_simulation_is_never_the_same(tmp_path):
    with pytest.raises(NoAnswer, match="bugcheck has no record of a simulation"):
        make_run(tmp_path, "first", [])


def test_a_record_without_its_simulation_is_never_forgotten(tmp_path):
    make_run(tmp_path, "first", one((0, "0 0")))
    (tmp_path / "first" / "record-7-tb.dut").write_text("")
    with pytest.raises(NoAnswer, match="bugcheck has records, but does not know their simulation"):
        record.read_run(tmp_path / "first", tmp_path / "simulations")


def test_a_simulation_that_was_stopped_before_its_first_record(tmp_path):
    runs = one((0, "0 0")) + [(["other.vvp"], {})]
    assert len(make_run(tmp_path, "without", runs)) == 1  # the module is not in the second one
    (tmp_path / "with").mkdir()
    for ended in ({"code": -9, "signals": []}, None):
        shutil.rmtree(tmp_path / "with")
        with pytest.raises(NoAnswer, match="ended before bugcheck could record its outputs"):
            make_run(tmp_path, "with", [(["other.vvp"], {})], ended, copies=1)


def test_a_repeated_run_forgets_its_first_try(tmp_path):
    make_run(tmp_path, "first", one((0, "0 0")))
    shutil.rmtree(tmp_path / "first")  # the runner does this before it runs the same copy again
    assert len(make_run(tmp_path, "first", one((0, "0 0")))) == 1


@pytest.mark.parametrize("name", ["both", "\\both "])
def test_without_every_output_the_answer_is_not_same(tmp_path, name):
    module = verilog.read_module(f"module d(input clk, output a, output b, inout {name}); endmodule")
    run = make_run(tmp_path, "first", one((0, "0 0")))
    text, code = record.report("d.v", module, run, run)
    assert code == 2 and "CAN'T TELL: the recorded outputs are the same, but bugcheck cannot record every output." in text


def test_a_line_that_was_cut_off_does_not_count(tmp_path):
    file = tmp_path / "record"
    file.write_text(f"{bits(0)} 0 0\n{bits(5)} 1")
    assert record.read_record(file) == Record([(0, ["0", "0"])], None)
    file.write_text("")
    assert record.read_record(file) == Record([], None)


def test_equal_commands_belong_together_by_their_order(tmp_path):
    def run(*values):
        return [(["sim.vvp"], {"tb.dut": lines((0, value))}) for value in values]
    assert compare(tmp_path, run("0 0", "1 1"), run("0 0", "1 1")) == ""
    (tmp_path / "b").mkdir()
    assert compare(tmp_path / "b", run("0 0", "1 1"), run("1 1", "0 0")).startswith("in simulation 1, a of tb.dut was 0")


@pytest.mark.parametrize("values, certain", [(("0 0", "1 1"), False), (("0 0", "0 0"), True), (("0 0",), True)])
def test_a_pair_that_is_only_known_by_its_order(tmp_path, values, certain):
    # The same command runs several times in one folder. If the records are different, the order could be a mistake.
    module = verilog.read_module("module d(input clk, output a, output b); endmodule")
    runs = [make_run(tmp_path, name, [(["sim.vvp"], {"tb.dut": lines((0, value))}) for value in values])
            for name in ("first", "second")]
    assert len(record.uncertain(runs[0])) == (0 if certain else 2)
    text, code = record.report("d.v", module, *runs)
    assert code == 0 and ("NOT CERTAIN: simulations 1, 2 have the same command and folder" in text) != certain


def test_only_the_simulations_with_the_same_command_are_uncertain(tmp_path):
    module = verilog.read_module("module d(input clk, output a, output b); endmodule")
    other = (["other.vvp"], {"tb.dut": lines((0, "1 0"))})
    same = [(["sim.vvp"], {"tb.dut": lines((0, value))}) for value in ("0 0", "1 1")]
    # The two runs start them in another order, so the numbers of one run mean nothing in the other
    first, second = make_run(tmp_path, "first", [*same, other]), make_run(tmp_path, "second", [other, *same])
    assert {(words[1:], place) for words, place in record.uncertain(first)} == {(("sim.vvp",), 1), (("sim.vvp",), 2)}
    assert record.uncertain(first) == record.uncertain(second)
    text, _ = record.report("d.v", module, first, second)
    assert "NOT CERTAIN: simulations 1, 2 have" in text and "SAME" in text


def test_the_private_folder_does_not_make_two_simulations_different(tmp_path):
    def run(name):
        return [([f"{tmp_path}/{name}/project/sim.vvp"], {"tb.dut": lines((0, "0 0"))})]
    assert compare(tmp_path, run("first"), run("second")) == ""


@pytest.mark.parametrize("note, words", [
    (record.OTHER_SIMULATOR, "another simulator than Icarus Verilog"), (record.NOT_FOLLOWED, "could not follow"),
    (record.NOT_OPENED, "could not be written"),
])
def test_notes_that_mean_no_answer(tmp_path, note, words):
    (tmp_path / note).write_text("")
    with pytest.raises(NoAnswer, match=words):
        record.read_run(tmp_path, tmp_path)


def test_equal_simulations_at_the_same_time_cannot_be_told_apart(tmp_path):
    with pytest.raises(NoAnswer, match="at the same time"):
        make_run(tmp_path, "first", one((0, "0 0")), alone=False)


# The lines in the design

def test_the_design_is_only_looked_at(tmp_path):
    text = (FIFO / "rtl" / "fifo.v").read_text()
    module = verilog.read_module(text)
    new = record.add_recording(text, module, module.outputs, tmp_path)
    start = next(i for i in range(len(text)) if text[i] != new[i])
    added = len(new) - len(text)
    assert new[:start] + new[start + added:] == text and new.count("\n") == text.count("\n")
    lines = new[start:start + added]
    for output in module.outputs:
        assert not re.search(rf"(assign\s+|[;)]\s*){output.name}\s*<?=[^=]", lines)
    assert [each.name for each in verilog.read_module(new).outputs] == [each.name for each in module.outputs]


# The command

@pytest.mark.parametrize("file, words", [
    ("rtl/none.v", "there is no file rtl/none.v"), ("../fifo/rtl/fifo.v", "--file must be a path inside the project folder"),
])
def test_wrong_file(file, words, capsys):
    with pytest.raises(SystemExit) as end:
        record.main(["--project", str(FIFO), "--file", file, "--test", "true"])
    assert end.value.code == 2 and words in capsys.readouterr().err


def test_stopping_it_leaves_nothing_behind(tmp_path):
    (tmp_path / "temp").mkdir()
    command = [sys.executable, "-m", "bugcheck.record", "--project", FIFO, "--file", "rtl/fifo.v",
               "--test", f"echo $$ >> {tmp_path}/running; sleep 60"]
    process = subprocess.Popen(command, env={**os.environ, "TMPDIR": str(tmp_path / "temp")}, stderr=subprocess.PIPE)
    limit = time.monotonic() + 20
    while not (tmp_path / "running").exists() and time.monotonic() < limit:
        time.sleep(0.05)
    process.send_signal(signal.SIGINT)
    assert process.wait(20) == 130 and b"Stopped." in process.stderr.read()
    assert list((tmp_path / "temp").iterdir()) == []
    for pid in (tmp_path / "running").read_text().split():
        assert not Path("/proc", pid).exists()
