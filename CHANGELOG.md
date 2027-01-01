# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/).

## [Unreleased]

Found by following the guides as a new user.

### Added

- `helios --version`.

### Fixed

- The guides install into a Python environment of its own. On Ubuntu and Debian `pip install` refuses anything else, and the next command, `make prove`, did not find `pytest`.
- No more warning about `typer[all]` during installation.

## [0.4.1] - 2026-12-31

### Fixed

- **Inputs of a Nextflow task that lie in a folder of the task are found.** Many nf-core steps ask for `input1/reads.fastq.gz`. HELIOS looked only at the top of each task's folder, so such files were not hashed. In Ferrum the record then failed, because no file read had the registered checksum. Found with nf-core/viralrecon.

## [0.4.0] - 2026-12-31

### Added

- **CWL and Cromwell runs in Ferrum have a full record.** Until now HELIOS knew neither the engine's version nor the containers of such a run and said so. For CWL it reads what cwltool printed: version, each step's container, the files the steps were given. For Cromwell it reads the metadata file that Ferrum asks for from 0.5.23 on. The files that the engine fetched are hashed and compared with the checksums Ferrum has registered, as for miniwdl and Nextflow. Neither engine names the digest behind an image tag, so a tag counts as not pinned.

### Security

- **A key in the path of an address no longer reaches a report.** Addresses were cleaned of user, password and query, not of a signed key that stands between two slashes. Ferrum will hand such links to Nextflow, because nf-core pipelines take only addresses that end in the file's name. Update HELIOS before Ferrum 0.5.23 if you run Nextflow.

## [0.3.0] - 2026-12-31

### Added

