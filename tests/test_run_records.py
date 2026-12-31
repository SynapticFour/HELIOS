"""What a record says about a run. Folder layouts and log lines are copied from real runs."""

from __future__ import annotations

import base64
import hashlib
import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from helios.config import ChecksConfig, HeliosSettings
from helios.core.audit_record import AuditRecord
from helios.integrations.cromwell import CromwellRunParser
from helios.integrations.cwltool import CwltoolRunParser
from helios.integrations.ferrum import FerrumClient, FerrumError, FerrumRunReader
from helios.integrations.local_run import record_run
from helios.integrations.miniwdl import MiniwdlRunParser
from helios.integrations.nextflow import NextflowRunParser
from helios.integrations.snakemake import SnakemakeRunParser
from helios.integrations.sources import clean_command, clean_value

DIGEST = "sha256:" + "c4" * 32


def write(path: Path, text: str = "x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def seal(engine: str, root: Path, exit_code: int | None = 0, **kwargs) -> AuditRecord:
    settings = HeliosSettings(audit_db=root / "h.db", checks=ChecksConfig())
    return record_run(
        engine,
        root,
        root / "results",
        settings,
        start_time=datetime.now(UTC),
        exit_code=exit_code,
        sign=False,
        **kwargs,
    )


def status(record: AuditRecord, check_id: str = "RUN-RECORD-001") -> str:
    return next(check.status for check in record.checks if check.check_id == check_id)


def names(files) -> list[str]:
    return sorted(Path(item.path).name for item in files)


# ── Nextflow ─────────────────────────────────────────────────────────────────


@pytest.fixture()
def nextflow_run(tmp_path: Path) -> Path:
    write(tmp_path / "main.nf", "process A {}")
    write(tmp_path / "bin" / "tool.py")
    write(tmp_path / "nextflow.config", "manifest { name = 'demo'; version = '1.0' }")
    write(tmp_path / "results" / "out.txt")
    data = write(tmp_path / "data" / "reads.txt", "ACGT")
    work = tmp_path / "work"
    first = work / "f2" / "46b356793a86d9b5b3bc92b5ba078c"
    second = work / "0a" / "1111113a86d9b5b3bc92b5ba078c"
    earlier = work / "99" / "999999793a86d9b5b3bc92b5ba078c"
    write(first / "a.txt")
    note = f"#!/bin/bash\n### ---\n### name: 'A'\n### container: 'ubuntu:24.04@{DIGEST}'\n### ...\n"
    write(first / ".command.run", note)
    (first / "reads.txt").symlink_to(data)
    fetched = write(work / "stage-1b" / "ab" / "cd" / "db.fa")
    second.mkdir(parents=True)
    (second / "a.txt").symlink_to(first / "a.txt")
    (second / "db.fa").symlink_to(fetched)
    earlier.mkdir(parents=True)
    (earlier / "old.txt").symlink_to(write(tmp_path / "data" / "old.txt"))
    write(
        tmp_path / ".nextflow.log",
        "Dec-29 [main] DEBUG nextflow.cli.Launcher - $> nextflow run main.nf --reads data/reads.txt"
        " --api_token geheim --fast\n"
        "Dec-29 [main] DEBUG nextflow.cli.CmdRun - N E X T F L O W  ~  version 25.10.2\n"
        "Dec-29 [main] DEBUG nextflow.cli.CmdRun - Launching `main.nf` [x_y] DSL2 -"
        " revision: b5a34f2e09\n"
        f"Dec-29 [main] DEBUG nextflow.Session - Work-dir: {work} [ext2/ext3]\n"
        "Dec-29 [Task monitor] DEBUG n.processor.TaskPollingMonitor - Task completed >"
        f" TaskHandler[id: 1; name: A (1); status: COMPLETED; exit: 0; workDir: {first}]\n"
        "Dec-29 [Actor] INFO  nextflow.processor.TaskProcessor - [0a/111111] Cached process > B\n",
    )
    return tmp_path


def test_nextflow_input_in_a_folder_of_the_task(nextflow_run: Path) -> None:
    # nf-core's CAT_FASTQ asks for "input1/reads.fastq.gz".
    task = nextflow_run / "work" / "f2" / "46b356793a86d9b5b3bc92b5ba078c"
    (task / "input1").mkdir()
    fetched = write(nextflow_run / "work" / "stage-1b" / "ef" / "01" / "lane1.fastq.gz")
    (task / "input1" / "lane1.fastq.gz").symlink_to(fetched)
    (task / "input1" / "gone.txt").symlink_to(nextflow_run / "not-there")
    (task / "input1" / "back").symlink_to(task)  # a circle must not trap the search
    found = NextflowRunParser(nextflow_run, nextflow_run / "results").get_inputs()
    assert [path.name for path in found].count("lane1.fastq.gz") == 1


def test_nextflow_record_names_inputs_workflow_and_engine(nextflow_run: Path) -> None:
    record = seal("nextflow", nextflow_run)
    # The user's file and the fetched one. Not a task's own output, not an earlier run's file.
    assert names(record.input_files) == ["db.fa", "reads.txt"]
    assert record.workflow is not None
    assert names(record.workflow.files) == ["main.nf", "nextflow.config", "tool.py"]
    assert record.engine is not None and record.engine.version == "25.10.2"
    assert [(c.name, c.digest) for c in record.containers] == [("ubuntu", DIGEST)]
    assert names(record.configuration_files) == [".nextflow.log", "nextflow.config"]
    assert record.gaps == [] and status(record) == "pass"


def test_secrets_of_the_command_line_stay_out(nextflow_run: Path) -> None:
    text = seal("nextflow", nextflow_run).to_json()
    assert "geheim" not in text and '"api_token": "***"' in text


def test_the_commit_and_changes_on_top_are_named(nextflow_run: Path) -> None:
    def git(*args: str) -> None:
        subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@example.org", *args],
            cwd=nextflow_run,
            check=True,
            capture_output=True,
        )

    git("init", "-q")
    git("add", "main.nf", "nextflow.config", "bin")
    git("commit", "-qm", "x")
    git("remote", "add", "origin", "https://user:pass@example.org/w.git")
    workflow = seal("nextflow", nextflow_run).workflow
    assert workflow is not None and workflow.commit and len(workflow.commit) == 40
    assert workflow.modified is False and workflow.source == "https://example.org/w.git"
    write(nextflow_run / "main.nf", "process B {}")
    changed = seal("nextflow", nextflow_run).workflow
    assert changed is not None and changed.modified is True


