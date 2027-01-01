"""Typer-based command line interface for HELIOS."""

from __future__ import annotations

import contextlib
import logging
import os
import queue
import subprocess
import threading
import time
import webbrowser
from collections import deque
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

import typer
import uvicorn
from rich.console import Console
from rich.live import Live
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from helios import __version__
from helios.checks import CheckRegistry, get_check_registry, overall_status
from helios.config import HeliosSettings, load_config
from helios.core.audit_record import (
    UNSEALED_IN_SCHEMA_1,
    AuditRecord,
    FileHash,
    read_report,
    report_seal_holds,
)
from helios.core.audit_run import build_record
from helios.core.hasher import sha256_file
from helios.core.persist import SigningRequiredError, hash_files, persist_record
from helios.core.run_context import RunContext
from helios.core.signature import default_key_dir
from helios.core.signer import generate_keypair, public_key_fingerprint
from helios.core.storage import AuditStorage
from helios.dashboard.app import create_app
from helios.export.json_export import export_json
from helios.export.pdf_export import export_pdf
from helios.export.rocrate import export_rocrate
from helios.integrations.ferrum import (
    FerrumClient,
    FerrumError,
    FerrumRunReader,
    parse_time,
)
from helios.integrations.ferrum_watch import FerrumWatcher
from helios.integrations.local_run import ENGINES, record_run
from helios.integrations.snakemake_wrapper import wrap_snakemake

app = typer.Typer(help="HELIOS genomics pipeline audit and validation CLI.")
key_app = typer.Typer(help="Manage HELIOS signing keys.")
config_app = typer.Typer(help="Inspect and validate HELIOS configuration.")
app.add_typer(key_app, name="key")
app.add_typer(config_app, name="config")
console = Console()
logger = logging.getLogger("helios.cli")


def _print_version(wanted: bool) -> None:
    if wanted:
        typer.echo(f"helios {__version__}")
        raise typer.Exit


@app.callback()
def _main(
    version: Annotated[
        bool,
        typer.Option(
            "--version", callback=_print_version, is_eager=True, help="Show the version and exit."
        ),
    ] = False,
) -> None:
    pass


def _settings_path(config: Path | None) -> str | None:
    if config is not None:
        return str(config)
    if Path("helios.toml").exists():
        return "helios.toml"
    return None


def _build_context_from_record(record: AuditRecord) -> RunContext:
    """Reconstruct a run context from a persisted audit record."""

    work_dir = Path(record.work_dir) if record.work_dir else Path(".")
    output_dir = Path(record.output_dir) if record.output_dir else Path(".")
    artifacts = [
        Path(file_hash.path) for file_hash in record.output_files if Path(file_hash.path).exists()
    ]
    context = RunContext(
        inputs=[Path(item.path) for item in record.input_files],
        configuration=[Path(item.path) for item in record.configuration_files],
        workflow=record.workflow,
        engine=record.engine,
        platform=record.platform,
        reported_inputs=record.reported_inputs,
        reported_outputs=record.reported_outputs,
        run_state=record.run_state,
        exit_code=record.exit_code,
        gaps=list(record.gaps),
        pipeline_name=record.pipeline_name,
        executor=record.executor,
        work_dir=work_dir,
        output_dir=output_dir,
        parameters=record.parameters,
        artifacts=artifacts,
        project_dir=work_dir,
        container_refs=[
            f"{item.name}:{item.tag}@{item.digest}" if item.digest else f"{item.name}:{item.tag}"
            for item in record.containers
        ],
    )
    if record.is_schema_1:
        context.add_gap("workflow", "HELIOS 0.1.x did not record it.")
    return context


def _changed_files(files: list[FileHash]) -> tuple[list[str], list[str]]:
    """Compare files on this machine with the record. Returns changed and missing ones."""
    changed, missing = [], []
    for item in files:
        path = Path(item.path)
        if not path.is_file():
            missing.append(item.path)
        elif path.stat().st_size != item.size_bytes or sha256_file(path) != item.sha256:
            changed.append(item.path)
    return changed, missing


