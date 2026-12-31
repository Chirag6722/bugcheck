"""The moving picture at the top of the README: it stands where it should, and the file is whole. What it shows, only a person can see."""

import re

import pytest

from test_github import ROOT

PICTURE = ROOT / "docs" / "bugcheck.gif"
MOST = 5_000_000  # bytes. A reader waits for it, and git keeps it for ever


class NotWhole(Exception):
    """The file ends too early, or has something in it that is no part of a GIF."""


def read(data):
    """The size of the picture, how often it is shown again (0: without an end, None: not said), its pictures as (left, top, wide, high,
    hundredths of a second), and how many texts are in the file that a viewer never shows. After the format GIF89a."""
    at = 0

    def take(count):
        nonlocal at
        if at + count > len(data):
            raise NotWhole("it ends too early")
        at += count
        return data[at - count:at]

    def number():
        return int.from_bytes(take(2), "little")

    def blocks():
        """The parts of one block, each with its length in front, up to an empty one."""
        found = []
        while size := take(1)[0]:
            found.append(take(size))
        return found

    if take(6) != b"GIF89a":
        raise NotWhole("it is no GIF89a")
    size, flags = (number(), number()), take(3)[0]
    if flags & 128:
        take(3 * 2 ** (flags % 8 + 1))
    again, pictures, texts, time = None, [], 0, 0
    while (kind := take(1)) != b";":
        if kind == b"!":
            label, parts = take(1)[0], blocks()
            if label == 0xF9 and len(parts) == 1 and len(parts[0]) == 4:
                time = int.from_bytes(parts[0][1:3], "little")
            elif label == 0xFF and parts[:1] == [b"NETSCAPE2.0"] and len(parts) == 2 and len(parts[1]) == 3:
                again = int.from_bytes(parts[1][1:], "little")
            else:
                texts += 1
        elif kind == b",":
            box, flags = [number() for _ in range(4)], take(1)[0]
            if flags & 128:
                take(3 * 2 ** (flags % 8 + 1))
            if not 2 <= take(1)[0] <= 8 or not blocks():
                raise NotWhole("a picture without anything in it")
            pictures.append((*box, time))
        else:
            raise NotWhole("something that is no part of a GIF")
    if at != len(data):
        raise NotWhole("something stands behind the end")
    return size, again, pictures, texts


def mistakes(data):
    """What is wrong with this file as the picture of the README."""
    try:
        (wide, high), again, pictures, texts = read(data)
    except NotWhole as problem:
        return [str(problem)]
    found = [] if len(data) <= MOST else ["it is too big"]
    if wide != 800 or not 400 <= high <= 600:  # a README on GitHub is a little wider than that, so each letter is as big as it was made
        found.append("it has another size")
    if again != 0:
        found.append("it stops")
    if texts:
        found.append("it has a text that a viewer never shows")
    if not pictures or pictures[0][:4] != (0, 0, wide, high):
        found.append("the first picture does not fill it")
    if any(left + across > wide or top + down > high for left, top, across, down, _ in pictures):
        found.append("a picture is outside")
    if any(time < 5 for *_, time in pictures):  # browsers show such a short picture longer
        found.append("a picture is too short")
    if not 2000 <= sum(time for *_, time in pictures) <= 3000:
        found.append("it does not take 20 to 30 seconds")
    return found


def test_the_picture_is_whole():
    assert mistakes(PICTURE.read_bytes()) == []


def loop(data):
    return data.index(b"!\xff\x0bNETSCAPE2.0")


@pytest.mark.parametrize("change, mistake", [
    (lambda data: data[:-1], "it ends too early"),
    (lambda data: data[:len(data) // 2], "it ends too early"),
    (lambda data: b"GIF87a" + data[6:], "it is no GIF89a"),
    (lambda data: data + b"\n", "something stands behind the end"),
    (lambda data: data[:-1] + b"!\xfe\x05hello\x00;", "it has a text that a viewer never shows"),
    (lambda data: data[:loop(data)] + data[loop(data) + 19:], "it stops"),
    (lambda data: data[:loop(data) + 16] + b"\x03" + data[loop(data) + 17:], "it stops"),
    (lambda data: data[:6] + b"\x21" + data[7:], "it has another size"),
    (lambda data: data[:-1] + b"!\xf9\x04\x04\x02\x00\x00\x00,\x00\x00\x00\x00\x01\x00\x01\x00\x00\x02\x02D\x01\x00;",
     "a picture is too short"),
    (lambda data: data[:-1] + b"!\xf9\x04\x04\x0a\x00\x00\x00,\x20\x03\x00\x00\x01\x00\x01\x00\x00\x02\x02D\x01\x00;", "a picture is outside"),
    (lambda data: data[:-1] + b"!\xf9\x04\x04\xe8\x03\x00\x00,\x00\x00\x00\x00\x01\x00\x01\x00\x00\x02\x02D\x01\x00;",
     "it does not take 20 to 30 seconds"),
    (lambda data: data[:-1] + b"!\xfe" + (b"\xff" + bytes(255)) * (MOST // 256 + 1) + b"\x00;", "it is too big"),
])
def test_a_broken_picture_is_seen(change, mistake):
    """One change each. The real file is right, so what is found comes from the change."""
    assert mistake in mistakes(change(PICTURE.read_bytes()))


def test_the_readme_begins_with_it():
    """Directly under the title. The first sentence that a reader reads stays the one that says how early this version is."""
    title, picture, first = (ROOT / "README.md").read_text(encoding="utf-8").split("\n\n")[:3]
    assert title == "# bugcheck" and first.startswith("**This is an early version, ")
    text, = re.fullmatch(r"!\[([^\[\]\n\"]+)\]\(docs/bugcheck\.gif\)", picture).groups()
    # For everybody who cannot see it: all three parts, and what came out. The numbers and names in it are held by check_numbers.py
    begin, middle, end = ("Moving picture. It begins with a drawing on our website: ", " Then the bugcheck command of this page runs ",
                          " It ends with the report page ")
    assert text.startswith(begin) and text.count(middle) == 1 and text.count(end) == 1 and text.endswith(".")
