"""The list of places for planted bugs. No test here needs a simulator."""

from collections import Counter
from pathlib import Path

import pytest

from bugcheck import places, verilog
from bugcheck.places import AND_OR, COMPARISON, DELETED, NOT

ROOT = Path(__file__).resolve().parent.parent
FIFO = ROOT / "tests" / "projects" / "fifo" / "rtl" / "fifo.v"


def in_module(body):
    return f"module m (input clk, input [7:0] a, b, output reg [7:0] q);\n{body}\nendmodule\n"


def clocked(body):
    return in_module(f"always @(posedge clk) begin\n{body}\nend")


def edits(text, wanted=None):
    """The line before and after each edit. Also checks that each edit changes exactly one thing."""
    found = places.find_places(text, wanted)
    for place in found.places:
        assert only_change(text, place)
    return [places.before_and_after(text, place) for place in found.places]


def reasons(text):
    return Counter((each.kind, each.reason) for each in places.find_places(text).skipped)


def words(text):
    return [token.text for token in places.join_operators(verilog.tokenize(text))]


def only_change(text, place):
    """Reads the text again with and without the edit: one operator is another one, or one statement is gone."""
    before, after = words(text), words(places.plant(text, place))
    first = len(words(text[:place.start]))
    taken = len(words(text[place.start:place.end]))
    return (after == before[:first] + words(place.new) + before[first + taken:]
            and places.plant(text, place).count("\n") == text.count("\n")
            and (before[first + taken] == ";" if place.kind == DELETED else taken == 1))


# All places in the FIFO, counted by hand from the design

def test_the_places_counted_by_hand():
    text = FIFO.read_text(encoding="utf-8")
    found = places.find_places(text)
    assert {kind: [place.line for place in found.places if place.kind == kind] for kind in places.KINDS} == {
        COMPARISON: [25, 26, 27], NOT: [36, 40, 44, 44], AND_OR: [36, 40, 44, 44], DELETED: [31, 32, 33, 34, 37, 38, 41, 42, 44]}
    assert len(found.places) == 20 and found.skipped == [] and all(only_change(text, place) for place in found.places)


# The four kinds

@pytest.mark.parametrize("before, after", [
    ("a == b", "a != b"), ("a > b", "a <= b"), ("a < b", "a >= b"), ("a >= b", "a < b"),
    ("a && b", "a || b"), ("a || b", "a && b"), ("!a", "a"), ("!(a & b)", "(a & b)"), ("a==!b[0]", "a!=!b[0]"),
])
def test_edits(before, after):
    assert (f"assign x = {before};", f"assign x = {after};") in edits(in_module(f"wire x;\nassign x = {before};"))


@pytest.mark.parametrize("line, after", [
    ("assign x = a && &b;", "assign x = a || &b;"), ("assign x = a &&&b;", None),
    ("assign x = a||&b;", "assign x = a&& &b;"), ("assign x = a&!&b;", "assign x = a& &b;"),
    ("assign x = a>=|b;", "assign x = a< |b;"), ("assign x = a|!|b;", "assign x = a| |b;"),
])
def test_an_edit_never_melts_with_the_next_sign(line, after):
    assert [new for _, new in edits(in_module(line))] == ([after] if after else [])


@pytest.mark.parametrize("line", [
    "assign x = a != b;", "assign x = a !== b;", "assign x = a === b;", "assign x = a << 2;", "assign x = a >>> 2;",
    "assign x = a & b | c;", "assign x = ~a;", "assign x = a ~^ b;", "assign x = a <= b;", "assign x = a !=? b;",
])
def test_other_operators_are_not_edited(line):
    assert edits(in_module(line)) == []


def test_unequal_is_not_a_not():
    text = in_module("assign x = a != !b;")
    assert edits(text) == [("assign x = a != !b;", "assign x = a != b;")]
    assert reasons(text) == {(COMPARISON, places.NOT_A_KIND): 1}


def test_tilde_is_counted():
    assert reasons(in_module("assign x = ~a;")) == {(NOT, places.TILDE): 1}


# "<=" has two meanings

def test_less_or_equal_is_never_deleted():
    text = clocked("if (a <= b) q <= a <= b;")
    assert edits(text) == [("if (a <= b) q <= a <= b;", "if (a <= b) ;")]
    assert reasons(text) == {(DELETED, places.LESS_OR_EQUAL): 2}


