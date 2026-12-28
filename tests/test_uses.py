"""A check inside the design must see the wrong value. And if bugcheck is not sure, it must know that."""

import subprocess

import pytest
from test_verilog import NOTICED, simulate

from bugcheck import uses, verilog


def read(tmp_path, design):
    module = verilog.read_module(design)
    uses.sort_uses(module, uses.Parts(tmp_path).ports)
    return module


# Each check compares q with n, which must be the same. It should notice every break of q.
COMPARE = f'always @(posedge clk) if (q !== n) $display("{NOTICED}");'
CHECKS = {
    "assertion between design code": f"""reg other = 0;
        always @(posedge clk) begin other <= ~other; assert (q === n) else $display("{NOTICED}"); end""",
    "assertion macro": f"""
`define ASSERT_SAME(one, two) always @(posedge clk) if (one !== two) $display("{NOTICED}");
        `ASSERT_SAME(q, n)""",
    "block that only prints": COMPARE,
    "block with a name, a case and a loop": f"""integer i;
        always @(posedge clk) begin : watch
          for (i = 0; i < 4; i = i + 1) case (q[i] === n[i]) 1'b1: ; default: $display("{NOTICED}"); endcase
        end : watch""",
    "part with only inputs": "watch #(.W(4)) check[0:0] (.clk(clk), .q({q[3:1], q[0]}), .n(n));",
    "part with only inputs, by position": "watch #(4) check(clk, q, n);",
    "part with only inputs, short connections": "watch check(.clk, .q, .n);",
    "part with only inputs, old style": "old_watch check(q, clk, n);",
}
PARTS = f"""
module watch #(parameter W = 4) (input clk, input wire [W-1:0] q, n); {COMPARE} endmodule
module old_watch(q, clk, n); input clk; input [3:0] q, n; {COMPARE} endmodule"""


def look(tmp_path, design, module, shown, inside=False):
    """Breaks q. Returns what the outside world sees of w, and whether the check noticed anything."""
    lines = simulate(tmp_path, verilog.rewrite(design, module, module.outputs[:1], shown, inside=inside) + PARTS)
    printed = subprocess.run(["vvp", "-n", tmp_path / "program"], capture_output=True, text=True).stdout
    return "".join(w for _, w in lines), NOTICED in printed


@pytest.mark.parametrize("check", CHECKS.values(), ids=CHECKS.keys())
def test_checks_see_the_break_but_the_design_does_not(tmp_path, check):
    (tmp_path / "parts.v").write_text(PARTS)
    design = f"""module d(input clk, output [3:0] q, output w);
        reg [3:0] n = 0; assign q = n + 0; assign w = q[0]; always @(posedge clk) n <= n + 1;
        {check} endmodule"""
    module = read(tmp_path, design)
    good = "011001100110"
    assert look(tmp_path, design, module, "{}") == (good, False)
    for how in verilog.BREAKS.values():
        assert look(tmp_path, design, module, how) == (good, True)
    assert look(tmp_path, design, module, "0", inside=True) == ("0" * 12, True)  # now w is wrong, too


def test_a_check_of_the_signal_that_an_output_copies(tmp_path):
    design = f"""module d(input clk, output [3:0] q, output w);
        reg [3:0] n = 0, q_reg = 0; wire [3:0] q_wire = q_reg; assign w = n[0], q = q_wire;
        always @(posedge clk) begin n <= n + 1; q_reg <= n + 1; end
        always @(posedge clk) if (q_reg !== n) $display("{NOTICED}"); endmodule"""
    for copy, sees_it in (design, False), (design.replace("w = n[0], q = q_wire;", "w = n[0]; assign q = q_reg;"), True):
        module = read(tmp_path, copy)
        for how in verilog.BREAKS.values():
            assert look(tmp_path, copy, module, how) == ("011001100110", False)
            assert look(tmp_path, copy, module, how, inside=True) == ("011001100110", sees_it)


