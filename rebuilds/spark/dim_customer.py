"""PySpark rebuild of m_DIM_CUSTOMER: staged customers, a region lookup and a surrogate key."""

from pyspark.sql import DataFrame, Window
from pyspark.sql import functions as F


def build(stg_customers: DataFrame, ref_region: DataFrame) -> DataFrame:
    regions = ref_region.select(F.col("REGION_CODE").alias("LKP_REGION_CODE"), "REGION_NAME")
    # LKP_REF_REGION. A PowerCenter lookup matches NULL to NULL, so the join is null safe.
    customers = stg_customers.join(
        regions, F.col("REGION_CODE").eqNullSafe(F.col("LKP_REGION_CODE")), "left"
    )
    return customers.select(
        # SEQ_CUSTOMER_KEY. The Source Qualifier sorts on CUSTOMER_ID and the sequence starts
        # at 1 on every run, so the key is the position in that order.
        F.row_number().over(Window.orderBy("CUSTOMER_ID")).alias("CUSTOMER_KEY"),
        "CUSTOMER_ID",
        # FIRST_NAME || ' ' || LAST_NAME skips a NULL operand, as concat_ws does.
        F.trim(F.concat_ws(" ", "FIRST_NAME", "LAST_NAME")).alias("FULL_NAME"),
        # SUBSTR(EMAIL, INSTR(EMAIL, '@') + 1): the whole address when it has no @.
        F.col("EMAIL").substr(F.instr("EMAIL", "@") + 1, F.length("EMAIL")).alias("EMAIL_DOMAIN"),
        "REGION_CODE",
        F.coalesce("REGION_NAME", F.lit("Unknown")).alias("REGION_NAME"),
        "CREATED_DATE",
    )
