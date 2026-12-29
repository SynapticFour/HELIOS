# HELIOS documentation

Every document under `docs/`, grouped as a tutorial, how-to guides, reference, and explanation. One line each.

HELIOS seals a copy of an access log and the reports of analysis runs. It writes a signed check trail for a file already on disk. `helios run -- <command>` can also start the command that produces the file. A run is not a certification.

## Tutorial

| Document | What it is |
|----------|------------|
| [GETTING-STARTED.md](GETTING-STARTED.md) | Getting started |
| [PROVE.md](PROVE.md) | Prove HELIOS without a pipeline |
| [quickstart.md](quickstart.md) | Quickstart (5 minutes) |

## How-to guides

| Document | What it is |
|----------|------------|
| [CI.md](CI.md) | CI triggers |
| [INCIDENT_RESPONSE.md](INCIDENT_RESPONSE.md) | HELIOS — Incident Response Runbook |
| [operator.md](operator.md) | Operator reference |
| [solum-ingest.md](solum-ingest.md) | Solum audit ingest → signed HELIOS report |

## Reference

| Document | What it is |
|----------|------------|
| [FOR-EVALUATORS.md](FOR-EVALUATORS.md) | For evaluators |
| [THREAT_MODEL.md](THREAT_MODEL.md) | HELIOS — Threat Model |
| [index.md](index.md) | HELIOS Documentation |

## Explanation

| Document | What it is |
|----------|------------|
| [ALPHA-TO-BETA.md](ALPHA-TO-BETA.md) | HELIOS maturity — Alpha → Beta exit (K1) |
| [ARCHITECTURE.md](ARCHITECTURE.md) | Architecture |
| [DEPENDENCY.md](DEPENDENCY.md) | Dependency care |
| [IDENTITY.md](IDENTITY.md) | Who HELIOS is for |
| [compliance/ai_act.md](compliance/ai_act.md) | EU AI Act (Articles 10 & 11) Mapping |
| [compliance/ga4gh.md](compliance/ga4gh.md) | GA4GH Standards Coverage |
| [compliance/iso15189.md](compliance/iso15189.md) | ISO 15189:2022 Mapping |
| [decisions/0001-fail-closed-evidence.md](decisions/0001-fail-closed-evidence.md) | ADR 0001 — Fail-closed evidence |
| [decisions/0002-trust-store.md](decisions/0002-trust-store.md) | ADR 0002 — Trust-store signatures |
| [decisions/0003-static-signed-report.md](decisions/0003-static-signed-report.md) | ADR 0003 — Static copy of a signed report |
| [decisions/0004-complete-run-record.md](decisions/0004-complete-run-record.md) | ADR 0004 — A record says what ran on what |
| [decisions/README.md](decisions/README.md) | Architecture Decision Records |
| [README.md](README.md) | This index. |

Files outside `docs/` that the same reading needs: [CHANGELOG.md](../CHANGELOG.md), [SECURITY.md](../SECURITY.md), [CONTRIBUTING.md](../CONTRIBUTING.md), [RELEASING.md](../RELEASING.md), [LICENSE](../LICENSE), [CITATION.cff](../CITATION.cff).