- **`helios ferrum-watch` seals every finished Ferrum run on its own.** Until now somebody had to call `helios ferrum <run-id>` for each run, and a record that depends on being remembered has holes. The command keeps running, also when Ferrum is away for a while, writes one report per run, and catches up on what is missing after a restart. Failed runs are sealed as failed. Nothing changes in the workflow or in Ferrum. Details: [docs/operator.md](docs/operator.md#every-run-without-a-command).
- `FERRUM_TOKEN_FILE` / `--token-file` for a token that is renewed while the command runs.

## [0.2.0] - 2026-12-30

A record now says what ran on what. Found by sealing one real run each with Snakemake 9,
Nextflow 25.10 and Ferrum 0.5.19. Reasons: [ADR 0004](docs/decisions/0004-complete-run-record.md).
**New record format (schema 2.0).** Old reports stay valid.

### Security

- **The time of signing was not under the seal.** `signed_at` could be changed in a report and `helios verify` still accepted it. It now stands in the record itself. For old reports `verify` says that their time is not protected.
- **A line added to a report did not break the seal.** Unknown fields were dropped before checking. The seal is now checked over the file as it is, in `verify`, `publish-report` and the dashboard import. A name that occurs twice is refused.
- The embedded public key has to be the one that the fingerprint names.
- Secrets in command lines, parameters and addresses are masked before they reach the record.

### Added

- **Inputs, workflow and engine in every record.** Nextflow and Snakemake records named neither the input files nor the workflow. Now: input files, workflow files with repository and commit, engine version, run state and exit code.
- **`gaps`:** what the record does not say, and why. `RUN-RECORD-001` fails without inputs, workflow or results.
- **`helios ferrum <run-id>`** seals a finished Ferrum run and compares what the engine read with the checksums Ferrum has registered.
- **miniwdl:** `helios run -p miniwdl --work-dir <run folder>`.
- `helios verify --files` compares the files that a report names. `helios validate` always does.
- `checks.profile` and `checks.containers_required`.

### Changed

- **Failed runs are recorded and sealed as failed.** They left no trace before. `publish-report` refuses them.
- **Default checks fit any workflow.** GRCh38, MANE and VUS run with `checks.profile = "human-genetics"` or when named in `checks.enabled`. A config file that names its checks behaves as before.
- **A run without containers no longer fails `SEC-CONTAINER-001`,** it is skipped, and `RUN-RECORD-001` warns. `checks.containers_required = true` brings the failure back.
- No letter grade in terminal, PDF and dashboard. The API still returns it.
- **RO-Crate export follows Workflow Run Crate 0.5** and holds the main workflow file. The mapping of checks to ISO pages is gone, and so is the PDF table that listed ISO 15189 as covered without a check for it.
- The AI Act fragment goes into its own file. It was in the report without being sealed.
- Logs, traces and settings moved from `input_files` to `configuration_files`.

### Fixed

- **Snakemake 9 metadata was misread.** Its files are JSON without the ending; rule names, inputs and containers were lost.
- Nextflow: containers are found without a container column in the trace, traces in the results folder are found, and the engine version is read.
- `snakemake-wrap` said "Snakemake exited with code 1" when only a check had failed, and wrote no report file.
- **A tag that does not match the version stops the release.** `v0.1.5` carried 0.1.4 inside and never reached PyPI.

## [0.1.5] - 2026-12-26

### Changed
- **The dashboard is the same dark as everything else.** Its palette was its own; it is
  the console theme the other Synaptic Four interfaces use, with Instrument Sans and
  JetBrains Mono served from the dashboard's own static files and a `:focus-visible`
  style, of which there had been none. The weakest text pair went from 4.62:1 to 5.24:1,
  and seventeen parametrised tests hold the palette so it cannot drift back.

- `ci.yml` runs on every pull request and on every push to `main`, no longer only by hand.

## [0.1.4] - 2026-12-17

**Reports from 0.1.3 and older can say more than was measured.** Run the checks again where it matters. Some runs that passed will now fail.

### Security

- **GA4GH-REF-001 took GRCh37 for GRCh38.** The MD5 listed as GRCh38 chr22 was the one of GRCh37, so a GRCh37 BAM passed and was signed as GRCh38. The letters `grch38` in any URL were enough too, and only the first file was read. Now the `M5` of chr1/chr22 decides, in every file, for both published GRCh38 variants (NCBI and UCSC/Ensembl). `reference_genome_required` also accepts GRCh37. **A header without `M5` fails.**
- **GA4GH-CRYPT-001 overlooked compressed files.** A plain `.vcf.gz` or `.fastq.gz` beside an encrypted BAM still gave "all outputs encrypted". DRS inputs in nested parameters are recognised.
- **GA4GH-WES-DRS-001** took any `drs://` URI, inputs included, as an output id.
- **SEC-CONTAINER-001** did not look into `conf/` and other folders, and accepted `@sha256:abcd`. `pinned` in the report now means the same as in the check.
- **CLIN-VUS-001** counted ClinVar's "conflicting" entries as pathogenic and `not_provided` as classified, which lowered the VUS rate.
- **CLIN-ACCESS-001** repeated the `record_count` of the file without checking it. It also counts Solum's `data.read` events now.
- `info` results no longer score like a pass. A run in which nothing was measured has the status `unscored`, not `pass`.
- The Nextflow hooks no longer sign a run that reported an error.

### Fixed

- `command_timeout_seconds` also stops a command that prints nothing.
- `HELIOS_KEY_DIR` applies to signing, verification and `helios key show`, not only to `helios key generate`. The example config no longer sets the two key paths.
- One broken `*.pub` in the trust store no longer blocks all verification. A malformed signature counts as invalid.
- The MANE cache takes v1.10 over v1.9, and the evidence names the SHA-256 of the list that was used.
- `GET /api/v1/runs` sends `X-Helios-Scan-Truncated: true` if a status or score filter stopped after 50,000 records.

### Removed

- `AuditStorage.count_records`, which nothing used.

## [0.1.3] - 2026-12-10

- **Security: `requirements.lock`.** `brotli` 1.2.1 (GHSA-9v8h-qqgm-4m35), `certifi` 2026.11.20 (GHSA-6q48-6c7w-9gw2), `pillow` 13.0.0 (the 12.3.0 image-decoder advisories). WeasyPrint 70 already allows Pillow >= 9.1.0. The GHCR image installs the wheel and resolves these from PyPI at build time.
- The GHCR image installs `helios_audit-*.whl` under its real filename. `pip` rejects a renamed `helios.whl`. The owner in the image tag is lowercased.

## [0.1.2] - 2026-10-03

### Added

- `helios solum-audit --output-dir` overrides `export.output_dir` for that run. A failed `CLIN-ACCESS-001` exits 1 before a signature is written.
- `helios publish-report` copies the newest report into a chosen directory only when the signature verifies and the file does not contain the dashboard API key. `/api/v1` stays authenticated. [ADR 0003](docs/decisions/0003-static-signed-report.md).
- GHCR image publish on `v*` tags and `workflow_dispatch` only (linux/amd64, SBOM, 15 minute cap).
- `make verify-release` is the local gate before a tag. Push to `main` and pull requests run the secret scan and dependency review. Product CI and CodeQL are `workflow_dispatch`. A `v*` tag runs the PyPI release and the GHCR image publish.

### Security

- **WeasyPrint 70.0** — PYSEC-2026-3940 / CVE-2026-55073. Versions before 70.0 could bypass a restrictive `url_fetcher` through `xmp_metadata` or `stylesheets` passed to `write_pdf`. `requirements.lock` now pins 70.0. PDF export is an optional extra; the dashboard API key is still not written into a published report.

### Changed

- README / IDENTITY: Helix/HelixTest are the VERIFY/conformance tools. HELIOS stays evidence/reproducibility. Pointer: https://github.com/SynapticFour/Helix/blob/main/docs/HELIX_VS_HELIOS.md

## [0.1.1] - 2026-08-17

PyPI catch-up: `helios-audit==0.1.1` matches git tag `v0.1.1`. Later `main` may be ahead.

### Changed

- **GA4GH-WES-DRS-001** (`ferrum_wes_outputs`) — when a Ferrum WES run is in context, outputs must be DRS ids (`drs://…` or `drs.`). Local BAM/VCF hashes alone fail. No WES context → skip. Default `helios.toml.example` enables it. HELIOS still does not call Ferrum.
- CI and Release test jobs run `make prove` (sign/tamper; no coverage gate on the subset).
- `docs/PROVE.md`: the 80 % coverage gate is `make test`, not `make prove`.

## [0.1.0] - 2026-08-15

First tagged release of `helios-audit`. Technical audit evidence only — not certification.

### Breaking
- Checks are fail-closed: empty container scans, unproven references, suffix-only Crypt4GH, and empty VUS sets no longer pass
- Skip-only suites grade `N/A` (score `null`), never 100
- `helios run` and `helios validate` exit 1 on failed checks or untrusted signatures
- Signing is required unless `--no-sign`; missing keys error instead of silent unsigned store
- Signature verify uses `trusted_keys_dir` only; embedded PEM is not a trust root
- `helios key generate` requires `HELIOS_KEY_PASSPHRASE` or `--allow-unencrypted`
- Empty `checks.enabled` is an error
- `container_digest_required` defaults to true
- Dashboard bind in Compose is `127.0.0.1:8765`; UI no longer loads CDN scripts or stores the API key in sessionStorage
- CLIN-ACCESS-001 verifies the Solum hash chain and fails when there are zero clinical events

### Added
- `make prove` — unit tests plus a sign/tamper round-trip on a fixture chain (`--no-cov` so the coverage gate does not apply to the subset)
- Trust-store verification (`trusted_keys_dir`)
- Import size limit (`dashboard.max_import_bytes`)
- Command timeout (`command_timeout_seconds`)
- `requirements.lock` and ADRs under `docs/decisions/`
- Operator reference (`docs/operator.md`)
- `make test` / `make lint`
- Core audit record model with Ed25519 signing
- Nextflow trace parser and plugin interface
- Snakemake integration
- Compliance checks: reference_genome, container_pinning, mane_transcripts, vus_rate, crypt4gh_output
- RO-Crate 1.1 export format
- PDF compliance report generation
- Optional EU AI Act Article 11 provenance stub
- Web dashboard with FastAPI backend and vanilla JS frontend
- Docker support

### Security
- `helios config print` redacts API keys
- SQLite DB/dir modes 0600/0700 when the process can chmod
- Gitleaks scans git history; CodeQL runs on PRs; dependency-review is blocking; release runs tests before PyPI
