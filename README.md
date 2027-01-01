# HELIOS

HELIOS seals a copy of an access log and the reports of analysis runs. Open the signed file and check the seal. If it matches, this is the report that was signed.

It writes a signed record of a pipeline run: which data, which workflow, which engine and containers, which results, and what it could not find out. `helios run -- <command>` and `helios snakemake-wrap` can start the pipeline command you pass them and write the trail when it ends. They do not schedule or manage it.

For someone who has to show later how a result came about.

**Status: Early use.** Registry: HELIOS-MATURITY-001. Early use is the public label for the stage the claim calls early access. It is not a certification.

![License](https://img.shields.io/badge/license-Apache%202.0-blue.svg)
![Python](https://img.shields.io/badge/python-3.11%2B-blue.svg)
![CI](https://img.shields.io/github/actions/workflow/status/SynapticFour/HELIOS/ci.yml?branch=main)

Conformance of a running HTTP API stays in [Helix](https://github.com/SynapticFour/Helix) and [HelixTest](https://github.com/SynapticFour/HelixTest). How the two differ: [Helix vs HELIOS](https://github.com/SynapticFour/Helix/blob/main/docs/HELIX_VS_HELIOS.md).

## What it does

- `helios run` reads what Nextflow, Snakemake or miniwdl left on disk and seals it. `helios ferrum <run-id>` does the same for a finished run in Ferrum, over its API, and changes nothing there. `helios ferrum-watch` keeps running and does it for every finished run on its own. HELIOS orchestrates none of them.
- A record says what is missing. Without inputs, workflow or results it fails its own check.
- `make prove` signs a fixture chain and rejects a tampered chain. No Nextflow and no network. Registry: TOOL-HELIOS-STATUS-001.
- `helios verify <report.json> --keys <dir>` checks a report you were sent, without running HELIOS yourself. It verifies against the keys you trust, never against a key carried inside the report, and says plainly what a held signature does and does not prove. Free, like the rest of HELIOS: a signature nobody outside can check is a claim, not evidence.
- `helios report <run-id> --format rocrate` writes a Workflow Run RO-Crate, the open format that Galaxy and Nextflow's nf-prov write too.
- The package name is `helios-audit`. `pyproject.toml` and PyPI are `0.4.1`, from tag `v0.4.1`: pin it as `helios-audit==0.4.1`. Later changes on the default branch are in `CHANGELOG.md` under "Unreleased".

## Limits

- Early use is not general availability and not a certificate. Registry: HELIOS-MATURITY-001.
- Tried with one small workflow per engine. Clusters and cloud executors were not tried: inputs are found where tasks share a disk.
- The time of signing is that of your machine. There is no outside time stamp.
- `make prove` is not a certification. The tests, `make prove` included, run on every pull request and on every push to `main`. Registry: TOOL-HELIOS-STATUS-001.
- `v0.1.5` is not on PyPI and never will be: that tag carried version 0.1.4 inside, and with `skip-existing` the release workflow went green having published nothing. PyPI goes 0.1.4 then 0.2.0. The release workflow now asserts that the tag matches the version, so a release that would ship nothing fails instead of passing.
- It does not check that a GA4GH HTTP service conforms. That is Helix and HelixTest.
- The dashboard (`make up`) is optional and needs `HELIOS_DASHBOARD_API_KEY`.

## Quick start

Prerequisites: Python 3.11 or newer.

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
make prove
```

You should see `[prove] OK — valid chain signed; tamper rejected`.

A service you did not start is not required. The longer install is [docs/GETTING-STARTED.md](docs/GETTING-STARTED.md) and [docs/quickstart.md](docs/quickstart.md).

## Documentation

Every file under `docs/` is listed in [docs/README.md](docs/README.md). The groups are a tutorial, how-to guides, reference, and explanation.

### Tutorial

- [Getting started](docs/GETTING-STARTED.md)
- [Quickstart](docs/quickstart.md)

### How-to guides

- [Prove](docs/PROVE.md)
- [Operator](docs/operator.md)
- [Solum ingest](docs/solum-ingest.md)
- [Incident response](docs/INCIDENT_RESPONSE.md)

### Reference

- [For evaluators](docs/FOR-EVALUATORS.md)
- [Threat model](docs/THREAT_MODEL.md)
- [Changelog](CHANGELOG.md)

### Explanation

- [Architecture](docs/ARCHITECTURE.md)
- [Decisions](docs/decisions/README.md)

## Licence

HELIOS is free to use under the Apache License 2.0, and you can read the source. Registry: TOOL-HELIOS-LICENSE-001. Not legal advice. The file is [LICENSE](LICENSE).

## Cite

Use [CITATION.cff](CITATION.cff). Prefer that file over a hand-copied line.

## Website

- Open tools: [https://synapticfour.com/en/offene-werkzeuge/](https://synapticfour.com/en/offene-werkzeuge/)
- Technical profile: [https://synapticfour.com/en/technical/code/](https://synapticfour.com/en/technical/code/)

The same pages exist in German (`/de/offene-werkzeuge/`, `/de/technik/code/`) and in French (`/fr/offene-werkzeuge/`, `/fr/technique/code/`).

The map of repositories: [profile/README.md](https://github.com/SynapticFour/.github/blob/main/profile/README.md).

Contact: [contact@synapticfour.com](mailto:contact@synapticfour.com)
