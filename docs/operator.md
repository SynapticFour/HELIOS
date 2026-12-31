# Operator reference

How to run HELIOS so the output is actually evidence: fail-closed checks, a trust store, and non-zero exits on failure. Architecture: [ARCHITECTURE.md](ARCHITECTURE.md). Decisions: [0001](decisions/0001-fail-closed-evidence.md), [0002](decisions/0002-trust-store.md), [0003](decisions/0003-static-signed-report.md), [0004](decisions/0004-complete-run-record.md).

HELIOS is **not** a certification.

---

## Signing keys

```bash
export HELIOS_KEY_PASSPHRASE='use a real secret'
helios key generate
```

- Private key: `~/.helios/keys/helios.key` (mode `0600`, directory `0700`)
- Public key: `~/.helios/keys/helios.pub` — this is the trust-store entry
- Without a passphrase, generation refuses unless you pass `--allow-unencrypted` (throwaway/dev only)
- A public demonstration uses its own key, not a production key. The passphrase is `HELIOS_KEY_PASSPHRASE`. Visitors verify with that key's `*.pub` in the trust store.

Verification **never** trusts the PEM embedded in a report. It loads `*.pub` from `trusted_keys_dir` (default `~/.helios/keys`, overridable with `HELIOS_KEY_DIR`). To accept another lab’s signed JSON, install their `.pub` into that directory first.

`helios run` signs by default. Missing key → exit 1. `--no-sign` is explicit and still fails the process if checks fail.

`helios config print` redacts API keys.

---

## Environment variables

| Variable | Purpose |
|---|---|
| `HELIOS_KEY_PASSPHRASE` | Encrypts/decrypts the Ed25519 private key |
| `HELIOS_KEY_DIR` | Directory for `helios key`, and default for `signing_key` and `trusted_keys_dir`. Values set in `helios.toml` win |
| `FERRUM_URL`, `FERRUM_TOKEN` | Address and access token for `helios ferrum` and `helios ferrum-watch`. The token is not written into the record |
| `FERRUM_TOKEN_FILE` | File with that token, for `helios ferrum-watch` |
| `HELIOS_DASHBOARD_API_KEY` | Required for `helios serve` / `make up` |
| `HELIOS_DASHBOARD__API_KEY` | Nested alias (prefer the name above) |
| `HELIOS_*` | Any setting in `helios.toml` (nested with `__`, e.g. `HELIOS_CHECKS__CONTAINER_DIGEST_REQUIRED=false`) |

---

## `helios.toml`

`helios init` copies [helios.toml.example](../helios.toml.example). An empty `checks.enabled` list is an error.

| Key | Default | Notes |
|---|---|---|
| `signing_key` | `~/.helios/keys/helios.key` | Required unless `--no-sign` |
| `trusted_keys_dir` | `~/.helios/keys` | `*.pub` trust store |
| `audit_db` | `~/.helios/helios.db` | SQLite; parent `0700`, file `0600` when chmod works |
| `command_timeout_seconds` | `86400` | Wrapped pipeline timeout (exit 124) |
| `checks.profile` | `general` | `general`: `run_record`, `container_pinning`. `human-genetics`: also `reference_genome`, `mane_transcripts`, `vus_rate` |
| `checks.enabled` | not set | Names single checks and replaces the profile. `crypt4gh_output` and `ferrum_wes_outputs` are in no profile |
| `checks.containers_required` | `false` | A run that names no container fails |
| `checks.container_digest_required` | `true` | Tag without `@sha256:` fails |
| `checks.vus_warn_threshold` / `vus_fail_threshold` | `0.40` / `0.70` | Fraction, not percent |
| `export.include_rocrate` | `false` | Also emit RO-Crate beside JSON/PDF |
| `export.ai_act_fragment` | `false` | Opt-in stub in a second file, `<run-id>.ai-act-fragment`. Not Art. 10/11 docs, not sealed |
| `dashboard.allow_delete` | `false` | |
| `dashboard.max_import_bytes` | `10485760` | Import body limit |