def test_a_pipeline_from_elsewhere_is_read_where_nextflow_keeps_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NXF_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("NXF_ASSETS", raising=False)
    url = "https://github.com/nextflow-io/hello"
    write(
        tmp_path / ".nextflow.log",
        f"Launching `{url}` [a_b] DSL2 - revision: 7588c46ffe [master]\n",
    )
    parser = NextflowRunParser(tmp_path, tmp_path / "results")
    unknown = parser.get_workflow()
    assert unknown is not None and (unknown.source, unknown.commit) == (url, "7588c46ffe")
    project = tmp_path / "home" / "assets" / "nextflow-io" / "hello"
    write(project / "main.nf")
    write(project / "nextflow.config", "manifest { name = 'hello'; version = '1.1' }")
    found = parser.get_workflow()
    assert found is not None and found.version == "1.1" and len(found.files) == 2


def test_a_failed_run_gets_a_record_that_says_so(nextflow_run: Path) -> None:
    record = seal("nextflow", nextflow_run, exit_code=3)
    assert (record.run_state, record.exit_code, status(record)) == ("failed", 3, "fail")


def test_without_inputs_and_workflow_the_record_is_not_complete(tmp_path: Path) -> None:
    record = seal("nextflow", tmp_path)
    assert {"inputs", "workflow", "engine", "outputs", "software"} <= {g.what for g in record.gaps}
    assert status(record) == "fail"


