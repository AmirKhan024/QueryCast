# Regression guard: full tables (Stage 4)

Generated from the saved result files with:

    PYTHONIOENCODING=utf-8 uv run python reports/stage-4-results/summarize_advisor.py <file> ...

Guard rule v3 (`EVAL_VERSION` 3, commit 06e143c). Runs: `uv run querycast-advisor evaluate --model
gbm_20261204T064532Z --scale <s|m> --source <generated --gen-seed 777|handwritten>`; logs in
`logs/guard3-*.log`. The generated seed-777 templates are the clean test (no model has seen them);
the hand-written runs are a second look (the hand-written regressions motivated the guard).

The v2 runs (leave-one-out evidence only) are kept as a record: `advisor-eval-generated-m-fk-20261204T090108Z.json`
(development), `…-generated-s-fk-20261204T095758Z`, `…-generated-m-fk-20261204T101629Z`,
`…-handwritten-s-fk-20261204T110935Z`, `…-handwritten-m-fk-20261204T112451Z`; logs `logs/guard-*.log`.
The development run (v2, generated default seed at m) is the last section below.

### generated templates, scale s, start `fk`

`advisor-eval-generated-s-fk-20261204T125645Z.json`: 175 queries, 87 candidates, model `gbm_20261204T064532Z` (trained on: generated), 67,921 EXPLAINs in 260.9 s, whole run 1,171 s. Before-time consistency across sets: spread 1.233×.

| Method | Indexes | Storage MB | Read ms/h before → after | Read time cut | Helped | Regressed | Net ms/h (read_only / data_rate / heavy_100x) | Precision |
|---|---|---|---|---|---|---|---|---|
| naive | 26 | 199.7 | 48,292 → 8,861 | 81.7% | 94 | 4 | 39,431 / 39,422 / 38,454 | – |
| expert | 10 | 281.1 | 41,785 → 13,130 | 68.6% | 82 | 1 | 28,655 / 28,647 / 27,871 | – |
| advisor_screened:read_only | 5 | 78.5 | 50,102 → 9,751 | 80.5% | 83 | 3 | 40,351 / 40,348 / 40,106 | 1.0 |
| advisor_screened:data_rate | 5 | 78.5 | 50,102 → 9,751 | 80.5% | 83 | 3 | 40,351 / 40,348 / 40,106 | 1.0 |
| advisor_screened:heavy_100x | 5 | 78.5 | 50,102 → 9,751 | 80.5% | 83 | 3 | 40,351 / 40,348 / 40,106 | 1.0 |
| advisor_verified:read_only | 5 | 78.5 | 50,102 → 9,751 | 80.5% | 83 | 3 | 40,351 / 40,348 / 40,106 | 1.0 |
| advisor_verified:data_rate | 5 | 78.5 | 50,102 → 9,751 | 80.5% | 83 | 3 | 40,351 / 40,348 / 40,106 | 1.0 |
| advisor_verified:heavy_100x | 5 | 78.5 | 50,102 → 9,751 | 80.5% | 83 | 3 | 40,351 / 40,348 / 40,106 | 1.0 |
| advisor_guarded:read_only | 5 | 107.6 | 51,533 → 12,241 | 76.2% | 81 | 2 | 39,292 / 39,286 / 38,753 | 1.0 |
| advisor_guarded:data_rate | 5 | 107.6 | 51,533 → 12,241 | 76.2% | 81 | 2 | 39,292 / 39,286 / 38,753 | 1.0 |
| advisor_guarded:heavy_100x | 4 | 94.2 | 49,013 → 12,095 | 75.3% | 81 | 2 | 36,918 / 36,914 / 36,520 | 1.0 |

| Method | Regressed queries (speedup, ms lost per run; * = same plan both ways, i.e. timing noise) | Sum ms lost per run (plan changed only) |
|---|---|---|
| naive | s777_gen_013#0 (0.335×, 0.09), s777_gen_024#1 (0.385×, 0.51), s777_gen_039#1 (0.34×, 0.10), s777_gen_048#2 (0.279×, 1.71) | 2.4 |
| expert | s777_gen_024#1 (0.401×, 0.48) | 0.5 |
| advisor_verified:read_only | s777_gen_013#0 (0.322×, 0.06), s777_gen_039#1 (0.509×, 0.13), s777_gen_048#2 (0.322×, 2.22) | 2.4 |
| advisor_guarded:read_only | s777_gen_013#0 (0.354×, 0.07), s777_gen_039#2 (0.524×, 0.05) | 0.1 |

