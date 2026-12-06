// ---------------------------------------------------------------------------------------------------------------------
function stage1() {
  const d = diagram('stage1-data', 1900, 900);
  title(d, 'Stage 1: building the ground truth', 'Generate the data, run every query for real, keep the plan and the measured time. Only on databases we own.');

  const gen = box(d, 40, 170, 280, 150, ['Generator', 'seeded: same seed,', 'same rows'], { fill: 'code' });
  const sch = box(d, 390, 150, 320, 190, ['4 schemas', 'bench_xs  100K calls', 'bench_s  2M calls', 'bench_m  8M calls', 'bench_l  20M calls'], { fill: 'data' });
  const idx = box(d, 780, 150, 320, 190, ['3 index setups', 'pk_only: keys only', 'fk: + foreign keys', 'tuned: + hand-picked'], { fill: 'data' });
  const tpl = box(d, 1170, 150, 330, 190, ['241 templates', '41 hand-written × 8', 'parameter sets', '200 generated × 4', 'parameter sets'], { fill: 'person' });
  arrow(d, [gen.r, sch.l]);
  arrow(d, [sch.r, idx.l]);
  arrow(d, [idx.r, tpl.l]);

  frame(d, 30, 400, 1840, 260, 'The runner, for every (query, size, index setup)', { tx: 300 });
  const ex = box(d, 60, 470, 330, 160, ['1. EXPLAIN', 'plan as JSON: the', 'only thing the model', 'will ever see'], { fill: 'code' });
  const run = box(d, 450, 470, 360, 160, ['2. Run it 5 times', 'EXPLAIN ANALYZE as a', 'read-only role, 30 s', 'timeout per run'], { fill: 'code' });
  const lab = box(d, 870, 470, 330, 160, ['3. Label', 'median of the warm', 'runs (2-5): run 1', 'warms the cache'], { fill: 'code' });
  const chk = box(d, 1260, 470, 300, 160, ['4. Check', 'executed plan =', 'EXPLAIN plan?', '(0 differed)'], { fill: 'code' });
  const cens = box(d, 1620, 470, 230, 160, ['Timeout?', 'kept as "at least', '30 s" (censored)'], { fill: 'warn', sub: 18 });
  arrow(d, [[1335, 340], [1335, 380], [225, 380], [225, 470]]);
  arrow(d, [ex.r, run.l]);
  arrow(d, [run.r, lab.l]);
  arrow(d, [lab.r, chk.l]);
  arrow(d, [chk.r, cens.l]);

  const out = [
    ['13,392 rows', '13,388 timed', '+ 4 timeouts'],
    ['1,379 plan shapes', 'distinct operator', 'trees'],
    ['Noise 1.15×', 'median max/min', 'across a query\'s runs'],
    ['Fingerprint', 'CPU, RAM, PG settings', 'saved with every run'],
  ];
  out.forEach((ls, i) => box(d, 60 + i * 455, 710, 420, 140, ls, { fill: 'data' }));
}

