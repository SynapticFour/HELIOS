"""Run context container used by checks and integrations."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from helios.core.audit_record import (
    Executor,
    FileHash,
    Gap,
    ReportedFile,
    RunState,
    SoftwareInfo,
    WorkflowInfo,
)


@dataclass(slots=True)
class RunContext:
    """Execution context captured for a pipeline run."""

    pipeline_name: str
    executor: Executor
    work_dir: Path
    output_dir: Path
    parameters: dict[str, Any] = field(default_factory=dict)  # Any for arbitrary CLI/config values.
    artifacts: list[Path] = field(default_factory=list)
    metadata: dict[str, str] = field(default_factory=dict)
    # Pipeline source directory (nextflow.config / Snakefile), not task scratch.
    project_dir: Path | None = None
    # Container references already parsed from trace/metadata (may be empty).
    container_refs: list[str] = field(default_factory=list)
    # Files the run read and did not produce itself.
    inputs: list[Path] = field(default_factory=list)
    # Logs, traces and settings of the engine.
    configuration: list[Path] = field(default_factory=list)
    workflow: WorkflowInfo | None = None
    engine: SoftwareInfo | None = None
    platform: SoftwareInfo | None = None
    reported_inputs: list[ReportedFile] = field(default_factory=list)
    reported_outputs: list[ReportedFile] = field(default_factory=list)
    # Results that HELIOS fetched and hashed, of which no file stays on this machine.
    fetched_outputs: list[FileHash] = field(default_factory=list)
    run_state: RunState = "unknown"
    exit_code: int | None = None
    # Software that is named in another way than by a container, e.g. conda environments.
    software_named: bool = False
    # What the integration could not find out, and why.
    gaps: list[Gap] = field(default_factory=list)

    def __post_init__(self) -> None:
        if self.project_dir is None:
            object.__setattr__(self, "project_dir", self.work_dir)

    def add_gap(self, what: str, detail: str) -> None:
        """Note something the record will not say. One entry for each subject."""
        if all(gap.what != what for gap in self.gaps):
            self.gaps.append(Gap(what=what, detail=detail))
