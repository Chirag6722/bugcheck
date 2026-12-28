"""Breaking an output must make it wrong all the time, and must change nothing else."""

import subprocess

import pytest

from bugcheck import uses, verilog

# Each design has the same ports: clk in, q (4 bits) and w (1 bit) out. They count up differently.
DESIGNS = {
    "new style": """
        module d(input wire clk, output reg [3:0] q = 2, output wire w);
          assign w = q[0]; always @(posedge clk) q <= q + 1; endmodule""",
    "shared direction and type": """
        module d(input clk, output [3:0] q, output w);
          reg [3:0] n = 0; assign q = n, w = &q; always @(posedge clk) n <= n + 3; endmodule""",
    "old style, reg declared apart": """
        module d(clk, q, w); parameter W = 4; input clk; output [W-1:0] q; output w;
          reg [W-1:0] q; initial q = 1; assign w = q > 7; always @(posedge clk) q <= q + 1; endmodule""",
    "old style, output reg": """
        module d(clk, q, w); input clk; output reg [3:0] q = 5; output reg w;
          initial w = 0; always @(posedge clk) begin q <= q - 1; w <= q[1]; end endmodule""",
    "SystemVerilog logic": """
        module d(input logic clk, output logic [3:0] q, output logic w);
          initial q = 0; always_comb w = ^q; always_ff @(posedge clk) q <= q + 5; endmodule""",
    "SystemVerilog var and bit": """
        module d(input logic clk, output var logic [3:0] q, output bit w);
          initial q = 0; always_comb w = ^q; always_ff @(posedge clk) q <= q + 5; endmodule""",
    "signed": """
        module d(input clk, output reg signed [3:0] q, output w);
          initial q = -3; assign w = q < 0; always @(posedge clk) q <= q >>> 1; endmodule""",
    "width with operators, comments and line breaks": """
        module d(clk, q, w); parameter W = 2; input clk; output reg [(1<<W)-1 // the top bit
          :0] q; output wire w; initial q = 7;
          assign w = q[(W>>1)]; always @(posedge clk) q <= q + 1; endmodule""",
    "no space before the width": """
        module d(input clk, output wire[3:0] q, output reg[0:0] w);
          reg[3:0] n = 9; assign q = n; initial w = 0;
          always @(posedge clk) begin n <= n + 1; w <= n[1]; end endmodule""",
    "driven by another module": """
        module d(input clk, output [3:0] q, output w);
          reg [3:0] n = 0; always @(posedge clk) n <= n + 1; inner i(.n(n), .q(q), .w(w)); endmodule
        module inner(input [3:0] n, output [3:0] q, output w); assign q = ~n; assign w = n[2]; endmodule""",
    "short port connections": """
        module d(input clk, output wire [3:0] q, output wire w);
          reg [3:0] n = 0; always @(posedge clk) n <= n + 1; inner i(.n, .q, .w); endmodule
        module inner(input [3:0] n, output [3:0] q, output w); assign q = n + 1; assign w = n[1]; endmodule""",
    "same name in comments, strings, functions and macros": """
        `define NEXT(x) (x + 1)
        module d(input clk, /* output q */ output reg [3:0] q, // w, q
                 (* keep = "q" *) output wire w);
          function f; input [3:0] q; f = q[3]; endfunction
          `ifdef q
          this is never compiled
          `endif
          initial begin q = 6; if (0) $display("q w"); end
          assign w = f(q); always @(posedge clk) q <= `NEXT(q); endmodule""",
}
BENCH = """
module bench; reg clk = 0; wire [3:0] q; wire w; d dut(clk, q, w);
  initial repeat (12) begin #1 $display("%b %b", q, w); #4 clk = ~clk; end
endmodule"""


def simulate(tmp_path, design):
    source, program = tmp_path / "design.sv", tmp_path / "program"
    source.write_text(design + BENCH)
    subprocess.run(["iverilog", "-g2012", "-o", program, source], check=True)
    lines = subprocess.run(["vvp", "-n", program], check=True, capture_output=True, text=True).stdout.splitlines()
    lines = [line for line in lines if line != NOTICED]
    assert len(lines) == 12 and "x" not in "".join(lines)
    return [line.split() for line in lines]


NOTICED = "a check noticed it"
SEEN_OUTSIDE = {
    "flipped": lambda bits: bits.translate(str.maketrans("01", "10")),
    "stuck at 0": lambda bits: "0" * len(bits),
    "stuck at 1": lambda bits: "1" * len(bits),
}


