"""A report someone receives can be checked without running HELIOS."""

from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from helios.cli import app
from helios.core.audit_record import AuditRecord
from helios.core.signer import generate_keypair, sign_record

runner = CliRunner()


def said(result) -> str:
    """The console wraps lines to the terminal width; the words are what we assert on."""
    return " ".join(result.output.split())


def _signed(tmp_path: Path) -> tuple[AuditRecord, Path]:
    keys = tmp_path / "keys"
    keys.mkdir()
    generate_keypair(base_dir=keys, name="helios", allow_unencrypted=True)
    record = AuditRecord(pipeline_name="cohort-qc", pipeline_version="1.2.0")
    return sign_record(record, keys / "helios.key"), keys


def test_a_valid_report_is_accepted_and_says_what_that_proves(tmp_path: Path) -> None:
    record, keys = _signed(tmp_path)
    report = tmp_path / "report.json"
    report.write_text(record.to_json(), encoding="utf-8")

    result = runner.invoke(app, ["verify", str(report), "--keys", str(keys)])

    assert result.exit_code == 0, result.output
    assert "signature holds" in said(result)
    assert "cohort-qc" in said(result)
    # The honest half: what a held signature does not prove.
    assert "does not prove whose key it is" in said(result)


def test_a_changed_report_is_refused(tmp_path: Path) -> None:
    record, keys = _signed(tmp_path)
    tampered = json.loads(record.to_json())
    tampered["pipeline_name"] = "something-else"
    report = tmp_path / "report.json"
    report.write_text(json.dumps(tampered), encoding="utf-8")

    result = runner.invoke(app, ["verify", str(report), "--keys", str(keys)])

    assert result.exit_code == 1
    assert "does not hold" in said(result)


def test_a_key_the_reader_does_not_trust_is_refused(tmp_path: Path) -> None:
    record, _ = _signed(tmp_path)
    report = tmp_path / "report.json"
    report.write_text(record.to_json(), encoding="utf-8")
    stranger = tmp_path / "other-keys"
    stranger.mkdir()
    generate_keypair(base_dir=stranger, name="helios", allow_unencrypted=True)

    result = runner.invoke(app, ["verify", str(report), "--keys", str(stranger)])

    assert result.exit_code == 1
    assert "not among the keys" in said(result)


def test_an_unsigned_report_says_there_is_nothing_to_check(tmp_path: Path) -> None:
    report = tmp_path / "report.json"
    report.write_text(AuditRecord(pipeline_name="p").to_json(), encoding="utf-8")
    keys = tmp_path / "keys"
    keys.mkdir()

    result = runner.invoke(app, ["verify", str(report), "--keys", str(keys)])

    assert result.exit_code == 1
    assert "no signature" in said(result)


def test_a_file_that_is_not_a_report_is_told_apart_from_a_bad_signature(tmp_path: Path) -> None:
    report = tmp_path / "notes.json"
    report.write_text('{"hello": "world"}', encoding="utf-8")
    keys = tmp_path / "keys"
    keys.mkdir()

    result = runner.invoke(app, ["verify", str(report), "--keys", str(keys)])

    assert result.exit_code == 2
    assert "not a HELIOS report" in said(result)
