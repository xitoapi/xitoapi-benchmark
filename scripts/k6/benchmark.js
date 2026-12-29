import http from 'k6/http';
import { check } from 'k6';
import exec from 'k6/execution';

const base = __ENV.BASE_URL;
if (!base || !/^https?:\/\/[^/?#@]+$/.test(base)) {
  throw new Error('Set BASE_URL to an HTTP(S) origin without a path or trailing slash');
}

const profile = __ENV.PROFILE || 'max';
if (profile !== 'max' && profile !== 'steady' && profile !== 'ramp') {
  throw new Error('Set PROFILE to max, steady, or ramp');
}

const requireGzip = (__ENV.REQUIRE_GZIP || 'false').toLowerCase() === 'true';
const timeout = '5s';

function buildScenarios() {
  if (profile === 'max') {
    const totalVus = Math.max(10, parseInt(__ENV.VUS || '60', 10));
    const duration = __ENV.DURATION || '15s';
    const split = (share, fn, operation) => ({
      executor: 'constant-vus',
      exec: fn,
      vus: Math.max(1, Math.round((totalVus * share) / 100)),
      duration,
      gracefulStop: timeout,
      tags: { phase: 'load', operation },
    });
    return {
      feed_latest: split(50, 'latest', 'feed_latest'),
      feed_next: split(20, 'older', 'feed_next'),
      feed_previous: split(10, 'previous', 'feed_previous'),
      chirp_detail: split(20, 'detail', 'chirp_detail'),
    };
  }

  const startRps = profile === 'ramp' ? 1 : parseFloat(__ENV.RATE || '50');
  const endRps = profile === 'ramp' ? parseFloat(__ENV.END_RPS || '2000') : startRps;
  const duration = __ENV.DURATION || (profile === 'ramp' ? '20m' : '30s');

  const arrival = (operation, share, fn) => ({
    executor: 'ramping-arrival-rate',
    exec: fn,
    timeUnit: '100s',
    startRate: startRps * share,
    stages: [{ duration, target: endRps * share }],
    preAllocatedVUs: Math.max(1, Math.round((200 * share) / 100)),
    maxVUs: Math.max(10, Math.round((1500 * share) / 100)),
    gracefulStop: timeout,
    tags: { phase: 'load', operation },
  });

  return {
    feed_latest: arrival('feed_latest', 50, 'latest'),
    feed_next: arrival('feed_next', 20, 'older'),
    feed_previous: arrival('feed_previous', 10, 'previous'),
    chirp_detail: arrival('chirp_detail', 20, 'detail'),
  };
}

export const options = {
  scenarios: buildScenarios(),
  maxRedirects: 0,
  systemTags: [
    'proto',
    'status',
    'method',
    'name',
    'group',
    'scenario',
    'check',
    'expected_response',
    'error',
    'error_code',
    'tls_version',
  ],
  setupTimeout: '30s',
};

function header(headers, name) {
  const key = Object.keys(headers || {}).find((k) => k.toLowerCase() === name.toLowerCase());
  const value = key ? headers[key] : '';
  return Array.isArray(value) ? value.join(', ') : String(value);
}

function get(url, name, phase = 'load') {
  const headers = { Accept: 'application/json' };
  if (requireGzip) {
    headers['Accept-Encoding'] = 'gzip';
  }
  const response = http.get(url, {
    headers,
    timeout,
    redirects: 0,
    tags: phase === 'setup' ? { name, phase, operation: name } : { name, phase },
  });
  if (requireGzip) {
    const responseGzip = header(response.headers, 'Content-Encoding').toLowerCase() === 'gzip';
    const varies = header(response.headers, 'Vary')
      .toLowerCase()
      .split(',')
      .map((value) => value.trim())
      .includes('accept-encoding');
    const bypassed = header(response.headers, 'CF-Cache-Status').toLowerCase() === 'bypass';
    const validEncoding = responseGzip && (varies || bypassed);
    check(response, { 'gzip response encoding': () => validEncoding }, { phase });
    if (phase === 'setup' && !validEncoding) {
      throw new Error('Preflight requires gzip and either Vary: Accept-Encoding or Cloudflare cache bypass');
    }
  }
  return response;
}

function parsed(response) {
  if (
    response.status !== 200 ||
    !(header(response.headers, 'Content-Type') || '').toLowerCase().startsWith('application/json')
  ) {
    return null;
  }
  try {
    return response.json();
  } catch (_) {
    return null;
  }
}

function validChirp(chirp) {
  return (
    chirp &&
    Number.isSafeInteger(chirp.id) &&
    chirp.id > 0 &&
    typeof chirp.text === 'string' &&
    chirp.author &&
    Number.isSafeInteger(chirp.author.id)
  );
}

function pageData(body) {
  if (!body) return null;
  if (Array.isArray(body.data) && Number.isSafeInteger(body.current_page)) {
    return {
      rows: body.data,
      page: body.current_page,
      next: body.next_page_url,
      previous: body.prev_page_url,
    };
  }
  return null;
}

function validPage(body, expectedPage = null) {
  const page = pageData(body);
  return (
    page &&
    page.rows.length === 50 &&
    page.rows.every(validChirp) &&
    (expectedPage === null || page.page === null || page.page === expectedPage)
  );
}

function pageUrl(value, page) {
  const paths = [`/api/v1/chirps?page=${page}`];
  if (page === 1) paths.push('/api/v1/chirps');
  for (const path of paths) {
    if (value === path || value === base + path) return base + path;
  }
  throw new Error(`Expected a same-origin, server-issued numbered page link, got: ${value}`);
}

export function setup() {
  const first = parsed(get(`${base}/api/v1/chirps`, 'setup_feed', 'setup'));
  if (!validPage(first, 1)) {
    throw new Error('Need a populated feed with at least 100 stable chirps');
  }
  const next = pageUrl(pageData(first).next, 2);
  const second = parsed(get(next, 'setup_feed_next', 'setup'));
  if (!validPage(second, 2)) {
    throw new Error('Need a full second page');
  }
  return {
    next,
    previous: pageUrl(pageData(second).previous, 1),
    ids: pageData(first)
      .rows.concat(pageData(second).rows)
      .map((chirp) => chirp.id),
  };
}

function checkPage(response) {
  const body = parsed(response);
  check(response, { 'valid full feed page': () => !!validPage(body) }, { phase: 'load' });
}

export function latest() {
  checkPage(get(`${base}/api/v1/chirps`, 'GET /api/v1/chirps'));
}

export function older(fixture) {
  checkPage(get(fixture.next, 'GET /api/v1/chirps?page=next'));
}

export function previous(fixture) {
  checkPage(get(fixture.previous, 'GET /api/v1/chirps?page=prev'));
}

export function detail(fixture) {
  const iteration = exec.scenario.iterationInTest;
  const group = Math.floor(iteration / 5);
  const poolSize = iteration % 5 < 4 ? 20 : fixture.ids.length;
  const id = fixture.ids[group % poolSize];
  const response = get(`${base}/api/v1/chirps/${id}`, 'GET /api/v1/chirps/{chirp}');
  const body = parsed(response);
  check(
    response,
    { 'correct chirp detail': () => !!(validChirp(body) && body.id === id) },
    { phase: 'load' }
  );
}
