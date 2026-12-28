"""Records small designs where we know every value. These tests need Icarus Verilog, and one needs Verilator."""

import re
from pathlib import Path

import pytest

from bugcheck import record
from test_command import private_temp, verilator  # noqa: F401

FIFO = Path(__file__).parent / "projects" / "fifo"
RUN = "iverilog -g2012 -o sim.vvp rtl/d.v tb.v && vvp -n sim.vvp"
DESIGN = """`timescale 1ns/1ps
module d #(parameter STEP = 1) (input clk, output reg [3:0] q, output wire top, output wire open);
assign top = q[3];
always @(posedge clk) q <= (q === 4'bx) ? 0 : q + STEP;
endmodule
"""
BENCH = """`timescale 1ns/1ps
module tb; reg clk = 0; wire [3:0] q, r;
d one(.clk(clk), .q(q)); d #(.STEP(3)) two(.clk(clk), .q(r));
integer i;
initial begin
  for (i = 0; i < 20; i = i + 1) begin #5 clk = 1; #5 clk = 0; if (q !== i[3:0]) $fatal(1, "q is wrong"); end
  $finish;
end
endmodule
"""


@pytest.fixture
def run(tmp_path, capsys, monkeypatch):
    """Records a small project. Returns the exit code, what was printed, and the records of both runs."""
    kept = []
    monkeypatch.setattr(record, "report", lambda *args, real=record.report: kept.extend(args[2:]) or real(*args))

    def run(design=DESIGN, bench=BENCH, test=RUN, file="rtl/d.v", project=None):
        if project is None:
            project = tmp_path / "project"
            (project / "rtl").mkdir(parents=True)
            (project / "rtl" / "d.v").write_text(design)
            (project / "tb.v").write_text(bench)
        before = {path: path.read_bytes() for path in project.rglob("*") if path.is_file()}
        code = record.main(["--project", str(project), "--file", file, "--test", test])
        assert before == {path: path.read_bytes() for path in project.rglob("*") if path.is_file()}
        printed = capsys.readouterr()
        return code, printed.out + printed.err, kept
    return run


def test_two_copies_of_a_module_get_their_own_records(run):
    code, text, (first, second) = run()
    assert code == 0 and "SAME: both runs gave the same records." in text and first == second
    assert "  simulation 1, tb.one: 21 moments with a change, until 200 ns\n" in text
    assert "Recorded: q, top, open" in text
    [copies] = first.values()
    assert copies.keys() == {"tb.one", "tb.two"}
    # x until the first clock, and z where nothing is connected. The clock comes at 5, 15, 25, and the test ends at 200.
    one = copies["tb.one"]
    assert one.changes[:3] == [(0, ["xxxx", "x", "z"]), (5, ["0000", "0", "z"]), (15, ["0001", "0", "z"])]
    assert (85, ["1000", "1", "z"]) in one.changes and len(one.changes) == 21 and one.end == 200
    assert copies["tb.two"].changes[2] == (15, ["0011", "0", "z"])


def test_short_flickers_do_not_count(run):
    design = DESIGN.replace("assign top = q[3];", "reg t = 0; assign top = t; always @(q) begin t = 1; #0 t = 0; #0 t = 1; #0 t = 0; end")
    code, _, (first, _) = run(design)
    [copies] = first.values()
    assert code == 0 and {values[1] for _, values in copies["tb.one"].changes} == {"0"}


def test_several_simulations_in_one_command(run):
    bench = BENCH.replace("$finish;", 'if ($test$plusargs("long")) #7.5 clk = 1; #1 $finish;')
    test = RUN + " && vvp -n sim.vvp && vvp -n sim.vvp +long && mkdir sub && cd sub && vvp -n ../sim.vvp"
    code, text, (first, second) = run(bench=bench, test=test)
    assert code == 0 and first == second
    assert [copies["tb.one"].end for copies in first.values()] == [201, 201, 208.5, 201]


def test_equal_simulations_at_the_same_time(run):
    bench = BENCH.replace("$finish;", "repeat (2000000) #1; $finish;")  # about a second, so that both really overlap
    code, text, kept = run(bench=bench, test=RUN.replace("&& vvp -n sim.vvp", "&& { vvp -n sim.vvp & vvp -n sim.vvp & wait; }"))
    assert code == 2 and not kept and "ran in the same folder at the same time" in text


def test_a_design_that_is_different_in_its_second_run(run):
    design = DESIGN.replace("output wire open", "output reg [30:0] open").replace("assign", """integer f, n;
initial begin f = $fopen("now", "r"); n = $fscanf(f, "%d", open); $fclose(f); end
assign""")
    code, text, (first, second) = run(design, test="date +%-N > now && " + RUN)
    assert code == 2 and re.search(r"CAN'T TELL: open of tb.one was [01]+ in one run and [01]+ in the other, at 0 ns\.", text)
    assert first != second


