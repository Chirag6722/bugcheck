"""An output that bugcheck cannot see must never lead to "all checked". Only the real simulations need a simulator."""

import re

import pytest

from bugcheck import cli, github, record, report_page, saved, verilog
from test_command import RUN, make_project

BODY = "reg s = 0; always @(posedge clk) s <= ~s; assign top = s, q = ~s;\nendmodule\n"
MACRO = "`define OUT output wire\nmodule d(input clk,\n `OUT q, output wire top);\n" + BODY
INCLUDE = 'module d(clk, q, top);\n`include "rtl/ports.vh"\noutput wire top;\n' + BODY
OLD_STYLE = "`define OUT(name) output wire name\nmodule d(clk, q, top);\ninput clk;\n`OUT(q);\noutput wire top;\n" + BODY
BENCH = """`timescale 1ns/1ps
module tb; reg clk = 0, expected = 1; wire q, top;
d one(.clk(clk), .q(q), .top(top));
initial begin
  repeat (4) begin #5 clk = 1; #5 clk = 0; if (top !== expected) $fatal(1, "top is wrong"); expected = ~expected; end
  $finish;
end
endmodule
"""
SEEN = [("top", "CHECKED", ["failed"] * 3, "")]


def hidden(text, name="d"):
    return verilog.read_module(text, name).hidden


@pytest.mark.parametrize("design, where", [
    (MACRO, ["the macro `OUT (line 3)"]),
    (INCLUDE, ["the direction of the port clk (line 1)", "the direction of the port q (line 1)"]),
    (OLD_STYLE, ["the direction of the port q (line 2)"]),
    ('module d(input clk,\n`include "ports.vh"\noutput top);\nendmodule', ['`include "ports.vh" (line 2)']),
    ("module d(input clk, `PORTS\n output top);\nendmodule", ["the macro `PORTS (line 1)"]),
    ("module d(input clk, `PORTS(a, 3), output top);\nendmodule", ["the macro `PORTS (line 1)"]),
    ("module d(clk, top, `MORE);\ninput clk; output top;\nendmodule", ["the macro `MORE (line 1)"]),
    ("module d(output `TYPE top);\nendmodule", ["the macro `TYPE (line 1)"]),
    ("module d(output top, bus.master m);\nendmodule", ["the port m, which can be an interface (line 1)"]),
    ("module d(output top, ref int m);\nendmodule", ["the port m, which is a ref (line 1)"]),
    ("module d(output top,\n`ifdef A input `else output `endif q);\nendmodule", ["the direction of the port q (line 2)"]),
    ("module d(output top,\n`ifdef A input clk, `endif q);\nendmodule", ["the direction of the port q (line 2)"]),
    ("module d(output top,\n`ifdef A input `endif q);\nendmodule", ["the direction of the port q (line 2)"]),
    ("module d(top, q);\noutput top;\n`ifdef A input `else output `endif q;\nendmodule", ["the direction of the port q (line 1)"]),
    ("module d(top, q);\noutput top;\n`ifdef A input q; `else `OUT q; `endif\nendmodule", ["the direction of the port q (line 1)"]),
    ("module d(a, q, top);\ninput a; output top;\n`OUT q;\nclocking cb @(posedge a); input q; endclocking\nendmodule",
     ["the direction of the port q (line 1)"]),
    ("module d(a, q, top);\ninput a; output top;\n`OUT q;\ndefault clocking @(posedge a); input q; endclocking\nendmodule",
     ["the direction of the port q (line 1)"]),
    # a macro after "=" can be more than a number: "0, r = 0"
    ("module d(input a, output reg q = `INIT);\nendmodule", ["the macro `INIT (line 1)"]),
    ("module d(input a, output reg q = 0 `MORE);\nendmodule", ["the macro `MORE (line 1)"]),
    ("module d(input a, output reg q = 0\n`include \"more.vh\"\n);\nendmodule", ['`include "more.vh" (line 2)']),
    ("module d(input a, output reg [3:0] q = {2'b0, `TWO}, output b);\nendmodule", ["the macro `TWO (line 1)"]),
    ("module d(output top,\n`ifdef A\ninput b\n`else\nb\n`endif\n);\nendmodule", ["the direction of the port b (line 5)"]),
    ("module d(input a, output top\n`ifdef SMALL\n);\n`else\n, output q);\n`endif\nendmodule", ["the port list, which is partly inside an `ifdef (line 3)"]),
    ("module d(input a, output top\n`ifdef SMALL\n)\n`else\n, output q)\n`endif\n;\nendmodule", None),
    ("module d(a, top\n`ifdef SMALL\n);\n`else\n, q);\n`endif\ninput a; output top;\n`OUT q;\nendmodule",
     ["the port list, which is partly inside an `ifdef (line 3)"]),
    ("module d\n`ifdef S\n(input a, output top\n`else\n(input a, output q\n`endif\n);\nendmodule", None),
    ("module d(input a,\n`define R [7:0]\noutput q,\noutput top);\nendmodule", ["a `define inside the port list (line 2)"]),
    ("module d(input a,\n`define R 8\noutput q,\noutput top);\nendmodule", ["a `define inside the port list (line 2)", "the direction of the port q (line 3)"]),
    ("module d(a,\n`define R 8\nq, top);\ninput a; output q; output top;\nendmodule", ["a `define inside the port list (line 2)"]),
    ("`ifdef A\nmodule d(output top, output q);\n`else\nmodule d(output top);\n`endif\nendmodule", ["another first line for the same module (line 2)"]),
])
def test_what_can_hide_an_output(design, where):
    if where is None:  # bugcheck cannot read it at all, which is safe too
        with pytest.raises(verilog.VerilogError):
            hidden(design)
    else:
        assert hidden(design) == where


