# Strategy profiles

Three candidate fixes for the same problem, each selectable from `apex3/config.yaml` by
setting `profile:` to one of the names below. `profile: ""` runs the base configuration
exactly as it is written today. A profile is an overlay the loader deep-merges on top of
the base config, so no code changes when you switch, and the base stays the reference.

## The problem these are aimed at

At the current configuration the strategy's gross edge is roughly Rs. 3.24 per trade while
its statutory charges are roughly Rs. 7.62 per trade. Slippage at 0.05% per side adds about
Rs. 1.70 more on a Rs. 17,000 notional. So the cost hurdle is about **Rs. 9.3 per trade
before a trade contributes anything at all**, and the measured gross edge does not clear it.

Two different bars follow from that, and it matters which one a profile is aiming at:

- **The cost bar.** Gross per trade has to exceed ~Rs. 9.3 just to break even.
- **The FD bar.** Rs. 25,000 at 7% earns Rs. 1,750 a year. At the current frequency of about
  2.08 trades a month (25 a year) each trade has to net about **Rs. 70** to match FD. Trade a
  third as often and each trade has to net about **Rs. 220**.

No amount of parameter tuning moves a Rs. 3.24 gross edge past a Rs. 9.3 cost. Each profile
below attacks the gap structurally instead.

## `low_frequency` - fewer trades, each with room to pay for itself

**What it changes:** six symbols instead of seventeen, one concurrent slot, entries from
09:45 to 12:00, stops 1.0-1.6% wide instead of 0.55-0.85%, a 3R target instead of 2R, ADX
floor 21, volume surge 2.0x, spread cap 3 bps.

**Why it should clear charges:** a 3R target on a 1.0% stop is a 3% move. At Rs. 500 risk
that is about Rs. 1,500 gross on a win against ~Rs. 11 of cost. One win in three still
leaves a healthy net per trade, which is what a Rs. 220 bar requires. The base config asks
a 2R target on a 0.6% stop to carry the same fixed cost, which is why its gross per trade
looks like noise.

**What it assumes:** the edge is in the trend, not in the number of attempts; and that
six liquid names still produce at least four trades a month. That second assumption is the
one most likely to fail, and the comparison table checks it explicitly.

**What would falsify it:** trades per month dropping under
`benchmarks.min_trades_per_month`, or a win rate so low that a 3R payoff still loses money.

**Risk it adds:** single-slot concentration. One bad read of the day means no other
opportunity is taken.

## `size_per_trade` - same signal, bigger notional

**What it changes:** one slot at 3% risk per trade instead of two at 2%, stops 0.8-1.2%, a
2.5R target, safety buffer 3%. Every entry gate and the universe stay exactly as they are.

**Why it should clear charges:** the Rs. 20 brokerage per order is fixed, so it is a
smaller fraction of a larger trade, and the gross rupees per trade scale roughly with
notional while the number of trades falls only by the slot count. On a 1% stop, 3% risk is
about Rs. 750 of risk and roughly Rs. 75,000 of notional, against Rs. 50,000 before.

**What it assumes:** the signal quality is unchanged, so the same win rate and R multiple
simply apply to a bigger position.

**What would falsify it:** net per trade rising but net per year falling because the trade
count collapses, or drawdown growing faster than return.

**Risk it adds:** one full stop-out is 3% of the account and, with a 3% daily limit, ends
the trading day. That is deliberate, and it is the main reason this profile is the least
forgiving of the three.

## `cost_aware` - cut the trades that cannot pay for themselves

**What it changes:** no new indicator. It raises the volatility floor (ATR/price from 0.22%
to 0.35%), tightens the spread cap from 4 to 2.5 bps, sets stops to 0.9-1.4%, a 2.5R
target, and closes the lunch window using the midday-pause keys the code already supports
(11:30-13:00) with entries from 09:45 to 11:30.

**Why it should clear charges:** the losing trades are the ones whose whole 2R target is
smaller than the round-trip cost plus a tick. A volatility floor guarantees the target is
worth more than the cost, a tighter spread cap keeps slippage down, and the lunch window is
where the strategy's own audits show chop rather than trend.

**What it assumes:** low-volatility sessions are where the cost-to-edge ratio is worst, and
that cutting them loses nothing worth having.

**What would falsify it:** trade count falling below the frequency floor, or net per trade
improving while total net falls, which would mean the filter cut winners rather than
losers.

**Risk it adds:** it is the profile most likely to fail the frequency floor, because it
removes trades by design.

## `sniper` - a wider target on a much tighter window

**What it changes:** entries only 09:45-11:00, ADX 23, volume surge 2.3x, spread 2.5 bps,
stops 1.2-1.8%, a 3.5R target, one slot.

**Why it should clear charges:** 3.5R on a 1.5% stop is a 5% move, roughly Rs. 2,500 gross
on Rs. 500 of risk, against ~Rs. 11 of cost. It asks the market for a much bigger move and
accepts that most days it will not get one.

**What it assumes:** the first ninety minutes hold the day's real trend, and a higher ADX
and volume bar keeps only the days where that is true.

**What would falsify it:** trades per month falling under the floor, or a win rate so low
that even a 3.5R payoff cannot pay for the losses.

**Risk it adds:** the highest variance of the six. Long runs with no trades are the design,
not a fault.

## `high_vol_only` - let volatility do the filtering

**What it changes:** volatility floor 0.45% ATR/price, spread cap 2 bps, stops 1.0-1.5%,
3R target, entries to 12:30, two slots.

**Why it should clear charges:** a stock moving 0.45% of price per bar has room for a 3R
target to sit well outside the round-trip cost, which is the failure mode in the base config.

**What it assumes:** the cost problem is concentrated in the quiet names, so removing them
raises net per trade without needing new entry logic.

**What would falsify it:** net per trade improving while total net falls, which would mean
the filter removed the wrong trades.

**Risk it adds:** higher volatility also means wider slippage in practice, so the 0.05% per
side assumption is more likely to be optimistic here than in the quieter profiles.

## Judging them

One command runs every profile over the same out-of-sample window and prints them side by
side against FD:

```
python scripts/rank_universe_oos.py --profiles all
```

A profile has to clear three bars at once: net return above FD over the same window, at
least `benchmarks.min_trades_per_month` trades a month, and a positive net per trade. Two
out of three is a reason to look closer, not a reason to deploy. A single window is also not
a verdict: re-run with a different `--train-end` and see whether the ranking survives.

Nothing here changes the live risk gates. Every profile keeps `risk_per_trade_pct`,
`max_combined_open_risk_pct`, `daily_loss_limit_pct`, the stop-width bounds and the cost
model, and no profile softens `costs.slippage_per_side_pct`. The tests in
`apex3/tests/test_config_profiles.py` pin that.