def _some(items: list[str], limit: int = 5) -> str:
    more = f" and {len(items) - limit} more" if len(items) > limit else ""
    return ", ".join(items[:limit]) + more


def _describe(record: AuditRecord) -> list[tuple[str, str]]:
    """What ran on what, in a few lines."""
    if record.is_schema_1:
        return [("Format", "HELIOS 0.1.x: names neither the workflow nor, mostly, the inputs")]
    rows: list[tuple[str, str]] = [("Run", record.run_state)]
    if record.run_state == "failed" and record.exit_code is not None:
        rows[0] = ("Run", f"failed, exit code {record.exit_code}")
    if workflow := record.workflow:
        named = [workflow.source or workflow.main_file or workflow.name or "?"]
        if workflow.version:
            named.append(f"version {workflow.version}")
        if workflow.commit:
            changed = ", with changes on top" if workflow.modified else ""
            named.append(f"commit {workflow.commit[:12]}{changed}")
        named.append(f"{len(workflow.files)} file(s) hashed")
        rows.append(("Workflow", ", ".join(named)))
    softwares = [
        f"{item.name} {item.version or '(version not known)'}"
        for item in (record.engine, record.platform)
        if item is not None
    ]
    if softwares:
        rows.append(("Run by", ", ".join(softwares)))
    for label, measured, reported in (
        ("Inputs", record.input_files, record.reported_inputs),
        ("Results", record.output_files, record.reported_outputs),
    ):
        text = f"{len(measured)} hashed by HELIOS"
        if reported:
            text += f", {len(reported)} with the checksum that {reported[0].reported_by} reports"
        rows.append((label, text))
    pinned = sum(1 for item in record.containers if item.pinned)
    rows.append(("Containers", f"{len(record.containers)}, {pinned} of them with digest"))
    if record.signed_at:
        rows.append(("Sealed", record.signed_at.isoformat(timespec="seconds")))
    rows.extend((f"Not in the record: {gap.what}", gap.detail) for gap in record.gaps)
    return rows


def _print_description(record: AuditRecord) -> None:
    table = Table(show_header=False, box=None, pad_edge=False)
    table.add_column(style="bold", no_wrap=True)
    table.add_column()
    for name, value in _describe(record):
        table.add_row(name, Text(value))
    console.print(table)


def _finish(record: AuditRecord, settings: HeliosSettings, export_format: str | None) -> None:
    """Write the report, say what is in it. Exits 1 if the run or a check failed."""
    report_path = _export_record(record, export_format or settings.export.default_format, settings)
    counts = {
        status: sum(1 for check in record.checks if check.status == status)
        for status in ("pass", "warn", "fail", "skip")
    }
    _print_description(record)
    for check in record.checks:
        if check.status in ("warn", "fail"):
            console.print(Text(f"{check.check_id} {check.status}: {check.message}"))
    console.print(
        Panel(
            f"Report: {report_path}\n"
            f"Checks: {counts['pass']} passed, {counts['warn']} warned, "
            f"{counts['fail']} failed, {counts['skip']} not applicable",
            title=f"HELIOS record {record.run_id}",
            border_style="yellow" if counts["fail"] or counts["warn"] else "green",
        )
    )
    if counts["fail"] or record.run_state == "failed":
        raise typer.Exit(code=1)


@app.command()
def init(path: Path = Path("helios.toml")) -> None:
    """Initialize HELIOS configuration in the current directory."""
    cwd_example = Path("helios.toml.example")
    if cwd_example.exists():
        text = cwd_example.read_text(encoding="utf-8")
    else:
        text = (
            resources.files("helios.data")
            .joinpath("helios.toml.example")
            .read_text(encoding="utf-8")
        )
    path.write_text(text, encoding="utf-8")
    console.print(f"[green]Initialized config:[/green] {path}")


