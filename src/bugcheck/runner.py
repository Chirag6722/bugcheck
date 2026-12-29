"""Runs a project's own tests on a private copy with one file replaced."""

import contextlib
import errno
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from bugcheck.verilog import either

# Old builds and old results must not be copied: they are about the good design.
NOT_COPIED = shutil.ignore_patterns(
    ".git", ".venv", "venv", ".tox", "node_modules", "__pycache__", ".pytest_cache", "sim_build", "obj_dir",
    "*results*.xml",
    ".#*"  # Emacs makes such a link while somebody edits a file, and removes it when they save
)
# Other usual names of old builds. A file with such a name is still copied if git knows it.
OLD_BUILDS = shutil.ignore_patterns(
    "*.vvp", "*.o", "*.a", "*.so", "a.out", "work", "simv*", "csrc", "xsim.dir", "INCA_libs", "xcelium.d"
)
DESIGN_FILES = {".v", ".sv", ".vh", ".svh", ".vhd", ".vhdl"}

ERROR_WORDS = "error|fail|mismatch|wrong|incorrect|unexpected|time.?out|timed out"
# In these files such a word is no message of a test: waves, code and build files.
NO_MESSAGES = {".vcd", ".fst", ".lxt", ".lxt2", ".ghw", ".fsdb", ".vpd", ".wlf", ".c", ".cc", ".cpp", ".h", ".hpp", ".py", ".mk",
               ".d", *DESIGN_FILES}
VERILATOR_LIST = "__verFiles.dat"  # a build file: all files of the project, with a number and a time that differ in each copy
TOO_BIG = 50_000_000  # bytes. Such a file is not read

# On GitHub these name files, and later steps and the public page show what is written there.
GITHUB_FILES = ("GITHUB_STEP_SUMMARY", "GITHUB_ENV", "GITHUB_PATH", "GITHUB_OUTPUT", "GITHUB_STATE", "GITHUB_ARTIFACTS")

# These two name the folder of the project, and the folder around it.
GITHUB_PLACES = ("GITHUB_WORKSPACE", "RUNNER_WORKSPACE")

# No tool can read a file that starts like this.
DELIBERATE_ERROR = ") this is a deliberate error from bugcheck (\n"


TRIES, PAUSE = 3, 1  # how often bugcheck copies a project that changes, and seconds to wait in between
MOUNTS = "/proc/self/mountinfo"  # Linux's list of all mounts


def may_have_mount(folder):
    """If there is a mount in the folder, or if we cannot know that.

    A mount shows a folder at a second place. The files behind it are not ours.
    """
    place = os.path.realpath(folder)
    try:
        if sys.platform != "linux":  # no list there, but a mount is on another device
            device = os.lstat(place).st_dev
            return any(os.lstat(inside).st_dev != device for inside, _, _ in os.walk(place))
        ours = os.fsencode(place)
        with open(MOUNTS, "rb") as mounts:  # in bytes, because a name can have any letter. Some are written as a number
            paths = [re.sub(rb"\\([0-7]{3})", lambda code: bytes([int(code[1], 8)]), line.split(b" ")[4]) for line in mounts]
        return any(path == ours or path.startswith(ours + b"/") for path in paths)
    except FileNotFoundError:
        return os.path.lexists(place)  # without the folder there is no mount in it
    except (OSError, IndexError):
        return True


def remove(folder):
    """Removes one of our own folders. Returns if it is really gone.

    This is the only place that may remove a folder: a test can leave a mount in its copy, for example if it was stopped,
    and then we would delete the user's files behind it.
    """
    if not may_have_mount(folder):
        shutil.rmtree(folder, ignore_errors=True)
    return not os.path.lexists(folder)


class CopyError(Exception):
    """The file cannot be replaced without touching the original project."""


class LinkError(CopyError):
    """A link in the project leads the tests out of our copy, to a place where they could change something."""


