import { check } from 'k6';
import { SharedArray } from 'k6/data';
import { DATA_DIR } from '../../lib/config.js';
import { pick } from '../../lib/data.js';
import * as api from '../../lib/api.js';

export const cases = JSON.parse(open(`${DATA_DIR}/opportunity-cases.json`));
const people = new SharedArray('opportunity users', () => {
  const lines = open(`${DATA_DIR}/opportunity-users.csv`).trim().split(/\r?\n/);
  return lines.slice(1).map((line) => {
    const [scenario, userId, token] = line.split(',');
    return { scenario, userId, token };
  });
});
export const users = Object.fromEntries(people.map((p) => [p.scenario, p]));
export const activeUsers = [users.S1, users.S2, users.S3, users.S5];

export function choose(array) {
  return pick(array);
}

export function search(name, token) {
  const query = cases.queries[name];
  if (!query) throw new Error(`Unknown search case: ${name}`);
  const ep = `search_${name}`;
  const res = api.searchQuery(query, token, ep);
  let body;
  try { body = res.json(); } catch (_) { body = null; }
  check(res, {
    [`${ep} valid`]: () => res.status === 200 && body && Array.isArray(body.content)
      && Number.isInteger(body.totalElements) && body.totalElements === cases.searchCounts[name]
      && body.content.every((item) => Number.isInteger(item.opportunityId)
        && (name !== 'deadline' && name !== 'filter' || item.type === 'YOUTH_POLICY')
        && (name !== 'training' || item.type === 'VOCATIONAL_TRAINING')),
  });
  return body;
}

export function detail(type, member, varied, index = 0, idOverride = null) {
  const kind = type === 'policy' ? 'YOUTH_POLICY' : 'VOCATIONAL_TRAINING';
  const ids = cases.ids[kind];
  const id = idOverride || ids[varied ? index % ids.length : 0];
  const token = member ? choose(activeUsers).token : null;
  const ep = `detail_${type}_${member ? 'member' : 'anon'}_${varied ? 'varied' : 'fixed'}`;
  const res = api.detail(id, token, ep);
  let body;
  try { body = res.json(); } catch (_) { body = null; }
  check(res, { [`${ep} valid`]: () => res.status === 200 && body
    && body.opportunityId === Number(id) && body.type === kind
    && typeof body.saved === 'boolean' && Array.isArray(body.regions) });
  return body;
}

export function recommendation(name) {
  const user = users[name];
  if (!user) throw new Error(`Unknown recommendation user: ${name}`);
  const ep = `recommendation_${name.toLowerCase()}`;
  const body = api.recommendations(user.token, ep);
  check(body, { [`${ep} valid`]: () => Array.isArray(body)
    && body.length <= 5 && body.length === cases.recommendationCounts[name]
    && new Set((body || []).map((item) => item.opportunityId)).size === (body || []).length
    && (body || []).every((item) => Number.isInteger(item.opportunityId)
      && ['YOUTH_POLICY', 'VOCATIONAL_TRAINING'].includes(item.type)
      && ['ELIGIBLE', 'POSSIBLY_ELIGIBLE'].includes(item.eligibilityStatus)) });
  return body;
}

export function arrivalOptions() {
  const rate = Number(__ENV.OPP_RATE || 1);
  const vus = Number(__ENV.OPP_PREALLOCATED_VUS || Math.max(2, Math.ceil(rate * 2)));
  const max = Number(__ENV.OPP_MAX_VUS || Math.max(vus, vus * 2));
  if (!(rate >= 0.01 && vus > 0 && max >= vus)) throw new Error('Invalid opportunity load settings');
  const unitsPer100s = Math.round(rate * 100);
  const scenario = __ENV.OPP_CASE || '';
  const latency = {};
  if (!scenario.startsWith('opp-recommendation-')) {
    latency['http_req_duration{scenario:main,slo:read}'] = [`p(95)<${Number(__ENV.SLO_READ_P95_MS || 500)}`];
  }
  if (scenario.startsWith('opp-recommendation-') || scenario.startsWith('opp-mixed')) {
    latency['http_req_duration{scenario:main,slo:heavy}'] = [`p(95)<${Number(__ENV.SLO_HEAVY_P95_MS || 1000)}`];
  }
  return {
    summaryTrendStats: ['avg', 'min', 'med', 'p(90)', 'p(95)', 'p(99)', 'max'],
    scenarios: {
      warmup: { executor: 'constant-arrival-rate', rate: Math.max(1, Math.ceil(unitsPer100s / 2)),
        timeUnit: '100s', duration: __ENV.OPP_WARMUP_DUR || '1m',
        preAllocatedVUs: vus, maxVUs: max, exec: 'run' },
      main: { executor: 'constant-arrival-rate', rate: unitsPer100s, timeUnit: '100s',
        startTime: __ENV.OPP_WARMUP_DUR || '1m', duration: __ENV.MAIN_DUR || '3m',
        preAllocatedVUs: vus, maxVUs: max, exec: 'run' },
    },
    thresholds: { ...latency,
      'http_req_failed{scenario:main}': ['rate<0.01'],
      http_req_failed: [{ threshold: 'rate<0.2', abortOnFail: true, delayAbortEval: '30s' }],
      'checks{scenario:main}': ['rate>0.99'],
    },
  };
}