// ---------------------------------------------------------------------------------------------------------------------
function stage2() {
  const d = diagram('stage2-predictor', 1900, 990);
  title(d, 'Stage 2: the latency model', 'Start from PostgreSQL\'s own cost estimate, then let gradient-boosted trees learn where it goes wrong.');

  const plan = box(d, 40, 170, 260, 150, ['Plan (JSON)', 'from EXPLAIN,', 'no execution'], { fill: 'data' });
  const feat = box(d, 360, 150, 380, 190, ['108 features', 'whole plan: cost, rows,', 'depth, joins, workers', 'per operator kind (27):', 'count, cost, rows'], { fill: 'code' });
  arrow(d, [plan.r, feat.l]);

  frame(d, 800, 130, 1070, 400, 'The model: log(ms) = cost line + correction', { tx: 20 });
  const line = box(d, 830, 190, 360, 140, ['1. Cost line', 'log(ms) = a + b·log(1+cost)', 'fitted on training rows'], { fill: 'code', sub: 18 });
  const trees = box(d, 830, 360, 360, 140, ['2. LightGBM', '500 trees learn the', 'error of the line'], { fill: 'ml' });
  const sum = box(d, 1280, 260, 280, 160, ['Prediction', 'line + correction', '→ ms'], { fill: 'ml' });
  box(d, 1600, 230, 250, 220, ['Why this', 'the cost already', 'ranks queries well', '(rank corr. 0.90+);', 'trees fix the', 'size of the error'], { fill: 'grey', title: 22, sub: 18 });
  arrow(d, [feat.r, [800, 245], [830, 245]]);
  arrow(d, [[740, 300], [785, 300], [785, 430], [830, 430]]);
  arrow(d, [line.r, [1280, 310]]);
  arrow(d, [trees.r, [1280, 380]]);

  frame(d, 30, 570, 870, 230, 'Shown with every prediction', { tx: 20 });
  box(d, 60, 620, 380, 160, ['90% range', 'prediction ÷ k to × k,', 'k from out-of-fold', 'errors (2.40)'], { fill: 'code' });
  box(d, 490, 620, 380, 160, ['Risk notes', 'LIMIT that stops early:', 'wider measured range;', 'unseen operator: flag'], { fill: 'warn' });
  diamond(d, 1330, 690, 400, 220, ['Promotion gate', 'beats the cost line on', 'median AND p90,', '95% interval < 1?'], { title: 22, sub: 18 });
  box(d, 1600, 570, 260, 130, ['Champion', 'model + SHA-256;', 'the API loads it'], { fill: 'person', sub: 18 });
  box(d, 1600, 730, 260, 110, ['Keep the old', 'and save the report'], { fill: 'grey', sub: 18 });
  arrow(d, [[1420, 420], [1420, 550], [1330, 550], [1330, 580]], { label: 'after training', at: 1, ly: 0, lsize: 16 });
  arrow(d, [[1530, 675], [1600, 635]], { label: 'yes', ly: -16, lsize: 17 });
  arrow(d, [[1530, 705], [1600, 785]], { label: 'no', ly: 16, lsize: 17 });
  text(d, 40, 850, 'Headline result (trained on generated templates, tested on hand-written ones): median error 1.23× vs 1.42× for the cost line;', { size: 21, color: '#333' });
  text(d, 40, 886, '90th percentile 2.05× vs 4.22×. Shuffled labels make the model collapse to 15.8×, so it learns real signal, not template names.', { size: 21, color: '#333' });
  text(d, 40, 940, 'q-error = max(predicted/actual, actual/predicted): 1.23× means the typical prediction is within 23% of the measured time.', { size: 19, color: '#555' });
}

// ---------------------------------------------------------------------------------------------------------------------
function stage3() {
  const d = diagram('stage3-request', 1900, 1080);
  title(d, 'Stage 3: one request, layer by layer', 'Every SQL string is hostile until proven otherwise. Each layer stops something the others might miss.');

  const user = box(d, 40, 170, 220, 120, ['Browser', 'or curl'], { fill: 'person' });
  const caddy = box(d, 320, 150, 310, 160, ['Caddy', 'automatic HTTPS,', 'body ≤ 64 KB,', 'API port not exposed'], { fill: 'code' });
  const api = box(d, 690, 150, 310, 160, ['FastAPI', 'rate limit per IP:', '30/min predict,', '6/min advise'], { fill: 'code' });
  const g = diamond(d, 1260, 230, 400, 230, ['SQL guard', 'one statement? SELECT', 'only? known tables', 'and safe functions?'], { title: 22, sub: 18 });
  const ref = box(d, 1530, 120, 330, 130, ['422 refused', 'with the reason, e.g.', '"only SELECT allowed"'], { fill: 'warn' });
  arrow(d, [user.r, caddy.l]);
  arrow(d, [caddy.r, api.l]);
  arrow(d, [api.r, g.l]);
  arrow(d, [[1460, 230], [1500, 230], [1500, 185], [1530, 185]], { label: 'no', at: 0, ly: -14 });

  frame(d, 30, 380, 1840, 270, 'Predict: inside PostgreSQL, as the read-only API role', { tx: 300 });
  const ex = box(d, 60, 450, 380, 170, ['EXPLAIN (VERBOSE,', 'FORMAT JSON)', 'never ANALYZE: the', 'query is not executed'], { fill: 'data', title: 22 });
  const role = box(d, 500, 450, 380, 170, ['Role querycast_api', 'SELECT on bench tables', 'only; statement and', 'lock timeouts'], { fill: 'code' });
  const ro = box(d, 940, 450, 380, 170, ['READ ONLY transaction', 'always rolled back,', 'even after success'], { fill: 'code', title: 22 });
  const m = box(d, 1380, 450, 460, 170, ['Model', 'features → LightGBM →', 'ms, 90% range, risks,', 'cost-line comparison'], { fill: 'ml' });
  arrow(d, [[1260, 345], [1260, 362], [250, 362], [250, 450]], { label: 'yes', at: 1, ly: 0 });
  arrow(d, [ex.r, role.l]);
  arrow(d, [role.r, ro.l]);
  arrow(d, [ro.r, m.l]);

  frame(d, 30, 680, 1840, 230, 'Advise: a second role, the only one allowed to use HypoPG', { tx: 40 });
  box(d, 60, 740, 420, 140, ['Role querycast_advisor', 'HypoPG functions revoked', 'from PUBLIC, granted here'], { fill: 'code', sub: 18 });
  box(d, 540, 740, 420, 140, ['Hypothetical indexes', 'exist only in this session;', 'nothing is built'], { fill: 'data' });
  box(d, 1020, 740, 380, 140, ['Budget', '15 s per request,', 'at most 30 candidates'], { fill: 'code' });
  box(d, 1460, 740, 380, 140, ['LLM explanation', 'gets facts only: no SQL', 'text, comments, literals'], { fill: 'llm', sub: 18 });

  text(d, 40, 950, 'Tests: 107 hostile statements for the guard (stacked statements, COPY TO PROGRAM, EXPLAIN ANALYZE smuggling, pg_sleep, settings', { size: 20, color: '#333' });
  text(d, 40, 984, 'changes, HypoPG abuse, ...), role-privilege tests on a real database, and prompt injection hidden in SQL comments and literals.', { size: 20, color: '#333' });
  text(d, 40, 1034, 'Measured on the server: median 5.8 ms per prediction behind HTTPS; a 90 s load test of 2,379 requests had 0 failures.', { size: 20, bold: true });
}

