"""One way from a finished engine run on this machine to a stored record."""

from __future__ import annotations

import subprocess
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from helios.checks import CheckRegistry
from helios.config import HeliosSettings
from helios.core.audit_record import AuditRecord, SoftwareInfo
from helios.core.audit_run import build_record
from helios.core.persist import persist_record
from helios.integrations.miniwdl import MiniwdlRunParser
from helios.integrations.nextflow import NextflowRunParser
from helios.integrations.snakemake import SnakemakeRunParser

ENGINES = ("nextflow", "snakemake", "miniwdl")


def record_run(
    engine: str,
    work_dir: Path,
    output_dir: Path,
    settings: HeliosSettings,
    *,
    start_time: datetime,
    command: Sequence[str] = (),
    exit_code: int | None = None,
    extra_parameters: dict[str, Any] | None = None,
    sign: bool = True,
) -> AuditRecord:
    """Read, check, seal and store one run. A failed run gets a record that says so."""
    # A wrong setting should not surface after everything was hashed.
    enabled = CheckRegistry().resolve_enabled(settings.checks.resolved())
    parser: NextflowRunParser | SnakemakeRunParser | MiniwdlRunParser
    if engine == "nextflow":
        parser = NextflowRunParser(work_dir=work_dir, output_dir=output_dir)
    elif engine == "snakemake":
        parser = SnakemakeRunParser(work_dir, output_dir, command=command)
    elif engine == "miniwdl":
        parser = MiniwdlRunParser(work_dir)
    else:
        raise ValueError(f"pipeline must be one of {', '.join(ENGINES)}")
    context = parser.build_run_context()
    if exit_code is not None:
        context.exit_code = exit_code
        context.run_state = "failed" if exit_code else "complete"
    if context.engine and not context.engine.version and command:
        context.engine = SoftwareInfo(name=engine, version=_ask_version(engine, command[0]))
    record = build_record(
        context,
        settings,
        enabled=enabled,
        containers=parser.get_containers(),
        start_time=start_time,
        end_time=datetime.now(UTC),
        extra_parameters=extra_parameters,
    )
    return persist_record(record, settings, sign=sign)


def _ask_version(engine: str, program: str) -> str | None:
    """Ask the program that was just run, and only that one."""
    if engine not in Path(program).name:
        return None
    try:
        done = subprocess.run(
            [program, "--version"], capture_output=True, text=True, timeout=60, check=False
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    words = done.stdout.split()
    return words[-1].removeprefix("v") if done.returncode == 0 and words else None