def open_place(path):
    """The first place behind a path where the tests could write, or None. The path must not go through a link any more.

    A closed folder can have an open one deeper inside, or a link to one. So this looks at everything in there.
    """
    seen, todo = set(), [path]
    while todo:
        place = todo.pop()
        if place in seen:
            continue
        seen.add(place)
        if not os.path.lexists(place):  # the tests could make it in the nearest folder that is there
            while not os.path.lexists(place):
                place = os.path.dirname(place)
            if os.access(place, os.W_OK):
                return place
            continue
        try:
            kind = os.lstat(place).st_mode
        except FileNotFoundError:
            continue  # something removed it just now
        if not stat.S_ISREG(kind) and not stat.S_ISDIR(kind):
            continue  # for example /dev/null, or a link that leads to itself
        if os.access(place, os.W_OK):
            return place
        if stat.S_ISDIR(kind) and os.access(place, os.X_OK):
            try:
                names = os.listdir(place)
            except PermissionError:
                return place  # the tests may use what is in there, and we cannot see it
            for name in names:
                inside = os.path.join(place, name)
                todo.append(os.path.realpath(inside) if os.path.islink(inside) else inside)
    return None


def links_in(folder):
    """All links in a folder, and what is written in each. This follows none of them."""
    paths = (Path(place, name) for place, folders, files in os.walk(folder) for name in folders + files)
    return {path.relative_to(folder): os.readlink(path) for path in paths if path.is_symlink()}


def in_files(line):
    """A line of a file, without what is different in each run: decimal numbers, dates, times of day and very long numbers.

    All other numbers stay, or "0 errors" and "5 errors" would be the same.
    """
    line = re.sub(r"\d{4}-\d\d-\d\d|\d?\d:\d\d(:\d\d(\.\d+)?)?", "#", " ".join(line.split()))
    return re.sub(r"\d+\.\d+|\d{10,}", "#", line)


def read_messages(copy, start, design):
    """Lines that look like an error, in the files that are new or changed since the start copy: {line, by in_files(): (file, line)}.

    Also returns the files that are too big to read. The design file does not count, because we changed it ourselves. If a
    run writes a file again with the same content, that counts as changed: its lines must be known as usual.
    """
    found, too_big = {}, []
    for place, folders, names in os.walk(copy):
        folders[:] = sorted(set(folders) - {".git"})
        for path in (Path(place, name) for name in sorted(names)):
            name = path.relative_to(copy)
            with contextlib.suppress(OSError):  # the tests can make it unreadable
                now = path.lstat()
                if (not stat.S_ISREG(now.st_mode) or path.suffix.lower() in NO_MESSAGES or path.name.endswith(VERILATOR_LIST)
                        or name == Path(design or "")):
                    continue
                with contextlib.suppress(OSError):  # it was not there
                    before = (start / name).lstat()
                    if (now.st_size, now.st_mtime_ns) == (before.st_size, before.st_mtime_ns):
                        continue
                with open(path, "rb") as file:
                    begin = file.read(8192)
                if (re.search(rb"[\0-\x08\x0e-\x1a]", begin) or b":ivl_version" in begin  # a program. Icarus makes one of text
                        or begin.lstrip().startswith((b"$date", b"$version", b"$timescale"))):
                    continue
                if now.st_size > TOO_BIG:
                    too_big.append(str(name))
                    continue
                for line in path.read_text(errors="replace").replace(str(copy.parent), "").splitlines():
                    if re.search(ERROR_WORDS, line, re.I) and "bugcheck__" not in line:
                        found.setdefault(in_files(line), (str(name), line.strip()))
    return found, too_big


@dataclass
class Result:
    passed: bool  # the test command ended without an error, and no results file reports a failure
    stuck: bool  # our clock in the design stopped a simulation in which something was still moving
    notes: set  # names of the files that our edited design wrote, for example "started"
    seconds: float
    clock: int  # simulated time a good run reached, in the design's own time unit. 0 if that is not known
    log: str  # without the name of the private folder, so that logs can be compared
    design: bytes = b""  # how the file began after the run. The tests may have written it themselves
    too_slow: bool = False  # the real time ran out. The tests can be stuck, or the computer was only slow
    messages: dict = field(default_factory=dict)  # if it passed: what read_messages() found
    too_big: list = field(default_factory=list)


# The good run prints this if it cannot write a note.
LOST_NOTE = "bugcheck cannot write a note"
MOST_FILES = 1100  # Linux usually allows 1,024 open files
# After so many notes the clock is at 1,900,000,000,000,000. No real test gets there. So nothing but our own clock was
# left to do, and without it the simulation would have ended by itself. If the design has no time unit but the bench has
# one, the simulator counts up to 10^12 steps for each unit. Then the time gets too big and starts again at 0. In a wave
# file it jumps back, but the clock still stops.
MOST_CLOCK_NOTES = 350


