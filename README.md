# ETL migration toolkit

![CI](https://github.com/SafiullahRattar/etl-migration-toolkit/actions/workflows/ci.yml/badge.svg)

A Python tool for moving legacy Informatica PowerCenter ETL to PySpark and T-SQL. It reads
PowerCenter XML exports, tells you what is in them and what will need a person, puts the
mappings in the order they have to be migrated, and then checks that each rebuilt mapping
produces the same rows as the legacy one.

## The problem

A legacy warehouse is a few hundred mappings that nobody has read end to end. Migrating it
raises three questions, and this toolkit has one command for each:

| Question | Command | What you get |
| --- | --- | --- |
| What do we have, and how hard is each piece? | `etlmig assess` | An inventory of every source, target, transformation and expression, a complexity score per mapping, and a list of constructs that need manual attention |
| In what order do we migrate? | `etlmig plan` | A dependency graph across mappings and workflows, and a migration sequence in waves |
| Does the rebuild produce the same data? | `etlmig baseline`, then `etlmig reconcile` | A parity report per mapping: row counts, column profiles, row by row differences, pass or fail |

```mermaid
flowchart TD
    exports["PowerCenter XML exports"] --> model["Parser and typed repository model"]
    model --> assess["assess: inventory, complexity, manual attention"]
    model --> plan["plan: dependency graph, migration waves"]
    model --> baseline["baseline: interpreter runs each mapping"]
    seeds["Seed source data"] --> baseline
    baseline --> legacy[("Legacy baseline tables")]
    seeds --> spark["PySpark rebuilds"]
    legacy --> spark
    seeds --> tsql["T-SQL rebuilds on SQL Server"]
    legacy --> tsql
    spark --> reconcile["reconcile"]
    tsql --> reconcile
    legacy --> reconcile
    reconcile --> report["Parity report: Markdown and HTML, exit code"]
```

## What this is and is not

- It was developed against hand-written sample exports that follow the PowerCenter XML export
  structure. It has not been run against a live Informatica server or a real repository.
- There is no Informatica in the loop. `etlmig baseline` runs each sample mapping through a
  small pure Python interpreter of the supported transformation subset. This stands in for
  the legacy system's results and makes parity checkable without Informatica.
- The rebuilds are real: PySpark jobs and T-SQL stored procedures. They run in GitHub Actions
  on Apache Spark and on a SQL Server 2022 container, and CI fails if their output differs
  from the baseline. They have not been run on Microsoft Fabric or any other cloud platform.
- The sample domain (warranty claims) and all data in it are invented.

## Quick start

Requires Python 3.12 or later and [uv](https://docs.astral.sh/uv/). The toolkit itself has no runtime
dependencies.

```console
uv sync
uv run etlmig assess   samples/powercenter
uv run etlmig plan     samples/powercenter
uv run etlmig baseline samples/powercenter --data samples/data
uv run pytest
```

`uv run python -m etlmig` is the same program, for machines whose policy blocks the
generated `etlmig` launcher.

## Walk-through on the sample repository

`samples/powercenter` holds two workflow exports for a small warranty claims warehouse:
7 mappings that stage customers and claims, load three dimensions and a fact, and build a
monthly aggregate. `samples/data` holds the source rows. All output below is copied from
real runs.

### 1. Assess

```console
$ uv run etlmig assess samples/powercenter
Parsed 7 mappings, 2 workflows, 9 sources and 8 targets.

Mapping              Transformations  Expressions  Complexity   Manual items
m_AGG_CLAIM_MONTHLY  4                10           18 (Medium)  0
m_DIM_CUSTOMER       4                4            10 (Low)     0
m_DIM_DEALER         3                3            30 (High)    4
m_DIM_PRODUCT        3                2            5 (Low)      0
m_FACT_CLAIM         4                10           18 (Medium)  0
m_STG_CLAIMS         5                5            15 (Medium)  0
m_STG_CUSTOMERS      3                5            8 (Low)      0

Manual attention: 5 item(s)
  m_DIM_DEALER / SQ_DEALERS: SQL override
  m_DIM_DEALER / EXP_DEALER_CLEANUP.o_PHONE: Unsupported function
  m_DIM_DEALER / EXP_DEALER_CLEANUP.o_LOAD_DATE: Run-time variable
  m_DIM_DEALER / UPD_DEALER: Unsupported transformation
  wf_LOAD_WARRANTY_CLAIMS / cmd_ARCHIVE_INVOICE_FILE: Workflow task

Wrote inventory.md and inventory.json to out/assess
```

`inventory.md` lists every source and target with the mappings that read and load it, every
function in use, and every expression of every mapping. The manual attention table says why
each item was flagged:

| Where | Category | Detail |
| --- | --- | --- |
| m_DIM_DEALER / SQ_DEALERS | SQL override | Sql Query: SELECT D.DEALER_ID, D.DEALER_NAME, D.PHONE, D.REGION_CODE FROM OPS.DEALERS D WHERE D.ACTIVE_FLAG = 'Y' |
| m_DIM_DEALER / EXP_DEALER_CLEANUP.o_PHONE | Unsupported function | function REG_REPLACE is not supported |
| m_DIM_DEALER / EXP_DEALER_CLEANUP.o_LOAD_DATE | Run-time variable | SYSDATE changes on every run, so its column cannot be reconciled |
| m_DIM_DEALER / UPD_DEALER | Unsupported transformation | Update Strategy transformation is not interpreted |
| wf_LOAD_WARRANTY_CLAIMS / cmd_ARCHIVE_INVOICE_FILE | Workflow task | Command task has to be rebuilt in the new orchestrator |

The complexity score is a sum: a weight per transformation (1 for Source Qualifier,
Expression, Filter and Sequence Generator, 3 for Lookup, Aggregator and Router, 4 for Joiner,
5 for a type the toolkit does not interpret), 1 per expression, and 5 per manual attention
item. Up to 10 is Low, 11 to 20 is Medium, 21 and over is High. It ranks mappings against
each other; it is not an estimate of hours.

### 2. Plan

A mapping depends on another when it reads or looks up a table the other loads, or when its
session follows the other's session in a workflow (through any tasks in between). Waves are
the layers of a topological sort.

```console
$ uv run etlmig plan samples/powercenter
7 mappings in 4 waves

Wave 1: m_DIM_DEALER, m_DIM_PRODUCT, m_STG_CLAIMS, m_STG_CUSTOMERS
Wave 2: m_DIM_CUSTOMER
Wave 3: m_FACT_CLAIM
Wave 4: m_AGG_CLAIM_MONTHLY

Workflow order: wf_LOAD_WARRANTY_DIMENSIONS, wf_LOAD_WARRANTY_CLAIMS
Wrote plan.md and plan.json to out/plan
```

`plan.md` gives the reason for every dependency, the tables that must exist before wave 1,
and this graph (solid arrows are source reads, dotted arrows are lookups):

```mermaid
flowchart LR
    subgraph wf_LOAD_WARRANTY_DIMENSIONS
        m_STG_CUSTOMERS["m_STG_CUSTOMERS<br/>wave 1"]
        m_DIM_CUSTOMER["m_DIM_CUSTOMER<br/>wave 2"]
        m_DIM_PRODUCT["m_DIM_PRODUCT<br/>wave 1"]
        m_DIM_DEALER["m_DIM_DEALER<br/>wave 1, manual work"]
    end
    subgraph wf_LOAD_WARRANTY_CLAIMS
        m_STG_CLAIMS["m_STG_CLAIMS<br/>wave 1"]
        m_FACT_CLAIM["m_FACT_CLAIM<br/>wave 3"]
        m_AGG_CLAIM_MONTHLY["m_AGG_CLAIM_MONTHLY<br/>wave 4"]
    end
    m_DIM_PRODUCT -.->|DIM_PRODUCT| m_AGG_CLAIM_MONTHLY
    m_FACT_CLAIM -->|FACT_CLAIM| m_AGG_CLAIM_MONTHLY
    m_STG_CUSTOMERS -->|STG_CUSTOMERS| m_DIM_CUSTOMER
    m_DIM_CUSTOMER -.->|DIM_CUSTOMER| m_FACT_CLAIM
    m_DIM_PRODUCT -.->|DIM_PRODUCT| m_FACT_CLAIM
    m_STG_CLAIMS -->|STG_CLAIMS| m_FACT_CLAIM
```

Mappings that depend on each other in a loop cannot be sequenced. `plan` stops with the loop
spelled out, for example `error: dependency cycle: m_b -> m_c -> m_a -> m_b`.

### 3. Baseline

```console
$ uv run etlmig baseline samples/powercenter --data samples/data
Wave  Mapping              Result
1     m_DIM_DEALER         skipped: 4 manual attention item(s)
1     m_DIM_PRODUCT        executed: DIM_PRODUCT 8 rows
1     m_STG_CLAIMS         executed: STG_CLAIMS 20 rows, STG_CLAIMS_REJECT 4 rows
1     m_STG_CUSTOMERS      executed: STG_CUSTOMERS 9 rows
2     m_DIM_CUSTOMER       executed: DIM_CUSTOMER 9 rows
3     m_FACT_CLAIM         executed: FACT_CLAIM 20 rows
4     m_AGG_CLAIM_MONTHLY  executed: AGG_CLAIM_MONTHLY 10 rows

Wrote 7 baseline tables to out/baseline
```

The mappings run in plan order, each reading the tables the earlier ones loaded. A mapping
with manual attention items is skipped instead of guessed at, and so is anything that reads
its output.

### 4. Rebuild

Three mappings are rebuilt twice, once in each target language:

| Mapping | What it exercises | PySpark | T-SQL |
| --- | --- | --- | --- |
| m_DIM_CUSTOMER | Dimension with a lookup and a surrogate key | `rebuilds/spark/dim_customer.py` | `rebuilds/tsql/usp_load_dim_customer.sql` |
| m_FACT_CLAIM | Fact load with two dimension lookups and date and rounding rules | `rebuilds/spark/fact_claim.py` | `rebuilds/tsql/usp_load_fact_claim.sql` |
| m_AGG_CLAIM_MONTHLY | Aggregate by month and category | `rebuilds/spark/agg_claim_monthly.py` | `rebuilds/tsql/usp_load_agg_claim_monthly.sql` |

PySpark needs Java 17 or later, and the T-SQL runner needs a SQL Server to connect to:

```console
uv sync --group spark
uv run python -m rebuilds.spark.run --exports samples/powercenter --data samples/data \
    --baseline out/baseline --out out/rebuild/pyspark

uv sync --group sqlserver
MSSQL_SA_PASSWORD=... uv run python -m rebuilds.tsql.run --exports samples/powercenter \
    --data samples/data --baseline out/baseline --out out/rebuild/tsql
```

The machine this was written on has neither Java nor Docker, so these two runners were
developed and verified in GitHub Actions only. Their output there:

```console
DIM_CUSTOMER: 9 rows
FACT_CLAIM: 20 rows
AGG_CLAIM_MONTHLY: 10 rows
```

### 5. Reconcile

From the SQL Server job of the CI run:

```console
$ uv run etlmig reconcile samples/powercenter --baseline out/baseline --candidate out/rebuild/tsql \
    --label "T-SQL rebuilds on SQL Server 2022" --mapping m_DIM_CUSTOMER --mapping m_FACT_CLAIM \
    --mapping m_AGG_CLAIM_MONTHLY --out out/reconcile/tsql
Reconciling T-SQL rebuilds on SQL Server 2022 against the baseline

Mapping              Table              Baseline rows  Rebuild rows  Verdict
m_DIM_CUSTOMER       DIM_CUSTOMER       9              9             PASS
m_FACT_CLAIM         FACT_CLAIM         20             20            PASS
m_AGG_CLAIM_MONTHLY  AGG_CLAIM_MONTHLY  10             10            PASS

PASS: 3 of 3 mapping(s) match the baseline
Wrote reconciliation.md and reconciliation.html to out/reconcile/tsql
```

And this is what a defect looks like. The test suite builds a fact rebuild that rounds the
payable amount half to even (what Python's `round` and Spark's `bround` do) where PowerCenter
rounds half away from zero. Row counts and null counts still match. The sum, the checksum
and the row by row diff do not, and the command exits with 1:

```console
Reconciling fact rebuild with half-even rounding against the baseline

Mapping       Table       Baseline rows  Rebuild rows  Verdict
m_FACT_CLAIM  FACT_CLAIM  20             20            FAIL
  FACT_CLAIM: 4 value(s) differ in 4 row(s)
  FACT_CLAIM: column checks failed: PAYABLE_AMOUNT

FAIL: 0 of 1 mapping(s) match the baseline
```

From its report (the eight other columns pass and are left out here):

| Column | Type | Nulls, baseline | Nulls, rebuild | Sum, baseline | Sum, rebuild | Checksum, baseline | Checksum, rebuild | Rows differing | Result |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| CLAIM_AMOUNT | decimal | 0 | 0 | 7370.84 | 7370.84 | d4f1ef0330dd | d4f1ef0330dd | 0 | PASS |
| PAYABLE_AMOUNT | decimal | 0 | 0 | 2244.23 | 2244.19 | 2b10bf66fb4b | 00b47a70fd26 | 4 | FAIL |

| Key | Column | Baseline | Rebuild |
| --- | --- | --- | --- |
| 5001 | PAYABLE_AMOUNT | 350.63 | 350.62 |
| 5002 | PAYABLE_AMOUNT | 86.11 | 86.10 |
| 5003 | PAYABLE_AMOUNT | 8.59 | 8.58 |
| 5009 | PAYABLE_AMOUNT | 126.57 | 126.56 |

## How parity is proven

1. **Same inputs.** A rebuild reads what the legacy mapping read. Source tables come from
   the seed files. Tables loaded by a mapping that has not been rebuilt come from the
   baseline. Tables loaded by a rebuilt mapping come from the rebuild itself, in plan order,
   so a defect in the customer dimension also shows up in the fact that looks it up.
2. **Same extract format.** Both runners write each target table as JSON Lines through the
   same writer the baseline uses. NULL and the empty string stay distinct, decimals are
   written as exact strings, and everything is read back through the PowerCenter target
   definition. `reconcile` never imports PySpark or a database driver.
3. **Four independent checks per table.** Row count. Column set. A profile of every column:
   null count, sum for numeric columns, and a SHA-256 checksum of the sorted values. A row
   by row diff on the primary key from the target definition, with a sample of differing
   values and of missing, unexpected and duplicated keys. A table without a key is compared
   as a bag of whole rows.
4. **A verdict that a pipeline can act on.** Any failed check fails the table, a failed
   table fails its mapping, and a failed mapping makes the command exit with 1. A table the
   rebuild did not produce at all is a failure, not a skip.

The sample data is small on purpose and built around the places where engines disagree.
These are the rules the interpreter follows (taken from the PowerCenter documentation, not
verified on a live server) and how each rebuild matches them:

| Rule | PySpark | T-SQL |
| --- | --- | --- |
| `ROUND` rounds half away from zero (412.50 * 0.85 = 350.625 becomes 350.63) | `round` on a decimal, not `bround` | `ROUND` on a decimal |
| `\|\|` skips a NULL operand (customer with no last name) | `concat_ws` | `CONCAT` |
| A lookup matches NULL to NULL | `eqNullSafe` join | `IS NOT DISTINCT FROM` join |
| A NULL condition is false (unknown product, missing purchase date) | `when(...).otherwise(...)` | `CASE WHEN ... ELSE` |
| `ADD_TO_DATE` in months stops at the end of a shorter month (31 August plus 6 months is 29 February) | Year-month interval | `DATEADD(MONTH, ...)` |
| Text comparison is case sensitive | Spark default | Database created with a binary collation |
| The sequence restarts at 1 and follows the sorted Source Qualifier | `row_number` over the natural key | `ROW_NUMBER` over the natural key |
| `TRUNC(key / 100)` drops the fraction | `div` | Integer division |

## Supported PowerCenter subset

The parser reads `POWERMART / REPOSITORY / FOLDER` exports: `SOURCE`, `TARGET`, `MAPPING`
with its `TRANSFORMATION`, `INSTANCE` and `CONNECTOR` elements, and `WORKFLOW` with its
`SESSION`, `TASK`, `TASKINSTANCE` and `WORKFLOWLINK` elements. Several export files are
merged into one repository; a table defined differently in two files is an error.

`assess` and `plan` work on any mapping the parser can read. `baseline` executes this subset:

| Transformation | Interpreted | Not interpreted |
| --- | --- | --- |
| Source Qualifier | One source, pass through, Number Of Sorted Ports | SQL override, source filter, user defined join, Select Distinct, joining several sources |
| Expression | Input, output and local variable ports | |
| Filter | Filter condition | |
| Lookup | Connected lookup on a table, equality conditions joined by AND, NULL matches NULL | Unconnected lookups, SQL override, more than one match (reported as an error) |
| Joiner | Normal, master outer, detail outer and full outer joins on equality conditions | |
| Router | User groups and the default group | |
| Aggregator | Group by ports with COUNT, SUM, AVG, MIN and MAX | Nested aggregates |
| Sequence Generator | NEXTVAL, Current Value, Increment By | CURRVAL, a sequence that continues between runs |
| Target | Insert into an empty table with strict typing: a value that would need rounding or truncation is an error | Update, delete, reject handling |

Expressions: number and string literals, `TRUE`, `FALSE`, `NULL`, the operators
`+ - * / || = != <> ^= < <= > >= AND OR NOT`, and these functions:

`ABS` `ADD_TO_DATE` (days, months) `CONCAT` `DATE_DIFF` (days) `DECODE` `IIF` `INITCAP`
`INSTR` `ISNULL` `LENGTH` `LOWER` `LTRIM` `RTRIM` `ROUND` `SUBSTR` `TO_CHAR` `TO_INTEGER`
`TRUNC` `UPPER`, and the aggregates `AVG` `COUNT` `MAX` `MIN` `SUM`.

Anything else is listed under manual attention by `assess` and keeps its mapping out of the
baseline: other transformation types (Update Strategy, Normalizer, Rank, Sorter, Union,
Stored Procedure and so on), other functions, SQL overrides, `SYSDATE` and `SESSSTARTTIME`,
mapping parameters, unconnected lookup calls, and workflow tasks other than Start and
Session. Two cases are not flagged by `assess` and stop `baseline` with an error instead:
Select Distinct, and a Source Qualifier that joins several sources. Reusable
transformations, shortcuts and mapplets are not resolved.

## Continuous integration

`.github/workflows/ci.yml` runs on every push to `main` and on pull requests:

| Job | What it runs |
| --- | --- |
| Lint and unit tests | `ruff check`, `ruff format --check`, `pytest`, then `assess` and `plan` on the samples |
| PySpark parity | `etlmig baseline`, the three PySpark rebuilds on Spark 4 with Java 17, then `etlmig reconcile` |
| SQL Server parity | `etlmig baseline`, the three stored procedures on a `mcr.microsoft.com/mssql/server:2022-latest` service container, then `etlmig reconcile` |

Each parity job uploads its Markdown and HTML report as an artifact and shows it on the run
page. The job fails when a mapping fails. The SQL Server container needs `ACCEPT_EULA=Y`,
which the workflow sets, and its sa password is a throwaway value in the workflow file.

`azure-pipelines.yml` defines the same stages for Azure Pipelines. It has not been run: this
repository is not connected to an Azure DevOps organization.

## Layout

```text
samples/powercenter/   two workflow exports: 7 mappings, 9 sources, 8 targets
samples/data/          seed rows for the source tables (CSV, empty field = NULL)
src/etlmig/
  parser.py model.py                   XML exports to a typed, immutable repository model
  expression.py functions.py evaluator.py   the expression language: parser, functions, evaluator
  inventory.py inventory_report.py     assess
  planner.py plan_report.py            plan
  interpreter.py baseline.py tabular.py     baseline, and typed CSV and JSON Lines files
  reconcile.py reconcile_report.py     reconcile
  cli.py                               the etlmig command
rebuilds/spark/        PySpark jobs and their runner
rebuilds/tsql/         schema, stored procedures and their runner
tests/                 unit tests, including the deliberately wrong rebuild
```

## Limits

- The baseline is this toolkit's reading of each mapping, not Informatica's output. If the
  interpreter misreads a PowerCenter rule, the baseline and a rebuild can agree and both be
  wrong. On a real migration the baseline should be extracts from the legacy targets;
  `reconcile` accepts any directory of JSON Lines files, so that swap needs no code change.
- The exports are hand-written. Real exports carry object kinds and attributes that this
  parser has never seen, and session level overrides are not read.
- Three of the six executable mappings are rebuilt. `m_DIM_DEALER` is not executable at all;
  it is in the sample to show what `assess` flags.
- Everything is a full reload. There is no incremental load, no slowly changing dimension
  and no Update Strategy support.
- The data is tiny: 24 claims, 10 customers, 8 products. Nothing here says anything about
  performance, and `reconcile` holds both tables in memory.
- Comparison is exact. Floating point columns are not supported, and there is no tolerance
  setting.
- `ROUND(AVG(...), 2)` goes through an intermediate decimal in Spark and SQL Server. On the
  sample data it matches the exact average; on very large groups it may not, and `reconcile`
  is how you would find out.

## Design decisions

- **No runtime dependencies.** The XML parser, the expression language, the CLI and the
  reports use the standard library only. PySpark and pymssql are optional dependency groups
  that only the rebuild runners import.
- **Refuse instead of guess.** An unsupported function, a lookup with two matches or a value
  that does not fit its target column stops the run with the mapping and port named. A
  baseline that is quietly wrong would be worse than no baseline.
- **Exact arithmetic.** Numbers are `int` and `Decimal` end to end and never pass through a
  float, so a one cent rounding difference is a real difference.
- **The comparison does not know where rows came from.** It takes two lists of rows and a
  table definition, which is why it can be unit tested without Spark or SQL Server.
- **Rebuilds chain.** A rebuilt fact reads the rebuilt dimension, as it will in production,
  not the baseline's copy of it.
- **One report model, two renderings.** The Markdown and HTML reports are written from the
  same list of blocks, so they cannot drift apart.
- **Typed, immutable model.** The parser builds frozen dataclasses once, and every other
  module reads them.

## License

MIT. See [LICENSE](LICENSE).
