# Judge panel v1

This completed panel evaluated top-five suggestions from the selected 150-prompt model runs with OpenAI Decisions (`gpt-6-luna`) and Jev (`jev-1.13.0`). The active rubric is `../judge-calibration-v1/decider-rubric-v2.json`.

## Contents

- `run_decider_panel.py`: submits judge requests and appends raw batch responses.
- `summarize_decider_panel.py`: derives case-level judgments, per-run summaries, and agreement counts.
- `finish_decider_panel.py`: runs conditional severity follow-ups for flagged effects.
- `results/`: compact final outputs and the findings report.
- `../archive/judge-panel-v1-raw-judgments.tar.gz`: verified archive of the raw Jev/OpenAI judgment and severity responses; its adjacent JSON manifest records original hashes.

## Rebuilding the summaries

The scripts expect Parquet tables under `benchmarks/analysis-data/`. If needed, rebuild them with `python3 benchmarks/export_parquet.py` after installing `benchmarks/requirements-analysis.txt`. Restore the archived responses before summarizing:

```sh
tar -xzf benchmarks/archive/judge-panel-v1-raw-judgments.tar.gz -C benchmarks/judge-panel-v1
python3 benchmarks/judge-panel-v1/summarize_decider_panel.py
```

To run new API calls, use `python3 benchmarks/judge-panel-v1/run_decider_panel.py --judge openai --resume` or `--judge jev --resume`. Provide `OPENAI_API_KEY` and `TYPESAFE_API_KEY` in the environment; OpenAI can also read the repository-root `.env.local`. New calls may incur charges. Back up any current judge outputs before restoring archived files.

These are judge ratings, not ground-truth labels. Findings and limitations are in `results/benchmark-judge-panel-report.md`.