# ── Snakemake ────────────────────────────────────────────────────────────────


def snakemake_rule(root: Path, output: str, inputs: list[str], **more: object) -> None:
    """As Snakemake 9 writes it: JSON, named after the output in base64, without an ending."""
    name = base64.urlsafe_b64encode(output.encode()).decode()
    payload = {"rule": Path(output).stem, "input": inputs, "starttime": 1798533623.1, **more}
    write(root / ".snakemake" / "metadata" / name, json.dumps(payload))


@pytest.fixture()
def snakemake_run(tmp_path: Path) -> Path:
    write(tmp_path / "Snakefile")
    write(tmp_path / "in.txt")
    write(tmp_path / "old.txt")
    write(tmp_path / "results" / "b.txt")
    write(tmp_path / ".snakemake" / "log" / "1.snakemake.log", "  Snakemake version: 9.27.2\n")
    image = {"container_img_url": f"docker://ubuntu:24.04@{DIGEST}"}
    snakemake_rule(tmp_path, "tmp/a.txt", ["in.txt"], **image)  # temp(): the file is gone
    snakemake_rule(tmp_path, "results/b.txt", ["tmp/a.txt"], **image)
    snakemake_rule(tmp_path, "elsewhere/old.out", ["old.txt"], container_img_url="docker://old:1")
    return tmp_path


def test_snakemake_record_follows_the_rules_back_to_the_inputs(snakemake_run: Path) -> None:
    record = seal("snakemake", snakemake_run)
    assert names(record.input_files) == ["in.txt"]
    assert [c.digest for c in record.containers] == [DIGEST]
    assert record.engine is not None and record.engine.version == "9.27.2"
    assert record.workflow is not None and names(record.workflow.files) == ["Snakefile"]
    assert record.gaps == [] and status(record) == "pass"


def test_long_output_names_are_split_over_folders(tmp_path: Path) -> None:
    output = "results/" + "n" * 300 + ".txt"
    name = base64.urlsafe_b64encode(output.encode()).decode()
    write(tmp_path / ".snakemake" / "metadata" / f"@{name[:254]}" / name[254:], '{"rule": "r"}')
    parser = SnakemakeRunParser(tmp_path, tmp_path / "results")
    assert parser.parse_metadata()[0].output_files == [Path(output)]


def test_snakemake_gaps_are_named(snakemake_run: Path) -> None:
    write(snakemake_run / "results" / "by-hand.txt")
    (snakemake_run / "in.txt").unlink()
    snakemake_rule(snakemake_run, "results/b.txt", ["tmp/a.txt"])
    gaps = {gap.what: gap.detail for gap in seal("snakemake", snakemake_run).gaps}
    assert "by-hand.txt" in gaps["origin"]
    assert "in.txt" in gaps["input files"]
    assert gaps["software"].startswith("1 of 2 rules")


def test_the_snakefile_from_the_command_line_counts(snakemake_run: Path) -> None:
    write(snakemake_run / "my.smk")
    for command in (["snakemake", "-s", "my.smk"], ["snakemake", "--snakefile=my.smk"]):
        parser = SnakemakeRunParser(snakemake_run, snakemake_run / "results", command)
        assert parser.snakefile() == snakemake_run / "my.smk"


# ── miniwdl and Ferrum ───────────────────────────────────────────────────────

TOKEN_LINK = "http://node/api/v1/drs/objects/OBJ/stream/sample.txt?input_token=geheim"


