"""Saves the results of one run in a JSON file, for report_page.py and github.py.

It only writes down what bugcheck already decided. If there are no results, the file has another format and says why.
The file appears only when it is complete.
"""

import datetime
import json
import os
import subprocess
from pathlib import Path

from bugcheck import report_page


def version(folder, file):
    """The git commit of the folder, or why we do not know it. Only if git knows the file, or it could be about
    another project: the folder may just be somewhere inside that one."""
    def git(*command):
        """What git prints, or None after an error. "-c" also counts inside submodules, so no setting can hide a new file."""
        # Without optional locks, git does not even refresh its own notes in the project.
        done = subprocess.run(["git", "--no-optional-locks", "-c", "status.showUntrackedFiles=normal", *command], cwd=folder,
                              capture_output=True)
        return os.fsdecode(done.stdout).strip() if done.returncode == 0 else None

    try:
        if not git("ls-files", "--recurse-submodules", "--", f":(literal){file}"):
            return "unknown, because git does not know this file"
        places, behind = ["."], (Path(folder) / file).resolve()
        if not behind.is_relative_to(Path(folder).resolve()):
            places.append(f":(literal){behind}")
            if not git("ls-files", "--", places[1]):
                return "unknown, because the design file is a link to a file that this git does not know"
        commit = git("rev-parse", "HEAD")
        if not commit:
            return "unknown, because nothing is committed yet"
        for line in (git("ls-files", "--stage", "-z", "--", ".") or "").split("\0"):
            # 160000 is a submodule. If somebody unpacked its files by hand, git does not look at them and says nothing
            part = Path(folder) / line.partition("\t")[2]
            if line.startswith("160000 ") and part.is_dir() and any(part.iterdir()) and not os.path.lexists(part / ".git"):
                return "unknown, because a submodule has files, but git does not know from which commit"
        changes = git("status", "--porcelain", "--ignore-submodules=none", "--", *places)
        if changes is None:
            return "unknown, because git could not look for changes that are not committed"
        return commit + (", with changes that are not committed" if changes else "")
    except FileNotFoundError:
        return "unknown, because git is not installed"


def about(project, file, seed):
    """What a reader must know about this run. Ask for it when the run begins, as commits can change during it."""
    return {
        "project": {"name": project.name or str(project), "version": version(project, file)},
        "run": {"date": datetime.date.today().isoformat(), "bugcheck": version(Path(__file__).parent, "cli.py"),
                "rules": report_page.NEWEST_RULES, "seed": seed, "source": "saved by bugcheck itself, with --json"},
    }


def save(path, about, file, module, test, breaks, rows, hidden=()):
    """rows is what cli.check_outputs returns, and hidden is from verilog.Module. Raises OSError or BadFile if there is no complete file."""
    outputs = []
    for name, result, did, remark in rows:
        outputs.append({"name": name, "result": result, "breaks": dict(zip(breaks, did, strict=True))})
        if remark:
            outputs[-1]["reason"] = remark
    data = {"format": report_page.FORMAT, **about,
            "designs": [{"file": file, "module": module, "test": test, "outputs": outputs}]}
    if hidden:
        data["designs"][0]["hidden"] = list(hidden)
    report_page.check(data)
    write(path, data)


def save_ending(path, about, file, test, ending, reason):
    """Writes down why there are no results. Raises OSError or BadFile if there is no complete file."""
    data = {"format": report_page.ENDING_FORMAT, **about, "file": file, "test": test, "ending": ending, "reason": reason}
    report_page.check_ending(data)
    write(path, data)


def write(path, data):
    part = path.with_name(f"{path.name}.{os.getpid()}.part")
    # "x" stops if there is a file or a link with this name, because it is not ours. "replace" is for names with letters
    # that are not UTF-8
    with open(part, "x", encoding="utf-8", errors="replace") as file:
        try:
            file.write(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
            file.flush()
            if path.exists():
                raise FileExistsError("something else made this file during the run")
            part.replace(path)
        finally:
            part.unlink(missing_ok=True)
