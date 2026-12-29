"""Turns saved result files (JSON) into one report page (HTML).

    bugcheck-report results.json report.html
    bugcheck-report first.json second.json report.html
    bugcheck-report results.json report.html --texts texts.json

Several files go on one page only if they are about the same version of the same project, and were made with the same
version of bugcheck, the same seed and the same simulator. Otherwise there is an error and no page.

The page only shows what is in the file. It never works out a result itself. If something in the file is missing or
unknown, there is an error and no page. The page is one file and loads nothing from the internet.

"bugcheck --json FILE" saves such a file. It looks like this. "label", "notes", "simulator", "hidden" and "reason" may be left out,
but CAN'T TELL always needs a reason. bugcheck leaves out the simulator, because only the test command knows it.

    {
      "format": "bugcheck result 1",
      "label": "First try",
      "project": {"name": "my-chip", "version": "0123abc"},
      "run": {"date": "2026-12-25", "bugcheck": "4567def", "rules": 4, "simulator": "Icarus Verilog 12", "seed": 1,
              "source": "where these results were saved"},
      "notes": ["Anything a reader must know"],
      "designs": [
        {"file": "rtl/fifo.v", "module": "fifo", "test": "pytest tb",
         "hidden": ["the macro `PORTS (line 3)"],
         "outputs": [
           {"name": "full", "result": "PARTLY CHECKED", "reason": "",
            "breaks": {"flipped": "failed", "stuck at 0": "passed", "stuck at 1": "did not end"}}
         ]}
      ]
    }

"hidden" says where the module can have more outputs that bugcheck cannot see.

"rules" says how bugcheck decided, see RULES below. A file without it is older and has the first rules. Its results stay as
they are.

All results in one file must come from one run with one version of bugcheck.

bugcheck cannot know what a signal is for, or which problem is the most serious one. A person can write that in a second
file, for --texts. bugcheck never writes this file, so it stays the same when the results are made again. It looks like this.
"most serious", "signals", "notes" and each text about a signal may be left out:

    {
      "format": "bugcheck texts 1",
      "most serious": {"module": "fifo", "output": "full", "only while": "NOT CHECKED",
                       "text": "Data can get lost, and the tests still pass."},
      "signals": {
        "fifo": {
          "full": {"what it does": "Is 1 when there is no more room.",
                   "how to fix it": "Write 16 times without reading.", "only while": "NOT CHECKED"}
        }
      },
      "notes": ["Anything else that a reader must know"]
    }

"only while" is the result that the output had when the text was written. It must be there with "most serious" and with "how to
fix it". With any other result, or if bugcheck now finds no missed break of this output, the text is not on the page, because then
the tests or the design have changed, and it may not be true any more.
"""

import argparse
import json
import os
import re
import shutil
import sys
from html import escape
from pathlib import Path

from bugcheck.crash import own_exit_code

FORMAT = "bugcheck result 1"
TEXTS_FORMAT = "bugcheck texts 1"
ENDING_FORMAT = "bugcheck ending 1"  # a file that only says why there are no results
ENDINGS = ("not used", "no answer", "wrong setup", "stopped", "failed")

# How bugcheck decided what the tests did with a break. This changed on 26 December 2026.
RULES = {
    1: "Each break ran once. A test also counted as stuck if only the real time ran out, or if nothing was "
       "left to do in the simulation and only bugcheck kept it going.",
    2: "A missed break ran once more, alone, and it counts only if the tests missed it again. A test counts as "
       "stuck only if something was still moving in the simulation after about twice its normal time.",
    3: "A missed break ran once more, alone, and it counts only if the tests missed it again. A test did not end if "
       "something was still moving in the simulation after about three times its normal time. An output with such a break is never "
       "simply CHECKED.",
    4: "A missed break ran once more, alone, and it counts only if the tests missed it again. A test did not end if something was "
       "still moving in the simulation after about three times its normal time. An output with such a break is never simply CHECKED. "
       "And if the tests missed a break only at the pin of an output, and not with the wrong value inside the design too, this has its "
       "own word. The pin alone then ran two more times, and in the last run bugcheck gave the tests another random seed. The word "
       "counts only if the tests missed the break each time.",
}
NEWEST_RULES = max(RULES)

OLD_WORDS, NEW_WORDS = {"got stuck"}, {"did not end", "CHECKED?"}  # before the third rules, and since then
PIN_WORD, PIN_WORDS = "PIN NOT CHECKED", {"pin missed", "PIN NOT CHECKED"}  # new in the fourth rules
PIN_MEANS = ("The tests still passed while this output was wrong on its pin, where tests and other modules see it. Only when the design itself "
             "used the wrong value too, a test failed or the simulation did not end.")
THIRD_RUN = "missed two times, but in a third run with random seed"  # and then the seed. The start of a reason, see cli.py
FAILS_INSIDE = "If the design uses the wrong value too, a test fails"  # a part of the reason. It shows that the test command can fail
PIN_FIX = "Let a test read this pin and compare it with the right value."
PIN_NEXT = f"{PIN_FIX} If the design checks this signal itself, or if nobody uses this pin, you can leave it."  # only from pin_advice()
UNCLEAR_NEXT = "First look at the reason. Then let a test compare this output with the right value, in every step, and run bugcheck again."
RIGHT_VALUE = ("If you add a check, take the right value from the description of the design, and not from the design file. If you copy it from "
               "there, the test also accepts the mistakes of the design.")
