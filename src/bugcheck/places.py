"""Finds the places in a Verilog module where bugcheck may plant one small bug.

    python -m bugcheck.places rtl/fifo.v [--module fifo]

There are four kinds of bugs:

    turned comparison   == to !=, > to <=, < to >=, >= to <
    removed not         !full to full
    and/or swap         && to ||, and back
    deleted line        busy_reg <= 1; to ;

Only "assign" lines and blocks that start with "always @(posedge ...)" or "always @(negedge ...)" are edited. If it is
not sure how to read a line, there is no place in it. Everything that is skipped is counted, with the reason.

This only reads and edits text. It plants nothing in a project and runs nothing.
"""

import argparse
import bisect
import re
import sys
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from bugcheck.verilog import CLOSING, NETS, OPENING, TOKEN, VerilogError, closing, read_module, tokenize

COMPARISON, NOT, AND_OR, DELETED = KINDS = ("turned comparison", "removed not", "and/or swap", "deleted line")
TURNED = {"==": "!=", ">": "<=", "<": ">=", ">=": "<"}
SWAPPED = {"&&": "||", "||": "&&"}

# The tokens in verilog.py have only one character each. The longest operator is tried first, so "!=" is not a "not".
OPERATORS = sorted(
    "<<<= >>>= <<= >>= === !== ==? !=? <-> |-> |=> ->> <<< >>> &&& -> => ** && || == != <= >= << >> "
    "+= -= *= /= %= &= |= ^= ~& ~| ~^ ^~ ++ -- :: +: -: ##".split(), key=len, reverse=True)
KIND_OF = {**dict.fromkeys([*TURNED, "!=", "===", "!==", "==?", "!=?"], COMPARISON), "!": NOT, "~": NOT,
           **dict.fromkeys(SWAPPED, AND_OR), "<=": DELETED}

# Why a place is skipped
OUTSIDE = "not in an assign line or a clocked always block"
HEADER = "in the head of the module"
IFDEF = "inside an `ifdef"
MACRO = "in a macro"
GENERATE = "decides what is built (generate)"
LOOP = "in the head of a loop"
WIDTH = "in a width or a repeat count"
DELAY = "in a delay or an event"
PRINT = "in a call of a task, such as $display, or in an assertion"
LESS_OR_EQUAL = 'this "<=" means less or equal'
NOT_A_KIND = "this comparison is not one of the kinds"
TILDE = 'only "!" is a "not"'
NOT_SURE = "not sure how to read this line"
LOST = "not sure how to read the module from here on"

LINE_DIRECTIVES = {"`define", "`undef", "`include", "`timescale", "`line", "`pragma", "`default_nettype", "`resetall",
                   "`celldefine", "`endcelldefine"}
CONDITIONS = {"`ifdef", "`ifndef", "`elsif", "`else", "`endif"}
# From the first word to the last one, nothing is edited.
BLOCKS = {"function": "endfunction", "task": "endtask", "specify": "endspecify", "property": "endproperty",
          "sequence": "endsequence", "covergroup": "endgroup", "clocking": "endclocking", "class": "endclass",
          "checker": "endchecker", "primitive": "endprimitive", "table": "endtable"}
GATES = {"and", "nand", "or", "nor", "xor", "xnor", "buf", "not", "bufif0", "bufif1", "notif0", "notif1", "nmos", "pmos",
         "cmos", "rnmos", "rpmos", "rcmos", "tran", "tranif0", "tranif1", "rtran", "rtranif0", "rtranif1", "pullup", "pulldown"}
ASSERTIONS = {"assert", "assume", "cover", "restrict", "expect"}
DECLARATIONS = {"integer", "int", "reg", "logic", "bit", "real", "time", "realtime", "genvar", "byte", "shortint",
                "longint", "localparam", "parameter", "automatic", "static", "var", "wire", "string", "event", "const"}
# None of these can stand inside a statement or an expression, so a ";" is missing or hidden in a macro.
STRUCTURE = {"begin", "end", "if", "else", "case", "casez", "casex", "endcase", "for", "always", "always_ff",
             "always_comb", "always_latch", "initial", "assign", "generate", "endgenerate", "module", "endmodule",
             "fork", "join", *BLOCKS, *BLOCKS.values()}


