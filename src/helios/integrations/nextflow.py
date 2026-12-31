"""Nextflow integration for trace/config parsing and run context assembly."""

from __future__ import annotations

import csv
import json
import os
import re
import shlex
from collections.abc import Iterator
from dataclasses import dataclass, replace
from pathlib import Path

from helios.core.audit_record import ContainerRecord, SoftwareInfo, WorkflowInfo
from helios.core.run_context import RunContext
from helios.integrations.containers import (
    format_container_ref,
    is_digest_pinned,
    split_container,
)
from helios.integrations.sources import (
    clean_command,
    clean_value,
    describe_workflow,
    source_files,
)

_TASK_FOLDER = re.compile(r"workDir: ([^\s\];]+)")
_CACHED_TASK = re.compile(r"\[([0-9a-f]{2}/[0-9a-f]{6})\] Cached process")
_LAUNCH = re.compile(r"Launching `(?P<what>[^`]+)` \[[^\]]*\].*?revision: (?P<revision>\w+)")
_CONTAINER_NOTE = re.compile(r"^### container: '?([^'\n]+)'?$", flags=re.MULTILINE)

TRACE_COLUMNS = [
    "task_id",
    "hash",
    "native_id",
    "name",
    "status",
    "exit",
    "submit",
    "duration",
    "realtime",
    "%cpu",
    "peak_rss",
    "peak_vmem",
    "rchar",
    "wchar",
    "workdir",
    "script",
    "container",
]


@dataclass(slots=True)
class ProcessRecord:
    """Normalized process execution record from Nextflow trace."""

    process_name: str
    container: str
    status: str
    duration_ms: int
    input_files: list[Path]
    output_files: list[Path]


@dataclass(slots=True)
class PipelineConfig:
    """Pipeline metadata extracted from nextflow.config and log."""

    name: str
    version: str
    manifest_author: str
    nextflow_version: str