---

## What a record holds

| Part | Nextflow | Snakemake | miniwdl, and WDL in Ferrum |
|---|---|---|---|
| Inputs | files linked into the tasks' folders from outside `work/`, files named by parameters | back from the results through Snakemake's metadata to files that no rule wrote | files named by the calls, downloaded ones too |
| Workflow | `*.nf`, `*.config`, `bin/`, `templates/`, git commit | Snakefile, `*.smk`, `rules/`, `scripts/`, `envs/`, `config/`, git commit | the `.wdl` files miniwdl kept |
| Engine version | `.nextflow.log` | log of the run, or `snakemake --version` | `workflow.log` |
| Containers | trace, or each task's `.command.run` | metadata. Conda environments: hash of the definition | `task.log`, with the digest that was used if Docker ran it |

In Ferrum also CWL and Cromwell:

| Part | CWL (cwltool) | WDL with Cromwell, Ferrum 0.5.23 or newer |
|---|---|---|
| Inputs | files named in the request and in the steps' commands, fetched ones too | files named by the calls, fetched ones too |
| Workflow | the file and what it names with `run`, `$import`, `$include`, if they lie on this machine | the file and its imports, if they lie on this machine. From an address: the main file, and a note if it imports others |
| Engine version | `stderr.txt` | `cromwell-metadata.json` |
| Containers | each step's command in `stderr.txt`, without digest | the same file, with the digest only if Cromwell looked it up |

What was not found stands under `gaps`, with the reason. Files are named with path, size and SHA-256. All inputs are read once for that, which takes time with large ones.

Values of options and parameters whose name contains token, password, secret, credential or `api_key` are masked. Addresses lose user, password, query and fragment. Do not pass secrets under other names.

### Ferrum

```bash
export FERRUM_URL=https://ferrum.example.org FERRUM_TOKEN=...
helios ferrum <run-id>
```

It asks Ferrum for the finished run, the origin graph and the checksums of its data. It starts and changes nothing. Run it on Ferrum's machine and the files in the run's folder are hashed as well, containers and engine version are read, and an input that differs from the checksum Ferrum has registered fails the record. From elsewhere, use `--workflow-file` for a local copy of the workflow.

#### Every run, without a command

```bash
helios ferrum-watch --url http://127.0.0.1:8080 --runs-dir /srv/ferrum/runs
```

It keeps running, asks Ferrum every 30 seconds for runs that have ended (`--interval`) and seals each one once, failed runs as well. Nothing in the workflow or in Ferrum is changed.

- **The run folders:** `--runs-dir` (or `FERRUM_RUNS_DIR`) names the folder that Ferrum calls `FERRUM_WES_WORK_DIR`. Without it a successful run is found by the paths in its result list. A failed run has no such list, so its record would lack engine, containers and workflow.
- **Reports:** `<run-id>.json` in `export.output_dir`. A run counts as sealed when its report is there. After a stop or a restart of either side, the missing ones are caught up on.
- **Old runs** are sealed at the first start, with the time at which that happened, and their files are read for it. `--since 2027-01-01` leaves out what ended earlier.
- **A run that has just ended** waits for the next round or for a minute, because Ferrum lists the results a moment after the end.
- **Sign-in:** `--token-file` (read again in every round) or `FERRUM_TOKEN`. An administrator's token shows all runs, anyone else's their own.
- **A run that Ferrum refused** never started and gets no report. That is logged.
- **A run that cannot be sealed** is logged once and tried again in every round. The others go on. Without a signing key the command does not start.
- `--once` does a single round, for cron. Exit 1 if Ferrum did not answer or a run could not be sealed.

