"""The seal covers the whole file, and reports of HELIOS 0.1.x stay checkable."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from helios.cli import app
from helios.core.audit_record import AuditRecord, read_report, report_seal_holds
from helios.core.signer import generate_keypair, sign_record
from helios.core.storage import AuditStorage

runner = CliRunner()
OLD = Path(__file__).parent / "fixtures" / "report-1.1"


@pytest.fixture()
def sealed(tmp_path: Path) -> tuple[dict, Path]:
    keys = tmp_path / "keys"
    generate_keypair(base_dir=keys, allow_unencrypted=True)
    record = AuditRecord(pipeline_name="p", run_state="complete", parameters={"x": 1.5, "ü": None})
    return json.loads(sign_record(record, keys / "helios.key").to_json()), keys


def holds(payload: dict, keys: Path) -> bool:
    record, raw = read_report(json.dumps(payload))
    return report_seal_holds(record, raw, keys)


def test_time_of_signing_and_version_are_under_the_seal(sealed) -> None:
    payload, keys = sealed
    assert holds(payload, keys)
    assert payload["signed_at"] == payload["signature"]["signed_at"]
    assert payload["helios_version"]


@pytest.mark.parametrize(
    ("where", "name", "value"),
    [
        ((), "signed_at", "2020-01-01T00:00:00Z"),
        (("signature",), "signed_at", "2020-01-01T00:00:00Z"),
        (("signature",), "public_key_pem", "-----BEGIN PUBLIC KEY-----\nAAAA\n"),
        (("signature",), "approved_by", "Dr. X"),
        ((), "approved_by", "Dr. X"),
        ((), "run_state", "failed"),
        ((), "schema_version", "1.1"),
        ((), "gaps", [{"what": "inputs", "detail": "x"}]),
    ],
)
def test_nothing_can_be_changed_or_added(sealed, where, name, value) -> None:
    payload, keys = sealed
    target = payload
    for step in where:
        target = target[step]
    target[name] = value
    assert not holds(payload, keys)


def test_a_name_that_occurs_twice_is_no_report(sealed, tmp_path: Path) -> None:
    payload, keys = sealed
    text = json.dumps(payload).replace('{"', '{"pipeline_name": "other", "', 1)
    with pytest.raises(ValueError, match="twice"):
        read_report(text)
    report = tmp_path / "r.json"
    report.write_text(text, encoding="utf-8")
    assert runner.invoke(app, ["verify", str(report), "--keys", str(keys)]).exit_code == 2


def test_a_report_of_0_1_4_is_still_accepted() -> None:
    """Made with the published 0.1.4, not by this test."""
    result = runner.invoke(app, ["verify", str(OLD / "report.json"), "--keys", str(OLD)])
    said = " ".join(result.output.split())
    assert result.exit_code == 0, said
    assert "does not protect the time of signing" in said


def test_a_line_added_to_an_old_report_is_noticed() -> None:
    payload = json.loads((OLD / "report.json").read_text(encoding="utf-8"))
    assert holds(payload, OLD)
    assert not holds({**payload, "approved_by": "Dr. X"}, OLD)
    # 0.1.x itself put this one beside the seal.
    assert holds({**payload, "ai_act_art11_fragment": {}}, OLD)


def test_an_old_report_survives_the_database(tmp_path: Path) -> None:
    record, raw = read_report((OLD / "report.json").read_text(encoding="utf-8"))
    storage = AuditStorage(f"sqlite:///{tmp_path / 'h.db'}")
    storage.save_record(record)
    again = storage.get_record(record.run_id)
    assert again is not None and again.verify_signature(OLD)
    assert again.model_dump(mode="json") == raw


def test_verify_compares_files_on_request(tmp_path: Path) -> None:
    keys = tmp_path / "keys"
    generate_keypair(base_dir=keys, allow_unencrypted=True)
    data = tmp_path / "in.txt"
    data.write_text("one", encoding="utf-8")
    from helios.core.persist import hash_files

    record = AuditRecord(pipeline_name="p", run_state="complete", input_files=hash_files([data]))
    report = tmp_path / "r.json"
    report.write_text(sign_record(record, keys / "helios.key").to_json(), encoding="utf-8")
    command = ["verify", str(report), "--keys", str(keys), "--files"]
    assert runner.invoke(app, command).exit_code == 0
    data.write_text("two", encoding="utf-8")
    changed = runner.invoke(app, command)
    assert changed.exit_code == 1 and "1 changed" in changed.output
