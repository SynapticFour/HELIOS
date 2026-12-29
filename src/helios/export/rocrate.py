"""Export as a Workflow Run RO-Crate, the open format for the origin of a workflow's results.

Profiles: Workflow Run Crate 0.5, Process Run Crate 0.5, Workflow RO-Crate 1.0, on RO-Crate 1.1.
That is what Galaxy and nf-prov write. 0.6 needs RO-Crate 1.3, which few tools read yet.
The sealed record lies inside unchanged; the crate around it is a translation and is not sealed.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any
from urllib.parse import quote

from helios.core.audit_record import AuditRecord, FileHash, ReportedFile, WorkflowInfo
from helios.core.hasher import sha256_file

CONTEXT = [
    "https://w3id.org/ro/crate/1.1/context",
    "https://w3id.org/ro/terms/workflow-run/context",
]
RO_CRATE = "https://w3id.org/ro/crate/1.1"
PROCESS_RUN = "https://w3id.org/ro/wfrun/process/0.5"
WORKFLOW_RUN = "https://w3id.org/ro/wfrun/workflow/0.5"
WORKFLOW_CRATE = "https://w3id.org/workflowhub/workflow-ro-crate/1.0"
RECORD_FILE = "helios-audit.json"
COMPLETED = "http://schema.org/CompletedActionStatus"
FAILED = "http://schema.org/FailedActionStatus"

Entity = dict[str, Any]

LANGUAGES: dict[str, Entity] = {
    "nextflow": {
        "@id": "https://w3id.org/workflowhub/workflow-ro-crate#nextflow",
        "name": "Nextflow",
        "alternateName": "NFL",
        "url": "https://www.nextflow.io/",
    },
    "snakemake": {
        "@id": "https://w3id.org/workflowhub/workflow-ro-crate#snakemake",
        "name": "Snakemake",
        "alternateName": "SMK",
        "url": "https://snakemake.readthedocs.io",
    },
    "wdl": {
        "@id": "https://w3id.org/workflowhub/workflow-ro-crate#wdl",
        "name": "Workflow Description Language",
        "alternateName": "WDL",
        "url": "https://openwdl.org/",
    },
    "cwl": {
        "@id": "https://w3id.org/workflowhub/workflow-ro-crate#cwl",
        "name": "Common Workflow Language",
        "alternateName": "CWL",
        "url": "https://www.commonwl.org/",
    },
}
# Workflow text goes into the crate. Settings files stay out: they may hold secrets.
_COPIED = {".nf": "nextflow", ".smk": "snakemake", ".wdl": "wdl", ".cwl": "cwl"}


def _ref(entity: Entity | str) -> Entity:
    return {"@id": entity if isinstance(entity, str) else entity["@id"]}


def _file_id(path: str) -> str:
    """A path outside the crate as an address. Relative ones would point into the crate."""
    if "://" in path:
        return path
    return "file://" + quote(str(Path(path).resolve()))


def _measured(item: FileHash) -> Entity:
    return {
        "@id": _file_id(item.path),
        "@type": "File",
        "name": Path(item.path).name,
        "contentSize": str(item.size_bytes),
        "sha256": item.sha256,
    }


def _reported(item: ReportedFile) -> Entity:
    entity: Entity = {
        "@id": item.id if "://" in item.id else f"#reported-{quote(item.id)}",
        "@type": "File",
        "name": item.name or item.id,
        "description": f"Checksum as reported by {item.reported_by}, not measured by HELIOS.",
    }
    if item.size_bytes is not None:
        entity["contentSize"] = str(item.size_bytes)
    sha256 = item.checksums.get("sha-256") or item.checksums.get("sha256")
    if sha256:
        entity["sha256"] = sha256
    return entity


def _language(record: AuditRecord, main: str) -> Entity:
    kind = _COPIED.get(Path(main).suffix) or (
        "wdl" if record.executor in ("miniwdl", "cromwell") else record.executor
    )
    known = LANGUAGES.get(kind)
    if known is None:
        known = {"@id": "#language", "name": "Unknown workflow language"}
    return {"@type": "ComputerLanguage", **known}


def _workflow(
    record: AuditRecord, workflow: WorkflowInfo, output_dir: Path
) -> tuple[list[Entity], Entity]:
    """The main workflow, and its other files. Copies the text if it is still the same."""
    main_hash = next((f for f in workflow.files if f.path == workflow.main_file), None)
    others = [_measured(f) for f in workflow.files if f is not main_hash]
    main_path = workflow.main_file or workflow.source or workflow.name or "workflow"
    main_id = workflow.source if workflow.source and "://" in workflow.source else None
    if main_hash is not None:
        source = Path(main_hash.path)
        copyable = source.suffix in _COPIED or source.name.lower() == "snakefile"
        if copyable and source.is_file() and sha256_file(source) == main_hash.sha256:
            target = output_dir / "workflow" / source.name
            target.parent.mkdir(exist_ok=True)
            shutil.copyfile(source, target)
            main_id = f"workflow/{quote(source.name)}"
        else:
            main_id = main_id or _file_id(main_hash.path)
    language = _language(record, main_path)
    entity: Entity = {
        "@id": main_id or "#workflow",
        "@type": ["File", "SoftwareSourceCode", "ComputationalWorkflow"],
        "name": workflow.name or Path(main_path).name,
        "programmingLanguage": _ref(language),
    }
    if main_hash is not None:
        entity["sha256"] = main_hash.sha256
        entity["contentSize"] = str(main_hash.size_bytes)
    if workflow.version or workflow.commit:
        entity["version"] = workflow.version or workflow.commit
    if workflow.commit:
        changed = ", with local changes" if workflow.modified else ""
        entity["identifier"] = f"git commit {workflow.commit}{changed}"
    if workflow.source and "://" in workflow.source:
        entity["codeRepository"] = workflow.source
    return [entity, *others], language


def export_rocrate(record: AuditRecord, output_dir: Path) -> Path:
    """Write the crate folder and return the path of ``ro-crate-metadata.json``."""
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / RECORD_FILE).write_text(record.to_json(), encoding="utf-8")

    graph: dict[str, Entity] = {}

    def add(entity: Entity) -> Entity:
        """Each identifier once. A file can be input and setting at the same time."""
        return graph.setdefault(entity["@id"], entity)

    inputs = [add(_measured(item)) for item in record.input_files]
    inputs += [add(_reported(item)) for item in record.reported_inputs]
    parameters = [
        add(
            {
                "@id": f"#parameter-{quote(str(name))}",
                "@type": "PropertyValue",
                "name": name,
                "value": value if isinstance(value, str) else json.dumps(value),
            }
        )
        for name, value in sorted(record.parameters.items())
        if value is not None
    ]
    results = [add(_measured(item)) for item in record.output_files]
    results += [add(_reported(item)) for item in record.reported_outputs]
    settings = [add(_measured(item)) for item in record.configuration_files]

    helios: Entity = add(
        {
            "@id": "https://github.com/SynapticFour/HELIOS",
            "@type": "SoftwareApplication",
            "name": "HELIOS",
            "url": "https://github.com/SynapticFour/HELIOS",
            "version": record.helios_version or "not recorded",
        }
    )
    sealed: Entity = add(
        {
            "@id": RECORD_FILE,
            "@type": "File",
            "name": "HELIOS record",
            "description": "Sealed record of this run. Check it with: helios verify",
            "encodingFormat": "application/json",
        }
    )
    profiles = [{"@id": PROCESS_RUN, "@type": "CreativeWork", "name": "Process Run Crate"}]
    workflow_files: list[Entity] = []
    if record.workflow is not None and (record.workflow.files or record.workflow.source):
        workflow_files, language = _workflow(record, record.workflow, output_dir)
        workflow_files = [add(item) for item in workflow_files]
        add(language)
        profiles += [
            {"@id": WORKFLOW_RUN, "@type": "CreativeWork", "name": "Workflow Run Crate"},
            {"@id": WORKFLOW_CRATE, "@type": "CreativeWork", "name": "Workflow RO-Crate"},
        ]
        instrument = workflow_files[0]
    else:
        instrument = add(
            {
                "@id": "#pipeline",
                "@type": "SoftwareApplication",
                "name": record.pipeline_name,
                "version": record.pipeline_version or "not recorded",
                "url": "https://github.com/SynapticFour/HELIOS",
                "description": "HELIOS does not know the files of this workflow.",
            }
        )
    for profile in profiles:
        profile["version"] = profile["@id"].rsplit("/", 1)[-1]
        add(profile)

    images = [
        add(
            {
                "@id": f"#container-{index}",
                "@type": "ContainerImage",
                "additionalType": {"@id": "https://w3id.org/ro/terms/workflow-run#DockerImage"},
                "name": item.name,
                "tag": item.tag or "none",
                **({"sha256": item.digest.removeprefix("sha256:")} if item.digest else {}),
            }
        )
        for index, item in enumerate(record.containers)
    ]
    action: Entity = {
        "@id": f"#run-{record.run_id}",
        "@type": "CreateAction",
        "name": f"Run of {record.pipeline_name}",
        "instrument": _ref(instrument),
        "object": [_ref(item) for item in (*inputs, *parameters)],
        "result": [_ref(item) for item in results],
        "startTime": record.start_time.isoformat(),
    }
    if record.end_time:
        action["endTime"] = record.end_time.isoformat()
    if record.run_state != "unknown":
        action["actionStatus"] = {"@id": COMPLETED if record.run_state == "complete" else FAILED}
    if record.run_state == "failed":
        action["error"] = f"The workflow engine ended with exit code {record.exit_code}."
    if images:
        action["containerImage"] = [_ref(item) for item in images]
    add(action)
    programs = [item for item in (record.engine, record.platform) if item is not None]
    if programs:
        engines = [
            add(
                {
                    "@id": f"#{quote(item.name.lower())}",
                    "@type": "SoftwareApplication",
                    "name": item.name,
                    "version": item.version or "not recorded",
                    "description": "Ran the workflow.",
                }
            )
            for item in programs
        ]
        add(
            {
                "@id": f"#engine-of-{record.run_id}",
                "@type": "OrganizeAction",
                "name": f"Execution by {' and '.join(item.name for item in programs)}",
                "instrument": _ref(engines[0]),
                "object": [_ref(item) for item in engines[1:]],
                "result": _ref(action),
            }
        )
    for index, check in enumerate(record.checks):
        add(
            {
                "@id": f"#check-{index}",
                "@type": "PropertyValue",
                "name": check.check_id,
                "value": check.status,
                "description": check.message,
            }
        )
    for index, gap in enumerate(record.gaps):
        add(
            {
                "@id": f"#gap-{index}",
                "@type": "Comment",
                "name": f"Not in this record: {gap.what}",
                "text": gap.detail,
                "about": _ref(action),
            }
        )
    for item in settings:
        item.setdefault("about", _ref(action))

    files = [*workflow_files, *inputs, *results, *settings, sealed]
    parts = {item["@id"]: _ref(item) for item in files if not item["@id"].startswith("#")}
    sealed_at = record.signed_at or record.end_time or record.start_time
    root: Entity = {
        "@id": "./",
        "@type": "Dataset",
        "name": f"Run of {record.pipeline_name}",
        "description": (
            f"Origin of the results of one run of {record.pipeline_name}, recorded by HELIOS."
            " Files with an address starting with file:// are described here, not included."
        ),
        "identifier": str(record.run_id),
        "datePublished": sealed_at.isoformat(),
        "license": "Not stated. The files belong to whoever ran the workflow.",
        "conformsTo": [_ref(item) for item in profiles],
        "hasPart": list(parts.values()),
        "mentions": [
            _ref(item)
            for item in graph.values()
            if item["@type"] in ("CreateAction", "Comment") or item["@id"].startswith("#check-")
        ],
    }
    if workflow_files:
        root["mainEntity"] = _ref(workflow_files[0])
    descriptor: Entity = {
        "@id": "ro-crate-metadata.json",
        "@type": "CreativeWork",
        "about": {"@id": "./"},
        "conformsTo": [{"@id": RO_CRATE}, {"@id": WORKFLOW_CRATE}]
        if workflow_files
        else {"@id": RO_CRATE},
    }
    sealed["creator"] = _ref(helios)
    crate = {"@context": CONTEXT, "@graph": [descriptor, root, *graph.values()]}
    target = output_dir / "ro-crate-metadata.json"
    target.write_text(json.dumps(crate, indent=2), encoding="utf-8")
    return target
