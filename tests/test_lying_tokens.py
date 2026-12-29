"""Checks must measure the property they name, not find a matching word."""

from __future__ import annotations

import gzip
import json
import time
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from helios.checks import CheckRegistry, overall_status
from helios.checks.clinical_access import ClinicalAccessCheck
from helios.checks.container_pinning import ContainerPinningCheck
from helios.checks.crypt4gh_output import CRYPT4GH_MAGIC, Crypt4GHOutputCheck
from helios.checks.ferrum_wes_outputs import FerrumWesDrsOutputCheck
from helios.checks.mane_transcripts import MANETranscriptCheck
from helios.checks.reference_genome import ReferenceGenomeCheck
from helios.checks.vus_rate import VUSRateCheck
from helios.cli import _run_streaming_command
from helios.config import ChecksConfig, HeliosSettings
from helios.core.audit_record import AuditRecord, CheckResult
from helios.core.run_context import RunContext
from helios.core.signer import generate_keypair, sign_record
from helios.core.storage import AuditStorage
from helios.dashboard.app import create_app
from helios.dashboard.routes import runs
from helios.integrations import nextflow_plugin

GRCH38 = {
    "ncbi": ("6aef897c3d6ff0c78aff06ac189178dd", "ac37ec46683600f808cdd41eac1d55cd"),
    "ucsc": ("2648ae1bacce4ec4b6cf337dcae37816", "221733a2a15e2de66d33e73d126c5109"),
}
GRCH37 = ("1b22b98cdeb4a9304cb5d48026a85128", "a718acaa6135fdca8357d5bfe94211dd")
DIGEST = "sha256:" + "0123456789abcdef" * 4


def _context(tmp_path: Path, **kwargs: object) -> RunContext:
    return RunContext(
        pipeline_name="t", executor="nextflow", work_dir=tmp_path, output_dir=tmp_path, **kwargs
    )


def _header(path: Path, *lines: str) -> Path:
    path.write_text("".join(f"@SQ\t{line}\n" for line in lines), encoding="utf-8")
    return path


@pytest.mark.parametrize("prefix", ["chr", ""])
@pytest.mark.parametrize("source", ["ncbi", "ucsc"])
def test_reference_accepts_both_published_grch38_files(
    tmp_path: Path, source: str, prefix: str
) -> None:
    chr1, chr22 = GRCH38[source]
    header = _header(
        tmp_path / "a.header",
        f"SN:{prefix}1\tLN:248956422\tM5:{chr1}",
        f"SN:{prefix}22\tLN:50818468\tM5:{chr22}",
    )
    result = ReferenceGenomeCheck().run(_context(tmp_path, artifacts=[header]))
    assert result.status == "pass", result.message
    assert result.evidence["measured_md5_chr22"] == chr22


@pytest.mark.parametrize(
    "line",
    [
        # The GRCh37 MD5 of chr22 was listed as GRCh38.
        f"SN:22\tLN:51304566\tM5:{GRCH37[1]}",
        f"SN:chr1\tLN:249250621\tM5:{GRCH37[0]}\tUR:file:/ref/grch38.fa",
        "SN:chr1\tLN:249250621\tUR:file:/ref/grch38.fa",
        f"SN:decoy\tLN:10\tM5:{'a' * 32}\tUR:http://example.org/not-grch38",
        f"SN:decoy\tLN:10\tM5:{GRCH38['ncbi'][0]}",
        f"SN:chr1\tLN:248956422\tM5:{'a' * 32}",
        "SN:chr1\tLN:248956422\tUR:file:/ref/grch38.fa",
    ],
)
def test_reference_is_not_proven_by_words_or_grch37(tmp_path: Path, line: str) -> None:
    header = _header(tmp_path / "a.header", line)
    assert ReferenceGenomeCheck().run(_context(tmp_path, artifacts=[header])).status == "fail"


def test_reference_reads_every_file_and_honours_required_assembly(tmp_path: Path) -> None:
    good = _header(tmp_path / "a.header", f"SN:chr1\tM5:{GRCH38['ncbi'][0]}")
    old = _header(tmp_path / "b.header", f"SN:chr1\tM5:{GRCH37[0]}")
    result = ReferenceGenomeCheck().run(_context(tmp_path, artifacts=[good, old]))
    assert result.status == "fail"
    assert "b.header" in result.message and "GRCh37" in result.message

    settings = HeliosSettings(checks=ChecksConfig(reference_genome_required="hg19"))
    check = ReferenceGenomeCheck(settings=settings)
    assert check.run(_context(tmp_path, artifacts=[old])).status == "pass"
    assert check.run(_context(tmp_path, artifacts=[good])).status == "fail"


