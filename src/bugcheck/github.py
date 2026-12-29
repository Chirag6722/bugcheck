"""The GitHub check: runs bugcheck on one design file, and writes a summary for the page of the run.

action.yml starts this file with "python3 -I", in the project folder. -I is important: without it, a file json.py of
the project would be loaded instead of Python's own.

It ends with an error (red) only if the user must change the setup first. Everything else is green, also "no answer".
It never decides from bugcheck's exit code, only from the results file.
"""

import sys

if sys.version_info < (3, 10):
    sys.exit("bugcheck could not start: it needs Python 3.10 or newer. This says nothing about your tests.")

import contextlib
import os
import re
import secrets
import shutil
import signal
import subprocess
import tempfile
import traceback
from html import escape
from pathlib import Path

SOURCE = Path(__file__).resolve().parent.parent
if __name__ == "__main__":
    sys.path.insert(0, str(SOURCE))

from bugcheck import report_page
from bugcheck.runner import remove

GREEN, RED = 0, 1
START = "import sys; sys.path.insert(0, sys.argv.pop(1)); from bugcheck.cli import main; sys.exit(main())"
SPARE_SECONDS = 60  # bugcheck stops itself. Only if that does not work, we stop it after this time
MOST_BYTES = 900_000  # GitHub shows no summary over 1 MiB
REASON = 1000  # letters. All three breaks of an output can have a reason, and the end often says what to do
NOTHING = "This says nothing about your tests."
KEPT = "bugcheck-result/bugcheck-result.json"  # in the temporary folder of the job. The next step of action.yml uploads it for comment.py


class WrongSetup(Exception):
    """The user must change an input."""


def readable(text):
    """Without colours and other letters that nobody can see, but that can change how a line looks."""
    text = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", text)
    return "".join(letter if letter.isprintable() or letter == "\n" else "?" for letter in text)


def shorter(text, most):
    return text if len(text) <= most else text[:most] + " ... (cut)"


def code(text, most=200):
    """A name or a command, in one line. Every sign that could mean something in a table or a link is written as a number."""
    text = shorter(" ".join(readable(text).split()), most)
    return "<code>" + re.sub(r"[^\w ]|_", lambda sign: f"&#{ord(sign[0])};", text) + "</code>"


def block(text):
    """Several lines, exactly as they are. A log is most useful at its end."""
    lines = [shorter(line, 500) for line in readable(text).strip().splitlines()]
    if len(lines) > 40:
        lines = [*lines[:10], "...", *lines[-29:]]
    return "<pre>" + escape("\n".join(lines)) + "</pre>"


def reason(text):
    return code(text, 500) if "\n" not in text.strip() else block(text)


def listed(names):
    return ", ".join(names)


def what_happened(output):
    """One table cell. It says only what the breaks show."""
    breaks = output["breaks"]
    missed, failed, stuck, endless, same, unclear, pin = (
        [name for name in report_page.BREAKS if breaks[name] == did]
        for did in ("passed", "failed", "got stuck", "did not end", "no change", "can't tell", "pin missed"))
    parts = []
    if missed:
        parts.append(f"bugcheck changed it, and the command still passed: {listed(missed)}")
    if pin:
        parts.append(f"bugcheck changed only the pin, and the command still passed: {listed(pin)}")
    if failed:
        parts.append(f"The command failed, as it should: {listed(failed)}")
    if stuck:
        parts.append(f"The tests got stuck: {listed(stuck)}")
    if endless:
        parts.append(f"The tests did not end, and the command did not fail: {listed(endless)}")
    if same and len(same) < len(breaks):  # with all three it never has a value, and the reason says so
        parts.append(f"No change, because it has this value all the time in these tests: {listed(same)}")
    if output["result"] == "CAN'T TELL":
        parts.append(("Not clear" + (f" ({listed(unclear)})" if unclear else "")) + f": {code(output['reason'], REASON)}")
        parts += filter(None, [report_page.seed_advice(output["reason"])])
    elif unclear:
        parts.append(f"Not clear: {listed(unclear)}")
    elif output["result"] == report_page.PIN_WORD:
        why = output.get("reason", "").strip()
        parts += [code(why, REASON)] * bool(why) + [report_page.pin_advice(breaks.values())]
    elif missed and output.get("reason", "").strip() not in ("", report_page.ONLY_NO_END):
        parts.append(f"In at least one run: {code(output['reason'], REASON)}")
    return ". ".join(parts)


WORDS = {"NOT CHECKED": "**not noticed by this command**", "PARTLY CHECKED": "**partly noticed by this command**",
         report_page.PIN_WORD: "**not noticed on the pin**",
         "CAN'T TELL": "can't tell", "CHECKED?": "noticed, but only if a test that does not end counts for you", "CHECKED": "noticed"}
