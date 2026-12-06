// Charts. Every number is copied from a saved result file (named under each chart).

// ---------------------------------------------------------------------------------------------------------------------
function qerrorChart() {
  const d = diagram('chart-qerror', 1900, 1000);
  title(d, 'Prediction error: the model vs PostgreSQL\'s own estimate', 'q-error = max(predicted/actual, actual/predicted). 1.0× is perfect, lower is better; bars start at 1.0×.');
  const rows = [
    ['Unseen hand-written templates', '(headline)', 1.418, 1.23, 4.219, 2.052],
    ['Grouped 5-fold', 'all 241 templates', 1.536, 1.241, 5.724, 2.396],
    ['Unseen data size', 'test on l (20M calls)', 1.606, 1.246, 7.088, 2.355],
    ['Unseen size + templates', 'the hardest split', 1.61, 1.333, 7.104, 3.17],
    ['Unseen query family', 'leave one family out', 1.422, 1.214, 4.302, 1.977],
  ];
  const xa = 520, wa = 470, sa = wa / 0.7;   // median panel: 1.0 → 1.7
  const xb = 1160, wb = 560, sb = wb / 6.3;  // p90 panel: 1.0 → 7.3
  const top = 220, bh = 32, gg = 44;
  text(d, xa, 175, 'Typical case (median)', { size: 24, bold: true });
  text(d, xb, 175, 'Bad cases (90th percentile)', { size: 24, bold: true });
  rows.forEach(([a, b, b50, m50, b90, m90], i) => {
    const y = top + i * (2 * bh + 8 + gg);
    text(d, xa - 30, y + bh - 8, a, { size: 22, anchor: 'end', bold: true });
    text(d, xa - 30, y + bh + 22, b, { size: 19, anchor: 'end', color: '#555' });
    hbar(d, xa, y, (b50 - 1) * sa, bh, 'grey', b50.toFixed(2) + '×', { size: 20, bold: false });
    hbar(d, xa, y + bh + 8, (m50 - 1) * sa, bh, 'ml', m50.toFixed(2) + '×', { size: 20 });
    hbar(d, xb, y, (b90 - 1) * sb, bh, 'grey', b90.toFixed(2) + '×', { size: 20, bold: false });
    hbar(d, xb, y + bh + 8, (m90 - 1) * sb, bh, 'ml', m90.toFixed(2) + '×', { size: 20 });
  });
  vline(d, xa, top - 15, top + 5 * (2 * bh + 8 + gg) - 30);
  vline(d, xb, top - 15, top + 5 * (2 * bh + 8 + gg) - 30);
  legend(d, 520, 830, [['grey', 'PostgreSQL cost estimate converted to ms'], ['ml', 'QueryCast model']], { cols: 2, cw: 560 });
  text(d, 40, 900, 'On every split the model\'s 90th-percentile error is 0.33-0.49 of the baseline\'s, with the 95% interval below 1 (paired bootstrap over templates).', { size: 20, color: '#333' });
  text(d, 40, 940, 'Source: reports/stage-2-results/eval.md (13,388 timed queries, 241 templates).', { size: 19, color: '#555' });
}