// ---------------------------------------------------------------------------------------------------------------------
function stage4() {
  const d = diagram('stage4-advisor', 1900, 1180);
  title(d, 'Stage 4: the index advisor', 'Predict with what-if indexes online. Prove it offline: build the indexes in a sandbox and measure.');

  const wl = box(d, 40, 160, 270, 150, ['Workload', 'queries +', 'calls per hour'], { fill: 'person' });
  const cur = box(d, 370, 160, 290, 150, ['Current plans', 'guard + EXPLAIN', 'for every query'], { fill: 'data' });
  const cand = box(d, 720, 140, 360, 190, ['Candidates', 'columns in Filter, Index', 'Cond, join and sort keys;', 'up to 3 columns, minus', 'what already exists'], { fill: 'code', sub: 18 });
  const hypo = box(d, 1140, 160, 330, 150, ['What-if', 'HypoPG creates each', 'candidate on paper'], { fill: 'data' });
  const sc = box(d, 1530, 160, 330, 150, ['Model', 'new plan → new ms', 'for every query'], { fill: 'ml' });
  arrow(d, [wl.r, cur.l]);
  arrow(d, [cur.r, cand.l]);
  arrow(d, [cand.r, hypo.l]);
  arrow(d, [hypo.r, sc.l]);

  frame(d, 30, 380, 1840, 300, 'Greedy selection', { tx: 40 });
  const pick = box(d, 60, 450, 420, 190, ['Add the best one', 'gain = Σ calls/h × ms saved', '− inserts/h × µs per row', 're-planned together', 'with those chosen'], { fill: 'code', sub: 18 });
  const q = diamond(d, 820, 545, 420, 220, ['Still worth it?', 'gain ≥ 1% of read time', 'and under the limit?'], { title: 22, sub: 18 });
  const set = box(d, 1160, 470, 330, 150, ['Recommended set', 'DDL, size in MB,', 'break-even inserts/h'], { fill: 'person' });
  const llm = box(d, 1550, 450, 300, 190, ['Explainer', 'an LLM writes; code', 'checks each number,', 'name and operator', 'or uses a template'], { fill: 'llm', sub: 18 });
  arrow(d, [[1695, 310], [1695, 350], [270, 350], [270, 450]]);
  arrow(d, [pick.r, q.l]);
  arrow(d, [q.r, set.l], { label: 'no' });
  arrow(d, [q.b, [820, 668], [270, 668], [270, 640]], { label: 'yes: next', at: 1, ly: 0 });
  arrow(d, [set.r, llm.l]);

  frame(d, 30, 720, 1840, 300, 'Offline proof (sandbox database only)', { tx: 300 });
  const build = box(d, 60, 790, 360, 180, ['Build for real', 'CREATE INDEX qca_...', 'on the sandbox copy'], { fill: 'code' });
  const ab = box(d, 480, 790, 400, 180, ['A/B rounds', 'with / without, interleaved;', 'bootstrap 95% intervals', 'per query'], { fill: 'code' });
  const loo = box(d, 940, 790, 400, 180, ['Each index alone', 'leave one out: does it', 'still pay for its', 'write cost? (precision)'], { fill: 'code' });
  const base = box(d, 1400, 790, 440, 180, ['Baselines', 'expert: the hand-made', '"tuned" set (10)', 'naive: every filtered column (18)'], { fill: 'data' });
  arrow(d, [[1325, 620], [1325, 700], [240, 700], [240, 790]], { dashed: true, label: 'offline evaluation', at: 1, ly: 0 });
  arrow(d, [build.r, ab.l]);
  arrow(d, [ab.r, loo.l]);
  arrow(d, [loo.r, base.l]);
  text(d, 40, 1060, 'Result on 123 hand-written queries no setting was tuned on: 69.0% (2M calls) and 75.7% (8M calls) less read time with 5 indexes,', { size: 21, color: '#333' });
  text(d, 40, 1096, 'vs 60.3% / 67.4% for the expert\'s 10. Precision 1.0. LLM text passed the fact check 96.9% of the time; the rest used the template.', { size: 21, color: '#333' });
  text(d, 40, 1140, 'Not solved: some queries got slower (planner picks a worse plan with the new index). Reported, with a stricter "guard" option.', { size: 20, color: '#9a3412' });
}