def create(folder, name, number="", lost=""):
    """Returns the Verilog that declares a variable, and the Verilog that creates an empty file.

    Every note is an empty file, because a full disk can lose the text in a file without an error. With a number, its
    value is a part of the name. No file stays open: a design can have more copies of the module than files can be open.
    lost is what to do if the file cannot be created.
    """
    path = f"{folder}/{name}".replace("\\", "\\\\").replace('"', '\\"')
    file = "bugcheck__file_" + name.replace("-", "_")
    place = f'$sformatf("{path.replace("%", "%%")}-%0d", {number})' if number else f'"{path}"'
    # Two steps, because Verilator 5.020 cannot build $fclose($fopen(...)).
    return (f" integer {file};", f'{file} = $fopen({place}, "w"); ' + f"if ({file} == 0) {lost} else " * bool(lost)
            + f"$fclose({file});")


def stop_simulation():
    """Verilog that ends the simulation with an error, because a note cannot be written.

    The message comes in two parts. Some tools show a line of the design, and that must not look like a lost note.
    """
    known = LOST_NOTE.split(" ", 1)
    return f'$fatal(1, "{known[0]} %s", "{known[1]}");'


def task_note_lost(folder):
    """Verilog for the good run: a task like stop_simulation, but it first notes this, because the test command can hide
    the error.

    If too many files are open, no other file can be created. So this closes files of the design until it works. The
    simulation ends here anyway. Nothing of this runs as long as no note is lost.
    """
    declare, write = create(folder, "lost")
    file, open_file = declare.split()[1].rstrip(";"), write.split(";")[0]
    # The first file that a design opens has the number 3, and the highest bit is always set
    return (f"{declare} integer bugcheck__open; task bugcheck__note_lost; begin {file} = 0;"
            f" for (bugcheck__open = 3; {file} == 0 && bugcheck__open < {MOST_FILES}; bugcheck__open = bugcheck__open + 1)"
            f" begin {file} = 32'h80000000 + bugcheck__open; $fclose({file}); {open_file}; end {stop_simulation()} end endtask")


def note(folder, name, condition, lost="", first=""):
    """Verilog that creates an empty file as soon as the condition is true. "first" comes before that, but not in Verilator."""
    declare, write = create(folder, name, lost=lost)
    seen = "bugcheck__seen_" + name.replace("-", "_")
    return declare + either(
        f"reg {seen}; initial {seen} = 0; always @* if (!{seen} && {condition}) begin {seen} = 1; {write} end",
        f"initial begin {first}wait ({condition}) {write} end")


def note_start(folder):
    declare, write = create(folder, "started")
    return f"{declare} initial begin {write} end"


def note_unknown(folder, name, output, lost=""):
    """Verilog that notes that some bits of the output had a value and others had none (X or Z), at the same moment.

    Icarus writes it even if the tests stop the simulation in that moment. The #0 is for the first moment, in which the parts
    of a wire can still arrive one after another. Verilator does not know X.
    """
    signal = f"{output.inner} "
    some = f"(^{signal}) === 1'bx && ((|{signal}) === 1'b1 || (&{signal}) === 1'b0)"
    return either("", note(folder, name, some, lost, "#0; "))


def watch_good_run(folder, outputs):
    """Verilog that notes that the simulation began, how far its clock got, and which outputs had a 1, a 0 or unknown bits.

    It also notes if a bit of an output was released (Z): something outside, such as a pull-up, can then make a value that
    we do not see in here. Only Z changes in "z | z", because that is X. The #0 is for the first moment, in which a wire
    can still be without a value. Verilator does not know Z.

    Without a note, bugcheck would think that the output never had a 1, or that the run was short. That could hide a gap,
    so every note must be written.

    The $finish never runs. It stands here because the broken copies have one: if the test command also looks for such a word
    in the design, it must fail here already. Else each break would look noticed.

    Some benches have no $finish, and end when nothing is left to do. Our clock must not keep them alive, so it stops.
    """
    code, lost = note_start(folder) + task_note_lost(folder), "bugcheck__note_lost;"
    for number, output in enumerate(outputs):
        code += note(folder, f"has-1-{number}", f"((|{output.inner} ) === 1'b1)", lost)
        code += note(folder, f"has-0-{number}", f"((&{output.inner} ) === 1'b0)", lost)
        declare, write = create(folder, f"released-{number}", lost=lost)
        released = f"({output.inner} | {output.inner} ) !== {output.inner} "
        code += either("", f"{declare} initial begin #0; wait ({released}) {write} end")
        code += note_unknown(folder, f"unknown-{number}", output, lost)
    declare, write = create(folder, "clock", "$time", lost)
    declare_idle, write_idle = create(folder, "idle", lost=lost)
    return code + either("", (
        f" initial if (0) $finish;{declare}{declare_idle} reg [63:0] bugcheck__wait; initial begin bugcheck__wait = 1;"
        f" repeat ({MOST_CLOCK_NOTES}) begin #(bugcheck__wait) {write} bugcheck__wait = $time / 10 + 1; end"
        f" {write_idle} end"))