// ---------------------------------------------------------------------------------------------------------------------
function modelsChart() {
  const d = diagram('chart-models', 1900, 1080);
  title(d, 'Why LightGBM? Five model families, same data, same test', 'Train on the 200 generated templates, test on the 41 hand-written ones (3,936 queries). Lower is better.');
  const rows = [
    ['Cost line only', 'PostgreSQL\'s estimate → ms', 'grey', 1.418, 4.219, 20.26, '0.0 s'],
    ['Linear regression', 'ridge on all 108 features', 'code', 1.396, 2.937, 11.75, '0.7 s'],
    ['Random forest', '500 deep trees, averaged', 'data', 1.208, 2.047, 6.91, '25.2 s'],
    ['Boosted trees', 'LightGBM, from zero', 'llm', 1.204, 2.09, 7.58, '4.5 s'],
    ['Boosted trees on the cost line', 'LightGBM residual (ours)', 'ml', 1.23, 2.052, 5.93, '5.2 s'],
  ];
  const xa = 600, sa = 430 / 3.3;   // p90: 1 → 4.3
  const xb = 1120, sb = 430 / 19.3; // p99: 1 → 20.3
  const xc = 1720;
  const top = 220, bh = 62, gap = 42;
  text(d, xa, 175, '90th percentile', { size: 24, bold: true });
  text(d, xb, 175, '99th percentile (worst 1%)', { size: 24, bold: true });
  text(d, xc, 160, 'median', { size: 21, bold: true, anchor: 'middle' });
  text(d, xc, 188, 'train time', { size: 19, anchor: 'middle', color: '#555' });
  rows.forEach(([a, b, fill, p50, p90, p99, secs], i) => {
    const y = top + i * (bh + gap);
    const ours = i === 4;
    text(d, xa - 30, y + 18, a, { size: 22, anchor: 'end', bold: true });
    text(d, xa - 30, y + 46, b, { size: 19, anchor: 'end', color: '#555' });
    hbar(d, xa, y, (p90 - 1) * sa, bh, fill, p90.toFixed(2) + '×', { bold: ours });
    hbar(d, xb, y, (p99 - 1) * sb, bh, fill, p99.toFixed(1) + '×', { bold: ours });
    text(d, xc, y + 18, p50.toFixed(2) + '×', { size: 22, anchor: 'middle', bold: ours });
    text(d, xc, y + 46, secs, { size: 19, anchor: 'middle', color: '#555' });
  });
  vline(d, xa, top - 15, top + 5 * (bh + gap) - 25);
  vline(d, xb, top - 15, top + 5 * (bh + gap) - 25);
  const notes = [
    'Linear models add effects up but can\'t combine them (a LIMIT saves time only if matching rows come early). 1.4-2× worse at p90.',
    'The three tree models tie on the median (1.20-1.23×); on grouped 5-fold plain boosting is slightly ahead (p90 2.33 vs 2.40). Differences there are noise.',
    'Boosting on the cost line was kept: the smallest tail on unseen templates (p99 5.9× vs 6.9-7.6×), ~5× faster to train than the forest, a small model file,',
    'and trees can\'t predict past the slowest time they saw, while the cost line grows with the plan\'s cost, which matters on bigger data than in training.',
  ];
  notes.forEach((t, i) => text(d, 40, 760 + i * 40, t, { size: 20, color: '#333' }));
  text(d, 40, 940, 'Not tried: XGBoost/CatBoost (same family as boosted trees) and neural networks (13K rows from 241 templates is small for them; trees need no scaling).', { size: 19, color: '#555' });
  text(d, 40, 980, 'Train time: 5-fold, all 241 templates. Settings fixed before looking at results. Source: evals/predictor/compare_models.py →', { size: 19, color: '#555' });
  text(d, 40, 1014, 'reports/stage-2-results/model-comparison-20261203T063507Z-20261206T093802Z.json', { size: 19, color: '#555' });
}

