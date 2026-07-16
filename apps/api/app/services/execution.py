"""Default-off execution adapter and idempotent intent orchestration."""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone

from sqlmodel import Session, select

from ..config import settings
from ..models import AgentTradingAccount, ExecutionFill, ExecutionIntent, PositionReconciliation
from .agent_intelligence import build_agent_plan


class ExecutionUnavailable(RuntimeError):
    pass


class HyperliquidExecutor:
    """Lazy wrapper around the official SDK; imported only in live deployments."""

    def submit_ioc(self, account: AgentTradingAccount, intent: ExecutionIntent) -> dict:
        secret = os.getenv(account.key_ref)
        if not secret:
            raise ExecutionUnavailable(f"execution key reference {account.key_ref} is not configured")
        try:
            from eth_account import Account
            from hyperliquid.exchange import Exchange
            from hyperliquid.utils import constants
        except ImportError as exc:
            raise ExecutionUnavailable("install requirements-execution.txt to enable Hyperliquid signing") from exc

        url = constants.MAINNET_API_URL if settings.execution_network == "mainnet" else constants.TESTNET_API_URL
        if account.builder_address and account.builder_fee_tenths_bps > 0:
            import requests
            approval = requests.post(
                url + "/info",
                json={"type": "maxBuilderFee", "user": account.owner_address, "builder": account.builder_address},
                timeout=10,
            )
            approval.raise_for_status()
            if int(approval.json()) < account.builder_fee_tenths_bps:
                raise ExecutionUnavailable("Hyperliquid builder fee exceeds user approval")
        wallet = Account.from_key(secret)
        exchange = Exchange(wallet, url, account_address=account.owner_address)
        builder = None
        if account.builder_address and account.builder_fee_tenths_bps > 0:
            builder = {"b": account.builder_address, "f": account.builder_fee_tenths_bps}
        response = exchange.order(
            intent.coin,
            intent.side == "long",
            intent.base_size,
            intent.limit_price,
            {"limit": {"tif": "Ioc"}},
            reduce_only=intent.reduce_only,
            builder=builder,
        )
        return response


class LighterExecutor:
    """Lazy official Lighter SDK wrapper using a pre-approved API key."""

    def submit_ioc(self, account: AgentTradingAccount, intent: ExecutionIntent) -> dict:
        import asyncio
        import time
        import httpx

        secret = os.getenv(account.key_ref)
        if not secret:
            raise ExecutionUnavailable(f"execution key reference {account.key_ref} is not configured")
        if account.venue_account_index is None or account.venue_api_key_index is None:
            raise ExecutionUnavailable("Lighter account_index and api_key_index are required")
        try:
            import lighter
        except ImportError as exc:
            raise ExecutionUnavailable("install requirements-execution.txt to enable Lighter signing") from exc

        base_url = (
            "https://mainnet.zklighter.elliot.ai"
            if settings.execution_network == "mainnet"
            else "https://testnet.zklighter.elliot.ai"
        )
        details = httpx.get(base_url + "/api/v1/orderBookDetails", timeout=10.0).json()
        market = next((item for item in details.get("order_book_details", []) if item.get("symbol") == intent.coin), None)
        if market is None:
            raise ExecutionUnavailable(f"Lighter market metadata missing for {intent.coin}")
        size_decimals = int(market.get("supported_size_decimals") or 0)
        price_decimals = int(market.get("supported_price_decimals") or 0)
        base_amount = int(round((intent.base_size or 0) * (10 ** size_decimals)))
        price = int(round((intent.limit_price or 0) * (10 ** price_decimals)))
        if base_amount <= 0 or price <= 0:
            raise ExecutionUnavailable("Lighter integer size/price conversion produced zero")

        async def send():
            client = lighter.SignerClient(
                url=base_url,
                api_private_keys={account.venue_api_key_index: secret},
                account_index=account.venue_account_index,
            )
            api_client = lighter.ApiClient(configuration=lighter.Configuration(host=base_url))
            try:
                if account.integrator_account_index is not None and (
                    account.integrator_taker_fee or account.integrator_maker_fee
                ):
                    accounts = await lighter.AccountApi(api_client).account(
                        by="index", value=str(account.venue_account_index), active_only=False
                    )
                    approved = next((item for item in (accounts.accounts[0].approved_integrators or [])
                                     if item.account_index == account.integrator_account_index), None)
                    now_ms = int(time.time() * 1000)
                    if approved is None or approved.approval_expiry <= now_ms:
                        raise ExecutionUnavailable("Lighter integrator is not approved or approval expired")
                    if account.integrator_taker_fee > approved.max_perps_taker_fee:
                        raise ExecutionUnavailable("Lighter taker integrator fee exceeds user approval")
                    if account.integrator_maker_fee > approved.max_perps_maker_fee:
                        raise ExecutionUnavailable("Lighter maker integrator fee exceeds user approval")
                client_order_id = int(time.time_ns() % (2**63 - 1))
                tx, response, err = await client.create_order(
                    market_index=int(market["market_id"]),
                    client_order_index=client_order_id,
                    base_amount=base_amount,
                    price=price,
                    is_ask=intent.side == "short",
                    order_type=client.ORDER_TYPE_MARKET,
                    time_in_force=client.ORDER_TIME_IN_FORCE_IMMEDIATE_OR_CANCEL,
                    reduce_only=intent.reduce_only,
                    order_expiry=client.DEFAULT_IOC_EXPIRY,
                    api_key_index=account.venue_api_key_index,
                    integrator_account_index=account.integrator_account_index or 0,
                    integrator_taker_fee=account.integrator_taker_fee,
                    integrator_maker_fee=account.integrator_maker_fee,
                )
                if err:
                    return {"status": "error", "error": str(err)}
                return {
                    "status": "ok", "tx": tx.model_dump() if hasattr(tx, "model_dump") else str(tx),
                    "tx_hash": response.tx_hash, "order_id": str(client_order_id),
                }
            finally:
                await api_client.close()
                close = getattr(client, "close", None)
                if close:
                    result = close()
                    if hasattr(result, "__await__"):
                        await result

        return asyncio.run(send())


