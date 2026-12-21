"""Tests for the strategy-profile overlay in the config loader.

A profile has to be selectable by config alone, must not silently mutate the base
config, and must never remove a risk gate. These tests pin all three.
"""
from __future__ import annotations

import pytest

from apex3.config import available_profiles, load_config

SHIPPED_PROFILES = ["low_frequency", "size_per_trade", "cost_aware"]


def test_base_config_is_unchanged_by_the_profile_machinery():
    config = load_config(profile="base")
    assert config.profile == ""
    assert len(config.watchlist.symbols) == 17
    assert config.risk.max_concurrent_positions == 2
    assert config.stops.target_r == 2.0
    assert config.schedule.entry_cutoff == "13:00"
    assert "profiles" not in config.raw_dict


def test_every_shipped_profile_is_listed():
    names = available_profiles()
    assert names[0] == "base"
    for name in SHIPPED_PROFILES:
        assert name in names


def test_unknown_profile_is_rejected_by_name():
    with pytest.raises(ValueError) as excinfo:
        load_config(profile="does_not_exist")
    assert "does_not_exist" in str(excinfo.value)
    assert "low_frequency" in str(excinfo.value)


def test_low_frequency_profile_trades_fewer_bigger_slower():
    config = load_config(profile="low_frequency")

    assert config.profile == "low_frequency"
    assert len(config.watchlist.symbols) == 6
    assert config.risk.max_concurrent_positions == 1
    assert config.stops.target_r == 3.0
    assert config.stops.initial_atr_multiplier == 2.0
    assert config.schedule.entry_start == "09:45"
    assert config.schedule.entry_cutoff == "12:00"
    assert config.regime.min_adx == 21.0
    assert config.signal.min_stop_distance_pct == pytest.approx(0.010)


def test_size_per_trade_profile_raises_risk_and_cuts_slots():
    config = load_config(profile="size_per_trade")

    assert config.risk.max_concurrent_positions == 1
    assert config.risk.risk_per_trade_pct == pytest.approx(3.0)
    assert config.stops.target_r == 2.5
    # The signal itself is untouched: same universe, same gates.
    assert len(config.watchlist.symbols) == 17
    assert config.signal.min_relative_volume == pytest.approx(1.7)


def test_cost_aware_profile_sets_the_midday_pause_and_raises_the_volatility_floor():
    config = load_config(profile="cost_aware")

    assert config.schedule.midday_pause_start == "11:30"
    assert config.schedule.midday_pause_end == "13:00"
    assert config.schedule.is_midday_pause(__import__("datetime").time(12, 0)) is True
    assert config.signal.min_atr_pct == pytest.approx(0.0035)
    assert config.signal.max_spread_bps == pytest.approx(2.5)


@pytest.mark.parametrize("profile", SHIPPED_PROFILES)
def test_profiles_keep_every_risk_gate(profile):
    config = load_config(profile=profile)

    assert config.risk.risk_per_trade_pct > 0
    assert config.risk.max_combined_open_risk_pct > 0
    assert config.risk.daily_loss_limit_pct > 0
    assert config.risk.max_concurrent_positions >= 1
    assert config.stops.target_r >= 2.0
    assert config.signal.min_stop_distance_pct > 0
    assert config.signal.max_stop_distance_pct > config.signal.min_stop_distance_pct
    assert config.costs.slippage_per_side_pct == pytest.approx(0.05), "costs must not be softened by a profile"
    assert config.benchmarks.min_trades_per_month > 0


def test_profile_can_be_selected_from_the_config_file_itself(tmp_path):
    source = load_config.__globals__["Path"](__file__).resolve().parents[1] / "config.yaml"
    text = source.read_text(encoding="utf-8").replace('profile: ""', 'profile: "cost_aware"', 1)
    target = tmp_path / "config.yaml"
    target.write_text(text, encoding="utf-8")

    config = load_config(str(target))

    assert config.profile == "cost_aware"
    assert config.schedule.midday_pause_start == "11:30"


def test_an_explicit_argument_wins_over_the_file_key(tmp_path):
    source = load_config.__globals__["Path"](__file__).resolve().parents[1] / "config.yaml"
    text = source.read_text(encoding="utf-8").replace('profile: ""', 'profile: "cost_aware"', 1)
    target = tmp_path / "config.yaml"
    target.write_text(text, encoding="utf-8")

    config = load_config(str(target), profile="low_frequency")

    assert config.profile == "low_frequency"
    assert config.schedule.entry_cutoff == "12:00"
