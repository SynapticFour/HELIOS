"""Reference genome check for GRCh38/hg38 validation."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pysam

from helios.checks.base import BaseCheck
from helios.core.audit_record import CheckResult
from helios.core.run_context import RunContext


@dataclass(frozen=True)
class _Contig:
    length: int
    md5: frozenset[str]


# GRCh38 circulates with two MD5s per contig: one from the NCBI/Broad files, one from
# the UCSC/Ensembl files.
_ASSEMBLIES: dict[str, dict[str, _Contig]] = {
    "GRCh38": {
        "chr1": _Contig(
            248956422,
            frozenset({"6aef897c3d6ff0c78aff06ac189178dd", "2648ae1bacce4ec4b6cf337dcae37816"}),
        ),
        "chr22": _Contig(
            50818468,
            frozenset({"ac37ec46683600f808cdd41eac1d55cd", "221733a2a15e2de66d33e73d126c5109"}),
        ),
    },
    "GRCh37": {
        "chr1": _Contig(249250621, frozenset({"1b22b98cdeb4a9304cb5d48026a85128"})),
        "chr22": _Contig(51304566, frozenset({"a718acaa6135fdca8357d5bfe94211dd"})),
    },
}
_ASSEMBLY_NAMES = {"grch38": "GRCh38", "hg38": "GRCh38", "grch37": "GRCh37", "hg19": "GRCh37"}


class ReferenceGenomeCheck(BaseCheck):
    """Compare chr1 and chr22 in every BAM/CRAM header with the required assembly.

    Only the sequence MD5 (``M5``) proves an assembly. File names and URLs do not.
    """

    check_id = "GA4GH-REF-001"
    name = "Reference Genome Validation"
    description = "Verify run uses GRCh38/hg38 reference."
    severity = "error"
    standards = ["ISO15189:2022-5.3", "GA4GH-VRS-1.3"]

    def run(self, context: RunContext) -> CheckResult:
        """Run reference genome check over BAM/CRAM artifacts."""
        bam_like = [
            path for path in context.artifacts if path.suffix in {".bam", ".cram", ".header"}
        ]
        if not bam_like:
            return self._fail("No BAM/CRAM artifact found for reference validation.", {})

        required = self.settings.checks.reference_genome_required if self.settings else "GRCh38"
        assembly = _ASSEMBLY_NAMES.get(required.lower())
        if assembly is None:
            return self._fail(
                f"No known contig MD5s for required assembly {required}.",
                {"required_assembly": required},
            )

        evidence: dict[str, object] = {
            "artifact": str(bam_like[0]),
            "artifacts_checked": len(bam_like),
            "required_assembly": required,
        }
        for path in bam_like:
            contigs = self._contigs(self._read_header(path))
            measured = {
                f"measured_md5_{name}": entry.get("M5", "").lower()
                for name, entry in contigs.items()
            }
            problem = _mismatch(contigs, assembly)
            if problem is not None:
                return self._fail(
                    f"{path.name}: {problem}", {**evidence, **measured, "artifact": str(path)}
                )
            if path == bam_like[0]:
                evidence |= measured
                evidence["header_source_match"] = next(
                    (entry["UR"] for entry in contigs.values() if entry.get("UR")), ""
                )
        evidence["assembly"] = assembly
        return CheckResult(
            check_id=self.check_id,
            status="pass",
            message=f"chr1/chr22 MD5s match {assembly} in {len(bam_like)} file(s).",
            evidence=evidence,
        )

    def _fail(self, message: str, evidence: dict[str, object]) -> CheckResult:
        return CheckResult(
            check_id=self.check_id, status="fail", message=message, evidence=evidence
        )

    @staticmethod
    def _contigs(header: dict[str, list[dict[str, str]]]) -> dict[str, dict[str, str]]:
        """Return the chr1 and chr22 entries, whichever naming the file uses."""
        found: dict[str, dict[str, str]] = {}
        for entry in header.get("SQ", []):
            name = "chr" + str(entry.get("SN", "")).removeprefix("chr")
            if name in {"chr1", "chr22"}:
                found[name] = {key: str(value) for key, value in entry.items()}
        return found

    def _read_header(self, path: Path) -> dict[str, list[dict[str, str]]]:
        if path.suffix == ".header":
            header: dict[str, list[dict[str, str]]] = {"SQ": []}
            for line in path.read_text(encoding="utf-8").splitlines():
                if not line.startswith("@SQ"):
                    continue
                fields = line.split("\t")[1:]
                parsed: dict[str, str] = {}
                for field in fields:
                    if ":" in field:
                        key, value = field.split(":", 1)
                        parsed[key] = value
                header["SQ"].append(parsed)
            return header

        with pysam.AlignmentFile(str(path), "rb") as alignment:
            return alignment.header.to_dict()


def _mismatch(contigs: dict[str, dict[str, str]], assembly: str) -> str | None:
    """Return why the header does not prove ``assembly``, or None if it does."""
    expected = _ASSEMBLIES[assembly]
    for name, entry in contigs.items():
        md5 = entry.get("M5", "").lower()
        length = entry.get("LN", "")
        for other, known in _ASSEMBLIES.items():
            if other != assembly and (md5 in known[name].md5 or length == str(known[name].length)):
                return f"{name} is from {other}, required is {assembly}."
        if md5 and md5 not in expected[name].md5:
            return f"{name} MD5 {md5} is not a known {assembly} sequence."
        if length and length != str(expected[name].length):
            return f"{name} length {length} does not match {assembly}."
    if not any(entry.get("M5") for entry in contigs.values()):
        return (
            f"{assembly} not proven, the header has no M5 for chr1 or chr22 "
            "(add it with `samtools dict` and `samtools reheader`)."
        )
    return None