COUNTED = {"CHECKED": "noticed", "CHECKED?": "noticed only if a test that does not end counts for you", "PARTLY CHECKED": "partly noticed",
           report_page.PIN_WORD: "not noticed on the pin", "NOT CHECKED": "not noticed", "CAN'T TELL": "can't tell"}


def results(data):
    design, = data["designs"]
    hidden = design.get("hidden", [])
    outputs = design["outputs"]
    counts = {result: sum(output["result"] == result for output in outputs) for result in COUNTED}
    missed = [output for output in outputs if {"passed", "pin missed"} & set(output["breaks"].values())]
    all_breaks = {did for output in outputs for did in output["breaks"].values()}
    lines = ["## bugcheck: " + ", ".join(f"{count} {COUNTED[result]}" for result, count in counts.items() if count)
             + ", and there can be outputs that bugcheck cannot see" * bool(hidden), ""]
    lines += [f"This is about the {len(outputs)} output{'s' * (len(outputs) != 1)}{' that bugcheck can see' * bool(hidden)} of {code(design['module'])} in {code(design['file'])}, and only "
              f"about the command {code(design['test'])}. **Other tests of this project may notice more.**", ""]
    if hidden:
        lines += [f"**There can be more outputs.** bugcheck does not know what is in: {listed(map(code, hidden[:10]))}"
                  + f", and {len(hidden) - 10} more places" * (len(hidden) > 10) + ".", ""]
    if missed and "failed" not in all_breaks and not any(report_page.shows_a_failure(output.get("reason", "")) for output in outputs):
        lines += ['**First check your test command.** No result below says "The command failed". If your tests do check outputs, '
                  "make sure that the command ends with an error when a test fails. If it does not, the results below "
                  "can be wrong.", ""]
    if counts["CHECKED"] == len(outputs) and not hidden:
        kinds = "every break that changed something" if "no change" in all_breaks else "all three kinds of breaks"
        lines += [f"This command noticed {kinds} in {len(outputs)} of {len(outputs)} outputs. Smaller mistakes can still "
                  "slip through.", ""]
    lines += ["| Output | Result | What happened |", "|---|---|---|"]
    size, rows = 0, []
    for output in sorted(outputs, key=lambda output: list(report_page.RESULTS).index(output["result"])):
        row = f"| {code(output['name'])} | {WORDS[output['result']]} | {what_happened(output)} |"
        size += len(row.encode()) + 1
        if size > MOST_BYTES:
            break
        rows.append(row)
    lines += [*rows, ""]
    if len(rows) < len(outputs):
        lines += [f"**{len(outputs) - len(rows)} more outputs are not in this table,** because it would be too long. The "
                  "first line counts all of them.", ""]
    for line in report_page.never_moved(outputs, code, 10):
        lines += [line, ""]
    if report_page.needs_a_check(outputs):
        lines += [report_page.RIGHT_VALUE, ""]
    if missed:
        lines += ["This can be older than this change. bugcheck did not compare.", ""]
    if counts["CHECKED"] and (hidden or counts["CHECKED"] < len(outputs)):
        lines += ['"Noticed" means only these breaks. Smaller mistakes can still slip through.', ""]
    lines += ["bugcheck changed one output at a time, in a copy of the project. It ran each break that the command did not notice "
              "a second time, alone" + ", and a miss only at the pin a third time, with another random seed" * report_page.had_a_third_run(outputs)
              + ". It does not repeat the noticed ones, so tests with random values can give another result next time."]
    return "\n".join(lines)


def no_answer(why):
    return "\n".join(["## bugcheck: no answer", "", why, "", NOTHING])


def could_not_start(why):
    return "\n".join(["## bugcheck could not start", "", why, "",
                      "Change it in the workflow file that starts bugcheck. " + NOTHING])


def ended(data):
    """The summary if there are no results, and the colour."""
    if data["ending"] == "wrong setup":
        return could_not_start(reason(data["reason"])), RED
    if data["ending"] == "not used":
        return "\n".join([
            "## bugcheck: this command passes with a deliberate error in the design file", "",
            f"bugcheck put a deliberate error into {code(data['file'])}, and the command {code(data['test'])} still passed. "
            "Either it does not use this file, or it hides the failure. With the same error in every design file, it "
            "failed.", "",
            "**Other tests of this project may use this file.** Is this a surprise? Then check the file name, the switches "
            "in the build, if the tests use another copy of this file, and if the command ends with an error when any test "
            "fails."]), GREEN
    if data["ending"] == "failed":
        return no_answer("bugcheck itself failed. The error is in the log of this step."), GREEN
    return no_answer(reason(data["reason"])), GREEN