// ---------------------------------------------------------------------------------------------------------------------
function stage5() {
  const d = diagram('stage5-collector', 1900, 1080);
  title(d, 'Stage 5: advice from what the database really ran', 'No one types the workload in: pg_stat_statements already counts every statement. Nothing collected is ever executed.');

  const app = box(d, 40, 160, 280, 150, ['Application', 'traffic (here: the', 'simulator, sandbox)'], { fill: 'person' });
  const pss = box(d, 390, 140, 400, 190, ['pg_stat_statements', 'WHERE id = $1 AND t >= $2', 'calls, total time,', 'per normalised text'], { fill: 'data', sub: 18 });
  const rd = box(d, 860, 160, 330, 150, ['Read', 'reader role with', 'pg_read_all_stats'], { fill: 'code' });
  const top = box(d, 1260, 160, 290, 150, ['Rank', 'merge by text, top', '20 by total time'], { fill: 'code' });
  const rate = box(d, 1610, 160, 250, 150, ['Rates', 'calls ÷ hours since', 'stats_reset'], { fill: 'code' });
  arrow(d, [app.r, pss.l]);
  arrow(d, [pss.r, rd.l]);
  arrow(d, [rd.r, top.l]);
  arrow(d, [top.r, rate.l]);

  frame(d, 30, 370, 1840, 280, 'Values are gone ($1, $2), so plan the way prepared statements are planned', { tx: 300 });
  const gd = box(d, 60, 440, 400, 180, ['SQL guard', 'same rules, plus $1...$100', 'placeholders (this path', 'only)'], { fill: 'code' });
  const gen = box(d, 520, 440, 440, 180, ['EXPLAIN (GENERIC_PLAN)', 'PostgreSQL 16+: a plan', 'without values; as the', 'advisor role'], { fill: 'data', title: 22 });
  const vf = box(d, 1020, 440, 400, 180, ['Re-parse what is sent', 'exactly one EXPLAIN of', 'one SELECT, expected', 'options only'], { fill: 'code', title: 22 });
  const adv = box(d, 1480, 440, 360, 180, ['Same advisor', 'candidates → HypoPG', '→ model → greedy'], { fill: 'ml' });
  arrow(d, [[1735, 310], [1735, 345], [260, 345], [260, 440]]);
  arrow(d, [gd.r, gen.l]);
  arrow(d, [gen.r, vf.l]);
  arrow(d, [vf.r, adv.l]);

  frame(d, 30, 690, 1840, 230, 'How it was tested: the same hour, two ways', { tx: 40 });
  box(d, 60, 750, 400, 140, ['Simulate one hour', '60 unseen templates,', '7,752 executions'], { fill: 'code' });
  box(d, 520, 750, 400, 140, ['Collector arm', 'sees only', 'pg_stat_statements'], { fill: 'ml' });
  box(d, 980, 750, 400, 140, ['Full-information arm', 'real SQL, true rates,', 'real plans'], { fill: 'ml', title: 22 });
  box(d, 1440, 750, 400, 140, ['Measure both sets', 'build in the sandbox,', 'A/B on the real queries'], { fill: 'code' });
  text(d, 40, 960, 'Result (3 runs): every template\'s call count recovered exactly. The collector kept 85% of the full advisor\'s measured saving (25.6% vs 30.1% less read time)', { size: 20, color: '#333' });
  text(d, 40, 994, 'with 3 indexes and a third of the disk. Caveat: it predicted an 87% cut. A generic plan assumes each $n range matches very few rows.', { size: 20, color: '#333' });
  text(d, 40, 1044, 'CLI only, no public API: pg_stat_statements holds every user\'s SQL text.', { size: 20, color: '#9a3412' });
}

