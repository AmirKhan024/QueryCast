Dataset `20261203T063507Z`: 13388 labelled rows, 4 censored, 241 templates. q-error intervals: 95% bootstrap over templates.

| Split | Predictor | Test rows | q-error p50 [95% CI] | q-error p90 [95% CI] | p99 | within 2x | Spearman | slow P / R |
|---|---|---|---|---|---|---|---|---|
| generated_to_handwritten | baseline | 3936 | 1.418 [1.317, 1.569] | 4.219 [3.183, 6.798] | 20.265 | 0.722 | 0.973 | 0.854 / 0.917 |
| generated_to_handwritten | gbm_cost_only | 3936 | 1.455 [1.352, 1.611] | 4.033 [2.988, 5.635] | 20.961 | 0.713 | 0.971 | 0.856 / 0.953 |
| generated_to_handwritten | gbm | 3936 | 1.215 [1.179, 1.257] | 2.063 [1.783, 2.565] | 8.043 | 0.894 | 0.99 | 0.933 / 0.937 |
| grouped_kfold | baseline | 13388 | 1.536 [1.47, 1.615] | 5.724 [4.781, 6.897] | 107.898 | 0.653 | 0.943 | 0.856 / 0.847 |
| grouped_kfold | gbm_cost_only | 13388 | 1.452 [1.411, 1.504] | 4.121 [3.695, 4.782] | 62.163 | 0.719 | 0.953 | 0.881 / 0.883 |
| grouped_kfold | gbm | 13388 | 1.235 [1.217, 1.256] | 2.36 [2.163, 2.66] | 31.545 | 0.862 | 0.975 | 0.954 / 0.915 |
| heldout_scale | baseline | 3344 | 1.606 [1.513, 1.694] | 7.088 [5.612, 9.416] | 266.78 | 0.63 | 0.938 | 0.98 / 0.873 |
| heldout_scale | gbm_cost_only | 3344 | 1.503 [1.419, 1.572] | 3.582 [3.138, 4.359] | 37.669 | 0.719 | 0.952 | 0.969 / 0.932 |
| heldout_scale | gbm | 3344 | 1.296 [1.266, 1.32] | 2.454 [2.215, 2.747] | 15.691 | 0.85 | 0.97 | 0.975 / 0.95 |
| heldout_scale_and_templates | baseline | 3344 | 1.61 [1.513, 1.7] | 7.104 [5.625, 9.376] | 263.235 | 0.629 | 0.937 | 0.98 / 0.872 |
| heldout_scale_and_templates | gbm_cost_only | 3344 | 1.662 [1.574, 1.784] | 5.808 [4.672, 7.24] | 157.138 | 0.613 | 0.928 | 0.952 / 0.919 |
| heldout_scale_and_templates | gbm | 3344 | 1.354 [1.312, 1.394] | 3.183 [2.767, 3.903] | 32.522 | 0.79 | 0.954 | 0.969 / 0.931 |
| leave_one_family_out | baseline | 3936 | 1.422 [1.332, 1.564] | 4.302 [3.207, 6.551] | 19.841 | 0.716 | 0.972 | 0.889 / 0.912 |
| leave_one_family_out | gbm_cost_only | 3936 | 1.398 [1.311, 1.545] | 3.728 [2.864, 4.927] | 17.531 | 0.74 | 0.975 | 0.887 / 0.947 |
| leave_one_family_out | gbm | 3936 | 1.206 [1.174, 1.247] | 2.002 [1.732, 2.414] | 5.681 | 0.899 | 0.991 | 0.945 / 0.942 |

gbm / baseline q-error ratio (< 1 = model better), paired bootstrap:

- generated_to_handwritten: q_error_p50_ratio 0.857 [0.785, 0.913], q_error_p90_ratio 0.489 [0.316, 0.62]
- grouped_kfold: q_error_p50_ratio 0.804 [0.769, 0.836], q_error_p90_ratio 0.412 [0.358, 0.478]
- heldout_scale: q_error_p50_ratio 0.807 [0.762, 0.853], q_error_p90_ratio 0.346 [0.275, 0.422]
- heldout_scale_and_templates: q_error_p50_ratio 0.841 [0.796, 0.89], q_error_p90_ratio 0.448 [0.362, 0.542]
- leave_one_family_out: q_error_p50_ratio 0.848 [0.785, 0.902], q_error_p90_ratio 0.465 [0.317, 0.6]

90% range (headline): factor 2.656, coverage on test 0.941

Gate: PASSED: q_error_p50_ratio 0.857 CI [0.785, 0.913]: ok; q_error_p90_ratio 0.489 CI [0.316, 0.62]: ok
