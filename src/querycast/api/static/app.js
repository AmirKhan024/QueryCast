// QueryCast UI. Plain JavaScript, no framework. Every piece of text from the server or the
// user goes through textContent, so nothing can ever be interpreted as HTML.
"use strict";

const $ = (id) => document.getElementById(id);

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}

function fmtMs(ms) {
  if (ms < 1) return `${ms.toFixed(2)} ms`;
  if (ms < 100) return `${ms.toFixed(1)} ms`;
  if (ms < 1000) return `${Math.round(ms)} ms`;
  if (ms < 60000) return `${(ms / 1000).toFixed(1)} s`;
  return `${(ms / 60000).toFixed(1)} min`;
}

async function getJson(url, options) {
  const response = await fetch(url, options);
  let body = null;
  try {
    body = await response.json();
  } catch {
    body = null;
  }
  if (!response.ok) {
    const message = body && body.error ? body.error.message : `HTTP ${response.status}`;
    const err = new Error(message);
    err.code = body && body.error ? body.error.code : "http_error";
    throw err;
  }
  return body;
}

function showError(message) {
  $("result").hidden = false;
  $("answer").hidden = true;
  $("error").hidden = false;
  $("error").textContent = message;
}

// Position on a log scale from 0.01 ms to 100 s, as a percentage of the bar width.
function logPos(ms) {
  const lo = Math.log10(0.01), hi = Math.log10(100000);
  const v = Math.log10(Math.max(ms, 0.01));
  return Math.min(100, Math.max(0, ((v - lo) / (hi - lo)) * 100));
}

function renderPlan(node, depth) {
  const line = el("div", "plan-node");
  line.style.paddingLeft = `${depth * 1.1}rem`;
  let label = node.node;
  if (node.join_type) label = `${node.join_type} ${label}`;
  if (node.strategy && node.strategy !== "Plain") label += ` (${node.strategy})`;
  line.appendChild(el("span", "plan-op", label));
  if (node.relation) line.appendChild(el("span", "plan-rel", ` on ${node.relation}`));
  if (node.index) line.appendChild(el("span", "plan-rel", ` using ${node.index}`));
  const est = `  rows≈${Number(node.est_rows).toLocaleString()}  cost=${Number(node.total_cost).toFixed(1)}`;
  line.appendChild(el("span", "plan-est", est));
  const frag = document.createDocumentFragment();
  frag.appendChild(line);
  for (const child of node.children || []) frag.appendChild(renderPlan(child, depth + 1));
  return frag;
}

function render(r) {
  $("result").hidden = false;
  $("error").hidden = true;
  $("answer").hidden = false;

  $("predicted").textContent = fmtMs(r.predicted_ms);
  const verdict = $("verdict");
  verdict.textContent = r.verdict;
  verdict.className = `badge ${r.verdict}`;

  const coverage = Math.round(r.range_coverage * 100);
  $("range").textContent =
    `${coverage}% range: ${fmtMs(r.low_ms)} – ${fmtMs(r.high_ms)} (data size ${r.scale})`;
  $("reference").textContent = r.reference_server
    ? `Time to run on the reference server where the model was measured: ${r.reference_server}.`
    : "";
  const fill = $("bar-fill");
  fill.style.left = `${logPos(r.low_ms)}%`;
  fill.style.width = `${Math.max(1, logPos(r.high_ms) - logPos(r.low_ms))}%`;

  $("baseline").textContent =
    `For comparison, PostgreSQL's own cost estimate (${r.optimizer_cost.toLocaleString()} units) ` +
    `converted to time: ${fmtMs(r.baseline_ms)}.`;

  const risks = $("risks");
  risks.replaceChildren();
  if (!r.plans_match_reference) {
    risks.appendChild(el("li", "warn",
      "This database's planner settings differ from the reference server's, so its plans may " +
      "differ from the ones the model was measured on; treat the numbers as indicative."));
  }
  for (const risk of r.risks) risks.appendChild(el("li", "warn", risk.message));

  const plan = $("plan");
  plan.replaceChildren(renderPlan(r.plan, 0));
}

async function predict() {
  const button = $("go");
  const sql = $("sql").value;
  if (!sql.trim()) {
    showError("Type a SELECT query first.");
    return;
  }
  button.disabled = true;
  button.textContent = "Predicting…";
  try {
    const r = await getJson("/api/predict", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ sql, scale: $("scale").value }),
    });
    render(r);
  } catch (err) {
    showError(err.code && err.code !== "http_error" ? `Refused (${err.code}): ${err.message}` : err.message);
  } finally {
    button.disabled = false;
    button.textContent = "Predict latency";
  }
}

// Queries end with ";" at the end of a line (the server checks each one on its own).
function splitQueries(text) {
  return text.split(/;[ \t]*(?:\r?\n|$)/).map((q) => q.trim()).filter((q) => q);
}

