"""Finds out what a design does with its own outputs: where it sets them, reads them, or only watches them.

Tests are not the only thing that can look at an output. A design can check itself, with an assertion
or with a checker that is one of its parts. Such a check must see the wrong value too, or bugcheck would
say that nobody checks this output. If it is not clear what the design does with an output, the output
is marked as unsure, and a break that the tests miss then proves nothing.
"""

import functools
import os
import re
from pathlib import Path

from bugcheck.runner import NOT_COPIED
from bugcheck.verilog import (CLOSING, DIRECTIONS, NETS, OPENING, VARIABLES, VerilogError, closing, find_uses,
                              read_module)

# What a place in the design does with a name.
SETS, READS, WATCHES, DECLARES, UNCLEAR = "sets", "reads", "watches", "declares", "unclear"

PRINTS = r"\$(f?(display|write|strobe|monitor)[bho]?|error|warning|info|fatal|stop|finish)"

# A block with only these words outside brackets can print or stop the simulation, but not change the design.
WATCHING = re.compile(
    r"always(_ff|_comb|_latch)?|initial|final|begin|end|if|else|for|repeat|case[xz]?|endcase|default"
    rf"|assert|assume|cover|property|[;:@*#(]|\d[\w.]*|'\w+|{PRINTS}")

# After these words, a bracket only reads what is in it.
READING = re.compile(rf"if|while|repeat|wait|foreach|return|case[xz]?|[@#]|{PRINTS}")


class Parts:
    """The modules in a project's files. They show which ports of a part are inputs, and which are outputs."""

    def __init__(self, project):
        self.files = {}  # for each module name, the files that define it
        for folder, folders, names in os.walk(project):
            folders[:] = sorted(set(folders) - NOT_COPIED(folder, folders))
            for name in sorted(names):
                path = Path(folder, name)
                if path.suffix in (".v", ".sv", ".vh", ".svh") and path.is_file():
                    text = path.read_text(errors="replace")
                    for module in re.findall(r"^\s*module\s+(?:automatic\s+)?(\w+)", text, re.M):
                        self.files.setdefault(module, []).append(path)

    @functools.cache
    def ports(self, name):
        """The direction of each port. None if the module is not in the project, or if its versions differ."""
        try:
            found = [read_module(path.read_text(errors="replace"), name).ports for path in self.files.get(name, [])]
        except (VerilogError, IndexError):  # IndexError: the file ends in the middle
            return None
        return found[0] if found and all(ports == found[0] for ports in found) else None


def sort_uses(module, ports_of=lambda name: None):
    """Notes for each output of the module where the design watches it and where it reads it.

    ports_of gives the direction of each port of another module, or None if that is not known.
    """
    around = brackets(module.body)
    if around is None:
        for output in module.outputs:
            output.unsure = True
        return
    design = Design(module.body, around, ports_of)
    outputs = {output.name for output in module.outputs}
    for output in module.outputs:
        places = design.sort(output.name, has_value=bool(output.initial))
        output.watched, output.read, output.unsure = places[WATCHES], places[READS], bool(places[UNCLEAR])
        # After "assign busy = busy_reg;", both names are the same signal. So who reads or checks busy_reg counts, too.
        followed = {output.name}
        while (place := design.copied(places[SETS])) is not None:
            name = module.body[place].text
            is_signal = name in outputs or name in design.declared_names and module.ports.get(name) is None
            if name in followed or not is_signal:
                break
            followed.add(name)
            places = design.sort(name)
            output.copies |= (places[WATCHES] | places[READS]) - {place}
            output.unsure |= bool(places[UNCLEAR])


class Design:
    """The code of a module, as a list of tokens. A place is an index in that list."""

    def __init__(self, tokens, around, ports_of):
        self.tokens, self.around, self.ports_of = tokens, around, ports_of
        self.declared, self.assigned, self.right = statements(tokens, around)
        self.declared_names = {tokens[i].text for i in self.declared}
        self.checks = checks(tokens, around)

    def sort(self, name, has_value=False):
        """The places that use this name, by what they do with it."""
        places = {role: set() for role in (SETS, READS, WATCHES, DECLARES, UNCLEAR)}
        for i, short in find_uses(self.tokens, name):
            places[self.role(i, short)].add(i)
        if not places[SETS] and len(places[UNCLEAR]) == 1 and not has_value:  # so this must be what sets it
            places[SETS], places[UNCLEAR] = places[UNCLEAR], set()
        return places

    def role(self, i, short):
        tokens, around = self.tokens, self.around
        if i in self.checks:
            return WATCHES
        if i in self.assigned:
            return SETS
        if i in self.declared:
            return DECLARES
        outermost = i
        while around[outermost] is not None:
            outermost = around[outermost]
        if outermost in self.right:
            return READS
        if outermost == i:
            return UNCLEAR  # such as "q++;"
        if not short and not (tokens[i - 1].text in ("(", ",", "{") and tokens[i + 1].text in (")", ",", "}", "[")):
            return READS  # as part of an expression, or as an index

        # It stands alone in a bracket. That can be a connection to a port of a part.
        port, opened = tokens[i].text if short else None, around[i]
        while opened is not None and tokens[opened].text == "{":  # .port({a, b})
            opened = around[opened]
        if opened is None:
            return UNCLEAR
        if port is None and around[opened] is not None and tokens[opened - 2].text == ".":  # .port(busy)
            port, opened = tokens[opened - 1].text, around[opened]
        if around[opened] is not None or READING.fullmatch(tokens[opened - 1].text):
            return READS  # in an expression, a condition or a message
        if port is None:
            port = sum(tokens[j].text == "," and around[j] == opened for j in range(opened, i))
        ports = self.ports_of(self.part(opened)) or {}
        if ports and set(ports.values()) == {"input"}:
            return WATCHES
        return {"input": READS, "output": SETS}.get(ports.get(port), UNCLEAR)

    def part(self, opened):
        """The module of the part whose list of connections starts here, or None."""
        name = opened - 1  # the part's own name, which can have a range
        while self.tokens[name].text == "]":
            name = self.around[name] - 1
        module = name - 1
        if self.tokens[module].text == ")" and self.tokens[self.around[module] - 1].text == "#":  # parameters: #( ... )
            module = self.around[module] - 2
        both_names = self.tokens[name].kind == self.tokens[module].kind == "name"
        return self.tokens[module].text if both_names else None

    def copied(self, places):
        """Where "busy_reg" stands in "assign busy = busy_reg;", if this is the only place that sets busy."""
        if len(places) == 1:
            i = min(places)
            words = [token.text for token in self.tokens[i - 1 : i + 4]]
            if words[:1] == ["assign"] and words[4:] in ([";"], [","]):
                return i + 2
        return None


