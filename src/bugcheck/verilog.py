"""Finds a Verilog module's outputs and rewrites the file with some of them broken.

To break the output "busy", every use of "busy" inside the module is renamed to an inner
signal, and "busy" itself gets a wrong value. The design's own logic keeps working. The wrong
value is seen by the outside world, and by checks inside the design (see uses.py).
"""

import re
from dataclasses import dataclass, field
from typing import NamedTuple

TOKEN = re.compile(
    r"""(?P<skip>\s+|//[^\n]*|/\*.*?\*/)
      | (?P<string>"(?:\\.|[^"\\])*")
      | (?P<directive>`\w+)
      | (?P<name>\\\S+|[A-Za-z_][\w$]*)
      | (?P<other>\$[\w$]+|\d[\w.]*|'[sS]?[bodhBODH]\s*[\da-fA-FxXzZ?_]+|.)""",
    re.X | re.S,
)
DIRECTIONS = {"input", "output", "inout", "ref"}
NETS = {"wire", "tri", "tri0", "tri1", "triand", "trior", "wand", "wor", "uwire"}
VARIABLES = {"reg", "logic", "bit"}
MODIFIERS = {"signed", "unsigned", "var"}
NUMBERS = {"int", "integer", "byte", "shortint", "longint", "time", "real", "shortreal", "realtime"}
OPENING, CLOSING = {"(", "[", "{"}, {")", "]", "}"}

# What the outside world sees of a broken output. "{}" stands for the right value.
BREAKS = {"flipped": "~{}", "stuck at 0": "0", "stuck at 1": "~0"}
# "flipped" again, with the same value. In Icarus "~" comes a tiny step later than the right value would, and this comes in
# the same moment. Do not make it simpler: "-1 - {}" comes later too if the output has one bit, because -1 has 32 bits.
# One unknown bit (X) makes all bits unknown here, but not with "~".
AT_ONCE = "-{} - 1'b1"


class VerilogError(Exception):
    """The file cannot be read well enough to edit it safely."""


class WrongModule(VerilogError):
    """The file is fine, but the user must choose another module."""


class Token(NamedTuple):
    kind: str
    text: str
    start: int
    end: int
    depth: int  # how many `ifdef blocks it is inside


@dataclass
class Output:
    name: str
    type: str  # for example "reg [7:0]"
    initial: tuple | None  # where a starting value such as "= 0" stands
    declare_at: int | None  # where to declare the inner signal; None if the file declares it
    problem: str = ""  # why it cannot be broken safely
    reg: tuple | None = None  # where the word "reg" of the port stands. Only a net can be shown by an "assign"
    starts: str = ""  # its type as a register, if it has a start value where it is declared, such as "reg q = 1"
    # Filled in by uses.py. A place is an index in the module's body.
    watched: set = field(default_factory=set)  # where a check inside the design reads it
    read: set = field(default_factory=set)  # where the design itself reads it
    copies: set = field(default_factory=set)  # where the design reads or checks another signal that is always the same
    unsure: bool = False  # it is not clear what the design does with it

    @property
    def inner(self):
        return f"{self.name}__bugcheck"


@dataclass
class Module:
    name: str
    outputs: list
    body: list  # tokens in which outputs are renamed
    end: int  # where "endmodule" stands
    ports: dict  # the direction of each port, by its name and by its position
    hidden: list = field(default_factory=list)  # what in the module's head can hide more outputs, in words
    inputs: list = field(default_factory=list)  # the names of the simple inputs: every simulator can wait for a change of them


def tokenize(text):
    tokens, depth, macro_name_next = [], 0, False
    for match in TOKEN.finditer(text):
        kind, word = match.lastgroup, match.group()
        if kind == "skip":
            continue
        if macro_name_next:
            macro_name_next = False
            continue
        if kind == "directive":
            macro_name_next = word in ("`ifdef", "`ifndef", "`elsif", "`define", "`undef")
            depth += (word in ("`ifdef", "`ifndef")) - (word == "`endif")
            if macro_name_next or word in ("`else", "`endif"):
                continue
        tokens.append(Token(kind, word, match.start(), match.end(), depth))
    return tokens


