from datetime import datetime
from decimal import Decimal
from pathlib import Path

import pytest

from etlmig.baseline import run_baseline
from etlmig.interpreter import InterpreterError, TableStore, run_mapping
from etlmig.model import Repository, RouterGroup
from etlmig.tabular import Row, read_rows
from tests.builders import connect, field, mapping, port, repository, store, table, transformation
from tests.conftest import SEED_DATA


@pytest.fixture(scope="module")
def baseline(repo: Repository, tmp_path_factory: pytest.TempPathFactory) -> dict[str, list[Row]]:
    out = tmp_path_factory.mktemp("baseline")
    run_baseline(repo, SEED_DATA, out)
    return {file.stem: read_rows(file, repo.targets[file.stem]) for file in out.glob("*.jsonl")}


def by_key(rows: list[Row], key: str) -> dict[object, Row]:
    return {row[key]: row for row in rows}


def test_baseline_runs_in_plan_order_and_skips_what_it_cannot_interpret(
    repo: Repository, tmp_path: Path
) -> None:
    results = run_baseline(repo, SEED_DATA, tmp_path)
    assert [(r.wave, r.mapping, r.rows) for r in results if not r.skipped] == [
        (1, "m_DIM_PRODUCT", {"DIM_PRODUCT": 8}),
        (1, "m_STG_CLAIMS", {"STG_CLAIMS": 20, "STG_CLAIMS_REJECT": 4}),
        (1, "m_STG_CUSTOMERS", {"STG_CUSTOMERS": 9}),
        (2, "m_DIM_CUSTOMER", {"DIM_CUSTOMER": 9}),
        (3, "m_FACT_CLAIM", {"FACT_CLAIM": 20}),
        (4, "m_AGG_CLAIM_MONTHLY", {"AGG_CLAIM_MONTHLY": 10}),
    ]
    assert [(r.mapping, r.skipped) for r in results if r.skipped] == [
        ("m_DIM_DEALER", "4 manual attention item(s)")
    ]
    assert not (tmp_path / "DIM_DEALER.jsonl").exists()


def test_staging_cleans_text_and_drops_inactive_customers(baseline: dict[str, list[Row]]) -> None:
    customers = by_key(baseline["STG_CUSTOMERS"], "CUSTOMER_ID")
    assert 107 not in customers
    assert customers[101] == {
        "CUSTOMER_ID": 101,
        "FIRST_NAME": "Ava",
        "LAST_NAME": "Thompson",
        "EMAIL": "ava.thompson@example.com",
        "REGION_CODE": "ON",
        "CREATED_DATE": datetime(2019, 3, 14),
    }
    assert customers[102]["LAST_NAME"] == "O'Connor"


def test_joiner_keeps_claims_without_an_invoice_and_router_splits_rejects(
    baseline: dict[str, list[Row]],
) -> None:
    claims = by_key(baseline["STG_CLAIMS"], "CLAIM_ID")
    assert claims[5001]["REPAIR_COST"] == Decimal("325.25")
    assert claims[5002]["REPAIR_COST"] == Decimal("60.00")  # parts cost is NULL
    assert claims[5006]["REPAIR_COST"] == Decimal("0.00")  # no invoice at all
    assert claims[5018]["STATUS_CODE"] == "AP"
    assert 5999 not in claims  # an invoice without a claim is not a claim
    assert by_key(baseline["STG_CLAIMS_REJECT"], "CLAIM_ID") == {
        5013: {"CLAIM_ID": 5013, "REJECT_REASON": "MISSING CUSTOMER"},
        5014: {"CLAIM_ID": 5014, "REJECT_REASON": "NON POSITIVE AMOUNT"},
        5015: {"CLAIM_ID": 5015, "REJECT_REASON": "CLAIM BEFORE PURCHASE"},
        5024: {"CLAIM_ID": 5024, "REJECT_REASON": "NON POSITIVE AMOUNT"},
    }