@app.command()
def run(
    pipeline: Annotated[str, typer.Option("--pipeline", "-p")],
    work_dir: Annotated[Path, typer.Option("--work-dir", "-w")] = Path("."),
    output_dir: Annotated[Path, typer.Option("--output-dir", "-o")] = Path("./results"),
    config: Annotated[Path | None, typer.Option("--config", "-c")] = None,
    no_sign: Annotated[bool, typer.Option("--no-sign")] = False,
    export_format: Annotated[str | None, typer.Option("--export")] = None,
    command: Annotated[list[str] | None, typer.Argument()] = None,
) -> None:
    """Run or wrap a pipeline, audit artifacts, sign, store, and export report."""
    settings = load_config(_settings_path(config))
    logging.basicConfig(level=settings.log_level.upper())
    start_time = datetime.now(UTC)

    if pipeline not in ENGINES:
        raise typer.BadParameter(f"pipeline must be one of {', '.join(ENGINES)}")
    return_code: int | None = None
    if command:
        return_code = _run_streaming_command(
            command, work_dir=work_dir, timeout=settings.command_timeout_seconds
        )
    try:
        record = record_run(
            pipeline,
            work_dir,
            output_dir,
            settings,
            start_time=start_time,
            command=command or [],
            exit_code=return_code,
            sign=not no_sign,
        )
    except SigningRequiredError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=return_code or 1) from exc
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc
    logging.LoggerAdapter(logger, {"run_id": str(record.run_id)}).info("Audit record persisted")
    if return_code:
        console.print(
            f"[red]The pipeline exited with code {return_code}.[/red] The record says so."
        )
        with contextlib.suppress(typer.Exit):
            _finish(record, settings, export_format)
        raise typer.Exit(code=return_code)
    _finish(record, settings, export_format)


@app.command()
def ferrum(
    run_id: Annotated[str, typer.Argument(help="Run id that Ferrum gave.")],
    url: Annotated[
        str, typer.Option("--url", envvar="FERRUM_URL", help="Address of Ferrum.")
    ] = "http://127.0.0.1:8080",
    workflow_file: Annotated[
        Path | None,
        typer.Option("--workflow-file", help="Local copy of the workflow, to be hashed."),
    ] = None,
    run_dir: Annotated[
        Path | None,
        typer.Option("--run-dir", help="The run's folder, if it lies elsewhere here."),
    ] = None,
    config: Annotated[Path | None, typer.Option("--config", "-c")] = None,
    no_sign: Annotated[bool, typer.Option("--no-sign")] = False,
    export_format: Annotated[str | None, typer.Option("--export")] = None,
) -> None:
    """Seal a finished Ferrum run: inputs, workflow, engine, containers and results.

    The access token comes from FERRUM_TOKEN. It is never written into the record.
    """
    settings = load_config(_settings_path(config))
    logging.basicConfig(level=settings.log_level.upper())
    logging.getLogger("httpx").setLevel(logging.WARNING)
    for path in (workflow_file, run_dir):
        if path is not None and not path.exists():
            raise typer.BadParameter(f"not found: {path}")
    try:
        enabled = get_check_registry().resolve_enabled(settings.checks.resolved())
        client = FerrumClient(url, os.environ.get("FERRUM_TOKEN"))
        reader = FerrumRunReader(client, run_id, workflow_file, run_dir)
        record = _seal_ferrum(reader, settings, enabled, sign=not no_sign)
    except (FerrumError, SigningRequiredError) as exc:
        console.print(Text(str(exc), style="red"))
        raise typer.Exit(code=1) from exc
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc
    _finish(record, settings, export_format)


def _seal_ferrum(
    reader: FerrumRunReader, settings: HeliosSettings, enabled: list[str], *, sign: bool
) -> AuditRecord:
    run = reader.read()
    record = build_record(
        run.context,
        settings,
        enabled=enabled,
        containers=run.containers,
        start_time=run.start_time,
        end_time=run.end_time,
    )
    return persist_record(record, settings, sign=sign)