NOT_BROKEN = "bugcheck could not break this output. So look yourself if a test compares it with the right value."
IF_IT_COUNTS = "CHECKED, but only if a test that does not end counts for you."
ONLY_NO_END = "apart from the miss, there is only a test that did not end"

# The six results, in the order in which the page lists them, with a colour and a sign.
RESULTS = {
    "NOT CHECKED": ("bad", "✕", "The tests noticed none of the mistakes that changed this output."),
    "PARTLY CHECKED": ("part", "~", "The tests noticed some of the mistakes and missed others."),
    PIN_WORD: ("part", "•", PIN_MEANS),
    "CAN'T TELL": ("unclear", "?", "There is no reliable answer. The reason is next to it."),
    "CHECKED?": ("part", "…", IF_IT_COUNTS),
    "CHECKED": ("good", "✓", "The tests noticed every mistake that changed this output. A smaller mistake can still slip through."),
}
ADVICE_FOR = ("NOT CHECKED", "PARTLY CHECKED", PIN_WORD, "CAN'T TELL")  # a text about a problem can be written for these
BREAKS = ("flipped", "stuck at 0", "stuck at 1")
# What the tests did with one break: the word in the file, the words on the page, and what they mean.
DID = {
    "passed": ("not noticed", "The output was wrong, and the tests still passed. This is a gap."),
    "pin missed": ("not noticed on the pin", "The tests still passed while only the pin was wrong."),
    "failed": ("noticed (a test failed)", "A test failed, as it should."),
    "got stuck": ("noticed (test got stuck)", "The tests waited for something that never came. No test compared a value."),
    "did not end": ("did not end", "Something was still moving in the simulation after about three times its normal time, so bugcheck "
                                   "stopped it. No test failed."),
    "no change": ("no change", "In these tests the output has this value all the time anyway, so this break changes nothing."),
    "can't tell": ("can't tell", "There is no reliable answer for this break."),
    "-": ("-", "bugcheck could not try this break."),
}


class BadFile(Exception):
    """The result file cannot be trusted, so there is no page."""


def fields(thing, where, required, optional=()):
    """The thing must have exactly these fields. A typing mistake must not go unnoticed."""
    if not isinstance(thing, dict):
        raise BadFile(f"{where} must be an object with fields")
    for name in required:
        if name not in thing:
            raise BadFile(f'{where}: "{name}" is missing')
    for name in thing:
        if name not in required and name not in optional:
            raise BadFile(f'{where}: "{name}" is not a known field')


def text(thing, name, where, empty=False):
    value = thing.get(name, "")
    if not isinstance(value, str) or not empty and not value.strip():
        raise BadFile(f'{where}: "{name}" must be a text' + (", and not empty" if not empty else ""))
    return value


def filled_list(thing, name, where):
    if not isinstance(thing[name], list) or not thing[name]:
        raise BadFile(f'{where}: "{name}" must be a list with at least one entry')
    return thing[name]


def one_of(value, allowed, name, where):
    if not isinstance(value, str) or value not in allowed:
        raise BadFile(f'{where}: "{name}" is {json.dumps(value, ensure_ascii=False)}, but it must be one of: '
                      + ", ".join(allowed))


def no_doubles(pairs):
    """Without this, Python would silently keep only the last of two results."""
    names = [name for name, _ in pairs]
    for name in names:
        if names.count(name) > 1:
            raise BadFile(f'"{name}" is there twice in the same object')
    return dict(pairs)


