-- T-SQL rebuild of m_FACT_CLAIM: dimension keys and warranty measures for each claim.
CREATE OR ALTER PROCEDURE dbo.usp_load_fact_claim
AS
BEGIN
    SET NOCOUNT ON;

    TRUNCATE TABLE dbo.FACT_CLAIM;

    WITH claims AS (
        SELECT
            s.CLAIM_ID,
            s.CLAIM_DATE,
            s.PURCHASE_DATE,
            s.STATUS_CODE,
            s.CLAIM_AMOUNT,
            s.REPAIR_COST,
            c.CUSTOMER_KEY,
            p.PRODUCT_KEY,
            -- ADD_TO_DATE(PURCHASE_DATE, 'MM', WARRANTY_MONTHS): DATEADD also stops at the
            -- last day of a shorter month. An unknown product or purchase date gives NULL,
            -- and a NULL condition is false, so those claims are out of warranty.
            CASE
                WHEN s.CLAIM_DATE <= DATEADD(MONTH, p.WARRANTY_MONTHS, s.PURCHASE_DATE) THEN 'Y'
                ELSE 'N'
            END AS IN_WARRANTY_FLAG
        FROM dbo.STG_CLAIMS AS s
        -- LKP_DIM_CUSTOMER and LKP_DIM_PRODUCT. Lookups match NULL to NULL.
        LEFT JOIN dbo.DIM_CUSTOMER AS c
            ON c.CUSTOMER_ID IS NOT DISTINCT FROM s.CUSTOMER_ID
        LEFT JOIN dbo.DIM_PRODUCT AS p
            ON p.PRODUCT_ID IS NOT DISTINCT FROM s.PRODUCT_ID
    )
    INSERT INTO dbo.FACT_CLAIM
        (CLAIM_ID, CUSTOMER_KEY, PRODUCT_KEY, CLAIM_DATE_KEY, CLAIM_STATUS, DAYS_TO_CLAIM,
         IN_WARRANTY_FLAG, CLAIM_AMOUNT, REPAIR_COST, PAYABLE_AMOUNT)
    SELECT
        CLAIM_ID,
        COALESCE(CUSTOMER_KEY, -1),
        COALESCE(PRODUCT_KEY, -1),
        -- TO_INTEGER(TO_CHAR(CLAIM_DATE, 'YYYYMMDD'))
        YEAR(CLAIM_DATE) * 10000 + MONTH(CLAIM_DATE) * 100 + DAY(CLAIM_DATE),
        CASE STATUS_CODE
            WHEN 'AP' THEN 'Approved'
            WHEN 'PD' THEN 'Paid'
            WHEN 'RJ' THEN 'Rejected'
            ELSE 'Open'
        END,
        DATEDIFF(DAY, PURCHASE_DATE, CLAIM_DATE),
        IN_WARRANTY_FLAG,
        CLAIM_AMOUNT,
        REPAIR_COST,
        -- ROUND on a decimal rounds half away from zero, as ROUND in PowerCenter does.
        CASE
            WHEN IN_WARRANTY_FLAG = 'Y' AND STATUS_CODE IN ('AP', 'PD')
                THEN ROUND(CLAIM_AMOUNT * 0.85, 2)
            ELSE 0
        END
    FROM claims;
END;