@app.command("ferrum-watch")
def ferrum_watch(
    url: Annotated[
        str, typer.Option("--url", envvar="FERRUM_URL", help="Address of Ferrum.")
    ] = "http://127.0.0.1:8080",
    token_file: Annotated[
        Path | None,
        typer.Option(
            "--token-file",
            envvar="FERRUM_TOKEN_FILE",
            help="File with the access token. Read in every round, so it can be renewed.",
        ),
    ] = None,
    runs_dir: Annotated[
        Path | None,
        typer.Option(
            "--runs-dir",
            envvar="FERRUM_RUNS_DIR",
            help="Ferrum's folder of all runs (its FERRUM_WES_WORK_DIR), as it is found here.",
        ),
    ] = None,
    interval: Annotated[
        float, typer.Option("--interval", min=1, help="Seconds between two rounds.")
    ] = 30,
    since: Annotated[
        str | None,
        typer.Option("--since", help="Leave out runs that ended before this day or time (UTC)."),
    ] = None,
    once: Annotated[bool, typer.Option("--once", help="One round, for cron or a timer.")] = False,
    config: Annotated[Path | None, typer.Option("--config", "-c")] = None,
) -> None:
    """Seal every finished Ferrum run on its own, one report per run in export.output_dir.

    Runs until it is stopped. A Ferrum that is away is asked again. The access token comes from
    --token-file or FERRUM_TOKEN; which runs are sealed depends on what that account may see.
    """
    settings = load_config(_settings_path(config))
    logging.basicConfig(level=settings.log_level.upper())
    logging.getLogger("httpx").setLevel(logging.WARNING)
    start = None
    if since is not None:
        start = parse_time(since)
        if start is None:
            raise typer.BadParameter(f"not a day or time: {since}")
        if start.tzinfo is None:
            start = start.replace(tzinfo=UTC)
    try:
        enabled = get_check_registry().resolve_enabled(settings.checks.resolved())
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc
    if runs_dir is not None and not os.access(runs_dir, os.R_OK | os.X_OK):
        raise typer.BadParameter(f"cannot be read: {runs_dir}")
    if not settings.signing_key.exists():
        console.print(
            f"[red]Signing key not found at {settings.signing_key}. "
            "Run `helios key generate`.[/red]"
        )
        raise typer.Exit(code=1)

    def seal(client: FerrumClient, run_id: str) -> AuditRecord:
        # A failed run has no list of results that would name its folder.
        own = runs_dir / run_id if runs_dir is not None else None
        folder = own if own is not None and own.is_dir() else None
        reader = FerrumRunReader(client, run_id, run_dir=folder)
        return _seal_ferrum(reader, settings, enabled, sign=True)

    reports = settings.export.output_dir
    watcher = FerrumWatcher(reports, seal, start)
    watch_log = logging.getLogger("helios.ferrum_watch")
    watch_log.info("watching %s, reports go to %s", url, reports)
    problem = ""
    while True:
        try:
            token = (
                token_file.read_text(encoding="utf-8").strip()
                if token_file is not None
                else os.environ.get("FERRUM_TOKEN")
            )
            done = watcher.round(FerrumClient(url, token))
            if problem:
                watch_log.info("Ferrum answers again")
            problem = ""
        except SigningRequiredError as exc:
            console.print(Text(str(exc), style="red"))
            raise typer.Exit(code=1) from exc
        except (FerrumError, OSError) as exc:
            if str(exc) != problem:
                watch_log.warning("this round was not possible: %s", exc)
            problem = str(exc)
            if once:
                raise typer.Exit(code=1) from exc
        else:
            if once:
                console.print(
                    f"{done.sealed} sealed, {done.not_sealed} could not be sealed, "
                    f"{done.waiting} ended less than a minute ago"
                )
                raise typer.Exit(code=1 if done.not_sealed else 0)
        time.sleep(interval)


