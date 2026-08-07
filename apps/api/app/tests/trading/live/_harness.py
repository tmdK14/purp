"""Shared test harness for the /v1/live surface.

Builds a FastAPI app mounting a live router with the session + wallet-principal
dependencies overridden, and seeds an owner User + StrategyAgent + LiveAgent +
ownership/subaccount bindings so authorization resolves through the real bindings.
"""
from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, FastAPI
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

import app.trading.models  # noqa: F401  registers tables + immutability guard
import app.v1.models  # noqa: F401
from app.database import get_session
from app.models import StrategyAgent
from app.services.auth import Principal, require_wallet_principal
from app.trading.models.live_agent import LiveAgent
from app.v1.live.authz import bind_owner, bind_subaccount
from app.v1.models import User

NOW = datetime(2026, 8, 1, tzinfo=timezone.utc)


class Harness:
    def __init__(self, router: APIRouter):
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        SQLModel.metadata.create_all(self.engine)
        self.session = Session(self.engine)
        self.router = router
        self._address = "0xowner"

    # --- seeding -------------------------------------------------------- #
    def seed_user(self, *, address: str) -> int:
        u = User(wallet_address=address.lower(), display_name="t")
        self.session.add(u)
        self.session.commit()
        self.session.refresh(u)
        return u.id

    def seed_agent(
        self, *, owner_user_id: int, owner_address: str, environment: str = "mainnet",
        state: str = "DRAFT", subaccount_index: int | None = None,
    ) -> int:
        sa = StrategyAgent(owner_address=owner_address.lower(), owner_user_id=owner_user_id,
                           name="A", owner_wallet_address=owner_address.lower())
        self.session.add(sa)
        self.session.commit()
        self.session.refresh(sa)
        la = LiveAgent(agent_id=sa.id, environment=environment, state=state,
                       venue_account_index=subaccount_index)
        self.session.add(la)
        self.session.commit()
        self.session.refresh(la)
        bind_owner(self.session, live_agent_id=la.id, owner_user_id=owner_user_id,
                   evidence="test", now=NOW)
        if subaccount_index is not None:
            bind_subaccount(self.session, live_agent_id=la.id, environment=environment,
                            subaccount_index=subaccount_index, evidence="test", now=NOW)
        return la.id

    # --- app ------------------------------------------------------------ #
    def client(self, *, as_address: str):
        from fastapi.testclient import TestClient

        app = FastAPI()
        app.include_router(self.router)

        def _session_override():
            yield self.session

        def _principal_override():
            return Principal(address=as_address.lower(), scopes=frozenset({"*"}), session_id=1)

        app.dependency_overrides[get_session] = _session_override
        app.dependency_overrides[require_wallet_principal] = _principal_override
        return TestClient(app, raise_server_exceptions=True)