def closing(tokens, start):
    """Index of the bracket that closes the one at tokens[start]."""
    depth = 0
    for i in range(start, len(tokens)):
        depth += (tokens[i].text in OPENING) - (tokens[i].text in CLOSING)
        if depth == 0:
            return i
    raise VerilogError("a bracket is never closed")


def find(tokens, start, word):
    for i in range(start, len(tokens)):
        if tokens[i].text == word:
            return i
    raise VerilogError(f'expected "{word}" but the file ended')


def split_commas(tokens):
    items, item, i = [], [], 0
    while i < len(tokens):
        stop = closing(tokens, i) if tokens[i].text in OPENING else i
        if tokens[i].text == ",":
            items.append(item)
            item = []
        else:
            item = item + tokens[i : stop + 1]
        i = stop + 1
    return items + [item]


def outer_words(tokens):
    """The names in tokens that are not inside brackets."""
    words, i = [], 0
    while i < len(tokens):
        if tokens[i].text in OPENING:
            i = closing(tokens, i)
        elif tokens[i].kind == "name":
            words.append(tokens[i].text)
        i += 1
    return words


def read_item(item):
    """Splits "reg [7:0] data = 5" into its type, its name, its start value, and "is an array"."""
    initial, i = None, 0
    while i < len(item):
        if item[i].text in OPENING:
            i = closing(item, i)
        elif item[i].text == "=":
            initial = (item[i].start, item[-1].end)
            item = item[:i]
        i += 1
    # The name is the last word outside brackets.
    depth, last_name = 0, None
    for i, token in enumerate(item):
        depth += (token.text == "[") - (token.text == "]")
        if depth == 0 and token.kind == "name":
            last_name = i
    if last_name is None:
        raise VerilogError("a port has no name")
    return item[:last_name], item[last_name], initial, last_name + 1 < len(item)


def is_simple(kind):
    """If a port with this type is a plain signal. Not a macro, an interface, or a type with its own name."""
    i = 0
    while i < len(kind):
        if kind[i].text == "[":
            i = closing(kind, i)
        elif kind[i].text not in NETS | VARIABLES | MODIFIERS | NUMBERS:
            return False
        i += 1
    return True


def simple_inputs(items, depth, before=False):
    """The names of the simple inputs in a list such as "wire a, b [3:0], c". A name without a type has the type before it.

    Returns also if the last type was simple. "before" is the same for the type before this list.
    """
    names, simple = [], before
    for item in items:
        if not outer_words(item):
            continue
        kind, name, _, is_array = read_item(item)
        simple = is_simple(kind) if kind else simple
        if simple and not is_array and name.depth == depth and all(token.kind != "directive" for token in item):
            names.append(name.text)
    return names, simple


def make_output(item, inherited, declare_at, module_depth, direction):
    kind, name, initial, is_array = read_item(item)
    kind = kind or inherited
    words = outer_words(kind)
    unknown = [word for word in words if word not in NETS | VARIABLES | MODIFIERS]
    problem = ""
    if direction == "inout":
        problem = "it works in both directions (inout)"
    elif name.depth > module_depth:
        problem = "it is inside an `ifdef"
    elif is_array:
        problem = "it is an array"
    elif unknown:
        problem = f"its type is {unknown[0]}"
    # Spaces only where the file has them, so that "<<" stays one word. Comments and line breaks are left out.
    text = "".join(" " * (before is not None and before.end < token.start) + token.text
                   for before, token in zip([None, *kind], kind))
    if not set(words) & (NETS | VARIABLES):
        text = f"wire {text}".strip()
    # "var reg" is SystemVerilog, and there an "assign" can set a variable too, as with "logic" and "bit"
    reg = next(((token.start, token.end) for token in kind if token.text == "reg" and "var" not in words), None)
    starts = text if initial and set(words) & VARIABLES else ""  # "output wire q = a" is not a start value
    return Output(name.text, text, initial, declare_at, problem, reg, starts), kind


def share_a_reg(outputs):
    """In "output reg q, r [0:1]" one word "reg" is for both. It must stay for r, so q cannot be broken either."""
    stays = {output.reg: output for output in outputs if output.reg and output.problem}
    for output in outputs:
        if not output.problem and output.reg in stays:
            output.problem = f"it shares the word reg with {stays[output.reg].name}, and bugcheck cannot break that one"