def watch_broken_run(folder, module, output, limit):
    """Verilog that notes that the simulation began, that a bit was 0 instead of 1 or 1 instead of 0, and unknown bits.

    It also ends the simulation after the given simulated time, but only if something is still moving: it waits for the
    next change of a port. That time does not depend on how busy the computer is, so a stuck test gets the same answer
    on every run. Waiting for a change keeps nothing alive. So if nothing is left to do, the simulation ends by itself. But
    the time until the limit does keep it alive, so it ends later than without us. The note "late" tells that. Such a run
    must not decide anything, if nothing else stopped it: only a run with limit 0 ends as without us.

    Without this end, only the real time limit stops a stuck test, and then there is no answer. That is so with Verilator,
    which may not know simulated time, and with limit 0, if the length of a good run is not known.

    If "started" or "wrong" cannot be written, the simulation goes on: an error would look as if the tests noticed the
    break. Without the note, the answer is "can't tell". But a test that reaches the limit is stuck, and that counts as
    noticed. So there an error is right.
    """
    code = note_start(folder) + note(folder, "wrong", f"((|({output.name} ^ {output.inner} )) === 1'b1)")
    code += note_unknown(folder, "unknown", output)
    # The right value of the broken output, because the wrong one can stand still
    ports = module.inputs + [output.inner if each is output else each.name for each in module.outputs if not each.problem]
    return code + stop_late(folder, ports, limit)


def stop_late(folder, ports, limit):
    """Verilog that ends the simulation at the next change of a port after the limit. Nothing for limit 0."""
    if not limit:
        return ""
    declare, write = create(folder, "limit", lost=stop_simulation())
    declare_late, write_late = create(folder, "late")
    change = f"@({' or '.join(ports)} );"  # a space ends a name such as "\a+b"
    return either("", f"{declare}{declare_late} initial begin #(64'd{limit}) {write_late} {change}"
                      f" while ($time <= 64'd{limit}) {change} {write} $finish; end")


@contextlib.contextmanager
def opened(folder):
    """The project can have a folder that nobody may write in. This opens our copy of it for a moment."""
    mode = folder.stat().st_mode
    folder.chmod(mode | stat.S_IWUSR)
    try:
        yield
    finally:
        folder.chmod(mode)


def git_files(project, *which):
    """The files that "git ls-files" lists, and their folders. Empty if the project is not in git."""
    try:
        listed = subprocess.run(["git", "ls-files", "-z", *which], cwd=project, capture_output=True)
    except FileNotFoundError:  # git is not installed
        return set()
    names = map(Path, os.fsdecode(listed.stdout).split("\0")[:-1])
    return {place for name in names for place in (name, *name.parents)}


def git_lock(project):
    """The file that git makes while it changes the files, or None. git can pause in the middle, for example for a big file."""
    try:
        said = subprocess.run(["git", "rev-parse", "--git-path", "index.lock"], cwd=project, capture_output=True)
    except FileNotFoundError:
        return None
    lock = Path(project, os.fsdecode(said.stdout).removesuffix("\n"))
    return lock if said.returncode == 0 and lock.exists() else None


def seeds(seed):
    """How the tests get their random seed: cocotb reads one of these two names."""
    return {"RANDOM_SEED": str(seed), "COCOTB_RANDOM_SEED": str(seed)}


