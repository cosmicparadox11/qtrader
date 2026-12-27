"""Long pages cut into parts: nothing may be lost, and no part may be too long."""

import json
import random

import pytest

from qtrader.harness.sheets import MOST_REPLY, sheets, size

DIFF = "--- a.py\n+++ a.py\n@@ -1 +1 @@\n" + "".join(f'+x = "{n}"\n' for n in range(9000))


def test_a_page_that_fits_is_only_put_in_order():
    assert [list(p) for p in sheets({"a": 1, "b": 2, "c": 3}, ("c", "missing"))] == [["c", "a", "b"]]


@pytest.mark.parametrize(
    "value",
    [
        DIFF,
        "x" * 100_000,  # one endless line
        "\x01" * 40_000,  # each takes six characters in a reply
        "😀₹\n" * 20_000,
        [{"n": n, "text": "y" * 300} for n in range(300)],
        {f"k{n}": "z" * 900 for n in range(100)},
    ],
)
def test_nothing_is_lost_and_nothing_is_too_long(value):
    parts = sheets({"diff": value, "after": "end", "request": "r"}, ("request", "diff"))
    assert all(size(p) <= MOST_REPLY for p in parts)
    assert [p["page"] for p in parts] == list(range(1, len(parts) + 1)) and {p["of"] for p in parts} == {
        len(parts)
    }
    pieces = [p["diff"] for p in parts if "diff" in p]
    whole = pieces[0]
    for piece in pieces[1:]:
        whole = whole | piece if isinstance(value, dict) else whole + piece
    assert whole == value
    assert parts[0]["request"] == "r" and parts[-1]["after"] == "end"


def test_an_entry_that_is_too_long_by_itself_is_given_as_text():
    parts = sheets({"reports": [{"a": 1}, {"b": "w" * 70_000}, {"c": 3}]}, ())
    assert all(size(p) <= MOST_REPLY for p in parts)
    pieces = [p["reports"] for p in parts]
    assert pieces[0] == [{"a": 1}] and pieces[-1] == [{"c": 3}]
    assert json.loads("".join(pieces[1:-1])) == [{"b": "w" * 70_000}]


def test_each_part_of_a_diff_names_the_file_it_goes_on_in():
    text = DIFF + "--- old.sql\n+++ deleted\n@@ -1 +0,0 @@\n" + "--- note\n+++ x\n" + "-- gone\n" * 9000
    parts = sheets({"diff": text}, ("diff",))
    named = [p.get("diff_goes_on_in") for p in parts]
    assert named[0] is None and set(named[1:]) == {"a.py", "old.sql"} and named[-1] == "old.sql"


def test_random_pages_survive():
    rng = random.Random(7)
    for _ in range(60):
        page = {f"k{i}": rng.choice('ab\n"₹\\') * rng.randint(0, 25_000) for i in range(6)}
        parts, seen = sheets(page, ("k3", "k1")), {}
        for part in parts:
            assert size(part) <= MOST_REPLY
            for key in page:
                seen[key] = seen.get(key, "") + part.get(key, "")
        assert seen == page