// ---------------------------------------------------------------------------------------------------------------------
function advisorChart() {
  const d = diagram('chart-advisor', 1900, 960);
  title(d, 'Index advice, measured: QueryCast vs an expert vs a rule of thumb', 'Built for real in the sandbox and timed with / without. 123 hand-written queries no setting was tuned on.');
  const groups = [
    ['2M call records (s)', [['Rule of thumb', 'grey', 62.1, '18 indexes · 159 MB'], ['Expert', 'data', 60.3, '10 indexes · 281 MB'], ['QueryCast', 'ml', 69.0, '5 indexes · 139 MB']]],
    ['8M call records (m)', [['Rule of thumb', 'grey', 72.6, '18 indexes · 605 MB'], ['Expert', 'data', 67.4, '10 indexes · 1,095 MB'], ['QueryCast', 'ml', 75.7, '5 indexes · 321 MB']]],
  ];
  const x0 = 470, sc = 9.0, bh = 50;
  let y = 190;
  groups.forEach(([g, bars]) => {
    text(d, 40, y + 10, g, { size: 26, bold: true });
    y += 40;
    bars.forEach(([name, fill, v, note]) => {
      const ours = name === 'QueryCast';
      text(d, x0 - 24, y + bh / 2, name, { size: 22, anchor: 'end', bold: ours });
      hbar(d, x0, y, v * sc, bh, fill, v.toFixed(1) + '% less read time', { bold: ours });
      text(d, x0 + v * sc + 290, y + bh / 2, note, { size: 20, color: '#444' });
      y += bh + 16;
    });
    y += 30;
  });
  vline(d, x0, 220, y - 40);
  text(d, 40, 770, 'Rule of thumb: an index on every filtered or joined column. Expert: the hand-made "tuned" index set from Stage 1 (10 indexes, written before the advisor existed).', { size: 20, color: '#333' });
  text(d, 40, 808, 'Every QueryCast index, tested alone, paid for its write cost (precision 1.0). Queries made slower: QueryCast 4 / 8, expert 0 / 3, rule of thumb 6 / 8.', { size: 20, color: '#333' });
  text(d, 40, 846, 'Those slowdowns are the planner choosing a worse plan with the new index; a stricter "guard" option removes them at a cost of 4-46 points of saving.', { size: 20, color: '#9a3412' });
  text(d, 40, 900, 'Source: reports/stage-4-results/advisor-summary.md (advisor-eval-handwritten-{s,m}-fk-20261204T06*.json).', { size: 19, color: '#555' });
}

// ---------------------------------------------------------------------------------------------------------------------
function collectorChart() {
  const d = diagram('chart-collector', 1900, 900);
  title(d, 'Stage 5: how much survives with only pg_stat_statements?', '60 templates no setting was tuned on (seed 778), one simulated hour, 3 runs. Measured in the sandbox on the real queries.');
  const x0 = 520, sc = 10;
  text(d, 40, 185, 'Measured read-time cut', { size: 26, bold: true });
  text(d, x0 - 24, 250, 'Full information', { size: 22, anchor: 'end', bold: true });
  text(d, x0 - 24, 278, 'real SQL, true rates', { size: 19, anchor: 'end', color: '#555' });
  hbar(d, x0, 230, 30.1 * sc, 60, 'data', '30.1%');
  text(d, x0 + 30.1 * sc + 120, 260, '5 indexes · 199 MB', { size: 20, color: '#444' });
  text(d, x0 - 24, 340, 'Collector', { size: 22, anchor: 'end', bold: true });
  text(d, x0 - 24, 368, 'pg_stat_statements only', { size: 19, anchor: 'end', color: '#555' });
  hbar(d, x0, 320, 25.6 * sc, 60, 'ml', '25.6%');
  text(d, x0 + 30.1 * sc + 120, 350, '3 indexes · 63 MB  →  0.85 of the full result', { size: 20, color: '#444' });
  vline(d, x0, 215, 395);

  text(d, 40, 470, 'Its own prediction vs what was measured', { size: 26, bold: true });
  text(d, x0 - 24, 535, 'Predicted', { size: 22, anchor: 'end', bold: true });
  text(d, x0 - 24, 563, 'from generic plans', { size: 19, anchor: 'end', color: '#555' });
  hbar(d, x0, 515, 87 * sc, 60, 'warn', '87%');
  text(d, x0 - 24, 625, 'Measured', { size: 22, anchor: 'end', bold: true });
  hbar(d, x0, 605, 25.6 * sc, 60, 'ml', '25.6%');
  vline(d, x0, 500, 680);
  text(d, 40, 740, 'The choice of indexes holds up; the promised milliseconds do not. Without values, a generic plan assumes a range like t >= $1 AND t < $2', { size: 20, color: '#333' });
  text(d, 40, 776, 'matches about 0.5% of rows, so range indexes look like near-total wins. The output says so and asks for a sandbox test.', { size: 20, color: '#333' });
  text(d, 40, 830, 'Source: reports/stage-5-results/collect-eval-summary-generated-s-fk-seed778-20261206T081026Z.json', { size: 19, color: '#555' });
}

qerrorChart(); modelsChart(); advisorChart(); collectorChart();