@dataclass(frozen=True)
class Place:
    kind: str
    line: int  # the first line of the edit, counted from 1
    start: int  # the edit replaces text[start:end] by "new"
    end: int
    new: str


@dataclass(frozen=True)
class Skipped:
    kind: str
    line: int
    reason: str


@dataclass
class Found:
    module: str
    places: list = field(default_factory=list)
    skipped: list = field(default_factory=list)
    uses: dict = field(default_factory=dict)  # the modules that are built into it, and if they are in the same file


class Lost(Exception):
    """The structure of the module is not clear here."""


def find_places(text, wanted=None):
    """All places in one module. "wanted" is its name, needed only if the file has several."""
    module = read_module(text, wanted)
    tokens = join_operators(tokenize(text))
    names = [tokens[i + 1 + (tokens[i + 1].text in ("automatic", "static"))].text
             for i, token in enumerate(tokens[:-2]) if token.text in ("module", "macromodule")]
    if names.count(module.name) > 1:
        raise VerilogError(f"the file has more than one module {module.name}, so it is not clear which one is meant")
    last = next(i for i, token in enumerate(tokens) if token.start == module.end)
    first = max(i for i in range(last) if tokens[i].text in ("module", "macromodule"))
    depth, inside = tokens[first].depth, tokens[first:last]
    in_macro, conditions = directives(text)

    reasons, usable = {}, []
    for token in inside:
        if any(start <= token.start < end for start, end in in_macro):
            reasons[token.start] = MACRO
        elif token.depth > depth:
            reasons[token.start] = IFDEF
        else:
            usable.append(token)
    reader = Reader(usable, conditions)
    reader.read()

    found, lines = Found(module.name, uses={name: name in names for name in reader.uses}), Lines(text)
    for token in inside:
        kind = KIND_OF.get(token.text) if token.kind == "other" else None
        if kind is None:
            continue
        if token.start in reader.deleted:
            start, end = reader.deleted[token.start]
            # The line breaks stay, so messages from the simulator still point to the right line.
            found.places.append(Place(DELETED, lines.number(start), start, end, "\n" * text.count("\n", start, end)))
        elif token.start in reader.allowed and (token.text in TURNED or token.text in SWAPPED or token.text == "!"):
            new = TURNED.get(token.text) or SWAPPED.get(token.text, "")
            found.places.append(Place(kind, lines.number(token.start), token.start, token.end,
                                      keep_apart(text, token.start, token.end, new)))
        else:
            reason = reasons.get(token.start) or reader.reasons.get(token.start)
            if not reason:
                reason = {"<=": LESS_OR_EQUAL, "~": TILDE}.get(token.text, NOT_A_KIND)
            found.skipped.append(Skipped(kind, lines.number(token.start), reason))
    return found


def plant(text, place):
    """The whole text with this one edit."""
    return text[:place.start] + place.new + text[place.end:]


def before_and_after(text, place):
    """The lines of the edit, as they are and as they become, without the space around them."""
    begin = text.rfind("\n", 0, place.start) + 1
    end = text.find("\n", place.end)
    end = len(text) if end < 0 else end
    after = text[begin:place.start] + place.new + text[place.end:end]
    return tuple("\n".join(line.strip() for line in lines.split("\n") if line.strip())
                 for lines in (text[begin:end], after))


class Lines:
    def __init__(self, text):
        self.breaks = [match.start() for match in re.finditer("\n", text)]

    def number(self, position):
        return bisect.bisect_left(self.breaks, position) + 1


def keep_apart(text, start, end, new):
    """Adds a space where the new operator would melt together with its neighbour: "a && &b" must not become "a &&&b"."""
    before, after = text[start - 1:start], text[end:end + 1]
    signs = set("&|=<>!~^+-*")
    if not new:
        return " " if before in signs and after in signs else ""
    return " " * (before in signs) + new + " " * (after in signs - set("!~"))


