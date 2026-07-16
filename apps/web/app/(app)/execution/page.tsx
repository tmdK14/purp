"use client";

import { FormEvent, useEffect, useState } from "react";
import { api } from "@/lib/api";
import type { ExecutionIntent, MarketRow, TradingAccount } from "@/lib/types";

declare global { interface Window { ethereum?: { request(args: { method: string; params?: unknown[] }): Promise<unknown> } } }

export default function ExecutionPage() {
  const [token, setToken] = useState("");
  const [address, setAddress] = useState("");
  const [accounts, setAccounts] = useState<TradingAccount[]>([]);
  const [intents, setIntents] = useState<ExecutionIntent[]>([]);
  const [markets, setMarkets] = useState<MarketRow[]>([]);
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    const saved = localStorage.getItem("purp_session") || "";
    const wallet = localStorage.getItem("purp_address") || "";
    setToken(saved); setAddress(wallet);
    api.markets({ venue: "hyperliquid", hide_dead: true }).then(setMarkets).catch(() => {});
  }, []);
  useEffect(() => { if (token) refresh(token); }, [token]);

  async function refresh(session = token) {
    try {
      const [nextAccounts, nextIntents] = await Promise.all([
        api.executionAccounts(session), api.executionIntents(session),
      ]);
      setAccounts(nextAccounts); setIntents(nextIntents); setMessage("");
    } catch (error) { setMessage(error instanceof Error ? error.message : "Session failed"); }
  }

  async function connect() {
    if (!window.ethereum) return setMessage("Install an EVM wallet to sign in.");
    setBusy(true);
    try {
      const addresses = (await window.ethereum.request({ method: "eth_requestAccounts" })) as string[];
      const wallet = addresses[0];
      const challenge = await api.authNonce(wallet);
      let signature: string;
      try {
        signature = (await window.ethereum.request({ method: "personal_sign", params: [challenge.message, wallet] })) as string;
      } catch {
        signature = (await window.ethereum.request({ method: "personal_sign", params: [wallet, challenge.message] })) as string;
      }
      const session = await api.authVerify(wallet, challenge.nonce, signature);
      localStorage.setItem("purp_session", session.token); localStorage.setItem("purp_address", session.address);
      setToken(session.token); setAddress(session.address); setMessage("Wallet ownership verified.");
    } catch (error) { setMessage(error instanceof Error ? error.message : "Wallet sign-in failed"); }
    finally { setBusy(false); }
  }

  function disconnect() {
    localStorage.removeItem("purp_session"); localStorage.removeItem("purp_address");
    setToken(""); setAddress(""); setAccounts([]); setIntents([]);
  }

  async function attach(event: FormEvent<HTMLFormElement>) {
    event.preventDefault(); setBusy(true);
    const form = new FormData(event.currentTarget);
    const venue = String(form.get("venue"));
    try {
      await api.createExecutionAccount(token, {
        name: String(form.get("name")), venue_slug: venue, owner_address: address,
        key_ref: String(form.get("key_ref")), max_notional_usd: Number(form.get("max_notional")),
        max_leverage: Number(form.get("max_leverage")), max_daily_loss_usd: Number(form.get("daily_loss")),
        venue_account_index: venue === "lighter" ? Number(form.get("account_index")) : null,
        venue_api_key_index: venue === "lighter" ? Number(form.get("api_key_index")) : null,
      });
      await refresh(); setMessage("Execution account attached. Live sending remains controlled by the server gate.");
    } catch (error) { setMessage(error instanceof Error ? error.message : "Attach failed"); }
    finally { setBusy(false); }
  }

  async function submitIntent(event: FormEvent<HTMLFormElement>) {
    event.preventDefault(); setBusy(true);
    const form = new FormData(event.currentTarget);
    try {
      await api.createExecutionIntent(token, Number(form.get("account")), {
        idempotency_key: crypto.randomUUID(), market_id: String(form.get("market")), reduce_only: false,
        policy: {
          side: String(form.get("side")), account_equity_usd: Number(form.get("equity")),
          signal_confidence: Number(form.get("confidence")), requested_leverage: Number(form.get("leverage")),
          max_leverage: Number(form.get("leverage")), max_position_pct: 0.1, risk_budget_pct: 0.01,
          stop_distance_pct: 0.05, holding_hours: 8, max_slippage_bps: 30,
          max_abs_annualized_funding: 1, min_execution_score: 40,
          require_fresh: true, reject_low_confidence: true,
        },
      });
      await refresh(); setMessage("Intent evaluated and recorded.");
    } catch (error) { setMessage(error instanceof Error ? error.message : "Intent failed"); }
    finally { setBusy(false); }
  }

  return <div className="mx-auto max-w-6xl px-4 py-8">
    <div className="flex flex-wrap items-start justify-between gap-4">
      <div><p className="text-xs font-semibold uppercase tracking-[.18em] text-accent">User-owned control plane</p>
        <h1 className="mt-2 text-3xl font-bold text-ink">Agent Execution</h1>
        <p className="mt-2 max-w-2xl text-sm leading-6 text-muted">Sign to prove wallet ownership. Purp stores only a server-side key reference—never a private key in the browser or database.</p></div>
      {token ? <button className="pill" onClick={disconnect}>{short(address)} · Disconnect</button> :
        <button className="pill" disabled={busy} onClick={connect}>{busy ? "Signing…" : "Connect wallet"}</button>}
    </div>
    {message && <div className="mt-5 rounded-xl border border-edge bg-panel p-3 text-sm text-muted">{message}</div>}
    {!token ? <Empty text="Connect an EVM wallet to manage execution accounts." /> : <>
      <section className="mt-8 grid gap-5 lg:grid-cols-2">
        <Panel title="Attach venue account"><form onSubmit={attach} className="grid gap-3">
          <Input name="name" label="Account label" value="Primary agent" />
          <label className="field">Venue<select name="venue" className="input"><option value="hyperliquid">Hyperliquid</option><option value="lighter">Lighter</option></select></label>
          <Input name="key_ref" label="Server key reference" value="PURP_EXECUTION_KEY_PRIMARY" />
          <div className="grid grid-cols-2 gap-3"><Input name="max_notional" label="Max notional USD" value="10000" type="number"/><Input name="daily_loss" label="Daily loss stop USD" value="500" type="number"/></div>
          <div className="grid grid-cols-3 gap-3"><Input name="max_leverage" label="Max leverage" value="3" type="number"/><Input name="account_index" label="Lighter account" value="0" type="number"/><Input name="api_key_index" label="Lighter key" value="3" type="number"/></div>
          <button disabled={busy} className="button">Attach account</button>
        </form></Panel>
        <Panel title="Submit guarded intent"><form onSubmit={submitIntent} className="grid gap-3">
          <label className="field">Account<select name="account" className="input">{accounts.map(a=><option key={a.id} value={a.id}>{a.name} · {a.venue_slug}</option>)}</select></label>
          <label className="field">Market<select name="market" className="input">{markets.slice(0,100).map(m=><option key={m.market_id} value={m.market_id}>{m.symbol} · {m.venue}</option>)}</select></label>
          <div className="grid grid-cols-2 gap-3"><label className="field">Side<select name="side" className="input"><option>long</option><option>short</option></select></label><Input name="equity" label="Account equity USD" value="10000" type="number"/></div>
          <div className="grid grid-cols-2 gap-3"><Input name="confidence" label="Signal confidence 0–1" value="0.65" type="number"/><Input name="leverage" label="Leverage" value="2" type="number"/></div>
          <button disabled={busy || !accounts.length} className="button">Evaluate & submit</button>
        </form></Panel>
      </section>
      <section className="mt-6"><Panel title="Accounts">{accounts.length ? accounts.map(a=><div key={a.id} className="flex flex-wrap items-center justify-between gap-3 border-t border-edge py-3 first:border-0">
        <div><div className="font-medium text-ink">{a.name} <span className="text-xs text-muted">· {a.venue_slug}</span></div><div className="text-xs text-muted">${a.max_notional_usd.toLocaleString()} cap · {a.live_execution_enabled ? "live gate enabled" : "execution disabled"}</div></div>
        <button className={`pill ${a.kill_switch ? "text-rose-400" : ""}`} onClick={async()=>{await api.setKillSwitch(token,a.id,!a.kill_switch);refresh();}}>{a.kill_switch ? "Resume" : "Kill switch"}</button>
      </div>) : <p className="text-sm text-muted">No account attached.</p>}</Panel></section>
      <section className="mt-6"><Panel title="Intent ledger">{intents.length ? intents.slice(0,20).map(i=><div key={i.id} className="grid gap-2 border-t border-edge py-3 first:border-0 sm:grid-cols-[1fr_auto_auto] sm:items-center">
        <div><div className="font-mono text-sm text-ink">{i.coin} · {i.side} · ${i.notional_usd.toFixed(2)}</div><div className="text-xs text-muted">{i.status}{i.error ? ` · ${i.error}` : ""}</div></div>
        <div className="text-xs text-muted">filled {i.filled_size} · fees ${i.fees_usd.toFixed(4)}</div>
        {i.venue_order_id && ["submitted","open","partially_filled"].includes(i.status) ? <button className="pill" onClick={async()=>{await api.syncExecutionIntent(token,i.id);refresh();}}>Sync</button>:<span/>}
      </div>) : <p className="text-sm text-muted">No intents yet.</p>}</Panel></section>
    </>}
    <style jsx>{`.pill{border:1px solid rgb(51 51 61);border-radius:9999px;padding:.45rem .8rem;font-size:.75rem;color:rgb(226 226 232)}.button{border-radius:.65rem;background:#ef5ca1;color:white;padding:.65rem;font-size:.875rem;font-weight:600}.button:disabled{opacity:.45}.field{display:grid;gap:.35rem;font-size:.7rem;text-transform:uppercase;letter-spacing:.08em;color:rgb(142 142 155)}.input{width:100%;border:1px solid rgb(51 51 61);border-radius:.6rem;background:rgb(21 21 27);padding:.6rem;color:rgb(226 226 232);font-size:.8rem;text-transform:none;letter-spacing:0}`}</style>
  </div>;
}

function Input({name,label,value,type="text"}:{name:string;label:string;value:string;type?:string}) { return <label className="field">{label}<input className="input" name={name} type={type} defaultValue={value} required step="any"/></label>; }
function Panel({title,children}:{title:string;children:React.ReactNode}) { return <div className="rounded-2xl border border-edge bg-panel p-5"><h2 className="mb-4 text-lg font-semibold text-ink">{title}</h2>{children}</div>; }
function Empty({text}:{text:string}) { return <div className="mt-8 rounded-2xl border border-dashed border-edge p-14 text-center text-sm text-muted">{text}</div>; }
function short(value:string){ return value ? `${value.slice(0,6)}…${value.slice(-4)}` : "Wallet"; }