def _extract_order_id(response: dict) -> str:
    if response.get("order_id"):
        return str(response["order_id"])
    try:
        statuses = response["response"]["data"]["statuses"]
        status = statuses[0]
        if "filled" in status:
            return str(status["filled"].get("oid", ""))
        if "resting" in status:
            return str(status["resting"].get("oid", ""))
    except (KeyError, IndexError, TypeError):
        pass
    return ""


def create_execution_intent(
    session: Session,
    *,
    account: AgentTradingAccount,
    idempotency_key: str,
    row: dict,
    policy: dict,
    reduce_only: bool,
    executor=None,
) -> ExecutionIntent:
    existing = session.exec(select(ExecutionIntent).where(
        ExecutionIntent.account_id == account.id,
        ExecutionIntent.idempotency_key == idempotency_key,
    )).first()
    if existing:
        return existing

    # Account limits can only tighten, never loosen, the caller policy.
    policy = dict(policy)
    policy["max_leverage"] = min(policy["max_leverage"], account.max_leverage)
    plan = build_agent_plan(row, policy)
    notional = plan["sizing"]["proposed_notional_usd"]
    extra_blockers = []
    if notional > account.max_notional_usd:
        extra_blockers.append("account_notional_limit")
    latest_rec = session.exec(select(PositionReconciliation).where(
        PositionReconciliation.account_id == account.id
    ).order_by(PositionReconciliation.timestamp.desc())).first()
    pending = session.exec(select(ExecutionIntent).where(
        ExecutionIntent.account_id == account.id,
        ExecutionIntent.status.in_(["created", "submitted", "open", "partially_filled"]),
    )).all()
    reserved_notional = sum(item.notional_usd for item in pending)
    current_exposure = max(latest_rec.total_notional_usd if latest_rec else 0.0, reserved_notional)
    if not reduce_only and current_exposure + notional > account.max_notional_usd:
        extra_blockers.append("portfolio_notional_limit")
    if account.status != "active":
        extra_blockers.append("account_not_active")
    if account.kill_switch:
        extra_blockers.append("kill_switch_enabled")

    preview = plan["preview"]
    intent = ExecutionIntent(
        account_id=account.id, idempotency_key=idempotency_key,
        plan_id=plan["plan_id"], market_id=row["market_id"], coin=row["base_asset"],
        side=plan["side"], notional_usd=notional, base_size=preview["base_size"],
        limit_price=preview["estimated_entry_price"] or preview["reference_price"],
        leverage=policy["requested_leverage"], reduce_only=reduce_only,
    )
    if not plan["approved"] or extra_blockers:
        intent.status = "rejected"
        intent.error = "; ".join(plan["blocking_reasons"] + extra_blockers)
        session.add(intent)
        session.commit()
        session.refresh(intent)
        return intent

    if not settings.execution_enabled:
        intent.status = "blocked_execution_disabled"
        intent.error = "PURP_EXECUTION_ENABLED is false"
        session.add(intent)
        session.commit()
        session.refresh(intent)
        return intent

    session.add(intent)
    session.commit()
    session.refresh(intent)
    try:
        selected = executor
        if selected is None:
            selected = HyperliquidExecutor() if account.venue_slug == "hyperliquid" else LighterExecutor()
        response = selected.submit_ioc(account, intent)
        intent.response_json = json.dumps(response, separators=(",", ":"), default=str)
        intent.venue_order_id = _extract_order_id(response)
        intent.status = "submitted" if response.get("status") == "ok" else "venue_rejected"
        if intent.status == "venue_rejected":
            intent.error = str(response.get("response") or response)
    except Exception as exc:  # noqa: BLE001
        intent.status = "submit_failed"
        intent.error = f"{type(exc).__name__}: {exc}"
    intent.updated_at = datetime.now(timezone.utc)
    session.add(intent)
    session.commit()
    session.refresh(intent)
    return intent