function showAdviceError(message) {
  $("advice").hidden = false;
  $("advice-answer").hidden = true;
  $("advice-error").hidden = false;
  $("advice-error").textContent = message;
}

function renderAdvice(r) {
  $("advice").hidden = false;
  $("advice-error").hidden = true;
  $("advice-answer").hidden = false;
  const w = r.workload;
  $("advice-summary").textContent = r.recommended.length
    ? `${r.recommended.length} index(es) from ${r.candidates_considered} candidates. ` +
      `Read time per hour ${fmtMs(w.read_ms_per_hour_before)} → ${fmtMs(w.read_ms_per_hour_after)}` +
      (w.write_ms_per_hour ? `, plus ${fmtMs(w.write_ms_per_hour)} of extra write work.` : ".")
    : `No index is worth it for this workload (${r.candidates_considered} candidates tried).`;
  const box = $("advice-indexes");
  box.replaceChildren();
  for (const ix of r.recommended) {
    const card = el("div", "index-card");
    card.appendChild(el("strong", null, ix.index));
    const bits = [`used by ${ix.queries.join(", ") || "no query"}`];
    if (ix.size_mb) bits.push(`${ix.size_mb} MB`);
    if (ix.break_even_inserts_per_hour) {
      bits.push(`worth it below ${Number(ix.break_even_inserts_per_hour).toLocaleString()} inserts/hour`);
    }
    card.appendChild(el("div", "muted", bits.join(" · ")));
    card.appendChild(el("pre", null, ix.statement + ";"));
    box.appendChild(card);
  }
  const ex = r.explanation;
  $("advice-explanation").textContent = ex ? ex.text : "";
  $("advice-source").textContent = !ex ? "" : ex.source === "llm"
    ? `Written by ${ex.model}, then checked: every number, name and plan operator matches the facts above.`
    : "Template explanation (the language model was unavailable or its answer failed the fact check).";
  const body = $("advice-queries");
  body.replaceChildren();
  for (const q of r.queries) {
    const row = el("tr");
    row.appendChild(el("td", null, q.id));
    row.appendChild(el("td", null, q.predicted_ms_before == null ? "–" : fmtMs(q.predicted_ms_before)));
    row.appendChild(el("td", null, q.predicted_ms_after == null ? "–" : fmtMs(q.predicted_ms_after)));
    const before = q.operators_before.join(" > "), after = q.operators_after.join(" > ");
    row.appendChild(el("td", "muted", before === after ? "unchanged" : `${before}  →  ${after}`));
    body.appendChild(row);
  }
  $("advice-note").textContent = r.note;
}

async function advise() {
  const button = $("advise");
  const queries = splitQueries($("sql").value);
  if (!queries.length) {
    showAdviceError("Type one or more SELECT queries first.");
    return;
  }
  button.disabled = true;
  button.textContent = "Trying indexes…";
  try {
    const r = await getJson("/api/advise", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ queries: queries.map((sql) => ({ sql })), scale: $("scale").value }),
    });
    renderAdvice(r);
  } catch (err) {
    showAdviceError(err.code && err.code !== "http_error" ? `Refused (${err.code}): ${err.message}` : err.message);
  } finally {
    button.disabled = false;
    button.textContent = "Recommend indexes";
  }
}

async function init() {
  $("go").addEventListener("click", predict);
  $("advise").addEventListener("click", advise);
  $("sql").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) predict();
  });

  try {
    const examples = await getJson("/api/examples");
    const select = $("example");
    examples.forEach((ex, i) => select.appendChild(new Option(ex.title, String(i))));
    select.addEventListener("change", () => {
      const ex = examples[Number(select.value)];
      if (ex) $("sql").value = ex.sql;
    });
    if (examples.length) {
      $("sql").value = examples[0].sql;
    }
  } catch {
    /* examples are optional */
  }

  try {
    const info = await getJson("/api/info");
    const scale = $("scale");
    const labels = { xs: "xs (100k calls)", s: "s (2M calls)", m: "m (8M calls)", l: "l (20M calls)" };
    for (const s of info.scales) scale.appendChild(new Option(labels[s] || s, s));
    if (info.scales.length) scale.value = info.scales[info.scales.length - 1];
    const parts = [`Model ${info.model_id || "not loaded"}`];
    if (info.trained_at) parts.push(`trained ${info.trained_at.slice(0, 10)} on ${Number(info.train_rows).toLocaleString()} measured queries`);
    if (info.headline_q_error) {
      parts.push(`median error ${info.headline_q_error.p50}× on unseen query templates`);
    }
    if (info.advisor) {
      $("advise").hidden = false;
      $("advise-hint").hidden = false;
    }
    parts.push(`v${info.version}`);
    $("about").textContent = parts.join(" · ");
  } catch {
    $("about").textContent = "Service information unavailable.";
  }
}

init();