class NextflowRunParser:
    """Parser for Nextflow run artifacts in work and output directories."""

    def __init__(self, work_dir: Path, output_dir: Path) -> None:
        self.work_dir = work_dir
        self.output_dir = output_dir
        self.launch_dir = _resolve_launch_dir(work_dir)
        self.trace_file = _first_existing(
            work_dir / "trace.txt",
            work_dir.parent / "trace.txt",
            self.launch_dir / "trace.txt",
            Path.cwd() / "trace.txt",
            output_dir / "trace.txt",
            # nf-core writes one per run, with the time in its name.
            *sorted(output_dir.glob("pipeline_info/execution_trace*.txt"), reverse=True),
        )
        self.config_file = _first_existing(
            work_dir / "nextflow.config",
            work_dir.parent / "nextflow.config",
            self.launch_dir / "nextflow.config",
            Path.cwd() / "nextflow.config",
        )
        self.log_file = _first_existing(
            work_dir / ".nextflow.log",
            work_dir.parent / ".nextflow.log",
            self.launch_dir / ".nextflow.log",
            Path.cwd() / ".nextflow.log",
        )
        self.warnings: list[str] = []
        self._trace_cache: list[ProcessRecord] | None = None
        self._log_text: str | None = None

    def parse_trace(self) -> list[ProcessRecord]:
        """Parse trace TSV; return empty list if trace file is unavailable."""
        if self._trace_cache is not None:
            return self._trace_cache
        if not self.trace_file.exists():
            self.warnings.append(f"Trace file not found at {self.trace_file}")
            self._trace_cache = []
            return self._trace_cache

        with self.trace_file.open("r", encoding="utf-8", newline="") as handle:
            sample = handle.read(4096)
            handle.seek(0)
            delimiter = "," if sample.count(",") > sample.count("\t") else "\t"
            reader = csv.DictReader(handle, delimiter=delimiter)
            if reader.fieldnames is None:
                self.warnings.append(f"Trace file {self.trace_file} has no header row")
                self._trace_cache = []
                return self._trace_cache
            rows = [self._normalize_row(dict(row)) for row in reader]

        process_records: list[ProcessRecord] = []
        for row in rows:
            process_name = row.get("name", row.get("process", "unknown")).strip()
            workdir = Path(row.get("workdir", "")) if row.get("workdir") else self.work_dir
            input_files = [p for p in workdir.glob("*.command.*") if p.is_file()]
            process_records.append(
                ProcessRecord(
                    process_name=process_name,
                    container=row.get("container", "").strip().strip('"'),
                    status=row.get("status", "UNKNOWN").strip(),
                    duration_ms=self._parse_duration_ms(row.get("duration", "0")),
                    input_files=input_files,
                    output_files=[],
                )
            )
        self._trace_cache = process_records
        return process_records

    def parse_config(self) -> PipelineConfig:
        """Parse pipeline identity metadata from nextflow.config and log file."""
        name = "unknown-pipeline"
        version = "unknown"
        author = "unknown"
        nextflow_version = "unknown"
        if self.config_file.exists():
            config_text = self.config_file.read_text(encoding="utf-8")
            manifest = self._extract_manifest_block(config_text)
            name = (
                manifest.get("name")
                or self._extract_config_value(config_text, "manifest.name")
                or name
            )
            version = (
                manifest.get("version")
                or self._extract_config_value(config_text, "manifest.version")
                or version
            )
            author = (
                manifest.get("author")
                or self._extract_config_value(config_text, "manifest.author")
                or author
            )
        if self.log_file.exists():
            log_text = self.log_file.read_text(encoding="utf-8")
            # The log spells the name with spaces: "N E X T F L O W  ~  version 25.10.2".
            match = re.search(
                r"(?:nextflow version|N E X T F L O W\s+~?\s*version|^\s*Version:)\s+(\S+)",
                log_text,
                flags=re.IGNORECASE | re.MULTILINE,
            )
            if match:
                nextflow_version = match.group(1)
        return PipelineConfig(
            name=name,
            version=version,
            manifest_author=author,
            nextflow_version=nextflow_version,
        )

    def get_containers(self) -> list[ContainerRecord]:
        """Extract unique containers from trace records with pinning status."""
        records: dict[str, ContainerRecord] = {}
        # The trace has no container column unless asked for. Each task's script names it too.
        named = [process.container for process in self.parse_trace()]
        for folder in self.task_folders():
            script = folder / ".command.run"
            if script.is_file():
                with script.open(encoding="utf-8", errors="replace") as handle:
                    named.extend(_CONTAINER_NOTE.findall(handle.read(4096)))
        for container in named:
            if not container:
                continue
            name, tag, digest = split_container(container)
            records[container] = ContainerRecord(
                name=name,
                tag=tag,
                digest=digest,
                pinned=is_digest_pinned(container),
            )
        return list(records.values())

    def _log(self) -> str:
        if self._log_text is None:
            self._log_text = (
                self.log_file.read_text(encoding="utf-8", errors="replace")
                if self.log_file.is_file()
                else ""
            )
        return self._log_text

    def work_root(self) -> Path:
        """The folder with the tasks' folders."""
        match = re.search(r"Work-dir: (\S+)", self._log())
        if match and Path(match.group(1)).is_dir():
            return Path(match.group(1))
        return self.work_dir if self.work_dir.name == "work" else self.launch_dir / "work"

    def task_folders(self) -> list[Path]:
        """Folders of this run's tasks. The work folder also keeps those of earlier runs."""
        log, root = self._log(), self.work_root()
        folders = {Path(text) for text in _TASK_FOLDER.findall(log)}
        short = set(_CACHED_TASK.findall(log))
        if not folders and not short and self.trace_file.is_file():
            with self.trace_file.open(encoding="utf-8", newline="") as handle:
                for row in csv.DictReader(handle, delimiter="\t"):
                    short.add((row.get("hash") or "").strip())
        for prefix in short:
            if re.fullmatch(r"[0-9a-f]{2}/[0-9a-f]{6,}", prefix):
                folders.update(root.glob(f"{prefix}*"))
        return sorted(folder for folder in folders if folder.is_dir())

    def get_inputs(self) -> list[Path]:
        """Files that a task was given and that no task wrote.

        Nextflow links the inputs into each task's folder. What such a link leads to outside
        the work folder came from the user. ``stage-*`` holds files fetched from elsewhere.
        A task may ask for its inputs in folders of its own, as nf-core's CAT_FASTQ does with
        ``input1/reads.fastq.gz``.
        """
        root = Path(os.path.realpath(self.work_root()))
        found: set[Path] = set()
        for folder in self.task_folders():
            for entry in _links_below(folder):
                real = Path(os.path.realpath(entry))
                if root in real.parents and not real.relative_to(root).parts[0].startswith("stage"):
                    continue
                if real.is_file():
                    found.add(real)
                else:
                    found.update(path for path in real.rglob("*") if path.is_file())
        return sorted(found)

    def command_line(self) -> list[str]:
        """The command that started this run, as Nextflow logged it."""
        match = re.search(r"\$> (.+)", self._log())
        if match is None:
            return []
        try:
            return shlex.split(match.group(1))
        except ValueError:
            return match.group(1).split()

    def get_workflow(self) -> WorkflowInfo | None:
        """Files and commit of the pipeline, from where Nextflow ran it."""
        config = self.parse_config()
        launched = _LAUNCH.search(self._log())
        what = launched["what"] if launched else "main.nf"
        source = commit = None
        if "://" in what:
            source, commit = what, launched["revision"] if launched else None
            main = _project_folder(what, commit or "") / "main.nf"
        else:
            main = Path(what) if Path(what).is_absolute() else self.launch_dir / what
            if main.is_dir():
                main = main / "main.nf"
        if not main.is_file():
            if source is None:
                return None
            return WorkflowInfo(name=_known(config.name), source=source, commit=commit)
        root = main.parent
        files = source_files(
            root,
            suffixes={".nf", ".config"},
            folders={"bin", "templates"},
            skip=[self.output_dir, self.work_root()],
        )
        # Settings and version of a pipeline from elsewhere stand in its own folder.
        manifest = config
        own = root / "nextflow.config"
        if own.is_file() and own.resolve() != self.config_file.resolve():
            manifest = _manifest_of(own, self)
        info = describe_workflow(
            root,
            files,
            main_file=main,
            name=_known(manifest.name) or _known(config.name),
            version=_known(manifest.version) or _known(config.version),
            source=source,
        )
        return info if info.commit or not source else info.model_copy(update={"commit": commit})

    def load_parameters(self) -> dict[str, object]:
        """Parameters from params.json, from ``-params-file`` and from the command line."""
        command = self.command_line()
        named: list[Path] = []
        given: dict[str, object] = {}
        for index, word in enumerate(command):
            following = command[index + 1] if index + 1 < len(command) else None
            if word == "-params-file" and following:
                named.append(self.launch_dir / following)
            elif word.startswith("--") and len(word) > 2:
                name, equals, value = word[2:].partition("=")
                if equals:
                    given[name] = value
                else:
                    given[name] = (
                        True if following is None or following.startswith("-") else following
                    )
        return {**self._parameters_from_files(named), **given}

    def _parameters_from_files(self, named: list[Path]) -> dict[str, object]:
        for candidate in (
            *named,
            self.launch_dir / "params.json",
            self.work_dir / "params.json",
            self.work_dir.parent / "params.json",
        ):
            if not candidate.is_file():
                continue
            try:
                payload = json.loads(candidate.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                continue
            if isinstance(payload, dict):
                return payload
        return {}

    def build_run_context(self) -> RunContext:
        """Assemble full run context for the parsed Nextflow run."""
        parsed_config = self.parse_config()
        process_records = self.parse_trace()
        artifacts = [path for path in self.output_dir.rglob("*") if path.is_file()]
        containers = self.get_containers()
        refs = [format_container_ref(item.name, item.tag, item.digest) for item in containers]
        parameters = self.load_parameters()
        # A parameter that names a file counts as input, also if no task was given it.
        by_name = [Path(value) for value in parameters.values() if isinstance(value, str)]
        by_name = [path if path.is_absolute() else self.launch_dir / path for path in by_name]
        inputs = {
            os.path.realpath(path): path
            for path in (*self.get_inputs(), *by_name)
            if path.is_file()
        }
        workflow = self.get_workflow()
        name = parsed_config.name
        if name == "unknown-pipeline" and workflow is not None and workflow.name:
            name = workflow.name
        shown = {key: clean_value(value, key) for key, value in parameters.items()}
        if command := self.command_line():
            shown["command_line"] = clean_command(command)
        return RunContext(
            inputs=list(inputs.values()),
            configuration=[
                path
                for path in (self.trace_file, self.config_file, self.log_file)
                if path.is_file()
            ],
            workflow=workflow,
            engine=SoftwareInfo(name="nextflow", version=_known(parsed_config.nextflow_version)),
            pipeline_name=name,
            executor="nextflow",
            work_dir=self.work_dir,
            output_dir=self.output_dir,
            artifacts=artifacts,
            parameters=shown,
            project_dir=self.launch_dir,
            container_refs=refs,
            metadata={
                "pipeline_version": parsed_config.version,
                "manifest_author": parsed_config.manifest_author,
                "nextflow_version": parsed_config.nextflow_version,
                "process_count": str(len(process_records)),
                "parser_warnings": "; ".join(self.warnings) if self.warnings else "",
                "trace_found": "true" if self.trace_file.exists() else "false",
            },
        )

    def _normalize_row(self, row: dict[str, str]) -> dict[str, str]:
        normalized: dict[str, str] = {}
        for column in TRACE_COLUMNS:
            normalized[column] = row.get(column, "").strip()
        if not normalized["name"] and row.get("process"):
            normalized["name"] = row["process"].strip()
        return normalized

    def _extract_config_value(self, content: str, key: str) -> str | None:
        escaped = re.escape(key)
        pattern = rf"{escaped}\s*=\s*['\"]?([^'\"\n]+)['\"]?"
        match = re.search(pattern, content)
        return match.group(1).strip() if match else None

    def _extract_manifest_block(self, content: str) -> dict[str, str]:
        block_match = re.search(r"manifest\s*\{(?P<body>.*?)\}", content, flags=re.DOTALL)
        if block_match is None:
            return {}
        body = block_match.group("body")
        result: dict[str, str] = {}
        for key in ("name", "version", "author"):
            match = re.search(rf"{key}\s*=\s*['\"]?([^'\"\n]+)['\"]?", body)
            if match:
                result[key] = match.group(1).strip()
        return result

    def _parse_duration_ms(self, value: str) -> int:
        stripped = value.strip()
        if not stripped:
            return 0
        if stripped.isdigit():
            return int(stripped)
        match = re.match(r"(?:(\d+)h)?(?:(\d+)m)?(?:(\d+(?:\.\d+)?)s)?", stripped)
        if not match:
            return 0
        hours = int(match.group(1) or 0)
        minutes = int(match.group(2) or 0)
        seconds = float(match.group(3) or 0.0)
        return int((hours * 3600 + minutes * 60 + seconds) * 1000)


def parse_trace(trace_file: Path) -> list[dict[str, str]]:
    """Compatibility parser returning raw row dictionaries."""
    parser = NextflowRunParser(trace_file.parent, trace_file.parent)
    parser.trace_file = trace_file
    parser._trace_cache = None
    return [row.__dict__ for row in parser.parse_trace()]


def extract_containers(rows: list[dict[str, str]]) -> list[ContainerRecord]:
    """Extract container records from trace-like row dictionaries."""
    records: dict[str, ContainerRecord] = {}
    for row in rows:
        container = row.get("container", "").strip()
        if not container:
            continue
        name, tag, digest = split_container(container)
        records[container] = ContainerRecord(
            name=name,
            tag=tag,
            digest=digest,
            pinned=is_digest_pinned(container),
        )
    return list(records.values())


def build_context(work_dir: Path, output_dir: Path, pipeline_name: str) -> RunContext:
    """Build a run context from parsed Nextflow artifacts."""
    parser = NextflowRunParser(work_dir=work_dir, output_dir=output_dir)
    context = parser.build_run_context()
    if context.pipeline_name != "unknown-pipeline":
        return context
    return replace(context, pipeline_name=pipeline_name)


def _links_below(folder: Path) -> Iterator[Path]:
    """Every link in a folder that leads somewhere, at any depth, without following one."""
    for here, folders, files in os.walk(folder):
        for name in (*folders, *files):
            entry = Path(here) / name
            if entry.is_symlink() and entry.exists():
                yield entry


def _known(value: str) -> str | None:
    return None if value in ("", "unknown", "unknown-pipeline") else value


def _manifest_of(config_file: Path, parser: NextflowRunParser) -> PipelineConfig:
    block = parser._extract_manifest_block(
        config_file.read_text(encoding="utf-8", errors="replace")
    )
    return PipelineConfig(
        name=block.get("name", "unknown-pipeline"),
        version=block.get("version", "unknown"),
        manifest_author=block.get("author", "unknown"),
        nextflow_version="unknown",
    )


def _project_folder(url: str, revision: str) -> Path:
    """Where Nextflow keeps a pipeline that it fetched itself."""
    project = "/".join(url.removesuffix(".git").rstrip("/").split("/")[-2:])
    home = Path(os.environ.get("NXF_HOME") or "~/.nextflow").expanduser()
    assets = Path(os.environ.get("NXF_ASSETS") or home / "assets")
    # Newer versions keep one folder for each commit.
    clones = sorted((assets / ".repos" / project / "clones").glob(f"{revision}*"))
    return clones[0] if revision and clones else assets / project


def _first_existing(*candidates: Path) -> Path:
    for path in candidates:
        if path.is_file():
            return path
    return candidates[0]


def _resolve_launch_dir(work_dir: Path) -> Path:
    if (work_dir / "nextflow.config").is_file() or (work_dir / "trace.txt").is_file():
        return work_dir
    parent = work_dir.parent
    if work_dir.name == "work" and (
        (parent / "nextflow.config").is_file() or (parent / "main.nf").is_file()
    ):
        return parent
    if (parent / "nextflow.config").is_file() or (parent / "trace.txt").is_file():
        return parent
    return work_dir