_TERMINAL_REJECTIONS = {
    "canceled", "rejected", "marginCanceled", "vaultWithdrawalCanceled",
    "openInterestCapCanceled", "selfTradeCanceled", "reduceOnlyCanceled",
    "siblingFilledCanceled", "delistedCanceled", "liquidatedCanceled",
    "scheduledCancel", "tickRejected", "minTradeNtlRejected", "perpMarginRejected",
    "reduceOnlyRejected", "badAloPxRejected", "iocCancelRejected", "badTriggerPxRejected",
    "marketOrderNoLiquidityRejected", "positionIncreaseAtOpenInterestCapRejected",
    "positionFlipAtOpenInterestCapRejected", "tooAggressiveAtOpenInterestCapRejected",
    "openInterestIncreaseRejected", "insufficientSpotBalanceRejected", "oracleRejected",
    "perpMaxPositionRejected",
}


async def sync_hyperliquid_intent(session: Session, intent: ExecutionIntent, adapter) -> ExecutionIntent:
    if not intent.venue_order_id:
        return intent
    account = session.get(AgentTradingAccount, intent.account_id)
    if account is None or account.venue_slug != "hyperliquid":
        return intent
    start_ms = int(intent.created_at.timestamp() * 1000) - 60_000
    lifecycle = await adapter.fetch_order_lifecycle(account.owner_address, intent.venue_order_id, start_ms)
    for item in lifecycle["fills"]:
        exists = session.exec(select(ExecutionFill).where(
            ExecutionFill.account_id == account.id,
            ExecutionFill.venue_fill_id == item["venue_fill_id"],
        )).first()
        if exists:
            continue
        session.add(ExecutionFill(
            intent_id=intent.id, account_id=account.id,
            venue_fill_id=item["venue_fill_id"], venue_order_id=item["venue_order_id"],
            coin=item["coin"], side=item["side"], size=item["size"], price=item["price"],
            fee_usd=item["fee_usd"], realized_pnl_usd=item["realized_pnl_usd"],
            timestamp=item["timestamp"], raw_json=json.dumps(item["raw"], separators=(",", ":"), default=str),
        ))
    session.flush()
    fills = session.exec(select(ExecutionFill).where(ExecutionFill.intent_id == intent.id)).all()
    intent.filled_size = sum(fill.size for fill in fills)
    intent.fees_usd = sum(fill.fee_usd for fill in fills)
    intent.average_fill_price = (
        sum(fill.size * fill.price for fill in fills) / intent.filled_size if intent.filled_size else None
    )
    venue_status = lifecycle["status"]
    if venue_status == "filled":
        intent.status = "filled"
    elif venue_status == "open":
        intent.status = "partially_filled" if intent.filled_size else "open"
    elif venue_status in _TERMINAL_REJECTIONS:
        intent.status = "partially_filled_canceled" if intent.filled_size else "canceled"
        intent.error = venue_status
    intent.response_json = json.dumps(lifecycle["raw_status"], separators=(",", ":"), default=str)
    intent.last_synced_at = datetime.now(timezone.utc)
    intent.updated_at = intent.last_synced_at
    session.add(intent)
    session.commit()
    session.refresh(intent)
    return intent


