"""Tests for scripts/sweep_profiles.py - the sweep's selection rule and metrics.

The rule is the part that decides what the report claims, so it is tested directly rather
than inferred from a run: train-only selection, validation scored once, constraints
enforced, unstable configurations named as unstable.
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "sweep_profiles.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("sweep_profiles", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["sweep_profiles"] = module
    spec.loader.exec_module(module)
    return module


def _metrics(return_pct=10.0, dd=5.0, trades=30, months=6.0, capital=25000.0, net_per_trade=80.0):
    module = _load_module()
    m = module.Metrics(capital=capital, months=months, trades=trades)
    m.net = net_per_trade * trades
    m.gross = m.net * 1.2
    m.charges = m.gross - m.net
    m.wins = int(trades * 0.6)
    m.profit_factor = 1.8
    m.max_drawdown_pct = dd
    m.best_trade_net = m.net * 0.2 if m.net else 0.0
    # keep return_pct consistent with the requested value
    if return_pct is not None:
        m.net = capital * return_pct / 100.0
        m.best_trade_net = m.net * 0.2 if m.net else 0.0
    return m


def test_metrics_from_trades_computes_net_drawdown_and_concentration():
    module = _load_module()
    trades = [
        {"date": "2026-01-05", "entry_time": "09:40", "net_pnl": 300.0, "gross_pnl": 320.0, "charges": {"total_charges": 20.0}},
        {"date": "2026-01-06", "entry_time": "10:00", "net_pnl": -100.0, "gross_pnl": -80.0, "charges": {"total_charges": 20.0}},
        {"date": "2026-01-07", "entry_time": "09:50", "net_pnl": 100.0, "gross_pnl": 120.0, "charges": {"total_charges": 20.0}},
    ]

    m = module.metrics_from_trades(trades, capital=25000.0, months=3.0)

    assert m.trades == 3
    assert m.net == pytest.approx(300.0)
    assert m.charges == pytest.approx(60.0)
    assert m.net_per_trade == pytest.approx(100.0)
    assert m.trades_per_month == pytest.approx(1.0)
    assert m.max_drawdown_pct == pytest.approx(100.0 / 25300.0 * 100.0, rel=1e-6)
    assert m.best_trade_share_pct == pytest.approx(100.0)


def test_constraints_name_every_failure():
    module = _load_module()
    constraints = module.Constraints(max_drawdown_pct=10.0, min_trades_per_month=4.0)

    good = _metrics(return_pct=5.0, dd=2.0, trades=40, months=6.0, net_per_trade=50.0)
    assert constraints.broken(good) == []

    deep_drawdown = _metrics(dd=25.0)
    assert any("drawdown" in reason for reason in constraints.broken(deep_drawdown))

    too_few = _metrics(trades=4, months=6.0, net_per_trade=50.0)
    assert any("trades/month" in reason for reason in constraints.broken(too_few))

    losing = _metrics(return_pct=None, net_per_trade=-10.0)
    assert any("net/trade" in reason for reason in constraints.broken(losing))


def test_selection_uses_train_to_carry_and_validation_to_choose():
    module = _load_module()
    constraints = module.Constraints(max_drawdown_pct=10.0, min_trades_per_month=4.0)

    a = module.Variant("a", "x", {})
    a.train = _metrics(return_pct=30.0, dd=2.0)
    a.validation = _metrics(return_pct=1.0, dd=2.0)

    b = module.Variant("b", "x", {})
    b.train = _metrics(return_pct=20.0, dd=2.0)
    b.validation = _metrics(return_pct=15.0, dd=2.0)

    winner, note = module.select_winner([a, b], constraints, carry=2)

    assert winner is b, "the higher train return must not win on its own; validation decides"
    assert "carried the top" in note


def test_a_rule_breaker_does_not_win_on_a_bigger_return():
    module = _load_module()
    constraints = module.Constraints(max_drawdown_pct=10.0, min_trades_per_month=4.0)

    reckless = module.Variant("reckless", "x", {})
    reckless.train = _metrics(return_pct=40.0, dd=2.0)
    reckless.validation = _metrics(return_pct=60.0, dd=35.0)  # breaks the drawdown limit

    careful = module.Variant("careful", "x", {})
    careful.train = _metrics(return_pct=10.0, dd=2.0)
    careful.validation = _metrics(return_pct=8.0, dd=3.0)

    winner, _ = module.select_winner([reckless, careful], constraints, carry=2)

    assert winner is careful


def test_when_nothing_meets_the_constraints_the_least_broken_is_named():
    module = _load_module()
    constraints = module.Constraints(max_drawdown_pct=10.0, min_trades_per_month=4.0)

    one_break = module.Variant("one_break", "x", {})
    one_break.train = _metrics(return_pct=10.0, dd=2.0)
    one_break.validation = _metrics(return_pct=12.0, dd=12.0)

    two_breaks = module.Variant("two_breaks", "x", {})
    two_breaks.train = _metrics(return_pct=9.0, dd=2.0)
    two_breaks.validation = _metrics(return_pct=5.0, dd=20.0, net_per_trade=-5.0)

    winner, note = module.select_winner([one_break, two_breaks], constraints, carry=2)

    assert winner is one_break
    assert "no variant met all three constraints on validation" in note
    assert len(constraints.broken(winner.validation)) == 1


def test_stability_label_names_each_window_that_fails():
    module = _load_module()
    train = _metrics(return_pct=10.0)
    validation = _metrics(return_pct=-2.0)
    test = _metrics(return_pct=4.0)

    label, reasons = module.stability_label(train, validation, test)

    assert label == "UNSTABLE"
    assert any("validation" in reason for reason in reasons)

    ok_label, ok_reasons = module.stability_label(train, _metrics(return_pct=3.0), test)
    assert ok_label == "stable"
    assert ok_reasons == []


def test_grid_is_bounded_deterministic_and_named():
    module = _load_module()
    grid = module.build_grid()

    assert grid[0].variant_id == "base"
    assert len(grid) == len({v.variant_id for v in grid}), "variant ids must be unique"
    assert len(grid) <= 20, "the staged grid stays bounded"
    assert all(v.overrides for v in grid[1:]), "every non-base variant must change something"


def test_compounding_flag_is_accepted_and_reported():
    import pandas as pd

    module = _load_module()
    from backtest_engine import run_backtest

    frame = pd.DataFrame(
        [
            {
                "Datetime": f"2026-01-{day:02d} 09:{minute:02d}:00",
                "Open": 100.0,
                "High": 101.0,
                "Low": 99.0,
                "Close": 100.5,
                "Volume": 1000,
            }
            for day in (5, 6, 7)
            for minute in (15, 20, 25)
        ]
    )
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        frame.to_csv(Path(tmp) / "NSEI.csv", index=False)
        frame.to_csv(Path(tmp) / "TRENT.csv", index=False)
        compounded = run_backtest(["TRENT"], data_dir=tmp, start_date=__import__("datetime").date(2026, 1, 5),
                                  end_date=__import__("datetime").date(2026, 1, 7), quiet=True, compound=True)
        fixed = run_backtest(["TRENT"], data_dir=tmp, start_date=__import__("datetime").date(2026, 1, 5),
                             end_date=__import__("datetime").date(2026, 1, 7), quiet=True, compound=False)

    assert compounded["compound"] is True
    assert fixed["compound"] is False
    assert module is not None