@app.command("solum-audit")
def solum_audit(
    export: Annotated[
        Path,
        typer.Option("--export", "-e", help="Path to solum-audit-helios-chain-v1 JSON"),
    ],
    config: Annotated[Path | None, typer.Option("--config", "-c")] = None,
    no_sign: Annotated[bool, typer.Option("--no-sign")] = False,
    export_format: Annotated[str | None, typer.Option("--export-format")] = None,
    output_dir: Annotated[
        Path | None,
        typer.Option("--output-dir", help="Override export.output_dir for this command"),
    ] = None,
) -> None:
    """Ingest a Solum clinical audit export, run CLIN-ACCESS-001, sign, and export."""
    if not export.is_file():
        raise typer.BadParameter(f"export not found: {export}")
    settings = load_config(_settings_path(config))
    if output_dir is not None:
        settings = settings.model_copy(
            update={
                "export": settings.export.model_copy(update={"output_dir": output_dir}),
            }
        )
    logging.basicConfig(level=settings.log_level.upper())
    start_time = datetime.now(UTC)

    context = RunContext(
        pipeline_name="solum-clinical-audit",
        executor="unknown",
        work_dir=export.parent,
        output_dir=export.parent,
        parameters={"solum_audit_export": str(export.resolve())},
        artifacts=[export.resolve()],
    )
    registry = CheckRegistry()
    checks = registry.run_all(context, enabled=["CLIN-ACCESS-001"], settings=settings)
    record = AuditRecord(
        pipeline_name=context.pipeline_name,
        executor=context.executor,
        run_state="complete",
        start_time=start_time,
        end_time=datetime.now(UTC),
        input_files=hash_files([export]),
        output_files=[],
        containers=[],
        parameters=context.parameters,
        checks=checks,
        work_dir=str(export.parent),
        output_dir=str(export.parent),
    )
    clin = next((c for c in checks if c.check_id == "CLIN-ACCESS-001"), None)
    if clin is not None and clin.status == "fail":
        console.print(
            Panel(
                f"CLIN-ACCESS-001: fail — {clin.message}\nNo signature written.",
                title="Solum clinical evidence",
                border_style="red",
            )
        )
        raise typer.Exit(code=1)
    try:
        record = persist_record(record, settings, sign=not no_sign)
    except SigningRequiredError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc

    format_name = export_format or settings.export.default_format
    report_path = _export_record(record, format_name, settings)
    console.print(
        Panel(
            f"Report: {report_path}\n"
            f"CLIN-ACCESS-001: {clin.status if clin else 'missing'} — "
            f"{clin.message if clin else ''}",
            title="Solum clinical evidence",
            border_style="green",
        )
    )


@app.command()
def validate(run_id: UUID) -> None:
    """Re-run checks against stored run artifact context."""
    settings = load_config(_settings_path(None))
    storage = AuditStorage(f"sqlite:///{settings.audit_db}")
    record = storage.get_record(run_id)
    if record is None:
        raise typer.BadParameter(f"Run {run_id} not found")
    if record.signature is None:
        console.print("[red]Stored record is unsigned; cannot validate integrity.[/red]")
        raise typer.Exit(code=1)
    if not record.verify_signature(trusted_keys_dir=settings.trusted_keys_dir):
        console.print(
            "[red]Signature is invalid or the signer is not in the trust store "
            f"({settings.trusted_keys_dir}).[/red]"
        )
        raise typer.Exit(code=1)

    context = _build_context_from_record(record)
    registry = CheckRegistry()
    try:
        enabled_ids = registry.resolve_enabled(settings.checks.resolved())
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc
    rerun_results = registry.run_all(context, enabled=enabled_ids, settings=settings)
    status_counts = {"pass": 0, "warn": 0, "fail": 0, "skip": 0, "info": 0}
    for result in rerun_results:
        status_counts[result.status] += 1

    table = Table(title=f"Validation Results: {run_id}")
    table.add_column("Check")
    table.add_column("Status")
    table.add_column("Message")
    for result in rerun_results:
        table.add_row(result.check_id, result.status, result.message)
    console.print(table)
    console.print(
        f"Re-run summary: {status_counts['pass']} pass, "
        f"{status_counts['warn']} warn, {status_counts['fail']} fail"
    )
    changed, missing = _changed_files([*record.input_files, *record.output_files])
    if changed:
        console.print(Text(f"Changed since the record was made: {_some(changed)}", style="red"))
    if missing:
        console.print(Text(f"No longer there: {_some(missing)}", style="yellow"))
    if status_counts["fail"] or changed:
        raise typer.Exit(code=1)


