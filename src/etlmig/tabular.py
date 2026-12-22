"""Typed table files: seed data as CSV, mapping outputs as JSON Lines.

Seed files use an empty field for NULL, so they cannot hold an empty string. Outputs are JSON
Lines, which keep NULL and the empty string apart. Decimals are written as strings and dates
in ISO format so nothing is lost, and both are read back through the table definition.
"""

import csv
import json
from collections.abc import Iterable, Mapping
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from etlmig.errors import ToolkitError
from etlmig.functions import Value
from etlmig.model import Field, Table

Row = dict[str, Value]


class DataError(ToolkitError):
    """A data file or a value does not fit its table definition."""


def read_seed(path: Path, table: Table) -> list[Row]:
    """Read a seed CSV file, typing each column from the table definition."""
    fields = {field.name: field for field in table.fields}
    try:
        with path.open(newline="", encoding="utf-8") as handle:
            reader = csv.DictReader(handle)
            if set(reader.fieldnames or ()) != set(fields):
                raise DataError(f"{path.name}: header does not match the columns of {table.name}")
            return [
                {
                    name: _parse(text, fields[name], path, reader.line_num)
                    for name, text in r.items()
                }
                for r in reader
            ]
    except OSError as error:
        raise DataError(f"no data for table {table.name}: cannot read {path}") from error


def _parse(text: str | None, field: Field, path: Path, line: int) -> Value:
    if not text:
        return None
    try:
        if field.kind == "integer":
            return int(text)
        if field.kind == "decimal":
            return Decimal(text)
        if field.kind == "date":
            return datetime.fromisoformat(text)
    except (ValueError, InvalidOperation) as error:
        message = f"{path.name} line {line}: column {field.name}: {text!r} is not a {field.kind}"
        raise DataError(message) from error
    return text


def write_rows(path: Path, rows: Iterable[Mapping[str, Value]]) -> None:
    """Write rows as JSON Lines."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        for row in rows:
            handle.write(json.dumps({name: _encode(value) for name, value in row.items()}) + "\n")


def _encode(value: Value) -> int | str | None:
    if value is None or isinstance(value, str) or type(value) is int:
        return value
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, datetime):
        return value.isoformat()
    raise DataError(f"cannot write a value of type {type(value).__name__}: {value!r}")


def read_rows(path: Path, table: Table) -> list[Row]:
    """Read JSON Lines, typing the columns the table defines and keeping any others as they are."""
    fields = {field.name: field for field in table.fields}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as error:
        raise DataError(f"no data for table {table.name}: cannot read {path}") from error
    return [
        {
            name: _decode(value, fields[name], path) if name in fields else value
            for name, value in json.loads(line).items()
        }
        for line in lines
    ]


def _decode(value: object, field: Field, path: Path) -> Value:
    if value is None:
        return None
    if field.kind == "integer" and type(value) is int:
        return value
    if field.kind == "decimal" and isinstance(value, str):
        return Decimal(value)
    if field.kind == "date" and isinstance(value, str):
        return datetime.fromisoformat(value)
    if field.kind == "string" and isinstance(value, str):
        return value
    raise DataError(f"{path.name}: column {field.name}: {value!r} is not a {field.kind}")


def conform(value: Value, field: Field) -> Value:
    """Fit a value to a target column, refusing anything that would need silent rounding,
    truncation or a NULL in a NOT NULL column."""
    if value is None:
        if not field.nullable:
            raise DataError(f"column {field.name}: NULL in a NOT NULL column")
        return None
    if field.kind == "integer" and isinstance(value, int | Decimal) and value == int(value):
        return int(value)
    if field.kind == "decimal" and isinstance(value, int | Decimal):
        exact = Decimal(value).quantize(Decimal(1).scaleb(-field.scale))
        if exact == value and len(exact.as_tuple().digits) <= field.precision:
            return exact
    if field.kind == "string" and isinstance(value, str) and len(value) <= field.precision:
        return value
    if field.kind == "date" and isinstance(value, datetime):
        return value
    raise DataError(f"column {field.name}: {value!r} does not fit {field.datatype}")
