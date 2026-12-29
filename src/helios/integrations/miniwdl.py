"""miniwdl integration: reads the folder that ``miniwdl run`` leaves behind."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from helios.core.audit_record import ContainerRecord, ReportedFile, SoftwareInfo
from helios.core.run_context import RunContext
from helios.integrations.containers import (
    format_container_ref,
    is_digest_pinned,
    split_container,
)
from helios.integrations.sources import clean_url, clean_value, describe_workflow

_VERSION = re.compile(r'miniwdl :: version: "v?([^"]+)"')
# Docker names the digest it used; the other backends name only the image that was asked for.
_DOCKER_IMAGE = re.compile(
    r'docker image :: tag: "([^"]+)"(?:.*?RepoDigest: "[^"@]+@(sha256:\w+)")?'
)
_OTHER_IMAGE = re.compile(r'(?:podman|udocker|singularity) pull :: image: "([^"]+)"')


class MiniwdlRunParser:
    """Parser for one miniwdl run folder."""

    def __init__(self, run_dir: Path) -> None:
        self.run_dir = run_dir.resolve()
        self.log_file = self.run_dir / "workflow.log"

    def _log(self) -> str:
        return self.log_file.read_text(errors="replace") if self.log_file.is_file() else ""

    def _json(self, path: Path) -> dict[str, Any]:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return payload if isinstance(payload, dict) else {}

    def get_containers(self) -> list[ContainerRecord]:
        """Every image that a task of this run used, with its digest if miniwdl names one."""
        found: dict[str, ContainerRecord] = {}
        logs = [
            self._log(),
            *(p.read_text(errors="replace") for p in self.run_dir.rglob("task.log")),
        ]
        for text in logs:
            pairs = [(m[1], m[2]) for m in _DOCKER_IMAGE.finditer(text)]
            pairs += [(m[1], None) for m in _OTHER_IMAGE.finditer(text)]
            for ref, used in pairs:
                name, tag, digest = split_container(ref)
                digest = digest or used
                full = format_container_ref(name, tag, digest)
                found[full] = ContainerRecord(
                    name=name, tag=tag, digest=digest, pinned=is_digest_pinned(full)
                )
        return [found[ref] for ref in sorted(found)]

    def get_inputs(self) -> list[Path]:
        """Files that a call read and that no call of this run wrote.

        The calls name them, not the workflow: a default such as a reference database is
        nowhere else.
        """
        found: dict[Path, None] = {}
        fetched = self._downloads()
        for text in self._named_by_calls():
            path = fetched.get(text) or Path(text)
            if not path.is_absolute() or not path.exists():
                continue
            real = path.resolve()
            inside = real.relative_to(self.run_dir) if self.run_dir in real.parents else None
            if inside is not None and inside.parts[0] != "download":
                continue  # written by a call of this run
            files = [real] if real.is_file() else [p for p in real.rglob("*") if p.is_file()]
            found.update(dict.fromkeys(files))
        return sorted(found)

    def get_remote_inputs(self) -> list[ReportedFile]:
        """Addresses that a call read and of which no copy is left in the run's folder.

        With miniwdl's download cache that is the rule.
        """
        fetched = self._downloads()
        remote = {
            clean_url(text)
            for text in self._named_by_calls()
            if re.match(r"[a-z][a-z0-9]*://", text) and text not in fetched
        }
        return [
            ReportedFile(id=url, name=url.rstrip("/").rsplit("/", 1)[-1], reported_by="miniwdl")
            for url in sorted(remote)
        ]

    def _named_by_calls(self) -> list[str]:
        """Every text in the inputs of the workflow and of its calls."""
        found: dict[str, None] = {}
        for listing in sorted(self.run_dir.rglob("inputs.json")):
            parts = listing.relative_to(self.run_dir).parts
            if "work" not in parts and parts[0] != "download":
                found.update(dict.fromkeys(_strings(self._json(listing))))
        return list(found)

    def _downloads(self) -> dict[str, Path]:
        """Address and local copy of each file that miniwdl fetched for this run."""
        found: dict[str, Path] = {}
        for folder in (self.run_dir / "download").glob("*"):
            addresses = [t for t in _strings(self._json(folder / "inputs.json")) if "://" in t]
            copies = [Path(t) for t in _strings(self._json(folder / "outputs.json"))]
            if len(addresses) == 1 and len(copies) == 1 and copies[0].exists():
                found[addresses[0]] = copies[0]
        return found

    def get_outputs(self) -> list[Path]:
        """The result files that ``outputs.json`` names, and that file itself."""
        listing = self.run_dir / "outputs.json"
        if not listing.is_file():
            return []
        found: dict[Path, None] = {listing: None}
        for text in _strings(self._json(listing)):
            path = Path(text)
            if not path.is_absolute() or not path.exists():
                continue
            files = [path] if path.is_file() else [p for p in path.rglob("*") if p.is_file()]
            found.update(dict.fromkeys(files))
        return list(found)

    def build_run_context(self) -> RunContext:
        """Assemble the full context."""
        log = self._log()
        version = _VERSION.search(log)
        started = re.search(r'workflow start :: name: "([^"]+)", source: "([^"]+)"', log)
        sources = sorted((self.run_dir / "wdl").rglob("*.wdl"))
        main = next(
            (p for p in sources if started and p.name == Path(started[2]).name),
            sources[0] if len(sources) == 1 else None,
        )
        containers = self.get_containers()
        context = RunContext(
            pipeline_name=started[1] if started else "unknown-pipeline",
            executor="miniwdl",
            work_dir=self.run_dir,
            output_dir=self.run_dir,
            parameters=dict(_as_dict(clean_value(self._json(self.run_dir / "inputs.json")))),
            artifacts=self.get_outputs(),
            container_refs=[format_container_ref(c.name, c.tag, c.digest) for c in containers],
            inputs=self.get_inputs(),
            reported_inputs=self.get_remote_inputs(),
            configuration=[p for p in (self.log_file,) if p.is_file()],
            engine=SoftwareInfo(name="miniwdl", version=version[1] if version else None),
        )
        if sources:
            context.workflow = describe_workflow(
                self.run_dir / "wdl", sources, main_file=main, name=started[1] if started else None
            )
        if (self.run_dir / "outputs.json").is_file():
            context.run_state = "complete"
        elif (self.run_dir / "error.json").is_file():
            context.run_state = "failed"
        return context


def _as_dict(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _strings(value: object) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [text for item in value.values() for text in _strings(item)]
    if isinstance(value, list):
        return [text for item in value for text in _strings(item)]
    return []
