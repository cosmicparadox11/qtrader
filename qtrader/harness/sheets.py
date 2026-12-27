"""Cuts a long page into parts that an agent can read whole.

Claude Code gives an agent a tool's reply only up to 50,000 characters (its MCP docs, read on 25 Dec 2026). It
saves a longer one to a file that the desk's agents may not open, and shows them the first 2 KB.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from typing import Any

MOST_REPLY = 30_000  # characters in one reply, well below what Claude Code cuts off
ROOM = MOST_REPLY - 1_000  # what the notes around the content may take
FILE = re.compile(r"^--- (.+)\n\+\+\+ (.+)\n@@", re.MULTILINE)


def size(value: Any) -> int:
    """Characters of the reply that carries this value, counted the way Claude Code does."""
    return len(json.dumps(value, ensure_ascii=False).encode("utf-16-le", "surrogatepass")) // 2


def sheets(page: dict[str, Any], first: tuple[str, ...]) -> list[dict[str, Any]]:
    """The page in reading order, the keys in `first` before all others, in as few parts as fit.

    Nothing is left out: the pieces of a text, put together, are the text.
    """
    keys = [key for key in first if key in page] + [key for key in page if key not in first]
    whole = {key: page[key] for key in keys}
    if size(whole) <= MOST_REPLY:
        return [whole]
    found: list[dict[str, Any]] = [{}]
    for key, value in whole.items():
        room = ROOM - size({key: ""})
        if size(found[-1] | {key: value}) <= ROOM:
            found[-1][key] = value
            continue
        shown = ""
        for number, piece in enumerate([value] if size(value) <= room else _pieces(value, room)):
            sheet = {key: piece}
            if number and isinstance(value, str) and (names := FILE.findall(shown)):
                old, new = names[-1]
                sheet = {f"{key}_goes_on_in": old if new == "deleted" else new, **sheet}
            shown += piece if isinstance(piece, str) else ""
            found.append(sheet)
    found = [sheet for sheet in found if sheet]
    total = len(found)
    for number, sheet in enumerate(found, start=1):
        more = (
            f"Read on: call this tool again with page {number + 1}. You need every page before you hand in."
        )
        note = {"page": number, "of": total, "next": more if number < total else "This is the last page."}
        found[number - 1] = note | sheet
    return found


def _pieces(value: Any, room: int) -> Iterator[Any]:
    """A value too long for one reply, in order. An entry that is itself too long is given as text."""
    if isinstance(value, str):
        yield from _text(value, room)
        return
    entries = [{k: v} for k, v in value.items()] if isinstance(value, dict) else [[v] for v in value]
    held = type(value)()
    for entry in entries:
        joined = held | entry if isinstance(value, dict) else held + entry
        if size(joined) <= room:
            held = joined
            continue
        if held:
            yield held
        held = type(value)()
        if size(entry) <= room:
            held = entry
        else:
            yield from _text(json.dumps(entry, ensure_ascii=False), room)
    if held:
        yield held


def _text(text: str, room: int) -> Iterator[str]:
    """Cut between lines. Only a line that is too long by itself is cut inside."""
    part = room // 6  # one character takes at most six in a reply
    held, used = [], 2
    for line in text.splitlines(keepends=True):
        short = [line] if size(line) <= room else [line[i : i + part] for i in range(0, len(line), part)]
        for piece in short:
            needs = size(piece) - 2
            if held and used + needs > room:
                yield "".join(held)
                held, used = [], 2
            held.append(piece)
            used += needs
    if held:
        yield "".join(held)