Guard (read_only, ban at >= 1.0 ms lost per run; evidence: leave-one-out, or set-level when the plan uses one index of the set):
- round 1: ['call_records(started_at)', 'recharges(recharged_at)', 'data_sessions(started_at)', 'data_sessions(duration_s)', 'recharges(channel, status, recharged_at)'] → banned: `call_records(started_at)` (s777_gen_048#2 −1.988 ms); `recharges(recharged_at)` (s777_gen_006#0 −1.22 ms)
- round 2: ['call_records(cell_id, started_at)', 'recharges(channel, status, recharged_at)', 'data_sessions(started_at)', 'data_sessions(duration_s)', 'call_records(result)'] → banned: none
- final: ['call_records(cell_id, started_at)', 'recharges(channel, status, recharged_at)', 'data_sessions(started_at)', 'data_sessions(duration_s)', 'call_records(result)']

Screening quality (advisor, read_only): Spearman 0.924 on 101 queries; predicted read gain 48,110 ms/h vs measured 40,351 ms/h.

| Index | HypoPG MB | Real MB |
|---|---|---|
| `call_records(started_at)` | 52.68 | 41.22 |
| `recharges(recharged_at)` | 4.14 | 3.23 |
| `data_sessions(started_at)` | 25.33 | 21.1 |
| `data_sessions(duration_s)` | 20.26 | 7.1 |
| `recharges(channel, status, recharged_at)` | 6.42 | 5.81 |

| Advisor index | Write µs/row (95% CI) | Break-even inserts/h |
|---|---|---|
| `call_records(started_at)` | 0.791 (0.221 – 2.027) | 26,040,220 |
| `recharges(recharged_at)` | 0.275 (-0.282 – 1.03) | 5,220,284 |
| `data_sessions(started_at)` | 1.144 (0.251 – 2.63) | 4,844,969 |
| `data_sessions(duration_s)` | 2.209 (0.684 – 10.675) | 2,190,844 |
| `recharges(channel, status, recharged_at)` | 2.047 (0.698 – 2.786) | 503,757 |

Insert rates (data_rate profile, rows/h): {'call_records': 925.93, 'data_sessions': 462.96, 'recharges': 69.45, 'devices': 2.37, 'subscribers': 1.9}

### generated templates, scale m, start `fk`

`advisor-eval-generated-m-fk-20261204T131619Z.json`: 175 queries, 87 candidates, model `gbm_20261204T064532Z` (trained on: generated), 67,921 EXPLAINs in 233.0 s, whole run 3,800 s. Before-time consistency across sets: spread 1.493×.

| Method | Indexes | Storage MB | Read ms/h before → after | Read time cut | Helped | Regressed | Net ms/h (read_only / data_rate / heavy_100x) | Precision |
|---|---|---|---|---|---|---|---|---|
| naive | 26 | 762.5 | 253,442 → 48,337 | 80.9% | 94 | 9 | 205,104 / 205,041 / 198,826 | – |
| expert | 10 | 1,095.2 | 219,491 → 58,782 | 73.2% | 87 | 2 | 160,709 / 160,650 / 154,861 | – |
| advisor_screened:read_only | 5 | 267.2 | 235,235 → 38,398 | 83.7% | 83 | 7 | 196,837 / 196,829 / 195,995 | 1.0 |
| advisor_screened:data_rate | 5 | 267.2 | 235,235 → 38,398 | 83.7% | 83 | 7 | 196,837 / 196,829 / 195,995 | 1.0 |
| advisor_screened:heavy_100x | 5 | 267.2 | 235,235 → 38,398 | 83.7% | 83 | 7 | 196,837 / 196,829 / 195,995 | 1.0 |
| advisor_verified:read_only | 5 | 267.2 | 235,235 → 38,398 | 83.7% | 83 | 7 | 196,837 / 196,829 / 195,995 | 1.0 |
| advisor_verified:data_rate | 5 | 267.2 | 235,235 → 38,398 | 83.7% | 83 | 7 | 196,837 / 196,829 / 195,995 | 1.0 |
| advisor_verified:heavy_100x | 5 | 267.2 | 235,235 → 38,398 | 83.7% | 83 | 7 | 196,837 / 196,829 / 195,995 | 1.0 |
| advisor_guarded:read_only | 4 | 280.6 | 208,537 → 67,566 | 67.6% | 58 | 4 | 140,971 / 140,953 / 139,196 | 1.0 |
| advisor_guarded:data_rate | 4 | 280.6 | 208,537 → 67,566 | 67.6% | 58 | 4 | 140,971 / 140,953 / 139,196 | 1.0 |
| advisor_guarded:heavy_100x | 3 | 160.3 | 195,247 → 64,242 | 67.1% | 56 | 5 | 131,005 / 131,001 / 130,671 | 1.0 |

| Method | Regressed queries (speedup, ms lost per run; * = same plan both ways, i.e. timing noise) | Sum ms lost per run (plan changed only) |
|---|---|---|
| naive | s777_gen_001#0 (0.758×, 141.99), s777_gen_001#2 (0.758×, 96.61), s777_gen_004#1 (0.308×, 0.09), s777_gen_014#2 (0.136×, 0.36), s777_gen_038#0 (0.7×, 172.54), s777_gen_038#2 (0.811×, 111.75), s777_gen_039#1 (0.327×, 0.32), s777_gen_039#2 (0.266×, 1.07), s777_gen_048#0 (0.372×, 0.08) | 524.8 |
| expert | s777_gen_001#0 (0.741×, 155.96), s777_gen_001#2 (0.796×, 77.67) | 233.6 |
| advisor_verified:read_only | s777_gen_001#0 (0.699×, 142.22), s777_gen_001#2 (0.769×, 77.98), s777_gen_004#1 (0.249×, 0.07), s777_gen_014#2 (0.157×, 0.27), s777_gen_039#1 (0.257×, 0.27), s777_gen_039#2 (0.226×, 0.87), s777_gen_048#0 (0.283×, 0.08) | 221.8 |
| advisor_guarded:read_only | s777_gen_014#2 (0.117×, 0.33), s777_gen_039#1 (0.214×, 0.23), s777_gen_039#2 (0.179×, 0.72), s777_gen_048#0 (0.218×, 0.12) | 1.4 |

Guard (read_only, ban at >= 1.0 ms lost per run; evidence: leave-one-out, or set-level when the plan uses one index of the set):
- round 1: ['call_records(started_at)', 'recharges(recharged_at)', 'data_sessions(duration_s)', 'data_sessions(started_at)', 'subscribers(msisdn text_pattern_ops)'] → banned: `data_sessions(started_at)` (s777_gen_001#0 −148.471 ms, s777_gen_001#2 −81.387 ms)
- round 2: ['call_records(started_at)', 'recharges(recharged_at)', 'data_sessions(duration_s)', 'data_sessions(rat, termination_cause, started_at)', 'subscribers(msisdn text_pattern_ops)'] → banned: `data_sessions(duration_s)` (s777_gen_011#1 −276.575 ms); `data_sessions(rat, termination_cause, started_at)` (s777_gen_001#0 −142.955 ms, s777_gen_001#2 −83.075 ms)
- round 3: ['call_records(started_at)', 'recharges(recharged_at)', 'data_sessions(cell_id, started_at)', 'subscribers(msisdn text_pattern_ops)'] → banned: `data_sessions(cell_id, started_at)` (s777_gen_001#0 −143.341 ms, s777_gen_001#2 −90.492 ms)
- round 4: ['call_records(started_at)', 'recharges(recharged_at)', 'subscribers(msisdn text_pattern_ops)', 'data_sessions(subscriber_id, started_at)'] → banned: none
- final: ['call_records(started_at)', 'recharges(recharged_at)', 'subscribers(msisdn text_pattern_ops)', 'data_sessions(subscriber_id, started_at)']

Screening quality (advisor, read_only): Spearman 0.942 on 96 queries; predicted read gain 163,225 ms/h vs measured 196,837 ms/h.

| Index | HypoPG MB | Real MB |
|---|---|---|
| `call_records(started_at)` | 211.78 | 141.55 |
| `recharges(recharged_at)` | 14.8 | 12.73 |
| `data_sessions(duration_s)` | 81.02 | 27.52 |
| `data_sessions(started_at)` | 101.28 | 79.37 |
| `subscribers(msisdn text_pattern_ops)` | 4.61 | 6.04 |

| Advisor index | Write µs/row (95% CI) | Break-even inserts/h |
|---|---|---|
| `call_records(started_at)` | 0.852 (-0.396 – 1.83) | 82,611,423 |
| `recharges(recharged_at)` | 0.627 (-0.009 – 1.47) | 47,482,784 |
| `data_sessions(duration_s)` | 1.52 (0.44 – 2.458) | 9,777,773 |
| `data_sessions(started_at)` | 1.229 (0.422 – 3.032) | 13,707,943 |
| `subscribers(msisdn text_pattern_ops)` | 0.579 (0.297 – 1.832) | 7,226,915 |

Insert rates (data_rate profile, rows/h): {'call_records': 3703.71, 'data_sessions': 1851.85, 'recharges': 277.78, 'devices': 7.0, 'subscribers': 7.61}

### handwritten templates, scale s, start `fk`

`advisor-eval-handwritten-s-fk-20261204T142000Z.json`: 123 queries, 47 candidates, model `gbm_20261204T064532Z` (trained on: generated), 26,910 EXPLAINs in 118.2 s, whole run 1,012 s. Before-time consistency across sets: spread 1.33×.

| Method | Indexes | Storage MB | Read ms/h before → after | Read time cut | Helped | Regressed | Net ms/h (read_only / data_rate / heavy_100x) | Precision |
|---|---|---|---|---|---|---|---|---|
| naive | 18 | 158.8 | 21,768 → 8,336 | 61.7% | 73 | 6 | 13,432 / 13,423 / 12,590 | – |
| expert | 10 | 281.1 | 22,769 → 8,708 | 61.8% | 79 | 0 | 14,061 / 14,053 / 13,308 | – |
| advisor_screened:read_only | 5 | 139.4 | 22,526 → 7,276 | 67.7% | 69 | 4 | 15,250 / 15,245 / 14,788 | 1.0 |
| advisor_screened:data_rate | 5 | 139.4 | 22,526 → 7,276 | 67.7% | 69 | 4 | 15,250 / 15,245 / 14,788 | 1.0 |
| advisor_screened:heavy_100x | 5 | 139.4 | 22,526 → 7,276 | 67.7% | 69 | 4 | 15,250 / 15,245 / 14,788 | 1.0 |
| advisor_verified:read_only | 5 | 139.4 | 22,526 → 7,276 | 67.7% | 69 | 4 | 15,250 / 15,245 / 14,788 | 1.0 |
| advisor_verified:data_rate | 5 | 139.4 | 22,526 → 7,276 | 67.7% | 69 | 4 | 15,250 / 15,245 / 14,788 | 1.0 |
| advisor_verified:heavy_100x | 5 | 139.4 | 22,526 → 7,276 | 67.7% | 69 | 4 | 15,250 / 15,245 / 14,788 | 1.0 |
| advisor_guarded:read_only | 5 | 56.7 | 25,589 → 17,218 | 32.7% | 41 | 2 | 8,370 / 8,367 / 8,064 | 1.0 |
| advisor_guarded:data_rate | 5 | 56.7 | 25,589 → 17,218 | 32.7% | 41 | 2 | 8,370 / 8,367 / 8,064 | 1.0 |
| advisor_guarded:heavy_100x | 5 | 56.7 | 25,589 → 17,218 | 32.7% | 41 | 2 | 8,370 / 8,367 / 8,064 | 1.0 |

| Method | Regressed queries (speedup, ms lost per run; * = same plan both ways, i.e. timing noise) | Sum ms lost per run (plan changed only) |
|---|---|---|
| naive | calls_of_subscriber_window#1 (0.131×, 0.13), subscriber_usage_summary#1 (0.293×, 0.08), latest_sessions_on_cell#0 (0.015×, 11.86), latest_sessions_on_cell#1 (0.315×, 0.66), churned_but_active#0 (0.14×, 26.59), subscriber_360#0 (0.248×, 0.20) | 39.5 |
| expert | none | 0.0 |
| advisor_verified:read_only | latest_sessions_on_cell#0 (0.015×, 11.95), latest_sessions_on_cell#1 (0.306×, 0.69), churned_but_active#0 (0.128×, 30.89), prepaid_without_recharge#1 (0.759×, 1.93) | 45.5 |
| advisor_guarded:read_only | msisdn_prefix_search#2* (0.821×, 0.38), dormant_devices#1 (0.269×, 0.76) | 0.8 |

Guard (read_only, ban at >= 1.0 ms lost per run; evidence: leave-one-out, or set-level when the plan uses one index of the set):
- round 1: ['call_records(started_at)', 'data_sessions(started_at)', 'call_records(call_type, duration_s)', 'call_records(subscriber_id, started_at)', 'recharges(recharged_at)'] → banned: `call_records(started_at)` (calls_for_subscriber_list#1 −1.028 ms, first_call_per_subscriber_on_plan#0 −8.113 ms, first_call_per_subscriber_on_plan#1 −7.414 ms); `data_sessions(started_at)` (latest_sessions_on_cell#0 −12.842 ms, churned_but_active#0 −31.732 ms); `recharges(recharged_at)` (prepaid_without_recharge#1 −1.926 ms)
- round 2: ['call_records(call_type, started_at)', 'data_sessions(rat, started_at)', 'call_records(call_type, duration_s)', 'call_records(subscriber_id, started_at)', 'recharges(channel, recharged_at)'] → banned: `call_records(call_type, started_at)` (first_call_per_subscriber_on_plan#0 −5.475 ms); `call_records(subscriber_id, started_at)` (first_call_per_subscriber_on_plan#2 −1.156 ms)
- round 3: ['call_records(cell_id, started_at)', 'data_sessions(rat, started_at)', 'call_records(call_type, duration_s)', 'recharges(channel, recharged_at)', 'data_sessions(rat, duration_s)'] → banned: `call_records(cell_id, started_at)` (calls_for_subscriber_list#2 −3.074 ms, calls_in_window_count#1 −22.319 ms); `call_records(call_type, duration_s)` (usage_by_region#1 −4.316 ms)
- round 4: ['data_sessions(rat, started_at)', 'call_records(duration_s)', 'recharges(channel, recharged_at)', 'data_sessions(rat, duration_s)', 'subscribers(home_region, msisdn)'] → banned: none
- final: ['data_sessions(rat, started_at)', 'call_records(duration_s)', 'recharges(channel, recharged_at)', 'data_sessions(rat, duration_s)', 'subscribers(home_region, msisdn)']

Screening quality (advisor, read_only): Spearman 0.915 on 87 queries; predicted read gain 22,106 ms/h vs measured 15,250 ms/h.

| Index | HypoPG MB | Real MB |
|---|---|---|
| `call_records(started_at)` | 52.68 | 41.22 |
| `data_sessions(started_at)` | 25.33 | 21.1 |
| `call_records(call_type, duration_s)` | 55.32 | 13.62 |
| `call_records(subscriber_id, started_at)` | 73.76 | 60.18 |
| `recharges(recharged_at)` | 4.14 | 3.23 |

| Advisor index | Write µs/row (95% CI) | Break-even inserts/h |
|---|---|---|
| `call_records(started_at)` | 0.73 (0.24 – 1.573) | 7,139,904 |
| `data_sessions(started_at)` | 2.689 (-2.117 – 5.019) | 930,678 |
| `call_records(call_type, duration_s)` | 1.444 (1.195 – 1.619) | 1,442,949 |
| `call_records(subscriber_id, started_at)` | 1.474 (1.303 – 8.419) | 1,159,307 |
| `recharges(recharged_at)` | -0.071 (-0.313 – 1.061) | never |

Insert rates (data_rate profile, rows/h): {'call_records': 925.93, 'data_sessions': 462.96, 'recharges': 69.45, 'devices': 2.37, 'subscribers': 1.89}

### handwritten templates, scale m, start `fk`

`advisor-eval-handwritten-m-fk-20261204T143658Z.json`: 123 queries, 47 candidates, model `gbm_20261204T064532Z` (trained on: generated), 26,952 EXPLAINs in 81.6 s, whole run 8,663 s. Before-time consistency across sets: spread 1.737×.

| Method | Indexes | Storage MB | Read ms/h before → after | Read time cut | Helped | Regressed | Net ms/h (read_only / data_rate / heavy_100x) | Precision |
|---|---|---|---|---|---|---|---|---|
| naive | 18 | 604.7 | 103,240 → 27,107 | 73.7% | 68 | 9 | 76,133 / 76,084 / 71,246 | – |
| expert | 10 | 1,095.2 | 89,582 → 31,599 | 64.7% | 78 | 3 | 57,983 / 57,927 / 52,376 | – |
| advisor_screened:read_only | 5 | 320.5 | 90,349 → 23,744 | 73.7% | 63 | 9 | 66,605 / 66,590 / 65,153 | 1.0 |
| advisor_screened:data_rate | 5 | 320.5 | 90,349 → 23,744 | 73.7% | 63 | 9 | 66,605 / 66,590 / 65,153 | 1.0 |
| advisor_screened:heavy_100x | 5 | 294.1 | 103,470 → 25,046 | 75.8% | 66 | 9 | 78,424 / 78,413 / 77,326 | 1.0 |
| advisor_verified:read_only | 5 | 320.5 | 90,349 → 23,744 | 73.7% | 63 | 9 | 66,605 / 66,590 / 65,153 | 1.0 |
| advisor_verified:data_rate | 5 | 320.5 | 90,349 → 23,744 | 73.7% | 63 | 9 | 66,605 / 66,590 / 65,153 | 1.0 |
| advisor_verified:heavy_100x | 5 | 294.1 | 103,470 → 25,046 | 75.8% | 66 | 9 | 78,424 / 78,413 / 77,326 | 1.0 |
| advisor_guarded:read_only | 3 | 191.4 | 147,572 → 106,274 | 28.0% | 35 | 0 | 41,298 / 41,290 / 40,474 | 1.0 |
| advisor_guarded:data_rate | 4 | 192.8 | 151,770 → 108,406 | 28.6% | 38 | 0 | 43,363 / 43,355 / 42,539 | 1.0 |
| advisor_guarded:heavy_100x | 3 | 191.4 | 147,572 → 106,274 | 28.0% | 35 | 0 | 41,298 / 41,290 / 40,474 | 1.0 |

| Method | Regressed queries (speedup, ms lost per run; * = same plan both ways, i.e. timing noise) | Sum ms lost per run (plan changed only) |
|---|---|---|
| naive | calls_at_cell_window#2 (0.139×, 4.18), daily_active_callers#0 (0.805×, 107.22), daily_active_callers#1 (0.653×, 308.51), daily_active_callers#2 (0.75×, 129.55), latest_sessions_on_cell#0 (0.078×, 4.81), latest_sessions_on_cell#1 (0.407×, 2.55), latest_sessions_on_cell#2 (0.036×, 31.42), churned_but_active#1 (0.512×, 14.46), dormant_devices#0 (0.396×, 0.84) | 603.5 |
| expert | daily_active_callers#0 (0.784×, 99.20), daily_active_callers#1 (0.632×, 257.13), daily_active_callers#2 (0.753×, 123.63) | 480.0 |
| advisor_verified:read_only | calls_at_cell_window#2 (0.144×, 4.03), daily_active_callers#0 (0.766×, 104.11), daily_active_callers#1 (0.627×, 267.44), daily_active_callers#2 (0.738×, 130.74), latest_sessions_on_cell#0 (0.079×, 4.46), latest_sessions_on_cell#1 (0.459×, 2.34), latest_sessions_on_cell#2 (0.036×, 33.23), churned_but_active#1 (0.33×, 28.76), dormant_devices#0 (0.307×, 0.92) | 576.0 |
| advisor_guarded:read_only | none | 0.0 |

Guard (read_only, ban at >= 1.0 ms lost per run; evidence: leave-one-out, or set-level when the plan uses one index of the set):
- round 1: ['call_records(started_at)', 'data_sessions(started_at)', 'call_records(call_type, duration_s)', 'recharges(channel, recharged_at)', 'data_sessions(rat, duration_s)'] → banned: `call_records(started_at)` (calls_at_cell_window#2 −4.057 ms, daily_active_callers#0 −90.065 ms, daily_active_callers#1 −277.477 ms, daily_active_callers#2 −133.835 ms); `data_sessions(started_at)` (latest_sessions_on_cell#0 −4.73 ms, latest_sessions_on_cell#1 −2.413 ms, latest_sessions_on_cell#2 −31.212 ms, churned_but_active#1 −28.044 ms)
- round 2: ['call_records(call_type, started_at)', 'data_sessions(cell_id, started_at)', 'call_records(call_type, duration_s)', 'recharges(channel, recharged_at)', 'call_records(subscriber_id, started_at)'] → banned: `call_records(call_type, started_at)` (calls_at_cell_window#2 −4.575 ms)
- round 3: ['call_records(cell_id, started_at)', 'data_sessions(cell_id, started_at)', 'call_records(call_type, duration_s)', 'call_records(subscriber_id, started_at)', 'recharges(channel, recharged_at)'] → banned: `call_records(call_type, duration_s)` (usage_by_region#1 −48.84 ms); `call_records(subscriber_id, started_at)` (first_call_per_subscriber_on_plan#0 −12.511 ms)
- round 4: ['call_records(cell_id, started_at)', 'data_sessions(cell_id, started_at)', 'call_records(duration_s)', 'recharges(channel, recharged_at)', 'data_sessions(rat, duration_s)'] → banned: `call_records(cell_id, started_at)` (calls_for_subscriber_list#0 −2.003 ms); `data_sessions(rat, duration_s)` (longest_sessions_by_rat#0 −716.058 ms)
- final: ['data_sessions(cell_id, started_at)', 'call_records(duration_s)', 'recharges(channel, recharged_at)']

Screening quality (advisor, read_only): Spearman 0.961 on 74 queries; predicted read gain 67,477 ms/h vs measured 66,605 ms/h.

| Index | HypoPG MB | Real MB |
|---|---|---|
| `call_records(started_at)` | 211.78 | 141.55 |
| `data_sessions(started_at)` | 101.28 | 79.37 |
| `call_records(call_type, duration_s)` | 222.37 | 53.91 |
| `recharges(channel, recharged_at)` | 17.76 | 17.89 |
| `data_sessions(rat, duration_s)` | 96.22 | 27.83 |

| Advisor index | Write µs/row (95% CI) | Break-even inserts/h |
|---|---|---|
| `call_records(started_at)` | 0.981 (-0.445 – 4.254) | 43,659,121 |
| `data_sessions(started_at)` | 0.624 (-2.379 – 11.1) | 34,558,575 |
| `call_records(call_type, duration_s)` | 1.573 (1.086 – 2.954) | 5,977,092 |
| `recharges(channel, recharged_at)` | 1.279 (1.029 – 1.668) | 2,257,014 |
| `data_sessions(rat, duration_s)` | 1.914 (0.777 – 4.613) | 1,011,976 |

Insert rates (data_rate profile, rows/h): {'call_records': 3703.71, 'data_sessions': 1851.85, 'recharges': 277.78, 'devices': 7.0, 'subscribers': 7.61}

### generated templates, scale m, start `fk`

`advisor-eval-generated-m-fk-20261204T090108Z.json`: 180 queries, 89 candidates, model `gbm_20261204T064532Z` (trained on: generated), 81,567 EXPLAINs in 337.1 s, whole run 3,407 s. Before-time consistency across sets: spread 1.034×.

| Method | Indexes | Storage MB | Read ms/h before → after | Read time cut | Helped | Regressed | Net ms/h (read_only / data_rate / heavy_100x) | Precision |
|---|---|---|---|---|---|---|---|---|
| naive | 30 | 927.5 | 699,133 → 206,855 | 70.4% | 93 | 4 | 492,277 / 492,138 / 478,350 | – |
| expert | 10 | 1,095.2 | 678,840 → 223,449 | 67.1% | 84 | 1 | 455,391 / 455,317 / 447,987 | – |
| advisor_screened:read_only | 5 | 252.4 | 702,021 → 181,517 | 74.1% | 84 | 4 | 520,504 / 520,489 / 518,949 | 1.0 |
| advisor_screened:data_rate | 5 | 252.4 | 702,021 → 181,517 | 74.1% | 84 | 4 | 520,504 / 520,489 / 518,949 | 1.0 |
| advisor_screened:heavy_100x | 5 | 252.4 | 702,021 → 181,517 | 74.1% | 84 | 4 | 520,504 / 520,489 / 518,949 | 1.0 |
| advisor_verified:read_only | 5 | 252.4 | 702,021 → 181,517 | 74.1% | 84 | 4 | 520,504 / 520,489 / 518,949 | 1.0 |
| advisor_verified:data_rate | 5 | 252.4 | 702,021 → 181,517 | 74.1% | 84 | 4 | 520,504 / 520,489 / 518,949 | 1.0 |
| advisor_verified:heavy_100x | 5 | 252.4 | 702,021 → 181,517 | 74.1% | 84 | 4 | 520,504 / 520,489 / 518,949 | 1.0 |
| advisor_guarded:read_only | 5 | 252.4 | 702,021 → 181,517 | 74.1% | 84 | 4 | 520,504 / 520,489 / 518,949 | 1.0 |
| advisor_guarded:data_rate | 5 | 252.4 | 702,021 → 181,517 | 74.1% | 84 | 4 | 520,504 / 520,489 / 518,949 | 1.0 |
| advisor_guarded:heavy_100x | 5 | 252.4 | 702,021 → 181,517 | 74.1% | 84 | 4 | 520,504 / 520,489 / 518,949 | 1.0 |

| Method | Regressed queries (speedup, ms lost per run; * = same plan both ways, i.e. timing noise) | Sum ms lost per run (plan changed only) |
|---|---|---|
| naive | gen_011#0 (0.364×, 0.06), gen_016#2 (0.455×, 9.51), gen_045#2 (0.323×, 0.10), gen_059#0 (0.349×, 0.47) | 10.1 |
| expert | gen_016#1* (0.794×, 2.13) | 0.0 |
| advisor_verified:read_only | gen_032#2* (0.82×, 3.80), gen_037#2 (0.776×, 9.80), gen_045#2 (0.432×, 0.07), gen_059#0 (0.331×, 0.40) | 10.3 |
| advisor_guarded:read_only | gen_032#2* (0.82×, 3.80), gen_037#2 (0.776×, 9.80), gen_045#2 (0.432×, 0.07), gen_059#0 (0.331×, 0.40) | 10.3 |

Guard (read_only, ban at >= 1.0 ms lost per run; evidence: leave-one-out only):
- round 1: ['data_sessions(started_at)', 'call_records(started_at)', 'subscribers(subscriber_id, activated_at)', 'subscribers(plan_id, segment, activated_at)', 'recharges(status, recharged_at)'] → banned: none
- final: ['data_sessions(started_at)', 'call_records(started_at)', 'subscribers(subscriber_id, activated_at)', 'subscribers(plan_id, segment, activated_at)', 'recharges(status, recharged_at)']

Screening quality (advisor, read_only): Spearman 0.862 on 135 queries; predicted read gain 239,326 ms/h vs measured 520,504 ms/h.

| Index | HypoPG MB | Real MB |
|---|---|---|
| `data_sessions(started_at)` | 101.28 | 79.37 |
| `call_records(started_at)` | 211.77 | 141.55 |
| `subscribers(subscriber_id, activated_at)` | 5.16 | 6.03 |
| `subscribers(plan_id, segment, activated_at)` | 6.08 | 7.77 |
| `recharges(status, recharged_at)` | 19.98 | 17.72 |

| Advisor index | Write µs/row (95% CI) | Break-even inserts/h |
|---|---|---|
| `data_sessions(started_at)` | 6.417 (1.529 – 27.332) | 15,822,069 |
| `call_records(started_at)` | 1.281 (0.211 – 3.036) | 324,261,160 |
| `subscribers(subscriber_id, activated_at)` | 0.694 (-0.358 – 1.401) | 62,908,435 |
| `subscribers(plan_id, segment, activated_at)` | 0.765 (0.27 – 1.562) | 11,930,144 |
| `recharges(status, recharged_at)` | 0.57 (0.438 – 1.37) | 42,765,997 |

Insert rates (data_rate profile, rows/h): {'call_records': 3541.45, 'data_sessions': 1693.76, 'recharges': 247.56, 'devices': 7.0, 'subscribers': 5.07}