class Runner:
    def __init__(self, project, file, command, seed, work, jobs=1, keep=True):
        self.project, self.file, self.command, self.work = Path(project), file, command, Path(work)
        self.jobs = jobs  # how many copies may run at the same time
        self.keep = keep  # if not, each copy is removed after its run. A big project would fill the disk
        self.known, self.new = set(), set()  # what git knows, and what it neither knows nor ignores
        self.clean = True  # leave out what is probably an old build
        self.left_out = set()
        self.not_sure = set()  # copied, but git does not know them, so one could still be an old build
        self.also = lambda: None  # tells more about the project, for example its version
        self.told = None  # what it told when the start copy was made
        self.seed = seed
        self.env = {**os.environ, **seeds(seed), "PYTHONHASHSEED": "0"}
        self.usual_in_files = set()  # the lines that good runs print or write into files, by in_files()
        self.not_read = set()  # files that are too big, and the user knows it
        self.recorder = None  # a folder with bugcheck's own "vvp". Only runs that ask for it use that
        self.starts = {}  # for each value of clean: the start copy
        self.start_place = self.work  # better a folder of its own: a test can search in the folders around it
        self.start_lock = threading.Lock()
        self.running = set()
        self.lock = threading.RLock()  # a second Ctrl+C may arrive while stop() holds it
        self.stopped = False

    def folder(self, name):
        return self.work / name

    def environment(self, recorded=False):
        """A new one for each run: a plain run and a recorded one can go at the same time."""
        if not recorded:
            return dict(self.env)
        return {**self.env, "PATH": f"{self.recorder}{os.pathsep}{self.env.get('PATH', os.defpath)}"}

    def leave_out(self, place, names):
        """The names in a folder of the project that are not copied."""
        never, here = NOT_COPIED(place, names), Path(place).relative_to(self.project)
        unknown = {name for name in names if here / name not in self.known} - never
        old = set()
        if self.clean:
            ignored = {name for name in unknown if self.known and here / name not in self.new}
            old = ignored | OLD_BUILDS(place, unknown)
        self.left_out.update(str(here / name) for name in old)
        self.not_sure.update(str(here / name) for name in unknown - old
                             if Path(place, name).is_symlink() or not Path(place, name).is_dir())
        return never | old

    def look(self):
        """What the project is now: size, times and place of each file that is copied, all links, and what git says."""
        self.known = git_files(self.project, "--recurse-submodules")
        self.new = git_files(self.project, "--others", "--exclude-standard")
        self.left_out, self.not_sure = set(), set()
        seen, todo = {"the files that git knows": self.known, "the files that are new for git": self.new,
                      "the version in git": self.also()}, [Path(self.project)]
        while todo:
            place = todo.pop()
            names = os.listdir(place)
            for path in (place / name for name in set(names) - self.leave_out(place, names)):
                name, info = str(path.relative_to(self.project)), os.lstat(path)
                if stat.S_ISLNK(info.st_mode):
                    seen[name] = os.readlink(path), os.path.realpath(path)
                elif stat.S_ISDIR(info.st_mode):
                    seen[name] = info.st_ino
                    todo.append(path)
                else:
                    seen[name] = info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns
        if self.has_design():  # it can be behind a link, or git ignores it
            info = os.stat(self.project / self.file)
            seen["the design file"] = info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns
        return seen

    def has_design(self):
        return bool(self.file) and (self.project / self.file).is_file()

    def start_copy(self):
        """The one copy of the project. Everything else comes from it, so the user can edit the project during the run.

        No test runs in it. It is used only when it is complete. The second try, with everything, has its own one.
        """
        with self.start_lock:  # two jobs can ask at the same time
            if self.clean not in self.starts:
                if not self.keep:
                    for old in self.starts.values():
                        remove(old)
                with full_disk_is_no_crash(self.work):
                    self.starts[self.clean] = self.copy_project("start" if self.clean else "start-with-everything")
            return self.starts[self.clean]

    def copy_project(self, name):
        """Copies the project. If it changed in the meantime, the copy can be a mix, for example of two git branches."""
        for number in range(1, TRIES + 1):
            if self.stopped:
                raise KeyboardInterrupt
            if number > 1:
                time.sleep(PAUSE * (number - 1))
            self.start_place.mkdir(parents=True, exist_ok=True)
            folder = Path(tempfile.mkdtemp(prefix=f"{name}-", dir=self.start_place))
            before, after, problem, lock = None, None, None, git_lock(self.project)
            try:
                before = self.look()
                time.sleep(0.02)  # a change right after the look could get the same time as the change before it
                links = {name: about for name, about in before.items() if type(about) is tuple and len(about) == 2}
                self.check_links(links)
                shutil.copytree(self.project, folder / "project", symlinks=True, ignore=self.leave_out,
                                copy_function=shutil.copy2)
                if self.has_design():
                    shutil.copy2(self.project / self.file, folder / "design")
            except OSError as error:
                if is_full(error) or before is None and not isinstance(error, (FileNotFoundError, NotADirectoryError)):
                    raise
                problem = error
            with contextlib.suppress(FileNotFoundError, NotADirectoryError):  # a change just now
                after = self.look()
            lock = git_lock(self.project) or lock  # it was there before or after the copy
            if before == after and before is not None and not lock:
                if problem:
                    raise problem
                self.told = before["the version in git"]
                if links_in(folder / "project") == {Path(name): text for name, (text, _) in links.items()}:
                    self.lead_into(folder, links)
                    return folder
            remove(folder)  # what is left stops nothing
        if lock:
            raise CopyError(f"git is changing your project just now, or a crash of git left the file {lock} there. Please wait "
                            "until git is ready, or remove this file if no git runs, and start again")
        before, after = before or {}, after or {}
        changed = sorted(name for name in {*before, *after} if before.get(name) != after.get(name))
        raise CopyError(f"the project changed each time while bugcheck copied it, {TRIES} times"
                        + f". Look at {changed[0]}" * bool(changed) + ". Please wait until nothing writes there, and start again")

    def check_links(self, links):
        """Stops if a link leads to a place of the user."""
        project = os.path.realpath(self.project)
        for link, (_, target) in links.items():
            if Path(target).is_relative_to(project) or link == os.path.normpath(self.file or ""):
                continue
            if Path(project).is_relative_to(target):
                why = "your project is in there, so your tests in our copy could use the real project"
            elif there := open_place(target):
                why = f"your tests in our copy would write there ({there})"
            else:
                continue
            git = "take the link out of git and let git ignore it, " if self.clean and self.known else ""
            raise LinkError(f"the link {link} leads to {target}, outside the project, and {why}. Put a real folder "
                            f"or file in its place, {git}or give the folder that holds both as the project")

    def lead_into(self, folder, links):
        """A link to a place in the project leads to the same place in the copy. All others lead straight to where we looked."""
        project, copy = os.path.realpath(self.project), os.path.realpath(folder / "project")
        for link, (text, target) in links.items():
            path, inside = Path(copy, link), Path(target).is_relative_to(project)
            wanted = os.path.normpath(os.path.join(copy, os.path.relpath(target, project))) if inside else target
            if not inside and link == os.path.normpath(self.file or ""):  # the design file must be our own
                with opened(path.parent):
                    path.unlink()
                    shutil.copy2(folder / "design", path)
            elif os.path.realpath(path) != wanted or not inside and text != wanted:  # not through a link outside
                with opened(path.parent):
                    path.unlink()
                    path.symlink_to(os.path.relpath(wanted, path.parent) if inside else wanted)

    def linked_to(self):
        """If the design file is a link to another file in the project: the name of that file."""
        copy = self.start_copy() / "project"
        link = copy / self.file
        return os.path.relpath(os.path.realpath(link), os.path.realpath(copy)) if link.is_symlink() else ""

    def design(self):
        """The text of the design file in the start copy."""
        design = self.start_copy() / "design"
        if not design.exists():
            raise CopyError(f"there is no file {self.file} in the project any more")
        with open(design, encoding="utf-8", errors="surrogateescape", newline="") as file:
            return file.read()

    def run(self, name, text=None, seconds=None, error_everywhere=False, recorded=False, seed=None):
        """Copies the start copy, puts text in place of the file, and runs the tests there.

        With error_everywhere=True, no tool can read any design file in the copy. With recorded=True, the tests use our "vvp".
        That can disturb them a little, so a run that shall say something about the user's tests alone must not use it.
        seed: a random seed for this run alone. All others get the one of the user.
        """
        with full_disk_is_no_crash(self.work):
            result = self.run_copy(name, text, seconds, error_everywhere, recorded, seed)
        if not self.keep:
            remove(self.folder(name))  # what is left stops nothing
        return result

    def run_copy(self, name, text, seconds, error_everywhere, recorded, seed):
        if self.stopped:
            raise KeyboardInterrupt
        folder = self.folder(name)
        copy = folder / "project"
        start = self.start_copy()

        def copy_file(source, target):
            if error_everywhere and Path(source).suffix.lower() in DESIGN_FILES:
                Path(target).write_text(DELIBERATE_ERROR)
            else:
                shutil.copy2(source, target)

        if not remove(folder):  # from an earlier run with the same name. This run must not write in there
            try:
                folder.rename(folder.with_name(f"{name}-left-{time.monotonic_ns()}"))
            except OSError as error:
                raise CopyError(f"the tests left something in {folder} that bugcheck can neither remove nor move "
                                f"({error.strerror})") from None
        shutil.copytree(start / "project", copy, symlinks=True, copy_function=copy_file)
        if text is not None:
            target = copy / self.file
            if not target.parent.resolve().is_relative_to(copy.resolve()):
                raise CopyError(f"{self.file} is reached through a link that leaves the project")
            target.parent.mkdir(parents=True, exist_ok=True)  # git may not know this file yet
            with opened(target.parent):
                target.unlink(missing_ok=True)  # if it is a link, this removes the link and not the original
                target.write_text(text, encoding="utf-8", errors="surrogateescape", newline="")

        env = self.environment(recorded)
        if seed is not None:
            env.update(seeds(seed))
        (folder / "github").mkdir()
        for name in GITHUB_FILES:
            if name in env:
                env[name] = str(folder / "github" / name)
                Path(env[name]).touch()
        if env.get("GITHUB_WORKSPACE") and Path(env["GITHUB_WORKSPACE"]).resolve() == Path(self.project).resolve():
            # With the real place, the tests could read the good design there
            env.update({name: str(place) for name, place in zip(GITHUB_PLACES, (copy, folder)) if name in env})

        began, passed, too_slow = time.monotonic(), False, False
        with open(folder / "log", "wb") as log:
            with self.lock:
                if self.stopped:
                    raise KeyboardInterrupt
                process = subprocess.Popen(self.command, shell=True, cwd=copy, env=env,
                                           stdin=subprocess.DEVNULL, stdout=log,
                                           stderr=subprocess.STDOUT, start_new_session=True)
                self.running.add(process.pid)
            try:
                passed = process.wait(timeout=seconds) == 0
            except subprocess.TimeoutExpired:
                too_slow = True
            finally:
                kill_group(process.pid)  # also ends a simulator that the tests left behind
                process.wait()
                with self.lock:
                    self.running.discard(process.pid)
        if self.stopped:  # we killed these tests ourselves, so their result means nothing
            raise KeyboardInterrupt
        said = (folder / "log").read_text(errors="replace")
        # Tests on a full disk can fail because of that, or lose their results. So try if there is still room.
        if not passed and os.strerror(errno.ENOSPC) in said:
            raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
        with tempfile.TemporaryFile(dir=folder) as room:  # without a name, so it cannot hit another file
            room.write(bytes(1_000_000))
            room.flush()
        notes = {path.name for path in folder.iterdir()}
        stuck = "limit" in notes
        passed = passed and not stuck and not any(map(reports_failure, copy.rglob("*results*.xml")))
        times = [int(name.removeprefix("clock-")) for name in notes if name.startswith("clock-")]
        design = b""
        with contextlib.suppress(OSError):  # the tests can also make it unreadable
            if self.file and (copy / self.file).is_file():
                with open(copy / self.file, "rb") as file:
                    design = file.read(len(DELIBERATE_ERROR))
        messages = read_messages(copy, start / "project", self.file) if passed else ({}, [])
        return Result(passed, stuck, notes, time.monotonic() - began, 0 if "idle" in notes else max(times, default=0),
                      said.replace(str(folder), ""), design, too_slow, *messages)

    def stop(self):
        with self.lock:
            self.stopped = True
            for pid in self.running:
                kill_group(pid)


def is_full(error):
    # copytree collects the errors of all files, and then only their text is left
    return error.errno == errno.ENOSPC or f"[Errno {errno.ENOSPC}]" in str(error)


@contextlib.contextmanager
def full_disk_is_no_crash(work):
    try:
        yield
    except OSError as error:
        if not is_full(error):
            raise
        raise CopyError(f"the disk is full, so bugcheck cannot trust the tests any more. Its copies of the project are in "
                        f"{work}. Make some room, or set TMPDIR to a folder on another disk") from None


def reports_failure(results):
    """A cocotb Makefile ends without an error even if a test failed. Only this file tells."""
    text = results.read_bytes()
    return b"<failure" in text or b"<error" in text


def kill_group(pid):
    try:
        os.killpg(pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