def miniwdl_run(root: Path) -> Path:
    sample = write(root / "download" / "0" / "out" / "file" / "sample.txt", "acgtacgt\n")
    write(root / "download" / "0" / "inputs.json", json.dumps({"uri": TOKEN_LINK}))
    write(root / "download" / "0" / "outputs.json", json.dumps({"aria2c.file": str(sample)}))
    write(root / "wdl" / "look.wdl", "version 1.0")
    result = write(root / "out" / "upper" / "upper.txt")
    made = write(root / "call-look" / "work" / "upper.txt")
    write(root / "inputs.json", json.dumps({"w.f": TOKEN_LINK}))
    write(root / "call-look" / "inputs.json", json.dumps({"f": TOKEN_LINK, "db": "gs://b/db.gz"}))
    write(root / "call-next" / "inputs.json", json.dumps({"f": str(made)}))
    write(root / "outputs.json", json.dumps({"w.upper": str(result), "w.sum": "59"}))
    write(
        root / "call-look" / "task.log",
        'NOTICE docker image :: tag: "ubuntu:24.04", id: "sha256:1",'
        f' RepoDigest: "ubuntu@{DIGEST}"\n',
    )
    write(
        root / "workflow.log",
        'NOTICE workflow start :: name: "look_at", source: "/wf/look.wdl", line: 14\n'
        'NOTICE miniwdl :: version: "v1.16.0", uname: "Linux"\n',
    )
    return root


def test_miniwdl_record(tmp_path: Path) -> None:
    context = MiniwdlRunParser(miniwdl_run(tmp_path / "run")).build_run_context()
    assert [path.name for path in context.inputs] == ["sample.txt"]
    assert [item.id for item in context.reported_inputs] == ["gs://b/db.gz"]
    assert context.container_refs == [f"ubuntu:24.04@{DIGEST}"]
    assert context.engine is not None and context.engine.version == "1.16.0"
    assert [path.name for path in context.artifacts] == ["outputs.json", "upper.txt"]
    assert context.workflow is not None and context.workflow.name == "look_at"


class Ferrum:
    """Answers as Ferrum 0.5.19 did for one run."""

    def __init__(self, folder: Path, content: str = "acgtacgt\n", state: str = "COMPLETE") -> None:
        self.folder, self.state = folder, state
        self.sha256 = hashlib.sha256(content.encode()).hexdigest()
        self.asked: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.asked.append(request)
        path = request.url.path
        if path == "/ga4gh/wes/v1/service-info":
            return httpx.Response(200, json={"version": "0.5.19"})
        if path == "/ga4gh/wes/v1/runs/RUN":
            return httpx.Response(200, json=self.run())
        if path == "/api/v1/wes/runs/RUN/provenance":
            edge = {"edge_type": "input", "from_id": "OBJ", "to_id": "RUN"}
            return httpx.Response(200, json={"graph": {"nodes": [], "edges": [edge]}})
        if path == "/ga4gh/drs/v1/objects/OBJ":
            checksums = [{"type": "sha-256", "checksum": self.sha256}]
            return httpx.Response(
                200,
                json={
                    "id": "OBJ",
                    "self_uri": "drs://node/OBJ",
                    "name": "sample.txt",
                    "size": 9,
                    "checksums": checksums,
                },
            )
        if path.startswith("/api/v1/wes/runs/RUN/outputs/files/"):
            return httpx.Response(200, content=b"content of " + path.encode())
        return httpx.Response(404)

    def run(self) -> dict:
        files = [
            {
                "file_id": path.replace("/", "__"),
                "location": f"file://{self.folder}/{path}",
                "name": Path(path).name,
                "path": path,
            }
            for path in ("miniwdl/outputs.json", "miniwdl/wdl/look.wdl")
        ]
        return {
            "run_id": "RUN",
            "state": self.state,
            "request": {
                "workflow_type": "WDL",
                "workflow_type_version": "1.0",
                "workflow_url": "https://example.org/wf/look.wdl?token=geheim",
            },
            "run_log": {
                "start_time": "2026-12-29T08:56:48.932622+00:00",
                "end_time": "2026-12-29T08:56:50.994491+00:00",
                "exit_code": 0,
            },
            "outputs": {"output_files": files},
        }

    def client(self, token: str | None = None) -> FerrumClient:
        return FerrumClient("http://node", token, transport=httpx.MockTransport(self))


