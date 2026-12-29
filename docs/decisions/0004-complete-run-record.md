# ADR 0004 — A record says what ran on what, and what it does not know

- Status: Accepted
- Date: 2026-12-29

## Context

A trial with one real Snakemake run and one real Nextflow run showed that the seal held and that too little was under it. Neither record named the input file or the workflow. Snakemake 9 metadata was misread, because its files carry no `.json` ending. The time of signing could be changed, and a line could be added to the file, without breaking the seal. A healthy run without human data got grade F. A failed run left no trace. Ferrum runs could not be read at all.

## Decision

1. **Schema 2.0.** New fields: `run_state`, `exit_code`, `workflow` (files with hashes, repository, commit, whether files differed from it), `engine`, `platform`, `configuration_files`, `reported_inputs`, `reported_outputs`, `gaps`, `helios_version`, `signed_at`.
2. **Measured and reported stay apart.** `input_files` and `output_files` hold what HELIOS hashed. `reported_*` holds checksums that a platform such as Ferrum stated, with its name.
3. **`gaps` names what is missing and why.** A record without inputs, workflow or results fails `RUN-RECORD-001`. Other gaps warn.
4. **The seal covers the file, not the known fields.** Verification takes the file's own content with `signature` set to null. An added field, a name that occurs twice, or a signature block that disagrees with the record breaks it. `signed_at` stands in the record itself.
5. **Failed runs are recorded and sealed as failed.** This replaces the last sentence of the decision in ADR 0001. `publish-report` refuses them.
6. **Checks by purpose.** Profile `general` is the default: `RUN-RECORD-001` and `SEC-CONTAINER-001`. Profile `human-genetics` adds GRCh38, MANE and VUS. The report shows counts, no letter grade. The API keeps `grade` for old clients.
7. **HELIOS reads Ferrum over HTTP** (`helios ferrum`). Four read-only calls: run, service info, origin graph, objects. If the run's folder is reachable, the files are hashed too and compared with Ferrum's checksums. HELIOS still starts and changes nothing there.
8. **RO-Crate as Workflow Run Crate 0.5** on RO-Crate 1.1, the version that Galaxy and nf-prov write. 0.6 needs RO-Crate 1.3.

## Consequences

- Reports of 0.1.x stay valid. `helios verify` says that their time of signing is not protected.
- HELIOS 0.1.x cannot verify new reports. A verifier that takes the whole JSON with `signature` set to null, as the public demo's page does, needs no change.
- A run without containers skips `SEC-CONTAINER-001` instead of failing it. `RUN-RECORD-001` warns. `checks.containers_required = true` brings the failure back.
- Hashing large inputs takes time: every input is read once.
- Secrets: values of options and parameters named like a token, password or key are masked, and addresses lose user, query and fragment. A secret under a harmless name is not recognised.

## Not covered

- Time comes from the machine that signs. There is no outside time stamp (RFC 3161).
- Inputs of Nextflow runs whose tasks do not run on a shared disk are not found. The record says so.
- Snakemake's database backend is not read. The record says so.
- The folder of Cromwell and CWL runs in Ferrum is not read. Data and workflow address are recorded, engine version and containers are a gap.
