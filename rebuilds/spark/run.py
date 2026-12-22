"""Run the PySpark rebuilds in plan order and extract their target tables.

    python -m rebuilds.spark.run --exports samples/powercenter --data samples/data \\
        --baseline out/baseline --out out/rebuild/pyspark
"""

from pyspark.sql import DataFrame, SparkSession
from pyspark.sql import functions as F
from pyspark.sql import types as T

from etlmig.model import Field, Table
from etlmig.parser import load_repository
from etlmig.tabular import Row, write_rows
from rebuilds import harness
from rebuilds.spark import agg_claim_monthly, dim_customer, fact_claim


def spark_type(field: Field) -> T.DataType:
    """The Spark type of a column. Dates have no time zone, like the legacy columns."""
    match field.kind:
        case "integer":
            return T.LongType()
        case "decimal":
            return T.DecimalType(field.precision, field.scale)
        case "date":
            return T.TimestampNTZType()
        case _:
            return T.StringType()


def to_frame(spark: SparkSession, table: Table, rows: list[Row]) -> DataFrame:
    schema = T.StructType([T.StructField(f.name, spark_type(f), True) for f in table.fields])
    return spark.createDataFrame([tuple(row[f.name] for f in table.fields) for row in rows], schema)


def load(frame: DataFrame, target: Table) -> DataFrame:
    """Give the frame the target table's columns and types, as loading the table would."""
    columns = [F.col(f.name).cast(spark_type(f)).alias(f.name) for f in target.fields]
    return frame.select(columns).cache()


def main() -> None:
    args = harness.arguments("Run the PySpark rebuilds and extract their target tables.")
    repository = load_repository(args.exports)
    inputs = harness.load_inputs(repository, args.data, args.baseline)

    spark = (
        SparkSession.builder.master("local[1]")
        .appName("etl-migration-rebuilds")
        .config("spark.ui.enabled", "false")
        .config("spark.sql.shuffle.partitions", "1")
        .config("spark.sql.session.timeZone", "UTC")
        .getOrCreate()
    )
    try:
        tables = {
            name: to_frame(spark, repository.table(name), rows) for name, rows in inputs.items()
        }
        targets = repository.targets
        tables["DIM_CUSTOMER"] = load(
            dim_customer.build(tables["STG_CUSTOMERS"], tables["REF_REGION"]),
            targets["DIM_CUSTOMER"],
        )
        tables["FACT_CLAIM"] = load(
            fact_claim.build(tables["STG_CLAIMS"], tables["DIM_CUSTOMER"], tables["DIM_PRODUCT"]),
            targets["FACT_CLAIM"],
        )
        tables["AGG_CLAIM_MONTHLY"] = load(
            agg_claim_monthly.build(tables["FACT_CLAIM"], tables["DIM_PRODUCT"]),
            targets["AGG_CLAIM_MONTHLY"],
        )
        for name in harness.rebuilt_targets(repository):
            rows = [row.asDict() for row in tables[name].collect()]
            write_rows(args.out / f"{name}.jsonl", rows)
            print(f"{name}: {len(rows)} rows")
    finally:
        spark.stop()


if __name__ == "__main__":
    main()