def test_nested_drs_input_is_an_input_not_an_output(tmp_path: Path) -> None:
    parameters = {"samples": {"reads": "drs://example/sample"}, "wes_run_id": "r1"}
    plain = tmp_path / "out.vcf.gz"
    plain.write_bytes(b"\x1f\x8b")
    context = _context(tmp_path, parameters=parameters, artifacts=[plain])
    assert FerrumWesDrsOutputCheck().run(context).status == "fail"
    assert Crypt4GHOutputCheck().run(context).status == "fail"

    outputs = _context(tmp_path, parameters={"wes_outputs": ["drs://example/out"]})
    assert FerrumWesDrsOutputCheck().run(outputs).status == "pass"
    assert Crypt4GHOutputCheck().run(outputs).status == "skip"


def test_plain_compressed_output_beside_an_encrypted_one(tmp_path: Path) -> None:
    sealed, plain = tmp_path / "a.bam.c4gh", tmp_path / "b.vcf.gz"
    sealed.write_bytes(CRYPT4GH_MAGIC)
    plain.write_bytes(b"\x1f\x8b")
    result = Crypt4GHOutputCheck().run(_context(tmp_path, artifacts=[sealed, plain]))
    assert result.status == "info"


def test_containers_are_found_below_conf_and_need_a_full_digest(tmp_path: Path) -> None:
    (tmp_path / "nextflow.config").write_text(f"container = 'ubuntu@{DIGEST}'")
    for scratch in ("work/ab", ".nextflow"):
        (tmp_path / scratch).mkdir(parents=True)
        (tmp_path / scratch / "copy.nf").write_text("container 'x:latest'")
    assert ContainerPinningCheck().run(_context(tmp_path)).status == "pass"

    (tmp_path / "conf").mkdir()
    base = tmp_path / "conf" / "base.config"
    for ref in ("ubuntu:latest", "x@sha256:abcd", "x:1@sha256:abcd"):
        base.write_text(f'container = "{ref}"')
        result = ContainerPinningCheck().run(_context(tmp_path))
        assert result.status == "fail" and ref in result.message

    loose = HeliosSettings(checks=ChecksConfig(container_digest_required=False))
    assert ContainerPinningCheck(settings=loose).run(_context(tmp_path)).status == "fail"
    base.write_text('container = "x:1"')
    assert ContainerPinningCheck(settings=loose).run(_context(tmp_path)).status == "warn"


def _vus(tmp_path: Path, *clnsig: str) -> CheckResult:
    vcf = tmp_path / "a.vcf"
    vcf.write_text("".join(f"1\t1\t.\tA\tG\t1\tPASS\tCLNSIG={value}\n" for value in clnsig))
    return VUSRateCheck().run(_context(tmp_path, artifacts=[vcf]))


def test_vus_rate_counts_only_real_classes(tmp_path: Path) -> None:
    conflicting = (
        "Conflicting_interpretations_of_pathogenicity",
        "Conflicting_classifications_of_pathogenicity",
    )
    result = _vus(tmp_path, *conflicting, "not_provided")
    assert result.status == "skip"
    assert result.evidence["excluded"] == {"CONFLICTING": 2, "OTHER": 1}

    result = _vus(
        tmp_path,
        "Uncertain_significance",
        "Pathogenic/Likely_pathogenic|drug_response",
        "Benign/Likely_benign",
        "Pathogenic/Pathogenic,_low_penetrance",
        *["not_provided"] * 20,
    )
    assert result.evidence["histogram"] == {"VUS": 1, "PATHOGENIC": 2, "BENIGN": 1}
    assert result.evidence["vus_percentage"] == 25.0


def test_info_and_skip_are_not_a_result() -> None:
    registry = CheckRegistry()
    info = CheckResult(check_id="GA4GH-CRYPT-001", status="info", message="")
    skip = CheckResult(check_id="GA4GH-WES-DRS-001", status="skip", message="")
    failed = CheckResult(check_id="SEC-CONTAINER-001", status="fail", message="")
    assert registry.compute_score([info, skip]).grade == "N/A"
    assert registry.compute_score([info, failed]).score == 0
    assert overall_status([info, skip]) == "unscored"
    assert overall_status([info, failed]) == "fail"


def _solum(tmp_path: Path, document: dict[str, object]) -> CheckResult:
    path = tmp_path / "x.solum-audit.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    return ClinicalAccessCheck().run(_context(tmp_path, artifacts=[path]))


def test_export_written_by_solum_itself(tmp_path: Path, fixture_dir: Path) -> None:
    """The fixture comes from a Solum 0.1.5 sidecar, so the hash is not our own."""
    text = (fixture_dir / "solum-0.1.5-audit-export.json").read_text(encoding="utf-8")
    result = _solum(tmp_path, json.loads(text))
    assert result.status == "pass", result.message
    assert result.evidence["clinical_event_counts"]["data.read"] == 1

    lying = json.loads(text) | {"record_count": 999}
    result = _solum(tmp_path, lying)
    assert result.status == "fail" and "999" in result.message

    edited = json.loads(text)
    edited["records"][3]["event"]["actor"] = "someone-else"
    assert _solum(tmp_path, edited).status == "fail"


