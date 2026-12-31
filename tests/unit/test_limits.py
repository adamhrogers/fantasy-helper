"""The limit on how often one user can ask for a recalculation (ADR 0064)."""

from uuid import uuid4

from fantasy_helper.api.limits import PerUserLimit


def test_a_user_gets_so_many_calls_and_then_waits() -> None:
    now = 100.0
    limit = PerUserLimit(2, 60, clock=lambda: now)
    ana, ben = uuid4(), uuid4()
    assert [limit.allow(ana) for _ in range(3)] == [True, True, False]
    assert limit.allow(ben)
    now = 159.9
    assert not limit.allow(ana)
    now = 160.0  # the refused calls didn't count
    assert limit.allow(ana)
