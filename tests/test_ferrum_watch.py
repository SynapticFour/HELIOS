"""Every finished Ferrum run gets its sealed report, once, without a command for it."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

from helios import cli
from helios.core.persist import SigningRequiredError
from helios.core.signer import generate_keypair
from helios.integrations.ferrum import FerrumClient, FerrumError
from helios.integrations.ferrum_watch import FerrumWatcher, finished_runs, report_path

NOW = datetime(2026, 12, 31, 12, 0, tzinfo=UTC)
LONG_AGO = NOW - timedelta(hours=1)


class Node:
    """A Ferrum with some runs. A page holds two."""

    def __init__(self, **states: str) -> None:
        self.runs = {run: [state, LONG_AGO] for run, state in states.items()}
        self.away = False
        self.tokens: list[str | None] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.tokens.append(request.headers.get("authorization"))
        if self.away:
            raise httpx.ConnectError("refused")
        path = request.url.path
        if path == "/ga4gh/wes/v1/runs":
            start = int(request.url.params.get("page_token", 0))
            listed = [
                {
                    "run_id": run,
                    "state": state,
                    "start_time": None if run.startswith("refused") else "2026-12-31T10:59:00Z",
                    "end_time": ended and ended.isoformat(),
                }
                for run, (state, ended) in self.runs.items()
            ]
            answer: dict[str, object] = {"runs": listed[start : start + 2]}
            if len(listed) > start + 2:
                answer["next_page_token"] = str(start + 2)
            return httpx.Response(200, json=answer)
        run = path.removeprefix("/ga4gh/wes/v1/runs/")
        if run in self.runs:
            log = {"start_time": "2026-12-31T10:59:00Z", "end_time": "2026-12-31T11:00:00Z"}
            request_ = {"workflow_type": "WDL", "workflow_url": "https://example.org/a.wdl"}
            state = self.runs[run][0]
            return httpx.Response(
                200, json={"run_id": run, "state": state, "request": request_, "run_log": log}
            )
        return httpx.Response(404)

    def client(self, *_: object) -> FerrumClient:
        return FerrumClient("http://node", None, transport=httpx.MockTransport(self))


def watcher(folder: Path, sealed: list[str], broken: tuple[str, ...] = ()) -> FerrumWatcher:
    class Record:
        checks: list[object] = []

        def __init__(self, run_id: str) -> None:
            self.run_id = run_id

        def model_dump(self, mode: str) -> dict[str, str]:
            return {"run": self.run_id}

    def seal(_: FerrumClient, run_id: str) -> Record:
        if run_id in broken:
            raise FerrumError("no start time")
        sealed.append(run_id)
        return Record(run_id)

    return FerrumWatcher(folder, seal)  # type: ignore[arg-type]


def test_all_pages_and_only_finished_runs() -> None:
    node = Node(a="COMPLETE", b="RUNNING", c="EXECUTOR_ERROR", d="QUEUED", e="CANCELED")
    assert [run.run_id for run in finished_runs(node.client())] == ["a", "c", "e"]


def test_each_run_is_sealed_once_also_after_a_restart(tmp_path: Path) -> None:
    node, sealed = Node(a="COMPLETE", b="RUNNING"), []
    first = watcher(tmp_path, sealed)
    assert first.round(node.client(), NOW).sealed == 1
    assert first.round(node.client(), NOW).sealed == 0
    node.runs["b"] = ["EXECUTOR_ERROR", LONG_AGO]
    assert watcher(tmp_path, sealed).round(node.client(), NOW).sealed == 1
    assert sealed == ["a", "b"]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["a.json", "b.json"]


def test_a_run_that_has_just_ended_waits_for_its_results(tmp_path: Path) -> None:
    node, sealed = Node(), []
    node.runs["new"] = ["COMPLETE", NOW - timedelta(seconds=1)]
    here = watcher(tmp_path, sealed)
    assert here.round(node.client(), NOW).waiting == 1 and sealed == []
    assert here.round(node.client(), NOW + timedelta(seconds=5)).sealed == 1
    # A clock that runs ahead over there does not keep a run unsealed.
    node.runs["ahead"] = ["COMPLETE", NOW + timedelta(days=1)]
    here.round(node.client(), NOW)
    assert here.round(node.client(), NOW).sealed == 1


def test_one_run_that_cannot_be_sealed_does_not_stop_the_rest(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    node, sealed = Node(a="COMPLETE", b="COMPLETE", c="COMPLETE"), []
    here = watcher(tmp_path, sealed, broken=("a",))
    for _ in range(3):
        assert here.round(node.client(), NOW).not_sealed == 1
    assert sealed == ["b", "c"]
    assert len([r for r in caplog.records if "run a is not sealed" in r.message]) == 1


def test_a_refused_run_has_no_record_and_is_no_failure(tmp_path: Path) -> None:
    node, sealed = Node(refused="EXECUTOR_ERROR", a="COMPLETE"), []
    done = watcher(tmp_path, sealed).round(node.client(), NOW)
    assert sealed == ["a"] and done.not_sealed == 0


def test_an_end_that_was_noticed_just_now_waits(tmp_path: Path) -> None:
    node, sealed = Node(refused="COMPLETE"), []
    node.runs["refused"][1] = None
    assert watcher(tmp_path, sealed).round(node.client(), NOW).waiting == 1 and sealed == []


def test_a_run_id_is_never_a_path(tmp_path: Path) -> None:
    for bad in ("../x", "a/b", ".hidden", "", "a\n"):
        with pytest.raises(FerrumError):
            report_path(tmp_path, bad)
    node, sealed = Node(), []
    node.runs["../../escape"] = ["COMPLETE", LONG_AGO]
    assert watcher(tmp_path, sealed).round(node.client(), NOW).not_sealed == 1
    assert sealed == []


def test_since_leaves_old_runs_alone(tmp_path: Path) -> None:
    node, sealed = Node(old="COMPLETE", young="COMPLETE"), []
    node.runs["old"][1] = NOW - timedelta(days=3)
    here = watcher(tmp_path, sealed)
    here.since = NOW - timedelta(days=1)
    here.round(node.client(), NOW)
    assert sealed == ["young"]


def test_a_missing_key_stops_the_watch(tmp_path: Path) -> None:
    def seal(*_: object) -> None:
        raise SigningRequiredError("no key")

    with pytest.raises(SigningRequiredError):
        FerrumWatcher(tmp_path, seal).round(Node(a="COMPLETE").client(), NOW)  # type: ignore[arg-type]


@pytest.fixture()
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("HELIOS_KEY_DIR", str(tmp_path / "keys"))
    monkeypatch.setenv("HELIOS_AUDIT_DB", str(tmp_path / "h.db"))
    monkeypatch.setenv("HELIOS_EXPORT__OUTPUT_DIR", str(tmp_path / "reports"))
    monkeypatch.delenv("FERRUM_TOKEN", raising=False)
    monkeypatch.chdir(tmp_path)
    return tmp_path


def use(node: Node, monkeypatch: pytest.MonkeyPatch) -> None:
    def client(url: str, token: str | None) -> FerrumClient:
        return FerrumClient(url, token, transport=httpx.MockTransport(node))

    monkeypatch.setattr(cli, "FerrumClient", client)


def test_command_writes_reports_that_verify(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    generate_keypair(allow_unencrypted=True)
    node = Node(good="COMPLETE", failed="EXECUTOR_ERROR")
    use(node, monkeypatch)
    (home / "token").write_text("geheim\n")
    run = CliRunner().invoke(
        cli.app, ["ferrum-watch", "--url", "http://node", "--once", "--token-file", "token"]
    )
    assert run.exit_code == 0, run.output
    assert set(node.tokens) == {"Bearer geheim"}
    for name, state in (("good", "complete"), ("failed", "failed")):
        report = home / "reports" / f"{name}.json"
        text = report.read_text()
        assert json.loads(text)["run_state"] == state and "geheim" not in text
        assert CliRunner().invoke(cli.app, ["verify", str(report)]).exit_code == 0
        report.write_text(text.replace("a.wdl", "b.wdl"))
        assert CliRunner().invoke(cli.app, ["verify", str(report)]).exit_code == 1


def test_a_failed_run_is_read_from_the_folder_of_all_runs(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    generate_keypair(allow_unencrypted=True)
    use(Node(failed="EXECUTOR_ERROR", other="EXECUTOR_ERROR"), monkeypatch)
    workflow = home / "runs" / "failed" / "miniwdl" / "wdl" / "a.wdl"
    workflow.parent.mkdir(parents=True)
    workflow.write_text("version 1.0")
    watch = ["ferrum-watch", "--once", "--runs-dir"]
    assert CliRunner().invoke(cli.app, [*watch, "missing"]).exit_code == 2
    assert CliRunner().invoke(cli.app, [*watch, "runs"]).exit_code == 0
    read = {
        name: json.loads((home / "reports" / f"{name}.json").read_text())["workflow"]["files"]
        for name in ("failed", "other")
    }
    assert [Path(item["path"]).name for item in read["failed"]] == ["a.wdl"]
    assert read["other"] == []


def test_command_without_key_or_without_ferrum(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    node = Node(a="COMPLETE")
    use(node, monkeypatch)
    run = CliRunner().invoke(cli.app, ["ferrum-watch", "--once"])
    assert run.exit_code == 1 and "key" in run.output
    generate_keypair(allow_unencrypted=True)
    node.away = True
    assert CliRunner().invoke(cli.app, ["ferrum-watch", "--once"]).exit_code == 1
    assert CliRunner().invoke(cli.app, ["ferrum-watch", "--since", "gestern"]).exit_code == 2


def test_command_goes_on_when_ferrum_was_away(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    generate_keypair(allow_unencrypted=True)
    node = Node(a="COMPLETE")
    node.away = True
    use(node, monkeypatch)
    naps = []

    def nap(seconds: float) -> None:
        naps.append(seconds)
        node.away = False
        if len(naps) == 3:
            raise KeyboardInterrupt

    monkeypatch.setattr(cli.time, "sleep", nap)
    CliRunner().invoke(cli.app, ["ferrum-watch", "--interval", "7"])
    assert naps == [7, 7, 7] and (home / "reports" / "a.json").exists()