# What the design does with its output q: how many places watch it, read it, and read a signal that q copies.
@pytest.mark.parametrize("body, watches, reads, copies", [
    ("assign q = a;", 0, 0, 0),
    ("always @(posedge clk) if (a) q[0] <= 1; else {other, q} <= 5;", 0, 0, 0),
    ("always @* case (a) 0: q = 1; default: q = a <= 1; endcase", 0, 0, 0),
    ("always @* case (1) a <= 3: q = 1; b == 2, c != 1: q = b ? 2 : a; default: q = 0; endcase", 0, 0, 0),
    ("part p(.in(a), .out(q));", 0, 0, 0),
    ("part p(a, {other, q[3:0]});", 0, 0, 0),
    ("part p(.in(a), .out(q[1:0])); part r(.in(b), .out(q[3:2]));", 0, 0, 0),
    ("unknown p(.in(a), .out(q));", 0, 0, 0),  # nothing else sets q, so this must do it
    ("`FF(q, q + a, clk)", 0, 1, 0),
    ("and (q, a, b);", 0, 0, 0),
    ("assign q = a; part p(.in(q), .out(other));", 0, 1, 0),
    ("assign q = a; part p(q, other);", 0, 1, 0),
    ("assign q = a; unknown p(.in(q + 1), .out(b[q]));", 0, 2, 0),  # an output cannot be connected to these
    ("assign q = a; assign other = q <= 3;", 0, 1, 0),
    ("assign other = a, q = b;", 0, 0, 0),
    ("assign q = a; assign other[q] = 1, more = q;", 0, 2, 0),
    ("assign q = a; wire [3:0] next = q + 1, after = f(q, {q, a});", 0, 3, 0),
    ("assign q = a; always @* {other[q], b} = 5;", 0, 1, 0),
    ("assign q = a; always @* if (f(q)) b = 1; part p(.in(f(q)), .out(other));", 0, 2, 0),
    ("assign q = a; always @* case (1) q == 1, q != 2, q <= 3: b = 1; default: b = 0; endcase", 0, 3, 0),
    ("assign q = a; always @(q or a) if (q) while (q) if (b) case (q) 0: b = 1; endcase", 0, 4, 0),
    ("assign q = a; always @(posedge clk) begin if (q) $display(q); other <= 1; end", 0, 2, 0),
    ("assign q = a; always @(posedge clk) if (q) $display(q); else $error(!q);", 3, 0, 0),
    ("assign q = a; always @(posedge clk) if (q) $display(q); else other <= 1;", 0, 2, 0),
    ("assign q = a; always @(posedge clk) begin if (q) count; end", 0, 1, 0),  # a task can do anything
    ("assign q = a; always @(posedge clk) case (q) 0: count; endcase", 0, 1, 0),
    ("assign q = a; function f; input [3:0] q; return q; endfunction", 0, 1, 0),
    ("assign q = a; assert property (@(posedge clk) q |-> a); `ASSERT(q_is_right, q == a, clk)", 2, 0, 0),
    ("assign q = a; property right; q == a; endproperty assert property (right) else $error(q);", 2, 0, 0),
    ("assign q = a; assign other = p.q;", 0, 0, 0),  # another q, inside p
    # Signals that are always the same as q.
    ("reg q_reg; assign q = q_reg; always @(posedge clk) if (!q_reg) q_reg <= a;", 0, 0, 1),
    ("reg [3:0] q_reg = 0; assign q = q_reg; watch p(.in(q_reg));", 0, 0, 1),
    ("wire one = a, two = one; assign q = one; assign other = one;", 0, 0, 2),
    ("wire one; wire two; assign one = two; assign q = one; assign two = a; assign other = {one, two};", 0, 0, 2),
    ("wire one, two; assign one = two; assign two = one; assign q = one;", 0, 0, 1),  # it must not search forever
    ("assign q = a; assign other = a;", 0, 0, 0),  # but not an input,
    ("assign q = SIZE; assign other = SIZE;", 0, 0, 0),  # a number,
    ("reg q_reg; assign q = q_reg + 1; assign other = q_reg;", 0, 0, 0),  # or something that has another value
    ("reg q_reg; assign q = q_reg; assign q = a; assign other = q_reg;", 0, 0, 0),
])
def test_what_the_design_does_with_an_output(tmp_path, body, watches, reads, copies):
    (tmp_path / "parts.sv").write_text("""module part(input logic in, output logic [3:0] out); endmodule
        module watch(input logic [3:0] in); endmodule""")
    output, = read(tmp_path, f"module d(input clk, a, output [3:0] q); {body} endmodule").outputs
    assert (len(output.watched), len(output.read), len(output.copies)) == (watches, reads, copies)
    assert not output.unsure