@pytest.mark.parametrize("design", [
    "module d #(parameter W = `W) (input [`W-1:0] a, (* keep = `K *) output reg [`MAX(3, 4):0] top = 4'd0, output b);\nendmodule",
    "module d(input wire logic signed [3:0] a, b, output var logic top, c, inout e);\nendmodule",
    "module d(a, b, top);\ninput [`W-1:0] a, b;\noutput [`W:0] top;\nreg [`W:0] top;\n`include \"functions.vh\"\n`CHECK(a)\nendmodule",
    "module d(.in(a), .out({b, c[3:0]}), .none());\ninput a; output b; output [W:0] c;\nendmodule",
    "module d(input a,\n`ifdef MORE\ninput b, output c,\n`endif\noutput top);\nendmodule",
    "`ifndef GUARD\n`define GUARD\nmodule d(input a, output top);\nendmodule\n`endif",
    "module e(`PORTS);\nendmodule\nmodule d(input a, output top);\nendmodule\nmodule f(`PORTS);\nendmodule",
    "module d(a, top);\ninput a; output top;\ntask t; input x; output y; begin end endtask\nendmodule",
    "module d();\nendmodule", "module d;\nendmodule",
    "module d(a, q, top);\ninput a; output q, top;\nclocking cb @(posedge a); input q; endclocking\ndefault clocking cb;\nendmodule",
    "module d(clocking, top);\ninput clocking; output top; reg top;\nalways @(posedge clocking) top <= clocking;\nendmodule",
    "module d(input int a, int b, integer c, byte e, real f, time g, output top);\nendmodule",
    "module d(input a, // no `define here\n/* `define X */ output top);\n`define R 8\nendmodule",
    "`ifdef A\nmodule d(input a, output top);\nendmodule\n`else\nmodule e(input a);\nendmodule\n`endif",
])
def test_no_false_alarm(design):
    assert hidden(design) == []


def module(design=MACRO):
    return verilog.read_module(design)