@app.command()
def verify(
    report_file: Annotated[Path, typer.Argument(help="A signed report you received.")],
    keys: Annotated[
        Path | None,
        typer.Option(
            "--keys",
            help="Directory of trusted *.pub keys. Default: the configured store.",
        ),
    ] = None,
    files: Annotated[
        bool,
        typer.Option("--files", help="Also compare the files that the report names, here."),
    ] = False,
) -> None:
    """Check a report someone sent you, without running HELIOS yourself.

    Everything else here is for the operator: it reads their database and their run ids.
    The person who most needs a seal checked is the one who did not produce it -- a
    partner, an auditor at another institution, a reviewer -- and they hold only the file.
    A signature nobody outside can check is a claim, not evidence.

    This deliberately verifies against the reader's own trust store and never against a
    key carried inside the report. A report that brings its own key proves only that
    whoever wrote it could also write a key.
    """
    try:
        payload = report_file.read_text(encoding="utf-8")
    except OSError as exc:
        raise typer.BadParameter(f"Cannot read {report_file}: {exc}") from exc
    try:
        record, raw = read_report(payload)
    except ValueError as exc:
        console.print(f"[red]{report_file} is not a HELIOS report.[/red]")
        raise typer.Exit(code=2) from exc

    if record.signature is None:
        console.print("[red]This report carries no signature, so there is nothing to check.[/red]")
        raise typer.Exit(code=1)

    trusted = keys if keys is not None else load_config(_settings_path(None)).trusted_keys_dir
    fingerprint = record.signature.public_key_fingerprint
    if not report_seal_holds(record, raw, trusted_keys_dir=trusted):
        console.print(
            f"[red]The signature does not hold.[/red] Either the report changed after it "
            f"was signed, or the key that signed it ({fingerprint}) is not among the keys "
            f"you trust in {trusted}."
        )
        raise typer.Exit(code=1)

    console.print(
        f"[green]The signature holds.[/green] Run {record.run_id}, "
        f"pipeline {record.pipeline_name}, signed with {fingerprint}."
    )
    console.print(
        "That proves this file has not changed since it was signed by the holder of that "
        "key. It does not prove whose key it is: you decided that by putting it in "
        f"{trusted}."
    )
    _print_description(record)
    if record.is_schema_1:
        console.print(
            "[yellow]This older format does not protect the time of signing"
            f" ({record.signature.signed_at.isoformat(timespec='seconds')}).[/yellow]"
        )
        if UNSEALED_IN_SCHEMA_1 in raw:
            console.print(f"[yellow]{UNSEALED_IN_SCHEMA_1} is not under the seal.[/yellow]")
    if files:
        measured = [*record.input_files, *record.output_files]
        if record.workflow:
            measured += record.workflow.files
        changed, missing = _changed_files(measured)
        same = len(measured) - len(changed) - len(missing)
        console.print(
            Text(f"Files: {same} unchanged, {len(changed)} changed, {len(missing)} not here.")
        )
        if changed:
            console.print(Text(f"Changed: {_some(changed)}", style="red"))
            raise typer.Exit(code=1)
    failed = [check for check in record.checks if check.status == "fail"]
    if failed:
        console.print(
            f"[yellow]The report itself records {len(failed)} failed check(s):[/yellow] "
            + ", ".join(check.check_id for check in failed)
        )


@app.command()
def report(
    run_id: UUID,
    format: Literal["json", "pdf", "rocrate"] | None = typer.Option(None, "--format"),
) -> None:
    """Export report in JSON, PDF, or RO-Crate format."""
    settings = load_config(_settings_path(None))
    storage = AuditStorage(f"sqlite:///{settings.audit_db}")
    record = storage.get_record(run_id)
    if record is None:
        raise typer.BadParameter(f"Run {run_id} not found")

    format_name = format or settings.export.default_format
    out = _export_record(record, format_name, settings)
    console.print(f"[green]Report exported:[/green] {out}")


