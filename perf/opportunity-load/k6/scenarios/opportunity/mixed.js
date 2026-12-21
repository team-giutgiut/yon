import exec from 'k6/execution';
import { arrivalOptions, users, search, detail, recommendation } from './common.js';

// One call per iteration, with a 100-request synthetic schedule per phase.
const traffic = [
  [16, i => search('keyword', i % 2 === 0 ? users.S1.token : null)],
  [8, () => search('filter')],
  [6, () => search('deadline')],
  [6, () => search('training')],
  [4, () => search('eligibility', users.S1.token)],
  [10, i => detail('policy', false, true, i)],
  [10, i => detail('policy', true, true, i)],
  [10, i => detail('training', false, true, i)],
  [10, i => detail('training', true, true, i)],
  [6, () => recommendation('S1')],
  [6, () => recommendation('S2')],
  [4, () => recommendation('S3')],
  [2, () => recommendation('S4')],
  [2, () => recommendation('S5')],
];
const total = traffic.reduce((sum, [weight]) => sum + weight, 0);
const credits = traffic.map(() => 0);
const schedule = Array.from({ length: total }, () => {
  let selected = 0;
  for (let i = 0; i < traffic.length; i++) {
    credits[i] += traffic[i][0];
    if (credits[i] > credits[selected]) selected = i;
  }
  credits[selected] -= total;
  return traffic[selected][1];
});
export const options = arrivalOptions();
export function setup() {
  console.log('Synthetic mix: search 40%, detail 40%, recommendation 20%; one HTTP request per iteration.');
}
export function run() {
  const index = exec.scenario.iterationInTest;
  schedule[index % schedule.length](index);
}
