"""Ferrum integration: turns a finished WES run into a record.

Reads three things over HTTP: the run (GA4GH WES), the graph of the data that went in and came
out, and each object's checksums (GA4GH DRS). If the run's folder can be reached from here as
well, the files in it are hashed too, and compared with what Ferrum reports.
"""

from __future__ import annotations

import re
import tempfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote, urlsplit

import httpx

from helios.core.audit_record import (
    ContainerRecord,
    Executor,
    FileHash,
    ReportedFile,
    RunState,
    SoftwareInfo,
    WorkflowInfo,
)
from helios.core.hasher import sha256_file
from helios.core.run_context import RunContext
from helios.integrations.cromwell import METADATA, CromwellRunParser
from helios.integrations.cwltool import CwltoolRunParser
from helios.integrations.miniwdl import MiniwdlRunParser
from helios.integrations.nextflow import NextflowRunParser
from helios.integrations.snakemake import SnakemakeRunParser
from helios.integrations.sources import clean_url, clean_value

FINISHED_STATES: dict[str, RunState] = {
    "COMPLETE": "complete",
    "EXECUTOR_ERROR": "failed",
    "SYSTEM_ERROR": "failed",
    "CANCELED": "failed",
    "PREEMPTED": "failed",
}
_SUFFIXES = {"WDL": (".wdl",), "CWL": (".cwl",), "NFL": (".nf",), "SMK": (".smk", "Snakefile")}
_EXECUTORS: dict[str, Executor] = {"NFL": "nextflow", "SMK": "snakemake", "CWL": "cwl"}
# Workflow files are text. Anything larger is something else.
_MAX_WORKFLOW_BYTES = 10 * 1024 * 1024


class FerrumError(RuntimeError):
    """Ferrum could not be asked, or the run is not one to seal yet."""


@dataclass(slots=True)
class FerrumRun:
    """What was found out about one run."""

    context: RunContext
    containers: list[ContainerRecord]
    start_time: datetime
    end_time: datetime | None


def _kind(workflow_type: str) -> str:
    name = workflow_type.upper()
    return {"NEXTFLOW": "NFL", "SNAKEMAKE": "SMK"}.get(name, name)


