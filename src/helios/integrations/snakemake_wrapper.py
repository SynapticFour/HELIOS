"""Snakemake wrapper utility that executes Snakemake and triggers HELIOS audit."""

from __future__ import annotations

import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

from helios.config import HeliosSettings, load_config
from helios.core.audit_record import AuditRecord
from helios.integrations.local_run import record_run


def wrap_snakemake(
    command: list[str],
    work_dir: Path,
    output_dir: Path,
    settings: HeliosSettings | None = None,
) -> tuple[int, AuditRecord]:
    """Run Snakemake and store a record. Returns Snakemake's own exit code and the record."""
    settings = settings or load_config()
    started = datetime.now(UTC)
    try:
        code = subprocess.run(
            command, cwd=work_dir, timeout=settings.command_timeout_seconds, check=False
        ).returncode
    except subprocess.TimeoutExpired:
        code = 124
    record = record_run(
        "snakemake",
        work_dir,
        output_dir,
        settings,
        start_time=started,
        command=command,
        exit_code=code,
    )
    return code, record


def run_wrapped_snakemake(command: list[str], work_dir: Path, output_dir: Path) -> int:
    """Snakemake's exit code, or 1 if it succeeded and a check failed."""
    code, record = wrap_snakemake(command, work_dir, output_dir)
    if code:
        return code
    return 1 if any(check.status == "fail" for check in record.checks) else 0


def main() -> None:
    """CLI entrypoint for snakemake wrapper module."""
    args = sys.argv[1:]
    if not args:
        raise SystemExit("Usage: python -m helios.integrations.snakemake_wrapper -- snakemake ...")
    if args[0] == "--":
        args = args[1:]
    code = run_wrapped_snakemake(args, Path("."), Path("./results"))
    raise SystemExit(code)


if __name__ == "__main__":
    main()
