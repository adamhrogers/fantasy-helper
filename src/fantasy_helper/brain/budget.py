"""The spending limit for one run (ADR 0040).

Before each attempt the gateway reserves the most that attempt could cost. When the attempt
ends, the reservation is replaced by what it really cost, or kept in full when usage is unknown.

`already_spent` is what earlier runs of the same report date have cost (the attempt log, ADR
0047): it counts against the limit from the start, so a rerun can't spend the limit again.
"""

from decimal import Decimal


class Budget:
    def __init__(self, limit_usd: Decimal, *, already_spent: Decimal = Decimal(0)) -> None:
        if limit_usd <= 0:
            raise ValueError("the spending limit must be more than zero")
        if already_spent < 0:
            raise ValueError("earlier spending can't be less than zero")
        self.limit = limit_usd
        self._spent = already_spent
        self._reserved = Decimal(0)

    @property
    def spent(self) -> Decimal:
        """Settled cost of finished attempts, earlier runs' included. Includes full reservations
        kept for attempts whose usage was unknown."""
        return self._spent

    @property
    def committed(self) -> Decimal:
        return self._spent + self._reserved

    def can_reserve(self, amount: Decimal) -> bool:
        return self.committed + amount <= self.limit

    def reserve(self, amount: Decimal) -> None:
        if not self.can_reserve(amount):
            raise ValueError("reservation would go over the spending limit")
        self._reserved += amount

    def settle(self, reserved: Decimal, actual: Decimal) -> None:
        """Replace a reservation with the real cost (which may exceed it if the API reported
        more than the worst case; the gateway then discards the answer and stops all calls)."""
        self._reserved -= reserved
        self._spent += actual