async def fetch_lighter_lifecycle(account: AgentTradingAccount, intent: ExecutionIntent) -> dict:
    """Read an authenticated Lighter order and its trades through the official SDK."""
    secret = os.getenv(account.key_ref)
    if not secret or account.venue_account_index is None or account.venue_api_key_index is None:
        raise ExecutionUnavailable("Lighter execution credentials are not configured")
    try:
        import lighter
    except ImportError as exc:
        raise ExecutionUnavailable("install requirements-execution.txt to enable Lighter sync") from exc
    base_url = (
        "https://mainnet.zklighter.elliot.ai" if settings.execution_network == "mainnet"
        else "https://testnet.zklighter.elliot.ai"
    )
    signer = lighter.SignerClient(
        url=base_url, api_private_keys={account.venue_api_key_index: secret},
        account_index=account.venue_account_index,
    )
    api_client = lighter.ApiClient(configuration=lighter.Configuration(host=base_url))
    try:
        auth, error = signer.create_auth_token_with_expiry(api_key_index=account.venue_api_key_index)
        if error:
            raise ExecutionUnavailable(f"Lighter auth token failed: {error}")
        order_api = lighter.OrderApi(api_client)
        active = await order_api.account_active_orders(
            authorization=auth, account_index=account.venue_account_index, market_type="perp"
        )
        orders = list(active.orders)
        if not any(str(item.client_order_index) == intent.venue_order_id for item in orders):
            inactive = await order_api.account_inactive_orders(
                authorization=auth, account_index=account.venue_account_index,
                limit=100, market_type="perp",
            )
            orders.extend(inactive.orders)
        order = next((item for item in orders if str(item.client_order_index) == intent.venue_order_id), None)
        if order is None:
            return {"status": "unknown", "fills": [], "raw_status": {"status": "unknown"}}
        trades_response = await order_api.trades(
            sort_by="timestamp", sort_dir="desc", limit=100, authorization=auth,
            account_index=account.venue_account_index, order_index=order.order_index,
            market_type="perp",
        )
        fills = []
        for trade in trades_response.trades:
            is_ask = trade.ask_account_id == account.venue_account_index
            fee_units = trade.maker_fee if trade.is_maker_ask == is_ask else trade.taker_fee
            fills.append({
                "venue_fill_id": str(trade.trade_id_str), "venue_order_id": intent.venue_order_id,
                "coin": intent.coin, "side": "short" if is_ask else "long",
                "size": float(trade.size), "price": float(trade.price),
                "fee_usd": float(fee_units or 0) / 1_000_000,
                "realized_pnl_usd": float(trade.ask_account_pnl if is_ask else trade.bid_account_pnl),
                "timestamp": datetime.fromtimestamp(trade.timestamp / 1000, tz=timezone.utc),
                "raw": trade.model_dump(),
            })
        return {"status": str(order.status).lower(), "fills": fills, "raw_status": order.model_dump()}
    finally:
        await signer.close()
        await api_client.close()


async def sync_lighter_intent(session: Session, intent: ExecutionIntent) -> ExecutionIntent:
    account = session.get(AgentTradingAccount, intent.account_id)
    if account is None or account.venue_slug != "lighter":
        return intent
    lifecycle = await fetch_lighter_lifecycle(account, intent)
    for item in lifecycle["fills"]:
        exists = session.exec(select(ExecutionFill).where(
            ExecutionFill.account_id == account.id,
            ExecutionFill.venue_fill_id == item["venue_fill_id"],
        )).first()
        if not exists:
            session.add(ExecutionFill(
                intent_id=intent.id, account_id=account.id, venue_fill_id=item["venue_fill_id"],
                venue_order_id=item["venue_order_id"], coin=item["coin"], side=item["side"],
                size=item["size"], price=item["price"], fee_usd=item["fee_usd"],
                realized_pnl_usd=item["realized_pnl_usd"], timestamp=item["timestamp"],
                raw_json=json.dumps(item["raw"], separators=(",", ":"), default=str),
            ))
    session.flush()
    fills = session.exec(select(ExecutionFill).where(ExecutionFill.intent_id == intent.id)).all()
    intent.filled_size = sum(fill.size for fill in fills)
    intent.fees_usd = sum(fill.fee_usd for fill in fills)
    intent.average_fill_price = sum(f.size * f.price for f in fills) / intent.filled_size if intent.filled_size else None
    status = lifecycle["status"]
    if "fill" in status and not any(word in status for word in ("partial", "open")):
        intent.status = "filled"
    elif "open" in status or "pending" in status:
        intent.status = "partially_filled" if intent.filled_size else "open"
    elif status != "unknown":
        intent.status = "partially_filled_canceled" if intent.filled_size else "canceled"
        intent.error = status
    intent.response_json = json.dumps(lifecycle["raw_status"], separators=(",", ":"), default=str)
    intent.last_synced_at = datetime.now(timezone.utc)
    intent.updated_at = intent.last_synced_at
    session.add(intent)
    session.commit()
    session.refresh(intent)
    return intent