@pytest.mark.parametrize("line, after", [
    ("q <= 1;", ";"), ("q[3] <= 1;", ";"), ("{q, r} <= {1'b0, a};", ";"), ("bus.data[a].x <= b;", ";"), ("q <= #1 a;", ";"),
    ("if (a) q <= 1; else q <= 2;", "if (a) ; else q <= 2;"), ("q = 1; r <= 2; // <= 3", "q = 1; ; // <= 3"),
])
def test_deleted_lines(line, after):
    assert edits(clocked(line))[0] == (line, after)


def test_a_long_line_is_deleted_as_a_whole():
    text = clocked("q <= a // first\n   + b;\nr <= 1;")
    assert edits(text) == [("q <= a // first\n+ b;", ";"), ("r <= 1;", ";")]  # and no line number changes


# Where nothing is edited

@pytest.mark.parametrize("body, reason", [
    ("initial x = a == b;", places.OUTSIDE),
    ("always @* x = a == b;", places.OUTSIDE), ("always @(a or b) x = a == b;", places.OUTSIDE),
    ("always @(posedge clk or a) x = a == b;", places.OUTSIDE), ("always_ff @(posedge clk) x = a == b;", places.OUTSIDE),
    ("always_comb begin x = a == b; end", places.OUTSIDE), ("wire x = a == b;", places.OUTSIDE),
    ("parameter P = 1 == 2;", places.OUTSIDE), ("part #(.P(1 == 2)) p (.a(a));", places.OUTSIDE),
    ("function f; input a; begin f = a == 1; end endfunction", places.OUTSIDE),
    ("task t; begin if (a == 1) q = 1; end endtask", places.OUTSIDE),
    ("`ifdef FAST\nassign x = a == b;\n`endif", places.IFDEF), ("`ifndef FAST\n`else\nassign x = a == b;\n`endif", places.IFDEF),
    ("`define SAME (a == b)", places.MACRO), ("`define SAME (a \\\n == b)\nassign x = `SAME;", places.MACRO),
    ("assign x = `BOTH(a == b, a);", places.MACRO), ("`CHECK(a == b)", places.MACRO),
    ("generate if (W == 8) begin : g wire y; end endgenerate", places.GENERATE),
    ("if (W == 8) wire y;", places.GENERATE), ("for (i = 0; i < 4; i = i + 1) begin : g wire y; end", places.GENERATE),
    ("always @(posedge clk) for (i = 0; i < 4; i = i + 1) x = 1;", places.LOOP),
    ("always @(posedge clk) while (a == b) x = 1;", places.LOOP),
    ("assign x = a[(W == 8):0];", places.WIDTH), ("assign x = {(W == 8){a}};", places.WIDTH),
    ("assign x = {b, {(W == 8){a}}};", places.WIDTH), ("assign #(W == 8) x = a;", places.DELAY),
    ("always @(posedge clk) $display(a == b);", places.PRINT), ("always @(posedge clk) assert (a == b) else x = 1;", places.PRINT),
])
def test_places_that_are_skipped(body, reason):
    text = in_module(body)
    assert edits(text) == []
    assert {why for _, why in reasons(text)} == {reason}


def test_comments_and_texts_do_not_count():
    text = clocked('// a == b\n/* !a && b */ x = "a == b";')
    assert edits(text) == [] and not reasons(text)


def test_nothing_is_counted_twice_or_forgotten():
    text = in_module("`ifdef A\nassign x = a == b;\n`endif\nassign y = !a && ~b;\nwire z = a < b;")
    found = places.find_places(text)
    assert (len(found.places), len(found.skipped)) == (2, 3)


# What stands around an allowed place

@pytest.mark.parametrize("body", [
    "generate if (W) begin : g {} end endgenerate", "for (i = 0; i != 4; i = i + 1) begin : g {} end",
    "initial begin : start q = 0; end {}", "part #(.P(1)) p (.a(a)); {}", "`CHECK(a) {}", "(* keep *) {}",
    "task t; begin q = 1; end endtask {}", "`ifdef A\nwire y;\n`endif\n{}",
])
def test_allowed_places_inside_and_after_other_parts(body):
    assert len(edits(in_module(body.replace("{}", "assign x = a == b;")))) == 1
    assert len(edits(in_module(body.replace("{}", "always @(posedge clk) begin : r q <= 1; end")))) == 1