@app.command()
def status(limit: int = 10) -> None:
    """Show recent run compliance statuses."""
    settings = load_config(_settings_path(None))
    storage = AuditStorage(f"sqlite:///{settings.audit_db}")
    records = storage.list_records(limit=limit)
    registry = get_check_registry()
    table = Table(title="HELIOS Runs")
    table.add_column("Run ID")
    table.add_column("Pipeline")
    table.add_column("Start")
    table.add_column("Compliance")
    for record in records:
        status_value = overall_status(record.checks)
        score = registry.compute_score(record.checks).score
        score_label = "n/a" if score is None else str(score)
        score_color = (
            "yellow"
            if score is None
            else "green"
            if score >= 80
            else "yellow"
            if score >= 60
            else "red"
        )
        table.add_row(
            str(record.run_id),
            record.pipeline_name,
            record.start_time.isoformat(),
            f"[{score_color}]{score_label}[/{score_color}] ({status_value})",
        )
    console.print(table)


@app.command("serve")
def serve(host: str | None = None, port: int | None = None, open_browser: bool = True) -> None:
    """Start the HELIOS dashboard web server (requires HELIOS_DASHBOARD_API_KEY)."""
    settings = load_config(_settings_path(None))
    try:
        settings.require_dashboard_api_key()
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc
    bind_host = host or settings.dashboard.host
    bind_port = port or settings.dashboard.port
    app_instance = create_app(settings=settings)
    if open_browser:
        webbrowser.open(f"http://{bind_host}:{bind_port}/static/index.html")
    uvicorn.run(app_instance, host=bind_host, port=bind_port, log_level=settings.log_level.lower())


@app.command("snakemake-wrap")
def snakemake_wrap(
    command: Annotated[list[str] | None, typer.Argument()] = None,
    work_dir: Annotated[Path, typer.Option("--work-dir")] = Path("."),
    output_dir: Annotated[Path, typer.Option("--output-dir")] = Path("./results"),
) -> None:
    """Wrap Snakemake execution and trigger post-run audit."""
    if not command:
        raise typer.BadParameter(
            "Provide command after -- e.g. helios snakemake-wrap -- snakemake --cores 4"
        )
    settings = load_config(_settings_path(None))
    try:
        exit_code, record = wrap_snakemake(command, work_dir, output_dir, settings)
    except SigningRequiredError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc
    if exit_code:
        console.print(f"[red]Snakemake exited with code {exit_code}.[/red] The record says so.")
        with contextlib.suppress(typer.Exit):
            _finish(record, settings, None)
        raise typer.Exit(code=exit_code)
    console.print("Snakemake finished without an error.")
    _finish(record, settings, None)


@key_app.command("generate")
def key_generate(
    allow_unencrypted: Annotated[bool, typer.Option("--allow-unencrypted")] = False,
) -> None:
    """Generate Ed25519 signing key pair."""
    try:
        private_path, public_path = generate_keypair(allow_unencrypted=allow_unencrypted)
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc
    console.print(f"[green]Private key:[/green] {private_path}")
    console.print(f"[green]Public key:[/green] {public_path}")
    if not os.environ.get("HELIOS_KEY_PASSPHRASE"):
        console.print(
            "[yellow]Private key is stored unencrypted (mode 0600). "
            "Set HELIOS_KEY_PASSPHRASE before `helios key generate` to encrypt it.[/yellow]"
        )


