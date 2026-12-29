"""Immutable audit record models and cryptographic verification utilities."""

from __future__ import annotations

import base64
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, SerializerFunctionWrapHandler, model_serializer

from helios.core.signature import (
    AuditSignature,
    embedded_key_matches,
    verify_signature_bytes,
)

SCHEMA_VERSION = "2.0"
# Fields that schema 1.x did not have. They stay out of such a record, or its seal would break.
_SCHEMA_2_FIELDS = (
    "run_state",
    "exit_code",
    "workflow",
    "engine",
    "platform",
    "configuration_files",
    "reported_inputs",
    "reported_outputs",
    "gaps",
    "helios_version",
    "signed_at",
)
# 0.1.x wrote this beside the sealed fields, into the same file. It was never covered.
UNSEALED_IN_SCHEMA_1 = "ai_act_art11_fragment"

Executor = Literal["nextflow", "snakemake", "miniwdl", "cromwell", "cwl", "unknown"]
RunState = Literal["complete", "failed", "unknown"]


class FileHash(BaseModel):
    """A file identity tuple used in audit records."""

    path: str
    sha256: str
    size_bytes: int


class ReportedFile(BaseModel):
    """A file whose checksum comes from the platform that keeps it, not from HELIOS."""

    id: str
    name: str | None = None
    size_bytes: int | None = None
    # As the platform names them, e.g. {"sha-256": "..."}. Empty: the platform had none.
    checksums: dict[str, str] = Field(default_factory=dict)
    reported_by: str


class SoftwareInfo(BaseModel):
    """A program and its version."""

    name: str
    version: str | None = None


class WorkflowInfo(BaseModel):
    """Which workflow ran."""

    name: str | None = None
    version: str | None = None
    source: str | None = None
    commit: str | None = None
    # True: files differed from that commit. None: not known.
    modified: bool | None = None
    main_file: str | None = None
    files: list[FileHash] = Field(default_factory=list)


class Gap(BaseModel):
    """Something a reader would need and this record does not say."""

    what: str
    detail: str


class ContainerRecord(BaseModel):
    """Container provenance attached to a pipeline run."""

    name: str
    tag: str
    digest: str | None = None
    pinned: bool


class CheckResult(BaseModel):
    """Result emitted by a compliance check."""

    check_id: str
    status: Literal["pass", "warn", "fail", "skip", "info"]
    message: str
    # Any is used for structured evidence payloads (lists/histograms/objects).
    evidence: dict[str, Any] = Field(default_factory=dict)


class ReferenceGenomeInfo(BaseModel):
    """Reference assembly metadata associated with a run."""

    assembly: str
    source_url: str
    # Only filled when a real SHA-256 of the reference FASTA is known.
    sha256: str = ""
    # Contig MD5 values copied from BAM/CRAM @SQ M5 fields (SAM spec), not SHA-256.
    contig_md5: dict[str, str] = Field(default_factory=dict)


class AuditRecord(BaseModel):
    """Central immutable audit artifact for a single pipeline run."""

    model_config = ConfigDict(frozen=True)

    run_id: UUID = Field(default_factory=uuid4)
    pipeline_name: str
    pipeline_version: str | None = None
    executor: Executor = "unknown"
    start_time: datetime = Field(default_factory=lambda: datetime.now(UTC))
    end_time: datetime | None = None
    input_files: list[FileHash] = Field(default_factory=list)
    output_files: list[FileHash] = Field(default_factory=list)
    containers: list[ContainerRecord] = Field(default_factory=list)
    parameters: dict[str, Any] = Field(default_factory=dict)  # Any for heterogeneous user params.
    checks: list[CheckResult] = Field(default_factory=list)
    reference_genome: ReferenceGenomeInfo | None = None
    signature: AuditSignature | None = None
    schema_version: str = SCHEMA_VERSION
    work_dir: str | None = None
    output_dir: str | None = None
    run_state: RunState = "unknown"
    exit_code: int | None = None
    workflow: WorkflowInfo | None = None
    engine: SoftwareInfo | None = None
    # The service that ran the workflow, e.g. Ferrum. None: started directly.
    platform: SoftwareInfo | None = None
    # Logs, traces and settings of the engine. In schema 1.x they stood among the inputs.
    configuration_files: list[FileHash] = Field(default_factory=list)
    reported_inputs: list[ReportedFile] = Field(default_factory=list)
    reported_outputs: list[ReportedFile] = Field(default_factory=list)
    gaps: list[Gap] = Field(default_factory=list)
    helios_version: str | None = None
    # Set when the record is sealed, and covered by the seal.
    signed_at: datetime | None = None

    @property
    def is_schema_1(self) -> bool:
        """Written by HELIOS 0.1.x."""
        return self.schema_version.startswith("1.")

    @model_serializer(mode="wrap")
    def _keep_schema_1_as_it_was(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        payload: dict[str, Any] = handler(self)
        if self.is_schema_1:
            for name in _SCHEMA_2_FIELDS:
                payload.pop(name, None)
        return payload

    def canonical_json(self) -> str:
        """Return canonical JSON payload used for signing."""
        return canonical_payload(self.model_dump(mode="json"))

    def to_json(self) -> str:
        """Serialize the full record as indented JSON."""
        return self.model_dump_json(indent=2)

    def verify_signature(self, trusted_keys_dir: Path | None = None) -> bool:
        """Verify attached signature against the operator trust store."""
        return self._seal_holds(self.canonical_json(), trusted_keys_dir)

    def _seal_holds(self, payload: str, trusted_keys_dir: Path | None) -> bool:
        if self.signature is None:
            return False
        # What is shown beside the seal has to agree with what the seal covers.
        if not self.is_schema_1 and (
            self.signed_at is None
            or self.signature.signed_at != self.signed_at
            or not embedded_key_matches(self.signature)
        ):
            return False
        try:
            signature = base64.b64decode(self.signature.signature_b64, validate=True)
        except ValueError:
            return False
        return verify_signature_bytes(
            fingerprint=self.signature.public_key_fingerprint,
            payload=payload.encode("utf-8"),
            signature=signature,
            trusted_keys_dir=trusted_keys_dir,
        )


def canonical_payload(payload: dict[str, Any]) -> str:
    """The text that is signed: the whole record, with ``signature`` set to null."""
    return json.dumps({**payload, "signature": None}, sort_keys=True, separators=(",", ":"))


def _no_repeated_names(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("a name occurs twice in the same object")
    return result


def read_report(text: str | bytes) -> tuple[AuditRecord, dict[str, Any]]:
    """Parse a report file into the record and its raw content.

    Raises ``ValueError`` (pydantic's ``ValidationError`` included) if it is not a report.
    """
    raw = json.loads(text, object_pairs_hook=_no_repeated_names)
    if not isinstance(raw, dict):
        raise ValueError("not a JSON object")
    return AuditRecord.model_validate(raw), raw


def report_seal_holds(
    record: AuditRecord, raw: dict[str, Any], trusted_keys_dir: Path | None = None
) -> bool:
    """Verify the seal over the file as it is, not over the fields this version knows.

    Parsing drops unknown fields. A seal checked on the parsed record would therefore also
    hold for a file to which somebody had added a line.
    """
    signature = raw.get("signature")
    if not isinstance(signature, dict) or set(signature) - set(AuditSignature.model_fields):
        return False
    sealed = dict(raw)
    if record.is_schema_1:
        sealed.pop(UNSEALED_IN_SCHEMA_1, None)
    return record._seal_holds(canonical_payload(sealed), trusted_keys_dir)