def test_never_all_checked():
    text, code = cli.report("rtl/d.v", module(), SEEN)
    assert code == 2
    assert "\nCHECKED: 1 of 1 that bugcheck can see (top)\n" in text
    assert "\nTHERE CAN BE MORE OUTPUTS. bugcheck does not know what is in:\n  the macro `OUT (line 3)" in text
    assert cli.report("rtl/d.v", module(), [("top", "NOT CHECKED", ["passed"] * 3, "")])[1] == 1
    usual, code = cli.report("rtl/d.v", module(MACRO.replace("`OUT q", "output q")), SEEN)
    assert code == 0 and "\nCHECKED: 1 of 1 (top)" in usual and "MORE OUTPUTS" not in usual


def test_only_hidden_outputs():
    only = module("module d(input clk, `OUT q);\nendmodule")
    with pytest.raises(cli.NoAnswer, match=r"no output that bugcheck can break.*the macro `OUT \(line 1\)"):
        cli.check_outputs(None, "", only)


def test_the_recorder_says_it_too():
    run = {(("folder", "vvp"), 1): {"tb.one": record.Record([(0, ["1"]), (5, ["0"])], 10, -9, ["0"])}}
    text, code = record.report("rtl/d.v", module(), run, run)
    assert code == 2 and "SAME" not in text and "the macro `OUT (line 3)" in text
    assert "CAN'T TELL: the recorded outputs are the same, but there can be more outputs." in text
    text, code = record.report("rtl/d.v", module(MACRO.replace("`OUT q", "output q")), run, run)
    assert code == 0 and "SAME: both runs gave the same records." in text


def results(tmp_path, seen=SEEN, where=("the macro `OUT (line 3)",)):
    target = tmp_path / "results.json"
    saved.save(target, saved.about(tmp_path, "rtl/d.v", 1), "rtl/d.v", "d", "make", verilog.BREAKS, seen, where)
    return target


def test_the_file_and_the_page(tmp_path):
    data = report_page.read(results(tmp_path))
    assert data["designs"][0]["hidden"] == ["the macro `OUT (line 3)"]
    page = report_page.page(data)
    assert "bugcheck found no gap, but there can be outputs that it cannot see." in page
    assert "The tests noticed every mistake that changed an output" not in page and "The results of all" not in page
    warning = re.search(r'<p class="warning">.*?</p>', page, re.S)[0]
    assert "There can be more outputs." in warning and "the macro `OUT (line 3)" in warning and "<code>d</code>" in warning


def test_without_hidden_outputs_the_file_stays_the_same(tmp_path):
    data = report_page.read(results(tmp_path, where=()))
    assert "hidden" not in data["designs"][0]
    page = report_page.page(data)
    assert "The results of all 1 outputs:" in page and "more outputs" not in page


@pytest.mark.parametrize("wrong", [[], "the macro", [""], [3], None])
def test_wrong_field_in_the_file(tmp_path, wrong):
    data = report_page.read(results(tmp_path))
    data["designs"][0]["hidden"] = wrong
    with pytest.raises(report_page.BadFile, match="hidden"):
        report_page.check(data)


def test_the_github_summary(tmp_path):
    page, colour = github.summary(results(tmp_path))
    assert colour == github.GREEN and page.startswith("## bugcheck: 1 noticed, and there can be outputs that bugcheck cannot see\n")
    assert "noticed all three kinds" not in page and "There can be more outputs" in page and "&#96;OUT" in page


# With a simulator

@pytest.mark.parametrize("design", [MACRO, INCLUDE, OLD_STYLE], ids=["macro", "include", "old style"])
def test_real_runs(tmp_path, capsys, design):
    project = make_project(tmp_path, "", "`timescale 1ns/1ps\n" + design)
    (project / "rtl" / "ports.vh").write_text("input clk; output wire q;\n")
    (project / "tb.v").write_text(BENCH)
    words = ["--project", str(project), "--file", "rtl/d.v", "--test", RUN]
    assert cli.main(words) == 2
    printed = capsys.readouterr().out
    assert "CHECKED: 1 of 1 that bugcheck can see (top)" in printed and "MORE OUTPUTS" in printed
    assert record.main(words) == 2
    printed = capsys.readouterr().out
    assert "SAME" not in printed and "CAN'T TELL" in printed and "MORE OUTPUTS" in printed
