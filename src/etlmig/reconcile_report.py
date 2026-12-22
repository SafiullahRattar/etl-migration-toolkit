"""Markdown and HTML rendering of a reconciliation.

Both formats are written from one list of blocks, so they always say the same thing.
"""

import html
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal

from etlmig import markdown
from etlmig.functions import Value
from etlmig.reconcile import (
    ColumnProfile,
    Key,
    Reconciliation,
    TableComparison,
    canonical,
)


@dataclass(frozen=True)
class Heading:
    level: int
    text: str


@dataclass(frozen=True)
class Paragraph:
    text: str


@dataclass(frozen=True)
class Grid:
    headers: tuple[str, ...]
    rows: tuple[tuple[str, ...], ...]


Block = Heading | Paragraph | Grid

_STYLE = """
body { font-family: system-ui, sans-serif; color: #111; background: #fff; margin: 2rem auto;
       max-width: 72rem; padding: 0 1rem; line-height: 1.45; }
h1, h2 { border-bottom: 2px solid #111; padding-bottom: 0.2rem; }
table { border-collapse: collapse; margin: 0.75rem 0 1.5rem; }
th, td { border: 1px solid #444; padding: 0.3rem 0.6rem; text-align: left; vertical-align: top; }
th { background: #e8e8e8; }
td { font-family: ui-monospace, Consolas, monospace; font-size: 0.9rem; }
td.pass { background: #0a6b2b; color: #fff; font-weight: 700; }
td.fail { background: #b00020; color: #fff; font-weight: 700; }
"""


def _verdict(passed: bool) -> str:
    return "PASS" if passed else "FAIL"


def _show(value: Value) -> str:
    """A value as the reader should see it: NULL spelled out, text quoted, decimals as stored."""
    if value is None:
        return "NULL"
    if isinstance(value, Decimal):
        return format(value, "f")
    return canonical(value)


def _show_key(key: Key) -> str:
    return ", ".join(_show(part) for part in key)


def _profile_cells(profile: ColumnProfile | None) -> tuple[str, str, str]:
    if profile is None:
        return ("missing", "missing", "missing")
    total = "" if profile.total is None else format(profile.total, "f")
    return (str(profile.nulls), total, profile.checksum[:12])


def _table_blocks(mapping: str, table: TableComparison) -> list[Block]:
    candidate_rows = "no output" if table.candidate_rows is None else str(table.candidate_rows)
    blocks: list[Block] = [
        Heading(2, f"{mapping}: {table.table}"),
        Paragraph(
            f"Verdict: {_verdict(table.passed)}. Compared on {', '.join(table.key_columns)}. "
            f"Baseline rows: {table.baseline_rows}. Rebuild rows: {candidate_rows}."
        ),
    ]
    if table.problems:
        blocks.append(Grid(("Problem",), tuple((problem,) for problem in table.problems)))
    if table.columns:
        rows = []
        for column in table.columns:
            ours, theirs = _profile_cells(column.baseline), _profile_cells(column.candidate)
            rows.append(
                (
                    column.name,
                    column.kind,
                    ours[0],
                    theirs[0],
                    ours[1],
                    theirs[1],
                    ours[2],
                    theirs[2],
                    str(column.differing_rows),
                    _verdict(column.passed),
                )
            )
        blocks.append(
            Grid(
                (
                    "Column",
                    "Type",
                    "Nulls, baseline",
                    "Nulls, rebuild",
                    "Sum, baseline",
                    "Sum, rebuild",
                    "Checksum, baseline",
                    "Checksum, rebuild",
                    "Rows differing",
                    "Result",
                ),
                tuple(rows),
            )
        )
    if table.mismatches:
        blocks.append(Paragraph("Sample of differing values:"))
        blocks.append(
            Grid(
                ("Key", "Column", "Baseline", "Rebuild"),
                tuple(
                    (_show_key(m.key), m.column, _show(m.baseline), _show(m.candidate))
                    for m in table.mismatches
                ),
            )
        )
    key_samples = (
        ("Baseline keys missing from the rebuild", table.missing_keys),
        ("Keys in the rebuild that the baseline does not have", table.unexpected_keys),
        ("Keys with a different number of rows", table.miscounted_keys),
    )
    for title, keys in key_samples:
        if keys:
            blocks.append(Paragraph(f"{title} (sample):"))
            blocks.append(Grid(("Key",), tuple((_show_key(key),) for key in keys)))
    return blocks


def _blocks(result: Reconciliation) -> list[Block]:
    passed = sum(mapping.passed for mapping in result.mappings)
    blocks: list[Block] = [
        Heading(1, f"Reconciliation report: {result.label}"),
        Paragraph(
            f"Verdict: {_verdict(result.passed)}. {passed} of {len(result.mappings)} mapping(s) "
            "match the legacy baseline."
        ),
        Paragraph(
            "Each target table of the rebuild is compared with the baseline on row count, "
            "column set, null count, sum and checksum per column, and row by row on its key."
        ),
        Heading(2, "Summary"),
        Grid(
            ("Mapping", "Table", "Baseline rows", "Rebuild rows", "Verdict"),
            tuple(
                (
                    mapping.mapping,
                    table.table,
                    str(table.baseline_rows),
                    "no output" if table.candidate_rows is None else str(table.candidate_rows),
                    _verdict(table.passed),
                )
                for mapping in result.mappings
                for table in mapping.tables
            ),
        ),
    ]
    if result.without_baseline:
        blocks.append(
            Paragraph(
                "Not reconciled, because there is no baseline output: "
                + ", ".join(result.without_baseline)
                + "."
            )
        )
    for mapping in result.mappings:
        for table in mapping.tables:
            blocks += _table_blocks(mapping.mapping, table)
    return blocks


def render_markdown(result: Reconciliation) -> str:
    lines: list[str] = []
    for block in _blocks(result):
        match block:
            case Heading(level, text):
                lines += ["#" * level + " " + text, ""]
            case Paragraph(text):
                lines += [text, ""]
            case Grid(headers, rows):
                escaped = [[markdown.cell(value) for value in row] for row in rows]
                lines += [*markdown.table(headers, escaped), ""]
    return "\n".join(lines)


def _html_row(tag: str, cells: Sequence[str]) -> str:
    def cell(value: str) -> str:
        marker = f' class="{value.lower()}"' if tag == "td" and value in ("PASS", "FAIL") else ""
        return f"<{tag}{marker}>{html.escape(value)}</{tag}>"

    return "<tr>" + "".join(cell(value) for value in cells) + "</tr>"


def render_html(result: Reconciliation) -> str:
    """A self-contained page: no scripts, no external files."""
    body: list[str] = []
    for block in _blocks(result):
        match block:
            case Heading(level, text):
                body.append(f"<h{level}>{html.escape(text)}</h{level}>")
            case Paragraph(text):
                body.append(f"<p>{html.escape(text)}</p>")
            case Grid(headers, rows):
                body.append("<table>")
                body.append(_html_row("th", headers))
                body += [_html_row("td", row) for row in rows]
                body.append("</table>")
    title = html.escape(f"Reconciliation report: {result.label}")
    return (
        '<!DOCTYPE html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        f"<title>{title}</title>\n<style>{_STYLE}</style>\n</head>\n<body>\n"
        + "\n".join(body)
        + "\n</body>\n</html>\n"
    )
