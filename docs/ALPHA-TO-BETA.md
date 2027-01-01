# HELIOS maturity: how it left Alpha (K1)

**Status:** Early use, as the [README](../README.md) says. This page is the older checklist and is kept as a record. Early use is not release-frozen and not certified.
**Org plan:** Workstream K1 · Strategic roadmap Phase 1
**Related:** [RELEASING.md](../RELEASING.md) · [solum-ingest.md](solum-ingest.md) · Showcase Evidence Pack

HELIOS is the **shared signed evidence surface** for the commercial spine. It is not a certification product.

---

## What had to be true

| # | Exit item | Status |
|---|-----------|--------|
| 1 | Solum audit ingest → signed report documented + CI/fixture covered | **Done** (F5/F6) |
| 2 | Evidence Pack field → auditor/ethics question map published (non-cert) | See Showcase `docs/for-customers/evidence-pack-auditor-map.md` |
| 3 | Threat model + IR runbook current | **Done** |
| 4 | SBOM / lockfile on release path | **Partial** — CycloneDX SBOM + `requirements.lock` checksums. The JSON “attestation” is unsigned provenance, not in-toto. |
| 5 | `v0.1.0` tagged **and** published to PyPI | **Done** — 0.1.0, **0.1.1**, **0.1.2**, **0.1.3**, **0.1.4**, **0.2.0** and later versions. https://pypi.org/project/helios-audit/ |
| 6 | README Status badge flipped Alpha → Beta only after 1–5 | **Done** — the README says Early use |

## Explicitly not required for Beta

- Formal ISO/EHDS certification language
- Managed SaaS dashboard as default
- Replacing customer QMS sign-off

## When Beta is declared

Update README badge, website HELIOS copy if needed, and the internal founder release-frozen scorecard (private; not a public GitHub artefact).