def summary(path):
    """What the results file says. Without a complete file there is no answer, whatever the exit code was."""
    if not path.exists():
        return no_answer("bugcheck ended without a results file. The log of this step may say why."), GREEN
    try:
        return ended(report_page.read_ending(path))
    except report_page.BadFile:
        pass  # then it must have results
    try:
        return results(report_page.read(path)), GREEN
    except report_page.BadFile as error:
        return no_answer(f"The results file of bugcheck is not complete: {code(str(error), 500)}"), GREEN


def inputs():
    """Returns the words for bugcheck, and the limit in seconds."""
    given = {name: os.environ.get("BUGCHECK_" + name.upper(), "").strip() for name in ("file", "test", "module", "minutes", "comment")}
    for name in "file", "test":
        if not given[name]:
            raise WrongSetup(f"The input {code(name)} is missing.")
    if "\n" in given["test"]:  # the shell would go on after an error, but a "run:" step of GitHub would not
        raise WrongSetup(f"The input {code('test')} has several lines. Write one command, or put the lines in a script.")
    minutes = given["minutes"] or "20"
    if not re.fullmatch(r"\d{1,4}(\.\d+)?", minutes, re.ASCII) or not float(minutes):
        raise WrongSetup(f"The input {code('minutes')} must be a number above 0, and not {code(minutes)}.")
    if given["comment"] not in ("", "true", "false"):
        raise WrongSetup(f"The input {code('comment')} must be true or false, and not {code(given['comment'])}.")
    # With "=", a name that begins with "-" is no option
    words = ["--project=.", f"--file={given['file']}", f"--test={given['test']}", f"--minutes={minutes}"]
    return words + [f"--module={given['module']}"] * bool(given["module"]), float(minutes) * 60


def run(words, seconds):
    """Runs bugcheck, and never lets GitHub obey what the tests or bugcheck print."""
    process = None

    def stop(*_):
        ignore_signals()  # a second one must not disturb the end
        raise KeyboardInterrupt

    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)
    with no_commands():
        try:
            process = subprocess.Popen([sys.executable, "-I", "-c", START, str(SOURCE), *words], stdin=subprocess.DEVNULL)
            process.wait(timeout=seconds + SPARE_SECONDS)
        except (KeyboardInterrupt, subprocess.TimeoutExpired):
            print("Stopping bugcheck...", flush=True)
        finally:
            ignore_signals()
            if process:
                end(process)


@contextlib.contextmanager
def no_commands():
    """GitHub obeys printed lines such as "::error::". Not in here."""
    word = secrets.token_hex(16)  # new each time, or a test could switch the commands on again
    print(f"::stop-commands::{word}", flush=True)
    try:
        yield
    finally:
        print(f"\n::{word}::", flush=True)


def ignore_signals():
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    signal.signal(signal.SIGTERM, signal.SIG_IGN)


def end(process):
    """bugcheck stops its tests when it gets SIGTERM, so it must have time for that."""
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def keep(path):
    """Saves the results file for the comment under a pull request. If that does not work, there is no comment, but still a summary."""
    if os.environ.get("BUGCHECK_COMMENT", "").strip() != "true":
        return
    place = os.environ.get("RUNNER_TEMP")
    try:
        if not place:
            raise OSError("without this folder, the file would land in the project")
        target = Path(place) / KEPT
        target.parent.mkdir(exist_ok=True)
        shutil.copyfile(path, target)
    except OSError:
        print("bugcheck: the result could not be saved for the comment", flush=True)


def check():
    """Returns the summary and the colour."""
    folder = None
    try:
        words, seconds = inputs()
        folder = Path(tempfile.mkdtemp(prefix="bugcheck-results-"))
        run([*words, f"--json={folder / 'results.json'}"], seconds)
        keep(folder / "results.json")
        return summary(folder / "results.json")
    except WrongSetup as error:
        return could_not_start(str(error)), RED
    except Exception:
        traceback.print_exc()
        return no_answer("bugcheck itself failed. The error is in the log of this step."), GREEN
    finally:
        if folder:
            remove(folder)


def main():
    sys.stdout.reconfigure(errors="replace")
    text, colour = check()
    target = os.environ.get("GITHUB_STEP_SUMMARY")
    with contextlib.suppress(OSError):  # a full disk says nothing about the tests either
        if target:
            with open(target, "a", encoding="utf-8", errors="replace") as page:
                page.write(text + "\n")
        print(text.split("\n")[0].lstrip("# ") + ". See the summary of this run." * bool(target), flush=True)
        if not target:
            with no_commands():
                print(text)
    return colour


if __name__ == "__main__":
    sys.exit(main())
