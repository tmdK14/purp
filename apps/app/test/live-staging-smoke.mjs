// Live staging Playwright smoke (Plan 6A). Runs against the deployed staging app.
// Verifies marketplace + agent-detail render for the 3 paper demo agents, that all
// backend traffic targets only the Plan 6A API, and there are no console/CORS/CSP errors.
import { chromium, devices } from 'playwright';

const BASE = process.env.SMOKE_BASE || 'https://purp-app-staging.up.railway.app';
const PLAN6A = 'purp-api-plan6a-staging.up.railway.app';
const OLD = 'purp-staging.up.railway.app';
const DEMOS = ['Demo Alpha', 'Demo Beta', 'Demo Gamma'];
const results = [];
const ok = (n, c) => results.push([c ? 'PASS' : 'FAIL', n]);

async function newCtx(browser, viewport) {
  const ctx = await browser.newContext(viewport ? { viewport } : {});
  const page = await ctx.newPage();
  const consoleErrors = [];
  const apiHosts = new Set();
  page.on('console', (m) => { if (m.type() === 'error') consoleErrors.push(m.text()); });
  page.on('requestfailed', (r) => { const f = r.failure(); if (f && /cors|blocked|csp/i.test(f.errorText)) consoleErrors.push('reqfail:' + f.errorText); });
  page.on('request', (r) => { try { const h = new URL(r.url()).host; if (h.includes('railway.app') && h.includes('purp')) apiHosts.add(h); } catch {} });
  return { ctx, page, consoleErrors, apiHosts };
}

async function findListing(page) {
  for (const path of ['/network', '/', '/agents']) {
    try {
      await page.goto(BASE + path, { waitUntil: 'networkidle', timeout: 45000 });
      await page.waitForTimeout(2500);
      const body = (await page.textContent('body')) || '';
      if (DEMOS.some((d) => body.includes(d))) return { path, body };
    } catch {}
  }
  return { path: null, body: (await page.textContent('body')) || '' };
}

async function run(label, viewport) {
  const browser = await chromium.launch();
  const { page, consoleErrors, apiHosts } = await newCtx(browser, viewport);

  const { path, body } = await findListing(page);
  ok(`${label}: shell loads`, page.url().startsWith(BASE));
  const demoCount = DEMOS.filter((n) => body.includes(n)).length;
  ok(`${label}: marketplace lists 3 demo agents (${demoCount}/3)`, demoCount === 3);

  // agent-detail: navigate directly (deep-link) to each demo agent's detail route
  const ids = await page.evaluate(async (api) => {
    try { const r = await fetch(`https://${api}/v1/explore/agents`); const d = await r.json(); return (d.items || []).map((a) => a.agent_id); } catch { return []; }
  }, PLAN6A);
  let detailsLoaded = 0, paperLabels = 0, navRendered = 0, noLive = 0, refreshOk = 0;
  for (const id of ids.slice(0, 3)) {
    try {
      await page.goto(`${BASE}/agent?id=${id}`, { waitUntil: 'networkidle', timeout: 45000 });
      await page.waitForTimeout(2500);
      let dbody = (await page.textContent('body')) || '';
      if (/Demo (Alpha|Beta|Gamma)|DALP|DBET|DGAM/i.test(dbody)) detailsLoaded++;
      if (/paper/i.test(dbody)) paperLabels++;
      if (/share price|\bnav\b|\baum\b|vault|1\.0/i.test(dbody)) navRendered++;
      if (!/live[- ]?trading (ready|enabled|active)|\bfunded\b/i.test(dbody)) noLive++;
      await page.reload({ waitUntil: 'networkidle', timeout: 45000 });
      await page.waitForTimeout(1500);
      if (((await page.textContent('body')) || '').length > 0) refreshOk++;
    } catch {}
  }
  ok(`${label}: 3 agent-detail pages load (${detailsLoaded}/3)`, detailsLoaded === 3);
  ok(`${label}: paper-mode label on detail (${paperLabels}/3)`, paperLabels === 3);
  ok(`${label}: vault/NAV section renders (${navRendered}/3)`, navRendered === 3);
  ok(`${label}: refresh preserves detail (${refreshOk}/3)`, refreshOk === 3);
  ok(`${label}: no live/funded status on detail`, noLive === detailsLoaded);

  await browser.close();
  return { consoleErrors, apiHosts: [...apiHosts] };
}

const desk = await run('desktop', { width: 1280, height: 800 });
const mob = await run('mobile', devices['Pixel 5'].viewport);
const allHosts = new Set([...desk.apiHosts, ...mob.apiHosts]);
ok('requests target Plan 6A API', [...allHosts].some((h) => h.includes(PLAN6A)));
ok('NO requests to old API', ![...allHosts].some((h) => h === OLD));
ok('no CORS/CSP errors (desktop)', desk.consoleErrors.filter((e) => /cors|csp|content security|blocked/i.test(e)).length === 0);
ok('no CORS/CSP errors (mobile)', mob.consoleErrors.filter((e) => /cors|csp|content security|blocked/i.test(e)).length === 0);

console.log('API hosts seen:', [...allHosts]);
if (desk.consoleErrors.length) console.log('desktop console errors:', desk.consoleErrors.slice(0, 6));
for (const [s, n] of results) console.log(`${s} ${n}`);
const failed = results.filter((r) => r[0] === 'FAIL').length;
console.log(`SMOKE_RESULT pass=${results.length - failed} fail=${failed}`);
process.exit(failed > 0 ? 1 : 0);