def test_dimension_keys_follow_the_sorted_natural_key(baseline: dict[str, list[Row]]) -> None:
    customers = baseline["DIM_CUSTOMER"]
    assert [(c["CUSTOMER_KEY"], c["CUSTOMER_ID"]) for c in customers] == [
        (1, 101),
        (2, 102),
        (3, 103),
        (4, 104),
        (5, 105),
        (6, 106),
        (7, 108),
        (8, 109),
        (9, 110),
    ]
    by_id = by_key(customers, "CUSTOMER_ID")
    assert by_id[103]["FULL_NAME"] == "Noah"  # NULL last name
    assert by_id[104]["EMAIL_DOMAIN"] is None  # NULL email
    assert by_id[109]["EMAIL_DOMAIN"] == "priya.nair.example.com"  # no @ in the address
    assert (by_id[101]["REGION_NAME"], by_id[105]["REGION_NAME"]) == ("Ontario", "Unknown")
    assert (by_id[106]["REGION_CODE"], by_id[106]["REGION_NAME"]) == (None, "Unknown")

    products = by_key(baseline["DIM_PRODUCT"], "PRODUCT_ID")
    assert [products[i]["PRICE_BAND"] for i in (2004, 2007, 2008)] == [
        "PREMIUM",
        "STANDARD",
        "VALUE",
    ]
    assert products[2001]["CATEGORY"] == "APPLIANCES"


def test_fact_resolves_dimension_keys_and_warranty_measures(
    baseline: dict[str, list[Row]],
) -> None:
    facts = by_key(baseline["FACT_CLAIM"], "CLAIM_ID")
    assert facts[5001] == {
        "CLAIM_ID": 5001,
        "CUSTOMER_KEY": 1,
        "PRODUCT_KEY": 1,
        "CLAIM_DATE_KEY": 20240115,
        "CLAIM_STATUS": "Approved",
        "DAYS_TO_CLAIM": 339,
        "IN_WARRANTY_FLAG": "Y",
        "CLAIM_AMOUNT": Decimal("412.50"),
        "REPAIR_COST": Decimal("325.25"),
        "PAYABLE_AMOUNT": Decimal("350.63"),  # 350.625 rounds half up
    }
    assert facts[5003]["PAYABLE_AMOUNT"] == Decimal("8.59")  # 8.585 rounds half up
    # Six months after 31 August is 29 February: the last day still in warranty.
    assert (facts[5005]["IN_WARRANTY_FLAG"], facts[5006]["IN_WARRANTY_FLAG"]) == ("Y", "N")
    assert facts[5007]["PAYABLE_AMOUNT"] == Decimal("0.00")  # in warranty but rejected
    assert facts[5011]["CUSTOMER_KEY"] == -1  # inactive customer never reached the dimension
    assert (facts[5012]["PRODUCT_KEY"], facts[5012]["IN_WARRANTY_FLAG"]) == (-1, "N")
    assert (facts[5016]["DAYS_TO_CLAIM"], facts[5016]["IN_WARRANTY_FLAG"]) == (None, "N")
    assert (facts[5017]["CLAIM_STATUS"], facts[5018]["CLAIM_STATUS"]) == ("Open", "Approved")


def test_aggregate_groups_by_month_and_category(baseline: dict[str, list[Row]]) -> None:
    groups = {(r["CLAIM_MONTH"], r["CATEGORY"]): r for r in baseline["AGG_CLAIM_MONTHLY"]}
    assert len(groups) == 10
    assert groups[(202402, "APPLIANCES")] == {
        "CLAIM_MONTH": 202402,
        "CATEGORY": "APPLIANCES",
        "CLAIM_COUNT": 3,
        "IN_WARRANTY_COUNT": 2,
        "TOTAL_CLAIM_AMOUNT": Decimal("784.05"),
        "TOTAL_PAYABLE_AMOUNT": Decimal("330.48"),
        "AVG_REPAIR_COST": Decimal("117.11"),
        "MAX_CLAIM_AMOUNT": Decimal("388.80"),
        "FIRST_CLAIM_DATE_KEY": 20240207,
    }
    assert groups[(202403, "ELECTRONICS")]["AVG_REPAIR_COST"] == Decimal("14.01")  # 14.005
    assert groups[(202403, "UNKNOWN")]["CLAIM_COUNT"] == 1  # the claim with an unknown product


