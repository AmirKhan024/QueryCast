Dataset `20261203T063507Z`: 13388 labelled rows, 4 censored, 241 templates. q-error intervals: 95% bootstrap over templates.

| Split | Predictor | Test rows | q-error p50 [95% CI] | q-error p90 [95% CI] | p99 | within 2x | Spearman | slow P / R |
|---|---|---|---|---|---|---|---|---|
| generated_to_handwritten | baseline | 3936 | 1.418 [1.317, 1.569] | 4.219 [3.183, 6.798] | 20.265 | 0.722 | 0.973 | 0.854 / 0.917 |
| generated_to_handwritten | gbm_cost_only | 3936 | 1.486 [1.364, 1.624] | 3.939 [3.013, 5.522] | 21.81 | 0.706 | 0.971 | 0.887 / 0.948 |
| generated_to_handwritten | gbm | 3936 | 1.23 [1.188, 1.281] | 2.052 [1.802, 2.504] | 5.933 | 0.893 | 0.99 | 0.916 / 0.955 |
| grouped_kfold | baseline | 13388 | 1.536 [1.47, 1.615] | 5.724 [4.781, 6.897] | 107.898 | 0.653 | 0.943 | 0.856 / 0.847 |
| grouped_kfold | gbm_cost_only | 13388 | 1.47 [1.425, 1.529] | 4.329 [3.81, 5.164] | 61.984 | 0.71 | 0.952 | 0.874 / 0.882 |
| grouped_kfold | gbm | 13388 | 1.241 [1.221, 1.264] | 2.396 [2.155, 2.681] | 31.879 | 0.862 | 0.974 | 0.947 / 0.925 |
| heldout_scale | baseline | 3344 | 1.606 [1.513, 1.694] | 7.088 [5.612, 9.416] | 266.78 | 0.63 | 0.938 | 0.98 / 0.873 |
| heldout_scale | gbm_cost_only | 3344 | 1.509 [1.452, 1.571] | 3.53 [3.092, 4.15] | 36.372 | 0.715 | 0.956 | 0.969 / 0.938 |
| heldout_scale | gbm | 3344 | 1.246 [1.221, 1.276] | 2.355 [2.151, 2.738] | 16.421 | 0.865 | 0.976 | 0.979 / 0.949 |
| heldout_scale_and_templates | baseline | 3344 | 1.61 [1.513, 1.7] | 7.104 [5.625, 9.376] | 263.235 | 0.629 | 0.937 | 0.98 / 0.872 |
| heldout_scale_and_templates | gbm_cost_only | 3344 | 1.653 [1.571, 1.752] | 5.547 [4.378, 7.417] | 172.529 | 0.624 | 0.931 | 0.959 / 0.926 |
| heldout_scale_and_templates | gbm | 3344 | 1.333 [1.305, 1.366] | 3.17 [2.644, 3.776] | 82.692 | 0.812 | 0.962 | 0.968 / 0.934 |
| leave_one_family_out | baseline | 3936 | 1.422 [1.332, 1.564] | 4.302 [3.207, 6.551] | 19.841 | 0.716 | 0.972 | 0.889 / 0.912 |
| leave_one_family_out | gbm_cost_only | 3936 | 1.41 [1.318, 1.51] | 3.711 [2.827, 4.865] | 19.533 | 0.749 | 0.974 | 0.868 / 0.934 |
| leave_one_family_out | gbm | 3936 | 1.214 [1.172, 1.266] | 1.977 [1.738, 2.372] | 4.947 | 0.903 | 0.991 | 0.951 / 0.951 |

gbm / baseline q-error ratio (< 1 = model better), paired bootstrap:

- generated_to_handwritten: q_error_p50_ratio 0.867 [0.795, 0.928], q_error_p90_ratio 0.486 [0.316, 0.632]
- grouped_kfold: q_error_p50_ratio 0.808 [0.774, 0.842], q_error_p90_ratio 0.418 [0.361, 0.484]
- heldout_scale: q_error_p50_ratio 0.776 [0.74, 0.819], q_error_p90_ratio 0.332 [0.267, 0.407]
- heldout_scale_and_templates: q_error_p50_ratio 0.828 [0.786, 0.878], q_error_p90_ratio 0.446 [0.358, 0.543]
- leave_one_family_out: q_error_p50_ratio 0.854 [0.792, 0.912], q_error_p90_ratio 0.46 [0.312, 0.587]

90% range (headline): factor 2.601, coverage on labelled test rows 0.939 (0 censored test rows)

Gate: PASSED: q_error_p50_ratio 0.867 CI [0.795, 0.928]: ok; q_error_p90_ratio 0.486 CI [0.316, 0.632]: ok
