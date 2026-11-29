// k6 smoke / load template for a Crucibix service — the CI `perf` job runs every tests/perf/*.js
// against the booted service. Thresholds enforce the doc-04 NFR: p95 read < 300ms / write < 600ms.
//
// To adopt in a service (a few lines):
//   1. Copy to  tests/perf/<service>_smoke.js
//   2. Fill READ_PATHS / WRITE_PATHS with real endpoints (GETs are reads; POST/PUT/PATCH are writes).
//   3. Provide a bearer token via env:  BEARER=<token>  (the CI gate passes dast-bearer-token style).
//      Local:  k6 run -e BASE_URL=http://localhost:8109 -e BEARER=$TOKEN tests/perf/orders_smoke.js
// MODE=full (nightly) ramps longer/higher; MODE=pr (default) is a quick smoke.

import http from 'k6/http';
import { check } from 'k6';
import { Trend } from 'k6/metrics';

const BASE_URL = __ENV.BASE_URL || 'http://localhost:8000';
const BEARER = __ENV.BEARER || '';
const MODE = __ENV.MODE || 'pr';

// ── EDIT: the service's endpoints ────────────────────────────────────────────────────────────────
const READ_PATHS = [
  '/healthz',
  // '/v1/orders',
];
const WRITE_PATHS = [
  // { path: '/v1/customers', body: { name: 'perf' } },
];
// ─────────────────────────────────────────────────────────────────────────────────────────────────

const readLatency = new Trend('read_latency', true);
const writeLatency = new Trend('write_latency', true);

export const options = {
  scenarios: {
    smoke: {
      executor: 'constant-vus',
      vus: MODE === 'full' ? 20 : 3,
      duration: MODE === 'full' ? '2m' : '20s',
    },
  },
  thresholds: {
    // The NFR budgets, enforced as k6 thresholds (the `perf` gate fails the build under strict-perf).
    read_latency: ['p(95)<300'],
    write_latency: ['p(95)<600'],
    http_req_failed: ['rate<0.01'],
  },
};

function headers() {
  const h = { 'Content-Type': 'application/json' };
  if (BEARER) h['Authorization'] = `Bearer ${BEARER}`;
  return h;
}

export default function () {
  for (const path of READ_PATHS) {
    const res = http.get(`${BASE_URL}${path}`, { headers: headers() });
    readLatency.add(res.timings.duration);
    check(res, { 'read status < 500': (r) => r.status < 500 });
  }
  for (const w of WRITE_PATHS) {
    const res = http.post(`${BASE_URL}${w.path}`, JSON.stringify(w.body || {}), { headers: headers() });
    writeLatency.add(res.timings.duration);
    check(res, { 'write status < 500': (r) => r.status < 500 });
  }
}
