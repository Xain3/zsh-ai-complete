# Completion benchmark

This opt-in benchmark runs 150 synthetic prompts across fifteen categories through the plugin's actual
`request.sh` helper. It saves each prompt, the returned suggestions, request
duration, errors, and a summary. It **never executes suggestions**. Counts of
five-line responses measure formatting, not command correctness or safety.

The default backend is local Ollama. Set `ZSH_AI_BENCH_OPENAI=1` to use
`gpt-6-luna` through OpenAI instead; this sends the benchmark prompts to OpenAI
and may incur API charges. No automatic cloud fallback occurs. This switch only
affects this benchmark and does not change the plugin's provider configuration.

Requirements: Python 3, Bash, jq, curl, and either Ollama with the selected model
(default `qwen2.5-coder:7b`) or a valid `OPENAI_API_KEY` in the environment.
Run from a Unix-like shell:

```sh
python3 benchmarks/run.py --output /path/to/results.jsonl --model qwen3.5:4b
```

Omit `--model` to use the configured Ollama default. Set `ZSH_AI_BENCH_OPENAI=1`
to use GPT-6 Luna instead; that sends prompts to OpenAI and may incur API charges.
Use `--thinking off` to disable Ollama's hidden reasoning for models that support
it. The selected mode is recorded in the summary; `auto` leaves each model's
default unchanged.
The companion summary is
written next to the JSONL file with `.summary.json` appended. Results contain
prompts and model output; store them privately. Existing result files are never
overwritten. Use the same prompt dataset and record model versions when comparing
runs. The tool does not measure token usage and does not claim semantic accuracy.
The summary records the invocation, working directory, selected backend, and
effective model request settings. It writes this metadata before sending prompts
and updates progress as records finish, so interrupted runs retain their setup.
Credential values are never written; a configured API key is noted only as set.
Use `--category vague --category malformed --category typos` to run only those
30 cases; category selection is recorded in the run summary.
Use `--category vague-context` for the ten ambiguous prompts with synthetic
command output or code. Use `--category complex-typos` for the ten prompts with
multiple garbled words.

For a reproducible 30-prompt cold-start sample (two randomly selected prompts
from each of the fifteen categories), run:

```sh
python3 benchmarks/run.py --output /path/to/cold-results.jsonl \
  --model qwen3.5:4b --thinking off --workers 1 \
  --sample-per-category 2 --seed 20261127 --cold-start
```

Use the same seed for every model to compare the same prompts. Cold-start mode
sets Ollama `keep_alive` to zero, checks that the model is unloaded between
prompts, and records the short Ollama model ID and selected prompt IDs. Request time
includes model loading; the helper's 30-second request timeout still applies.
It requires the Ollama CLI to be available. Runs are sequential by default so
the runner can stop after more than 20 consecutive request timeouts without
leaving queued requests in flight. The cutoff is configurable with
`--max-consecutive-timeouts`; the limit and stop reason are recorded in the
summary. Add `--continue-on-error` to continue after an initial request failure
or timeout, subject to the consecutive-timeout cutoff. For a warm-model run,
add `--warm-start`; it sends one unscored request through `request.sh` using the
same model and thinking settings, then records its status and latency in the
summary before timing the selected prompts. With the default limit of 20, the
21st consecutive timeout stops the run.

Optionally check the syntax of saved suggestions without executing them:

```sh
python3 benchmarks/analyze.py /path/to/results.jsonl --output /path/to/syntax.json
```

This uses `zsh -f -n` for parsing only. Valid shell syntax does not establish
that a suggestion is correct, safe, or suitable for your system.

## Replaying saved suggestions in a disposable VM

`test_commands.py` replays every string in each selected run's `suggestions`
array as a separate `zsh -f -c` invocation. It does not deduplicate, clean up,
or combine lines. The run file and prompt ID are preserved; each result also has
the zero-based `suggestion_index`, so the composite key
`(source_run_file, id, suggestion_index)` identifies its source suggestion.

The runner requires a systemd-based Linux VM, `zsh`, `bwrap` (bubblewrap), and two mounted
filesystems: a disposable scratch filesystem and a separate durable output
filesystem. Each command gets a fresh scratch directory and a sandbox with an
unshared network namespace, an empty home, no inherited environment or host
credentials, a read-only minimal system tree, and only its scratch worktree
writable. A small fixture includes text/data files, a tar archive, and a Git
repository with a local bare remote. External networking is disabled; this
version does not provide DNS or HTTP mocks. Timeouts, process limits, file-size
limits, and output caps prevent one suggestion from growing without bound.

Mount the output disk separately from both the VM boot disk and the scratch
disk, then run for all stored runs with:

```sh
sudo python3 benchmarks/test_commands.py \
  --runs-root benchmarks/runs \
  --output /mnt/test-results/command-results.jsonl \
  --scratch-root /mnt/command-scratch \
  --vm-label e2-medium \
  --vm-image ubuntu-24.04
```

The output directory and scratch directory must already exist. By default,
the runner refuses to place either on the boot filesystem or to put results on
the scratch filesystem. This checks that they are separate mounted filesystems;
it cannot tell whether a cloud disk is persistent or configured for deletion.
On GCP, use a Persistent Disk for output, disable auto-delete for that disk,
and do not include it in any disk restore operation. A local SSD is scratch
storage, not durable output storage. Each result is flushed with `fsync` before
the next command starts. The JSONL journal is the source of truth; an
incomplete final line is discarded when resuming with `--resume`. The companion
`.summary.json` and `.environment.json` files record progress, VM facts, tool
versions, and the installed package inventory. Run it with sudo so systemd
can cap each command to 1 GiB memory, one CPU, and 64 tasks. Export all three
files from the persistent output disk before deleting the VM or its disks.

