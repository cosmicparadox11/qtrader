"""Builds HTML in which every text and attribute is escaped, so nothing an agent wrote can become a tag."""

from __future__ import annotations

from html import escape
from typing import Any

ALONE = ("input", "meta", "link")


class Html(str):
    """Text that is already HTML."""


def h(tag: str, *children: Any, **attributes: Any) -> Html:
    """h("p", "text", class_="quiet"). A trailing underscore is dropped from attribute names."""
    named = "".join(
        f' {name.rstrip("_").replace("_", "-")}="{escape(str(value))}"'
        for name, value in attributes.items()
        if value not in (None, "")
    )
    inside = "".join(c if isinstance(c, Html) else escape(str(c)) for c in children if c is not None)
    return Html(f"<{tag}{named}>" + ("" if tag in ALONE else f"{inside}</{tag}>"))


def join(parts: Any) -> Html:
    return Html("".join(part if isinstance(part, Html) else escape(str(part)) for part in parts))
