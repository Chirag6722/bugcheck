"""Where the right value of a new check comes from. An AI wrote missing checks for us, and copied a mistake of the design into the test."""

import pytest

from bugcheck import cli
from test_github import made_up, plain
from test_never import FIFO, results, seen, with_reasons
from test_report_page import make

SAYS = ("If you add a check, take the right value from the description of the design, and not from the design file. "
        "If you copy it from there, the test also accepts the mistakes of the design.")
GOOD, MISSED, PIN, UNCLEAR, ENDLESS = (
    ("a", "CHECKED", ["failed"] * 3), ("b", "NOT CHECKED", ["passed"] * 3), ("c", "PIN NOT CHECKED", ["pin missed"] * 3),
    ("d", "CAN'T TELL", ["can't tell"] * 3), ("e", "CHECKED?", ["did not end"] * 3))


@pytest.mark.parametrize("rows, there", [
    ([MISSED], True), ([("b", "PARTLY CHECKED", ["passed", "failed", "failed"])], True), ([PIN], True), ([UNCLEAR], True),
    ([GOOD, MISSED, PIN, UNCLEAR, ENDLESS], True),  # said once, and not at each output
    ([GOOD], False), ([GOOD, ENDLESS], False),
])
def test_it_is_said_once_wherever_a_check_is_missing(tmp_path, rows, there):
    screen, _ = cli.report("fifo.v", FIFO, with_reasons(rows))
    page, _ = made_up(tmp_path, with_reasons(rows))
    _, html = make(tmp_path, results("fifo", rows))
    assert [text.count(SAYS) for text in (screen, plain(page), seen(html))] == [int(there)] * 3


def test_in_the_report_it_stands_before_the_first_advice(tmp_path):
    text = seen(make(tmp_path, results("fifo", [GOOD, PIN, MISSED]))[1])
    assert text.index("What is wrong, and how to fix it") < text.index(SAYS) < text.index("How to fix it:")
    text = seen(make(tmp_path, results("fifo", [GOOD, PIN]))[1])
    assert text.index("Look at these yourself") < text.index(SAYS) < text.index("What to do next:")
