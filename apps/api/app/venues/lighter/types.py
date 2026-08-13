"""Typed, precision-safe DTOs for the Lighter wire contract.

Every monetary / quantity value in these DTOs is an exact ``Decimal``; the
venue's own integer *tick* fields stay ``int`` (they are the on-wire integer
representation, converted to ``Decimal`` domain quantities by
:mod:`app.venues.lighter.precision`). A ``float`` is never accepted for any
field: ``Decimal(0.1)`` carries a binary artifact that would survive into an
order payload, so the type is rejected at construction rather than coerced.

All DTOs are ``@dataclass(frozen=True, slots=True)`` -- immutable value objects
whose ``__post_init__`` enforces the field invariants, and whose ``from_wire`` /
``from_order_book_detail`` classmethods parse one raw wire entry (strings ->
``Decimal``) and raise a ``Malformed*`` error when a required key is absent.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Mapping


class MalformedMarketMeta(ValueError):
    """Raised when an ``orderBookDetails`` entry cannot be parsed."""


class MalformedVenuePayload(ValueError):
    """Raised when an order / fill / position / balance entry cannot be parsed."""


def _reject_float(name: str, value: object) -> None:
    """A ``float`` can never enter a precision-sensitive field.

    ``bool`` is a subclass of ``int`` but is only ever valid for the dedicated
    boolean fields, which validate themselves; every other numeric field wants a
    real ``int`` or ``Decimal``.
    """
    if isinstance(value, float):
        raise TypeError(f"{name} must not be a float: {value!r}")


def _require_decimal(name: str, value: object) -> Decimal:
    _reject_float(name, value)
    if not isinstance(value, Decimal):
        raise TypeError(f"{name} must be a Decimal, got {type(value).__name__}")
    if not value.is_finite():
        raise ValueError(f"{name} must be finite")
    return value


def _require_int(name: str, value: object) -> int:
    _reject_float(name, value)
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be an int, got {type(value).__name__}")
    return value


def _require_bool(name: str, value: object) -> bool:
    if not isinstance(value, bool):
        raise TypeError(f"{name} must be a bool, got {type(value).__name__}")
    return value


def _wire_decimal(payload: Mapping[str, Any], key: str, error: type[ValueError]) -> Decimal:
    """Parse a wire string / int money field into an exact ``Decimal``.

    Floats and exponent spellings are rejected rather than coerced; a missing
    key raises the caller's ``Malformed*`` error.
    """
    try:
        raw = payload[key]
    except (KeyError, TypeError) as exc:
        raise error(f"missing required field {key!r}") from exc
    if isinstance(raw, float):
        raise error(f"field {key!r} must not be a float")
    if isinstance(raw, Decimal):
        return raw
    if isinstance(raw, int):
        return Decimal(raw)
    if isinstance(raw, str):
        candidate = raw.strip()
        if any(ch in candidate for ch in "eEnN"):
            raise error(f"field {key!r} must be plain decimal notation")
        try:
            parsed = Decimal(candidate)
        except InvalidOperation as exc:
            raise error(f"field {key!r} is not a decimal: {raw!r}") from exc
        if not parsed.is_finite():
            raise error(f"field {key!r} must be finite")
        return parsed
    raise error(f"field {key!r} has unsupported type {type(raw).__name__}")


def _wire_int(payload: Mapping[str, Any], key: str, error: type[ValueError]) -> int:
    try:
        raw = payload[key]
    except (KeyError, TypeError) as exc:
        raise error(f"missing required field {key!r}") from exc
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise error(f"field {key!r} must be an integer, got {type(raw).__name__}")
    return raw


def _wire_str(payload: Mapping[str, Any], key: str, error: type[ValueError]) -> str:
    try:
        raw = payload[key]
    except (KeyError, TypeError) as exc:
        raise error(f"missing required field {key!r}") from exc
    if not isinstance(raw, str):
        raise error(f"field {key!r} must be a string, got {type(raw).__name__}")
    return raw


@dataclass(frozen=True, slots=True)
class MarketMeta:
    """One ``orderBookDetails`` market: identity, status, precision, floors, fees."""

    market_id: int
    symbol: str
    status: str
    size_decimals: int
    price_decimals: int
    min_base_amount: Decimal
    min_quote_amount: Decimal
    taker_fee: Decimal
    maker_fee: Decimal

    def __post_init__(self) -> None:
        _require_int("market_id", self.market_id)
        if not isinstance(self.symbol, str) or not self.symbol:
            raise ValueError("symbol must be a non-empty string")
        if not isinstance(self.status, str):
            raise TypeError("status must be a string")
        _require_int("size_decimals", self.size_decimals)
        _require_int("price_decimals", self.price_decimals)
        if self.size_decimals < 0:
            raise ValueError("size_decimals must be >= 0")
        if self.price_decimals < 0:
            raise ValueError("price_decimals must be >= 0")
        for name in ("min_base_amount", "min_quote_amount", "taker_fee", "maker_fee"):
            _require_decimal(name, getattr(self, name))
        if self.min_base_amount < 0:
            raise ValueError("min_base_amount must be >= 0")
        if self.min_quote_amount < 0:
            raise ValueError("min_quote_amount must be >= 0")

    @classmethod
    def from_order_book_detail(cls, d: Mapping[str, Any]) -> "MarketMeta":
        """Parse one ``orderBookDetails`` entry (strings -> ``Decimal``).

        ``supported_size_decimals`` / ``supported_price_decimals`` are the
        authoritative precision fields (contract §3); a missing required key
        raises :class:`MalformedMarketMeta` rather than defaulting silently.
        """
        err = MalformedMarketMeta
        return cls(
            market_id=_wire_int(d, "market_id", err),
            symbol=_wire_str(d, "symbol", err),
            status=_wire_str(d, "status", err),
            size_decimals=_wire_int(d, "supported_size_decimals", err),
            price_decimals=_wire_int(d, "supported_price_decimals", err),
            min_base_amount=_wire_decimal(d, "min_base_amount", err),
            min_quote_amount=_wire_decimal(d, "min_quote_amount", err),
            taker_fee=_wire_decimal(d, "taker_fee", err),
            maker_fee=_wire_decimal(d, "maker_fee", err),
        )


def parse_order_book_details(payload: Mapping[str, Any]) -> dict[str, MarketMeta]:
    """Parse a full ``orderBookDetails`` response into ``{symbol: MarketMeta}``.

    See :func:`by_market_id` for the ``{market_id: MarketMeta}`` companion.
    """
    if not isinstance(payload, Mapping):
        raise MalformedMarketMeta("orderBookDetails payload must be a mapping")
    entries = payload.get("order_book_details")
    if entries is None:
        raise MalformedMarketMeta("payload missing 'order_book_details'")
    if not isinstance(entries, (list, tuple)):
        raise MalformedMarketMeta("'order_book_details' must be a list")
    result: dict[str, MarketMeta] = {}
    for entry in entries:
        meta = MarketMeta.from_order_book_detail(entry)
        result[meta.symbol] = meta
    return result


def by_market_id(payload: Mapping[str, Any]) -> dict[int, MarketMeta]:
    """Parse a full ``orderBookDetails`` response into ``{market_id: MarketMeta}``."""
    return {
        meta.market_id: meta
        for meta in parse_order_book_details(payload).values()
    }


@dataclass(frozen=True, slots=True)
class VenueOrderView:
    """A venue order as reported by ``accountActiveOrders`` / ``accountInactiveOrders``.

    Amounts are integer *ticks* on the wire; conversion to ``Decimal`` quantities
    is :mod:`app.venues.lighter.precision`'s job.
    """

    order_index: int
    client_order_index: int
    market_id: int
    is_ask: bool
    price_ticks: int
    initial_base_ticks: int
    remaining_base_ticks: int
    order_type: str
    time_in_force: str
    reduce_only: bool
    status: str
    expiry_ms: int

    def __post_init__(self) -> None:
        for name in (
            "order_index",
            "client_order_index",
            "market_id",
            "price_ticks",
            "initial_base_ticks",
            "remaining_base_ticks",
            "expiry_ms",
        ):
            _require_int(name, getattr(self, name))
        # status / type / time_in_force are venue STRINGS ("filled", "limit",
        # "immediate-or-cancel"), not enum codes.
        for name in ("order_type", "time_in_force", "status"):
            if not isinstance(getattr(self, name), str):
                raise TypeError(f"{name} must be a string")
        _require_bool("is_ask", self.is_ask)
        _require_bool("reduce_only", self.reduce_only)
        for name in ("price_ticks", "initial_base_ticks", "remaining_base_ticks"):
            if getattr(self, name) < 0:
                raise ValueError(f"{name} must be >= 0")
        if self.remaining_base_ticks > self.initial_base_ticks:
            raise ValueError("remaining_base_ticks must not exceed initial_base_ticks")

    @property
    def filled_base_ticks(self) -> int:
        """Cumulative filled size in ticks: ``initial - remaining``."""
        return self.initial_base_ticks - self.remaining_base_ticks

    @classmethod
    def from_wire(
        cls,
        d: Mapping[str, Any],
        *,
        price_decimals: int = 0,
        size_decimals: int = 0,
    ) -> "VenueOrderView":
        """Parse one order row from the venue's ACTUAL contract.

        This parser previously assumed an all-integer, enum-coded shape. The
        venue actually sends:

        * ``market_index`` (not ``market_id``)
        * ``status`` / ``type`` / ``time_in_force`` as STRINGS
          ("filled", "limit", "immediate-or-cancel")
        * ``is_ask`` / ``reduce_only`` as BOOLEANS
        * ``price`` / ``*_base_amount`` as exact decimal STRINGS, not ticks
        * ``order_expiry`` (not ``expiry``)

        Every one of those mismatched, so reconciliation could never read venue
        order state and no local order was ever resolved.
        """
        err = MalformedVenuePayload
        market = d.get("market_index", d.get("market_id"))
        if not isinstance(market, int):
            raise err("missing required field 'market_index'")
        price = _wire_decimal(d, "price", err)
        initial = _wire_decimal(d, "initial_base_amount", err)
        remaining = _wire_decimal(d, "remaining_base_amount", err)
        status = d.get("status")
        if not isinstance(status, str) or not status:
            raise err("missing required field 'status'")
        return cls(
            order_index=_wire_int(d, "order_index", err),
            client_order_index=_wire_int(d, "client_order_index", err),
            market_id=market,
            is_ask=bool(d.get("is_ask")),
            price_ticks=int(price.scaleb(price_decimals).to_integral_value()),
            initial_base_ticks=int(initial.scaleb(size_decimals).to_integral_value()),
            remaining_base_ticks=int(remaining.scaleb(size_decimals).to_integral_value()),
            order_type=str(d.get("type") or ""),
            time_in_force=str(d.get("time_in_force") or ""),
            reduce_only=bool(d.get("reduce_only")),
            status=status,
            expiry_ms=_wire_int(d, "order_expiry", err),
        )


@dataclass(frozen=True, slots=True)
class VenueFill:
    """One execution from the ``trades`` feed. Amounts and fees are integer ticks."""

    trade_id: int
    order_index: int
    client_order_index: int
    market_id: int
    is_ask: bool
    price_ticks: int
    size_ticks: int
    taker_fee: int
    maker_fee: int
    timestamp_ms: int

    def __post_init__(self) -> None:
        for name in (
            "trade_id",
            "order_index",
            "client_order_index",
            "market_id",
            "price_ticks",
            "size_ticks",
            "taker_fee",
            "maker_fee",
            "timestamp_ms",
        ):
            _require_int(name, getattr(self, name))
        _require_bool("is_ask", self.is_ask)
        for name in ("price_ticks", "size_ticks"):
            if getattr(self, name) < 0:
                raise ValueError(f"{name} must be >= 0")

    @classmethod
    def from_wire(
        cls,
        d: Mapping[str, Any],
        *,
        account_index: int,
        price_decimals: int,
        size_decimals: int,
    ) -> "VenueFill":
        """Parse one row of the ``trades`` feed from OUR account's perspective.

        A trade has TWO sides, so the wire row carries ``ask_*`` and ``bid_*``
        pairs rather than a single ``order_index`` / ``client_order_index`` /
        ``is_ask``. Which one is ours is decided by matching ``account_index``.
        Parsing it as a flat single-sided shape failed with
        ``missing required field 'order_index'`` and prevented any fill from
        ever being ingested.

        ``price`` and ``size`` arrive as exact decimal STRINGS, not ticks, so
        they are scaled with the market's own decimals. Fees are absent from the
        payload because both venue fees are zero; recording 0 is therefore
        accurate rather than an assumption about missing data.
        """
        err = MalformedVenuePayload
        ask_account = _wire_int(d, "ask_account_id", err)
        bid_account = _wire_int(d, "bid_account_id", err)
        if ask_account == account_index:
            is_ask, order_key, client_key = True, "ask_id", "ask_client_id"
        elif bid_account == account_index:
            is_ask, order_key, client_key = False, "bid_id", "bid_client_id"
        else:
            raise err(
                "trade row belongs to neither side of the requested account"
            )
        price = _wire_decimal(d, "price", err)
        size = _wire_decimal(d, "size", err)
        return cls(
            trade_id=_wire_int(d, "trade_id", err),
            order_index=_wire_int(d, order_key, err),
            client_order_index=_wire_int(d, client_key, err),
            market_id=_wire_int(d, "market_id", err),
            is_ask=is_ask,
            price_ticks=int(price.scaleb(price_decimals).to_integral_value()),
            size_ticks=int(size.scaleb(size_decimals).to_integral_value()),
            taker_fee=0,
            maker_fee=0,
            timestamp_ms=_wire_int(d, "timestamp", err),
        )


@dataclass(frozen=True, slots=True)
class VenuePosition:
    """An open position from the account snapshot. Quantities are exact ``Decimal``."""

    market_id: int
    symbol: str
    sign: int
    base_size: Decimal
    avg_entry_price: Decimal
    position_value: Decimal
    unrealized_pnl: Decimal
    liquidation_price: Decimal | None

    def __post_init__(self) -> None:
        _require_int("market_id", self.market_id)
        if not isinstance(self.symbol, str) or not self.symbol:
            raise ValueError("symbol must be a non-empty string")
        _require_int("sign", self.sign)
        if self.sign not in (-1, 0, 1):
            raise ValueError("sign must be one of -1, 0, +1")
        for name in ("base_size", "avg_entry_price", "position_value", "unrealized_pnl"):
            _require_decimal(name, getattr(self, name))
        if self.liquidation_price is not None:
            _require_decimal("liquidation_price", self.liquidation_price)

    @property
    def signed_size(self) -> Decimal:
        """Directional size: ``sign * base_size`` (negative when short, zero when flat)."""
        return self.sign * self.base_size

    @classmethod
    def from_wire(cls, d: Mapping[str, Any]) -> "VenuePosition":
        err = MalformedVenuePayload
        raw_liq = d.get("liquidation_price") if isinstance(d, Mapping) else None
        liq = (
            None
            if raw_liq in (None, "", "0", "0.0")
            else _wire_decimal(d, "liquidation_price", err)
        )
        return cls(
            market_id=_wire_int(d, "market_id", err),
            symbol=_wire_str(d, "symbol", err),
            sign=_wire_int(d, "sign", err),
            base_size=_wire_decimal(d, "position", err),
            avg_entry_price=_wire_decimal(d, "avg_entry_price", err),
            position_value=_wire_decimal(d, "position_value", err),
            unrealized_pnl=_wire_decimal(d, "unrealized_pnl", err),
            liquidation_price=liq,
        )


@dataclass(frozen=True, slots=True)
class VenueBalance:
    """Account collateral / balance snapshot. All values are exact ``Decimal``."""

    account_index: int
    collateral: Decimal
    available_balance: Decimal
    total_asset_value: Decimal

    def __post_init__(self) -> None:
        _require_int("account_index", self.account_index)
        for name in ("collateral", "available_balance", "total_asset_value"):
            _require_decimal(name, getattr(self, name))

    @classmethod
    def from_wire(cls, d: Mapping[str, Any]) -> "VenueBalance":
        err = MalformedVenuePayload
        return cls(
            account_index=_wire_int(d, "account_index", err),
            collateral=_wire_decimal(d, "collateral", err),
            available_balance=_wire_decimal(d, "available_balance", err),
            total_asset_value=_wire_decimal(d, "total_asset_value", err),
        )
