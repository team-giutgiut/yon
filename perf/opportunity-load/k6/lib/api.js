import http from 'k6/http';
import { check } from 'k6';
import { BASE_URL } from './config.js';

function params(ep, slo, path, token) {
  const cookies = token ? { access_token: { value: token, replace: true } } : {};
  return { headers: { Accept: 'application/json' }, cookies, jar: new http.CookieJar(),
    tags: { ep, slo, name: path } };
}

function checkedGet(path, ep, slo, token) {
  const res = http.get(`${BASE_URL}${path}`, params(ep, slo, path, token));
  check(res, { [`${ep} http_200`]: () => res.status === 200 });
  return res;
}

export function searchQuery(query, token, ep) {
  return checkedGet(`/api/opportunities?${query}`, ep, 'read', token);
}

export function detail(id, token, ep) {
  return checkedGet(`/api/opportunities/${id}`, ep, 'read', token);
}

export function recommendations(token, ep) {
  const res = checkedGet('/api/users/me/recommendations', ep, 'heavy', token);
  try { return res.json(); } catch (_) { return null; }
}
