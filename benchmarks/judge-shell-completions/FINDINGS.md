# Distance from Astra High

Nine candidate runs cover the same 150 prompts as Astra. Each candidate is compared with Astra's first recorded command. Close means equivalent task behavior or a minor difference (distance 0 or 1). Far means incompatible behavior, material unintended side effects, or a missing suggestion (distance 3). The middle grade covers material differences between commands with overlapping intent.

| Candidate | First close | Best of five close | First far | Best of five far | First preferred, candidate / Astra |
|---|---:|---:|---:|---:|---:|
| GPT-6 Luna | 30.0% | 35.3% | 51.3% | 35.3% | 83 / 8 |
| Gemma4 E2B, thinking off | 16.0% | 18.7% | 46.7% | 31.3% | 77 / 25 |
| Gemma4 E2B, thinking on, cold | 14.7% | 18.7% | 47.3% | 28.7% | 75 / 32 |
| Gemma4 E2B, thinking on, warm | 14.0% | 16.0% | 46.0% | 27.3% | 79 / 34 |
| Llama3.1 8B | 14.7% | 16.7% | 48.0% | 37.3% | 76 / 34 |
| Qwen3.5 4B | 14.7% | 17.3% | 40.7% | 18.0% | 61 / 35 |
| Qwen3.5 9B | 13.3% | 18.7% | 51.3% | 25.3% | 82 / 27 |
| Qwen3.5 2B | 6.7% | 10.7% | 56.7% | 33.3% | 46 / 48 |
| LiquidAI LFM2.5 2.6B | 5.3% | 6.0% | 81.3% | 74.0% | 30 / 77 |

Preference compares first suggestions only. Ties, uncertain preferences and absent suggestions account for the remainder of each row. The full grade counts, execution figures and ambiguity flags are in [summary.csv](results/summary.csv). [Prompt scores](results/prompt-scores.csv) preserve the reasons and selected ranks.

## Interpreting the reference

Luna came closest to Astra most often and its first suggestion was preferred to Astra's on 83 prompts. Astra's high successful-exit rate includes setup statements. For prompt `files-08` (“Print the full path of the current directory”), Astra's five exported suggestions are four copies of the shell no-op `:` followed by `pwd -P`. An alternative that prints the path can receive maximum distance from the first suggestion and still be preferred. For “Pretty-print the JSON file data.json”, Astra's first suggestion only sets `json_file=./data.json`.

The three Gemma settings produce similar close-match rates. Two other patterns illustrate why the four-grade distribution matters. Qwen4B's far rate drops from 40.7% to 18.0% when considering five suggestions, largely by reaching partial matches. LiquidAI remains far on 74.0% even with five choices.

## Review and reproducibility

Three Codex subagents reviewed 4,335 distinct pairs, grouped by prompt and blinded to model identity, candidate rank and A/B assignment. Repetition can reveal which command serves as the reference. The agents worked in batches and reused reasons for commands with similar behavior. Grades are model judgments. The reviewers had static command text and recorded execution evidence with shortened stdout, stderr and filesystem changes. Their depth of evidence inspection varied. No imported suggestions were executed during this review.

The lead Codex reviewer separately rated 30 pairs, one randomly selected pair in each consecutive block of five prompt groups, using seed 101 in PowerShell's System.Random. Comparison with the **final** ratings yielded agreement on the exact grade for 23/30, close versus non-close for 30/30, and preferred side for 25/30. Audit examples informed the grading recheck, so these figures describe final consistency on these cases. They do not estimate out-of-sample judge accuracy. No human or independent provider reviewed the results.

The [portable task](TASK.md) and [judge instructions](SKILL.md) reproduce the preparation and scoring steps. The original judge files and separate audit are in [results](results). To reproduce this particular score table, generate the cases with seed 42, then pass the three included judge files to `score`. Keep `audit.jsonl` separate. The [provenance record](results/provenance.json) contains SHA-256 hashes for the data, cases, rubric, key and ratings.