def test_mapping_outside_the_supported_subset_is_refused(repo: Repository) -> None:
    with pytest.raises(InterpreterError, match="m_DIM_DEALER is outside the supported subset"):
        run_mapping(repo, repo.mappings["m_DIM_DEALER"], TableStore(repo, SEED_DATA))


JOIN_TABLES = [
    table("M", "source", field("K"), field("MV", "varchar")),
    table("D", "source", field("K"), field("DV", "varchar")),
    table("T", "target", field("DV", "varchar"), field("MV", "varchar")),
]


@pytest.mark.parametrize(
    ("join_type", "expected"),
    [
        ("Normal Join", [("d2", "m2")]),
        ("Master Outer Join", [("d2", "m2"), ("d3", None), ("d-null", None)]),
        ("Detail Outer Join", [("d2", "m2"), (None, "m1"), (None, "m-null")]),
        (
            "Full Outer Join",
            [("d2", "m2"), ("d3", None), ("d-null", None), (None, "m1"), (None, "m-null")],
        ),
    ],
)
def test_joiner_join_types_and_null_keys(
    join_type: str, expected: list[tuple[str | None, str | None]]
) -> None:
    joiner = transformation(
        "JNR",
        "Joiner",
        [
            port("K"),
            port("DV"),
            port("M_K", "INPUT/OUTPUT/MASTER"),
            port("MV", "INPUT/OUTPUT/MASTER"),
        ],
        Join_Condition="M_K = K",
        Join_Type=join_type,
    )
    joined = mapping(
        "m_join",
        ["M", "D"],
        ["T"],
        [
            transformation("SQ_M", "Source Qualifier", [port("K"), port("MV")]),
            transformation("SQ_D", "Source Qualifier", [port("K"), port("DV")]),
            joiner,
        ],
        [
            *connect("M", "SQ_M", ["K", "MV"]),
            *connect("D", "SQ_D", ["K", "DV"]),
            *connect("SQ_M", "JNR", {"K": "M_K", "MV": "MV"}),
            *connect("SQ_D", "JNR", ["K", "DV"]),
            *connect("JNR", "T", ["DV", "MV"]),
        ],
    )
    repo = repository(JOIN_TABLES, joined)
    tables = store(
        repo,
        M=[{"K": 1, "MV": "m1"}, {"K": 2, "MV": "m2"}, {"K": None, "MV": "m-null"}],
        D=[{"K": 2, "DV": "d2"}, {"K": 3, "DV": "d3"}, {"K": None, "DV": "d-null"}],
    )
    rows = run_mapping(repo, joined, tables)["T"]
    assert [(row["DV"], row["MV"]) for row in rows] == expected


def routed(rows: list[Row]) -> dict[str, list[object]]:
    router = transformation(
        "RTR",
        "Router",
        [
            port("ID", "INPUT", group="INPUT"),
            port("N", "INPUT", group="INPUT"),
            port("ID1", "OUTPUT", group="POSITIVE", ref_field="ID"),
            port("ID2", "OUTPUT", group="LARGE", ref_field="ID"),
            port("ID3", "OUTPUT", group="DEFAULT1", ref_field="ID"),
        ],
        groups=[
            RouterGroup("INPUT", "INPUT", None),
            RouterGroup("POSITIVE", "OUTPUT", "N > 0"),
            RouterGroup("LARGE", "OUTPUT", "N > 10"),
            RouterGroup("DEFAULT1", "OUTPUT/DEFAULT", None),
        ],
    )
    routing = mapping(
        "m_route",
        ["S"],
        ["T_POSITIVE", "T_LARGE", "T_REST"],
        [transformation("SQ", "Source Qualifier", [port("ID"), port("N")]), router],
        [
            *connect("S", "SQ", ["ID", "N"]),
            *connect("SQ", "RTR", ["ID", "N"]),
            *connect("RTR", "T_POSITIVE", {"ID1": "ID"}),
            *connect("RTR", "T_LARGE", {"ID2": "ID"}),
            *connect("RTR", "T_REST", {"ID3": "ID"}),
        ],
    )
    tables = [table("S", "source", field("ID"), field("N"))]
    tables += [table(name, "target", field("ID")) for name in routing.target_tables]
    repo = repository(tables, routing)
    loaded = run_mapping(repo, routing, store(repo, S=rows))
    return {name: [row["ID"] for row in loaded.get(name, [])] for name in routing.target_tables}