def test_timeout_stops_a_silent_command(tmp_path: Path) -> None:
    started = time.monotonic()
    assert _run_streaming_command(["sleep", "10"], work_dir=tmp_path, timeout=1) == 124
    assert time.monotonic() - started < 4
    assert _run_streaming_command(["sh", "-c", "echo x; exit 3"], work_dir=tmp_path) == 3


def test_key_dir_variable_applies_to_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HELIOS_KEY_DIR", str(tmp_path))
    settings = HeliosSettings()
    assert settings.signing_key == tmp_path / "helios.key"
    assert settings.trusted_keys_dir == tmp_path
    assert HeliosSettings(trusted_keys_dir=Path("/other")).trusted_keys_dir == Path("/other")


def test_broken_key_or_signature_is_not_an_exception(tmp_path: Path) -> None:
    private, _ = generate_keypair(tmp_path, allow_unencrypted=True)
    (tmp_path / "a-broken.pub").write_text("not a key")
    record = sign_record(AuditRecord(pipeline_name="x"), private)
    assert record.verify_signature(tmp_path)
    assert record.signature is not None
    bad = record.signature.model_copy(update={"signature_b64": "%%%"})
    assert not record.model_copy(update={"signature": bad}).verify_signature(tmp_path)


def test_failed_nextflow_run_is_recorded_as_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    saved: list[AuditRecord] = []
    monkeypatch.setattr(
        "helios.integrations.local_run.persist_record",
        lambda record, *a, **k: saved.append(record) or record,
    )
    session = SimpleNamespace(workDir=str(tmp_path), outputDir=str(tmp_path), params={})
    nextflow_plugin.onFlowCreate(session)
    nextflow_plugin.onFlowError(session, RuntimeError("boom"))
    nextflow_plugin.onFlowComplete(session)
    assert [record.run_state for record in saved] == ["failed"]
    assert saved[0].parameters["error"] == "boom"
    assert overall_status(saved[0].checks) == "fail"
    nextflow_plugin.onFlowError(session, RuntimeError("late"))
    nextflow_plugin.onFlowCreate(session)
    nextflow_plugin.onFlowComplete(session)
    assert [record.run_state for record in saved] == ["failed", "complete"]


def test_run_list_says_when_the_scan_stopped_early(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = AuditStorage(f"sqlite:///{tmp_path / 'h.db'}")
    for _ in range(3):
        storage.save_record(AuditRecord(pipeline_name="x"))
    app = create_app(HeliosSettings(audit_db=tmp_path / "h.db", dashboard_api_key="k"))
    with TestClient(app, headers={"X-API-Key": "k"}) as client:
        full = client.get("/api/v1/runs?status=unscored")
        assert len(full.json()) == 3
        assert "x-helios-scan-truncated" not in full.headers
        monkeypatch.setattr(runs, "MAX_SCAN", 2)
        cut = client.get("/api/v1/runs?status=fail")
        assert cut.json() == [] and cut.headers["x-helios-scan-truncated"] == "true"


class _Ncbi:
    """Stands in for httpx.Client and serves one MANE release."""

    name = "MANE.GRCh38.v1.10.summary.txt.gz"
    content = gzip.compress(b"a\tb\tc\td\te\tf\nG\t1\tE\tNM_000001.2\tENST000003.1\tMANE Select\n")
    md5: tuple[int, str] = (404, "")

    def __init__(self, **_: object) -> None: ...
    def __enter__(self) -> _Ncbi:
        return self

    def __exit__(self, *_: object) -> None: ...
    def get(self, url: str) -> httpx.Response:
        request = httpx.Request("GET", url)
        if url.endswith(".md5"):
            return httpx.Response(self.md5[0], text=self.md5[1], request=request)
        if url.endswith(".gz"):
            return httpx.Response(200, content=self.content, request=request)
        return httpx.Response(200, text=f'<a href="{self.name}">', request=request)


def test_mane_download_names_the_exact_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("helios.checks.mane_transcripts.httpx.Client", _Ncbi)
    check = MANETranscriptCheck(cache_dir=tmp_path)
    ids, version, sha256 = check._load_mane_summary()
    assert ids == {"NM_000001", "ENST000003"} and version == "v1.10" and len(sha256) == 64
    (tmp_path / "MANE.GRCh38.v1.9.summary.txt.gz").write_bytes(b"old")
    assert check._load_mane_summary() == (ids, version, sha256)

    for status, text in ((200, "0" * 32 + "  file"), (503, "")):
        monkeypatch.setattr(_Ncbi, "md5", (status, text))
        with pytest.raises((RuntimeError, httpx.HTTPStatusError)):
            check._download_mane_summary()
