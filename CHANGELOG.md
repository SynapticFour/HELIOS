# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/).

## [Unreleased]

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
