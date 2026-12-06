const LEGEND = [
  ['ml', 'the learned model (LightGBM)'],
  ['llm', 'an LLM writes text'],
  ['code', 'plain code checks and decides'],
  ['person', 'people, screens, servers'],
  ['data', 'data, database, measurements'],
];

// ---------------------------------------------------------------------------------------------------------------------
function overview() {
  const d = diagram('overview', 1900, 1300);
  title(d, 'QueryCast: the whole system', 'Predict a query\'s run time from its plan alone, then recommend the few indexes that save the most, proven by measurement.');

  const you = box(d, 40, 140, 230, 120, ['You', 'paste a SELECT,', 'or a workload'], { fill: 'person' });
  const web = box(d, 340, 140, 330, 120, ['Web page + REST API', 'FastAPI behind Caddy', 'HTTPS, rate limits'], { fill: 'person' });
  const guard = box(d, 760, 140, 330, 120, ['SQL guard', 'PostgreSQL\'s own parser:', 'one read-only SELECT'], { fill: 'code' });
  const pg = box(d, 1180, 140, 380, 120, ['PostgreSQL 18 + HypoPG', 'telecom data, 4 sizes;', 'EXPLAIN only, read-only role'], { fill: 'data' });
  box(d, 1630, 140, 230, 120, ['Never run', 'your query is planned,', 'not executed'], { fill: 'grey', title: 22, sub: 18 });
  arrow(d, [you.r, web.l]);
  arrow(d, [[670, 175], [760, 175]]);
  arrow(d, [[760, 228], [670, 228]], { dashed: true, color: '#9a3412', label: 'refused', ly: 18, lsize: 17 });
  arrow(d, [guard.r, pg.l], { label: 'EXPLAIN' });

  // 1. Predict
  frame(d, 30, 310, 1840, 210, '1 · Predict the run time (Stages 2-3)', { tx: 300 });
  const plan = box(d, 60, 375, 290, 120, ['Plan (JSON)', 'operators, estimated', 'rows and costs'], { fill: 'data' });
  arrow(d, [[1370, 260], [1370, 290], [205, 290], [205, 375]], { label: 'plan', at: 1, ly: 0 });
  const feat = box(d, 420, 375, 310, 120, ['108 plan features', 'per operator: count,', 'cost, rows; JIT; LIMIT'], { fill: 'code' });
  const model = box(d, 800, 375, 330, 120, ['LightGBM model', 'corrects PostgreSQL\'s', 'own cost-based guess'], { fill: 'ml' });
  const pred = box(d, 1200, 375, 280, 120, ['Prediction', 'ms + 90% range', '+ risk warnings'], { fill: 'person' });
  box(d, 1550, 375, 300, 120, ['Typical error', '1.23× (model) vs', '1.42× (cost alone)'], { fill: 'grey', title: 22, sub: 19 });
  arrow(d, [plan.r, feat.l]);
  arrow(d, [feat.r, model.l]);
  arrow(d, [model.r, pred.l]);

  // 2. Advise
  frame(d, 30, 550, 1840, 220, '2 · Recommend indexes (Stage 4)', { tx: 300 });
  const cand = box(d, 60, 615, 300, 130, ['Candidate indexes', 'from the filters, joins', 'and sort keys in plans'], { fill: 'code' });
  const what = box(d, 420, 615, 300, 130, ['What-if plans', 'HypoPG: hypothetical', 'indexes, nothing built'], { fill: 'data' });
  const score = box(d, 780, 615, 300, 130, ['Model scores', 'every query\'s time', 'with and without'], { fill: 'ml' });
  const greedy = box(d, 1140, 615, 330, 130, ['Greedy choice', 'max Σ calls/h × ms saved', 'minus insert overhead'], { fill: 'code', sub: 18 });
  box(d, 1530, 615, 320, 130, ['Explanation', 'an LLM writes it; code', 'checks every number'], { fill: 'llm' });
  arrow(d, [cand.r, what.l]);
  arrow(d, [what.r, score.l]);
  arrow(d, [score.r, greedy.l]);
  arrow(d, [greedy.r, [1530, 680]]);
  arrow(d, [[965, 495], [965, 615]], { dashed: true, label: 'same model', ly: 0, lsize: 17 });

  // 3. Proof + real workloads
  frame(d, 30, 800, 1840, 220, '3 · Proof and real workloads (sandbox, Stages 4-5)', { tx: 300 });
  const coll = box(d, 60, 865, 340, 130, ['Workload collector', 'pg_stat_statements: what', 'the database really ran'], { fill: 'code' });
  const sim = box(d, 470, 865, 320, 130, ['Traffic simulator', 'replays a workload so', 'the collector is tested'], { fill: 'code' });
  const sb = box(d, 1110, 865, 360, 130, ['Sandbox A/B test', 'build the indexes for real,', 'measure before vs after'], { fill: 'code' });
  box(d, 1530, 865, 320, 130, ['vs an expert', 'advisor: 69-76% less', 'read time, 5 indexes'], { fill: 'grey', title: 22, sub: 19 });
  arrow(d, [[230, 865], [230, 745]], { label: 'top queries', ly: 0, lx: 0, lsize: 17 });
  arrow(d, [sim.l, coll.r], { label: 'runs', lsize: 17 });
  arrow(d, [[1290, 745], [1290, 865]], { label: 'offline', ly: 0, lsize: 17 });
  arrow(d, [sb.r, [1530, 930]]);

  // Ground truth
  frame(d, 30, 1050, 1840, 170, 'Built first, then frozen: the ground truth everything is measured against');
  const gx = [60, 430, 800, 1170, 1540], gw = 320;
  box(d, gx[0], 1100, gw, 100, ['Telecom database', '7 tables, 100K-20M calls'], { fill: 'data' });
  box(d, gx[1], 1100, gw, 100, ['241 query templates', '41 hand-written + 200 generated'], { fill: 'data', sub: 18 });
  box(d, gx[2], 1100, gw, 100, ['13,388 timed queries', '4 sizes × 3 index setups'], { fill: 'data' });
  box(d, gx[3], 1100, gw, 100, ['5 honest test splits', 'unseen templates and sizes'], { fill: 'data' });
  box(d, gx[4], 1100, gw, 100, ['Runs on AWS', 'CI/CD, Grafana, alerts'], { fill: 'person' });
  legend(d, 50, 1250, LEGEND, { cols: 5, cw: 370 });
}

