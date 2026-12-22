"""Small helpers for writing Markdown reports."""

from collections.abc import Iterable, Sequence


def cell(value: object) -> str:
    """Text that is safe inside a table cell."""
    return str(value).replace("|", "\\|").replace("\n", " ")


def code(value: object) -> str:
    """Inline code that is safe inside a table cell."""
    return f"`{cell(value)}`"


def table(headers: Sequence[str], rows: Iterable[Sequence[object]]) -> list[str]:
    """Lines of a table. Cells are written as given, so escape free text with cell or code."""
    lines = ["| " + " | ".join(headers) + " |", "|" + " --- |" * len(headers)]
    lines.extend("| " + " | ".join(str(value) for value in row) + " |" for row in rows)
    return lines


def listing(values: Iterable[str]) -> str:
    """A comma separated list, or a dash-free placeholder when there is nothing to list."""
    return ", ".join(values) or "none"