def parse_time(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


class FerrumClient:
    """The few read-only calls that are needed."""

    def __init__(
        self,
        base_url: str,
        token: str | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._http = httpx.Client(
            headers={"Authorization": f"Bearer {token}"} if token else {},
            timeout=60,
            transport=transport,
        )

    def get(self, path: str, *, optional: bool = False) -> Any:
        """GET a JSON answer. ``optional``: None where Ferrum does not have it."""
        response = self._send(path)
        if response.status_code == 200:
            try:
                return response.json()
            except ValueError as exc:
                raise FerrumError(f"{self.base_url}{path} did not answer with JSON") from exc
        if optional and response.status_code in (403, 404, 501, 503):
            return None
        raise FerrumError(f"{self.base_url}{path} answered {response.status_code}")

    def get_text(self, path: str) -> bytes | None:
        """GET a small file, or None."""
        response = self._send(path)
        if response.status_code != 200 or len(response.content) > _MAX_WORKFLOW_BYTES:
            return None
        return response.content

    def _send(self, path: str) -> httpx.Response:
        try:
            return self._http.get(f"{self.base_url}{path}")
        except httpx.HTTPError as exc:
            raise FerrumError(f"cannot reach {self.base_url}: {exc}") from exc


class FerrumRunReader:
    """Collects the facts about one run."""

    def __init__(
        self,
        client: FerrumClient,
        run_id: str,
        workflow_file: Path | None = None,
        run_dir: Path | None = None,
    ) -> None:
        self.client, self.run_id = client, run_id
        self.workflow_file, self.run_dir = workflow_file, run_dir

    def read(self) -> FerrumRun:
        """Ask Ferrum and, if there is one, read the run's folder."""
        run = self.client.get(f"/ga4gh/wes/v1/runs/{quote(self.run_id, safe='')}")
        state = str(run.get("state"))
        if state not in FINISHED_STATES:
            raise FerrumError(f"run {self.run_id} is {state}; only a finished run can be sealed")
        request = run.get("request") or {}
        log = run.get("run_log") or {}
        kind = _kind(str(request.get("workflow_type", "")))
        outputs = run.get("outputs") or {}
        folder = self.run_dir or _folder_of(outputs)
        context, containers = self._local_facts(
            kind, folder, str(request.get("workflow_url") or "")
        )
        context.run_state = FINISHED_STATES[state]
        context.exit_code = log.get("exit_code")
        context.platform = SoftwareInfo(name="Ferrum", version=self._version())
        self._add_data(context)
        self._add_workflow(context, request, kind, outputs)
        if folder is None:
            self._add_listed_outputs(context, outputs)
        self._compare(context)
        context.parameters = {
            **context.parameters,
            "wes_run_id": self.run_id,
            "wes_state": state,
            "ferrum_url": clean_url(self.client.base_url),
            "workflow_type": request.get("workflow_type"),
            "workflow_type_version": request.get("workflow_type_version"),
        }
        if isinstance(run.get("tags"), dict) and run["tags"]:
            context.parameters["tags"] = clean_value(run["tags"])
        start = parse_time(log.get("start_time"))
        if start is None:
            raise FerrumError(f"run {self.run_id} has no start time")
        return FerrumRun(context, containers, start, parse_time(log.get("end_time")))

    def _version(self) -> str | None:
        info = self.client.get("/ga4gh/wes/v1/service-info", optional=True) or {}
        version = info.get("version")
        return str(version) if version else None

    def _local_facts(
        self, kind: str, folder: Path | None, workflow_url: str
    ) -> tuple[RunContext, list[ContainerRecord]]:
        parser: MiniwdlRunParser | NextflowRunParser | SnakemakeRunParser | None = None
        if folder is not None:
            other: CromwellRunParser | CwltoolRunParser | None = None
            if kind == "WDL" and (folder / METADATA).is_file():
                other = CromwellRunParser(folder)
            elif kind == "CWL" and (folder / "stderr.txt").is_file():
                other = CwltoolRunParser(folder)
            if other is not None:
                return other.build_run_context(workflow_url), other.get_containers()
            if kind == "WDL" and (folder / "miniwdl").is_dir():
                parser = MiniwdlRunParser(folder / "miniwdl")
            elif kind == "NFL":
                parser = NextflowRunParser(folder, _results_in(folder))
            elif kind == "SMK":
                parser = SnakemakeRunParser(folder, _results_in(folder))
        if parser is not None:
            return parser.build_run_context(), parser.get_containers()
        here = folder or Path(".")
        context = RunContext(
            pipeline_name="unknown-pipeline",
            executor=_EXECUTORS.get(kind, "unknown"),
            work_dir=here,
            output_dir=here,
        )
        reason = (
            "The run's folder cannot be read from here."
            if folder is None
            else f"HELIOS does not read the folder of this engine ({kind or 'unknown'})."
        )
        context.add_gap("engine", f"The version of the engine is not known. {reason}")
        context.add_gap("software", f"The containers are not known. {reason}")
        return context, []

    def _add_data(self, context: RunContext) -> None:
        answer = self.client.get(
            f"/api/v1/wes/runs/{quote(self.run_id, safe='')}/provenance", optional=True
        )
        if answer is None:
            context.add_gap("origin", "This Ferrum keeps no origin graph (it needs Postgres).")
            return
        # The engine saw these as links into Ferrum. The graph names them better.
        own = f"{clean_url(self.client.base_url)}/api/v1/drs/objects/"
        context.reported_inputs = [
            item for item in context.reported_inputs if not _is_object_link(item.id, own)
        ]
        graph = answer.get("graph") or {}
        for edge in graph.get("edges") or []:
            if edge.get("edge_type") == "input" and edge.get("to_id") == self.run_id:
                context.reported_inputs.append(self._object(str(edge.get("from_id"))))
            elif edge.get("edge_type") == "output" and edge.get("from_id") == self.run_id:
                context.reported_outputs.append(self._object(str(edge.get("to_id"))))

    def _object(self, object_id: str) -> ReportedFile:
        found = self.client.get(f"/ga4gh/drs/v1/objects/{quote(object_id, safe='')}", optional=True)
        data = found or {}
        checksums = {
            str(item.get("type", "")).lower(): str(item.get("checksum", ""))
            for item in data.get("checksums") or []
            if item.get("checksum")
        }
        size = data.get("size")
        return ReportedFile(
            id=str(data.get("self_uri") or object_id),
            name=data.get("name"),
            size_bytes=size if isinstance(size, int) else None,
            checksums=checksums,
            reported_by="Ferrum",
        )

    def _add_workflow(
        self, context: RunContext, request: dict[str, Any], kind: str, outputs: dict[str, Any]
    ) -> None:
        url = str(request.get("workflow_url") or "")
        known = context.workflow or WorkflowInfo()
        files = list(known.files)
        if self.workflow_file is not None:
            files = [_measured(self.workflow_file, str(self.workflow_file))]
        elif not files:
            files = self._listed_workflow_files(kind, outputs)
        name = Path(unquote(urlsplit(url).path)).name
        main = known.main_file or next(
            (file.path for file in files if Path(file.path).name == name), None
        )
        context.workflow = known.model_copy(
            update={
                "source": clean_url(url) or known.source,
                "files": files,
                "main_file": main,
                "name": known.name or name or None,
            }
        )
        if context.pipeline_name == "unknown-pipeline" and name:
            context.pipeline_name = name

    def _listed_workflow_files(self, kind: str, outputs: dict[str, Any]) -> list[FileHash]:
        """The engine's copy of the workflow, fetched through Ferrum."""
        found = []
        for item in _listed(outputs):
            if not str(item.get("name", "")).endswith(_SUFFIXES.get(kind, ("\0",))):
                continue
            content = self._fetch(item)
            if content is not None:
                found.append(content)
        return found

    def _fetch(self, item: dict[str, Any]) -> FileHash | None:
        file_id = quote(str(item.get("file_id", "")), safe="")
        content = self.client.get_text(
            f"/api/v1/wes/runs/{quote(self.run_id, safe='')}/outputs/files/{file_id}"
        )
        if content is None:
            return None
        with tempfile.TemporaryDirectory() as folder:
            copy = Path(folder) / "copy"
            copy.write_bytes(content)
            return _measured(copy, str(item.get("path") or item.get("name")))

    def _add_listed_outputs(self, context: RunContext, outputs: dict[str, Any]) -> None:
        """Without the folder, the result list is fetched. It names values and result files."""
        listing = next(
            (
                item
                for item in _listed(outputs)
                if item.get("path") in ("miniwdl/outputs.json", "outputs.json")
            ),
            None,
        )
        measured = self._fetch(listing) if listing else None
        if measured is None:
            return
        context.fetched_outputs.append(measured)
        context.add_gap(
            "result files",
            "Only the list of results was read, not the result files. The run's folder cannot"
            " be read from here.",
        )

    def _compare(self, context: RunContext) -> None:
        """Did the engine read what Ferrum has registered?"""
        if not context.inputs or any(gap.what == "fetched files" for gap in context.gaps):
            return
        sizes = {path.stat().st_size for path in context.inputs if path.is_file()}
        hashes: set[str] | None = None
        for item in context.reported_inputs:
            wanted = item.checksums.get("sha-256") or item.checksums.get("sha256")
            if not wanted or item.size_bytes is None:
                continue
            if item.size_bytes in sizes:
                if hashes is None:
                    hashes = {sha256_file(path) for path in context.inputs if path.is_file()}
                if wanted.lower() in hashes:
                    continue
            context.add_gap(
                "integrity",
                f"None of the files that the engine read has the checksum that Ferrum reports"
                f" for {item.name or item.id}.",
            )


def _is_object_link(address: str, own: str) -> bool:
    """A link to an object's bytes here, also if Ferrum calls itself by another host name."""
    return address.startswith(own) or bool(
        re.fullmatch(r"https?://[^/]+/api/v1/drs/objects/[^/]+/stream(/.*)?", address)
    )


def _measured(path: Path, shown_as: str) -> FileHash:
    return FileHash(path=shown_as, sha256=sha256_file(path), size_bytes=path.stat().st_size)


def _listed(outputs: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        item
        for key in ("output_files", "artifact_files", "log_files")
        for item in outputs.get(key) or []
        if isinstance(item, dict)
    ]


def _folder_of(outputs: dict[str, Any]) -> Path | None:
    """The run's folder, if Ferrum names it and it is on this machine."""
    for item in _listed(outputs):
        location, path = str(item.get("location", "")), str(item.get("path", ""))
        if not location.startswith("file://") or not path:
            continue
        full = unquote(urlsplit(location).path)
        if full.endswith(f"/{path}"):
            folder = Path(full[: -len(path) - 1])
            return folder if folder.is_dir() else None
    return None


def _results_in(folder: Path) -> Path:
    return next(
        (folder / name for name in ("results", "output", "outputs") if (folder / name).is_dir()),
        folder,
    )
