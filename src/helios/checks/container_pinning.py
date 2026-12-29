"""Container pinning check for Nextflow and Snakemake workflows."""

from __future__ import annotations

import os
import re
from pathlib import Path

from helios.checks.base import BaseCheck
from helios.core.audit_record import CheckResult
from helios.core.run_context import RunContext
from helios.integrations.containers import is_digest_pinned

# Matches container = '...', container: '...', and native Nextflow container '...'.
CONTAINER_REGEX = re.compile(
    r"container\s*(?:=\s*|:\s+)?['\"]([^'\"]+)['\"]",
    flags=re.IGNORECASE,
)


class ContainerPinningCheck(BaseCheck):
    """Ensure workflow container references are fully pinned."""

    check_id = "SEC-CONTAINER-001"
    name = "Container Pinning"
    description = "Container references must avoid floating tags."
    severity = "warning"
    standards = ["ISO15189:2022-5.6", "GA4GH-TRS-2.0"]

    def run(self, context: RunContext) -> CheckResult:
        """Scan workflow definitions for unsafe container references."""
        root = context.project_dir or context.work_dir
        found: list[str] = list(context.container_refs)
        for path in self._discover_candidate_files(root, context.work_dir):
            content = path.read_text(encoding="utf-8")
            found.extend(CONTAINER_REGEX.findall(content))

        unique = list(dict.fromkeys(found))
        failures: list[str] = []
        warnings: list[str] = []
        digest_required = bool(
            self.settings.checks.container_digest_required if self.settings else True
        )

        for ref in unique:
            if is_digest_pinned(ref):
                continue
            # A tag, but not :latest and not a broken digest, is the weaker form of pinning.
            if ":" in ref and "@" not in ref and not ref.endswith(":latest"):
                warnings.append(ref)
            else:
                failures.append(ref)

        if digest_required:
            failures.extend(warnings)
            warnings = []

        if not unique:
            required = bool(self.settings.checks.containers_required if self.settings else False)
            return CheckResult(
                check_id=self.check_id,
                status="fail" if required else "skip",
                message="No container definitions found; cannot attest pinning.",
                evidence={"containers_scanned": "0"},
            )
        if failures:
            failure_list = ", ".join(sorted(set(failures)))
            return CheckResult(
                check_id=self.check_id,
                status="fail",
                message=f"Found floating or unpinned containers: {failure_list}",
                evidence={"containers_scanned": str(len(unique))},
            )
        if warnings:
            warning_list = ", ".join(sorted(set(warnings)))
            return CheckResult(
                check_id=self.check_id,
                status="warn",
                message=f"Containers have tags but no digest pinning: {warning_list}",
                evidence={"containers_scanned": str(len(unique))},
            )
        return CheckResult(
            check_id=self.check_id,
            status="pass",
            message="All container definitions are pinned.",
            evidence={"containers_scanned": str(len(unique))},
        )

    def _discover_candidate_files(self, root: Path, work_dir: Path) -> list[Path]:
        """Find pipeline source files at any depth, without task scratch and hidden trees."""
        scratch = {root / "work", work_dir} - {root}
        files: list[Path] = []
        for folder, subfolders, names in os.walk(root):
            here = Path(folder)
            subfolders[:] = sorted(
                name
                for name in subfolders
                if not name.startswith(".") and here / name not in scratch
            )
            files.extend(
                here / name
                for name in sorted(names)
                if name == "Snakefile" or Path(name).suffix in {".nf", ".smk", ".config"}
            )
        return files