@key_app.command("show")
def key_show() -> None:
    """Show current public key fingerprint."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    public_path = default_key_dir() / "helios.pub"
    if not public_path.exists():
        raise typer.BadParameter("Public key not found, run 'helios key generate' first.")
    public_key = serialization.load_pem_public_key(public_path.read_bytes())
    if not isinstance(public_key, Ed25519PublicKey):
        raise typer.BadParameter("Configured public key is not Ed25519.")
    console.print(f"Fingerprint: {public_key_fingerprint(public_key)}")


@config_app.command("print")
def config_print(path: Path | None = None) -> None:
    """Print effective configuration as JSON."""
    settings = load_config(str(path) if path else None)
    console.print_json(data=settings.redacted_dump())


@config_app.command("validate")
def config_validate(path: Path | None = None) -> None:
    """Validate configuration file and environment settings."""
    try:
        settings = load_config(str(path) if path else None)
        console.print(f"[green]Configuration valid[/green] (log level: {settings.log_level})")
    except (OSError, ValueError) as exc:
        console.print(f"[red]Configuration invalid:[/red] {exc}")
        raise typer.Exit(code=1) from exc


class PublishRefused(Exception):
    """A report must not be copied to the public directory."""


def select_latest_signed_report(
    reports_dir: Path,
    trusted_keys_dir: Path,
    api_key: str | None,
) -> tuple[Path, str]:
    """Pick the newest JSON report that verifies and does not contain the API key."""
    files = sorted(
        (path for path in reports_dir.glob("*.json") if path.is_file()),
        key=lambda path: path.stat().st_mtime,
    )
    if not files:
        raise PublishRefused(f"no JSON reports in {reports_dir}")
    latest = files[-1]
    text = latest.read_text(encoding="utf-8")
    if api_key and api_key in text:
        raise PublishRefused("report contains the dashboard API key")
    try:
        record, raw = read_report(text)
    except ValueError as exc:
        raise PublishRefused("report is not a HELIOS audit record") from exc
    if not report_seal_holds(record, raw, trusted_keys_dir=trusted_keys_dir):
        raise PublishRefused("unsigned or untrusted report refused")
    if record.run_state == "failed":
        raise PublishRefused("the newest report is about a failed run")
    return latest, text


@app.command("publish-report")
def publish_report(
    reports_dir: Annotated[Path, typer.Option("--reports-dir")] = Path("./helios-reports"),
    dest: Annotated[Path, typer.Option("--dest")] = Path("./helios-public"),
    config: Annotated[Path | None, typer.Option("--config", "-c")] = None,
) -> None:
    """Copy the latest signed report into a static directory. Unsigned reports are refused.

    This does not open /api/v1 and does not write the dashboard API key.
    """
    settings = load_config(_settings_path(config))
    try:
        source, text = select_latest_signed_report(
            reports_dir,
            settings.trusted_keys_dir,
            settings.dashboard_api_key,
        )
    except PublishRefused as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc
    dest.mkdir(parents=True, exist_ok=True)
    target = dest / source.name
    target.write_text(text, encoding="utf-8")
    console.print(f"Published {target}")


def _export_record(record: AuditRecord, format_name: str, settings: HeliosSettings) -> Path:
    """Export report in selected format and return generated path."""
    output_dir = settings.export.output_dir
    output_dir.mkdir(parents=True, exist_ok=True)
    include_ai_act = settings.export.ai_act_fragment
    if format_name == "json":
        primary = export_json(
            record, output_dir / f"{record.run_id}.json", include_ai_act=include_ai_act
        )
    elif format_name == "pdf":
        primary = export_pdf(record, output_dir / f"{record.run_id}.pdf")
    elif format_name == "rocrate":
        primary = export_rocrate(record, output_dir / str(record.run_id))
    else:
        raise typer.BadParameter("export format must be json, pdf, or rocrate")
    if settings.export.include_rocrate and format_name != "rocrate":
        export_rocrate(record, output_dir / str(record.run_id))
    return primary


def _run_streaming_command(command: list[str], work_dir: Path, timeout: int = 86_400) -> int:
    """Run subprocess and stream stdout/stderr to terminal with Rich."""
    process = subprocess.Popen(
        command,
        cwd=work_dir,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    )
    # A thread reads the output, so that a silent command cannot hide the deadline.
    output: queue.SimpleQueue[str | None] = queue.SimpleQueue()

    def _read_output() -> None:
        if process.stdout is not None:
            for line in process.stdout:
                output.put(line.rstrip("\n"))
        output.put(None)

    threading.Thread(target=_read_output, daemon=True).start()
    lines: deque[str] = deque(maxlen=20)
    deadline = time.monotonic() + timeout
    try:
        with Live(console=console, refresh_per_second=8) as live:
            while (line := output.get(timeout=max(deadline - time.monotonic(), 0))) is not None:
                lines.append(line)
                live.update(
                    Panel(
                        Text("\n".join(lines), style="cyan"),
                        title="Pipeline Output",
                        border_style="cyan",
                    )
                )
        return process.wait(timeout=max(deadline - time.monotonic(), 0))
    except (queue.Empty, subprocess.TimeoutExpired):
        process.kill()
        process.wait()
        return 124


if __name__ == "__main__":
    app()