// ---------------------------------------------------------------------------------------------------------------------
function deploy() {
  const d = diagram('deploy', 1900, 1130);
  title(d, 'Shipping it: CI/CD, AWS and monitoring', 'A push to main is tested, scanned and deployed with no stored cloud keys. One small server, watched by alerts.');

  const dev = box(d, 40, 160, 230, 130, ['Developer', 'git push main'], { fill: 'person' });
  frame(d, 320, 130, 1000, 200, 'GitHub Actions', { tx: 20 });
  const j1 = box(d, 350, 180, 300, 130, ['Lint + unit tests', 'ruff, pytest'], { fill: 'code' });
  const j2 = box(d, 680, 180, 300, 130, ['Integration +', 'security tests', 'on real Postgres'], { fill: 'code' });
  const j3 = box(d, 1010, 180, 290, 130, ['Scans', 'gitleaks, pip-audit,', 'Trivy (image)'], { fill: 'code' });
  const dep = box(d, 1400, 160, 460, 150, ['Deploy job', 'OIDC → short-lived AWS role;', 'skipped if the server is off'], { fill: 'code' });
  arrow(d, [dev.r, [350, 225]]);
  arrow(d, [[1300, 245], [1400, 245]], { label: 'all pass' });

  frame(d, 30, 380, 1840, 470, 'AWS EC2 t3.small, Sydney · Docker Compose · managed over SSM (no SSH port)', { tx: 300 });
  const ssm = box(d, 60, 450, 360, 160, ['server-deploy.sh', 'pull the commit, build,', 'wait until ready;', 'roll back if not'], { fill: 'code' });
  arrow(d, [[1630, 310], [1630, 355], [240, 355], [240, 450]], { label: 'SSM send-command', at: 1, ly: 0 });
  const caddy = box(d, 500, 450, 300, 160, ['Caddy', 'HTTPS for', '...sslip.io'], { fill: 'code' });
  const api = box(d, 880, 450, 300, 160, ['API', 'FastAPI + model', '+ web page'], { fill: 'person' });
  const db = box(d, 1260, 450, 300, 160, ['PostgreSQL 18', '+ HypoPG; admin', '+ 4 limited roles'], { fill: 'data' });
  box(d, 1620, 450, 220, 160, ['Groq key', 'from SSM', 'Parameter Store'], { fill: 'llm', sub: 18 });
  arrow(d, [caddy.r, api.l]);
  arrow(d, [api.r, db.l]);

  const graf = box(d, 60, 660, 360, 160, ['Grafana', 'public read-only', 'dashboard /grafana/'], { fill: 'person' });
  const prom = box(d, 500, 660, 380, 160, ['Prometheus', 'scrapes API, server,', 'Postgres, HTTPS check'], { fill: 'data' });
  const am = box(d, 980, 660, 420, 160, ['Alertmanager', '9 alert rules → AWS', 'SNS → e-mail'], { fill: 'warn' });
  arrow(d, [[1030, 610], [1030, 635], [690, 635], [690, 660]], { label: 'metrics', at: 1, ly: 0, lsize: 16 });
  arrow(d, [prom.l, graf.r]);
  arrow(d, [prom.r, am.l], { label: 'alerts', lsize: 16 });
  box(d, 1480, 660, 360, 160, ['Cost', '~$28/month running,', '~$9 stopped; $100', 'credit lasts months'], { fill: 'grey', sub: 18 });

  text(d, 40, 900, 'Rules (unit-tested with promtool in CI): SiteDown, ApiDown, PostgresDown, HighErrorRate, SlowPredictions, LlmFallbackHigh,', { size: 20, color: '#333' });
  text(d, 40, 934, 'HostMemoryLow, DiskLow, CertificateExpiresSoon. A test alert reached the inbox with 0 failures.', { size: 20, color: '#333' });
  text(d, 40, 990, 'Secrets: the Groq key lives in .env locally and in SSM Parameter Store on the server. Never in git (gitleaks checks every push).', { size: 20, color: '#333' });
  text(d, 40, 1024, 'Every AWS step, command and cost is written down in docs/aws-setup-log.md.', { size: 20, color: '#333' });
  legend(d, 40, 1070, LEGEND, { cols: 5, cw: 370 });
}

stage1(); stage2(); stage3(); stage4(); stage5(); deploy();
