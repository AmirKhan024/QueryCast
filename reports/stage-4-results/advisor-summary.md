
### handwritten templates, scale s, start `fk`

`advisor-eval-handwritten-s-fk-20261204T064543Z.json`: 123 queries, 47 candidates, model `gbm_20261204T064532Z` (trained on: generated), 26,910 EXPLAINs in 114.6 s, whole run 394 s. Before-time consistency across sets: spread 1.027×.

| Method | Indexes | Storage MB | Read ms/h before → after | Read time cut | Helped | Regressed | Net ms/h (read_only / data_rate / heavy_100x) | Precision |
|---|---|---|---|---|---|---|---|---|
| naive | 18 | 158.8 | 23,053 → 8,745 | 62.1% | 69 | 6 | 14,309 / 14,302 / 13,628 | – |
| expert | 10 | 281.1 | 22,657 → 9,005 | 60.3% | 77 | 0 | 13,652 / 13,646 / 13,085 | – |
| advisor_screened:read_only | 5 | 139.4 | 23,273 → 7,223 | 69.0% | 70 | 4 | 16,050 / 16,046 / 15,660 | 1.0 |
| advisor_screened:data_rate | 5 | 139.4 | 23,273 → 7,223 | 69.0% | 70 | 4 | 16,050 / 16,046 / 15,660 | 1.0 |
| advisor_screened:heavy_100x | 5 | 139.4 | 23,273 → 7,223 | 69.0% | 70 | 4 | 16,050 / 16,046 / 15,660 | 1.0 |
| advisor_verified:read_only | 5 | 139.4 | 23,273 → 7,223 | 69.0% | 70 | 4 | 16,050 / 16,046 / 15,660 | 1.0 |
| advisor_verified:data_rate | 5 | 139.4 | 23,273 → 7,223 | 69.0% | 70 | 4 | 16,050 / 16,046 / 15,660 | 1.0 |
| advisor_verified:heavy_100x | 5 | 139.4 | 23,273 → 7,223 | 69.0% | 70 | 4 | 16,050 / 16,046 / 15,660 | 1.0 |

| Method | Regressed queries (speedup, ms lost per run) | Sum ms lost per run |
|---|---|---|
| naive | calls_of_subscriber_window#1 (0.173×, 0.13), subscriber_usage_summary#1 (0.306×, 0.08), latest_sessions_on_cell#0 (0.014×, 12.00), latest_sessions_on_cell#1 (0.393×, 0.64), churned_but_active#0 (0.188×, 28.17), subscriber_360#0 (0.23×, 0.21) | 41.2 |
| expert | none | 0.0 |
| advisor_verified:read_only | latest_sessions_on_cell#0 (0.015×, 11.72), latest_sessions_on_cell#1 (0.307×, 0.68), churned_but_active#0 (0.136×, 32.39), prepaid_without_recharge#1 (0.756×, 2.16) | 46.9 |

Screening quality (advisor, read_only): Spearman 0.907 on 87 queries; predicted read gain 22,105 ms/h vs measured 16,050 ms/h.

| Index | HypoPG MB | Real MB |
|---|---|---|
| `call_records(started_at)` | 52.68 | 41.22 |
| `data_sessions(started_at)` | 25.33 | 21.1 |
| `call_records(call_type, duration_s)` | 55.32 | 13.62 |
| `call_records(subscriber_id, started_at)` | 73.76 | 60.18 |
| `recharges(recharged_at)` | 4.14 | 3.23 |

| Advisor index | Write µs/row (95% CI) | Break-even inserts/h |
|---|---|---|
| `call_records(started_at)` | 1.017 (0.253 – 1.483) | 5,192,729 |
| `data_sessions(started_at)` | 0.632 (0.263 – 3.203) | 4,072,717 |
| `call_records(call_type, duration_s)` | 1.542 (1.049 – 2.157) | 1,326,810 |
| `call_records(subscriber_id, started_at)` | 1.539 (1.302 – 1.889) | 1,076,262 |
| `recharges(recharged_at)` | 0.235 (-0.282 – 1.039) | 4,386,854 |

Insert rates (data_rate profile, rows/h): {'call_records': 881.03, 'data_sessions': 423.59, 'recharges': 69.31, 'devices': 2.37, 'subscribers': 1.89}

### handwritten templates, scale m, start `fk`