def without_attributes(item):
    while len(item) > 1 and item[0].text == "(" and item[1].text == "*":
        item = item[closing(item, 0) + 1 :]
    return item


def hidden_in_list(ports, module_depth):
    """What can hide an output in "module m (input clk, output reg busy);": pairs of a token and words for it.

    bugcheck does not look into macros and include files. A macro inside brackets is taken as a number. After "=" it can
    be more, such as "0, r = 0".
    """
    found, way = [], None  # way: the token with the direction, which also counts for the next ports
    for item in map(without_attributes, split_commas(ports)):
        outer, i = [], 0
        while i < len(item) and item[i].text != "=":
            if item[i].text in OPENING:
                i = closing(item, i)
            else:
                outer.append(item[i])
            i += 1
        directives = [token for token in outer + item[i:] if token.kind == "directive"]
        found += [(token, None) for token in directives]
        starts = bool(outer) and outer[0].text in DIRECTIONS
        way = outer[0] if starts else way
        names = [token for token in outer[starts:] if token.kind == "name"]
        if directives or not names:
            continue
        name, words = names[-1], {token.text for token in names[:-1]}
        if words & (DIRECTIONS | {name.text}):  # one for each side of an `ifdef
            found.append((name, f"the direction of the port {name.text}"))
        elif not starts and words - NETS - VARIABLES - MODIFIERS - NUMBERS:
            found.append((name, f"the port {name.text}, which can be an interface"))
        elif way is None or way.text == "input" and way.depth > module_depth and (not starts or name.depth < way.depth):
            found.append((name, f"the direction of the port {name.text}"))
        elif way.text == "ref":
            found.append((name, f"the port {name.text}, which is a ref"))
    return found


def hidden_in_old_list(ports, module_depth, outputs, inputs):
    """The same for "module m (clk, busy);". outputs and inputs are from read_old_style."""
    found, i = [], 0
    while i < len(ports):
        token = ports[i]
        if token.text == "[":
            i = closing(ports, i)
        elif token.kind == "directive":
            found.append((token, None))
        elif token.kind == "name" and ports[i - 1].text != "." and token.text not in outputs:
            way = inputs.get(token.text)
            if way is None or way.depth > max(module_depth, token.depth):
                found.append((token, f"the direction of the port {token.text}"))
        i += 1
    return found


