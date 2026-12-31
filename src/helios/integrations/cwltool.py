"""CWL integration: reads what cwltool printed.

cwltool leaves no log file. Ferrum keeps both streams: ``stderr.txt`` names the version and shows
each step's command with its container, ``stdout.txt`` is the output object.
"""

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
from helios.integrations.sources import (
    clean_url,
    clean_value,
    describe_workflow,
    linked_files,
    local_path,
)

_COLOR = re.compile(r"\x1b\[[0-9;]*m")
_VERSION = re.compile(r"^INFO \S*(?:cwltool|cwl-runner) (\d\S*)$", re.MULTILINE)
# One word on each line: the program, `run`, options that start with a dash, the image.
_RUN = re.compile(
    r"\$ (?:\S*/)?(?:docker|podman|udocker)(?: \\\n +| )run((?: \\\n +-[^\n]*?)*) \\\n +(\S+)"
)
_MOUNT = re.compile(r"--mount=type=bind,source=([^,]+),target=[^,]+,readonly")
_LINK = re.compile(r"""(?:\brun|\$import|\$include|\$mixin)["']?\s*:\s*["']?([^"'\s,}{\[\]#]+)""")


class CwltoolRunParser:
    """Parser for a folder with the two streams and ``params.json``."""

    def __init__(self, run_dir: Path) -> None:
        self.run_dir = run_dir.resolve()
        log = self.run_dir / "stderr.txt"
        text = log.read_text(encoding="utf-8", errors="replace") if log.is_file() else ""
        self.log = _COLOR.sub("", text)

    def _json(self, name: str) -> Any:
        try:
            return json.loads((self.run_dir / name).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def get_containers(self) -> list[ContainerRecord]:
        """Every image that a step was started with. cwltool does not say which digest it had."""
        found: dict[str, ContainerRecord] = {}
        for ref in [m[2] for m in _RUN.finditer(self.log)]:
            name, tag, digest = split_container(ref)
            found[ref] = ContainerRecord(
                name=name, tag=tag, digest=digest, pinned=is_digest_pinned(ref)
            )
        return [found[ref] for ref in sorted(found)]

    def _read(self) -> tuple[list[Path], list[ReportedFile]]:
        """Files that were given and are still there, and addresses of those that are not."""
        files: dict[Path, None] = {}
        remote: dict[str, None] = {}
        for address in _locations(self._json("params.json")):
            path = local_path(address, self.run_dir)
            if path is None:
                remote[clean_url(address)] = None
            else:
                files.update(dict.fromkeys(_below(path)))
        # The steps' commands name defaults too, and the copies of fetched files. What a step got
        # from an earlier step is gone by now.
        for source in _MOUNT.findall(self.log):
            files.update(dict.fromkeys(_below(Path(source))))
        own = self.run_dir / "out"
        kept = sorted(p for p in files if own not in p.parents)
        return kept, [
            ReportedFile(id=url, name=url.rstrip("/").rsplit("/", 1)[-1], reported_by="cwltool")
            for url in sorted(remote)
        ]

    def get_outputs(self) -> list[Path]:
        """The files of the output object, and the object itself."""
        listing = self.run_dir / "stdout.txt"
        outputs = self._json(listing.name)
        if not outputs:
            return []
        found: dict[Path, None] = {listing: None}
        for address in _locations(outputs):
            path = local_path(address, self.run_dir)
            if path is not None:
                found.update(dict.fromkeys(_below(path)))
        return list(found)

    def build_run_context(self, workflow_url: str = "") -> RunContext:
        """Assemble the full context."""
        version = _VERSION.search(self.log)
        containers = self.get_containers()
        inputs, remote = self._read()
        parameters = clean_value(self._json("params.json"))
        address, _, part = workflow_url.partition("#")
        main = local_path(address, self.run_dir) if address else None
        name = part or (Path(address).name if address else "") or "unknown-pipeline"
        context = RunContext(
            pipeline_name=name,
            executor="cwl",
            work_dir=self.run_dir,
            output_dir=self.run_dir,
            parameters=parameters if isinstance(parameters, dict) else {},
            artifacts=self.get_outputs(),
            container_refs=[format_container_ref(c.name, c.tag, c.digest) for c in containers],
            inputs=inputs,
            reported_inputs=remote,
            configuration=[p for p in (self.run_dir / "stderr.txt",) if p.is_file()],
            engine=SoftwareInfo(name="cwltool", version=version[1] if version else None),
        )
        copies = [p for p in inputs if p.name.startswith("tmp")]
        if len(copies) < len(remote):
            context.add_gap(
                "fetched files",
                "Copies of the files that cwltool fetched are not there any more. What the steps"
                " read could not be hashed; their checksums are those that Ferrum reports.",
            )
        if main is not None and main.is_file():
            context.workflow = describe_workflow(
                main.parent, linked_files(main, _LINK), main_file=main, name=name
            )
        return context


def _locations(value: object) -> list[str]:
    """The address of every File and Directory in a CWL object, at any depth."""
    if isinstance(value, list):
        return [text for item in value for text in _locations(item)]
    if not isinstance(value, dict):
        return []
    found = [text for item in value.values() for text in _locations(item)]
    if value.get("class") in ("File", "Directory"):
        where = value.get("location") or value.get("path")
        if isinstance(where, str):
            found.insert(0, where)
    return found


def _below(path: Path) -> list[Path]:
    if path.is_file():
        return [path.resolve()]
    return [p.resolve() for p in path.rglob("*") if p.is_file()] if path.is_dir() else []