`advisor-eval-handwritten-m-fk-20261204T065219Z.json`: 123 queries, 47 candidates, model `gbm_20261204T064532Z` (trained on: generated), 26,952 EXPLAINs in 126.7 s, whole run 1,144 s. Before-time consistency across sets: spread 1.046×.

| Method | Indexes | Storage MB | Read ms/h before → after | Read time cut | Helped | Regressed | Net ms/h (read_only / data_rate / heavy_100x) | Precision |
|---|---|---|---|---|---|---|---|---|
| naive | 18 | 604.7 | 108,729 → 29,778 | 72.6% | 68 | 8 | 78,951 / 78,901 / 73,935 | – |
| expert | 10 | 1,095.2 | 108,276 → 35,317 | 67.4% | 78 | 3 | 72,959 / 72,890 / 65,975 | – |
| advisor_screened:read_only | 5 | 320.5 | 113,242 → 27,563 | 75.7% | 63 | 8 | 85,679 / 85,661 / 83,880 | 1.0 |
| advisor_screened:data_rate | 5 | 320.5 | 113,242 → 27,563 | 75.7% | 63 | 8 | 85,679 / 85,661 / 83,880 | 1.0 |
| advisor_screened:heavy_100x | 5 | 320.5 | 113,242 → 27,563 | 75.7% | 63 | 8 | 85,679 / 85,661 / 83,880 | 1.0 |
| advisor_verified:read_only | 5 | 320.5 | 113,242 → 27,563 | 75.7% | 63 | 8 | 85,679 / 85,661 / 83,880 | 1.0 |
| advisor_verified:data_rate | 5 | 320.5 | 113,242 → 27,563 | 75.7% | 63 | 8 | 85,679 / 85,661 / 83,880 | 1.0 |
| advisor_verified:heavy_100x | 5 | 320.5 | 113,242 → 27,563 | 75.7% | 63 | 8 | 85,679 / 85,661 / 83,880 | 1.0 |

| Method | Regressed queries (speedup, ms lost per run) | Sum ms lost per run |
|---|---|---|
| naive | calls_at_cell_window#2 (0.127×, 4.24), daily_active_callers#0 (0.8×, 92.30), daily_active_callers#1 (0.625×, 294.14), daily_active_callers#2 (0.747×, 130.95), latest_sessions_on_cell#0 (0.099×, 5.19), latest_sessions_on_cell#1 (0.529×, 2.29), churned_but_active#1 (0.54×, 13.80), dormant_devices#0 (0.413×, 0.85) | 543.8 |
| expert | daily_active_callers#0 (0.806×, 92.91), daily_active_callers#1 (0.624×, 288.98), daily_active_callers#2 (0.762×, 131.10) | 513.0 |
| advisor_verified:read_only | calls_at_cell_window#2 (0.156×, 4.27), daily_active_callers#0 (0.816×, 95.68), daily_active_callers#1 (0.642×, 300.42), daily_active_callers#2 (0.771×, 136.43), latest_sessions_on_cell#0 (0.099×, 5.07), latest_sessions_on_cell#1 (0.471×, 2.56), churned_but_active#1 (0.31×, 38.67), dormant_devices#0 (0.383×, 0.91) | 584.0 |

Screening quality (advisor, read_only): Spearman 0.962 on 74 queries; predicted read gain 67,481 ms/h vs measured 85,679 ms/h.

| Index | HypoPG MB | Real MB |
|---|---|---|
| `call_records(started_at)` | 211.78 | 141.55 |
| `data_sessions(started_at)` | 101.28 | 79.37 |
| `call_records(call_type, duration_s)` | 222.37 | 53.91 |
| `recharges(channel, recharged_at)` | 17.76 | 17.89 |
| `data_sessions(rat, duration_s)` | 96.22 | 27.83 |

| Advisor index | Write µs/row (95% CI) | Break-even inserts/h |
|---|---|---|
| `call_records(started_at)` | 1.117 (0.701 – 1.646) | 51,372,746 |
| `data_sessions(started_at)` | 0.627 (-14.121 – 1.987) | 38,448,018 |
| `call_records(call_type, duration_s)` | 1.917 (1.156 – 2.975) | 5,551,711 |
| `recharges(channel, recharged_at)` | 1.072 (0.898 – 1.907) | 2,933,614 |
| `data_sessions(rat, duration_s)` | 2.861 (1.038 – 3.803) | 765,549 |

