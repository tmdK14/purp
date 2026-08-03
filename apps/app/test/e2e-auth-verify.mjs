// Section-9 end-to-end auth verification against STAGING (Plan 6A).
// Captures an ordered, redacted post-OTP timeline and waits for the Privy
// embedded-wallet -> Purp session auto-exchange (Path A). Secrets are never
// logged: OTP, tokens, id_tokens, signatures, auth headers, cookies.
import { chromium } from 'playwright';
import fs from 'fs';

const APP = 'https://purp-app-staging.up.railway.app';
const API = 'https://purp-api-plan6a-staging.up.railway.app';
const EMAIL = process.env.OTP_EMAIL || 'vrilpeptides@proton.me';
const OTP_FILE = 'C:/purp-workspace/_otp.txt';
const LOG = 'C:/purp-workspace/_login.log';
const log = (m) => { const s = `[${new Date().toISOString().slice(11, 19)}] ${m}`; console.log(s); try { fs.appendFileSync(LOG, s + '\n'); } catch {} };

const timeline = [];
const mark = (label, path, status) => { const line = `${label.padEnd(26)} ${status}  ${String(path).slice(0, 56)}`; timeline.push(line); log('NET ' + line); };
let sawNonce = false, sawVerify = false, verifyStatus = null;
let sawExchange = false, exchangeStatus = null;

const browser = await chromium.launch({ headless: true });
const ctx = await browser.newContext();
const page = await ctx.newPage();

page.on('response', (r) => {
  const u = r.url(), s = r.status();
  try {
    const host = new URL(u).host, p = new URL(u).pathname;
    if (u.includes('privy.io')) {
      if (p.includes('passwordless/init')) mark('privy:pwdless/init', p, s);
      else if (p.includes('passwordless/authenticate')) mark('privy:pwdless/auth', p, s);
      else if (p.includes('/rpc') || p.includes('wallet_')) mark('privy:wallet-rpc', p, s);
      else if (p.includes('embedded') && p.includes('wallet')) mark('privy:embedded-wallet', p, s);
      else if (p.endsWith('/authenticate') || p.includes('/sessions')) mark('privy:session', p, s);
    } else if (host.includes('purp-api-plan6a')) {
      if (p.includes('/auth/nonce')) { sawNonce = true; mark('api:/auth/nonce', p, s); }
      else if (p.includes('/auth/privy/exchange')) { sawExchange = true; exchangeStatus = s; mark('api:/auth/privy/exchange', p, s); }
      else if (p.includes('/auth/verify')) { sawVerify = true; verifyStatus = s; mark('api:/auth/verify', p, s); }
      else if (p.includes('/auth/logout')) mark('api:/auth/logout', p, s);
    }
  } catch {}
});

async function state(tag) {
  const st = await page.evaluate(() => {
    const ls = window.localStorage, keys = Object.keys(ls);
    const has = (re) => keys.some((k) => re.test(k));
    let addr = null;
    for (const k of keys) { const m = (ls.getItem(k) || '').match(/0x[0-9a-fA-F]{40}/); if (m) { addr = m[0].slice(0, 6) + '…' + m[0].slice(-4); break; } }
    return { privyToken: has(/privy.*token/i), privyId: has(/id_token/i), privyKeys: keys.filter((k) => /privy/i.test(k)).length, purpSession: has(/purp_session/i), addr };
  });
  log(`STATE(${tag}) privyToken=${st.privyToken} privyId=${st.privyId} privyKeys=${st.privyKeys} purpSession=${st.purpSession} embeddedAddr=${st.addr || 'none'}`);
  return st;
}
async function clickApprove() {
  for (const sel of ['button:has-text("Approve")', 'button:has-text("Confirm")', 'button:has-text("Sign")', 'button:has-text("Continue")']) {
    const b = page.locator(sel).first();
    if (await b.count()) { try { await b.click({ timeout: 1500 }); log('clicked approve/sign: ' + sel); return true; } catch {} }
  }
  return false;
}

