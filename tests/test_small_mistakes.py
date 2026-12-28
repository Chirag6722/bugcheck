"""Small mistakes that we found with made-up projects. With real Icarus."""

import pytest

from test_command import CHECK_Q, CHECKED, NOT_CHECKED, RUN, bugcheck, make_project, private_temp  # noqa: F401


def test_a_style_check_that_only_our_own_line_breaks(tmp_path, capsys):
    """The broken copies have a $finish from us. So the good copy needs one too, or each break looks noticed."""
    project = make_project(tmp_path, "")
    code, rows, text = bugcheck(capsys, project, f"{RUN} && ! grep -q '[$]finish' rtl/d.v")
    assert code == 2 and not rows and "fail even when bugcheck edits the file without breaking anything" in text, text


def test_a_very_long_name(tmp_path, capsys):
    """The name of a folder can have 255 letters, and the second run adds some."""
    name = "q" * 212
    project = make_project(tmp_path, "", f"module d(input clk, output wire {name}, output wire r);\nreg s = 0;\n"
                                         f"always @(posedge clk) s <= ~s;\nassign {name} = s;\nassign r = {name};\nendmodule\n")
    (project / "tb.v").write_text(f"module tb; reg clk = 0; wire q, r; d one(.clk(clk), .{name}(q), .r(r));\n"
                                  "initial begin repeat (9) #5 clk = ~clk; $finish; end endmodule\n")
    code, rows, text = bugcheck(capsys, project)
    assert rows == {name: NOT_CHECKED, "r": NOT_CHECKED} and code == 1, text


@pytest.mark.parametrize("more", [(), ("--used-only",)])
def test_the_design_is_a_link_and_the_tests_read_the_real_file(tmp_path, capsys, more):
    project = make_project(tmp_path, CHECK_Q)
    (project / "d.v").symlink_to("rtl/d.v")
    code, rows, text = bugcheck(capsys, project, RUN, "d.v", *more)
    assert code == 2 and not rows and "this file is a link to rtl/d.v" in text and "old build" not in text, text
    if not more:
        code, rows, text = bugcheck(capsys, project, RUN.replace("rtl/d.v", "d.v"), "d.v")  # the opposite: they read the link
        assert rows == {"q": CHECKED, "top": NOT_CHECKED}, text
