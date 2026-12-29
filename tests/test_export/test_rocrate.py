"""Tests for RO-Crate export structure."""

from __future__ import annotations

import json
from pathlib import Path

from helios.core.audit_record import (
    AuditRecord,
    CheckResult,
    ContainerRecord,
    FileHash,
    Gap,
    ReportedFile,
    SoftwareInfo,
    WorkflowInfo,
)
from helios.core.persist import hash_files
from helios.export.rocrate import export_rocrate


def test_rocrate_contains_required_entities(tmp_path: Path) -> None:
    record = AuditRecord(
        pipeline_name="demo",
        pipeline_version="1.0.0",
        executor="nextflow",
        input_files=[FileHash(path="input.vcf", sha256="a" * 64, size_bytes=10)],
        output_files=[FileHash(path="out.vcf", sha256="b" * 64, size_bytes=20)],
        containers=[
            ContainerRecord(name="biocontainer", tag="1.0", digest="sha256:abc", pinned=True)
        ],
        checks=[CheckResult(check_id="CHK-1", status="pass", message="ok", evidence={})],
    )
    metadata_path = export_rocrate(record, tmp_path / "crate")
    assert metadata_path.exists()

    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    assert metadata["@context"][0] == "https://w3id.org/ro/crate/1.1/context"
    graph = metadata["@graph"]
    ids = {entity["@id"] for entity in graph}
    assert "./" in ids
    assert "ro-crate-metadata.json" in ids
    assert "helios-audit.json" in ids
    assert any(entity.get("@type") == "CreateAction" for entity in graph)
    assert any(entity.get("@type") == "SoftwareApplication" for entity in graph)
    assert (tmp_path / "crate" / "helios-audit.json").exists()


def _references(value: object) -> list[str]:
    if isinstance(value, dict):
        if set(value) == {"@id"}:
            return [value["@id"]]
        return [ref for item in value.values() for ref in _references(item)]
    if isinstance(value, list):
        return [ref for item in value for ref in _references(item)]
    return []


def test_rocrate_describes_the_run(tmp_path: Path) -> None:
    source = tmp_path / "look.wdl"
    source.write_text("version 1.0", encoding="utf-8")
    config = tmp_path / "nextflow.config"
    config.write_text("secret = 1", encoding="utf-8")
    data = FileHash(path="/data/in.txt", sha256="a" * 64, size_bytes=1)
    record = AuditRecord(
        pipeline_name="look_at",
        executor="miniwdl",
        run_state="failed",
        exit_code=7,
        # The same file twice: as input and among the settings.
        input_files=[data],
        configuration_files=[data],
        parameters={"n": 3},
        workflow=WorkflowInfo(
            main_file=str(source), files=hash_files([source, config]), commit="c" * 40
        ),
        engine=SoftwareInfo(name="miniwdl", version="1.16.0"),
        platform=SoftwareInfo(name="Ferrum", version="0.5.19"),
        reported_inputs=[
            ReportedFile(id="drs://h/1", checksums={"sha-256": "b" * 64}, reported_by="Ferrum")
        ],
        gaps=[Gap(what="software", detail="x")],
    )
    crate = tmp_path / "crate"
    graph = json.loads(export_rocrate(record, crate).read_text(encoding="utf-8"))["@graph"]
    ids = [entity["@id"] for entity in graph]
    assert len(ids) == len(set(ids))
    assert all("://" in ref or ref in ids for entity in graph for ref in _references(entity))
    by_id = {entity["@id"]: entity for entity in graph}
    assert by_id["./"]["mainEntity"] == {"@id": "workflow/look.wdl"}
    assert (crate / "workflow" / "look.wdl").read_text(encoding="utf-8") == "version 1.0"
    # Settings may hold secrets. They are named with their hash and not copied.
    assert not list(crate.rglob("nextflow.config"))
    action = next(entity for entity in graph if entity["@type"] == "CreateAction")
    assert action["actionStatus"]["@id"].endswith("FailedActionStatus")
    assert action["instrument"] == {"@id": "workflow/look.wdl"}
    assert {"@id": "drs://h/1"} in action["object"]