def join_operators(tokens):
    joined, i = [], 0
    while i < len(tokens):
        stop = i + 1
        if tokens[i].kind == "other" and not tokens[i].text[0].isalnum():
            near = tokens[i].text
            for after in tokens[i + 1 : i + 4]:
                if after.start != tokens[i].start + len(near) or after.kind != "other":
                    break
                near += after.text
            for operator in OPERATORS:
                if near.startswith(operator):
                    size, stop = len(operator), i
                    while size > 0:
                        size -= len(tokens[stop].text)
                        stop += 1
                    if size == 0:
                        break
                    stop = i + 1  # it would cut a longer token into two
        joined.append(tokens[i]._replace(text="".join(token.text for token in tokens[i:stop]), end=tokens[stop - 1].end))
        i = stop
    return joined


def directives(text):
    """Where the lines of `define and similar stand, and where `ifdef, `else and `endif stand."""
    lines, conditions, end = [], [], 0
    for match in TOKEN.finditer(text):
        if match.lastgroup != "directive" or match.start() < end:
            continue
        if match.group() in CONDITIONS:
            conditions.append(match.start())
        elif match.group() in LINE_DIRECTIVES:
            end = re.compile(r"(?:\\\r?\n|[^\n])*").match(text, match.start()).end()  # "\" goes on in the next line
            lines.append((match.start(), end))
    return lines, conditions


