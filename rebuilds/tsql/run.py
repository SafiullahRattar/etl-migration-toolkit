"""Run the T-SQL rebuilds on SQL Server in plan order and extract their target tables.

    python -m rebuilds.tsql.run --exports samples/powercenter --data samples/data \\
        --baseline out/baseline --out out/rebuild/tsql

The server is taken from MSSQL_HOST (default localhost) and MSSQL_PORT (default 1433), and
the sa password from MSSQL_SA_PASSWORD.
"""

import os
import time
from pathlib import Path

import pymssql

from etlmig.errors import ToolkitError
from etlmig.model import Table
from etlmig.parser import load_repository
from etlmig.tabular import Row, write_rows
from rebuilds import harness

DATABASE = "warranty_dw"
SCRIPTS = Path(__file__).parent
PROCEDURES = ("usp_load_dim_customer", "usp_load_fact_claim", "usp_load_agg_claim_monthly")


def connect(database: str, wait_seconds: float = 120) -> pymssql.Connection:
    """Connect as sa, waiting for a server that is still starting."""
    password = os.environ.get("MSSQL_SA_PASSWORD")
    if not password:
        raise ToolkitError("set MSSQL_SA_PASSWORD to the sa password of the SQL Server")
    deadline = time.monotonic() + wait_seconds
    while True:
        try:
            return pymssql.connect(
                server=os.environ.get("MSSQL_HOST", "localhost"),
                port=os.environ.get("MSSQL_PORT", "1433"),
                user="sa",
                password=password,
                database=database,
                autocommit=True,
                login_timeout=5,
            )
        except pymssql.OperationalError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(2)


def create_database() -> None:
    """A fresh database. The binary collation compares text exactly, as PowerCenter does;
    the server default would treat 'ap' and 'AP' as equal."""
    with connect("master") as connection, connection.cursor() as cursor:
        cursor.execute(f"DROP DATABASE IF EXISTS {DATABASE}")
        cursor.execute(f"CREATE DATABASE {DATABASE} COLLATE Latin1_General_100_BIN2")


def insert_rows(cursor: pymssql.Cursor, table: Table, rows: list[Row]) -> None:
    names = [field.name for field in table.fields]
    statement = (
        f"INSERT INTO dbo.{table.name} ({', '.join(names)}) "
        f"VALUES ({', '.join(['%s'] * len(names))})"
    )
    cursor.executemany(statement, [tuple(row[name] for name in names) for row in rows])


def select_rows(cursor: pymssql.Cursor, table: Table) -> list[Row]:
    names = [field.name for field in table.fields]
    cursor.execute(f"SELECT {', '.join(names)} FROM dbo.{table.name}")
    return [dict(zip(names, values, strict=True)) for values in cursor.fetchall()]


def main() -> None:
    args = harness.arguments("Run the T-SQL rebuilds and extract their target tables.")
    repository = load_repository(args.exports)
    inputs = harness.load_inputs(repository, args.data, args.baseline)

    create_database()
    with connect(DATABASE) as connection, connection.cursor() as cursor:
        cursor.execute("SET DATEFORMAT ymd")
        cursor.execute((SCRIPTS / "00_schema.sql").read_text(encoding="utf-8"))
        for name, rows in inputs.items():
            insert_rows(cursor, repository.table(name), rows)
        for procedure in PROCEDURES:
            cursor.execute((SCRIPTS / f"{procedure}.sql").read_text(encoding="utf-8"))
            cursor.execute(f"EXEC dbo.{procedure}")
        for name in harness.rebuilt_targets(repository):
            rows = select_rows(cursor, repository.targets[name])
            write_rows(args.out / f"{name}.jsonl", rows)
            print(f"{name}: {len(rows)} rows")


if __name__ == "__main__":
    main()
