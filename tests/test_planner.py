from collections.abc import Sequence

import pytest

from etlmig.inventory import build_inventory
from etlmig.model import Instance, Link, Mapping, Repository, Task, Transformation, Workflow
from etlmig.plan_report import render_mermaid, render_plan
from etlmig.planner import CycleError, Dependency, build_plan, layers


def mapping(
    name: str,
    sources: Sequence[str] = (),
    targets: Sequence[str] = (),
    lookups: Sequence[str] = (),
) -> Mapping:
    instances = [Instance(s, "SOURCE", s, "Source Definition") for s in sources]
    instances += [Instance(t, "TARGET", t, "Target Definition") for t in targets]
    transformations = tuple(
        Transformation(f"LKP_{t}", "Lookup Procedure", (), {"Lookup table name": t}, ())
        for t in lookups
    )
    return Mapping(name, "", transformations, tuple(instances), ())


def repository(*mappings: Mapping, workflows: Sequence[Workflow] = ()) -> Repository:
    return Repository({}, {}, {m.name: m for m in mappings}, {w.name: w for w in workflows})


def test_sample_repository_is_sequenced_into_four_waves(repo: Repository) -> None:
    plan = build_plan(repo)
    assert plan.waves == (
        ("m_DIM_DEALER", "m_DIM_PRODUCT", "m_STG_CLAIMS", "m_STG_CUSTOMERS"),
        ("m_DIM_CUSTOMER",),
        ("m_FACT_CLAIM",),
        ("m_AGG_CLAIM_MONTHLY",),
    )
    assert plan.upstream_of("m_FACT_CLAIM") == ("m_DIM_CUSTOMER", "m_DIM_PRODUCT", "m_STG_CLAIMS")
    assert plan.external_tables == (
        "CLAIMS",
        "CUSTOMERS",
        "DEALERS",
        "PRODUCTS",
        "REF_REGION",
        "REPAIR_INVOICES",
    )


def test_dependencies_record_sources_lookups_and_session_order(repo: Repository) -> None:
    dependencies = set(build_plan(repo).dependencies)
    assert Dependency("m_STG_CLAIMS", "m_FACT_CLAIM", "source", "STG_CLAIMS") in dependencies
    assert Dependency("m_DIM_CUSTOMER", "m_FACT_CLAIM", "lookup", "DIM_CUSTOMER") in dependencies
    # The link runs through a Command task between the two sessions.
    through_command = Dependency(
        "m_STG_CLAIMS", "m_FACT_CLAIM", "workflow", "wf_LOAD_WARRANTY_CLAIMS"
    )
    assert through_command in dependencies


def test_workflows_are_ordered_by_the_data_their_mappings_share(repo: Repository) -> None:
    plan = build_plan(repo)
    assert plan.workflow_order == ("wf_LOAD_WARRANTY_DIMENSIONS", "wf_LOAD_WARRANTY_CLAIMS")
    assert plan.workflow_dependencies == (
        ("wf_LOAD_WARRANTY_DIMENSIONS", "wf_LOAD_WARRANTY_CLAIMS"),
    )


def test_session_order_alone_creates_a_dependency() -> None:
    workflow = Workflow(
        "wf",
        (
            Task("Start", "Start", None),
            Task("s_a", "Session", "m_a"),
            Task("decide", "Decision", None),
            Task("s_b", "Session", "m_b"),
        ),
        (Link("Start", "s_a", ""), Link("s_a", "decide", ""), Link("decide", "s_b", "")),
    )
    plan = build_plan(repository(mapping("m_a"), mapping("m_b"), workflows=[workflow]))
    assert plan.waves == (("m_a",), ("m_b",))
    assert plan.dependencies == (Dependency("m_a", "m_b", "workflow", "wf"),)


def test_mapping_that_reads_its_own_target_does_not_depend_on_itself() -> None:
    plan = build_plan(repository(mapping("m_scd", ["SRC"], ["DIM"], lookups=["DIM"])))
    assert plan.waves == (("m_scd",),)
    assert plan.dependencies == ()


def test_cycle_between_mappings_is_reported_with_its_path() -> None:
    repo = repository(
        mapping("m_a", ["T_C"], ["T_A"]),
        mapping("m_b", ["T_A"], ["T_B"]),
        mapping("m_c", ["SRC"], ["T_C"], lookups=["T_B"]),
        mapping("m_free", ["SRC"], ["T_FREE"]),
    )
    with pytest.raises(CycleError) as error:
        build_plan(repo)
    assert error.value.cycle == ["m_b", "m_c", "m_a", "m_b"]
    assert str(error.value) == "dependency cycle: m_b -> m_c -> m_a -> m_b"


def test_layers_orders_a_diamond_and_rejects_a_self_loop() -> None:
    edges = [("a", "b"), ("a", "c"), ("b", "d"), ("c", "d")]
    assert layers("abcd", edges) == (("a",), ("b", "c"), ("d",))
    with pytest.raises(CycleError, match="a -> a"):
        layers("a", [("a", "a")])


def test_plan_report_has_waves_reasons_and_a_mermaid_graph(repo: Repository) -> None:
    plan, inventory = build_plan(repo), build_inventory(repo)
    report = render_plan(plan, repo, inventory)
    assert "7 mappings in 4 waves" in report
    assert (
        "| 2 | m_DIM_CUSTOMER | wf_LOAD_WARRANTY_DIMENSIONS | 10 (Low) | 0 | m_STG_CUSTOMERS |"
        in (report)
    )
    assert "| m_DIM_PRODUCT | m_FACT_CLAIM | DIM_PRODUCT is read as a lookup |" in report
    assert "2. wf_LOAD_WARRANTY_CLAIMS (after wf_LOAD_WARRANTY_DIMENSIONS)" in report

    graph = render_mermaid(plan, repo, inventory).splitlines()
    assert graph[0] == "flowchart LR"
    assert '        m_DIM_DEALER["m_DIM_DEALER<br/>wave 1, manual work"]' in graph
    assert "    m_STG_CLAIMS -->|STG_CLAIMS| m_FACT_CLAIM" in graph
    assert "    m_DIM_CUSTOMER -.->|DIM_CUSTOMER| m_FACT_CLAIM" in graph
    assert not any("session order" in line for line in graph)


def test_plan_json_lists_waves_in_order(repo: Repository) -> None:
    data = build_plan(repo).to_json()
    assert data["waves"] == [
        {
            "wave": 1,
            "mappings": ["m_DIM_DEALER", "m_DIM_PRODUCT", "m_STG_CLAIMS", "m_STG_CUSTOMERS"],
        },
        {"wave": 2, "mappings": ["m_DIM_CUSTOMER"]},
        {"wave": 3, "mappings": ["m_FACT_CLAIM"]},
        {"wave": 4, "mappings": ["m_AGG_CLAIM_MONTHLY"]},
    ]
    assert data["workflow_order"] == ["wf_LOAD_WARRANTY_DIMENSIONS", "wf_LOAD_WARRANTY_CLAIMS"]