try {
  log('=== goto staging app ===');
  await page.goto(APP, { waitUntil: 'networkidle', timeout: 45000 });
  await state('pre-login');
  let opened = false;
  for (const sel of ['button:has-text("Sign in")', 'button:has-text("Log in")', 'button:has-text("Connect")', 'header button:last-child', 'text=/create agent/i']) {
    const el = page.locator(sel).first();
    if (await el.count()) { try { await el.click({ timeout: 4000 }); await page.waitForTimeout(2500); if (await page.locator('input[type="email"],[placeholder*="email" i]').count()) { opened = true; break; } } catch {} }
  }
  log('login modal opened=' + opened);
  const email = page.locator('input[type="email"],input[name="email"],[placeholder*="email" i]').first();
  await email.waitFor({ timeout: 15000 }); await email.fill(EMAIL);
  for (const sel of ['button:has-text("Submit")', 'button:has-text("Continue")', 'button:has-text("Send")', 'button[type="submit"]']) { const b = page.locator(sel).first(); if (await b.count()) { try { await b.click({ timeout: 4000 }); break; } catch {} } }
  await email.press('Enter').catch(() => {});
  await page.waitForTimeout(3500);
  log('OTP_REQUESTED  <<< forward the code now >>>');

  let code = null;
  for (let i = 0; i < 145; i++) { if (fs.existsSync(OTP_FILE)) { code = (fs.readFileSync(OTP_FILE, 'utf8').match(/\d/g) || []).join('').slice(0, 6); if (code.length >= 4) break; } await page.waitForTimeout(5000); }
  if (!code) { log('NO_OTP_RECEIVED'); await browser.close(); process.exit(2); }
  log('OTP received (redacted, len ' + code.length + ')');
  const otp = page.locator('input[inputmode="numeric"],input[autocomplete="one-time-code"],input[maxlength="1"]');
  const n = await otp.count();
  if (n >= code.length) { for (let i = 0; i < code.length; i++) await otp.nth(i).fill(code[i]); }
  else { await page.locator('input').last().click().catch(() => {}); await page.keyboard.type(code, { delay: 80 }); }
  log('OTP entered'); fs.rmSync(OTP_FILE, { force: true });
  await page.waitForTimeout(4000);
  await state('post-privy-login');

  // Wait for the embedded-wallet-ready -> Purp auto-exchange (Path A), up to ~70s.
  log('waiting for Purp auto-exchange (/auth/nonce -> /auth/verify)…');
  const routes = ['/', '/network', '/', '/portfolio'];
  for (let i = 0; i < 35; i++) {
    if (sawExchange || sawVerify) break;
    await clickApprove();
    if (!sawNonce && i > 0 && i % 6 === 0) { const r = routes[(i / 6) % routes.length]; try { await page.goto(APP + r, { waitUntil: 'networkidle', timeout: 20000 }); log('remounted route ' + r); } catch {} }
    await page.waitForTimeout(2000);
  }
  await state('post-exchange');

  // Verify Purp session + protected route using the stored token (value never logged).
  const probe = await page.evaluate(async (api) => {
    const ls = window.localStorage; const key = Object.keys(ls).find((k) => /purp_session/i.test(k)); const token = key ? ls.getItem(key) : null;
    const call = async (path, auth) => { try { const h = { 'Content-Type': 'application/json' }; if (auth && token) h.Authorization = 'Bearer ' + token; const r = await fetch(api + path, { headers: h }); return r.status; } catch { return 'neterr'; } };
    const routes = ['/auth/me', '/auth/wallets', '/v1/portfolio'];
    const out = { hasToken: !!token };
    for (const p of routes) { out['A' + p] = await call(p, true); out['N' + p] = await call(p, false); }
    return out;
  }, API);
  log('PROBE hasPurpToken=' + probe.hasToken);
  for (const k of Object.keys(probe)) if (k[0] === 'A' || k[0] === 'N') log('  ' + (k[0] === 'A' ? 'authed ' : 'noauth ') + k.slice(1) + ' = ' + probe[k]);

  // ---- UI-driven logout (real "Sign out" menuitem) ----
  let out = false;
  const openers = ['button:has-text("0x")', '[aria-haspopup="menu"]', 'button[aria-label*="account" i]', 'button[aria-label*="menu" i]', 'header button', '[role="button"]:has-text("0x")', 'nav button'];
  for (let attempt = 0; attempt < 3 && !out; attempt++) {
    for (const os of openers) { const o = page.locator(os).nth(0); if (await o.count()) { try { await o.click({ timeout: 1200 }); await page.waitForTimeout(500); } catch {} } }
    for (const sel of ['role=menuitem[name="Sign out"]', '[role="menuitem"]:has-text("Sign out")', 'button:has-text("Sign out")', 'text=Sign out', 'button:has-text("Log out")', 'button:has-text("Disconnect")']) {
      const b = page.locator(sel).first();
      if (await b.count()) { try { await b.click({ timeout: 2500 }); out = true; log('clicked logout via: ' + sel); break; } catch {} }
    }
  }
  await page.waitForTimeout(2500);
  const afterLogout = await page.evaluate(async (api) => {
    const ls = window.localStorage, ss = window.sessionStorage;
    const hasPurp = Object.keys(ls).some((k) => /purp_session/i.test(k)) || Object.keys(ss).some((k) => /purp_session/i.test(k));
    let me = 'neterr'; try { me = (await fetch(api + '/auth/me')).status; } catch {}
    return { hasPurp, me, cookieHasSession: /purp_session/i.test(document.cookie) };
  }, API);
  try { await page.reload({ waitUntil: 'networkidle', timeout: 30000 }); } catch {}
  await page.waitForTimeout(1500);
  const afterRefresh = await page.evaluate(async (api) => {
    const hasPurp = Object.keys(window.localStorage).some((k) => /purp_session/i.test(k));
    let me = 'neterr', wallets = 'neterr';
    try { me = (await fetch(api + '/auth/me')).status; } catch {}
    try { wallets = (await fetch(api + '/auth/wallets')).status; } catch {}
    return { hasPurp, me, wallets };
  }, API);
  log(`LOGOUT clicked=${out} sessionClearedImmediate=${!afterLogout.hasPurp} meAfterLogout=${afterLogout.me} cookieHasSession=${afterLogout.cookieHasSession}`);
  log(`AFTER_REFRESH purpSessionInStorage=${afterRefresh.hasPurp} me=${afterRefresh.me} wallets=${afterRefresh.wallets}`);
  const logoutOk = out && !afterLogout.hasPurp && afterLogout.me === 401 && !afterRefresh.hasPurp && afterRefresh.me === 401 && afterRefresh.wallets === 401;
  log('LOGOUT_RESULT=' + (logoutOk ? 'PASS' : 'CHECK'));

  log('---- ORDERED TIMELINE ----'); for (const t of timeline) log('  ' + t);
  const success = probe.hasToken && exchangeStatus === 200;
  log('RESULT privy/exchange=' + exchangeStatus + ' verify=' + verifyStatus + ' purpSession=' + probe.hasToken + ' => ' + (success ? 'SESSION_ESTABLISHED' : 'NO_SESSION'));
  await browser.close();
  process.exit(success ? 0 : 1);
} catch (e) { log('EXCEPTION ' + String(e).slice(0, 200)); log('---- timeline ----'); for (const t of timeline) log('  ' + t); await browser.close(); process.exit(3); }
