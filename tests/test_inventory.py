from dataclasses import replace

from etlmig.inventory import SUPPORTED_FUNCTIONS, build_inventory
from etlmig.inventory_report import render_inventory
from etlmig.model import Repository


def test_clean_mappings_need_no_manual_attention(repo: Repository) -> None:
    inventory = build_inventory(repo)
    flagged = {mapping.name for mapping in inventory.mappings if mapping.manual_items}
    assert flagged == {"m_DIM_DEALER"}


def test_unsupported_constructs_are_flagged_where_they_occur(repo: Repository) -> None:
    items = build_inventory(repo).mapping("m_DIM_DEALER").manual_items
    assert [(item.location, item.category) for item in items] == [
        ("m_DIM_DEALER / SQ_DEALERS", "SQL override"),
        ("m_DIM_DEALER / EXP_DEALER_CLEANUP.o_PHONE", "Unsupported function"),
        ("m_DIM_DEALER / EXP_DEALER_CLEANUP.o_LOAD_DATE", "Run-time variable"),
        ("m_DIM_DEALER / UPD_DEALER", "Unsupported transformation"),
    ]
    assert items[1].detail == "function REG_REPLACE is not supported"
    assert items[0].detail.startswith("Sql Query: SELECT D.DEALER_ID")


def test_workflow_tasks_other_than_sessions_are_flagged(repo: Repository) -> None:
    inventory = build_inventory(repo)
    assert [(item.location, item.category) for item in inventory.workflow_items] == [
        ("wf_LOAD_WARRANTY_CLAIMS / cmd_ARCHIVE_INVOICE_FILE", "Workflow task")
    ]
    assert len(inventory.manual_items) == 5


def test_expressions_cover_ports_conditions_and_router_groups(repo: Repository) -> None:
    claims = build_inventory(repo).mapping("m_STG_CLAIMS")
    labelled = {(e.transformation, e.port): e for e in claims.expressions}
    assert set(labelled) == {
        ("JNR_CLAIM_INVOICE", "Join Condition"),
        ("EXP_CLAIM_RULES", "o_STATUS_CODE"),
        ("EXP_CLAIM_RULES", "o_REPAIR_COST"),
        ("EXP_CLAIM_RULES", "o_REJECT_REASON"),
        ("RTR_CLAIM_QUALITY", "group VALID"),
    }
    assert labelled[("EXP_CLAIM_RULES", "o_STATUS_CODE")].functions == ("UPPER", "LTRIM", "RTRIM")


def test_complexity_adds_weights_expressions_and_manual_items(repo: Repository) -> None:
    inventory = build_inventory(repo)
    scores = {m.name: (m.complexity, m.band) for m in inventory.mappings}
    # Source Qualifier 1 + Expression 1 + Filter 1, plus 4 derived ports and the condition.
    assert scores["m_STG_CUSTOMERS"] == (8, "Low")
    # 2 Source Qualifiers + Joiner 4 + Expression 1 + Router 3, plus 5 expressions.
    assert scores["m_STG_CLAIMS"] == (15, "Medium")
    # 1 + 1 + unsupported 5, plus 3 expressions, plus 4 manual items at 5 each.
    assert scores["m_DIM_DEALER"] == (30, "High")


def test_function_uses_are_counted_across_the_repository(repo: Repository) -> None:
    uses = build_inventory(repo).function_uses
    assert uses["REG_REPLACE"] == 1
    assert uses["IIF"] >= 5
    assert {name for name in uses if name not in SUPPORTED_FUNCTIONS} == {"REG_REPLACE"}


def test_unparsed_expression_is_flagged_instead_of_failing(repo: Repository) -> None:
    mapping = repo.mappings["m_DIM_PRODUCT"]
    broken = replace(
        mapping,
        transformations=tuple(
            replace(t, attributes={"Filter Condition": ":LKP.LKP_X(PRODUCT_ID) > 0"})
            if t.name == "EXP_PRODUCT_ATTRS"
            else t
            for t in mapping.transformations
        ),
    )
    inventory = build_inventory(replace(repo, mappings={broken.name: broken}))
    assert [(i.location, i.category) for i in inventory.mappings[0].manual_items] == [
        ("m_DIM_PRODUCT / EXP_PRODUCT_ATTRS.Filter Condition", "Unparsed expression")
    ]


def test_report_lists_every_section_and_escapes_pipes(repo: Repository) -> None:
    report = render_inventory(build_inventory(repo), repo)
    for heading in ("## Mappings", "## Manual attention", "## Sources", "## Targets"):
        assert heading in report
    assert "| m_FACT_CLAIM | STG_CLAIMS | DIM_CUSTOMER, DIM_PRODUCT | FACT_CLAIM | 4 |" in report
    assert "| DIM_PRODUCT | Microsoft SQL Server | 7 | m_DIM_PRODUCT | " in report
    assert "`LTRIM(RTRIM(FIRST_NAME \\|\\| ' ' \\|\\| LAST_NAME))`" in report
    assert "| REG_REPLACE | 1 | no |" in report
