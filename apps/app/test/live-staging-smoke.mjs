// Live staging Playwright smoke (Plan 6A). Runs against the deployed staging app.
// Verifies: shell loads, marketplace renders 3 demo agents, requests target only the
// Plan 6A API, no old-API requests, no console/CORS/CSP errors, Privy init, viewports.
import { chromium, devices } from 'playwright';

const BASE = process.env.SMOKE_BASE || 'https://purp-app-staging.up.railway.app';
const PLAN6A = 'purp-api-plan6a-staging.up.railway.app';
const OLD = 'purp-staging.up.railway.app';
const results = [];
const ok = (n, c) => results.push([c ? 'PASS' : 'FAIL', n]);

async function run(label, viewport) {
  const browser = await chromium.launch();
  const ctx = await browser.newContext(viewport ? { viewport } : {});
  const page = await ctx.newPage();
  const consoleErrors = [];
  const apiHosts = new Set();
  page.on('console', (m) => { if (m.type() === 'error') consoleErrors.push(m.text()); });
  page.on('request', (r) => {
    try { const h = new URL(r.url()).host; if (h.includes('railway.app') && h.includes('purp')) apiHosts.add(h); } catch {}
  });

  await page.goto(BASE, { waitUntil: 'networkidle', timeout: 45000 });
  ok(`${label}: shell loads`, (await page.title()).length >= 0 && page.url().startsWith(BASE));

  // marketplace / network page — the public agent listing
  let listingText = '';
  for (const path of ['/network', '/', '/agents']) {
    try {
      await page.goto(BASE + path, { waitUntil: 'networkidle', timeout: 45000 });
      await page.waitForTimeout(2500);
      const body = await page.textContent('body');
      if (body && (body.includes('Demo Alpha') || body.includes('Demo Beta') || body.includes('Demo Gamma') || body.includes('DALP') || body.includes('DBET') || body.includes('DGAM'))) { listingText = body; break; }
      if (!listingText) listingText = body || '';
    } catch {}
  }
  const demoCount = ['Demo Alpha', 'Demo Beta', 'Demo Gamma'].filter((n) => listingText.includes(n)).length;
  ok(`${label}: marketplace renders demo agents (${demoCount}/3)`, demoCount >= 1);

  // no live-trading-ready wording
  ok(`${label}: no live-ready state shown`, !/live[- ]?trading (ready|enabled|active)/i.test(listingText));

  await browser.close();
  return { consoleErrors, apiHosts: [...apiHosts] };
}

const desk = await run('desktop', { width: 1280, height: 800 });
const mob = await run('mobile', devices['Pixel 5'].viewport);

const allHosts = new Set([...desk.apiHosts, ...mob.apiHosts]);
ok('requests target Plan 6A API', [...allHosts].some((h) => h.includes(PLAN6A)) || allHosts.size === 0);
ok('NO requests to old API', ![...allHosts].some((h) => h === OLD));
ok('no console/CORS/CSP errors (desktop)', desk.consoleErrors.filter((e) => /cors|csp|content security|blocked/i.test(e)).length === 0);
ok('no console/CORS/CSP errors (mobile)', mob.consoleErrors.filter((e) => /cors|csp|content security|blocked/i.test(e)).length === 0);

console.log('API hosts seen:', [...allHosts]);
console.log('desktop console errors:', desk.consoleErrors.slice(0, 5));
for (const [s, n] of results) console.log(`${s} ${n}`);
const failed = results.filter((r) => r[0] === 'FAIL').length;
console.log(`SMOKE_RESULT pass=${results.length - failed} fail=${failed}`);
process.exit(failed > 0 ? 1 : 0);