@pytest.mark.parametrize("design", DESIGNS.values(), ids=DESIGNS.keys())
def test_only_the_broken_output_changes(tmp_path, design):
    module = verilog.read_module(design, "d")
    assert [(output.name, output.problem) for output in module.outputs] == [("q", ""), ("w", "")]
    good = simulate(tmp_path, design)
    assert len({q for q, _ in good}) > 2  # the design really does something

    assert simulate(tmp_path, verilog.rewrite(design, module, module.outputs)) == good
    q, w = module.outputs
    assert SEEN_OUTSIDE.keys() == verilog.BREAKS.keys()
    for how, shown in [*verilog.BREAKS.items(), ("flipped", verilog.AT_ONCE)]:
        wrong = SEEN_OUTSIDE[how]
        assert simulate(tmp_path, verilog.rewrite(design, module, [q], shown)) == [[wrong(a), b] for a, b in good]
        assert simulate(tmp_path, verilog.rewrite(design, module, [w], shown)) == [[a, wrong(b)] for a, b in good]


@pytest.mark.parametrize("sign", ["", "signed"])
def test_both_ways_to_flip_give_the_same_value(tmp_path, sign):
    """For each width. With one unknown bit, "~" keeps the other bits and the other way does not."""
    widths, lines = (1, 2, 8, 32, 33, 100), []
    for width in widths:
        a, b = (shown.format(f"v{width}") for shown in (verilog.BREAKS["flipped"], verilog.AT_ONCE))
        lines.append(f"reg {sign} [{width - 1}:0] v{width}; wire {sign} [{width - 1}:0] a{width} = {a}, b{width} = {b}; integer i{width};\n"
                     f"initial for (i{width} = 0; i{width} < 200; i{width} = i{width} + 1) begin"
                     f" v{width} = {{$random, $random, $random, $random}}; if (i{width} < 2) v{width} = -i{width};"
                     f" #1 if (a{width} !== b{width} || ^a{width} === 1'bx) $display(\"different\"); end")
    source, program = tmp_path / "flip.v", tmp_path / "flip"
    source.write_text("module bench; " + "\n".join(lines) + "\ninitial #300 $display(\"%0d\", i100);\nendmodule\n")
    subprocess.run(["iverilog", "-o", program, source], check=True)
    assert subprocess.run(["vvp", "-n", program], check=True, capture_output=True, text=True).stdout.split() == ["200"]


@pytest.mark.parametrize("design", DESIGNS.values(), ids=DESIGNS.keys())
def test_all_of_the_design_can_see_the_broken_output(tmp_path, design):
    (tmp_path / "d.sv").write_text(design)
    module = verilog.read_module(design, "d")
    uses.sort_uses(module, uses.Parts(tmp_path).ports)
    assert not any(output.unsure for output in module.outputs)
    for number, output in enumerate(module.outputs):
        for shown, bit in ("0", "0"), ("~0", "1"):
            lines = simulate(tmp_path, verilog.rewrite(design, module, [output], shown, inside=True))
            assert {bits for line in lines for bits in line[number]} == {bit}


@pytest.mark.parametrize("how, shown", [*verilog.BREAKS.items(), ("flipped", verilog.AT_ONCE)])
def test_every_bit_of_a_wide_output_is_broken(tmp_path, how, shown):
    design = "module d(output [99:0] q, output reg [99:0] r); assign q = 100'd5; initial r = 100'd6; endmodule"
    module = verilog.read_module(design)
    source, program = tmp_path / "wide.v", tmp_path / "wide"
    source.write_text(verilog.rewrite(design, module, module.outputs, shown)
                      + " module bench; wire [99:0] q, r; d dut(q, r); initial #1 $display(\"%b %b\", q, r); endmodule")
    subprocess.run(["iverilog", "-o", program, source], check=True)
    seen = subprocess.run(["vvp", "-n", program], check=True, capture_output=True, text=True).stdout.split()
    assert seen == [SEEN_OUTSIDE[how](f"{value:0100b}") for value in (5, 6)]


def test_line_numbers_stay_the_same():
    design = DESIGNS["same name in comments, strings, functions and macros"]
    module = verilog.read_module(design)
    for shown in (verilog.BREAKS["flipped"], verilog.AT_ONCE):
        assert verilog.rewrite(design, module, module.outputs, shown).count("\n") == design.count("\n")


