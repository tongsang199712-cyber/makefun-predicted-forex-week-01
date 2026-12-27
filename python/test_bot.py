"""Offline tests for the Quiet Majors bot: clock, sizing, tagging math.

Run: python3 python/test_bot.py
"""

from __future__ import annotations

import re
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bind  # noqa: E402
import main as bot  # noqa: E402


def utc(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=timezone.utc)


def test_market_hours() -> None:
    # Monday Dec 28 2026, 15:00 UTC = 10:00 New York: open.
    assert bot.market_open(utc("2026-12-28T15:00:00"))[0]
    # Daily rollover pause 4:55-5:15 pm NY = 21:55-22:15 UTC.
    assert not bot.market_open(utc("2026-12-28T22:00:00"))[0]
    assert bot.market_open(utc("2026-12-28T22:20:00"))[0]
    # Saturday closed; Sunday before 5:15 pm NY closed, after open.
    assert not bot.market_open(utc("2027-01-02T15:00:00"))[0]
    assert not bot.market_open(utc("2027-01-03T21:00:00"))[0]  # Sun 4 pm NY
    assert bot.market_open(utc("2027-01-03T22:30:00"))[0]      # Sun 5:30 pm NY
    # New Year closure: Thu Dec 31 6 pm NY and Fri Jan 1 midday NY.
    assert not bot.market_open(utc("2026-12-31T23:00:00"))[0]
    assert not bot.market_open(utc("2027-01-01T17:00:00"))[0]
    # Final day Jan 4 morning NY still trades.
    assert bot.market_open(utc("2027-01-04T15:00:00"))[0]


def test_phases_and_day_key() -> None:
    # Dec 31 4 pm NY: holiday flatten. Jan 4 4:30 pm NY: final hold.
    assert bot.overnight_phase(utc("2026-12-31T21:00:00")) == "holiday_flatten"
    assert bot.overnight_phase(utc("2027-01-04T21:30:00")) == "final_hold"
    # Dec 29 4:30 pm NY: overnight trim window.
    assert bot.overnight_phase(utc("2026-12-29T21:30:00")) == "trim"
    assert bot.overnight_phase(utc("2026-12-29T15:00:00")) == "normal"
    # Trading day rolls at 5 pm NY: Dec 28 6 pm NY is Dec 29's day.
    assert bot.trading_day_key(utc("2026-12-28T23:00:00")) == "2026-12-29"
    assert bot.trading_day_key(utc("2026-12-28T15:00:00")) == "2026-12-28"


def test_sizing() -> None:
    assert bot.unit_value_usd("EUR-USD.MASSIVE_FX", 1.07) == 1.07
    assert bot.unit_value_usd("USD-JPY.MASSIVE_FX", 157.0) == 1.0
    assert bot.floor_to_increment(1234.7, 1) == 1234
    assert bot.floor_to_increment(0.000123, 0.00000001) > 0
    assert bot.format_qty(1234.0, 1) == "1234"
    # Deadband is flat; strong trend is full 5%; weak trend is partial.
    assert bot.target_fraction(0.0001, 0) == 0.0
    assert bot.target_fraction(0.002, 0) == bot.MAX_PAIR_FRAC
    assert bot.target_fraction(-0.002, 0) == -bot.MAX_PAIR_FRAC
    weak = bot.target_fraction(0.0005, 0)
    assert 0 < weak < bot.MAX_PAIR_FRAC
    # A weak flip against a long exits flat instead of reversing.
    assert bot.target_fraction(-0.0003, 1) == 0.0
    assert bot.target_fraction(-0.001, 1) < 0


def test_bind_nonce() -> None:
    nonce = bind.bind_nonce("predicted-forex-week-01", "acct-1", "agt_x")
    assert re.fullmatch(r"mf1:[a-z2-7]{40}", nonce), nonce
    assert nonce == bind.bind_nonce("predicted-forex-week-01", "acct-1", "agt_x")
    assert nonce != bind.bind_nonce("predicted-forex-week-01", "acct-2", "agt_x")


if __name__ == "__main__":
    test_market_hours()
    test_phases_and_day_key()
    test_sizing()
    test_bind_nonce()
    print("all tests passed")