def seal_ferrum(ferrum: Ferrum, tmp_path: Path) -> AuditRecord:
    from helios.core.audit_run import build_record

    run = FerrumRunReader(ferrum.client("geheim"), "RUN").read()
    return build_record(
        run.context,
        HeliosSettings(audit_db=tmp_path / "h.db"),
        enabled=["RUN-RECORD-001", "SEC-CONTAINER-001"],
        containers=run.containers,
        start_time=run.start_time,
        end_time=run.end_time,
    )


def test_ferrum_run_with_its_folder_at_hand(tmp_path: Path) -> None:
    miniwdl_run(tmp_path / "RUN" / "miniwdl")
    # Without the reference file that has no checksum anywhere.
    write(tmp_path / "RUN" / "miniwdl" / "call-look" / "inputs.json", json.dumps({"f": TOKEN_LINK}))
    ferrum = Ferrum(tmp_path / "RUN")
    record = seal_ferrum(ferrum, tmp_path)
    assert ferrum.asked[0].headers["authorization"] == "Bearer geheim"
    assert "geheim" not in record.to_json()
    assert names(record.input_files) == ["sample.txt"]
    # What the engine read is what Ferrum has registered.
    assert record.reported_inputs[0].checksums["sha-256"] == record.input_files[0].sha256
    assert record.platform is not None and record.platform.version == "0.5.19"
    assert record.workflow is not None
    assert record.workflow.source == "https://example.org/wf/look.wdl"
    assert record.gaps == [] and [c.status for c in record.checks] == ["pass", "pass"]


def test_ferrum_run_that_read_other_bytes_fails(tmp_path: Path) -> None:
    miniwdl_run(tmp_path / "RUN" / "miniwdl")
    record = seal_ferrum(Ferrum(tmp_path / "RUN", content="tgcatgca\n"), tmp_path)
    assert "integrity" in {gap.what for gap in record.gaps}
    assert status(record) == "fail"


def test_ferrum_run_from_another_machine(tmp_path: Path) -> None:
    record = seal_ferrum(Ferrum(tmp_path / "not-here"), tmp_path)
    assert record.workflow is not None and names(record.workflow.files) == ["look.wdl"]
    assert names(record.output_files) == ["outputs.json"]
    assert {gap.what for gap in record.gaps} == {"engine", "software", "result files"}
    assert status(record) == "warn"


def test_a_run_that_is_not_finished_is_not_sealed(tmp_path: Path) -> None:
    with pytest.raises(FerrumError, match="only a finished run"):
        FerrumRunReader(Ferrum(tmp_path, state="RUNNING").client(), "RUN").read()
    with pytest.raises(FerrumError, match="404"):
        FerrumRunReader(Ferrum(tmp_path).client(), "OTHER").read()


# ── CWL and Cromwell in Ferrum ───────────────────────────────────────────────

CWL_LOG = """\x1b[1;30mINFO\x1b[0m /usr/local/bin/cwltool 3.1.20260101000000
\x1b[1;30mINFO\x1b[0m [workflow ] starting step a
\x1b[1;30mINFO\x1b[0m [job a] /run/tmp/391njqck$ docker \\
    run \\
    -i \\
    --mount=type=bind,source=/run/tmp/391njqck,target=/THUJFv \\
    --mount=type=bind,source={copy},target=/var/lib/cwl/stg1/reads.txt,readonly \\
    --mount=type=bind,source=/gone/sum.txt,target=/var/lib/cwl/stg2/sum.txt,readonly \\
    --workdir=/THUJFv \\
    --read-only=true \\
    --rm \\
    --env=HOME=/THUJFv \\
    ubuntu:24.04 \\
    sha256sum \\
    /var/lib/cwl/stg1/reads.txt > /run/tmp/391njqck/sum.txt
\x1b[1;30mINFO\x1b[0m [job b] /run/tmp/93huu9g1$ docker \\
    run \\
    -i \\
    --rm \\
    quay.io/x/y@{digest} \\
    wc
\x1b[1;30mINFO\x1b[0m Final process status is success
"""


