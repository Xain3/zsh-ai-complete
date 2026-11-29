# Archived benchmark artifacts

- `judge-panel-v1-raw-judgments.tar.gz` stores four raw Jev/OpenAI judgments and severity JSONL files removed from the active panel directory after checksum verification. Extract into `benchmarks/judge-panel-v1/` to rebuild summaries.
- `judge-panel-v1-raw-judgments.json` records original sizes and SHA-256 hashes plus the archive hash.
- `local-judge-smoke-snapshots/` contains machine-specific local model inventory/smoke outputs and one Winnow 12B single-case pilot result. `SHA256SUMS` records their hashes. Setup instructions remain at `benchmarks/judge-shell-completions/local-judges/SETUP.md`.

Canonical run JSONL inputs and `exported-results/` remain in place because the Parquet manifest identifies them as dataset sources.
