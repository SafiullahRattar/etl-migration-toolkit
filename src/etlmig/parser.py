"""Parse PowerCenter XML exports (POWERMART / REPOSITORY / FOLDER) into the typed model."""

import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Literal

from etlmig.errors import ToolkitError
from etlmig.model import (
    Connector,
    Field,
    Instance,
    Link,
    Mapping,
    Port,
    Repository,
    RouterGroup,
    Table,
    Task,
    Transformation,
    Workflow,
)


class ParseError(ToolkitError):
    """An export file is not a usable PowerCenter export."""


def load_repository(path: Path) -> Repository:
    """Load one export file, or every .xml file in a directory, into a single repository."""
    if path.is_dir():
        files = sorted(p for p in path.iterdir() if p.suffix.lower() == ".xml")
    else:
        files = [path]
    if not files:
        raise ParseError(f"no .xml export files found in {path}")

    repository = Repository(sources={}, targets={}, mappings={}, workflows={})
    for file in files:
        _load_file(file, repository)
    _check_references(repository)
    return repository


def _load_file(file: Path, repository: Repository) -> None:
    try:
        root = ET.parse(file).getroot()
    except (OSError, ET.ParseError) as error:
        raise ParseError(f"{file.name}: cannot read the export: {error}") from error
    if root.tag != "POWERMART":
        raise ParseError(f"{file.name}: root element is {root.tag}, expected POWERMART")

    for folder in root.iter("FOLDER"):
        for element in folder.findall("SOURCE"):
            _merge(repository.sources, _table(element, "source", "SOURCEFIELD"), file)
        for element in folder.findall("TARGET"):
            _merge(repository.targets, _table(element, "target", "TARGETFIELD"), file)
        for element in folder.findall("MAPPING"):
            _merge(repository.mappings, _mapping(element), file)
        sessions = {_get(s, "NAME"): _get(s, "MAPPINGNAME") for s in folder.iter("SESSION")}
        for element in folder.findall("WORKFLOW"):
            _merge(repository.workflows, _workflow(element, sessions), file)


def _merge[T: (Table, Mapping, Workflow)](store: dict[str, T], item: T, file: Path) -> None:
    """Add an object, accepting a repeat across files only when it is identical."""
    existing = store.get(item.name)
    if existing is not None and existing != item:
        kind = type(item).__name__.lower()
        raise ParseError(f"{file.name}: {kind} {item.name} differs from an earlier export")
    store[item.name] = item


def _get(element: ET.Element, attribute: str) -> str:
    value = element.get(attribute)
    if value is None:
        raise ParseError(f"<{element.tag}> is missing the {attribute} attribute")
    return value


def _table(element: ET.Element, role: Literal["source", "target"], field_tag: str) -> Table:
    fields = tuple(
        Field(
            name=_get(field, "NAME"),
            datatype=_get(field, "DATATYPE"),
            precision=int(_get(field, "PRECISION")),
            scale=int(_get(field, "SCALE")),
            nullable=field.get("NULLABLE") != "NOTNULL",
            primary_key="PRIMARY" in field.get("KEYTYPE", ""),
        )
        for field in element.findall(field_tag)
    )
    return Table(_get(element, "NAME"), role, element.get("DATABASETYPE", ""), fields)


def _transformation(element: ET.Element) -> Transformation:
    ports = tuple(
        Port(
            name=_get(field, "NAME"),
            datatype=_get(field, "DATATYPE"),
            roles=frozenset(_get(field, "PORTTYPE").split("/")),
            expression=field.get("EXPRESSION"),
            group_by=field.get("EXPRESSIONTYPE") == "GROUPBY",
            group=field.get("GROUP"),
            ref_field=field.get("REF_FIELD"),
        )
        for field in element.findall("TRANSFORMFIELD")
    )
    attributes = {_get(a, "NAME"): _get(a, "VALUE") for a in element.findall("TABLEATTRIBUTE")}
    groups = tuple(
        RouterGroup(_get(group, "NAME"), _get(group, "TYPE"), group.get("EXPRESSION"))
        for group in sorted(element.findall("GROUP"), key=lambda g: int(_get(g, "ORDER")))
    )
    return Transformation(_get(element, "NAME"), _get(element, "TYPE"), ports, attributes, groups)


def _mapping(element: ET.Element) -> Mapping:
    name = _get(element, "NAME")
    transformations = tuple(_transformation(t) for t in element.findall("TRANSFORMATION"))
    instances = tuple(
        Instance(
            name=_get(instance, "NAME"),
            type=_instance_type(instance),
            transformation_name=_get(instance, "TRANSFORMATION_NAME"),
            transformation_type=_get(instance, "TRANSFORMATION_TYPE"),
        )
        for instance in element.findall("INSTANCE")
    )
    connectors = tuple(
        Connector(
            from_instance=_get(connector, "FROMINSTANCE"),
            from_field=_get(connector, "FROMFIELD"),
            to_instance=_get(connector, "TOINSTANCE"),
            to_field=_get(connector, "TOFIELD"),
        )
        for connector in element.findall("CONNECTOR")
    )

    local = {t.name for t in transformations}
    known = {i.name for i in instances}
    for instance in instances:
        if instance.type == "TRANSFORMATION" and instance.transformation_name not in local:
            raise ParseError(
                f"mapping {name}: instance {instance.name} uses {instance.transformation_name}, "
                "which is not defined in the mapping (reusable objects are not resolved)"
            )
    for connector in connectors:
        for end in (connector.from_instance, connector.to_instance):
            if end not in known:
                raise ParseError(f"mapping {name}: connector refers to unknown instance {end}")
    return Mapping(name, element.get("DESCRIPTION", ""), transformations, instances, connectors)


def _instance_type(element: ET.Element) -> Literal["SOURCE", "TARGET", "TRANSFORMATION"]:
    value = _get(element, "TYPE")
    if value == "SOURCE":
        return "SOURCE"
    if value == "TARGET":
        return "TARGET"
    if value == "TRANSFORMATION":
        return "TRANSFORMATION"
    raise ParseError(f"instance {_get(element, 'NAME')}: type {value} is not supported")


def _workflow(element: ET.Element, sessions: dict[str, str]) -> Workflow:
    name = _get(element, "NAME")
    tasks = []
    for instance in element.findall("TASKINSTANCE"):
        task_type = _get(instance, "TASKTYPE")
        mapping_name = None
        if task_type == "Session":
            session = _get(instance, "TASKNAME")
            if session not in sessions:
                raise ParseError(f"workflow {name}: session {session} is not in the export")
            mapping_name = sessions[session]
        tasks.append(Task(_get(instance, "NAME"), task_type, mapping_name))
    links = tuple(
        Link(_get(link, "FROMTASK"), _get(link, "TOTASK"), link.get("CONDITION", ""))
        for link in element.findall("WORKFLOWLINK")
    )
    return Workflow(name, tuple(tasks), links)


def _check_references(repository: Repository) -> None:
    """Every mapping must find its source and target definitions, every session its mapping."""
    for mapping in repository.mappings.values():
        for table in mapping.source_tables:
            if table not in repository.sources:
                raise ParseError(f"mapping {mapping.name}: source definition {table} is missing")
        for table in mapping.target_tables:
            if table not in repository.targets:
                raise ParseError(f"mapping {mapping.name}: target definition {table} is missing")
    for workflow in repository.workflows.values():
        for mapping_name in workflow.mapping_names:
            if mapping_name not in repository.mappings:
                raise ParseError(f"workflow {workflow.name}: mapping {mapping_name} is missing")