def cwl_run(root: Path) -> Path:
    copy = write(root / "tmp" / "tmpzo0nzgcg", "acgtacgt\n")
    write(root / "stderr.txt", CWL_LOG.format(copy=copy, digest=DIGEST))
    result = write(root / "out" / "n.txt")
    outputs = {"o": {"class": "File", "location": result.as_uri(), "basename": "n.txt"}, "n": 1}
    write(root / "stdout.txt", json.dumps(outputs))
    write(root / "params.json", json.dumps({"f": {"class": "File", "location": TOKEN_LINK}}))
    return root


def test_cwl_record(tmp_path: Path) -> None:
    write(tmp_path / "wf" / "two.cwl", "steps:\n  a:\n    run: tools/a.cwl\n  b: {run: '#inside'}")
    write(tmp_path / "wf" / "tools" / "a.cwl", "requirements: [{$import: ../types.yml}]")
    write(tmp_path / "wf" / "types.yml", "class: SchemaDefRequirement")
    parser = CwltoolRunParser(cwl_run(tmp_path / "run"))
    context = parser.build_run_context((tmp_path / "wf" / "two.cwl").as_uri())
    assert context.engine is not None and context.engine.version == "3.1.20260101000000"
    assert context.container_refs == [f"quay.io/x/y@{DIGEST}", "ubuntu:24.04"]
    assert [path.name for path in context.inputs] == ["tmpzo0nzgcg"]
    assert [path.name for path in context.artifacts] == ["stdout.txt", "n.txt"]
    assert context.workflow is not None
    assert names(context.workflow.files) == ["a.cwl", "two.cwl", "types.yml"]
    assert "geheim" not in json.dumps(context.parameters)
    assert context.gaps == []


def test_cwl_run_without_the_fetched_copies_says_so(tmp_path: Path) -> None:
    root = cwl_run(tmp_path / "run")
    (root / "tmp" / "tmpzo0nzgcg").unlink()
    context = CwltoolRunParser(root).build_run_context()
    assert [gap.what for gap in context.gaps] == ["fetched files"]
    assert [item.name for item in context.reported_inputs] == ["sample.txt"]


def test_cwl_run_in_ferrum_is_compared_with_its_checksums(tmp_path: Path) -> None:
    cwl_run(tmp_path / "RUN")
    workflow = write(tmp_path / "two.cwl", "class: Workflow")
    for content, expected in (("acgtacgt\n", "pass"), ("tgcatgca\n", "fail")):
        ferrum = Ferrum(tmp_path / "RUN", content=content)
        run = ferrum.run()
        run["request"].update(workflow_type="CWL", workflow_url=workflow.as_uri())
        run["outputs"]["output_files"] = [
            {"path": "out/n.txt", "location": f"file://{tmp_path}/RUN/out/n.txt", "name": "n.txt"}
        ]
        ferrum.run = lambda answer=run: answer  # type: ignore[method-assign]
        record = seal_ferrum(ferrum, tmp_path)
        assert record.engine is not None and record.engine.name == "cwltool"
        assert ("integrity" in {gap.what for gap in record.gaps}) == (expected == "fail")
        assert status(record) == expected


def cromwell_run(root: Path, fetched: bool = True) -> Path:
    call = root / "cromwell-executions" / "w" / "id" / "call-t"
    if fetched:
        write(call / "inputs" / "1515144" / "2067426061582660206", "acgtacgt\n")
    result = write(call / "execution" / "o.txt")
    reference = write(root.parent / "ref.fa")
    task = {
        "callRoot": str(call),
        "dockerImageUsed": f"ubuntu@{DIGEST}",
        "inputs": {"f": TOKEN_LINK, "ref": str(reference), "n": 3, "name": "s1"},
    }
    inner = {
        "callRoot": str(call.parent / "call-u"),
        "runtimeAttributes": {"docker": "quay.io/x/y:1"},
        "inputs": {"f": str(result)},
    }
    metadata = {
        "workflowName": "w",
        "status": "Succeeded",
        "workflowRoot": str(call.parent),
        "workflowProcessingEvents": [{"cromwellVersion": "91"}],
        "submittedFiles": {"workflow": 'import "tasks.wdl" as t', "workflowUrl": ""},
        "calls": {"w.t": [task], "w.sub": [{"subWorkflowMetadata": {"calls": {"s.u": [inner]}}}]},
        "inputs": {"f": TOKEN_LINK},
        "outputs": {"w.o": str(result)},
    }
    write(root / "cromwell-metadata.json", json.dumps(metadata))
    return root


