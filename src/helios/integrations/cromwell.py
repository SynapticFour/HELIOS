"""Cromwell integration: reads the file that ``--metadata-output`` writes.

Ferrum asks Cromwell for it from 0.5.23 on. Without it a run folder of Cromwell says nothing about
its version, and its log names no container.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from helios.core.audit_record import ContainerRecord, FileHash, ReportedFile, SoftwareInfo
from helios.core.run_context import RunContext
from helios.integrations.containers import (
    format_container_ref,
    is_digest_pinned,
    split_container,
)
from helios.integrations.sources import (
    clean_url,
    clean_value,
    describe_workflow,
    linked_files,
    local_path,
    strings,
)

METADATA = "cromwell-metadata.json"
_IMPORT = re.compile(r"""^\s*import\s+["']([^"']+)["']""", re.MULTILINE)
_ADDRESS = re.compile(r"[a-z][a-z0-9]*://", re.IGNORECASE)


class CromwellRunParser:
    """Parser for the folder in which ``cromwell run`` was started."""

    def __init__(self, run_dir: Path) -> None:
        self.run_dir = run_dir.resolve()
        try:
            payload = json.loads((self.run_dir / METADATA).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            payload = None
        self.data: dict[str, Any] = payload if isinstance(payload, dict) else {}

    def _calls(self, data: dict[str, Any] | None = None) -> Iterator[dict[str, Any]]:
        """Every call, also those of workflows inside the workflow."""
        for attempts in ((self.data if data is None else data).get("calls") or {}).values():
            for call in attempts:
                inner = call.get("subWorkflowMetadata")
                if isinstance(inner, dict):
                    yield from self._calls(inner)
                else:
                    yield call

    def get_containers(self) -> list[ContainerRecord]:
        """The image of every call, with its digest if Cromwell looked it up."""
        found: dict[str, ContainerRecord] = {}
        for call in self._calls():
            ref = call.get("dockerImageUsed") or (call.get("runtimeAttributes") or {}).get("docker")
            if not isinstance(ref, str) or not ref:
                continue
            name, tag, digest = split_container(ref)
            found[ref] = ContainerRecord(
                name=name, tag=tag, digest=digest, pinned=is_digest_pinned(ref)
            )
        return [found[ref] for ref in sorted(found)]

    def _read(self) -> tuple[list[Path], list[ReportedFile]]:
        """What the calls were given and no call of this run wrote: files, and lost addresses."""
        root = Path(str(self.data.get("workflowRoot") or self.run_dir)).resolve()
        files: dict[Path, None] = {}
        lost: dict[str, None] = {}
        for call in self._calls():
            given = strings(call.get("inputs"))
            addresses = {text for text in given if _ADDRESS.match(text)}
            copies = _fetched(call)
            if len(copies) == len(addresses):
                files.update(dict.fromkeys(copies))
            else:
                lost.update(dict.fromkeys(clean_url(text) for text in addresses))
            for text in given:
                path = Path(text)
                if text in addresses or not path.is_absolute() or not path.exists():
                    continue
                real = path.resolve()
                if root in real.parents:
                    continue
                found = [real] if real.is_file() else [p for p in real.rglob("*") if p.is_file()]
                files.update(dict.fromkeys(found))
        remote = [
            ReportedFile(id=url, name=url.rstrip("/").rsplit("/", 1)[-1], reported_by="Cromwell")
            for url in sorted(lost)
        ]
        return sorted(files), remote

    def get_outputs(self) -> list[Path]:
        """The result files that the workflow names."""
        named = (Path(text) for text in strings(self.data.get("outputs")))
        return list(dict.fromkeys(p for p in named if p.is_absolute() and p.is_file()))

    def build_run_context(self, workflow_url: str = "") -> RunContext:
        """Assemble the full context."""
        events = self.data.get("workflowProcessingEvents") or [{}]
        version = events[-1].get("cromwellVersion")
        name = self.data.get("workflowName")
        containers = self.get_containers()
        inputs, remote = self._read()
        context = RunContext(
            pipeline_name=name or "unknown-pipeline",
            executor="cromwell",
            work_dir=self.run_dir,
            output_dir=self.run_dir,
            parameters=self._parameters(),
            artifacts=self.get_outputs(),
            container_refs=[format_container_ref(c.name, c.tag, c.digest) for c in containers],
            inputs=inputs,
            reported_inputs=remote,
            configuration=[
                p for p in (self.run_dir / METADATA, self.run_dir / "stdout.txt") if p.is_file()
            ],
            engine=SoftwareInfo(name="Cromwell", version=str(version) if version else None),
        )
        self._add_workflow(context, workflow_url, name)
        status = self.data.get("status")
        context.run_state = {"Succeeded": "complete", "Failed": "failed", "Aborted": "failed"}.get(
            str(status), "unknown"
        )  # type: ignore[assignment]
        return context

    def _parameters(self) -> dict[str, Any]:
        value = clean_value(self.data.get("inputs") or {})
        return value if isinstance(value, dict) else {}

    def _add_workflow(self, context: RunContext, workflow_url: str, name: str | None) -> None:
        submitted = self.data.get("submittedFiles") or {}
        address = workflow_url or str(submitted.get("workflowUrl") or "")
        main = local_path(address, self.run_dir)
        if main is not None and main.is_file():
            files = linked_files(main, _IMPORT)
            context.workflow = describe_workflow(main.parent, files, main_file=main, name=name)
            return
        text = submitted.get("workflow")
        if not isinstance(text, str) or not address:
            return
        content = text.encode()
        shown = clean_url(address)
        info = describe_workflow(self.run_dir, [], name=name, source=shown)
        context.workflow = info.model_copy(
            update={
                "main_file": shown,
                "files": [
                    FileHash(
                        path=shown,
                        sha256=hashlib.sha256(content).hexdigest(),
                        size_bytes=len(content),
                    )
                ],
            }
        )
        if _IMPORT.search(text):
            context.add_gap(
                "workflow files",
                "The workflow imports other files. Cromwell fetched them and does not list them.",
            )


def _fetched(call: dict[str, Any]) -> list[Path]:
    """The files that Cromwell fetched for this call. It names each by a number."""
    folder = Path(str(call.get("callRoot") or "")) / "inputs"
    if not folder.is_dir():
        return []
    return sorted(p.resolve() for p in folder.rglob("*") if p.name.isdigit() and p.is_file())
