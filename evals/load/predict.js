// k6 load test for POST /api/predict (plus /health). Runs as a Docker image, see evals/README.md.
//   BASE_URL   where the API is (default http://api:8000 on the compose network)
//   SCALE      data scale to predict for (default l)
//   OUT        where to write the JSON summary (default /out/load-summary.json)
import http from "k6/http";
import { check } from "k6";

const BASE = __ENV.BASE_URL || "http://api:8000";
const SCALE = __ENV.SCALE || "l";
const OUT = __ENV.OUT || "/out/load-summary.json";

export const options = {
  scenarios: {
    predict: {
      executor: "ramping-vus",
      stages: [
        { duration: "20s", target: 10 },
        { duration: "60s", target: 20 },
        { duration: "10s", target: 0 },
      ],
    },
  },
  thresholds: {
    http_req_failed: ["rate<0.01"],
    "http_req_duration{endpoint:predict}": ["p(95)<250"],
  },
  summaryTrendStats: ["min", "med", "avg", "p(90)", "p(95)", "p(99)", "max"],
};

export function setup() {
  const r = http.get(`${BASE}/api/examples`);
  // single-query examples only: "Workload:" ones hold several queries (for index advice)
  return r.json()
    .filter((e) => !e.title.startsWith("Refused") && !e.title.startsWith("Workload"))
    .map((e) => e.sql);
}

export default function (sqls) {
  const sql = sqls[Math.floor(Math.random() * sqls.length)];
  const r = http.post(`${BASE}/api/predict`, JSON.stringify({ sql, scale: SCALE }), {
    headers: { "Content-Type": "application/json" },
    tags: { endpoint: "predict" },
  });
  check(r, { "predict 200": (res) => res.status === 200 });
  if (Math.random() < 0.1) {
    http.get(`${BASE}/health`, { tags: { endpoint: "health" } });
  }
}

export function handleSummary(data) {
  const out = {};
  out[OUT] = JSON.stringify(data, null, 2);
  out.stdout = `\nchecks: ${JSON.stringify(data.metrics.checks.values)}\n` +
    `predict: ${JSON.stringify(data.metrics["http_req_duration{endpoint:predict}"].values)}\n` +
    `requests: ${JSON.stringify(data.metrics.http_reqs.values)}\n`;
  return out;
}
