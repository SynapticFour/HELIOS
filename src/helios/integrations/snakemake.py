"""Snakemake parsing integration and compatibility helpers."""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import re
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from helios.core.audit_record import ContainerRecord, SoftwareInfo, WorkflowInfo
from helios.core.run_context import RunContext
from helios.integrations.containers import (
    format_container_ref,
    is_digest_pinned,
    split_container,
)
from helios.integrations.sources import clean_command, describe_workflow, source_files

_DEFAULT_SNAKEFILES = (
    "Snakefile",
    "snakefile",
    "workflow/Snakefile",
    "workflow/snakefile",
)


@dataclass(slots=True)
class RuleRecord:
    """Normalized Snakemake rule execution metadata."""

    rule_name: str
    conda_env: str | None
    container: str | None
    input_files: list[Path]
    output_files: list[Path]
    start_time: datetime | None
    end_time: datetime | None
    # What Snakemake measured itself. It skips large files.
    input_checksums: dict[str, str] = field(default_factory=dict)


class SnakemakeRunParser:
    """Parser for Snakemake log/metadata artifacts."""

    def __init__(self, snakemake_dir: Path, output_dir: Path, command: Sequence[str] = ()) -> None:
        self.command = list(command)
        self._records: list[RuleRecord] | None = None
        self.snakemake_dir = snakemake_dir
        self.output_dir = output_dir
        self.metadata_dir = snakemake_dir / ".snakemake" / "metadata"

    def parse_metadata(self) -> list[RuleRecord]:
        """Parse per-rule metadata emitted by Snakemake."""
        if self._records is not None:
            return self._records
        if not self.metadata_dir.exists():
            return []
        records: list[RuleRecord] = []
        for meta in self.metadata_dir.rglob("*"):
            if not meta.is_file():
                continue
            payload = self._load_metadata_file(meta)
            if payload is None:
                continue
            raw_input = payload.get("input", [])
            raw_output = payload.get("output", [])
            input_values = raw_input if isinstance(raw_input, list) else [str(raw_input)]
            output_values = raw_output if isinstance(raw_output, list) else [str(raw_output)]
            inputs = [Path(str(path)) for path in input_values]
            outputs = [Path(str(path)) for path in output_values]
            if not outputs and (written := self._output_of(meta)):
                outputs = [Path(written)]
            checksums = payload.get("input_checksums")
            rule_name = str(payload.get("rule", meta.stem))
            conda_env_raw = payload.get("conda_env")
            container_raw = payload.get("container_img_url")
            records.append(
                RuleRecord(
                    rule_name=rule_name,
                    conda_env=str(conda_env_raw) if conda_env_raw is not None else None,
                    container=str(container_raw) if container_raw is not None else None,
                    input_files=inputs,
                    output_files=outputs,
                    start_time=_parse_optional_datetime(_as_optional_str(payload.get("starttime"))),
                    end_time=_parse_optional_datetime(_as_optional_str(payload.get("endtime"))),
                    input_checksums=(
                        {str(key): str(value) for key, value in checksums.items()}
                        if isinstance(checksums, dict)
                        else {}
                    ),
                )
            )
        self._records = records
        return records

    def _output_of(self, meta: Path) -> str | None:
        """Snakemake names each metadata file after the output it belongs to, in base64.

        A long name is split over folders that start with ``@``.
        """
        parts = [part.removeprefix("@") for part in meta.relative_to(self.metadata_dir).parts]
        try:
            return base64.urlsafe_b64decode("".join(parts)).decode("utf-8")
        except (binascii.Error, ValueError):
            return None

    def _path(self, path: Path) -> Path:
        return path if path.is_absolute() else self.snakemake_dir / path

    def lineage(self) -> tuple[list[RuleRecord], list[Path], list[Path]]:
        """Rules behind today's results, files they started from, results no rule names.

        The metadata folder also keeps what earlier runs wrote, so this goes back from the
        results instead of taking every record.
        """
        by_output: dict[str, RuleRecord] = {}
        for record in self.parse_metadata():
            for written in record.output_files:
                by_output[os.path.abspath(self._path(written))] = record
        used: dict[int, RuleRecord] = {}
        started_from: set[Path] = set()
        unknown: list[Path] = []
        todo = [path for path in self.output_dir.rglob("*") if path.is_file()]
        seen: set[str] = set()
        results = {os.path.abspath(path) for path in todo}
        while todo:
            path = todo.pop()
            key = os.path.abspath(path)
            if key in seen:
                continue
            seen.add(key)
            record_for = by_output.get(key) or next(
                (by_output[str(up)] for up in Path(key).parents if str(up) in by_output), None
            )
            if record_for is None:
                if key in results:
                    unknown.append(path)
                else:
                    started_from.add(Path(key))
                continue
            used[id(record_for)] = record_for
            for item in record_for.input_files:
                source = self._path(item)
                if source.is_dir():
                    todo.extend(file for file in source.rglob("*") if file.is_file())
                else:
                    todo.append(source)
        return list(used.values()), sorted(started_from), sorted(unknown)

    def snakefile(self) -> Path | None:
        """From ``--snakefile``, else the places where Snakemake looks itself."""
        for index, word in enumerate(self.command):
            if word in ("-s", "--snakefile") and index + 1 < len(self.command):
                return self._path(Path(self.command[index + 1]))
            if word.startswith("--snakefile="):
                return self._path(Path(word.partition("=")[2]))
        return next(
            (
                self.snakemake_dir / name
                for name in _DEFAULT_SNAKEFILES
                if (self.snakemake_dir / name).is_file()
            ),
            None,
        )

    def get_workflow(self) -> WorkflowInfo | None:
        """Snakefile, rules, scripts, environments and settings, with their commit."""
        main = self.snakefile()
        if main is None or not main.is_file():
            return None
        files = source_files(
            main.parent,
            suffixes={".smk"},
            names={main.name, "config.yaml", "config.yml"},
            folders={"rules", "scripts", "envs", "config", "profiles"},
            skip=[self.output_dir],
        )
        root = self.snakemake_dir
        for folder in ("config", "profiles"):
            if main.parent.resolve() != root.resolve() and (root / folder).is_dir():
                files += [path for path in sorted((root / folder).rglob("*")) if path.is_file()]
        return describe_workflow(main.parent, files, main_file=main)

    def engine_version(self) -> str | None:
        """The version that Snakemake writes into its log. Older ones do not."""
        logs = sorted((self.snakemake_dir / ".snakemake" / "log").glob("*.log"))
        for path in reversed(logs):
            text = path.read_text(encoding="utf-8", errors="replace")
            if match := re.search(r"snakemake version:?\s+(\d\S*)", text, flags=re.IGNORECASE):
                return match.group(1)
        return None

    def get_containers(self) -> list[ContainerRecord]:
        """Return unique container references with pinning status."""
        found: dict[str, ContainerRecord] = {}
        for record in self.lineage()[0]:
            container = record.container or ""
            if not container:
                continue
            name, tag, digest = split_container(container)
            found[container] = ContainerRecord(
                name=name,
                tag=tag,
                digest=digest,
                pinned=is_digest_pinned(container),
            )
        return list(found.values())

    def build_run_context(self) -> RunContext:
        """Build RunContext from parsed Snakemake artifacts."""
        artifacts = [path for path in self.output_dir.rglob("*") if path.is_file()]
        rules, inputs, unknown = self.lineage()
        named = [rule for rule in rules if rule.container or rule.conda_env]
        parameters: dict[str, Any] = {}
        if self.command:
            parameters["wrapped_command"] = clean_command(self.command)
        environments = {
            rule.rule_name: hashlib.sha256(rule.conda_env.encode("utf-8")).hexdigest()
            for rule in rules
            if rule.conda_env
        }
        if environments:
            # The definition that Snakemake kept for the rule, not the installed packages.
            parameters["conda_environment_sha256"] = environments
        log_count = len(list((self.snakemake_dir / ".snakemake" / "log").glob("*")))
        report_files = [
            path for path in self.snakemake_dir.glob("*.html") if "report" in path.name.lower()
        ]
        refs = [
            format_container_ref(item.name, item.tag, item.digest) for item in self.get_containers()
        ]
        workflow = self.get_workflow()
        context = RunContext(
            inputs=[path for path in inputs if path.is_file()],
            workflow=workflow,
            engine=SoftwareInfo(name="snakemake", version=self.engine_version()),
            software_named=bool(rules) and len(named) == len(rules),
            parameters=parameters,
            pipeline_name="snakemake-pipeline",
            executor="snakemake",
            work_dir=self.snakemake_dir,
            output_dir=self.output_dir,
            artifacts=artifacts,
            container_refs=refs,
            metadata={
                "rule_count": str(len(rules)),
                "log_files": str(log_count),
                "report_files": ",".join(str(path) for path in report_files),
            },
            project_dir=self.snakemake_dir,
        )
        if not self.metadata_dir.exists():
            context.add_gap(
                "inputs",
                "Snakemake's metadata folder is missing. HELIOS reads the file backend,"
                " not a database.",
            )
        elif unknown:
            context.add_gap(
                "origin",
                f"{len(unknown)} result file(s) were not written by a recorded rule,"
                f" the first is {unknown[0]}.",
            )
        if gone := [path for path in inputs if not path.is_file()]:
            context.add_gap(
                "input files", f"{len(gone)} input file(s) no longer exist, the first is {gone[0]}."
            )
        if rules and named and len(named) < len(rules):
            context.add_gap(
                "software",
                f"{len(rules) - len(named)} of {len(rules)} rules name neither container"
                " nor conda environment.",
            )
        return context

    def _load_metadata_file(self, path: Path) -> dict[str, Any] | None:
        try:
            text = path.read_text(encoding="utf-8", errors="strict").strip()
        except UnicodeDecodeError:
            return None
        if not text:
            return None
        # Snakemake writes JSON without the ending. The line format below is an old one.
        if text.startswith("{") or path.suffix == ".json":
            try:
                payload = json.loads(text)
            except json.JSONDecodeError:
                return None
            return payload if isinstance(payload, dict) else None
        parsed: dict[str, Any] = {}
        for line in text.splitlines():
            if ":" not in line:
                continue
            key, value = line.split(":", 1)
            parsed[key.strip()] = value.strip()
        return parsed or None


def build_context(work_dir: Path, output_dir: Path, pipeline_name: str) -> RunContext:
    """Create a run context from Snakemake output tree."""
    parser = SnakemakeRunParser(snakemake_dir=work_dir, output_dir=output_dir)
    return replace(parser.build_run_context(), pipeline_name=pipeline_name)


def _parse_optional_datetime(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromtimestamp(float(value), UTC)
    except (ValueError, OverflowError, OSError):
        pass
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _as_optional_str(value: object) -> str | None:
    if value is None:
        return None
    return str(value)