@pytest.mark.parametrize("ports, body", [
    ("output q", "assign q = a; unknown p(.in(q));"),  # it could also be an output
    ("output q", "assign q = a; unknown p(q);"),
    ("output q", "unknown p(.in(a), .out(q)); unknown r(.in(q));"),  # one of these sets q, but which?
    ("output q", "assign q[0] = a; both p(.pad(q));"),
    ("output q", "assign q = a; ports p(q);"),  # its first port depends on an `ifdef
    ("output q", "assign q = a; always @(posedge clk) count(q);"),  # a task can also set it
    ("output q", "assign q = a; `CONNECT(q)"),
    ("output q", "assign q = a; always @(posedge clk) begin : watch if (a) count(q); end"),  # not a part called watch
    ("output reg q = 0", "reg b; always @(posedge clk) q++;"),
    ("output reg q = 0", "always @(posedge clk) count(q);"),
    ("output q", "reg q_reg; assign q = q_reg; always @(posedge clk) begin q_reg <= a; count(q_reg); end"),
    ("output q", "assign q = a;\n`ifdef FAST\nassign b = (a;\n`endif"),  # brackets that do not match
    ("output q", "assign q = a;\n`ifdef FAST\nassign b = (a;\n`else\nassign b = a];\n`endif"),
])
def test_it_knows_when_it_is_not_sure(tmp_path, ports, body):
    (tmp_path / "parts.sv").write_text("""module both(inout pad); endmodule
        module watch(input in); endmodule
        module ports(\n`ifdef FAST\noutput more,\n`endif\ninput in); endmodule""")
    assert read(tmp_path, f"module d(input clk, a, {ports}); {body} endmodule").outputs[0].unsure


def test_an_input_is_not_the_same_signal_in_the_old_style_either(tmp_path):
    design = "module d(clk, a, q); input clk, a; output q; assign q = a; assign other = a; endmodule"
    assert read(tmp_path, design).outputs[0].copies == set()


def test_directions_of_the_ports_of_a_part(tmp_path):
    (tmp_path / "a.v").write_text("module a(input x, y, output reg [1:0] z, inout w); endmodule")
    (tmp_path / "b.v").write_text("module b(z, x, y); input x, y; output z; endmodule // module gone(input x);")
    (tmp_path / "c.sv").write_text("module c(input x, bus.master m,\n`ifdef Y\ninput y,\n`endif\noutput z); endmodule")
    (tmp_path / "g.sv").write_text("module g(input x, bus m, input word_t y, z); endmodule\nmodule cut(input x")
    for folder in ("one", "two", "sim_build"):  # an old build is not used
        (tmp_path / folder).mkdir()
        (tmp_path / folder / "e.v").write_text(f"module e({'output' if folder == 'sim_build' else 'input'} x); endmodule")
        (tmp_path / folder / "f.v").write_text(f"module f({'input' if folder == 'one' else 'output'} x); endmodule")
    ports = uses.Parts(tmp_path).ports
    assert ports("a") == dict(x="input", y="input", z="output", w="inout") | dict(enumerate(["input"] * 2 + ["output", "inout"]))
    assert ports("b") == dict(z="output", x="input", y="input") | dict(enumerate(["output", "input", "input"]))
    assert ports("c") == dict(x="input", m="inout", y="input", z="output")  # positions depend on the `ifdef
    assert ports("g") == dict(x="input", m="inout", y="input", z="input") | dict(enumerate(["input", "inout", "input", "input"]))
    assert ports("e") == {"x": "input", 0: "input"}
    assert ports("f") is ports("missing") is ports("cut") is None
