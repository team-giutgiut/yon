import { arrivalOptions, recommendation } from './common.js';

const match = /^opp-recommendation-(s[1-5])(?:--r[0-9p]+)?$/.exec(__ENV.OPP_CASE || '');
if (!match) throw new Error(`Unknown recommendation case: ${__ENV.OPP_CASE}`);
export const options = arrivalOptions();
export function run() { recommendation(match[1].toUpperCase()); }
