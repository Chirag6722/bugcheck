"""Outputs that are released (Z) at times, such as open drain. A pull-up outside then makes a 1 that bugcheck does not see.

Before, "stuck at 0" was "no change", and the answer was a false NOT CHECKED. With real Icarus.
"""

import pytest

from test_command import bugcheck, make_project, private_temp  # noqa: F401
from test_unknown_bits import NOT_SURE

RELEASED = "the output was released (Z) at times, and bugcheck cannot test that yet"
DESIGN = "`timescale 1ns/1ps\nmodule d(input wire on, output wire {size}line);\nassign line = {value};\nendmodule\n"
BENCH = """`timescale 1ns/1ps
module tb; reg on = 0; {net} {size}line; d one(.on(on), .line(line));
initial begin #5 on = 1; #5 {first} on = 0; #5 {then} $finish; end
endmodule
"""
DRAIN = "on ? 1'b0 : 1'bz"


@pytest.fixture
def check(tmp_path, capsys):
    def check(value, first="", then="", size="", net="tri1"):
        project = make_project(tmp_path, "", DESIGN.replace("{size}", size).replace("{value}", value))
        bench = BENCH.replace("{first}", first).replace("{then}", then)
        (project / "tb.v").write_text(bench.replace("{size}", size).replace("{net}", net))
        code, rows, text = bugcheck(capsys, project)
        return code, rows["line"], text
    return check


def test_no_false_accusation(check):
    """By hand, "stuck at 0" fails here, and the other two pass."""
    code, row, text = check(DRAIN, then="if (line === 0) $fatal(1);")
    assert row == ["CAN'T TELL", "passed", "can't tell", "passed", RELEASED], text
    assert "all the time anyway" not in text


def test_one_released_bit_is_enough(check):
    """The other bit has a value, so a missed "flipped" is not sure either (tests/test_unknown_bits.py)."""
    code, row, text = check(f"{{{DRAIN}, 1'b0}}", then="if (line[1] === 0) $fatal(1);", size="[1:0] ")
    assert row == ["CAN'T TELL", "can't tell", "can't tell", "passed", f"flipped: {NOT_SURE}; stuck at 0: {RELEASED}"], text


def test_a_vector_that_had_both_values_is_tried(check):
    """The other bit had a 1, so each break runs. The answers for the two stuck values are real."""
    code, row, text = check(f"{{{DRAIN}, on}}", then="if (line[1] === 0) $fatal(1);", size="[1:0] ")
    assert row == ["PARTLY CHECKED", "can't tell", "failed", "passed", NOT_SURE] and code == 1, text


def test_partly_checked_stays(check):
    code, row, text = check(DRAIN, then="if (line !== 1) $fatal(1);")
    assert row == ["PARTLY CHECKED", "failed", "can't tell", "passed", RELEASED] and code == 1, text


def test_good_tests_get_no_clear_answer(check):
    """The price. "Stuck at 0" would fail here too, but bugcheck does not try it."""
    code, row, text = check(DRAIN, first="if (line !== 0) $fatal(1);", then="if (line !== 1) $fatal(1);")
    assert row == ["CAN'T TELL", "failed", "can't tell", "failed", RELEASED], text


def test_only_1_or_released(check):
    code, row, text = check("on ? 1'b1 : 1'bz", then="if (line === 1) $fatal(1);", net="tri0")
    assert row == ["CAN'T TELL", "passed", "passed", "can't tell", RELEASED], text


# The opposite: nothing is released here, also not in the first moment

@pytest.mark.parametrize("value", ["1'b0", "on & 1'b0"])
def test_an_output_that_is_always_0(check, value):
    code, row, text = check(value)
    assert row == ["NOT CHECKED", "passed", "no change", "passed"] and "all the time anyway" in text, text


@pytest.mark.parametrize("part", ["buf (line, 1'b0);", "bufif1 (line, 1'b0, 1'b1);", "zero z(.o(line));", "deep z(.o(line));",
                                  "assign #3 line = 1'b0;", "buf #3 (line, 1'b0);", "later z(.o(line));",
                                  "reg r = 0; always @* r = on & ~on; assign line = r;"])
def test_an_output_that_a_part_sets_to_0(tmp_path, capsys, part):
    design = DESIGN.replace("{size}", "").replace("assign line = {value};", part)
    project = make_project(tmp_path, "", design + """module zero(output wire o); assign o = 1'b0; endmodule
module deep(output wire o); wire i; zero z(.o(i)); assign o = i; endmodule
module later(output wire o); wire i; zero z(.o(i)); assign #3 o = i; endmodule
""")
    (project / "tb.v").write_text(BENCH.replace("{first}", "").replace("{then}", "").replace("{size}", "").replace("{net}", "wire"))
    code, rows, text = bugcheck(capsys, project, "iverilog -g2012 -o sim_build.vvp rtl/d.v tb.v && vvp -n sim_build.vvp", "rtl/d.v",
                                "--module", "d")
    assert rows["line"] == ["NOT CHECKED", "passed", "no change", "passed"], text


def test_x_and_then_always_1_stays_as_it_was(tmp_path, capsys):
    """A known limit: a bench that waits for the first 1 would notice "stuck at 1"."""
    design = DESIGN.replace("{size}", "").replace("assign line = {value};", "reg r; always @(posedge on) r = 1; assign line = r;")
    project = make_project(tmp_path, "", design)
    (project / "tb.v").write_text(BENCH.replace("{first}", "").replace("{then}", "").replace("{size}", "").replace("{net}", "wire"))
    code, rows, text = bugcheck(capsys, project)
    assert rows["line"] == ["NOT CHECKED", "passed", "passed", "no change"], text


@pytest.mark.parametrize("value", ["1'bz", "1'bx"])
def test_an_output_without_a_value(check, value):
    code, row, text = check(value)
    assert row == ["CAN'T TELL", *["no change"] * 3, "it never has a value in these tests"], text
