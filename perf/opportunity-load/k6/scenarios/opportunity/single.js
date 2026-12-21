import { cases, users, search, detail, recommendation } from './common.js';

const name = (__ENV.OPP_CASE || '').replace(/^opp-single-/, '');
const actions = {
  search: () => search('keyword'),
  'detail-anon-policy': () => detail('policy', false, false),
  'detail-member-policy': () => detail('policy', true, false),
  'detail-anon-training': () => detail('training', false, false),
  'detail-member-training': () => detail('training', true, false),
  recommendation: () => recommendation('S1'),
};
if (!actions[name]) throw new Error(`Unknown single-user case: ${name}`);
export const options = {
  summaryTrendStats: ['avg', 'min', 'med', 'p(90)', 'p(95)', 'p(99)', 'max'],
  scenarios: { main: { executor: 'per-vu-iterations', vus: 1,
    iterations: Number(__ENV.OPP_SINGLE_ITERATIONS || 20), maxDuration: '10m', exec: 'run' } },
};
export function setup() {
  for (let i = 0; i < Number(__ENV.OPP_SINGLE_WARMUPS || 2); i++) actions[name]();
  return { name, expectedSearch: cases.searchCounts.keyword, user: users.S1.userId };
}
export function run() { actions[name](); }