def load(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"), object_pairs_hook=no_doubles)
    except OSError as error:
        raise BadFile(f"cannot read it ({error.strerror})") from None
    except (ValueError, RecursionError) as error:
        raise BadFile(f"this is not a JSON file ({error})") from None


def check_notes(data):
    notes = data.get("notes", [])
    if not isinstance(notes, list) or not all(isinstance(note, str) and note.strip() for note in notes):
        raise BadFile('the file: "notes" must be a list of texts')


def read(path):
    """Returns the content of the result file, or raises BadFile with the exact place of the mistake."""
    data = load(path)
    if isinstance(data, dict) and data.get("format") == ENDING_FORMAT:
        check_ending(data)
        raise BadFile(f'there are no results in this file, only the reason why: {data["ending"]}, {data["reason"]}')
    check(data)
    return data


def read_ending(path):
    """Returns the content of a file that says why there are no results, or raises BadFile."""
    data = load(path)
    check_ending(data)
    return data


def check_ending(data):
    fields(data, "the file", ("format", "project", "run", "file", "test", "ending", "reason"), ("label",))
    one_of(data["format"], (ENDING_FORMAT,), "format", "the file")
    one_of(data["ending"], ENDINGS, "ending", "the file")
    for name in ("file", "test", "reason"):
        text(data, name, "the file")


def read_texts(path):
    """Returns the texts that a person wrote, or raises BadFile."""
    texts = load(path)
    fields(texts, "the file", ("format",), ("most serious", "signals", "notes"))
    one_of(texts["format"], (TEXTS_FORMAT,), "format", "the file")
    if "most serious" in texts:
        fields(texts["most serious"], "most serious", ("module", "output", "text", "only while"))
        one_of(texts["most serious"]["only while"], ADVICE_FOR, "only while", "most serious")
        for name in ("module", "output", "text"):
            text(texts["most serious"], name, "most serious")
    signals = texts.get("signals", {})
    fields(signals, "signals", (), signals)
    for module, outputs in signals.items():
        fields(outputs, module, (), outputs)
        for output, about in outputs.items():
            where = f"{module}, {output}"
            fields(about, where, ("how to fix it", "only while") if "how to fix it" in about else (), ("what it does",))
            for name in about:
                text(about, name, where)
            if "only while" in about:
                one_of(about["only while"], ADVICE_FOR, "only while", where)
    check_notes(texts)
    return texts


def fit(texts, data):
    """Returns only the texts that belong to these results, and remarks about the others.

    A name that the design does not have is a mistake. But one file with texts may be about more designs than this page.
    """
    results, remarks = {}, []
    for design in data["designs"]:
        if design["module"] in results:
            raise BadFile(f'two files on this page have a module "{design["module"]}", so it is not clear which one the '
                          "texts are about. Make one page for each")
        results[design["module"]] = {output["name"]: output for output in design["outputs"]}

    def find(module, output, where):
        if output not in results[module]:
            raise BadFile(f'{where}: {module} has no output "{output}"')
        return results[module][output]

    def is_old(about, module, output, what):
        now = find(module, output, what)
        if about["only while"] != now["result"]:
            why = f'it was written for {about["only while"]}, but {output} of {module} is now {now["result"]}'
        elif not is_problem(now) and (now["result"] != PIN_WORD or about is serious):
            why = f"bugcheck found no missed break of {output} of {module}" + ", only its pin was missed" * (now["result"] == PIN_WORD)
        else:
            return False
        remarks.append(f"{what} is not on this page: {why}. Read it again, and change it if needed")
        return True

    signals, serious = {}, texts.get("most serious")
    for module, outputs in texts.get("signals", {}).items():
        if module not in results:
            remarks.append(f"the texts about {module} are not on this page, because {module} is not")
            continue
        for output, about in outputs.items():
            find(module, output, "signals")
            if "how to fix it" in about and is_old(about, module, output, '"how to fix it"'):
                about = {name: value for name, value in about.items() if name != "how to fix it"}
            signals[module, output] = about
    if serious and serious["module"] not in results:
        remarks.append(f"the most serious sentence is not on this page, because {serious['module']} is not")
        serious = None
    if serious and is_old(serious, serious["module"], serious["output"], "the most serious sentence"):
        serious = None
    return {"most serious": serious, "signals": signals, "notes": texts.get("notes", [])}, remarks


def together(files):
    """Puts the content of several result files into one, or raises BadFile if they do not belong together."""
    first, *others = files
    if not others:
        return first
    for name, version in ("project", first["project"]["version"]), ("bugcheck", first["run"]["bugcheck"]):
        if not re.fullmatch("[0-9a-f]{7,64}", version):
            raise BadFile(f"cannot put several files on one page, because the {name} version is not one exact commit: "
                          f'"{version}". They could be about different versions')
    for other in others:
        for part, name in (("project", "name"), ("project", "version"), ("run", "bugcheck"), ("run", "seed"),
                           ("run", "simulator"), ("run", "source"), ("run", "rules")):
            one, two = first[part].get(name, "not recorded"), other[part].get(name, "not recorded")
            if one != two:
                raise BadFile(f'these files do not belong on one page: {part} "{name}" is "{one}" in one and "{two}" in '
                              "another")
        if first.get("label") != other.get("label"):
            raise BadFile('these files do not belong on one page: their "label" is not the same')
    dates = sorted({file["run"]["date"] for file in files})
    data = {**first, "run": {**first["run"], "date": ", ".join(dates)},
            "notes": list(dict.fromkeys(note for file in files for note in file.get("notes", []))),
            "designs": [design for file in files for design in file["designs"]]}
    check(data)  # the same design could be in two files
    return data


def check(data):
    """Raises BadFile if anything in the data is missing or unknown."""
    fields(data, "the file", ("format", "project", "run", "designs"), ("label", "notes"))
    one_of(data["format"], (FORMAT,), "format", "the file")
    if "label" in data:
        text(data, "label", "the file")
    check_notes(data)
    fields(data["project"], "project", ("name", "version"))
    for name in ("name", "version"):
        text(data["project"], name, "project")
    fields(data["run"], "run", ("date", "bugcheck", "seed", "source"), ("simulator", "rules"))
    if "rules" in data["run"] and (type(data["run"]["rules"]) is not int or data["run"]["rules"] not in RULES):
        raise BadFile(f'run: "rules" must be one of: {", ".join(map(str, RULES))}')
    for name in ("date", "bugcheck", "simulator", "source"):
        if name in data["run"]:
            text(data["run"], name, "run")
    if type(data["run"]["seed"]) is not int:
        raise BadFile('run: "seed" must be a whole number')
    seen = set()
    for number, design in enumerate(filled_list(data, "designs", "the file"), 1):
        where = f"design {number}"
        fields(design, where, ("file", "module", "test", "outputs"), ("hidden",))
        if "hidden" in design and not all(isinstance(each, str) and each.strip() for each in filled_list(design, "hidden", where)):
            raise BadFile(f'{where}: "hidden" must be a list of texts')
        for name in ("file", "module", "test"):
            text(design, name, where)
        if (design["file"], design["module"]) in seen:
            raise BadFile(f'{where}: "{design["module"]}" in {design["file"]} is there twice')
        seen.add((design["file"], design["module"]))
        check_outputs(filled_list(design, "outputs", where), design["module"])
        rules = data["run"].get("rules", 1)
        for output in design["outputs"]:
            wrong = (OLD_WORDS if rules >= 3 else NEW_WORDS) | (PIN_WORDS if rules < 4 else set())
            for word in {output["result"], *output["breaks"].values()} & wrong:
                raise BadFile(f'{design["module"]}, "{output["name"]}": "{word}" does not belong to the rules {rules}')


def check_outputs(outputs, module):
    names = set()
    for number, output in enumerate(outputs, 1):
        where = f"{module}, output {number}"
        if isinstance(output, dict) and isinstance(output.get("name"), str):
            where += f' ("{output["name"]}")'
        fields(output, where, ("name", "result", "breaks"), ("reason",))
        if text(output, "name", where) in names:
            raise BadFile(f"{where}: this output is there twice")
        names.add(output["name"])
        one_of(output["result"], RESULTS, "result", where)
        fields(output["breaks"], f"{where}, breaks", BREAKS)
        for name in BREAKS:
            one_of(output["breaks"][name], DID, name, f"{where}, breaks")
        if output["result"] == "CAN'T TELL" and not text(output, "reason", where, empty=True).strip():
            raise BadFile(f"{where}: CAN'T TELL needs a \"reason\"")
        text(output, "reason", where, empty=True)


def sign(result):
    look, mark, _ = RESULTS[result]
    return f'<i class="{look}" aria-hidden="true">{mark}</i>'


def those(output, did):
    """The breaks with which the tests did this."""
    return [name for name in BREAKS if output["breaks"][name] == did]


def explain(did, outputs):
    """What a word on the page means. If all three breaks change nothing, the output never has a value."""
    words = DID[did][1]
    if did == "no change" and any(len(those(output, did)) == len(BREAKS) for output in outputs):
        words = words.replace("all the time anyway,", "all the time anyway, or it never has a value,")
    return words


def pin_advice(*outputs):
    """What to do about PIN NOT CHECKED, once for all of these outputs. Each is given by what the tests did with its breaks.

    If one of them also has a break that was missed completely, that is a gap, and nobody should read "you can leave it".
    """
    return PIN_FIX if any("passed" in did for did in outputs) else PIN_NEXT


def shows_a_failure(reason):
    """A reason can show that the test command reports a failure, also if no break of the table says "failed"."""
    return FAILS_INSIDE in reason or bool(re.search(f"{THIRD_RUN} -?\\d+: failed", reason))


def seed_advice(*reasons):
    """What to do if the tests missed a break only at the pin, but not with another random seed. Empty if there is no such reason."""
    seeds = sorted({int(seed) for reason in reasons for seed in re.findall(f"{THIRD_RUN} (-?\\d+): ", reason)})
    if not seeds:
        return ""
    return (f"Maybe your tests look at this pin only with some random seeds, or they fail with {'these seeds' if len(seeds) > 1 else 'this seed'} "
            f"also without the break. To find out, run bugcheck again {' and '.join(f'with --seed {seed}' for seed in seeds)}.")


def had_a_third_run(outputs):
    """If bugcheck gave the tests another random seed, because they missed a break of these outputs only at the pin."""
    return any("pin missed" in output["breaks"].values() or THIRD_RUN in output.get("reason", "") for output in outputs)


def never_moved(outputs, shown=str, most=None):
    """What CHECKED does not say: a break that changes nothing in these tests does not count. So a signal that never moves needs a look.

    An output with a missed break has something more important to repair first, and the page says it there.
    """
    lines = []
    for value, how in (1, "stuck at 0"), (0, "stuck at 1"):
        names = [shown(output["name"]) for output in outputs
                 if output["result"] in ("CHECKED", "CHECKED?") and output["breaks"][how] == "no change"]
        if names:
            these, it = ("these outputs", "they") if len(names) > 1 else ("this output", "it")
            more = len(names[most:]) if most else 0
            lines.append(f"Never {value} in these tests (for a bus: not one of its bits): {', '.join(names[:most])}{f', and {more} more' * bool(more)}. "
                         f"The tests pass all the same, so they do not check that {these} can ever be {value}. If {it} can be {value}, let a "
                         "test make it happen.")
    return lines


def needs_a_check(outputs):
    """Then the page tells somebody to add one, and must say once where the right value comes from."""
    return any(output["result"] not in ("CHECKED", "CHECKED?") for output in outputs)


def is_problem(output):
    """A break that nobody noticed is always a problem, also if the result is CAN'T TELL because of another break."""
    return output["result"] in ("NOT CHECKED", "PARTLY CHECKED") or bool(those(output, "passed"))


def only_stuck(output):
    return bool(those(output, "got stuck")) and not those(output, "failed")


def which_file(design, data):
    """Only needed if two files have a module with the same name."""
    same = [other for other in data["designs"] if other["module"] == design["module"]]
    return f' ({design["file"]})' if len(same) > 1 else ""


def all_outputs(data):
    return [output for design in data["designs"] for output in design["outputs"]]


def plain_sentence(data):
    """The first sentence if nobody wrote one. It only repeats the results, so it does not say what is most serious."""
    outputs = all_outputs(data)
    unclear = sum(output["result"] == "CAN'T TELL" for output in outputs)
    stuck = sum(only_stuck(output) for output in outputs)
    results = [output["result"] for output in outputs]
    missed = results.count("NOT CHECKED") and results.count("NOT CHECKED") + results.count("PARTLY CHECKED")
    for count, sentence in (
        (missed, "{} of {} outputs can be wrong, and the tests still pass."),
        (sum(map(is_problem, outputs)), "{} of {} outputs can be wrong in some ways, and the tests still pass."),
        (results.count(PIN_WORD), "{} of {} outputs can be wrong on the pin, and the tests still pass."),
        (unclear, "bugcheck found no gap, but it cannot tell for {} of {} outputs."),
        (any("hidden" in design for design in data["designs"]),
         "bugcheck found no gap, but there can be outputs that it cannot see."),
        (stuck, "The tests noticed every mistake that changed an output, but {} of {} outputs only because the tests got stuck."),
        (sum(output["result"] == "CHECKED?" for output in outputs),
         "The tests noticed every mistake that changed an output, but for {} of {} outputs only if a test that does not end counts for you."),
    ):
        if count:
            return sentence.format(count, len(outputs))
    return "The tests noticed every mistake that changed an output."


def first_screen(data, texts):
    serious = texts["most serious"]
    outputs = all_outputs(data)
    sentence = escape(serious["text"]) if serious else plain_sentence(data)
    about = (f'<p class="soft">This is about <code>{escape(serious["output"])}</code> in '
             f'<code>{escape(serious["module"])}</code>. It is the first one in the list below.</p>' if serious else "")
    counts = "".join(f'<li class="{look}"><b>{count}</b> {result}</li>' for result, (look, _, _) in RESULTS.items()
                     if (count := sum(output["result"] == result for output in outputs)))
    which = f"The results of all {len(outputs)} outputs:"
    if any("hidden" in design for design in data["designs"]):
        which = f"The results of the {len(outputs)} outputs that bugcheck can see:"
    quiet = [f'In <code>{escape(design["module"])}</code>{escape(which_file(design, data))}: n{line[1:]}' if len(data["designs"]) > 1 else line
             for design in data["designs"] for line in never_moved(design["outputs"], lambda name: f"<code>{escape(name)}</code>")]
    return (f'<h1>{sentence}</h1>\n{about}\n<p class="total">{which}</p>\n'
            f'<ul class="counts">{counts}</ul>' + "".join(f"\n<p>{line}</p>" for line in quiet))


def command_warning(data):
    """If no result says that a test failed, maybe the test command hides that. Then all missed breaks could be false alarms.

    It must not say that no test failed: a test can fail in a second run, with the wrong value also inside the design. Since the
    rules number 4 the reason says so, and then there is no warning. In older files the result is "can't tell", and nothing says it.
    """
    silent = [f'<code>{escape(design["module"])}</code>{escape(which_file(design, data))} with <code>{escape(design["test"])}</code>'
              for design in data["designs"]
              if any(those(output, "passed") or those(output, "pin missed") for output in design["outputs"])
              and not any(those(output, "failed") or shows_a_failure(output.get("reason", "")) for output in design["outputs"])]
    if not silent:
        return ""
    return ('<p class="warning"><strong>First check your test command.</strong> No result below says "a test failed" for '
            f'{" or for ".join(silent)}. If your '
            "tests do check outputs, make sure that the test command ends with an error when a test fails. If it does not, "
            "the results below can be wrong.</p>")


def hidden_warning(data):
    return "".join(f'<p class="warning"><strong>There can be more outputs.</strong> bugcheck does not know what is in these '
                   f'parts of <code>{escape(design["module"])}</code>{escape(which_file(design, data))}: '
                   f'{escape(", ".join(design["hidden"]))}. So it cannot say that all outputs are checked.</p>\n'
                   for design in data["designs"] if "hidden" in design)


def what_it_does(module, output, texts):
    does = texts["signals"].get((module, output["name"]), {}).get("what it does")
    nobody = not any("what it does" in each for each in texts["signals"].values())  # then it is no news, and looks like a mistake
    return escape(does) if does else "" if nobody else "<em>There is no description of this signal.</em>"


def listed(names):
    return " or ".join([", ".join(names[:-1])] * (len(names) > 1) + names[-1:])


def how_to_fix(output):
    """What is missing. Every sentence must be true for all designs, so the page says only what the breaks show.

    If something is not clear, it shows the reason of bugcheck, and does not guess what that means for the tests.
    """
    missed, failed, stuck, endless, unclear, pin = (
        those(output, did) for did in ("passed", "failed", "got stuck", "did not end", "can't tell", "pin missed"))
    reason = output.get("reason", "").strip().rstrip(".")
    lines = []
    if failed:
        lines.append(f"A test fails when this output is {listed(failed)}.")
    elif unclear or pin:
        lines.append("A test should fail when this output is wrong.")
    else:
        lines.append("No test fails when this output is wrong. Add a check that compares it with the right value, in every step.")
    if stuck:
        lines.append(f"When it is {listed(stuck)}, the tests only get stuck.")
    if endless:
        lines.append(f"When it is {listed(endless)}, the tests do not end, and no test fails.")
    if missed and (failed or stuck or endless or unclear or pin):
        lines.append(f"When it is {listed(missed)}, the tests notice nothing." + " A test should fail then, too." * bool(failed))
    if pin:
        lines.append(f"If only its pin is {listed(pin)}, the tests notice nothing either. {PIN_FIX}")
    if missed and reason and reason != ONLY_NO_END and not unclear and not pin:
        lines.append(f"In at least one run, {reason}.")
    if unclear:
        lines.append(f"It is not clear if the tests notice when it is {listed(unclear)}.")
        if reason:  # an older file has only the first reason. A newer one has all, each with the names of its breaks
            which = "reasons" if reason.startswith(BREAKS) else "first reason" if len(unclear) > 1 else "reason"
            lines.append(f"The {which} that bugcheck gives: {reason}.")
    for name, value in ("stuck at 0", 0), ("stuck at 1", 1):
        if output["breaks"][name] == "no change":
            lines.append(f"In these tests this output is always {value} (all of its bits). If it can have another value, a "
                         "test must make that happen.")
    return " ".join(lines)


def output_lists(data, texts):
    """The problems, with the most serious one first and how to fix each. Then all other outputs."""
    serious = texts["most serious"]
    entries = [(design, output) for design in data["designs"] for output in design["outputs"]]

    def entry(design, output):
        module, result, more = design["module"], output["result"], ""
        place = f"in {module}{which_file(design, data)}"
        if is_problem(output):
            added = texts["signals"].get((module, output["name"]), {}).get("how to fix it", "")
            more = f'<p><strong>How to fix it:</strong> {escape(f"{how_to_fix(output)} {added}".strip())}</p>'
        else:
            if output.get("reason", "").strip():
                more = f'<p>{escape(output["reason"])}</p>'
            if only_stuck(output):
                more += (f"<p>When it is {listed(those(output, 'got stuck'))}, the tests noticed it only because they got "
                         "stuck.</p>")
            if result == PIN_WORD:
                added = texts["signals"].get((module, output["name"]), {}).get("how to fix it", "")
                advice = f"{pin_advice(output['breaks'].values())} {added}".strip()
                more += f"<p><strong>What to do next:</strong> {escape(advice)}</p>"
            if result == "CAN'T TELL":
                advice = NOT_BROKEN if those(output, "-") else seed_advice(output.get("reason", "")) or UNCLEAR_NEXT
                more += f"<p><strong>What to do next:</strong> {advice}</p>"
            if result == "CHECKED?":
                more += f"<p>{IF_IT_COUNTS} When it is {listed(those(output, 'did not end'))}, the tests did not end.</p>"
        return (f'<li><h3><code>{escape(output["name"])}</code> <span class="soft">{escape(place)}</span></h3>'
                + (f'<p class="does">{does}</p>' if (does := what_it_does(module, output, texts)) else "") +
                f'<p class="result {RESULTS[result][0]}">{sign(result)} {result}</p>{more}</li>\n')

    def is_first(design, output):
        return bool(serious) and (design["module"], output["name"]) == (serious["module"], serious["output"])

    entries.sort(key=lambda each: (not is_first(*each), list(RESULTS).index(each[1]["result"])))
    problems = [each for each in entries if is_problem(each[1])]
    others = [each for each in entries if not is_problem(each[1])]
    good = [each for each in others if each[1]["result"] == "CHECKED"]
    look = [each for each in others if each not in good]
    html = ""
    for title, group in ("What is wrong, and how to fix it", problems), ("Look at these yourself", look), ("The other outputs" if problems or look else "The outputs", good):
        if group:
            advice = f"<p>{RIGHT_VALUE}</p>\n" * (RIGHT_VALUE not in html and needs_a_check([output for _, output in group]))
            html += f'<section>\n<h2>{title}</h2>\n{advice}<ul class="outputs">\n{"".join(entry(*each) for each in group)}</ul>\n</section>\n'
    return html


def table(design, texts):
    rows = ""
    for output in design["outputs"]:
        result, reason = output["result"], output.get("reason", "").strip()
        cells = "".join(f'<td{CELL.get(output["breaks"][name], "")}>{DID[output["breaks"][name]][0]}</td>' for name in BREAKS)
        about = "<br>".join(filter(None, (what_it_does(design["module"], output, texts), escape(reason))))
        rows += (f'<tr><th scope="row"><code>{escape(output["name"])}</code>'
                 f'<span class="result {RESULTS[result][0]}">{sign(result)} {result}</span></th>{cells}</tr>\n'
                 + (f'<tr class="about"><td colspan="4">{about}</td></tr>\n' if about else ""))
    no_change = any("no change" in output["breaks"].values() for output in design["outputs"])
    doubt, pin = (any(output["result"] == result for output in design["outputs"]) for result in ("CHECKED?", PIN_WORD))
    means = explain("no change", design["outputs"])
    return (f'<section>\n<h2>All results of <code>{escape(design["module"])}</code></h2>\n'
            f'<p class="soft"><code>{escape(design["file"])}</code>, tested with <code>{escape(design["test"])}</code></p>\n'
            '<table>\n<caption>Did the tests notice when the output was…</caption>\n<thead><tr><th scope="col">Output</th>'
            + "".join(f'<th scope="col">{name}</th>' for name in BREAKS)
            + f"</tr></thead>\n<tbody>\n{rows}</tbody>\n</table>\n"
            + (f'<p class="soft">“No change” means: {means[0].lower()}{means[1:]}</p>\n' if no_change else "")
            + (f'<p class="soft">“{PIN_WORD}” means: {PIN_MEANS}</p>\n' if pin else "")
            + (f'<p class="soft">“CHECKED?” means: {IF_IT_COUNTS}</p>\n' if doubt else "")
            + "</section>\n")


CELL = {"passed": ' class="bad"', "pin missed": ' class="part"', "failed": ' class="good"', "got stuck": ' class="good"'}


NO_TEXTS = {"most serious": None, "signals": {}, "notes": []}


def page(data, texts=NO_TEXTS):
    project, run = data["project"], data["run"]
    outputs = [output for design in data["designs"] for output in design["outputs"]]
    used = {did for output in outputs for did in output["breaks"].values()}
    results = {output["result"] for output in outputs}
    meaning = "".join(f"<dt>{result}</dt><dd>{RESULTS[result][2]}</dd>" for result in RESULTS if result in results)
    meaning += "".join(f"<dt>{DID[did][0]}</dt><dd>{explain(did, outputs)}</dd>" for did in DID if did in used)
    unknown = re.compile("^unknown, ")  # the file says why. It is no mistake of the reader
    version = (f'. Version {unknown.sub("not known, ", project["version"])}. This changes nothing in the results.'
               if unknown.match(project["version"]) else f', version {project["version"]}')
    other = ". If the tests missed a break only at the pin, bugcheck gave them another one in a third run." * had_a_third_run(outputs)
    facts = [("Project", project["name"] + version), ("Date", run["date"]), ("bugcheck version", unknown.sub("not known, ", run["bugcheck"])),
             *([("Simulator", run["simulator"])] if "simulator" in run else []), ("Random seed for cocotb", str(run["seed"]) + other),
             ("How bugcheck decided", f'{RULES[run.get("rules", 1)]} (Version {run.get("rules", 1)} of these rules.)'), ("Source", run["source"])]
    about = texts["signals"].values()
    added = [name for name, there in (
        ("the first sentence", texts["most serious"]),
        ("what the signals do", any("what it does" in each for each in about)),
        ("some of the advice on how to fix it", any("how to fix it" in each for each in about)),
        ("the notes from the author", texts["notes"]),
    ) if there]
    if added:
        facts.append(("Not from bugcheck", f'The author of this report added: {", ".join(added)}.'))
    if any("what it does" not in texts["signals"].get((design["module"], output["name"]), {})
           for design in data["designs"] for output in design["outputs"]):
        facts.append(("Missing descriptions", "You can add them: see bugcheck-report --help"))
    notes = "".join(f"<li>{escape(note)}</li>" for note in data.get("notes", []))
    from_author = "".join(f"<li>{escape(note)}</li>" for note in texts["notes"])
    label = f'<p class="label">{escape(data["label"])}</p>' if "label" in data else ""
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<title>bugcheck report: {escape(project["name"])}</title>
<style>{STYLE}</style>
</head>
<body>
<main>
<header><p><strong>bugcheck</strong> report for {escape(project["name"])}</p>{label}</header>
{first_screen(data, texts)}
<p class="soft">An output is a signal that a chip design sends out. In a copy, bugcheck made each output wrong on purpose: every bit
flipped, stuck at 0, or stuck at 1. Then it ran the project's own tests. Good tests notice that.</p>
{command_warning(data)}{hidden_warning(data)}
{output_lists(data, texts)}{"".join(table(design, texts) for design in data["designs"])}
{f'<section><h2>Please know</h2><ul class="notes">{notes}</ul></section>' if notes else ""}
{f'<section><h2>Notes from the author of this report</h2><ul class="notes">{from_author}</ul></section>' if from_author else ""}
<details><summary>What do the words mean?</summary><dl>{meaning}</dl></details>
<details open><summary>Where do these results come from?</summary><dl>{
    "".join(f"<dt>{name}</dt><dd>{escape(value)}</dd>" for name, value in facts)}</dl></details>
</main>
</body>
</html>
"""


STYLE = """
:root { color-scheme: dark; --board: #08402f; --deep: #052c20; --rule: #14543f; --ink: #f4f7ee; --soft: #c0d8ca;
  --bad: #ff9273; --part: #ffd873; --good: #8be8b4; --unclear: #b9d2ff; --mono: "Fira Mono", ui-monospace, "DejaVu Sans Mono", Menlo, Consolas, monospace; }
* { box-sizing: border-box; }
body { margin: 0; background: var(--board); color: var(--ink); font: 18px/1.5 "Fira Sans", system-ui, "Noto Sans", sans-serif; }
main { max-width: 860px; margin: 0 auto; padding: 24px 24px 60px; }
header { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 18px; } header p { margin: 0; }
.label { padding: 0 9px; border: 1.5px solid var(--part); border-radius: 3px; color: var(--part); font-size: 15px; }
h1 { max-width: 17em; margin: 38px 0 14px; font-size: clamp(32px, 6vw, 50px); line-height: 1.12; text-wrap: balance; }
.total { margin: 24px 0 8px; } .counts { display: flex; flex-wrap: wrap; gap: 6px 26px; margin: 0 0 22px; padding: 0; list-style: none; font-size: 17px; font-weight: 700; }
.counts li { display: flex; align-items: center; gap: 8px; } .counts b { font-size: 46px; line-height: 1; }
.warning { margin: 26px 0 0; padding: 14px 18px; border: 2px solid var(--part); border-radius: 4px; background: var(--deep); }
h2 { margin: 0; font-size: 26px; line-height: 1.3; } section { margin-top: 48px; } section p { margin: 4px 0 0; }
code { font: .92em var(--mono); overflow-wrap: anywhere; } .soft { color: var(--soft); }
.bad { color: var(--bad); } .part { color: var(--part); } .good { color: var(--good); } .unclear { color: var(--unclear); }
.outputs { margin: 14px 0 0; padding: 0; list-style: none; } .outputs li { padding: 18px 0; border-top: 1px solid var(--rule); }
h3 { margin: 0; font-size: 20px; line-height: 1.3; } h3 span { font-size: 16px; font-weight: 400; } .outputs .result { margin: 8px 0; } em { color: var(--soft); }
i { flex: none; display: inline-block; width: 26px; height: 26px; border: 2px solid; border-radius: 50%; font: 700 15px/22px system-ui, sans-serif; text-align: center; }
table { width: 100%; margin-top: 16px; border-collapse: collapse; table-layout: fixed; background: var(--deep); }
caption { padding-bottom: 8px; color: var(--soft); text-align: left; } th, td { padding: 12px 14px; border-top: 1px solid var(--rule); text-align: left; font-weight: 400; }
thead th { border: 0; color: var(--soft); font-size: 16px; } th:first-child { width: 43%; } .result { display: block; margin-top: 3px; font-size: 15px; font-weight: 700; }
.result i { width: 19px; height: 19px; font-size: 11px; line-height: 15px; } td { font-weight: 600; } td:not([class]) { color: var(--soft); font-weight: 400; } .about td { padding-top: 0; border: 0; font-size: 16px; } table + p { font-size: 16px; }
details { margin-top: 10px; padding: 0 20px; background: var(--deep); } section + details { margin-top: 40px; } summary { padding: 14px 0; font-weight: 600; cursor: pointer; }
summary:focus-visible { outline: 3px solid var(--part); } dl { margin: 0; padding-bottom: 16px; } dt { margin-top: 10px; color: var(--soft); } dd { margin: 0; overflow-wrap: anywhere; } .notes { padding-left: 22px; } .notes li { margin: 8px 0; }
@media (max-width: 600px) { body { font-size: 17px; } main { padding: 16px 16px 40px; } h1 { margin-top: 24px; } .outputs li { padding: 15px 0; } th, td { padding: 11px 6px; font-size: 15px; }
  thead th { font-size: 13px; } th:first-child { width: 41%; padding-left: 10px; } .result { font-size: 13px; } .result i { display: none; } .about td { padding-left: 10px; font-size: 15px; } }
@media (max-width: 340px) { th, td { padding: 10px 3px; font-size: 13px; } }
@media print { :root { color-scheme: light; --board: #fff; --deep: #fff; --rule: #999; --ink: #000; --soft: #333; --bad: #a3230d; --part: #6d4a00; --good: #0b6033; --unclear: #1c3f86; } }
"""


def write(path, html):
    """Writes the page. An older one stays as it is until the new one is complete."""
    path = Path(os.path.realpath(path))  # if it is a link, the link stays
    if path.exists():
        open(path, "ab").close()  # stops if the user has write-protected the page. This changes nothing in it
    part = path.with_name(f"{path.name}.{os.getpid()}.part")
    # Like in saved.py: "x" stops if there is a file with this name, and "replace" is for half an emoji
    with open(part, "x", encoding="utf-8", errors="replace") as file:
        try:
            if path.exists():
                shutil.copymode(path, part)  # a page that only its owner can read stays like that
            file.write(html)
            file.flush()
            part.replace(path)
        finally:
            part.unlink(missing_ok=True)


@own_exit_code
def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="bugcheck-report", description="Turns the results that bugcheck --json saved into one report page.",
        epilog="Several files must be about the same version of the same project, from the same version of bugcheck.")
    parser.add_argument("results", type=Path, nargs="+", help="the saved results, one or more JSON files")
    parser.add_argument("page", type=Path, help="the HTML file to write. An older file with this name is replaced")
    parser.add_argument("--texts", type=Path, metavar="FILE",
                        help="your own texts, a JSON file: the most serious problem in one sentence, what each signal does, "
                             "and how to fix it. bugcheck never changes this file, so it still works after a new run. "
                             "docs/details.md shows how to write it")
    args = parser.parse_args(argv)
    where = args.results[0]
    try:
        if args.page.suffix.lower() not in (".html", ".htm"):
            raise BadFile(f"{args.page} must end with .html")
        files = []
        for where in args.results:
            files.append(read(where))
        where = ", ".join(map(str, args.results))
        data, texts, remarks = together(files), NO_TEXTS, []
        if args.texts:
            where = args.texts
            texts, remarks = fit(read_texts(where), data)
        html = page(data, texts)  # everything is checked before the page is written
        where = args.page
        write(where, html)
    except (BadFile, OSError) as error:
        print(f"{where}: {error}\nNo page was written.", file=sys.stderr)
        if args.page.exists():
            print(f"{args.page} is an older page. Do not use it for these results.", file=sys.stderr)
        return 2
    for remark in remarks:
        print(f"{args.texts}: {remark}", file=sys.stderr)
    print(f"Wrote {args.page}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
