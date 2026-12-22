from datetime import datetime
from decimal import Decimal
from pathlib import Path

import pytest

from etlmig.functions import Value
from etlmig.model import Field
from etlmig.tabular import DataError, Row, conform, read_rows, read_seed, write_rows
from tests.builders import field, table

ORDERS = table(
    "ORDERS",
    "source",
    field("ID"),
    field("AMOUNT", "decimal", 8, 2),
    field("NOTE", "varchar", 10),
    field("PLACED", "datetime"),
)


def test_seed_values_are_typed_and_empty_fields_are_null(tmp_path: Path) -> None:
    seed = tmp_path / "ORDERS.csv"
    seed.write_text(
        "ID,AMOUNT,NOTE,PLACED\n1,10.50,first,2024-01-31\n2,,,2024-02-01T13:45:00\n",
        encoding="utf-8",
    )
    assert read_seed(seed, ORDERS) == [
        {"ID": 1, "AMOUNT": Decimal("10.50"), "NOTE": "first", "PLACED": datetime(2024, 1, 31)},
        {"ID": 2, "AMOUNT": None, "NOTE": None, "PLACED": datetime(2024, 2, 1, 13, 45)},
    ]


def test_seed_problems_name_the_file_line_and_column(tmp_path: Path) -> None:
    seed = tmp_path / "ORDERS.csv"
    seed.write_text("ID,AMOUNT,NOTE,PLACED\n1,ten,x,2024-01-31\n", encoding="utf-8")
    with pytest.raises(
        DataError, match=r"ORDERS\.csv line 2: column AMOUNT: 'ten' is not a decimal"
    ):
        read_seed(seed, ORDERS)

    seed.write_text("ID,AMOUNT\n1,2\n", encoding="utf-8")
    with pytest.raises(DataError, match="header does not match the columns of ORDERS"):
        read_seed(seed, ORDERS)

    with pytest.raises(DataError, match="no data for table ORDERS"):
        read_seed(tmp_path / "missing.csv", ORDERS)


def test_rows_round_trip_and_keep_null_apart_from_the_empty_string(tmp_path: Path) -> None:
    rows: list[Row] = [
        {"ID": 1, "AMOUNT": Decimal("0.10"), "NOTE": "", "PLACED": datetime(2024, 1, 31, 8, 30)},
        {"ID": 2, "AMOUNT": None, "NOTE": None, "PLACED": None},
    ]
    path = tmp_path / "nested" / "ORDERS.jsonl"
    write_rows(path, rows)
    assert read_rows(path, ORDERS) == rows
    assert '"AMOUNT": "0.10"' in path.read_text(encoding="utf-8")


def test_reading_rows_rejects_a_value_of_the_wrong_type(tmp_path: Path) -> None:
    path = tmp_path / "ORDERS.jsonl"
    path.write_text('{"ID": "1"}\n', encoding="utf-8")
    with pytest.raises(DataError, match="column ID: '1' is not a integer"):
        read_rows(path, ORDERS)


def test_reading_rows_keeps_columns_the_table_does_not_define(tmp_path: Path) -> None:
    path = tmp_path / "ORDERS.jsonl"
    path.write_text('{"ID": 1, "EXTRA": "kept"}\n', encoding="utf-8")
    assert read_rows(path, ORDERS) == [{"ID": 1, "EXTRA": "kept"}]


def test_conform_fits_exact_values_to_the_column_type() -> None:
    amount = field("AMOUNT", "decimal", 8, 2)
    assert str(conform(Decimal("12.5"), amount)) == "12.50"
    assert str(conform(3, amount)) == "3.00"
    assert conform(Decimal("7.00"), field("N")) == 7
    assert conform(None, amount) is None


@pytest.mark.parametrize(
    ("value", "column"),
    [
        (Decimal("12.345"), field("AMOUNT", "decimal", 8, 2)),
        (Decimal("1234567.00"), field("AMOUNT", "decimal", 8, 2)),
        (Decimal("7.5"), field("N")),
        ("too long text", field("NOTE", "varchar", 10)),
        ("2024-01-01", field("PLACED", "datetime")),
        (5, field("NOTE", "varchar", 10)),
    ],
)
def test_conform_refuses_silent_rounding_truncation_and_type_changes(
    value: Value, column: Field
) -> None:
    with pytest.raises(DataError, match="does not fit"):
        conform(value, column)


def test_conform_refuses_null_in_a_not_null_column() -> None:
    not_null = Field("ID", "int", 10, 0, nullable=False, primary_key=True)
    with pytest.raises(DataError, match="column ID: NULL in a NOT NULL column"):
        conform(None, not_null)