def test_router_sends_a_row_to_every_matching_group_or_to_the_default() -> None:
    rows: list[Row] = [
        {"ID": 1, "N": 20},
        {"ID": 2, "N": 5},
        {"ID": 3, "N": -1},
        {"ID": 4, "N": None},
    ]
    assert routed(rows) == {"T_POSITIVE": [1, 2], "T_LARGE": [1], "T_REST": [3, 4]}


def looked_up(source: list[Row], reference: list[Row], expression: str = "NAME") -> list[Row]:
    lookup = transformation(
        "LKP",
        "Lookup Procedure",
        [port("IN_CODE", "INPUT"), port("CODE", "LOOKUP/OUTPUT"), port("NAME", "LOOKUP/OUTPUT")],
        Lookup_table_name="REF",
        Lookup_condition="CODE = IN_CODE",
    )
    derive = transformation(
        "EXP", "Expression", [port("NAME", "INPUT"), port("o_NAME", "OUTPUT", expression)]
    )
    looking = mapping(
        "m_lookup",
        ["S"],
        ["T"],
        [transformation("SQ", "Source Qualifier", [port("ID"), port("CODE")]), lookup, derive],
        [
            *connect("S", "SQ", ["ID", "CODE"]),
            *connect("SQ", "LKP", {"CODE": "IN_CODE"}),
            *connect("LKP", "EXP", ["NAME"]),
            *connect("SQ", "T", ["ID"]),
            *connect("EXP", "T", {"o_NAME": "NAME"}),
        ],
    )
    tables = [
        table("S", "source", field("ID"), field("CODE", "varchar")),
        table("REF", "source", field("CODE", "varchar"), field("NAME", "varchar", precision=5)),
        table("T", "target", field("ID"), field("NAME", "varchar", precision=5)),
    ]
    repo = repository(tables, looking)
    return run_mapping(repo, looking, store(repo, S=source, REF=reference))["T"]


def test_lookup_returns_null_without_a_match_and_matches_null_keys() -> None:
    reference: list[Row] = [{"CODE": "A", "NAME": "alpha"}, {"CODE": None, "NAME": "none"}]
    source: list[Row] = [{"ID": 1, "CODE": "A"}, {"ID": 2, "CODE": "B"}, {"ID": 3, "CODE": None}]
    assert looked_up(source, reference) == [
        {"ID": 1, "NAME": "alpha"},
        {"ID": 2, "NAME": None},
        {"ID": 3, "NAME": "none"},
    ]


def test_lookup_with_more_than_one_match_is_an_error() -> None:
    reference: list[Row] = [{"CODE": "A", "NAME": "one"}, {"CODE": "A", "NAME": "two"}]
    with pytest.raises(InterpreterError, match=r"2 rows of REF match \('A',\)"):
        looked_up([{"ID": 1, "CODE": "A"}], reference)


def test_target_refuses_values_that_would_need_silent_truncation() -> None:
    reference: list[Row] = [{"CODE": "A", "NAME": "alpha"}]
    with pytest.raises(InterpreterError, match="m_lookup / T: column NAME: 'alpha!' does not fit"):
        looked_up([{"ID": 1, "CODE": "A"}], reference, expression="NAME || '!'")


def test_expression_errors_name_the_mapping_and_port() -> None:
    reference: list[Row] = [{"CODE": "A", "NAME": "alpha"}]
    with pytest.raises(InterpreterError, match=r"m_lookup / EXP\.o_NAME: expected a number"):
        looked_up([{"ID": 1, "CODE": "A"}], reference, expression="NAME + 1")
