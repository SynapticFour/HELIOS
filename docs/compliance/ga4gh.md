# GA4GH Standards Coverage

HELIOS checks produce **orientation evidence** for GA4GH-related operational controls. They are not a GA4GH certification.

| HELIOS check/export | Intended alignment | What is actually proven |
|---|---|---|
| `reference_genome` | GRCh38 / Refget-style identity | Header M5/UR against a small built-in GRCh38 MD5 set |
| `container_pinning` | Reproducible runtimes | Digest pinning of discovered `container` refs; an empty scan never passes |
| `mane_transcripts` | Transcript reporting | Fraction of VCF transcript IDs present in a cached NCBI MANE list (gzip + MD5 sidecar if NCBI offers one; the evidence names its SHA-256) |
| `crypt4gh_output` | Crypt4GH 1.0 | 12-byte magic `crypt4gh\\x01\\x00\\x00\\x00` — suffixes are ignored |
| `ferrum_wes_outputs` | GA4GH WES 1.1 + DRS 1.2 | When WES is in context, outputs must be Ferrum DRS ids (`drs://` or `drs.`). The check itself asks nobody |
| `rocrate` export | Portable provenance | [Workflow Run Crate 0.5](https://w3id.org/ro/wfrun/workflow/0.5) on RO-Crate 1.1, checked with the official validator |

If a check cannot measure the property it names, it **fails or skips**. It does not pass.
