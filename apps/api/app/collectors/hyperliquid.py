"""Hyperliquid connector (public `info` API, POST-based).

Endpoints used (https://api.hyperliquid.xyz/info, POST JSON):
  {"type":"metaAndAssetCtxs"}        -> [meta, assetCtxs] for ALL perps in one call
  {"type":"l2Book","coin":<name>}    -> L2 order book (per coin)

`metaAndAssetCtxs` returns two parallel arrays: meta.universe[i] describes coin i
and assetCtxs[i] holds its live stats (markPx, oraclePx, funding, openInterest in
base units, dayNtlVlm = 24h notional volume, prevDayPx). Hyperliquid funds hourly.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone

from .base import BasePerpAdapter, NormalizedMarket, NormalizedSnapshot, compute_depth, safe_float


def normalize_wallet_fill(wrapped: dict) -> dict:
    """Normalize one REST or WebSocket Hyperliquid fill payload."""
    fill = wrapped.get("fill", wrapped)
    ts_ms = int(fill.get("time") or 0)
    side = "buy" if fill.get("side") == "B" else "sell"
    size = abs(safe_float(fill.get("sz"), 0.0) or 0.0)
    start = safe_float(fill.get("startPosition"), 0.0) or 0.0
    venue_fill_id = str(
        fill.get("tid")
        or fill.get("hash")
        or f"{ts_ms}:{fill.get('coin')}:{side}:{fill.get('px')}:{size}"
    )
    return {
        "venue_fill_id": venue_fill_id,
        "coin": str(fill.get("coin") or "").upper(),
        "side": side,
        "direction": str(fill.get("dir") or ""),
        "price": safe_float(fill.get("px"), 0.0) or 0.0,
        "size": size,
        "start_position": start,
        "end_position": start + (size if side == "buy" else -size),
        "closed_pnl_usd": safe_float(fill.get("closedPnl"), 0.0) or 0.0,
        "fee_usd": safe_float(fill.get("fee"), 0.0) or 0.0,
        "crossed": bool(fill.get("crossed")),
        "source_event_at": datetime.fromtimestamp(ts_ms / 1000, tz=timezone.utc),
        "raw": fill,
    }


class HyperliquidAdapter(BasePerpAdapter):
    venue_slug = "hyperliquid"
    venue_name = "Hyperliquid"
    venue_type = "DEX"
    base_url = "https://api.hyperliquid.xyz"

    async def _info(self, body: dict):
        resp = await self.client.post(self.base_url + "/info", json=body)
        resp.raise_for_status()
        return resp.json()

    async def fetch_candles(
        self, coin: str, interval: str, start_ms: int, end_ms: int
    ) -> list[dict]:
        """Public OHLC candles for one coin. Empty when the coin isn't listed here."""
        raw = await self._info({
            "type": "candleSnapshot",
            "req": {"coin": coin, "interval": interval, "startTime": start_ms, "endTime": end_ms},
        })
        out: list[dict] = []
        for c in raw or []:
            close = safe_float(c.get("c"))
            if close is None:
                continue
            out.append({
                "timestamp": datetime.fromtimestamp(int(c["t"]) / 1000, tz=timezone.utc),
                "open": safe_float(c.get("o")) or close,
                "high": safe_float(c.get("h")) or close,
                "low": safe_float(c.get("l")) or close,
                "close": close,
            })
        out.sort(key=lambda item: item["timestamp"])
        return out

    async def fetch_markets(self) -> list[NormalizedMarket]:
        meta = await self._info({"type": "meta"})
        markets: list[NormalizedMarket] = []
        for a in meta.get("universe", []):
            if a.get("isDelisted"):
                continue
            name = a.get("name", "")
            if not name:
                continue
            markets.append(
                NormalizedMarket(
                    venue_slug=self.venue_slug,
                    symbol=name,
                    base_asset=name,
                    quote_asset="USD",
                    contract_type="linear",
                    margin_asset="USDC",
                )
            )
        return markets

    async def fetch_wallet_state(self, address: str) -> dict:
        """Return normalized perp state plus visible same-account spot hedges."""
        raw, spot = await asyncio.gather(
            self._info({"type": "clearinghouseState", "user": address}),
            self._info({"type": "spotClearinghouseState", "user": address}),
        )
        summary = raw.get("marginSummary") or {}
        spot_by_coin = {
            str(balance.get("coin") or "").upper(): {
                "total": abs(safe_float(balance.get("total"), 0.0) or 0.0),
                "entry_notional": abs(safe_float(balance.get("entryNtl"), 0.0) or 0.0),
            }
            for balance in (spot.get("balances") or [])
            if str(balance.get("coin") or "").upper() not in {"", "USDC"}
        }
        positions = []
        for wrapped in raw.get("assetPositions") or []:
            pos = wrapped.get("position") or {}
            size = safe_float(pos.get("szi"), 0.0) or 0.0
            if size == 0:
                continue
            position_value = safe_float(pos.get("positionValue"))
            mark_price = abs(position_value / size) if position_value is not None and size else None
            coin = str(pos.get("coin") or "").upper()
            spot_hedge = spot_by_coin.get(coin) or {}
            hedge_notional = float(spot_hedge.get("entry_notional") or 0.0)
            perp_notional = abs(position_value or 0.0)
            # Perp shorts paired with same-coin spot are the clearest observable
            # hedge. Unknown external venues keep confidence below 1 even when no
            # same-account hedge is found.
            visibility = 0.85 if size > 0 else 0.75
            if size < 0 and perp_notional > 0 and hedge_notional > 0:
                hedge_ratio = min(1.0, hedge_notional / perp_notional)
                visibility = max(0.20, visibility * (1.0 - 0.80 * hedge_ratio))
            positions.append({
                "coin": coin,
                "signed_size": size,
                "notional_usd": perp_notional,
                "entry_price": safe_float(pos.get("entryPx")),
                "mark_price": mark_price,
                "leverage": safe_float((pos.get("leverage") or {}).get("value")),
                "liquidation_price": safe_float(pos.get("liquidationPx")),
                "unrealized_pnl_usd": safe_float(pos.get("unrealizedPnl")),
                "visibility_confidence": round(visibility, 6),
            })
        return {
            "address": address.lower(),
            "account_value_usd": safe_float(summary.get("accountValue"), 0.0) or 0.0,
            "total_notional_usd": safe_float(summary.get("totalNtlPos"), 0.0) or 0.0,
            "margin_used_usd": safe_float(summary.get("totalMarginUsed")),
            "withdrawable_usd": safe_float(raw.get("withdrawable")),
            "positions": positions,
        }

    async def fetch_all_mids(self) -> dict[str, float]:
        raw = await self._info({"type": "allMids"})
        return {
            str(coin).upper(): float(price)
            for coin, price in (raw or {}).items()
            if safe_float(price) is not None and float(price) > 0
        }

    async def fetch_wallet_fills(self, address: str, start_time_ms: int) -> list[dict]:
        """Fetch source fill events with documented time pagination."""
        cursor = max(0, int(start_time_ms))
        end = int(datetime.now(timezone.utc).timestamp() * 1000)
        out: list[dict] = []
        seen: set[str] = set()
        while cursor <= end:
            page = await self._info({
                "type": "userFillsByTime",
                "user": address.lower(),
                "startTime": cursor,
                "endTime": end,
                "aggregateByTime": False,
            })
            if not page:
                break
            max_time = cursor
            for wrapped in page:
                normalized = normalize_wallet_fill(wrapped)
                if normalized["venue_fill_id"] in seen:
                    continue
                seen.add(normalized["venue_fill_id"])
                out.append(normalized)
                max_time = max(max_time, int(normalized["source_event_at"].timestamp() * 1000))
            if len(page) < 2000 or max_time <= cursor:
                break
            cursor = max_time + 1
        out.sort(key=lambda row: row["source_event_at"])
        return out

    async def fetch_wallet_cashflows(self, address: str, start_time_ms: int) -> list[dict]:
        """Fetch new deposits/withdrawals/transfers with documented pagination."""
        address = address.lower()
        cursor = max(0, int(start_time_ms))
        end = int(datetime.now(timezone.utc).timestamp() * 1000)
        out: list[dict] = []
        while cursor <= end:
            page = await self._info({
                "type": "userNonFundingLedgerUpdates",
                "user": address,
                "startTime": cursor,
                "endTime": end,
            })
            if not page:
                break
            max_time = cursor
            for update in page:
                ts = int(update.get("time") or 0)
                delta = update.get("delta") or {}
                kind = delta.get("type", "unknown")
                amount = 0.0
                usdc = safe_float(delta.get("usdc"), 0.0) or 0.0
                fee = safe_float(delta.get("fee"), 0.0) or 0.0
                if kind == "deposit":
                    amount = usdc
                elif kind == "withdraw":
                    amount = -(usdc + fee)
                elif kind in {"internalTransfer", "subAccountTransfer"}:
                    source = str(delta.get("user") or "").lower()
                    destination = str(delta.get("destination") or "").lower()
                    if destination == address:
                        amount = usdc
                    elif source == address:
                        amount = -(usdc + fee)
                if amount:
                    event_id = str(update.get("hash") or f"{ts}:{kind}:{amount}:{len(out)}")
                    out.append({
                        "event_id": event_id,
                        "timestamp": datetime.fromtimestamp(ts / 1000, tz=timezone.utc),
                        "flow_type": kind,
                        "amount_usd": amount,
                        "metadata": delta,
                    })
                max_time = max(max_time, ts)
            if len(page) < 500 or max_time <= cursor:
                break
            cursor = max_time + 1
        return out

    async def fetch_order_lifecycle(self, address: str, oid: str, start_time_ms: int) -> dict:
        """Return authoritative order status plus fills matching one order id."""
        status_payload = await self._info({"type": "orderStatus", "user": address, "oid": int(oid)})
        order_wrapper = status_payload.get("order") or {}
        status = order_wrapper.get("status") or status_payload.get("status") or "unknown"
        if status_payload.get("status") == "unknownOid":
            status = "unknown"
        fills_raw = await self._info({
            "type": "userFillsByTime", "user": address,
            "startTime": max(0, int(start_time_ms)), "aggregateByTime": False,
        })
        fills = []
        for wrapped in fills_raw or []:
            fill = wrapped.get("fill", wrapped)
            if str(fill.get("oid", "")) != str(oid):
                continue
            fills.append({
                "venue_fill_id": str(fill.get("tid") or fill.get("hash") or f"{oid}:{fill.get('time')}:{fill.get('sz')}"),
                "venue_order_id": str(oid),
                "coin": str(fill.get("coin") or ""),
                "side": "long" if fill.get("side") == "B" else "short",
                "size": safe_float(fill.get("sz"), 0.0) or 0.0,
                "price": safe_float(fill.get("px"), 0.0) or 0.0,
                "fee_usd": safe_float(fill.get("fee"), 0.0) or 0.0,
                "realized_pnl_usd": safe_float(fill.get("closedPnl"), 0.0) or 0.0,
                "timestamp": datetime.fromtimestamp(int(fill.get("time") or 0) / 1000, tz=timezone.utc),
                "raw": fill,
            })
        return {"status": status, "fills": fills, "raw_status": status_payload}

    async def fetch_snapshots(
        self, markets: list[NormalizedMarket], orderbook_top_n: int = 0
    ) -> list[NormalizedSnapshot]:
        data = await self._info({"type": "metaAndAssetCtxs"})
        universe = data[0].get("universe", [])
        ctxs = data[1]
        ctx_by_name: dict[str, dict] = {}
        for a, c in zip(universe, ctxs):
            ctx_by_name[a.get("name")] = c

        snaps: dict[str, NormalizedSnapshot] = {}
        for m in markets:
            snap = NormalizedSnapshot(venue_slug=self.venue_slug, symbol=m.symbol)
            c = ctx_by_name.get(m.symbol, {})
            snap.mark_price = safe_float(c.get("markPx"))
            snap.index_price = safe_float(c.get("oraclePx"))
            snap.last_price = safe_float(c.get("midPx")) or snap.mark_price
            snap.funding_rate = safe_float(c.get("funding"))
            snap.funding_interval_hours = 1.0  # Hyperliquid funds hourly
            snap.volume_24h = safe_float(c.get("dayNtlVlm"))
            snap.open_interest = safe_float(c.get("openInterest"))
            prev = safe_float(c.get("prevDayPx"))
            if snap.mark_price and prev:
                snap.price_change_24h = (snap.mark_price / prev - 1) * 100
            if snap.open_interest is not None and snap.mark_price is not None:
                snap.open_interest_usd = snap.open_interest * snap.mark_price
            snaps[m.symbol] = snap

        ranked = sorted(markets, key=lambda m: snaps[m.symbol].volume_24h or 0, reverse=True)
        heavy = [] if orderbook_top_n is None else (
            ranked if orderbook_top_n <= 0 else ranked[:orderbook_top_n]
        )
        sem = asyncio.Semaphore(8)

        async def enrich(m: NormalizedMarket) -> None:
            snap = snaps[m.symbol]
            async with sem:
                try:
                    ob = await self._info({"type": "l2Book", "coin": m.symbol})
                    levels = ob.get("levels", [])
                    bids = [(float(l["px"]), float(l["sz"])) for l in levels[0]] if len(levels) > 0 else []
                    asks = [(float(l["px"]), float(l["sz"])) for l in levels[1]] if len(levels) > 1 else []
                    if bids and asks:
                        snap.best_bid, snap.bid_size = bids[0]
                        snap.best_ask, snap.ask_size = asks[0]
                        mid = (snap.best_bid + snap.best_ask) / 2
                        snap.depth_10bps_bid = compute_depth(bids, mid, 10)
                        snap.depth_10bps_ask = compute_depth(asks, mid, 10)
                        snap.depth_50bps_bid = compute_depth(bids, mid, 50)
                        snap.depth_50bps_ask = compute_depth(asks, mid, 50)
                except Exception as exc:  # noqa: BLE001
                    snap.errors.append(f"depth: {exc}")

        await asyncio.gather(*(enrich(m) for m in heavy))
        return list(snaps.values())
