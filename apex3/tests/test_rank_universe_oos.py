"""Tests for scripts/rank_universe_oos.py - the out-of-sample ranking harness.

These cover the parts that decide what the report claims: how the window is split,
how a per-symbol sample is labelled, and whether the two halves of the window
agree. The strategy run itself is the existing backtest engine, already tested.
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "rank_universe_oos.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("rank_universe_oos", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["rank_universe_oos"] = module
    spec.loader.exec_module(module)
    return module


def _trade(net: float, when: str) -> dict:
    return {"date": when, "net_pnl": net, "gross_pnl": net + 10.0, "charges": {"total_charges": 10.0}}


def test_trade_metrics_sums_net_gross_and_charges():
    module = _load_module()
    trades = [_trade(100.0, "2026-01-05"), _trade(-40.0, "2026-01-06"), _trade(10.0, "2026-01-07")]

    count, wins, gross, charges, net = module._trade_metrics(trades)

    assert count == 3
    assert wins == 2
    assert net == pytest.approx(70.0)
    assert charges == pytest.approx(30.0)
    assert gross == pytest.approx(100.0)


def test_expectancy_is_net_per_trade_and_empty_is_none():
    module = _load_module()
    assert module._expectancy([]) is None
    assert module._expectancy([_trade(90.0, "2026-01-05"), _trade(-30.0, "2026-01-06")]) == pytest.approx(30.0)


@pytest.mark.parametrize(
    "trades,label",
    [(0, "very thin"), (4, "very thin"), (10, "thin"), (29, "thin"), (30, "usable"), (75, "usable")],
)
def test_sample_label_never_calls_a_thin_sample_usable(trades, label):
    module = _load_module()
    result = module.SymbolResult(symbol="TRENT", trades=trades)
    assert result.sample_label == label


def test_halves_disagree_when_the_sign_flips():
    module = _load_module()
    flipped = module.SymbolResult(symbol="A", trades=20, net=100.0, first_half_expectancy=25.0, second_half_expectancy=-5.0)
    agreed = module.SymbolResult(symbol="B", trades=20, net=100.0, first_half_expectancy=5.0, second_half_expectancy=25.0)
    unknown = module.SymbolResult(symbol="C", trades=20, net=100.0)

    assert flipped.consistent is False
    assert agreed.consistent is True
    assert unknown.consistent is None


def test_missing_data_dir_is_an_error_not_a_traceback(tmp_path):
    module = _load_module()
    exit_code = module.main(["--data-dir", str(tmp_path / "nope")])
    assert exit_code == 1


def test_benchmark_frame_is_found_by_either_name(tmp_path):
    pandas = pytest.importorskip("pandas")
    module = _load_module()
    frame = pandas.DataFrame(
        {"Datetime": ["2026-01-05 09:15:00", "2026-01-05 09:20:00"], "Open": [1, 2], "High": [2, 3], "Low": [0.5, 1.5], "Close": [1.5, 2.5], "Volume": [10, 20]}
    )
    frame.to_csv(tmp_path / "NIFTY 50.csv", index=False)

    loaded, name = module._load_benchmark_frame(tmp_path, "NIFTY 50")

    assert name == "NIFTY 50.csv"
    assert len(loaded) == 2


def test_profile_result_math_and_frequency_floor():
    module = _load_module()
    result = module.ProfileResult(name="base", trades=10, net=1000.0, capital=25000.0, sessions=21, min_trades_per_month=4.0)

    assert result.return_pct == pytest.approx(4.0)
    assert result.trades_per_month == pytest.approx(10.0)
    assert result.expectancy == pytest.approx(100.0)
    assert result.meets_frequency_floor is True

    quiet = module.ProfileResult(name="x", trades=2, net=800.0, capital=25000.0, sessions=126, min_trades_per_month=4.0)
    assert quiet.meets_frequency_floor is False, "two trades in six months is not a result"


def test_profile_names_resolves_all_none_and_unknown():
    module = _load_module()

    all_names = module._profile_names("all", None)
    assert all_names[0] == ""
    for name in ("low_frequency", "size_per_trade", "cost_aware"):
        assert name in all_names

    assert module._profile_names("none", None) == [""]
    assert module._profile_names("base,cost_aware", None) == ["", "cost_aware"]
    with pytest.raises(SystemExit):
        module._profile_names("not_a_profile", None)


def _write_synthetic_data_dir(tmp_path, sessions=25):
    pandas = pytest.importorskip("pandas")
    from datetime import datetime, timedelta, time as dtime

    rows = []
    day = datetime(2026, 9, 1)
    written = 0
    while written < sessions:
        if day.weekday() < 5:
            t = datetime.combine(day.date(), dtime(9, 15))
            for _ in range(6):
                stamp = t.strftime("%Y-%m-%d %H:%M:%S")
                rows.append({"Datetime": stamp, "Open": 100.0, "High": 101.0, "Low": 99.0, "Close": 100.5, "Volume": 1000})
                t += timedelta(minutes=5)
            written += 1
        day += timedelta(days=1)
    frame = pandas.DataFrame(rows)
    frame.to_csv(tmp_path / "NSEI.csv", index=False)
    frame.to_csv(tmp_path / "TRENT.csv", index=False)


def test_end_to_end_table_compares_profiles_against_fd(tmp_path, monkeypatch, capsys):
    module = _load_module()
    pytest.importorskip("pandas")
    _write_synthetic_data_dir(tmp_path)

    fake_trades = [
        {"date": "2026-10-01", "net_pnl": 120.0, "gross_pnl": 130.0, "charges": {"total_charges": 10.0}},
        {"date": "2026-10-02", "net_pnl": 80.0, "gross_pnl": 90.0, "charges": {"total_charges": 10.0}},
    ]

    def fake_run_backtest(*_args, **_kwargs):
        return {"trades": fake_trades, "ending_capital": 25200.0}

    monkeypatch.setattr("backtest_engine.run_backtest", fake_run_backtest)
    out_path = tmp_path / "rank.json"

    exit_code = module.main(
        ["--data-dir", str(tmp_path), "--profiles", "base,cost_aware", "--capital", "25000", "--out", str(out_path)]
    )

    printed = capsys.readouterr().out
    assert exit_code == 0
    assert "Strategy profiles over the same window" in printed
    assert "base" in printed and "cost_aware" in printed
    assert "below FD" in printed or "beats FD" in printed
    assert out_path.exists()
    import json

    payload = json.loads(out_path.read_text())
    assert [p["name"] for p in payload["profiles"]] == ["base", "cost_aware"]
    assert payload["profiles"][0]["net"] == pytest.approx(200.0)
    assert payload["profiles"][0]["trades"] == 2
