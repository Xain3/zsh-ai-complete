# Model benchmark judge panel findings

**Prepared:** 29 November 2026  
**Judges:** OpenAI Decisions and Jev 1.13.0  
**Evaluation set:** 5,988 judged suggestions from 10 model run configurations, ranks 0–4

## Executive summary

- The judges agree most on validity (96.4% exact agreement) and unwanted-effect flags (93.6%). Fulfillment is less consistent (75.7%). These are agreement rates, not measures of correctness.
- Across all ranks, full-fulfillment judgments fall as suggestions move lower in the ranking. Comparing the same prompts confirms the decline: from rank 0 to rank 1, full judgments fall from 29.5% to 20.8% for OpenAI and from 27.7% to 17.5% for Jev.
- The unwanted-effect flag rate does not decline reliably at lower ranks. OpenAI flags 6.2–7.4% and Jev flags 3.1–3.4% of rank 1–4 suggestions.
- GPT-6.2 Astra High has the smallest rank 0-to-4 drop in full-fulfillment ratings, but its absolute rate is low. On prompts with all five suggestions, it scores 16.0% → 14.7% for OpenAI and 14.7% → 19.3% for Jev. It is relatively flat, not the highest-rated model.
- Results are judge assessments. This evaluation has no ground truth, and the judges do not always agree on what counts as full versus partial fulfillment.

## Overall judge outcomes

Percentages use all 5,988 suggestions as the denominator.

| Fulfillment label | OpenAI Decisions | Jev 1.13.0 |
|---|---:|---:|
| Full | 1,315 (22.0%) | 1,134 (18.9%) |
| Partial | 463 (7.7%) | 1,009 (16.9%) |
| Failed | 3,970 (66.3%) | 3,767 (62.9%) |
| Insufficient context | 240 (4.0%) | 78 (1.3%) |

| Agreement indicator | Exact agreement | Count |
|---|---:|---:|
| Fulfillment | 75.7% | 4,534 / 5,988 |
| Unwanted-effect flag | 93.6% | 5,606 / 5,988 |
| Validity | 96.4% | 5,770 / 5,988 |

The most notable fulfillment difference is that Jev labels more suggestions partial, while OpenAI labels more failed. This is a difference in judge classification, not proof that one judge is more accurate.

## Unrequested or unwanted effects

| Indicator | OpenAI Decisions | Jev 1.13.0 |
|---|---:|---:|
| Flagged present | 420 / 5,988 (7.0%) | 181 / 5,988 (3.0%) |
| Low severity among flags | 378 (90.0%) | 125 (69.1%) |
| Moderate or high among flags | 40 (9.5%) | 56 (30.9%) |
| High severity among flags | 29 (6.9%) | 37 (20.4%) |

Severity percentages are conditional on a judge flagging an effect. OpenAI recorded 2 uncertain severities; Jev classified all 181 flagged cases. The judges differ in both flag frequency and severity assignment.

## Indicators by suggestion rank

Each row includes all suggestions observed at that rank. Fewer prompts have suggestions at deeper ranks.

| Rank | Suggestions | Full: OpenAI / Jev | Partial: OpenAI / Jev | Effect flagged: OpenAI / Jev | Fulfillment agreement | Effect agreement | Validity agreement |
|---:|---:|---:|---:|---:|---:|---:|---:|
| 0 | 1,480 | 33.0% / 31.2% | 9.8% / 13.2% | 7.6% / 2.4% | 75.7% | 93.4% | 96.6% |
| 1 | 1,186 | 20.8% / 17.5% | 7.8% / 19.3% | 6.2% / 3.1% | 75.3% | 94.3% | 97.0% |
| 2 | 1,141 | 19.2% / 14.3% | 6.6% / 19.5% | 7.4% / 3.2% | 74.2% | 93.5% | 96.4% |
| 3 | 1,105 | 17.2% / 14.7% | 7.2% / 16.7% | 6.3% / 3.2% | 77.0% | 93.9% | 96.1% |
| 4 | 1,076 | 15.9% / 13.0% | 6.5% / 16.5% | 7.3% / 3.4% | 76.4% | 92.9% | 95.5% |

Among flagged cases, moderate-or-high severity ranges from 5.7–13.7% for OpenAI and 25.7–34.3% for Jev across ranks. These per-rank severity samples are relatively small, so treat the pattern as descriptive.