@pytest.mark.parametrize("design, starts", [
    ("module d(input clk, output reg [7:0] q = 5); endmodule", "reg [7:0]"),
    ("module d(input clk, output var logic signed [7:0] q = 5); endmodule", "var logic signed [7:0]"),
    ("module d(clk, q); input clk; output reg q = 1; endmodule", "reg"),
    ("module d(clk, q); input clk; output [7:0] q; reg [7:0] q = 5; endmodule", "reg [7:0]"),
    ("module d(clk, q, r); input clk; output signed [7:0] q, r; reg signed [7:0] r, q = 5; endmodule", "reg signed [7:0]"),
    ("module d(clk, q); input clk; output q; reg q = 1; endmodule", "reg "),
    ("module d(clk, q); input clk; output wire[7:0] q; reg [7:0] q = 5; endmodule", "reg [7:0]"),
    ("module d(clk, q); input clk; output reg [7:0] q; reg [7:0] q = 5; endmodule", "reg [7:0]"),
    ("module d(clk, q); input clk; output var logic signed [7:0] q; logic signed [7:0] q = 5; endmodule", "reg signed [7:0]"),
    ("module d(input clk, output wire q = clk); endmodule", ""),
    ("module d(clk, q); input clk; output q; wire q = clk; endmodule", ""),
    ("module d(input clk, output reg q); initial q = 1; endmodule", "")])
def test_which_outputs_have_a_start_value(design, starts):
    module = verilog.read_module(design)
    assert [output.starts for output in module.outputs if output.name == "q"] == [starts]
    copies = [verilog.rewrite(design, module, module.outputs[:1], shown) for shown in ("0", "~0", "~{}", verilog.AT_ONCE)]
    assert ["q__bugcheck_fixed" in copy for copy in copies] == [bool(starts)] * 2 + [False] * 2


def test_one_word_reg_for_two_outputs():
    """Both ports become nets, so both go through an inner signal in every copy."""
    design = "module d(input clk, output reg q, r); always @(posedge clk) begin q <= 1; r <= 1; end endmodule"
    module = verilog.read_module(design)
    copy = verilog.rewrite(design, module, module.outputs[:1], "0")
    assert "output wire q, r)" in copy and "assign q = 0;" in copy and "assign r = r__bugcheck ;" in copy
    assert "q__bugcheck  <= 1; r__bugcheck  <= 1;" in copy


@pytest.mark.parametrize("design", ["module d(input clk, output reg q, r [0:1], output reg s); endmodule",
                                    "module d(clk, q, r, s); input clk; output reg q, r [0:1]; output reg s; endmodule"])
def test_one_word_reg_for_an_output_and_an_array(design):
    """The word must stay for the array, so q cannot be a net."""
    module = verilog.read_module(design)
    assert [(output.name, output.problem) for output in module.outputs] == [
        ("q", "it shares the word reg with r, and bugcheck cannot break that one"), ("r", "it is an array"), ("s", "")]
    copy = verilog.rewrite(design, module, module.outputs[2:], "0")
    assert "output reg q, r [0:1]" in copy and "output wire s" in copy


@pytest.mark.parametrize("port, problem", [
    ("output logic [3:0] q [0:1]", "it is an array"),
    ("output state_t q", "its type is state_t"),
    ("inout wire q", "it works in both directions (inout)"),
    ("\n`ifdef DEBUG\noutput q\n`endif\n", "it is inside an `ifdef"),
])
def test_outputs_it_cannot_break_are_reported(port, problem):
    module = verilog.read_module(f"module d(input clk, output w, {port}); endmodule")
    assert [(output.name, output.problem) for output in module.outputs] == [("w", ""), ("q", problem)]


def test_include_guard_is_not_a_problem():
    module = verilog.read_module("`ifndef D_V\n`define D_V\nmodule d(output q); endmodule\n`endif\n")
    assert module.outputs[0].problem == ""


def test_inputs_are_not_outputs():
    module = verilog.read_module("module d(output reg a, b, input c, e, input wire f, output g); endmodule")
    assert [(output.name, output.type) for output in module.outputs] == [("a", "reg"), ("b", "reg"), ("g", "wire")]


def test_file_with_several_modules_needs_a_choice():
    design = "module a(output x); endmodule module b(output y); endmodule"
    with pytest.raises(verilog.VerilogError, match="a, b"):
        verilog.read_module(design)
    with pytest.raises(verilog.VerilogError, match="no module c"):
        verilog.read_module(design, "c")
    assert verilog.read_module(design, "b").outputs[0].name == "y"


def test_code_is_added_to_every_module():
    design = 'module a; // endmodule\ninitial $display("endmodule"); endmodule\nmodule b(input x); endmodule : b'
    added = 'module a; // endmodule\ninitial $display("endmodule");  CODE endmodule\nmodule b(input x);  CODE endmodule : b'
    assert verilog.add_to_modules(design, "CODE") == added
    assert verilog.add_to_modules("`define WIDTH 4", "CODE") == "`define WIDTH 4"


@pytest.mark.parametrize("text", ["", "// module d", "module", "module d(output q", "module d(output q);"])
def test_broken_files_give_a_clear_error(text):
    with pytest.raises(verilog.VerilogError):
        verilog.read_module(text)