class Reader:
    """Follows the structure of a module and notes which operators may be edited.

    Each method that reads something takes the index of its first token, and returns the index after its last one.
    """

    def __init__(self, tokens, conditions):
        self.tokens, self.conditions = tokens, conditions
        self.allowed = set()  # where operators stand that may be edited
        self.deleted = {}  # where a "<=" stands, and which text goes away with it
        self.reasons = {token.start: OUTSIDE for token in tokens}
        self.uses = {}  # the names of modules that are built in here, in order

    def text(self, i):
        return self.tokens[i].text if i < len(self.tokens) else ""

    def kind(self, i):
        return self.tokens[i].kind if i < len(self.tokens) else ""

    def group(self, i):
        """After the bracket that closes the one at i."""
        return closing(self.tokens, i) + 1

    def until(self, i, *words):
        """The next of these words that is not inside brackets."""
        while i < len(self.tokens):
            word = self.text(i)
            if word in words:
                return i
            if word in CLOSING or self.kind(i) == "name" and word in STRUCTURE:
                raise Lost
            i = self.group(i) if word in OPENING else i + 1
        raise Lost

    def mark(self, start, end, reason):
        for token in self.tokens[start:end]:
            self.reasons[token.start] = reason
            self.allowed.discard(token.start)
            self.deleted.pop(token.start, None)

    # The module

    def read(self):
        start = 0  # of the part that it reads at the moment
        try:
            i = self.until(1, ";") + 1
            self.mark(0, i, HEADER)
            while i < len(self.tokens):
                start = i
                i = self.item(i)
        except (Lost, VerilogError, RecursionError):
            self.mark(start, len(self.tokens), LOST)

    def item(self, i):
        word = self.text(i)
        if word in (";", "generate", "endgenerate"):
            return i + 1
        if word == "(" and self.text(i + 1) == "*":
            return self.group(i)
        if self.kind(i) == "directive":
            return self.macro(i)
        if self.kind(i) == "name" and self.text(i + 1) == ":" and self.text(i + 2) in ASSERTIONS | {"begin"}:
            return self.item(i + 2)
        if word == "begin":
            i = self.name_after(i + 1)
            while self.text(i) != "end":
                i = self.item(i)
            return self.name_after(i + 1)
        if word == "if":
            i = self.head(i + 1, GENERATE)
            i = self.item(i)
            return self.item(i + 1) if self.text(i) == "else" else i
        if word == "for":
            return self.item(self.head(i + 1, GENERATE))
        if word == "case":
            i = self.head(i + 1, GENERATE)
            while self.text(i) != "endcase":
                start, i = i, self.label(i)
                self.mark(start, i, GENERATE)
                i = self.item(i)
            return i + 1
        if word == "assign":
            return self.assign(i + 1)
        if word == "always" and self.is_clocked(i + 1):
            return self.statement(self.group(i + 2), True)
        if word in ("always", "always_ff", "always_comb", "always_latch", "initial", "final") or word in ASSERTIONS:
            return self.statement(i + (word not in ASSERTIONS), False)
        if word in BLOCKS:
            while self.text(i) != BLOCKS[word]:
                if i >= len(self.tokens):
                    raise Lost
                i += 1
            return self.name_after(i + 1)
        if word in STRUCTURE:
            raise Lost
        end = self.until(i, ";")  # a declaration, or a part that is built in: "fifo #(.SIZE(4)) my_fifo (...);"
        after = i + 1
        if self.text(after) == "#":  # only look, and mark nothing
            after = self.group(after + 1) if self.text(after + 1) == "(" else after + 2
        if self.kind(i) == self.kind(after) == "name" and word not in GATES | NETS | DECLARATIONS:
            after += 1
            while self.text(after) == "[":
                after = self.group(after)
            if self.text(after) == "(":
                self.uses[word] = True
        return end + 1

    def name_after(self, i):
        """After the name in "begin : name"."""
        return i + 2 if self.text(i) == ":" else i

    def head(self, i, reason):
        """The brackets after "if", "for" and "case", which are not edited."""
        if self.text(i) != "(":
            raise Lost
        end = self.group(i)
        self.mark(i, end, reason)
        return end

    def macro(self, i):
        """After a macro such as `WIDTH or `MAX(a, b)."""
        end = self.group(i + 1) if self.text(i + 1) == "(" else i + 1
        self.mark(i, end, MACRO)
        return end

    def is_clocked(self, i):
        """Is this "@(posedge clk)" or "@(posedge clk or negedge reset_n)"?"""
        if self.text(i) != "@" or self.text(i + 1) != "(":
            return False
        end, i, edge = self.group(i + 1) - 1, i + 2, True
        while i < end:
            if edge and self.text(i) not in ("posedge", "negedge"):
                return False
            edge = self.text(i) in ("or", ",")
            i = self.group(i) if self.text(i) in OPENING else i + 1
        return True

    def assign(self, i):
        if self.text(i) == "(":  # how strong the signal is
            i = self.group(i)
        i = self.delay(i)
        while True:
            i = self.until(i, "=", ";")
            if self.text(i) == ";":
                raise Lost
            start, i = i + 1, self.until(i + 1, ",", ";")
            self.expression(start, i)
            if self.text(i) == ";":
                return i + 1

    # Inside an always block

    def statement(self, i, edit, bare=True):
        """One statement. "edit" is False in blocks that are not edited. "bare": nothing such as (* keep *) before it."""
        word = self.text(i)
        if i >= len(self.tokens):
            raise Lost
        if word == ";":
            return i + 1
        if word == "(" and self.text(i + 1) == "*":
            return self.statement(self.group(i), edit, bare=False)
        if word == "begin":
            i = self.name_after(i + 1)
            while self.text(i) != "end":
                i = self.statement(i, edit)
            return self.name_after(i + 1)
        if self.kind(i) == "name" and self.text(i + 1) == ":":  # a name for the next statement
            return self.statement(i + 2, edit, bare=False)
        if word == "fork":
            while self.text(i) not in ("join", "join_any", "join_none"):
                if i >= len(self.tokens):
                    raise Lost
                i += 1
            return i + 1
        if word in ("unique", "unique0", "priority"):
            return self.statement(i + 1, edit, bare)
        if word == "if":
            while True:  # not one call for each "else if", because there can be hundreds
                i = self.statement(self.condition(i + 1, edit), edit)
                if self.text(i) != "else":
                    return i
                if self.text(i + 1) != "if":
                    return self.statement(i + 1, edit)
                i += 1
        if word in ("case", "casez", "casex"):
            i = self.condition(i + 1, edit)
            i += self.text(i) == "inside"
            while self.text(i) != "endcase":
                start, i = i, self.label(i)
                if edit:
                    self.expression(start, i)
                i = self.statement(i, edit)
            return i + 1
        if word in ("for", "foreach", "while", "repeat"):
            return self.statement(self.head(i + 1, LOOP) if edit else self.group(i + 1), edit)
        if word == "forever":
            return self.statement(i + 1, edit)
        if word in ("#", "@"):
            return self.statement(self.delay(i), edit)
        if word == "wait" and self.text(i + 1) == "(":
            end = self.group(i + 1)
            self.mark(i, end, DELAY)
            return self.statement(end, edit)
        if word in ASSERTIONS:
            return self.assertion(i)
        if word in DECLARATIONS:
            return self.until(i, ";") + 1
        if self.kind(i) == "directive":
            start, i = i, self.macro(i)
            if self.text(i) == ";":
                return i + 1
            whole = self.text(i - 1) == ")" and self.text(i - 2) == ";"  # `debug(count <= 0;)
            if whole or not edit or self.kind(i) == "name" and self.text(i) in STRUCTURE:
                return i
            end = self.until(i, ";") + 1  # maybe the macro hides a ";", so this could be one line or two
            self.mark(start, end, NOT_SURE)
            return end
        if not edit:
            return self.until(i, ";") + 1
        return self.assignment(i, bare)

    def condition(self, i, edit):
        """The brackets after "if" and "case"."""
        if self.text(i) != "(":
            raise Lost
        end = self.group(i)
        if edit:
            self.expression(i, end)
        return end

    def label(self, i):
        """After the ":" of a label in a case. A "? :" can stand before it."""
        if self.text(i) == "default":
            return i + 1 + (self.text(i + 1) == ":")
        questions = 0
        while True:
            i = self.until(i, ":", "?", ";")
            if self.text(i) == ";" or self.text(i) == ":" and not questions:
                break
            questions += 1 if self.text(i) == "?" else -1
            i += 1
        if self.text(i) == ";":
            raise Lost
        return i + 1

    def assertion(self, i):
        start = i
        while self.text(i) != "(":
            if self.kind(i) != "name":
                raise Lost
            i += 1
        i = self.group(i)
        if self.text(i) not in (";", "else"):
            i = self.statement(i, False)
        elif self.text(i) == ";":
            i += 1
        if self.text(i) == "else":
            i = self.statement(i + 1, False)
        self.mark(start, i, PRINT)
        return i

    def delay(self, i):
        """After "#1", "#(DELAY)", "@(posedge clk)" or nothing."""
        while self.text(i) in ("#", "@"):
            start = i
            if self.text(i + 1) == "(":
                i = self.group(i + 1)
            elif self.kind(i + 1) == "directive":
                i = self.macro(i + 1)
            else:
                i += 2
            self.mark(start, i, DELAY)
        return i

    def assignment(self, i, bare):
        start = i
        if self.text(i).startswith("$"):  # $display
            end = self.until(i, ";")
            self.mark(start, end, PRINT)
            return end + 1
        if self.kind(i) != "name" and self.text(i) != "{":
            raise Lost
        if self.text(i) == "{":
            i = self.group(i)
        else:  # name, name[3], name.part[3]
            i += 1
            while self.text(i) in ("[", ".", "::"):
                i = self.group(i) if self.text(i) == "[" else i + 2
        operator, sign = i, self.text(i)
        end = self.until(i, ";")
        if sign not in ("<=", "=") and not (len(sign) > 1 and sign.endswith("=") and KIND_OF.get(sign) is None):
            self.mark(start, end, PRINT if sign in ("(", ";") else NOT_SURE)  # a call of a task, or i++
            return end + 1
        sure = self.expression(start, operator)
        value = self.delay(operator + 1)
        sure = self.expression(value, end) and value < end and sure
        where = self.tokens[start].start, self.tokens[end].start
        if any(where[0] < condition < where[1] for condition in self.conditions):
            self.reasons[self.tokens[operator].start] = IFDEF  # a part of the line is inside
        elif sign == "<=" and sure and bare:
            self.deleted[self.tokens[operator].start] = where
        else:
            self.reasons[self.tokens[operator].start] = NOT_SURE
        return end + 1

    def expression(self, start, end):
        """Allows the edits between start and end. Returns False if it is not sure how to read it."""
        for i in range(start, end - 1):
            if self.is_value(i, before=True) and self.is_value(i + 1, before=False):
                self.mark(start, end, NOT_SURE)  # two values without an operator: maybe a macro hides something
                return False
        for token in self.tokens[start:end]:
            self.allowed.add(token.start)
            self.reasons.pop(token.start, None)
        for i in range(start, end):
            if self.text(i) == "<=":
                self.allowed.discard(self.tokens[i].start)
            elif self.kind(i) == "directive":
                self.macro(i)
            elif self.text(i) == "[" and self.is_range(i):
                self.mark(i, self.group(i), WIDTH)
            elif self.text(i) == "{" and i > start and self.is_value(i - 1, before=True):
                # {4{x}}: the brackets around it opened before the number
                self.mark(self.opened_before(i, start), i, WIDTH)
            elif self.text(i) == "'" and i > start and self.text(i - 1) == ")":
                self.mark(self.opening(i - 1, start), i, WIDTH)
        return True

    def is_value(self, i, before):
        """Can a value end here (before=True), or start here?"""
        word, kind = self.text(i), self.kind(i)
        if kind == "name":
            return word not in ("inside", "posedge", "negedge", "or", "with", "dist", "tagged", "matches")
        if kind in ("string", "directive"):
            return True
        if kind == "other" and (word[0].isdigit() or word[0] == "$" and not before):
            return True
        if before:
            return word in (")", "]", "}")
        return False

    def is_range(self, i):
        """[7:0] and [i +: 8], but not [a ? 1 : 0]."""
        end, i, questions = self.group(i) - 1, i + 1, 0
        while i < end:
            if self.text(i) in ("+:", "-:") or self.text(i) == ":" and not questions:
                return True
            questions += (self.text(i) == "?") - (self.text(i) == ":")
            i = self.group(i) if self.text(i) in OPENING else i + 1
        return False

    def opened_before(self, i, start):
        """The index of the bracket around the token at i."""
        depth = 0
        while i > start:
            i -= 1
            depth += (self.text(i) in CLOSING) - (self.text(i) in OPENING)
            if depth < 0:
                return i
        return start

    def opening(self, i, start):
        """The index of the bracket that the one at i closes."""
        depth = 0
        while i >= start:
            depth += (self.text(i) in CLOSING) - (self.text(i) in OPENING)
            if depth == 0:
                return i
            i -= 1
        return start


