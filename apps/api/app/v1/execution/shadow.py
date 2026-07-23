"""The shadow execution adapter: the same pricing, none of the consequences.

A shadow vault answers one question -- "what would this agent have done, and
at what price?" -- for an agent whose decisions are being mirrored alongside a
real book. It must therefore price *identically* to paper: a shadow record
priced more kindly than the paper simulator would be evidence of nothing.

What it must never do is move anything that feeds a public number. Shadow
orders and shadow fills are a record; they are not a track record. The vault's
simulated collateral and its positions belong to the paper simulator alone, so
this class inherits the entire pricing path and overrides exactly one method --
settlement -- to do nothing at all.

Keeping the difference to a single override is the point. "Shadow moves no
money" is then a claim about one method that the suite can check by snapshot,
rather than a claim about a whole class that has to be re-audited every time
the paper path changes.
"""
from __future__ import annotations

from sqlmodel import Session

from ..models import Vault
from .paper import PaperExecutionAdapter, _invalid


class ShadowExecutionAdapter(PaperExecutionAdapter):
    """Paper's pricing, writing orders and fills and nothing else."""

    execution_mode = "shadow"
    # Named rather than empty because ``ck_order_shadow_names_its_venue``
    # requires a shadow order to say which book it shadows. A deployment that
    # mirrors a specific venue passes that venue's name to the constructor.
    default_venue = "shadow"
    # A shadow vault settles nothing, so it holds no position rows to read.
    holds_positions = False

    def __init__(self, session: Session, vault: Vault, *, venue: str | None = None) -> None:
        super().__init__(session, vault, venue=venue)
        if not self.venue:
            # The database would refuse the order later; refusing at
            # construction means the failure names the adapter, not a row.
            raise _invalid("a shadow adapter must name the venue it shadows")

    def _settle(self, order, *, direction, quote, book) -> None:
        """Deliberately nothing.

        A shadow fill is priced, recorded and then dropped on the floor as far
        as money is concerned. Overriding the method rather than guarding
        inside it means there is no branch anyone can invert by accident: the
        code that touches ``vaults.cash_balance`` and ``positions`` is simply
        not reachable from this class.
        """
        return None