Run it as its own user, not as Ferrum's, so that whoever controls Ferrum does not also hold the signing key. A service file and a compose overlay are in [Ferrum's repository](https://github.com/SynapticFour/Ferrum/blob/main/docs/PROVENANCE.md).

---

## Checks (fail-closed)

If a check cannot prove the named property, it **fails or skips**. Skip and info are excluded from the score. Nothing scored → score `null`, never 100.

| ID | Passes only when |
|---|---|
| `RUN-RECORD-001` | The run finished, and inputs, workflow, engine version, software and results are named. Failed run, or no inputs, workflow or results → fail. Other gaps → warn |
| `SEC-CONTAINER-001` | At least one container ref, all with a full `@sha256:` digest (default). Reads `*.nf`, `*.smk`, `*.config` and `Snakefile` at any depth, except `work/` and hidden folders. No container → skip, or fail with `containers_required` |
| `GA4GH-CRYPT-001` | Genomic outputs start with Crypt4GH magic bytes (suffix ignored) |
| `CLIN-VUS-001` | Rate among variants with one of the five ACMG classes. Conflicting and `not_provided` entries are reported as `excluded`, not counted. No data → skip |
| `GA4GH-REF-001` | In every BAM/CRAM, the `M5` of chr1/chr22 is a known sequence of the required assembly (`GRCh38` or `GRCh37`). File names and URLs do not count. No `M5` or no artifact → fail |
| `GA4GH-MANE-001` | VCF transcript IDs vs cached NCBI MANE list |
| `CLIN-ACCESS-001` | Solum `solum-audit-helios-chain-v1` hash chain verifies **and** ≥1 clinical-plane event |
| `GA4GH-WES-DRS-001` | Ferrum WES outputs are DRS ids, named in `ferrum_wes_outputs`, `wes_output_drs_ids`, `output_drs_uris` or `wes_outputs`. A `drs://` URI elsewhere counts as an input. No WES context → skip. Local files alone fail when WES is claimed |

`helios run`, `helios ferrum` and `helios validate` exit **1** if any enabled check fails. A failed pipeline gets a sealed record with `run_state: failed`, and HELIOS exits with the pipeline's own code.

---

## CLI

| Command | Behavior |
|---|---|
| `helios run -p nextflow\|snakemake\|miniwdl` | Wrap optional command, audit, sign, export. Exit 1 on check fail. For miniwdl, `--work-dir` is the run's folder |
| `helios ferrum <run-id>` | Seal a finished Ferrum run |
| `helios ferrum-watch` | Keep running and seal every finished Ferrum run once. `--once` for cron |
| `helios verify <file>` | Check a report you received. `--files` also compares the files it names |
| `helios validate <run-id>` | Verify signature against the trust store, re-run checks on stored paths, compare the files. Exit 1 on bad sig, check fail or changed file |
| `helios key generate` | Requires passphrase or `--allow-unencrypted` |
| `helios config print` | Effective config with secrets redacted |
| `helios solum-audit --export …` | CLIN-ACCESS-001 + sign; `--output-dir` overrides the report directory; exit 1 on check fail writes no signature |
| `helios publish-report` | Opt-in copy of the newest signed report into a static directory. Reports about failed runs, unsigned, untrusted, or API-key-bearing files are refused. Does not open `/api/v1` |
| `helios snakemake-wrap -- …` | Runs Snakemake, then the same as `helios run -p snakemake` |
| `helios serve` | Requires `HELIOS_DASHBOARD_API_KEY`. Compose publishes `127.0.0.1:8765` |

---

## Dashboard

- Auth: `X-API-Key`, `Authorization: Bearer`, or HTTP Basic password
- Browser prompts for the key and keeps it **in memory** (not `sessionStorage`)
- No CDN scripts or webfonts
- Signed import must match the trust store; unsigned import needs `allow_unsigned=true`

---

## Local quality gates

```bash
make test    # ruff + mypy + pytest --cov=helios --cov-fail-under=80
```

`requirements.lock` is the last frozen install used for release checksums. CI installs from `pyproject.toml` extras.