def why_none(found):
    """Why a module has no place. bugcheck never chooses another module by itself."""
    why = "This module only connects other modules."
    if found.skipped:
        why = "Everything in this module that could be a place is skipped. The reasons are below."
    if not found.uses:
        return why if found.skipped else "This module has nothing that these four kinds of bugs could change."
    here = [name for name, same_file in found.uses.items() if same_file]
    others = [name for name, same_file in found.uses.items() if not same_file]
    return (f"{why} It uses these. " + f"In this file: {', '.join(here)}. " * bool(here)
            + f"Not in this file: {', '.join(others)}. " * bool(others) + "To plant a bug, choose one of them.")


def show(text, found):
    count = Counter(place.kind for place in found.places)
    lines = [f"module {found.module}: {len(found.places)} places", ""]
    if not found.places:
        lines += [why_none(found), ""]
    for number, place in enumerate(found.places, 1):
        before, after = before_and_after(text, place)
        lines += [f"{number}. line {place.line}, {place.kind}", f"    {before}".replace("\n", "\n    "),
                  f"    {after}".replace("\n", "\n    "), ""]
    lines += [f"{kind}: {count[kind]}" for kind in KINDS]
    lines += ["", f"Skipped: {len(found.skipped)}"]
    for (kind, reason), number in sorted(Counter((each.kind, each.reason) for each in found.skipped).items()):
        lines.append(f"  {number} x {kind}: {reason}")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m bugcheck.places", description="Lists the places for planted bugs.")
    parser.add_argument("file", type=Path)
    parser.add_argument("--module", help="needed only if the file has several modules")
    options = parser.parse_args(argv)
    try:
        text = options.file.read_bytes().decode("utf-8", "surrogateescape")
        found = find_places(text, options.module)
    except (OSError, VerilogError) as error:
        print(f"{options.file}: {error}", file=sys.stderr)
        return 2
    print(show(text, found).encode("utf-8", "replace").decode())
    return 0


if __name__ == "__main__":
    sys.exit(main())
