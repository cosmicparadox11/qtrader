"""Reads YAML once per version of a file. The text is looked at every time, so an edit counts at once."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml


@lru_cache(maxsize=256)
def parsed(text: str) -> Any:
    """What the text means. The same object comes back for the same text, so nobody may change it."""
    return yaml.safe_load(text)


def read_yaml(path: Path) -> Any:
    return parsed(path.read_text(encoding="utf-8"))