def read_module(text, wanted=None):
    """Reads one module. "wanted" is needed only if the file has several."""
    tokens = tokenize(text)
    headers = {}  # for each module name, the token right after it
    for i, token in enumerate(tokens[:-2]):
        if token.text in ("module", "macromodule"):
            i += tokens[i + 1].text in ("automatic", "static")
            headers[tokens[i + 1].text] = i + 2
    if not headers:
        raise VerilogError("there is no module in this file")
    if wanted is None and len(headers) > 1:
        raise WrongModule(f"the file has {len(headers)} modules, choose one with --module: {', '.join(headers)}")
    name = wanted or next(iter(headers))
    if name not in headers:
        raise WrongModule(f"there is no module {name} in this file, only {', '.join(headers)}")
    i = headers[name]
    depth = tokens[i - 1].depth
    end = find(tokens, i, "endmodule")

    while tokens[i].text == "import":
        i = find(tokens, i, ";") + 1
    if tokens[i].text == "#":
        i = closing(tokens, i + 1) + 1
    ports, first = [], tokens[i]
    if tokens[i].text == "(":
        ports, i = tokens[i + 1 : closing(tokens, i)], closing(tokens, i) + 1
    if tokens[i].text != ";":
        raise VerilogError("could not read the module's port list")
    header_end, body = tokens[i].end, tokens[i + 1 : end]
    around = [token for token in (first, tokens[i - 1], tokens[i]) if token.depth != depth]

    outputs, directions, inputs = [], {}, []
    if any(token.text in DIRECTIONS for token in ports):  # module m (output reg busy);
        direction, kind, simple = None, [], False
        for item in split_commas(ports):
            item = without_attributes(item)
            way = None
            if item and item[0].text in DIRECTIONS:
                way = direction = item[0].text
                kind, item = [], item[1:]
            if direction in ("output", "inout") and item:
                output, kind = make_output(item, kind, header_end, depth, direction)
                outputs.append(output)
            if direction == "input":
                names, simple = simple_inputs([item], depth, simple or way is not None)
                inputs += names
            if outer_words(item):
                words, port, *_ = read_item(item)
                if way is None and set(outer_words(words)) - NETS - VARIABLES - MODIFIERS:
                    way = "inout"  # an interface, such as "bus.master m". It can have signals in both directions
                directions[port.text] = way or direction
        hidden = hidden_in_list(ports, depth)
    else:  # module m (busy); output busy; reg busy;
        body, outputs, found, ways, inputs = read_old_style(body, depth)
        directions = {token.text: found.get(token.text) for token in ports if token.kind == "name"}
        hidden = hidden_in_old_list(ports, depth, {output.name for output in outputs}, ways)
    if all(token.depth == depth for token in ports):  # with an `ifdef between them, positions say nothing
        directions.update(enumerate(list(directions.values())))
    hidden += other_heads(tokens, headers[name], end)
    # The other side of the `ifdef can have another end of the list, with more ports
    hidden += [(token, "the port list, which is partly inside an `ifdef") for token in around[:1]]
    # The text of a `define stands between the ports, and we cannot tell where it ends
    hidden += [(Token("directive", "`define", match.start(), match.end(), depth), "a `define inside the port list")
               for match in TOKEN.finditer(text, first.start, header_end) if match.group() == "`define"]

    def words(token, what):
        if what is None:
            what = f"the macro {token.text}"
            if token.text == "`include":
                file = tokens[tokens.index(token) + 1]
                what = f"`include {file.text}" if file.kind == "string" else "an `include"
        return f"{what} (line {text.count(chr(10), 0, token.start) + 1})"

    share_a_reg(outputs)
    hidden = list(dict.fromkeys(words(*each) for each in sorted(hidden, key=lambda each: each[0].start)))
    return Module(name, outputs, body, tokens[end].start, directions, hidden, inputs)


def other_heads(tokens, start, end):
    """More than one first line for the same body, with an `ifdef between them. We read only one of them."""
    found, own = [], True
    for token in reversed(tokens[:start]):
        if token.text == "endmodule":
            break
        if token.text in ("module", "macromodule"):
            found += [] if own else [token]
            own = False
    found += [token for token in tokens[start:end] if token.text in ("module", "macromodule")]
    return [(token, "another first line for the same module") for token in found]


def read_old_style(body, depth):
    kept, outputs, declared, started, directions, i = [], [], set(), set(), {}, 0
    inputs = {}  # for each input the token with its direction, or None if that is not clear
    simple = []
    while i < len(body):
        stop = i
        if body[i].text in ("function", "task"):
            stop = find(body, i, "end" + body[i].text)
        elif body[i].text == "clocking" and "@" in [token.text for token in body[i + 1 : i + 3]]:
            # It repeats names of ports, such as "input q;", but says nothing about the ports themselves
            stop = find(body, i, "endclocking")
        elif body[i].text in {"input", "output", "inout"} | NETS | VARIABLES:
            stop = find(body, i, ";")
            items, kind = split_commas(body[i + 1 : stop]), []
            names = {read_item(item)[1].text for item in items if outer_words(item)}
            if body[i].text in DIRECTIONS:
                directions.update(dict.fromkeys(names, body[i].text))
                if body[i].text == "input":
                    two = any(token.text in DIRECTIONS for token in body[i:stop][1:])  # one for each side of an `ifdef
                    inputs.update(dict.fromkeys(names, None if two else body[i]))
                    simple += [] if two or body[i].depth != depth else simple_inputs(items, depth, True)[0]
            if body[i].text in ("output", "inout"):
                for item in items:
                    output, kind = make_output(item, kind, body[stop].end, depth, body[i].text)
                    outputs.append(output)
                i = stop + 1
                continue
            if body[i].text != "input":
                declared |= names
                if body[i].text in VARIABLES:
                    read = [read_item(item) for item in items if outer_words(item)]
                    started |= {name.text for _, name, initial, _ in read if initial}
        kept += body[i : stop + 1]
        i = stop + 1
    for output in outputs:
        if output.name in declared:
            if output.name in started:  # "output [7:0] q; reg [7:0] q = 1;"
                output.starts = "reg " + re.sub(rf"\b({'|'.join(sorted(NETS | VARIABLES | {'var'}))})\b *", "", output.type)
            output.type, output.declare_at = "wire", None
    return kept, outputs, directions, inputs, simple


