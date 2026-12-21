import { arrivalOptions, detail } from './common.js';

const match = /^opp-detail-(policy|training)-(anon|member)-(fixed|varied)(?:--r[0-9p]+)?$/.exec(__ENV.OPP_CASE || '');
if (!match) throw new Error(`Unknown detail case: ${__ENV.OPP_CASE}`);
export const options = arrivalOptions();
export function run() {
  detail(match[1], match[2] === 'member', match[3] === 'varied', __ITER + __VU);
}
