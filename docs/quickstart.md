# Quickstart (5 minutes)

## 1) Install

The public status is Early use. Registry: HELIOS-MATURITY-001. Install from PyPI (see [RELEASING.md](../RELEASING.md)):

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install helios-audit
helios --version
```

The first line makes a Python environment of its own. Ubuntu and Debian refuse `pip install` without one.
In a new terminal, activate it again: `. .venv/bin/activate`.

From a clone:

```bash
git clone https://github.com/SynapticFour/HELIOS.git
cd HELIOS
python3 -m venv .venv && . .venv/bin/activate
pip install -e .
```

HELIOS produces technical audit evidence; it is not a certification or legal determination.

### Optional dashboard

```bash
export HELIOS_DASHBOARD_API_KEY=$(openssl rand -hex 32)
helios serve
# or: make up
```

API routes under `/api/v1/*` require the key (`X-API-Key` or Bearer). `/health` and `/static/*` stay reachable so the UI can load and prompt for the key. The UI keeps the key in memory, not `sessionStorage`. Compose binds `127.0.0.1:8765`.

## 2) Initialize config

```bash
helios init
```

This copies `helios.toml.example`. The default profile `general` checks whether the record is complete and the containers are pinned. `human-genetics` adds GRCh38, MANE and VUS. Full key list: [operator.md](operator.md).

## 3) Generate signing keys

Passphrase-encrypted by default. Without `HELIOS_KEY_PASSPHRASE`, generation refuses unless you pass `--allow-unencrypted` (dev only).

```bash
export HELIOS_KEY_PASSPHRASE='use a real secret'
helios key generate
```

The matching `helios.pub` is the trust-store entry. Verification never trusts a PEM embedded in a report. See [ADR 0002](decisions/0002-trust-store.md).

## 4) Wrap a Nextflow run

```bash
helios run --pipeline nextflow --output-dir ./results -- nextflow run main.nf
```

The record names inputs, workflow, engine, containers and results, and says what it could not find. Exit **1** if any enabled check fails. A failed pipeline is recorded as failed.

A finished run in Ferrum: `helios ferrum <run-id> --url https://ferrum.example.org`. `--no-sign` is explicit and still fails the process on check failures.

## 5) Export and validate

```bash
helios report <run-id> --format json      # or pdf, rocrate
helios validate <run-id>
helios verify <report.json> --keys <dir>  # for whoever receives it
```

`validate` checks the signature against `trusted_keys_dir` (`*.pub`) and re-runs checks on stored paths and compares the files. Exit 1 on an untrusted signature or a failed check.