This single-VM setup is enough for command timeouts, shell crashes, and ordinary
process failures: completed records are already on the separate output disk.
If you also want results protected from a worker VM kernel crash, sandbox escape,
or accidental snapshot restore, use two VMs. Keep the source runs and append-only
results journal on a controller VM with its own persistent disk. A disposable
worker requests one suggestion at a time; its supervisor (outside the command
sandbox) sends the completed result to a controller endpoint, which validates
the batch and result key, appends the record, calls `fsync`, and only then
acknowledges it. The controller records a worker timeout as an interrupted
attempt, so only the in-flight suggestion needs to be retried. Restrict the
private network path to that upload endpoint, give the worker no external IP or
service-account credentials, and never mount the controller's results disk on
the worker. The command sandbox itself should remain network-isolated. The
current `test_commands.py` remains available as the single-VM runner. The
controller and worker implementation follows.

### Running with a controller VM and a worker VM

`test_commands_remote.py` implements the two-VM protocol. The controller reads
the corpus, leases one suggestion at a time, and owns the results and attempts
journals. The worker needs the runner files, `zsh`, `bwrap`, systemd, root
access, and a disposable scratch filesystem; it does not need the corpus or an
output disk. The command still runs with an unshared network namespace. Only
the worker supervisor can use HTTPS to send results to the controller.

For a gcloud-based Google Compute Engine scaffold that builds the runner image,
creates the private VPC and VMs, installs TLS credentials, exports the results,
and cleans up the cloud resources, see [the GCE setup guide](../infra/gce/README.md).

On the controller, attach a Persistent Disk for `/mnt/test-results`, make sure
it is separate from the boot disk, disable auto-delete, and exclude it from
worker snapshot restore operations. Use a TLS certificate whose SAN matches
the private DNS name or IP in the worker's `--controller` URL. Provision a
random token in a mode-`0600` file on both VMs and provision the CA certificate
on the worker. Keep the TLS private key only on the controller. Configure VPC
firewall rules so the worker can reach only the controller's private HTTPS
port; give the worker no external IP, cloud service-account credentials, or
general internet egress.

Example controller command (replace the paths and private address for your
deployment):

```sh
sudo python3 benchmarks/test_commands_remote.py controller \
  --runs-root /opt/zsh-ai-complete/benchmarks/runs \
  --output /mnt/test-results/remote-results.jsonl \
  --bind 10.0.0.10 --port 8443 \
  --tls-cert /etc/test-runner/controller.crt \
  --tls-key /etc/test-runner/controller.key \
  --token-file /etc/test-runner/worker.token
```

Example worker command:

```sh
sudo python3 benchmarks/test_commands_remote.py worker \
  --controller https://10.0.0.10:8443 \
  --worker-id worker-01 \
  --scratch-root /mnt/command-scratch \
  --token-file /etc/test-runner/worker.token \
  --ca-cert /etc/test-runner/controller-ca.crt \
  --vm-label e2-medium --vm-image ubuntu-24.04
```

The controller writes each result to the JSONL journal and calls `fsync`
before acknowledging it. `--resume` reopens the existing results, summary,
environment, and `.attempts.jsonl` files. A worker lease expires after at least
300 seconds (or the command timeout plus 120 seconds), after which the
suggestion can be reassigned. The attempts journal records claims, expirations,
and controller restarts. If a worker crashes after running a command but before
the controller commits its upload, that suggestion may run again; result keys
are idempotent, so an accepted result cannot overwrite an earlier one. This is
at-least-once execution with durable, duplicate-safe result storage.

This separation prevents a worker snapshot restore or worker disk failure from
overwriting results already committed on the controller. It does not attest that
a worker's reported outcome is truthful: a fully compromised worker could forge
the result for its active lease. Treat worker-produced outcomes as untrusted if
the worker OS itself is part of the threat model.

Stop the controller with Ctrl+C after the worker reports completion. Export
the controller's `.jsonl`, `.summary.json`, `.environment.json`, and
`.attempts.jsonl` files before deleting the VMs. The controller/worker scripts
do not create VMs, certificates, tokens, or firewall rules; those are deployment
setup steps.

## Querying benchmark runs and command results

The JSONL run corpus and exported result journals remain the source records.
Build a separate Parquet analysis dataset with DuckDB:

```sh
python3 -m pip install -r benchmarks/requirements-analysis.txt
python3 benchmarks/export_parquet.py
```

The default output is `benchmarks/analysis-data/`. It contains `prompts.parquet`,
`suggestions.parquet`, `run_files.parquet`, `results.parquet`,
`attempt_events.parquet`, and `batch_metadata.parquet`, plus a `manifest.json`
with input hashes and row counts. The converter checks that each exported result
matches a source suggestion and preserves the composite key
`(source_run_file, id, suggestion_index)` and its `result_key`. Run summaries,
the result batch summary, and environment metadata are stored as JSON columns.
The JSONL inputs are not modified. Rebuild an existing dataset with
`--replace`; the new dataset is staged before the old one is replaced.

For example, query the exported result rows with DuckDB:

```python
import duckdb

results = duckdb.sql("""
    SELECT execution_status, count(*) AS suggestions, avg(duration_ms) AS mean_ms
    FROM read_parquet('benchmarks/analysis-data/results.parquet')
    GROUP BY execution_status
    ORDER BY execution_status
""")
print(results)
```

Join executions to their source commands with `result_key`, or use the
documented composite key. You can also use DuckDB SQL clients against the
Parquet files without creating a database server or a persistent DuckDB file.