@pytest.mark.parametrize("event", ["posedge clk", "negedge clk", "posedge clk or negedge reset_n", "posedge clk, negedge r"])
def test_clocked_blocks(event):
    assert edits(in_module(f"always @ ({event}) q <= 1;")) == [(f"always @ ({event}) q <= 1;", f"always @ ({event}) ;")]


def test_all_branches_are_read():
    text = clocked("if (a) q <= 1;\nelse if (b) q <= 2;\nelse begin : last\ncase (a)\n8'd1, 8'd2: q <= 3;\na[0] ? 8'd3 : 8'd4: q <= 4;\n"
                   "default: q <= 5;\nendcase\nrepeat (2) q <= 6;\n$display(\"x\");\nend\nq <= 7;")
    assert len(edits(text)) == 7


def test_a_line_that_is_partly_in_an_ifdef_stays():
    text = clocked("q <= a\n`ifdef MORE\n + b\n`endif\n ;\nr <= 1;")
    assert edits(text) == [("r <= 1;", ";")] and reasons(text) == {(DELETED, places.IFDEF): 1}


def test_a_macro_can_hide_the_end_of_a_line():
    text = clocked("`COUNT q <= a;\nq <= `ONE r <= 2;\nr <= 1;")
    assert edits(text) == [("r <= 1;", ";")]
    assert reasons(text) == {(DELETED, places.NOT_SURE): 3}


def test_a_macro_with_a_whole_line_in_it():
    assert edits(clocked("`debug($display(a);)\nq <= 1;")) == [("q <= 1;", ";")]


def test_if_the_structure_is_not_clear_the_rest_is_skipped():
    text = in_module("assign x = a == b;\n`ifdef A\nalways @(posedge clk) begin\n`else\nalways @* begin\n`endif\nq <= 1;\nend\n"
                     "assign y = a == b;")
    assert edits(text) == [("assign x = a == b;", "assign x = a != b;")]
    assert (COMPARISON, places.LOST) in reasons(text)


# Files

TWO = "module one; assign x = a == b; endmodule\nmodule two; assign x = a && b; endmodule\n"


def test_only_the_chosen_module():
    assert edits(TWO, "one")[0][1].startswith("module one; assign x = a != b;")
    assert edits(TWO, "two")[0][1].startswith("module two; assign x = a || b;")
    with pytest.raises(verilog.VerilogError, match="choose one"):
        places.find_places(TWO)


def test_the_same_module_twice():
    with pytest.raises(verilog.VerilogError, match="more than one module one"):
        places.find_places(TWO.replace("two", "one"), "one")


def test_include_guard():
    assert len(edits(f"`ifndef M_V\n`define M_V\n{clocked('q <= 1;')}`endif\n")) == 1


def test_windows_line_ends_and_other_letters():
    text = clocked("q <= 1; // caf\udce9\nif (!a) q <= 2;").replace("\n", "\r\n")
    assert [place.line for place in places.find_places(text).places] == [3, 4, 4]
    assert len(edits(text)) == 3


@pytest.mark.parametrize("body, sentence", [
    ("two t (.a(a));\nfar #(.W(8)) f [3:0] (.a(a));\nand g (q, a, b);\nwire [3:0] w;",
     "This module only connects other modules. It uses these. In this file: two. Not in this file: far. To plant a bug, choose one of them."),
    ("wire w;", "This module has nothing that these four kinds of bugs could change."),
    ("two t (.a(a == b));", "Everything in this module that could be a place is skipped. The reasons are below. It uses these. In this file: two. "
     "To plant a bug, choose one of them."),
    ("wire w = a == b;", "Everything in this module that could be a place is skipped. The reasons are below."),
])
def test_module_without_a_place_says_why(body, sentence):
    text = in_module(body) + TWO
    found = places.find_places(text, "m")
    assert found.places == [] and f"module m: 0 places\n\n{sentence}\n" in places.show(text, found)


def test_command(capsys):
    assert places.main([str(FIFO)]) == 0
    printed = capsys.readouterr().out
    assert "module fifo: 20 places" in printed and "Skipped: 0" in printed
    assert "3. line 27, turned comparison\n    assign nearly_full = count >= 3;\n    assign nearly_full = count < 3;\n" in printed


def test_command_with_a_file_that_it_cannot_read(tmp_path, capsys):
    (tmp_path / "empty.v").write_text("")
    assert places.main([str(tmp_path / "empty.v")]) == 2 and places.main([str(tmp_path / "none.v")]) == 2
    assert "there is no module" in capsys.readouterr().err
