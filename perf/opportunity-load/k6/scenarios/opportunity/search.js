import { arrivalOptions, search, users } from './common.js';

const name = (__ENV.OPP_CASE || '').replace(/^opp-search-/, '').replace(/--r[0-9p]+$/, '');
if (!['keyword', 'filter', 'deadline', 'training', 'eligibility'].includes(name)) {
  throw new Error(`Unknown search case: ${name}`);
}
export const options = arrivalOptions();
export function run() { search(name, name === 'eligibility' ? users.S1.token : null); }
