-- T-SQL rebuild of m_DIM_CUSTOMER: staged customers, a region lookup and a surrogate key.
CREATE OR ALTER PROCEDURE dbo.usp_load_dim_customer
AS
BEGIN
    SET NOCOUNT ON;

    TRUNCATE TABLE dbo.DIM_CUSTOMER;

    INSERT INTO dbo.DIM_CUSTOMER
        (CUSTOMER_KEY, CUSTOMER_ID, FULL_NAME, EMAIL_DOMAIN, REGION_CODE, REGION_NAME, CREATED_DATE)
    SELECT
        -- SEQ_CUSTOMER_KEY. The Source Qualifier sorts on CUSTOMER_ID and the sequence starts
        -- at 1 on every run, so the key is the position in that order.
        ROW_NUMBER() OVER (ORDER BY c.CUSTOMER_ID),
        c.CUSTOMER_ID,
        -- FIRST_NAME || ' ' || LAST_NAME skips a NULL operand, as CONCAT does.
        LTRIM(RTRIM(CONCAT(c.FIRST_NAME, ' ', c.LAST_NAME))),
        -- SUBSTR(EMAIL, INSTR(EMAIL, '@') + 1): the whole address when it has no @.
        SUBSTRING(c.EMAIL, CHARINDEX('@', c.EMAIL) + 1, LEN(c.EMAIL)),
        c.REGION_CODE,
        COALESCE(r.REGION_NAME, 'Unknown'),
        c.CREATED_DATE
    FROM dbo.STG_CUSTOMERS AS c
    -- LKP_REF_REGION. A PowerCenter lookup matches NULL to NULL.
    LEFT JOIN dbo.REF_REGION AS r
        ON r.REGION_CODE IS NOT DISTINCT FROM c.REGION_CODE;
END;