// ---------------------------------------------------------------------------------------------------------------------
function database() {
  const d = diagram('database', 1900, 1130);
  title(d, 'The benchmark database: a mobile operator', '7 tables, 8 foreign keys. The same schema is generated at 4 sizes (bench_xs ... bench_l) from a fixed seed.');

  const plans = table(d, 40, 150, 330, 'plans', [['plan_id', 'PK'], ['name', 'UNIQUE'], ['plan_type', ''], ['monthly_fee', ''], ['data_quota_mb', ''], ['voice_minutes', ''], ['sms_quota', ''], ['launched_on', ''], ['is_active', '']]);
  const subs = table(d, 480, 150, 380, 'subscribers', [['subscriber_id', 'PK'], ['msisdn', 'UNIQUE'], ['plan_id', 'FK'], ['home_region', ''], ['segment', ''], ['status', ''], ['activated_at', ''], ['churned_at', '']], { fill: 'person' });
  const dev = table(d, 970, 150, 380, 'devices', [['device_id', 'PK'], ['subscriber_id', 'FK'], ['imei', 'UNIQUE'], ['brand', ''], ['model', ''], ['os', ''], ['supports_5g', ''], ['first_seen_at', '']]);
  box(d, 1460, 150, 400, 300, ['4 sizes, one schema', 'xs: 2K subscribers, 100K calls', 's: 50K subs, 2M calls, 408 MB', 'm: 200K subs, 8M calls, 1.6 GB', 'l: 500K subs, 20M calls, 4.1 GB', '+ data sessions and recharges'], { fill: 'grey', title: 24, sub: 19 });

  const rec = table(d, 40, 600, 330, 'recharges', [['recharge_id', 'PK'], ['subscriber_id', 'FK'], ['amount', ''], ['channel', ''], ['status', ''], ['recharged_at', '']], { fill: 'code' });
  const cdr = table(d, 480, 600, 380, 'call_records', [['cdr_id', 'PK'], ['subscriber_id', 'FK'], ['other_party', ''], ['call_type', ''], ['direction', ''], ['started_at', ''], ['duration_s', ''], ['cell_id', 'FK'], ['result', ''], ['charge', '']], { fill: 'code' });
  const ds = table(d, 970, 600, 380, 'data_sessions', [['session_id', 'PK'], ['subscriber_id', 'FK'], ['device_id', 'FK'], ['cell_id', 'FK'], ['started_at', ''], ['duration_s', ''], ['bytes_up', ''], ['bytes_down', ''], ['apn', ''], ['rat', ''], ['termination_cause', '']], { fill: 'code' });
  const cell = table(d, 1460, 600, 400, 'cell_towers', [['cell_id', 'PK'], ['region', ''], ['city', ''], ['technology', ''], ['latitude', ''], ['longitude', ''], ['commissioned_on', '']]);

  arrow(d, [subs.at(2, 'l'), [425, subs.at(2, 'l')[1]], [425, plans.at(0, 'r')[1]], plans.at(0, 'r')]);
  arrow(d, [dev.at(1, 'l'), [915, dev.at(1, 'l')[1]], [915, subs.at(0, 'r')[1]], subs.at(0, 'r')]);
  arrow(d, [[205, 600], [205, 540], [560, 540], [560, subs.y + subs.h]]);
  arrow(d, [[670, 600], [670, subs.y + subs.h]], { label: 'many to one', ly: 0, lsize: 16 });
  arrow(d, [[1010, 600], [1010, 510], [800, 510], [800, subs.y + subs.h]]);
  arrow(d, [[1200, 600], [1200, dev.y + dev.h]]);
  arrow(d, [ds.at(3, 'r'), [1405, ds.at(3, 'r')[1]], [1405, cell.at(0, 'l')[1]], cell.at(0, 'l')]);
  arrow(d, [[670, cdr.y + cdr.h], [670, 1035], [1660, 1035], [1660, cell.y + cell.h]], { label: 'call_records.cell_id', at: 1, ly: 0, lsize: 16 });

  legend(d, 40, 1075, [['code', 'event tables (millions of rows)'], ['person', 'the customer hub'], ['data', 'reference tables']], { cols: 3, cw: 470 });
}

