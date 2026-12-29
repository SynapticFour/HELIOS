#!/usr/bin/env bash
# Run a small workflow, seal it, and check the RO-Crate export with the official validator.
# Needs the network: the validator reads the JSON-LD contexts from w3id.org.
#   pip install -e . snakemake roc-validator && scripts/validate-crate.sh
set -euo pipefail

WORKDIR="$(mktemp -d "${TMPDIR:-/tmp}/helios-crate.XXXXXX")"
trap 'rm -rf "$WORKDIR"' EXIT
cd "$WORKDIR"
export HOME="$WORKDIR" HELIOS_KEY_DIR="$WORKDIR/keys" HELIOS_KEY_PASSPHRASE=throwaway

printf 'chr1\t1\n' > in.txt
cat > Snakefile <<'EOF'
rule a:
    input: "in.txt"
    output: "results/out.txt"
    shell: "cat {input} > {output}"
EOF
helios key generate > /dev/null
helios snakemake-wrap -- snakemake -c1
report="$(ls helios-reports/*.json)"
helios verify "$report" --files
helios report "$(basename "$report" .json)" --format rocrate
rocrate-validator -y validate --profile-identifier workflow-run-crate-0.5 \
  --requirement-severity required --skip-availability-check --no-paging "${report%.json}"
