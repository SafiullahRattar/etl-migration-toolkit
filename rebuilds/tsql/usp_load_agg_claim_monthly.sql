-- T-SQL rebuild of m_AGG_CLAIM_MONTHLY: claim totals by month and product category.
CREATE OR ALTER PROCEDURE dbo.usp_load_agg_claim_monthly
AS
BEGIN
    SET NOCOUNT ON;

    TRUNCATE TABLE dbo.AGG_CLAIM_MONTHLY;

    WITH claims AS (
        SELECT
            -- TRUNC(CLAIM_DATE_KEY / 100): dividing two integers already truncates.
            f.CLAIM_DATE_KEY / 100 AS CLAIM_MONTH,
            COALESCE(p.CATEGORY, 'UNKNOWN') AS CATEGORY,
            f.CLAIM_ID,
            f.CLAIM_DATE_KEY,
            f.IN_WARRANTY_FLAG,
            f.CLAIM_AMOUNT,
            f.REPAIR_COST,
            f.PAYABLE_AMOUNT
        FROM dbo.FACT_CLAIM AS f
        -- LKP_PRODUCT_CATEGORY. Lookups match NULL to NULL.
        LEFT JOIN dbo.DIM_PRODUCT AS p
            ON p.PRODUCT_KEY IS NOT DISTINCT FROM f.PRODUCT_KEY
    )
    INSERT INTO dbo.AGG_CLAIM_MONTHLY
        (CLAIM_MONTH, CATEGORY, CLAIM_COUNT, IN_WARRANTY_COUNT, TOTAL_CLAIM_AMOUNT,
         TOTAL_PAYABLE_AMOUNT, AVG_REPAIR_COST, MAX_CLAIM_AMOUNT, FIRST_CLAIM_DATE_KEY)
    -- AGG_MONTH_CATEGORY. Like PowerCenter, these aggregates ignore NULLs.
    SELECT
        CLAIM_MONTH,
        CATEGORY,
        COUNT(CLAIM_ID),
        SUM(CASE WHEN IN_WARRANTY_FLAG = 'Y' THEN 1 ELSE 0 END),
        SUM(CLAIM_AMOUNT),
        SUM(PAYABLE_AMOUNT),
        ROUND(AVG(REPAIR_COST), 2),
        MAX(CLAIM_AMOUNT),
        MIN(CLAIM_DATE_KEY)
    FROM claims
    GROUP BY CLAIM_MONTH, CATEGORY;
END;
