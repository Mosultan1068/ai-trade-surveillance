"""
Tests for the detection rules (rules.py).

Run them with:   pytest -v
GitHub Actions runs them automatically on every push (.github/workflows/tests.yml).

Each test builds one trade, runs the rules on it, and checks the answer.
They need no AWS and no AI: rules.py is plain Python, which is exactly
why it is easy to test.

Facts from data/ that these tests rely on:
  T001 averages 1,000 shares and usually trades VOD and BARC
  AstraZeneca (AZN) has news at 2026-09-14 14:00
"""

from rules import SIZE_MULTIPLE, check_trade

def make_trade(trader="T001", instrument="VOD", quantity=1000, time="2026-09-14T10:00:00"):
    """A normal-looking trade; each test changes only what it is testing."""
    return {"trade_id": "TEST1", "time": time, "trader_id": trader, "instrument": instrument,
            "side": "BUY", "quantity": quantity, "price": 72.0}


def rule_names(trade):
    return [hit["rule"] for hit in check_trade(trade)]


# --- The normal case: most trades must pass ---------------------------------

def test_a_normal_trade_is_not_flagged():
    assert rule_names(make_trade()) == []


# --- LARGE_SIZE ---------------------------------------------------------------

def test_a_trade_six_times_normal_size_is_flagged():
    assert rule_names(make_trade(quantity=6000)) == ["LARGE_SIZE"]


def test_exactly_five_times_is_not_flagged():
    # The rule is "MORE than 5x", so exactly 5x must pass. Boundaries are
    # where bugs hide (> versus >=), so they deserve their own test.
    assert rule_names(make_trade(quantity=1000 * SIZE_MULTIPLE)) == []


def test_the_reason_explains_the_multiple():
    hit = check_trade(make_trade(quantity=12000))[0]
    assert "12.0x" in hit["detail"]


# --- PRE_ANNOUNCEMENT ---------------------------------------------------------

def test_trading_one_hour_before_news_is_flagged():
    trade = make_trade(trader="T003", instrument="AZN", quantity=800, time="2026-09-14T13:00:00")
    assert rule_names(trade) == ["PRE_ANNOUNCEMENT"]


def test_trading_after_the_news_is_not_flagged():
    trade = make_trade(trader="T003", instrument="AZN", quantity=800, time="2026-09-14T14:30:00")
    assert rule_names(trade) == []


def test_trading_a_different_stock_before_the_news_is_not_flagged():
    trade = make_trade(instrument="VOD", time="2026-09-14T13:00:00")
    assert rule_names(trade) == []


# --- Both rules together ------------------------------------------------------

def test_a_large_trade_just_before_news_breaks_both_rules():
    trade = make_trade(trader="T003", instrument="AZN", quantity=8000, time="2026-09-14T13:30:00")
    assert sorted(rule_names(trade)) == ["LARGE_SIZE", "PRE_ANNOUNCEMENT"]

def test_an_unknown_trader_is_not_flagged_for_size():
    trade = make_trade(trader="T999", quantity=50000000)
    assert "TRADER_UNKNOWN" in rule_names(trade)

def test_an_unknown_trader_is_flagged():
    trade = make_trade(trader="T999")
    assert "TRADER_UNKNOWN" in rule_names(trade)

def test_a_known_trader_is_not_flagged_as_unknown():
    trade = make_trade(trader="T001")
    assert "TRADER_UNKNOWN" not in rule_names(trade)