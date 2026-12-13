import { sleep } from 'k6';
import { arrivalOptions, choose, activeUsers, cases, search, detail, recommendation } from './common.js';

const searchWeight = Number(__ENV.OPP_MIX_SEARCH || 50);
const detailWeight = Number(__ENV.OPP_MIX_DETAIL || 30);
const recommendationWeight = Number(__ENV.OPP_MIX_RECOMMENDATION || 20);
const memberPercent = Number(__ENV.OPP_MIX_MEMBER_PERCENT || 50);
const total = searchWeight + detailWeight + recommendationWeight;
if (!(total > 0 && memberPercent >= 0 && memberPercent <= 100)) throw new Error('Invalid mix weights');
export const options = arrivalOptions();
export function setup() {
  console.log(`Assumed request mix search=${searchWeight / total}, detail=${detailWeight / total}, `
    + `recommendation=${recommendationWeight / total}; member share of non-recommendation requests=${memberPercent}%`);
}
export function run() {
  const n = Math.random() * total;
  const member = Math.random() * 100 < memberPercent;
  if (n < searchWeight) {
    search('keyword', member ? choose(activeUsers).token : null);
  } else if (n < searchWeight + detailWeight) {
    detail(Math.random() < 0.5 ? 'policy' : 'training', member, true, __ITER + __VU);
  } else {
    recommendation(choose(activeUsers).scenario);
  }
  const delay = Number(__ENV.OPP_THINK_SECONDS || 0);
  if (delay > 0) sleep(delay);
}
