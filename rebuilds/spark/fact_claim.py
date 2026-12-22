"""PySpark rebuild of m_FACT_CLAIM: dimension keys and warranty measures for each claim."""

from decimal import Decimal

from pyspark.sql import DataFrame
from pyspark.sql import functions as F

PAYABLE_SHARE = Decimal("0.85")


def build(stg_claims: DataFrame, dim_customer: DataFrame, dim_product: DataFrame) -> DataFrame:
    customers = dim_customer.select(F.col("CUSTOMER_ID").alias("LKP_CUSTOMER_ID"), "CUSTOMER_KEY")
    products = dim_product.select(
        F.col("PRODUCT_ID").alias("LKP_PRODUCT_ID"), "PRODUCT_KEY", "WARRANTY_MONTHS"
    )
    # LKP_DIM_CUSTOMER and LKP_DIM_PRODUCT. Lookups match NULL to NULL.
    claims = stg_claims.join(
        customers, F.col("CUSTOMER_ID").eqNullSafe(F.col("LKP_CUSTOMER_ID")), "left"
    ).join(products, F.col("PRODUCT_ID").eqNullSafe(F.col("LKP_PRODUCT_ID")), "left")

    # ADD_TO_DATE(PURCHASE_DATE, 'MM', WARRANTY_MONTHS): a year-month interval also stops at
    # the last day of a shorter month. An unknown product or purchase date gives NULL, and a
    # NULL condition is false, so those claims are out of warranty.
    warranty_end = F.col("PURCHASE_DATE") + F.make_ym_interval(
        months=F.col("WARRANTY_MONTHS").cast("int")
    )
    in_warranty = F.when(F.col("CLAIM_DATE") <= warranty_end, "Y").otherwise("N")
    claim_day = F.col("CLAIM_DATE").cast("date")
    payable = F.col("STATUS_CODE").isin("AP", "PD") & (F.col("IN_WARRANTY_FLAG") == "Y")

    return claims.withColumn("IN_WARRANTY_FLAG", in_warranty).select(
        "CLAIM_ID",
        F.coalesce("CUSTOMER_KEY", F.lit(-1)).alias("CUSTOMER_KEY"),
        F.coalesce("PRODUCT_KEY", F.lit(-1)).alias("PRODUCT_KEY"),
        # TO_INTEGER(TO_CHAR(CLAIM_DATE, 'YYYYMMDD'))
        (F.year(claim_day) * 10000 + F.month(claim_day) * 100 + F.dayofmonth(claim_day)).alias(
            "CLAIM_DATE_KEY"
        ),
        F.when(F.col("STATUS_CODE") == "AP", "Approved")
        .when(F.col("STATUS_CODE") == "PD", "Paid")
        .when(F.col("STATUS_CODE") == "RJ", "Rejected")
        .otherwise("Open")
        .alias("CLAIM_STATUS"),
        F.datediff(claim_day, F.col("PURCHASE_DATE").cast("date")).alias("DAYS_TO_CLAIM"),
        "IN_WARRANTY_FLAG",
        "CLAIM_AMOUNT",
        "REPAIR_COST",
        # ROUND in PowerCenter rounds half away from zero. So does round on a decimal;
        # bround would round half to even and lose a cent on amounts such as 350.625.
        F.when(payable, F.round(F.col("CLAIM_AMOUNT") * F.lit(PAYABLE_SHARE), 2))
        .otherwise(F.lit(0))
        .alias("PAYABLE_AMOUNT"),
    )
