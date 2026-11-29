# Local judge setup

Configured November 28, 2026 in Ubuntu WSL.

The CPU API is available at http://127.0.0.1:11436 from WSL. The enabled systemd service is ollaya-cpu.service. It uses Ollaya 0.18.0 from /opt/ollaya-judges/v0.18.0/bin/ollaya, 12 CPU threads, and one loaded model at a time. Models unload after five idle minutes. It shares /usr/share/ollaya/.ollaya/models with the original Ollaya service at port 11435, which retains runtime 0.7.5.

## Installed judges

| Model | Format | Download | Warm smoke request |
|---|---|---|---|
| pplx-decider:flash | ONNX, F32 execution | 9.11 GB | 3.1–3.3 seconds |
| winnow:12b | GGUF Q8_0 | 12.67 GB | 7.0–7.1 seconds |
| jeb:4b | GGUF Q8_0 | 4.61 GB | 2.0–2.2 seconds |

These timings cover one short prompt and one three-way question. Perplexity and Winnow passed all four basic smoke cases. Jeb passed 2/4, accepting a variable assignment and a no-op as fully fulfilling a directory-printing request. Its initial setup is functional, but its task-fulfillment grading needs further calibration. They are setup checks, and broader rubric calibration remains necessary. Longer inputs and more questions require separate measurement. GPU offloading and custom quantization have not been configured.

installed.json records exact manifests. The three smoke JSON files retain requests' commands, expected labels, responses and timings. All commands were treated as quoted grading data.

## Use from WSL

    OLLAYA_HOST=127.0.0.1:11436 /opt/ollaya-judges/v0.18.0/bin/ollaya run pplx-decider:flash --preset triage --format json "I was charged twice. Please refund me."

Use winnow:12b or jeb:4b as the model name to switch judges. Loading the other model evicts the currently loaded judge.

For programmatic use, POST JSON to /api/decide on port 11436 with model, state and questions. The TypeSafe-compatible endpoint is /v1/systemone on the same port. TYPESAFE_BASE_URL=http://127.0.0.1:11436 directs TypeSafe clients to this CPU service. Use a separate client for hosted Jev so its base URL remains explicit.

## Service operations

    systemctl status ollaya-cpu
    journalctl -u ollaya-cpu -n 30
    sudo systemctl restart ollaya-cpu
    sudo systemctl disable --now ollaya-cpu

The service definition is /etc/systemd/system/ollaya-cpu.service. Its runtime release archive was checked against the SHA-256 digest supplied by the GitHub release API before installation.