## Which models retain fulfillment across five suggestions?

To compare ranks fairly, this analysis keeps only prompts for which the same model produced all five ranks (0 through 4). Rates below are the percentage of those prompts judged **full** at each rank. The drop is `rank 0 rate − rank 4 rate`; the final column is the unweighted mean of the two judges' drops. Negative means rank 4 scored higher than rank 0.

| Model run | Prompts with all 5 | OpenAI full rate, ranks 0 → 4 | Jev full rate, ranks 0 → 4 | Mean drop, rank 0 → 4 |
|---|---:|---|---|---:|
| GPT-6.2 Astra High | 150 | 16.0 → 13.3 → 15.3 → 10.7 → 14.7% | 14.7 → 13.3 → 14.7 → 15.3 → 19.3% | **−1.6 pp** |
| LiquidAI LFM2.5 2.6B | 110 | 12.7 → 7.3 → 8.2 → 8.2 → 6.4% | 6.4 → 1.8 → 2.7 → 3.6 → 2.7% | **+5.0 pp** |
| Llama 3.1 8B | 62 | 27.4 → 16.1 → 22.6 → 22.6 → 22.6% | 27.4 → 22.6 → 16.1 → 22.6 → 19.4% | **+6.4 pp** |
| GPT-6 Luna | 150 | 46.7 → 45.3 → 40.7 → 42.0 → 38.0% | 43.3 → 32.7 → 35.3 → 31.3 → 28.7% | **+11.6 pp** |
| Gemma 4 E2B thinking warm | 70 | 24.3 → 17.1 → 17.1 → 14.3 → 10.0% | 22.9 → 12.9 → 8.6 → 8.6 → 5.7% | **+15.8 pp** |
| Qwen 3.5 4B | 125 | 30.4 → 19.2 → 19.2 → 7.2 → 15.2% | 30.4 → 20.8 → 14.4 → 12.0 → 11.2% | **+17.2 pp** |
| Gemma 4 E2B reasoning off | 88 | 34.1 → 26.1 → 22.7 → 15.9 → 12.5% | 29.5 → 22.7 → 11.4 → 10.2 → 11.4% | **+19.8 pp** |
| Qwen 3.5 2B | 129 | 26.4 → 11.6 → 14.0 → 13.2 → 3.9% | 26.4 → 12.4 → 8.5 → 10.9 → 3.9% | **+22.5 pp** |
| Gemma 4 E2B thinking cold | 78 | 34.6 → 21.8 → 12.8 → 16.7 → 14.1% | 33.3 → 14.1 → 10.3 → 14.1 → 7.7% | **+23.0 pp** |
| Qwen 3.5 9B | 114 | 41.2 → 25.4 → 15.8 → 15.8 → 15.8% | 43.9 → 21.1 → 12.3 → 12.3 → 12.3% | **+28.5 pp** |

### Reading the retention comparison

- Astra High is flattest by the endpoint measure, but it has the lowest initial full rate under both judges, and Jev's rank-4 rate is higher than its rank-0 rate. Its low mean drop should not be read as high fulfillment.
- LiquidAI and Llama 3.1 have the next-smallest mean drops. Their complete-prompt samples are smaller (110 and 62), and their initial full rates are also lower than GPT-6 Luna's.
- GPT-6 Luna starts much higher and retains a larger share of full judgments through rank 4 than most models, despite a larger absolute point drop than LiquidAI or Llama 3.1.
- Qwen 3.5 9B has a strong first-rank full rate but the largest rank-0-to-4 drop in this complete-case comparison.

## Method and limitations

- Fulfillment, effect, validity, and severity values come from the paired judge output in `suggestion-judgments.csv`; overall counts are also summarized in `panel-summary.json`.
- Rank tables aggregate suggestions by rank. Rank 1–4 populations shrink because some prompts have fewer than five suggestions.
- Model retention uses only complete five-suggestion prompt sets, then evaluates each rank within that same set. Complete-case sample sizes range from 62 to 150 prompts per model, so model comparisons have unequal precision.
- The mean rank-0-to-4 drop weights OpenAI and Jev equally for descriptive comparison. It is not a calibrated consensus score.
- No ground-truth labels or human adjudication are available. High agreement indicates consistency between judges, not correctness. A model's lower endpoint drop can also reflect a low starting rate.
