# For evaluators

Factual snapshot of this repository. Not a sales brief. Not legal advice. Not a certification.

## Maturity

**Early use.** Registry: HELIOS-MATURITY-001. The claim's plain text says early access. The public label for that stage is Early use. The checklist in [ALPHA-TO-BETA.md](ALPHA-TO-BETA.md) is not a second status. Apache-2.0.

HELIOS reads what a pipeline left on disk, and with `helios ferrum` a finished run over Ferrum's API. It does **not** call Solum and does **not** orchestrate either product.

## License

Apache License 2.0 — see [LICENSE](../LICENSE).

## Tested in this tree

| Claim | Evidence |
|-------|----------|
| Fixture sign / tamper reject | `make prove` (no Nextflow, no Ferrum, no network) |
| Inputs, workflow, engine and containers in the record | `tests/test_run_records.py`. Tried by hand on 2026-12-29 with Snakemake 9.27.2, Nextflow 25.10.2, and miniwdl 1.16.0 in Ferrum 0.5.19, one small workflow each. On 2026-12-31 cwltool 3.3 and Cromwell 91 in Ferrum, and 378 runs of the CWL conformance tests sealed in one pass |
| Seal covers the whole file, old reports stay valid | `tests/test_seal.py`, with a report made by the published 0.1.4 |
| RO-Crate follows Workflow Run Crate 0.5 | `scripts/validate-crate.sh`, CI job `crate` |
| Coverage gate | `make test` (`pytest --cov-fail-under=80`) — not the same as `make prove` |

## Not tested / not claimed

| Topic | Status |
|-------|--------|
| PyPI equals git HEAD | Only at a release tag. Later changes on the default branch are in `CHANGELOG.md` under "Unreleased". Install from git for unreleased work. |
| Live Solum HTTP | Not implemented. Solum writes an export file; HELIOS ingests the file. |
| Large pipelines, clusters, cloud executors | Not tried. Inputs are found where tasks share a disk. |
| Outside time stamp | Not implemented. The time is that of the signing machine. |
| Laboratory accreditation / ISO 15189 certificate | Orientation only. Evidence you still interpret in your QMS. |
| Combo SKU with Ferrum or Solum | Does not exist. |

## Contact

Questions can be sent to [contact@synapticfour.com](mailto:contact@synapticfour.com).