def test_simulation_that_is_killed(run):
    bench = BENCH.replace("$finish;", "forever #1;")
    kill = "iverilog -g2012 -o sim.vvp rtl/d.v tb.v && (timeout -s KILL 1 vvp -n sim.vvp || true)"
    code, text, _ = run(bench=bench, test=kill)
    assert code == 2 and "a simulation did not end normally, so the record of tb.one is not complete" in text


def test_simulation_that_is_started_in_another_way(run):
    code, text, kept = run(test="iverilog -g2012 -o sim.vvp rtl/d.v tb.v && ./sim.vvp")
    assert code == 2 and not kept and "bugcheck could not follow a simulation" in text


def test_simulator_that_is_not_icarus(run):
    test = "iverilog -g2012 -o sim.vvp tb.v rtl/d.v && vvp -n sim.vvp"
    code, text, kept = run(bench="`undef __ICARUS__\n" + BENCH, test=test)
    assert code == 2 and not kept and "another simulator than Icarus Verilog" in text


def test_verilator_is_not_possible_yet(run, verilator):  # noqa: F811
    design = DESIGN.replace("output reg [3:0] q", "output reg [3:0] q = 15")  # it has no x
    test = "verilator --binary -O0 -Wno-fatal --top-module tb rtl/d.v tb.v && obj_dir/Vtb"
    code, text, kept = run(design, test=test)
    assert code == 2 and not kept and "another simulator than Icarus Verilog" in text


def test_old_verilog_without_new_words(run):
    # "final" and "unique" are ordinary names there, and our lines must not change that.
    design = DESIGN.replace("assign top = q[3];", "assign top = unique; wire final, unique; assign final = q[3], unique = final;")
    code, text, (first, _) = run(design, test=RUN.replace("-g2012", "-g2005"),
                                 bench=BENCH.replace('$fatal(1, "q is wrong")', "$stop"))
    assert code == 0 and [copies["tb.one"].end for copies in first.values()] == [200]


def test_module_that_cannot_be_recorded(run):
    code, text, _ = run("module d (input clk, inout both); endmodule", test="true")
    assert code == 2 and "no output that bugcheck can record" in text


def test_an_output_that_cannot_be_recorded(run):
    code, text, (first, second) = run(DESIGN.replace("output wire open", "output wire open, inout both"))
    assert code == 2 and first == second and "SAME" not in text
    assert "Recorded: q, top, open\nNot recorded: both, it works in both directions (inout)" in text


def test_a_simulation_outside_of_the_copy(run, tmp_path):
    # The same folder in both runs. The value of "top" comes from the folder of the run, so the two runs are different.
    (tmp_path / "out").mkdir()
    # The run on the good design is at the same time as the first one, so it gets another folder.
    test = f"D={tmp_path}/out; pwd | grep -q /good/ && D=$D/good; mkdir -p $D; " \
           "iverilog -g2012 -DTOP=$(pwd | grep -c /second/) -o $D/sim.vvp rtl/d.v tb.v && cd $D && vvp -n sim.vvp"
    code, text, (first, second) = run(DESIGN.replace("q[3]", "`TOP"), test=test)
    assert code == 2 and len(first) == len(second) == 1 and "top of tb.one was 0 in one run and 1 in the other" in text


def test_a_new_folder_for_each_run_is_never_the_same(run):
    code, text, _ = run(test='D=$(mktemp -d); iverilog -g2012 -o $D/sim.vvp rtl/d.v tb.v && cd $D && vvp -n sim.vvp')
    assert code == 2 and "did not start the same simulations in the same folders" in text


def test_tests_that_write_to_a_shared_folder(run, tmp_path):
    # Then everything runs a second time, and the first try must not count.
    code, text, _ = run(test=f"{RUN} && date +%N > {tmp_path}/temp/shared")
    (tmp_path / "temp" / "shared").unlink()
    assert "everything runs one at a time now" in text and code == 0, text


@pytest.mark.parametrize("test", ["make -C tb/good", "pytest -p no:cacheprovider tb/weak"])
def test_cocotb(run, test):
    code, text, (first, second) = run(project=FIFO, file="rtl/fifo.v", test=test)
    assert code == 0 and first == second
    [copies] = first.values()
    assert copies.keys() == {"fifo"} and len(copies["fifo"].changes) > 10 and copies["fifo"].end > 0


def test_a_design_that_asks_for_other_start_words(run):
    # Verilog compares only the beginning, so "+bug" would also find a word such as "+bugcheck".
    design = DESIGN.replace("assign top = q[3];", 'reg t; initial t = $test$plusargs("bug"); assign top = t;')
    code, _, (first, _) = run(design)
    assert code == 0 and {values[1] for copies in first.values() for _, values in copies["tb.one"].changes} == {"0"}


@pytest.mark.parametrize("scale, words", [("`timescale 10us/1ns", "until 2,000 us"), ("", "until 200 s")])
def test_other_time_units(run, scale, words):
    bench, design = (text.replace("`timescale 1ns/1ps", scale) for text in (BENCH, DESIGN))
    code, text, _ = run(design, bench)
    assert code == 0 and words in text
