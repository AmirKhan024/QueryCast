Dataset `20261203T131532Z`: 13384 labelled rows, 8 censored, 241 templates. q-error intervals: 95% bootstrap over templates.

| Split | Predictor | Test rows | q-error p50 [95% CI] | q-error p90 [95% CI] | p99 | within 2x | Spearman | slow P / R |
|---|---|---|---|---|---|---|---|---|
| generated_to_handwritten | baseline | 3935 | 1.503 [1.397, 1.669] | 5.286 [3.272, 8.275] | 25.454 | 0.699 | 0.974 | 0.992 / 0.842 |
| generated_to_handwritten | gbm_cost_only | 3935 | 1.487 [1.357, 1.639] | 4.017 [3.121, 5.598] | 21.048 | 0.695 | 0.974 | 0.944 / 0.929 |
| generated_to_handwritten | gbm | 3935 | 1.226 [1.184, 1.284] | 2.209 [1.857, 2.64] | 7.189 | 0.872 | 0.99 | 0.966 / 0.939 |
| grouped_kfold | baseline | 13384 | 1.625 [1.561, 1.699] | 6.438 [5.232, 7.747] | 186.97 | 0.641 | 0.947 | 0.978 / 0.792 |
| grouped_kfold | gbm_cost_only | 13384 | 1.485 [1.433, 1.547] | 4.587 [4.021, 5.383] | 84.507 | 0.687 | 0.954 | 0.923 / 0.883 |
| grouped_kfold | gbm | 13384 | 1.235 [1.214, 1.258] | 2.434 [2.191, 2.757] | 36.939 | 0.861 | 0.977 | 0.961 / 0.924 |
| heldout_scale | baseline | 3340 | 1.826 [1.693, 1.953] | 7.848 [6.43, 10.957] | 347.945 | 0.556 | 0.946 | 0.98 / 0.742 |
| heldout_scale | gbm_cost_only | 3340 | 1.444 [1.389, 1.496] | 3.554 [3.114, 4.364] | 48.838 | 0.736 | 0.963 | 0.972 / 0.895 |
| heldout_scale | gbm | 3340 | 1.25 [1.22, 1.278] | 2.324 [2.113, 2.663] | 22.556 | 0.863 | 0.98 | 0.986 / 0.897 |
| heldout_scale_and_templates | baseline | 3340 | 1.826 [1.695, 1.954] | 7.817 [6.417, 10.792] | 346.057 | 0.558 | 0.946 | 0.98 / 0.74 |
| heldout_scale_and_templates | gbm_cost_only | 3340 | 1.642 [1.57, 1.717] | 5.758 [4.705, 8.134] | 164.412 | 0.637 | 0.941 | 0.961 / 0.858 |
| heldout_scale_and_templates | gbm | 3340 | 1.321 [1.287, 1.362] | 3.289 [2.671, 4.054] | 54.095 | 0.797 | 0.966 | 0.979 / 0.878 |
| leave_one_family_out | baseline | 3935 | 1.515 [1.371, 1.663] | 5.366 [3.257, 7.967] | 25.262 | 0.7 | 0.974 | 0.993 / 0.842 |
| leave_one_family_out | gbm_cost_only | 3935 | 1.433 [1.313, 1.57] | 3.777 [2.947, 5.321] | 20.442 | 0.72 | 0.976 | 0.951 / 0.925 |
| leave_one_family_out | gbm | 3935 | 1.198 [1.164, 1.244] | 2.04 [1.766, 2.405] | 5.817 | 0.895 | 0.992 | 0.961 / 0.939 |

gbm / baseline q-error ratio (< 1 = model better), paired bootstrap:

- generated_to_handwritten: q_error_p50_ratio 0.815 [0.748, 0.87], q_error_p90_ratio 0.418 [0.29, 0.614]
- grouped_kfold: q_error_p50_ratio 0.76 [0.732, 0.787], q_error_p90_ratio 0.378 [0.327, 0.442]
- heldout_scale: q_error_p50_ratio 0.684 [0.646, 0.726], q_error_p90_ratio 0.296 [0.23, 0.351]
- heldout_scale_and_templates: q_error_p50_ratio 0.724 [0.682, 0.769], q_error_p90_ratio 0.421 [0.317, 0.502]
- leave_one_family_out: q_error_p50_ratio 0.791 [0.728, 0.868], q_error_p90_ratio 0.38 [0.27, 0.587]

90% range (headline): factor 2.712, coverage on labelled test rows 0.939 (1 censored test rows)

Gate: PASSED: q_error_p50_ratio 0.815 CI [0.748, 0.87]: ok; q_error_p90_ratio 0.418 CI [0.29, 0.614]: ok
