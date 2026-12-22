from pathlib import Path

import pytest

from etlmig.model import Repository
from etlmig.parser import ParseError, load_repository
from tests.conftest import EXPORTS

MINIMAL = """<?xml version="1.0" encoding="UTF-8"?>
<POWERMART><REPOSITORY NAME="R"><FOLDER NAME="F">
<TARGET NAME ="T" DATABASETYPE ="Microsoft SQL Server">
    <TARGETFIELD DATATYPE ="{datatype}" KEYTYPE ="PRIMARY KEY" NAME ="ID" NULLABLE ="NOTNULL"
        PRECISION ="10" SCALE ="0"/>
</TARGET>
{body}
</FOLDER></REPOSITORY></POWERMART>
"""


def write_export(folder: Path, name: str, body: str = "", datatype: str = "int") -> Path:
    file = folder / name
    file.write_text(MINIMAL.format(body=body, datatype=datatype), encoding="utf-8")
    return file


def test_sample_repository_holds_every_object(repo: Repository) -> None:
    assert sorted(repo.mappings) == [
        "m_AGG_CLAIM_MONTHLY",
        "m_DIM_CUSTOMER",
        "m_DIM_DEALER",
        "m_DIM_PRODUCT",
        "m_FACT_CLAIM",
        "m_STG_CLAIMS",
        "m_STG_CUSTOMERS",
    ]
    assert sorted(repo.workflows) == ["wf_LOAD_WARRANTY_CLAIMS", "wf_LOAD_WARRANTY_DIMENSIONS"]
    assert len(repo.sources) == 9
    assert len(repo.targets) == 8


def test_fields_carry_type_key_and_nullability(repo: Repository) -> None:
    fact = repo.targets["FACT_CLAIM"]
    assert fact.key_columns == ("CLAIM_ID",)
    payable = next(f for f in fact.fields if f.name == "PAYABLE_AMOUNT")
    assert (payable.kind, payable.precision, payable.scale, payable.nullable) == (
        "decimal",
        10,
        2,
        False,
    )
    assert repo.targets["AGG_CLAIM_MONTHLY"].key_columns == ("CLAIM_MONTH", "CATEGORY")
    oracle_id = repo.sources["CLAIMS"].fields[0]
    assert (oracle_id.datatype, oracle_id.kind) == ("number(p,s)", "integer")


def test_mapping_exposes_sources_targets_and_lookups(repo: Repository) -> None:
    fact = repo.mappings["m_FACT_CLAIM"]
    assert fact.source_tables == ("STG_CLAIMS",)
    assert fact.target_tables == ("FACT_CLAIM",)
    assert fact.lookup_tables == ("DIM_CUSTOMER", "DIM_PRODUCT")
    assert repo.mappings["m_STG_CLAIMS"].target_tables == ("STG_CLAIMS", "STG_CLAIMS_REJECT")


def test_ports_keep_roles_expressions_and_router_groups(repo: Repository) -> None:
    measures = repo.mappings["m_FACT_CLAIM"].transformation("EXP_CLAIM_MEASURES")
    variable = next(p for p in measures.ports if p.name == "v_IN_WARRANTY")
    assert variable.roles == {"LOCAL VARIABLE"}
    assert variable.derived_expression == (
        "IIF(CLAIM_DATE <= ADD_TO_DATE(PURCHASE_DATE, 'MM', WARRANTY_MONTHS), 'Y', 'N')"
    )

    router = repo.mappings["m_STG_CLAIMS"].transformation("RTR_CLAIM_QUALITY")
    assert [(g.name, g.type) for g in router.groups] == [
        ("INPUT", "INPUT"),
        ("VALID", "OUTPUT"),
        ("DEFAULT1", "OUTPUT/DEFAULT"),
    ]
    rejected = next(p for p in router.ports if p.name == "REJECT_REASON2")
    assert (rejected.group, rejected.ref_field) == ("DEFAULT1", "REJECT_REASON")

    joiner = repo.mappings["m_STG_CLAIMS"].transformation("JNR_CLAIM_INVOICE")
    assert [p.name for p in joiner.ports if p.is_master] == [
        "INV_CLAIM_ID",
        "LABOUR_COST",
        "PARTS_COST",
    ]


def test_workflow_tasks_resolve_sessions_to_mappings(repo: Repository) -> None:
    workflow = repo.workflows["wf_LOAD_WARRANTY_CLAIMS"]
    assert [(t.name, t.type, t.mapping_name) for t in workflow.tasks] == [
        ("Start", "Start", None),
        ("s_m_STG_CLAIMS", "Session", "m_STG_CLAIMS"),
        ("cmd_ARCHIVE_INVOICE_FILE", "Command", None),
        ("s_m_FACT_CLAIM", "Session", "m_FACT_CLAIM"),
        ("s_m_AGG_CLAIM_MONTHLY", "Session", "m_AGG_CLAIM_MONTHLY"),
    ]
    assert ("s_m_STG_CLAIMS", "cmd_ARCHIVE_INVOICE_FILE") in [
        (link.from_task, link.to_task) for link in workflow.links
    ]


def test_single_file_can_be_loaded_on_its_own() -> None:
    repo = load_repository(EXPORTS / "wf_LOAD_WARRANTY_DIMENSIONS.xml")
    assert len(repo.mappings) == 4


def test_identical_object_in_two_exports_is_accepted(tmp_path: Path) -> None:
    write_export(tmp_path, "a.xml")
    write_export(tmp_path, "b.xml")
    assert list(load_repository(tmp_path).targets) == ["T"]


def test_conflicting_definitions_are_rejected(tmp_path: Path) -> None:
    write_export(tmp_path, "a.xml")
    write_export(tmp_path, "b.xml", datatype="varchar")
    with pytest.raises(ParseError, match="table T differs from an earlier export"):
        load_repository(tmp_path)


def test_instance_of_an_undefined_transformation_is_rejected(tmp_path: Path) -> None:
    body = """<MAPPING NAME ="m_X">
        <INSTANCE NAME ="EXP_SHARED" TRANSFORMATION_NAME ="EXP_SHARED"
            TRANSFORMATION_TYPE ="Expression" TYPE ="TRANSFORMATION"/>
    </MAPPING>"""
    file = write_export(tmp_path, "a.xml", body)
    with pytest.raises(ParseError, match="reusable objects are not resolved"):
        load_repository(file)


def test_mapping_without_its_source_definition_is_rejected(tmp_path: Path) -> None:
    body = """<MAPPING NAME ="m_X">
        <INSTANCE NAME ="S" TRANSFORMATION_NAME ="S" TRANSFORMATION_TYPE ="Source Definition"
            TYPE ="SOURCE"/>
    </MAPPING>"""
    file = write_export(tmp_path, "a.xml", body)
    with pytest.raises(ParseError, match="source definition S is missing"):
        load_repository(file)


def test_file_that_is_not_an_export_is_rejected(tmp_path: Path) -> None:
    file = tmp_path / "other.xml"
    file.write_text("<project/>", encoding="utf-8")
    with pytest.raises(ParseError, match="expected POWERMART"):
        load_repository(file)


def test_empty_directory_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(ParseError, match=r"no \.xml export files"):
        load_repository(tmp_path)
