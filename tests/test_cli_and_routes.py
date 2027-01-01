"""Coverage-focused tests for CLI helpers and run routes."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient
from typer.testing import CliRunner

from helios.cli import _run_streaming_command, app
from helios.config import DashboardConfig, HeliosSettings
from helios.core.audit_record import AuditRecord, CheckResult
from helios.dashboard.app import create_app


def test_cli_config_commands(tmp_path: Path, monkeypatch) -> None:
    cfg = tmp_path / "helios.toml"
    cfg.write_text(
        "[helios]\n"
        f'audit_db = "{tmp_path / "audit.db"}"\n'
        f'signing_key = "{tmp_path / "signing.key"}"\n'
        'dashboard_api_key = "super-secret-dashboard-key"\n',
        encoding="utf-8",
    )
    runner = CliRunner()
    out = runner.invoke(app, ["config", "print", "--path", str(cfg)])
    assert out.exit_code == 0
    assert '"log_level"' in out.stdout
    assert "super-secret-dashboard-key" not in out.stdout
    assert "***" in out.stdout

    ok = runner.invoke(app, ["config", "validate", "--path", str(cfg)])
    assert ok.exit_code == 0


def test_cli_streaming_command(monkeypatch, tmp_path: Path) -> None:
    class _Proc:
        def __init__(self) -> None:
            self.stdout = iter(["line-1\n", "line-2\n"])

        def wait(self, timeout: float | None = None) -> int:
            return 0

    monkeypatch.setattr("helios.cli.subprocess.Popen", lambda *a, **k: _Proc())
    assert _run_streaming_command(["echo", "x"], tmp_path) == 0


def test_cli_snakemake_wrap_paths(tmp_path: Path, monkeypatch) -> None:
    runner = CliRunner()
    missing = runner.invoke(app, ["snakemake-wrap"])
    assert missing.exit_code != 0

    monkeypatch.chdir(tmp_path)
    record = AuditRecord(pipeline_name="x", run_state="complete")
    monkeypatch.setattr("helios.cli.wrap_snakemake", lambda *a, **k: (0, record))
    ok = runner.invoke(app, ["snakemake-wrap", "--", "snakemake", "--cores", "1"])
    assert ok.exit_code == 0
    failed = AuditRecord(pipeline_name="x", run_state="failed", exit_code=3)
    monkeypatch.setattr("helios.cli.wrap_snakemake", lambda *a, **k: (3, failed))
    result = runner.invoke(app, ["snakemake-wrap", "--", "snakemake"])
    assert result.exit_code == 3 and "exited with code 3" in result.output


def test_runs_routes_filters_and_delete(tmp_path: Path) -> None:
    api_key = "route-test-key"
    auth = {"X-API-Key": api_key}
    settings = HeliosSettings(
        audit_db=tmp_path / "api.db",
        signing_key=tmp_path / "none.key",
        dashboard_api_key=api_key,
        dashboard=DashboardConfig(allow_delete=True, api_key=api_key),
    )
    app_instance = create_app(settings=settings)
    with TestClient(app_instance) as client:
        good = AuditRecord(
            pipeline_name="nf",
            executor="nextflow",
            checks=[CheckResult(check_id="A", status="pass", message="ok", evidence={})],
        )
        bad = AuditRecord(
            pipeline_name="nf",
            executor="nextflow",
            checks=[CheckResult(check_id="B", status="fail", message="no", evidence={})],
        )
        for record in (good, bad):
            payload = record.to_json().encode("utf-8")
            resp = client.post(
                "/api/v1/runs/import",
                headers=auth,
                params={"allow_unsigned": "true"},
                files={"file": ("record.json", payload, "application/json")},
            )
            assert resp.status_code == 200

        listed = client.get(
            "/api/v1/runs",
            headers=auth,
            params={"status": "fail", "min_score": 0},
        )
        assert listed.status_code == 200
        assert all(item["status"] == "fail" for item in listed.json())

        deleted = client.delete(f"/api/v1/runs/{good.run_id}", headers=auth)
        assert deleted.status_code == 200
        missing = client.delete(f"/api/v1/runs/{good.run_id}", headers=auth)
        assert missing.status_code == 404


def test_cli_names_its_version() -> None:
    from helios import __version__

    result = CliRunner().invoke(app, ["--version"])
    assert result.exit_code == 0
    assert result.output.strip() == f"helios {__version__}"