def find_uses(body, name):
    """The places where this name means the output, not a port or a part of something else. True: the short ".busy"."""
    for i, token in enumerate(body):
        if token.kind == "name" and token.text == name:
            dot = i > 0 and body[i - 1].text == "."
            short = dot and body[i - 2].text in ("(", ",") and body[i + 1].text in (")", ",")
            if short or not dot:
                yield i, short


def add_to_modules(text, code):
    """Adds the same code to every module in the file."""
    for token in reversed(tokenize(text)):
        if token.text == "endmodule":
            text = f"{text[:token.start]} {code} {text[token.start:]}"
    return text


def either(verilator, others):
    """Verilog with one part for Verilator, which may not know delays and waiting, and one for other simulators."""
    return f" `ifdef VERILATOR {verilator} `else {others} `endif"


def rewrite(text, module, outputs, shown="{}", extra="", inside=False):
    """Routes all outputs through inner signals, and shows the given ones in another way, for example broken.

    The outside world and the checks inside the design see what is shown. With inside=True, all of the
    design sees it. Line numbers stay the same, so messages from the simulator still point to the right line.

    Each output is shown by an "assign", also a register: its port is a net here. Icarus shows a plain value and AT_ONCE in the
    moment in which the inner signal changes. So all outputs change in the same order as in the unchanged design. With a
    process, or an "assign" only for some outputs, a test that looks in that moment can see an old value.

    A register with a start value has it before the tests begin to look. So a fixed wrong value must be there before too, and
    not only at time 0. Else a test that waits for each change sees one that does not come from the mistake.
    """
    edits, tail = [], extra
    for output in [each for each in module.outputs if not each.problem]:
        inner, broken = output.inner, output in outputs
        new_names = {i: inner for i, _ in find_uses(module.body, output.name) if i not in output.watched}
        if inside and broken:
            new_names = {i: inner for i in new_names.keys() - output.read} | dict.fromkeys(output.copies, output.name)
        for i, new_name in new_names.items():
            token = module.body[i]
            if module.body[i - 1].text == ".":  # ".busy" is short for ".busy(busy)"
                edits.append((token.end, token.end, f"({new_name} )"))
            else:
                edits.append((token.start, token.end, f"{new_name} "))
        start_value = ""
        if output.initial:
            start_value = text[slice(*output.initial)]
            edits.append((*output.initial, ""))
        if output.declare_at is not None:
            edits.append((output.declare_at, output.declare_at, f" {output.type} {inner} {start_value};"))
        value = (shown if broken else "{}").format(f"{inner} ")
        fixed = f"{output.name}__bugcheck_fixed"
        whole = f"assign {output.name} = {value};"
        if broken and shown == AT_ONCE:  # Verilator has no such steps
            tail += either(f"assign {output.name} = {BREAKS['flipped'].format(f'{inner} ')};", whole)
        elif broken and "{}" not in shown and output.starts:
            tail += either(whole, f"{output.starts} {fixed} = {value}; assign {output.name} = {fixed} ;")
        else:
            tail += f" {whole}"
    # Verilator can stop at a warning, so our own lines must not cause one.
    quiet = "".join(f" /*verilator lint_off {code}*/" for code in ("WIDTH", "LATCH", "UNOPTFLAT"))
    edits.append((module.end, module.end, f" /*verilator lint_save*/{quiet}{tail} /*verilator lint_restore*/ "))
    edits += {(*output.reg, "wire") for output in module.outputs if output.reg and not output.problem}
    for start, end, new in sorted(edits, reverse=True):
        text = text[:start] + new + text[end:]
    return text
