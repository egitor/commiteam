"""Helpers that quote, shorten or format a text."""

import re
from collections.abc import Iterable
from datetime import datetime

NOTE_LENGTH = 500
FEEDBACK_LENGTH = 10_000
PART_LENGTHS = (10_000, 3_000, 1_000, 300)


def _quote(text: str) -> str:
    """A mark before every line. No text can end this quote or leave it.
    Without the marks, it is the same text, character for character."""
    lines = text.splitlines(keepends=True)
    # A line break at the end opens one more line, which needs a mark too.
    if not lines or lines[-1].splitlines() != [lines[-1]]:
        lines.append("")
    return "".join(f"> {line}" for line in lines)


def _numbered(items: Iterable[str]) -> str:
    return "\n".join(f"{number}. {item}" for number, item in enumerate(items, start=1))


def _one_line(text: str) -> str:
    """Also drop control characters: the text can come from a sandbox."""
    seen = "".join(char for char in text if char.isprintable() or char.isspace())
    return " ".join(seen.split())


def _plain(text: str) -> str:
    """Text that Markdown shows as it is: no links, pictures, HTML or styles."""
    return re.sub(r"([\\`*_\[\]<>~&])", r"\\\1", _one_line(text))


def _number(value: int | None) -> str:
    return "unknown" if value is None else f"{value:,}".replace(",", " ")


def _list(items: list[str]) -> str:
    """One line for each item, so that no item can look like a heading."""
    return "\n".join(f"- {line}" for item in items if (line := _one_line(item)))


def _short(text: str) -> str:
    line = _one_line(text)
    return line if len(line) <= NOTE_LENGTH else line[:NOTE_LENGTH].rstrip() + "…"


def _block(text: str, limit: int | None = None) -> str:
    """A code block: no links, mentions or headings from the text of an agent."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if limit is not None and len(text) > limit:
        text = f"{text[:limit]}\n… (cut: {limit} of {len(text)} characters)"
    return _fence(text)


def _fence(text: str) -> str:
    longest = max(map(len, re.findall("`+", text)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}text\n{text}\n{fence}"


def _visible(path: str) -> str:
    """One line without hidden characters, different for each name. Other letters stay
    readable."""
    text = "".join(
        char
        if char.isprintable() and char != "\\"
        else char.encode("unicode_escape").decode()
        for char in path
    )
    # Nobody sees a space at the end of a line.
    return f"{text[:-1]}\\x20" if text.endswith(" ") else text


def _lf(text: str) -> str:
    # The web pages of git hosts save other line ends.
    return re.sub("\r+\n", "\n", text)


def paused_until(moment: datetime) -> str:
    """In the local time of the maintainer."""
    return f"paused until {moment.astimezone():%d.%m %H:%M}"


def _sections(parts: dict[str, str]) -> str:
    return "\n\n".join(f"## {title}\n\n{text}" for title, text in parts.items())