// ---------------------------------------------------------------------------------------------------------------------
function splits() {
  const d = diagram('splits', 1900, 1050);
  title(d, 'Honest evaluation: test on what the model never saw', 'Rows from one query template never land on both sides. Every split, every model, same features.');

  // The pool
  frame(d, 30, 140, 1840, 200, 'The labelled pool: 13,388 timed queries');
  box(d, 60, 195, 520, 120, ['41 hand-written templates', 'in 6 families: lookup, range_filter,', 'aggregate, top_n, join_subquery, ...'], { fill: 'person', sub: 18 });
  box(d, 640, 195, 520, 120, ['200 generated templates', 'random joins, filters, groups and', 'sorts, written by a seeded generator'], { fill: 'data', sub: 18 });
  box(d, 1220, 195, 620, 120, ['× parameter sets × 4 sizes × 3 index setups', 'xs, s, m, l  ·  pk_only, fk, tuned', 'label = median of the warm runs (ms)'], { fill: 'grey', sub: 19, title: 22 });

  const rows = [
    ['Headline', 'the 200 generated templates', 'the 41 hand-written ones (3,936 rows)', 'written by a different "author"'],
    ['Grouped 5-fold', 'all 241 templates in 5 groups', 'each group tested once (13,388 rows)', 'every template judged unseen'],
    ['Unseen size', 'sizes xs, s, m', 'size l, 2.5× the largest seen', 'does it extrapolate?'],
    ['Unseen size + templates', 'xs, s, m, generated templates only', 'l, hand-written templates only', 'the hardest split'],
    ['Leave one family out', 'everything except one hand-written family', 'that family; repeated for all 6', 'a new kind of query'],
  ];
  const y0 = 380, rh = 108;
  rows.forEach(([name, tr, te, why], i) => {
    const y = y0 + i * (rh + 12);
    box(d, 60, y, 330, rh, [name], { fill: 'code', title: 24 });
    box(d, 440, y, 520, rh, ['Train', tr], { fill: 'data', title: 20, sub: 19 });
    box(d, 1010, y, 520, rh, ['Test', te], { fill: 'warn', title: 20, sub: 19 });
    text(d, 1700, y + rh / 2, why, { size: 19, anchor: 'middle', color: '#333' });
  });
  text(d, 40, 1020, 'Gate: a new model is promoted only if it beats PostgreSQL\'s cost estimate on the headline split, on median AND 90th-percentile error, with the 95% interval below 1.', { size: 20, color: '#333' });
}

overview(); database(); splits();