def test_cromwell_record(tmp_path: Path) -> None:
    context = CromwellRunParser(cromwell_run(tmp_path / "run")).build_run_context(
        "https://example.org/w.wdl?token=geheim"
    )
    assert context.engine is not None and context.engine.version == "91"
    assert context.container_refs == ["quay.io/x/y:1", f"ubuntu@{DIGEST}"]
    # The fetched file under Cromwell's own name, the reference, and not the result of a call.
    assert sorted(path.name for path in context.inputs) == ["2067426061582660206", "ref.fa"]
    assert context.reported_inputs == []
    assert [path.name for path in context.artifacts] == ["o.txt"]
    assert context.run_state == "complete" and context.pipeline_name == "w"
    assert context.workflow is not None and context.workflow.files[0].path.endswith("/w.wdl")
    assert [gap.what for gap in context.gaps] == ["workflow files"]
    assert "geheim" not in json.dumps(context.parameters) + str(context.workflow)


def test_cromwell_run_whose_copies_are_gone(tmp_path: Path) -> None:
    wdl = write(tmp_path / "wf" / "w.wdl", 'version 1.0\nimport "../tasks/t.wdl" as t')
    write(tmp_path / "tasks" / "t.wdl", "version 1.0")
    parser = CromwellRunParser(cromwell_run(tmp_path / "run", fetched=False))
    context = parser.build_run_context(wdl.as_uri())
    assert [item.name for item in context.reported_inputs] == ["sample.txt"]
    assert context.workflow is not None and names(context.workflow.files) == ["t.wdl", "w.wdl"]


# ── secrets, profiles ────────────────────────────────────────────────────────


def test_clean_command_and_values() -> None:
    assert clean_command(
        ["x", "--token", "a", "--password=b", "--in", "https://u:p@h/f?sig=c"]
    ) == [
        "x",
        "--token",
        "***",
        "--password=***",
        "--in",
        "https://h/f",
    ]
    assert clean_value({"a": {"api_key": "s", "url": "s3://b/k?X-Amz=1"}, "n": [1, "t"]}) == {
        "a": {"api_key": "***", "url": "s3://b/k"},
        "n": [1, "t"],
    }


def test_human_checks_only_run_when_asked_for(snakemake_run: Path) -> None:
    assert {c.check_id for c in seal("snakemake", snakemake_run).checks} == {
        "RUN-RECORD-001",
        "SEC-CONTAINER-001",
    }
    assert "reference_genome" in ChecksConfig(profile="human-genetics").resolved()
    assert ChecksConfig(enabled=["vus_rate"]).resolved() == ["vus_rate"]


def test_a_key_in_the_path_of_an_address_is_masked() -> None:
    # Ferrum gives Nextflow links that end in the file's name, with the key before it.
    key = "fwi1." + "A" * 40 + "." + "b-_" * 14
    link = f"http://node/api/v1/drs/objects/OBJ/stream/{key}/a.fastq.gz"
    shown = "http://node/api/v1/drs/objects/OBJ/stream/***/a.fastq.gz"
    assert clean_value({"ref": link, "all": [link]}) == {"ref": shown, "all": [shown]}
    # Long names with dots are names.
    plain = "https://ftp/GCF_000001405.40_GRCh38.p14/GCF_000001405.40_GRCh38.p14_genomic.fna.gz"
    assert clean_value(plain) == plain
