"""PySpark rebuild of m_AGG_CLAIM_MONTHLY: claim totals by month and product category."""

from pyspark.sql import DataFrame
from pyspark.sql import functions as F


def build(fact_claim: DataFrame, dim_product: DataFrame) -> DataFrame:
    categories = dim_product.select(F.col("PRODUCT_KEY").alias("LKP_PRODUCT_KEY"), "CATEGORY")
    # LKP_PRODUCT_CATEGORY, then EXP_CLAIM_MONTH. TRUNC(CLAIM_DATE_KEY / 100) is integer
    # division, which div does without going through a floating point number.
    claims = fact_claim.join(
        categories, F.col("PRODUCT_KEY").eqNullSafe(F.col("LKP_PRODUCT_KEY")), "left"
    ).select(
        F.expr("CLAIM_DATE_KEY div 100").alias("CLAIM_MONTH"),
        F.coalesce("CATEGORY", F.lit("UNKNOWN")).alias("CATEGORY"),
        "CLAIM_ID",
        "CLAIM_DATE_KEY",
        "IN_WARRANTY_FLAG",
        "CLAIM_AMOUNT",
        "REPAIR_COST",
        "PAYABLE_AMOUNT",
    )
    # AGG_MONTH_CATEGORY. Like PowerCenter, these aggregates ignore NULLs.
    return claims.groupBy("CLAIM_MONTH", "CATEGORY").agg(
        F.count("CLAIM_ID").alias("CLAIM_COUNT"),
        F.sum(F.when(F.col("IN_WARRANTY_FLAG") == "Y", 1).otherwise(0)).alias("IN_WARRANTY_COUNT"),
        F.sum("CLAIM_AMOUNT").alias("TOTAL_CLAIM_AMOUNT"),
        F.sum("PAYABLE_AMOUNT").alias("TOTAL_PAYABLE_AMOUNT"),
        F.round(F.avg("REPAIR_COST"), 2).alias("AVG_REPAIR_COST"),
        F.max("CLAIM_AMOUNT").alias("MAX_CLAIM_AMOUNT"),
        F.min("CLAIM_DATE_KEY").alias("FIRST_CLAIM_DATE_KEY"),
    )