Insert rates (data_rate profile, rows/h): {'call_records': 3703.71, 'data_sessions': 1851.85, 'recharges': 277.78, 'devices': 9.49, 'subscribers': 7.61}

### generated templates, scale s, start `fk`

`advisor-eval-generated-s-fk-20261204T062621Z.json`: 180 queries, 90 candidates, model `gbm_20261203T125326Z` (trained on: all), 82,737 EXPLAINs in 259.1 s, whole run 875 s. Before-time consistency across sets: spread 1.043×.

| Method | Indexes | Storage MB | Read ms/h before → after | Read time cut | Helped | Regressed | Net ms/h (read_only / data_rate / heavy_100x) | Precision |
|---|---|---|---|---|---|---|---|---|
| naive | 30 | 241.3 | 85,514 → 38,231 | 55.3% | 94 | 6 | 47,283 / 47,272 / 46,192 | – |
| expert | 10 | 281.1 | 82,815 → 45,191 | 45.4% | 83 | 0 | 37,624 / 37,617 / 36,984 | – |
| advisor_screened:read_only | 5 | 93.8 | 86,390 → 40,324 | 53.3% | 84 | 3 | 46,066 / 46,064 / 45,852 | 1.0 |
| advisor_screened:data_rate | 5 | 93.8 | 86,390 → 40,324 | 53.3% | 84 | 3 | 46,066 / 46,064 / 45,852 | 1.0 |
| advisor_screened:heavy_100x | 5 | 93.8 | 86,390 → 40,324 | 53.3% | 84 | 3 | 46,066 / 46,064 / 45,852 | 1.0 |
| advisor_verified:read_only | 5 | 93.8 | 86,390 → 40,324 | 53.3% | 84 | 3 | 46,066 / 46,064 / 45,852 | 1.0 |
| advisor_verified:data_rate | 5 | 93.8 | 86,390 → 40,324 | 53.3% | 84 | 3 | 46,066 / 46,064 / 45,852 | 1.0 |
| advisor_verified:heavy_100x | 5 | 93.8 | 86,390 → 40,324 | 53.3% | 84 | 3 | 46,066 / 46,064 / 45,852 | 1.0 |

| Method | Regressed queries (speedup, ms lost per run) | Sum ms lost per run |
|---|---|---|
| naive | gen_011#1 (0.295×, 0.07), gen_017#1 (0.689×, 0.12), gen_017#2 (0.678×, 0.13), gen_041#2 (0.582×, 0.13), gen_045#2 (0.509×, 0.07), gen_052#1 (0.29×, 0.07) | 0.6 |
| expert | none | 0.0 |
| advisor_verified:read_only | gen_011#1 (0.266×, 0.06), gen_020#1 (0.385×, 0.05), gen_052#1 (0.27×, 0.14) | 0.3 |

Screening quality (advisor, read_only): Spearman 0.891 on 103 queries; predicted read gain 47,306 ms/h vs measured 46,066 ms/h.

| Index | HypoPG MB | Real MB |
|---|---|---|
| `data_sessions(termination_cause, started_at)` | 40.52 | 38.04 |
| `call_records(started_at)` | 52.97 | 41.22 |
| `recharges(status, recharged_at)` | 5.59 | 4.52 |
| `subscribers(plan_id, segment, activated_at)` | 2.16 | 1.96 |
| `data_sessions(termination_cause, duration_s)` | 35.46 | 8.11 |

| Advisor index | Write µs/row (95% CI) | Break-even inserts/h |
|---|---|---|
| `data_sessions(termination_cause, started_at)` | 1.351 (0.848 – 3.64) | 3,557,943 |
| `call_records(started_at)` | 0.702 (0.144 – 1.132) | 14,685,121 |
| `recharges(status, recharged_at)` | 1.056 (0.019 – 1.872) | 7,357,303 |
| `subscribers(plan_id, segment, activated_at)` | 0.5 (0.091 – 1.911) | 4,977,134 |
| `data_sessions(termination_cause, duration_s)` | 1.709 (1.355 – 3.097) | 361,923 |

Insert rates (data_rate profile, rows/h): {'call_records': 925.93, 'data_sessions': 462.96, 'recharges': 69.45, 'devices': 2.38, 'subscribers': 1.9}
