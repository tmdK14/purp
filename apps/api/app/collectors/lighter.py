"""Lighter (zkLighter) connector (public API).

Endpoints used (https://mainnet.zklighter.elliot.ai):
  /api/v1/orderBookDetails                 -> all markets + last price / OI / 24h vol
  /api/v1/funding-rates                    -> current funding rate per market
  /api/v1/orderBookOrders?market_id=&limit -> L2 order book (per market)

orderBookDetails carries last_trade_price, open_interest (base units),
daily_quote_token_volume and daily_price_change (already a %). Funding comes from
the separate funding-rates endpoint, keyed by symbol. There is no separate mark
price, so last_trade_price is used as the mark.
"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone

from .base import BasePerpAdapter, NormalizedMarket, NormalizedSnapshot, compute_depth, safe_float
from ..config import settings


def _parse_timestamp(value: str) -> datetime:
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


class LighterAdapter(BasePerpAdapter):
    venue_slug = "lighter"
    venue_name = "Lighter"
    venue_type = "DEX"
    base_url = "https://mainnet.zklighter.elliot.ai"
    explorer_url = "https://explorer.elliot.ai/api"

    def __init__(self, client):
        super().__init__(client)
        self._details_cache: list[dict] | None = None

    async def _request_json(self, url: str, params: dict | None = None):
        for attempt in range(4):
            resp = await self.client.get(url, params=params)
            if resp.status_code not in {405, 429}:
                resp.raise_for_status()
                return resp.json()
            if attempt == 3:
                resp.raise_for_status()
            retry_after = safe_float(resp.headers.get("Retry-After"), 0.0) or 0.0
            await asyncio.sleep(max(retry_after, 0.75 * (2**attempt)))
        raise RuntimeError("unreachable")

    async def _get(self, path: str, params: dict | None = None):
        return await self._request_json(self.base_url + path, params)

    async def _explorer_get(self, path: str, params: dict | None = None):
        return await self._request_json(self.explorer_url + path, params)

    async def _details(self) -> list[dict]:
        if self._details_cache is None:
            self._details_cache = (
                await self._get("/api/v1/orderBookDetails", {"filter": "perp"})
            ).get("order_book_details", [])
        return self._details_cache

    async def fetch_markets(self) -> list[NormalizedMarket]:
        data = await self._details()
        markets: list[NormalizedMarket] = []
        for d in data:
            if d.get("market_type") != "perp" or d.get("status") != "active":
                continue
            sym = d.get("symbol", "")
            if not sym:
                continue
            markets.append(
                NormalizedMarket(
                    venue_slug=self.venue_slug,
                    symbol=sym,
                    base_asset=sym,
                    quote_asset="USDC",
                    contract_type="linear",
                    margin_asset="USDC",
                )
            )
        return markets

    async def fetch_all_mids(self) -> dict[str, float]:
        return {
            str(row.get("symbol") or "").upper(): float(row["last_trade_price"])
            for row in await self._details()
            if row.get("market_type") == "perp"
            and safe_float(row.get("last_trade_price"), 0.0)
            and float(row["last_trade_price"]) > 0
        }

    async def fetch_wallet_state(self, account_index: str) -> dict:
        """Return public Lighter account state keyed by its stable account index."""
        payload = await self._get(
            "/api/v1/account",
            {"by": "index", "value": str(account_index), "active_only": "true"},
        )
        accounts = payload.get("accounts") or []
        if not accounts:
            raise ValueError(f"Lighter account {account_index} not found")
        account = accounts[0]
        equity = safe_float(account.get("total_asset_value"), 0.0) or 0.0
        details = await self._details()
        mark_by_symbol = {
            str(row.get("symbol") or "").upper(): safe_float(row.get("last_trade_price"))
            for row in details
        }
        spot_by_symbol = {
            str(asset.get("symbol") or "").upper(): abs(
                safe_float(asset.get("balance"), 0.0) or 0.0
            )
            for asset in (account.get("assets") or [])
            if str(asset.get("symbol") or "").upper() not in {"", "USDC"}
        }
        positions = []
        for raw in account.get("positions") or []:
            absolute_size = abs(safe_float(raw.get("position"), 0.0) or 0.0)
            sign = -1.0 if (safe_float(raw.get("sign"), 1.0) or 1.0) < 0 else 1.0
            if absolute_size <= 0:
                continue
            coin = str(raw.get("symbol") or "").upper()
            notional = abs(safe_float(raw.get("position_value"), 0.0) or 0.0)
            mark = mark_by_symbol.get(coin)
            if not mark and absolute_size:
                mark = notional / absolute_size
            position_leverage = notional / equity if equity > 0 else None
            # Lighter exposes same-account spot assets, but another venue or L1
            # wallet can still hold the hedge. Keep the confidence conservative.
            visibility = 0.80 if sign > 0 else 0.70
            spot_size = spot_by_symbol.get(coin, 0.0)
            if sign < 0 and notional > 0 and mark and spot_size > 0:
                hedge_ratio = min(1.0, spot_size * mark / notional)
                visibility = max(0.20, visibility * (1.0 - 0.80 * hedge_ratio))
            positions.append({
                "coin": coin,
                "signed_size": sign * absolute_size,
                "notional_usd": notional,
                "entry_price": safe_float(raw.get("avg_entry_price")),
                "mark_price": mark,
                "leverage": position_leverage,
                "liquidation_price": safe_float(raw.get("liquidation_price")),
                "unrealized_pnl_usd": safe_float(raw.get("unrealized_pnl")),
                "visibility_confidence": round(visibility, 6),
            })
        return {
            "address": str(account.get("account_index", account_index)),
            "label": str(account.get("name") or account.get("l1_address") or "").strip(),
            "account_value_usd": equity,
            "total_notional_usd": sum(row["notional_usd"] for row in positions),
            "margin_used_usd": safe_float(account.get("cross_initial_margin_requirement")),
            "withdrawable_usd": safe_float(account.get("available_balance")),
            "positions": positions,
        }

    async def fetch_wallet_logs(self, account_index: str, start_time_ms: int) -> tuple[list[dict], bool]:
        """Page public Explorer logs until the prior observation boundary."""
        start = datetime.fromtimestamp(max(0, start_time_ms) / 1000, tz=timezone.utc)
        logs: list[dict] = []
        offset = 0
        complete = False
        page_limit = 100
        for _ in range(max(1, settings.wallet_lighter_log_pages)):
            page = await self._explorer_get(
                f"/accounts/{account_index}/logs",
                {"limit": page_limit, "offset": str(offset)},
            )
            if not page:
                complete = True
                break
            dated = []
            for row in page:
                try:
                    timestamp = _parse_timestamp(row.get("time"))
                except (TypeError, ValueError):
                    continue
                dated.append((timestamp, row))
                if timestamp > start:
                    logs.append(row)
            oldest = min((item[0] for item in dated), default=start)
            if oldest <= start or len(page) < page_limit:
                complete = True
                break
            offset += len(page)
        # Explorer can repeat a log at page/filter boundaries. Preserve only one
        # stable source event before normalization.
        deduped: dict[tuple, dict] = {}
        for row in logs:
            key = (
                row.get("hash"), row.get("pubdata_type"), row.get("time"),
                json.dumps(row.get("pubdata") or {}, sort_keys=True, separators=(",", ":")),
            )
            deduped[key] = row
        return sorted(deduped.values(), key=lambda row: _parse_timestamp(row["time"])), complete

    @staticmethod
    def _cashflows(account_index: str, logs: list[dict]) -> list[dict]:
        account = str(account_index)
        flows = []
        for row in logs:
            pubdata = row.get("pubdata") or {}
            kind = str(row.get("pubdata_type") or "")
            amount = 0.0
            metadata = None
            if kind == "L1Deposit":
                metadata = pubdata.get("l1_deposit_pubdata") or {}
                if str(metadata.get("account_index")) == account:
                    amount = safe_float(metadata.get("usdc_amount"), 0.0) or 0.0
            elif kind == "L1DepositV2":
                metadata = pubdata.get("l1_deposit_pubdata_v2") or {}
                asset = str(metadata.get("asset_index") or "").upper()
                route = str(metadata.get("route_type") or "").upper()
                if (
                    str(metadata.get("account_index")) == account
                    and asset in {"3", "USDC"}
                    and route in {"0", "PERPS"}
                ):
                    amount = safe_float(metadata.get("accepted_amount"), 0.0) or 0.0
            elif kind == "L2Transfer":
                metadata = pubdata.get("l2_transfer_pubdata") or {}
                value = safe_float(metadata.get("usdc_amount"), 0.0) or 0.0
                if str(metadata.get("to_account_index")) == account:
                    amount = value
                elif str(metadata.get("from_account_index")) == account:
                    amount = -value
            elif kind == "L2TransferV2":
                metadata = pubdata.get("l2_transfer_pubdata_v2") or {}
                asset = str(metadata.get("asset_index") or "").upper()
                value = safe_float(metadata.get("amount"), 0.0) or 0.0
                if asset in {"3", "USDC"}:
                    if (
                        str(metadata.get("to_account_index")) == account
                        and str(metadata.get("to_route_type") or "").upper()
                        in {"0", "PERPS"}
                    ):
                        amount = value
                    elif (
                        str(metadata.get("from_account_index")) == account
                        and str(metadata.get("from_route_type") or "").upper()
                        in {"0", "PERPS"}
                    ):
                        amount = -value
            elif kind in {"Withdraw", "WithdrawV2"}:
                key = "withdraw_pubdata_v2" if kind.endswith("V2") else "withdraw_pubdata"
                metadata = pubdata.get(key) or {}
                asset = str(metadata.get("asset_index") or "USDC").upper()
                route = str(metadata.get("route_type") or "PERPS").upper()
                if (
                    str(metadata.get("from_account_index")) == account
                    and asset in {"3", "USDC"}
                    and route in {"0", "PERPS"}
                ):
                    amount = -(safe_float(
                        metadata.get("amount", metadata.get("usdc_amount")), 0.0
                    ) or 0.0)
            if amount:
                flows.append({
                    "event_id": f"{row.get('hash')}:{kind}:{amount}",
                    "timestamp": _parse_timestamp(row["time"]),
                    "flow_type": kind,
                    "amount_usd": amount,
                    "metadata": metadata or {},
                })
        return flows

    async def fetch_wallet_activity(
        self,
        account_index: str,
        start_time_ms: int,
        prior_positions: dict[str, float] | None,
    ) -> tuple[dict, list[dict], list[dict], bool]:
        """Return state, cash flows and position-consistent forward fills."""
        logs, complete = await self.fetch_wallet_logs(account_index, start_time_ms)
        state = await self.fetch_wallet_state(account_index)
        if not complete:
            return state, [], [], False

        details = await self._details()
        symbol_by_market = {
            int(row["market_id"]): str(row.get("symbol") or "").upper()
            for row in details if row.get("market_id") is not None
        }
        fills = []
        for row in logs:
            pubdata = row.get("pubdata") or {}
            trade = pubdata.get("trade_pubdata") or pubdata.get("trade_pubdata_with_funding")
            if not trade:
                continue
            role = None
            is_taker_ask = bool(int(trade.get("is_taker_ask") or 0))
            if str(trade.get("taker_account_index")) == str(account_index):
                role = "taker"
                side = "sell" if is_taker_ask else "buy"
            elif str(trade.get("maker_account_index")) == str(account_index):
                role = "maker"
                side = "buy" if is_taker_ask else "sell"
            else:
                continue
            market_id = int(trade.get("market_index"))
            coin = symbol_by_market.get(market_id, "")
            price = safe_float(trade.get("price"), 0.0) or 0.0
            size = abs(safe_float(trade.get("size"), 0.0) or 0.0)
            if not coin or price <= 0 or size <= 0:
                continue
            timestamp = _parse_timestamp(row["time"])
            fills.append({
                "venue_fill_id": (
                    f"{row.get('hash')}:{account_index}:{market_id}:{role}:"
                    f"{timestamp.timestamp()}:{price}:{size}"
                ),
                "coin": coin,
                "side": side,
                "direction": role,
                "price": price,
                "size": size,
                "closed_pnl_usd": 0.0,
                "fee_usd": 0.0,
                "crossed": role == "taker",
                "source_event_at": timestamp,
                "raw": row,
            })

        # Explorer logs omit startPosition. Reconstruct it backwards from the
        # authoritative current account state, then reject any coin whose earliest
        # derived position disagrees with the previous Purp snapshot. That turns a
        # truncated high-frequency log window into no evidence, not fake episodes.
        current = {row["coin"]: row["signed_size"] for row in state["positions"]}
        running = dict(current)
        for fill in reversed(fills):
            end = running.get(fill["coin"], 0.0)
            delta = fill["size"] if fill["side"] == "buy" else -fill["size"]
            fill["end_position"] = end
            fill["start_position"] = end - delta
            running[fill["coin"]] = fill["start_position"]

        if prior_positions is not None:
            touched = {fill["coin"] for fill in fills}
            inconsistent = {
                coin for coin in touched
                if abs(running.get(coin, 0.0) - prior_positions.get(coin, 0.0))
                > max(1e-8, abs(prior_positions.get(coin, 0.0)) * 1e-6)
            }
            if inconsistent:
                fills = [fill for fill in fills if fill["coin"] not in inconsistent]
        return state, self._cashflows(account_index, logs), fills, True

    async def fetch_snapshots(
        self, markets: list[NormalizedMarket], orderbook_top_n: int = 0
    ) -> list[NormalizedSnapshot]:
        details = await self._details()
        by_sym = {d.get("symbol"): d for d in details}
        mid_by_sym = {d.get("symbol"): d.get("market_id") for d in details}

        # The funding-rates endpoint is a CROSS-VENUE comparison: it returns a row
        # per (symbol, exchange) for binance/bybit/hyperliquid/lighter. We must keep
        # only Lighter's own rate — taking whatever row comes last would silently
        # show another venue's funding as Lighter's.
        funding: dict[str, float | None] = {}
        try:
            for fr in (await self._get("/api/v1/funding-rates")).get("funding_rates", []):
                if (fr.get("exchange") or "lighter") != "lighter":
                    continue
                funding[fr.get("symbol")] = safe_float(fr.get("rate"))
        except Exception:  # noqa: BLE001
            funding = {}

        snaps: dict[str, NormalizedSnapshot] = {}
        for m in markets:
            snap = NormalizedSnapshot(venue_slug=self.venue_slug, symbol=m.symbol)
            d = by_sym.get(m.symbol, {})
            snap.last_price = safe_float(d.get("last_trade_price"))
            snap.mark_price = snap.last_price
            snap.volume_24h = safe_float(d.get("daily_quote_token_volume"))
            snap.price_change_24h = safe_float(d.get("daily_price_change"))
            snap.open_interest = safe_float(d.get("open_interest"))
            snap.funding_rate = funding.get(m.symbol)
            snap.funding_interval_hours = 8.0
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
            market_id = mid_by_sym.get(m.symbol)
            if market_id is None:
                return
            async with sem:
                try:
                    ob = await self._get(
                        "/api/v1/orderBookOrders", {"market_id": market_id, "limit": 50}
                    )
                    bids = [
                        (float(b["price"]), float(b["remaining_base_amount"]))
                        for b in ob.get("bids", [])
                    ]
                    asks = [
                        (float(a["price"]), float(a["remaining_base_amount"]))
                        for a in ob.get("asks", [])
                    ]
                    if bids and asks:
                        bids.sort(key=lambda x: -x[0])
                        asks.sort(key=lambda x: x[0])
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
