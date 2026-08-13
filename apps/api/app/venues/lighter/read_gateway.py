"""Typed Lighter read gateway (Plan 2).

Turns raw venue reads into the typed DTOs in :mod:`types`. Public reads
(market metadata) go direct; authenticated reads (account, orders, trades) go
through a :class:`~app.signer.port.ReadAuthPort`, whose production default fails
closed — so authenticated reads are disabled in production without weakening the
credential boundary, while fixture-backed tests fully exercise the parsing.

This gateway never signs or submits; it is read-only.
"""
from __future__ import annotations

from dataclasses import dataclass

from app.signer.port import ReadAuthPort, require_read_auth

from .client import LighterReadClient
from .errors import LighterMalformedResponse
from .types import (
    MarketMeta,
    VenueBalance,
    VenueFill,
    VenueOrderView,
    VenuePosition,
    parse_order_book_details,
)

# Default API key index used to derive a read-only auth token for a subaccount.
_DEFAULT_READ_API_KEY_INDEX = 2


@dataclass(frozen=True, slots=True)
class AccountSnapshot:
    balance: VenueBalance
    positions: tuple[VenuePosition, ...]


class LighterReadGateway:
    def __init__(self, *, client: LighterReadClient, read_auth: ReadAuthPort | None) -> None:
        self._client = client
        self._read_auth = read_auth

    async def get_market_snapshot(self) -> dict[str, MarketMeta]:
        """Public read: current market metadata keyed by symbol."""
        body = await self._client.get("orderBookDetails")
        return parse_order_book_details(body)

    def _auth(self, account_index: int) -> str:
        port = require_read_auth(self._read_auth)
        return port.read_token(
            account_index=account_index, api_key_index=_DEFAULT_READ_API_KEY_INDEX
        )

    async def get_account_snapshot(self, *, account_index: int) -> AccountSnapshot:
        """Read collateral + open positions for one subaccount.

        The venue returns ``{"accounts": [{...}]}`` (confirmed live on the RH
        testnet, contract §3). On testnet this endpoint is public, but Purp
        always routes it through the read-auth port so the production credential
        boundary is uniform; the production default therefore fails closed.
        """
        token = self._auth(account_index)
        body = await self._client.get(
            "account", params={"by": "index", "value": account_index}, auth_token=token
        )
        accounts = body.get("accounts")
        if not accounts:
            raise LighterMalformedResponse(
                f"account response for {account_index} has no 'accounts' entry"
            )
        account = accounts[0]
        positions = tuple(
            VenuePosition.from_wire(p) for p in account.get("positions", [])
        )
        return AccountSnapshot(
            balance=VenueBalance.from_wire(account), positions=positions
        )

    async def get_order(
        self, *, account_index: int, client_order_index: int
    ) -> VenueOrderView | None:
        """Authenticated read: resolve one order by its client_order_index.

        Checks active then inactive orders; returns ``None`` if the venue has
        no record (the caller treats absence-after-transmit as UNKNOWN, never
        as 'never sent').
        """
        token = self._auth(account_index)
        # Amounts/prices are decimal strings, so scaling needs the market's own
        # decimals -- the same reason fills fetch the snapshot.
        markets = await self.get_market_snapshot()
        by_id = {m.market_id: m for m in markets.values()}
        for path in ("accountActiveOrders", "accountInactiveOrders"):
            # These endpoints take account_index, NOT the /account by/value
            # pair; sending by/value returns HTTP 400. accountInactiveOrders
            # additionally REQUIRES a limit (and a side/market filter) or it
            # also 400s, while accountActiveOrders does not. Verified live.
            params: dict[str, object] = {"account_index": account_index}
            if path == "accountInactiveOrders":
                params.update({"limit": 100, "ask_filter": -1})
            body = await self._client.get(path, params=params, auth_token=token)
            for row in body.get("orders", []):
                meta = by_id.get(row.get("market_index", row.get("market_id")))
                if meta is None:
                    continue  # unknown market -> omit rather than guess precision
                view = VenueOrderView.from_wire(
                    row,
                    price_decimals=meta.price_decimals,
                    size_decimals=meta.size_decimals,
                )
                if view.client_order_index == client_order_index:
                    return view
        return None

    async def list_open_orders(self, *, account_index: int) -> list[VenueOrderView]:
        """Authenticated read: the venue's OPEN order set for this account."""
        token = self._auth(account_index)
        markets = await self.get_market_snapshot()
        by_id = {m.market_id: m for m in markets.values()}
        body = await self._client.get(
            "accountActiveOrders",
            params={"account_index": account_index},
            auth_token=token,
        )
        out: list[VenueOrderView] = []
        for row in body.get("orders", []):
            meta = by_id.get(row.get("market_index", row.get("market_id")))
            if meta is None:
                continue
            out.append(
                VenueOrderView.from_wire(
                    row,
                    price_decimals=meta.price_decimals,
                    size_decimals=meta.size_decimals,
                )
            )
        return out

    async def list_recent_fills(self, *, account_index: int) -> list[VenueFill]:
        """Authenticated read: recent fills, de-duplicated by venue trade_id."""
        token = self._auth(account_index)
        # `trades` does NOT take the account endpoint's by/value pair: it needs
        # account_index plus an explicit sort, and omitting the sort returns
        # `20001 invalid param`. Verified live against the mainnet venue.
        body = await self._client.get(
            "trades",
            params={
                "account_index": account_index,
                "sort_by": "timestamp",
                "sort_dir": "desc",
                "limit": 100,
            },
            auth_token=token,
        )
        # Decimals come from the venue's own market metadata so price/size are
        # scaled exactly rather than assumed.
        markets = await self.get_market_snapshot()
        by_id = {m.market_id: m for m in markets.values()}
        seen: dict[int, VenueFill] = {}
        for row in body.get("trades", []):
            meta = by_id.get(row.get("market_id")) if isinstance(row, dict) else None
            if meta is None:
                continue  # unknown market -> omit rather than guess its precision
            fill = VenueFill.from_wire(
                row,
                account_index=account_index,
                price_decimals=meta.price_decimals,
                size_decimals=meta.size_decimals,
            )
            seen.setdefault(fill.trade_id, fill)
        return list(seen.values())
