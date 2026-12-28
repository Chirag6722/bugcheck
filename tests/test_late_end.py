"""Our time limit in the simulation can move its end, and a test can notice that. Such a run must not decide. With real Icarus.

The first case was a false NOT CHECKED.
"""

import pytest

from bugcheck import cli
from test_command import CHECKED, NOT_CHECKED, RUN, bugcheck, make_project, private_temp  # noqa: F401
from test_three_rules import NOT_NORMAL

ADDER = """`timescale 1ns/1ps
module d(input wire [3:0] a, input wire [3:0] b, output wire [4:0] sum);
assign sum = a + b;
endmodule
"""
READ = ADDER.replace("[4:0] sum);", "[4:0] sum, output wire zero);\nassign zero = sum == 0;")
# No clock. A good run ends at 110 ns. If "sum" never gets 7, nothing is left to do at 10 ns.
BENCH = """`timescale 1ns/1ps
module tb; reg [3:0] a = 0, b = 0; wire [4:0] sum; {more}
d one(.a(a), .b(b), .sum(sum){ports});
initial begin #10 if (!$test$plusargs("still")) begin a = 3; b = 4; {wait} end #100 $display("ALL GOOD"); $finish; end
endmodule
"""
EARLY = 'final if ($time < 100) $fatal(1, "it ended at another time");'
LATE = 'final if ($time > 150) $fatal(1, "it ended at another time");'
SAYS = 'final $display("end %0d", $time);'
END = "$(sed -n 's/^end //p' log)"
AGAIN = "the same comes again without our time limit"


@pytest.fixture
def check(tmp_path, capsys):
    def check(more, test=RUN, design=ADDER, wait="wait (sum == 7);", ports=""):
        project = make_project(tmp_path, "", design)
        (project / "tb.v").write_text(BENCH.replace("{more}", more).replace("{wait}", wait).replace("{ports}", ports))
        return bugcheck(capsys, project, test)
    return check


@pytest.mark.parametrize("more, test", [(EARLY, RUN), (SAYS, f"{RUN} > log && [ {END} -ge 100 ]")], ids=["bench", "script"])
def test_an_early_end_that_the_tests_notice(check, more, test):
    code, rows, text = check(more, test)
    assert rows["sum"] == CHECKED and code == 0, text
    assert text.count(AGAIN) == 3 and "may have moved their end: 3. Together they took" in text, text


@pytest.mark.parametrize("more, test", [(LATE, RUN), (SAYS, f"{RUN} > log && [ {END} -le 150 ]")], ids=["bench", "script"])
def test_a_late_end_that_only_bugcheck_makes(check, more, test):
    """The mirror: by hand, the tests pass with each break. Only our limit would make them fail."""
    code, rows, text = check(more, test)
    assert rows["sum"] == [*NOT_CHECKED, NOT_NORMAL] and code == 1, text


def test_the_run_without_our_limit_hangs(check, monkeypatch):
    monkeypatch.setattr(cli, "SPARE_SECONDS", 1)
    code, rows, text = check("", f"{RUN} && {{ ! pwd | grep -q own-end || sleep 60; }}")
    assert rows["sum"][:4] == ["CAN'T TELL", *["can't tell"] * 3] and rows["sum"][4].startswith("the time ran out"), text
    assert code == 2 and "did not end" not in text


def test_tests_that_really_take_five_times_as_long(check):
    code, rows, text = check("reg tick = 0; integer n; always #5 tick = ~tick;",
                             wait="for (n = 0; n < 40 && sum !== 7; n = n + 1) @(posedge tick);")
    assert rows["sum"] == [*NOT_CHECKED, NOT_NORMAL] and code == 1, text


def test_an_early_end_with_the_wrong_value_inside_the_design_too(check):
    """The bench looks only at "zero". So a wrong "sum" outside changes nothing, and inside, "stuck at 0" makes the bench wait."""
    code, rows, text = check(f"wire zero; {EARLY}", design=READ, wait="wait (zero == 0);", ports=", .zero(zero)")
    assert rows["sum"] == ["CAN'T TELL", "passed", "can't tell", "passed", "noticed only when the design itself also saw the wrong value"], text


def test_two_simulations_and_the_first_one_ends_quietly(check):
    more = EARLY.replace("($time", '($test$plusargs("early") && $time')
    code, rows, text = check(more, f"{RUN} +early +wait && vvp -n {RUN.split()[-1]}", wait='if ($test$plusargs("wait")) wait (sum == 7);')
    assert rows["sum"] == CHECKED and code == 0, text


def test_the_output_is_not_wrong_in_the_run_that_counts(check):
    """There, "a" and "b" stay 0 this time. So "sum" is 0 anyway, and "stuck at 0" breaks nothing."""
    code, rows, text = check("", f"{RUN} $(! pwd | grep -q own-end || echo +still)")
    assert rows["sum"] == ["CAN'T TELL", "passed", "can't tell", "passed", "the output was never wrong in that run"], text


def test_a_stuck_simulation_does_not_run_again(tmp_path, capsys):
    project = make_project(tmp_path, "if (top !== i[3]) forever @(negedge clk);")
    code, rows, text = bugcheck(capsys, project, f"pwd >> {tmp_path}/diary; {RUN}")
    assert rows["top"] == ["CHECKED?", *["did not end"] * 3] and AGAIN not in text, text
    places = [line.split("/")[-2] for line in (tmp_path / "diary").read_text().splitlines()]
    assert sum("top" in place for place in places) == 3 and not any("own-end" in place for place in places), places
