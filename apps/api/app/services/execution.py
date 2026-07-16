"""Default-off execution adapter and idempotent intent orchestration."""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone

from sqlmodel import Session, select

from ..config import settings
from ..models import AgentTradingAccount, ExecutionIntent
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
            try:
                tx, tx_hash, err = await client.create_order(
                    market_index=int(market["market_id"]),
                    client_order_index=int(time.time_ns() % (2**63 - 1)),
                    base_amount=base_amount,
                    price=price,
                    is_ask=intent.side == "short",
                    order_type=client.ORDER_TYPE_MARKET,
                    time_in_force=client.ORDER_TIME_IN_FORCE_IMMEDIATE_OR_CANCEL,
                    reduce_only=intent.reduce_only,
                    order_expiry=client.DEFAULT_IOC_EXPIRY,
                    api_key_index=account.venue_api_key_index,
                )
                if err:
                    return {"status": "error", "error": str(err)}
                return {"status": "ok", "tx": tx, "tx_hash": str(tx_hash)}
            finally:
                close = getattr(client, "close", None)
                if close:
                    result = close()
                    if hasattr(result, "__await__"):
                        await result

        return asyncio.run(send())


def _extract_order_id(response: dict) -> str:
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