def brackets(tokens):
    """For each token, the place of the bracket that it is in, or None. A closing bracket is still inside.

    Returns nothing if the brackets do not match, which can happen with an `ifdef between them.
    """
    around, now = [], [None]
    for i, token in enumerate(tokens):
        around.append(now[-1])
        if token.text in OPENING:
            now.append(i)
        elif token.text in CLOSING:
            opened = now.pop()
            if opened is None or tokens[opened].text + token.text not in ("()", "[]", "{}"):
                return None
    return around if now == [None] else None


def statements(tokens, around):
    """The places where names are declared, those that get a value, and those on the right side of a "=".

    In "wire [3:0] next = count + 1;" the first place counts as both declared and set.
    """
    declared, assigned, right = set(), set(), set()
    declares, on_right, questions, changed = False, False, 0, set()  # about the statement that we are in
    for i, token in enumerate(tokens):
        if around[i] is not None:
            continue
        if token.text == ";":
            declares, on_right, questions, changed = False, False, 0, set()
        elif token.text == ",":
            on_right = False
        elif token.text == ":" and not questions:  # this was no statement, but a case label such as "count <= 3:"
            assigned, right, on_right, changed = assigned - changed, right | changed, False, set()
        elif on_right:
            right.add(i)
            questions += (token.text == "?") - (token.text == ":")
        elif token.text in NETS | VARIABLES | DIRECTIONS:
            declares = True
        elif token.text == "=":
            on_right, changed = True, changed | names_before(tokens, around, i)
            assigned |= changed
        elif token.text == "return":
            on_right = True
        elif declares:
            declared.add(i)
    return declared, assigned, right


def names_before(tokens, around, equals):
    """The names that get a value: q in "q <= ..." and "q[3:0] = ...", carry and sum in "{carry, sum} = ..."."""
    last = equals - 1
    while tokens[last].text in ("<", ">", "+", "-", "*", "/", "%", "&", "|", "^", "!"):
        last -= 1
    while tokens[last].text == "]":
        last = around[last] - 1
    if tokens[last].text != "}":
        return {last}
    return {i for i in range(around[last] + 1, last) if tokens[around[i]].text == "{"}


def checks(tokens, around):
    """The places in assertions, and in blocks that can only print or stop the simulation."""
    places, last = set(), len(tokens) - 1
    for i, token in enumerate(tokens[:-1]):
        stop, following = i, tokens[i + 1].text
        if i in places:
            continue
        if re.match("`(ASSERT|ASSUME|COVER)", token.text) and following == "(":
            stop = closing(tokens, i + 1)
        elif token.kind != "name":
            continue
        elif token.text in ("assert", "assume", "cover", "restrict") and following in ("(", "property", "final", "#"):
            stop = next((j for j in range(i, last) if tokens[j].text == ";"), last)
        elif token.text in ("property", "sequence"):
            stop = next((j for j in range(i, last + 1) if tokens[j].text == "end" + token.text), i)
        elif re.fullmatch("always(_ff|_comb|_latch)?|initial|final", token.text) and around[i] is None:
            stop = end_of_block(tokens, i)
            for j in range(i, stop + 1):
                label = tokens[j - 1].text == ":" and tokens[j - 2].text in ("begin", "end")
                if around[j] is None and not label and not WATCHING.fullmatch(tokens[j].text):
                    stop = i  # it does something else, too
                    break
        if stop > i:
            places.update(range(i, stop + 1))
    return places


def end_of_block(tokens, start):
    """The place where an always or initial block ends."""
    depth, last = 0, len(tokens) - 1
    ends = {"end", "endcase", "join", "join_any", "join_none"}
    for i in range(start, last):
        word = tokens[i].text
        depth += (word in OPENING | {"begin", "case", "casex", "casez", "fork"}) - (word in CLOSING | ends)
        if depth == 0 and word in ends | {";"} and tokens[i + 1].text != "else":
            return i
    return last
