"""From a run context to a record: hashes, gaps, checks, seal."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any

from helios.checks import CheckRegistry
from helios.config import HeliosSettings
from helios.core.audit_record import AuditRecord, ContainerRecord
from helios.core.persist import hash_files
from helios.core.run_context import RunContext


def note_gaps(context: RunContext) -> None:
    """Write down what a reader would look for and not find."""
    if not context.inputs and not context.reported_inputs:
        context.add_gap("inputs", "No input file was found for this run.")
    workflow = context.workflow
    if workflow is None or not (workflow.files or (workflow.commit and workflow.source)):
        context.add_gap(
            "workflow", "Neither the workflow's files nor its repository and commit are known."
        )
    if context.engine is None or not context.engine.version:
        context.add_gap("engine", "The version of the workflow engine is not known.")
    if not (context.artifacts or context.reported_outputs or context.fetched_outputs):
        context.add_gap("outputs", "No result file was found for this run.")
    if not context.container_refs and not context.software_named:
        context.add_gap(
            "software", "No container is named, so the versions of the tools are not known."
        )
    if context.run_state == "unknown":
        context.add_gap("state", "Whether the run finished is not known.")
    for file in (*context.reported_inputs, *context.reported_outputs):
        if not file.checksums:
            context.add_gap(
                "checksum",
                f"{file.reported_by} has no checksum for {file.name or file.id}"
                " and possibly for further files.",
            )


def build_record(
    context: RunContext,
    settings: HeliosSettings,
    *,
    enabled: Sequence[str],
    containers: list[ContainerRecord],
    start_time: datetime,
    end_time: datetime | None,
    extra_parameters: dict[str, Any] | None = None,
) -> AuditRecord:
    """Hash the files of the run, note what is missing, run the checks. Not sealed yet."""
    note_gaps(context)
    checks = CheckRegistry().run_all(context, enabled=list(enabled), settings=settings)
    version = context.metadata.get("pipeline_version")
    if version in (None, "", "unknown") and context.workflow is not None:
        version = context.workflow.version
    return AuditRecord(
        pipeline_name=context.pipeline_name,
        pipeline_version=version,
        executor=context.executor,
        start_time=start_time,
        end_time=end_time,
        input_files=hash_files(context.inputs),
        output_files=[*hash_files(context.artifacts), *context.fetched_outputs],
        containers=containers,
        parameters={**context.parameters, **(extra_parameters or {})},
        checks=checks,
        work_dir=str(context.work_dir),
        output_dir=str(context.output_dir),
        run_state=context.run_state,
        exit_code=context.exit_code,
        workflow=context.workflow,
        engine=context.engine,
        platform=context.platform,
        configuration_files=hash_files(context.configuration),
        reported_inputs=context.reported_inputs,
        reported_outputs=context.reported_outputs,
        gaps=context.gaps,
    )
