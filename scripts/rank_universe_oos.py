#!/usr/bin/env python3
"""Rank the radar universe, and every strategy profile, on data they were not chosen on.

Usage (from the repository root, after exporting the 5-minute data):

    python scripts/rank_universe_oos.py                       # profiles table + base ranking
    python scripts/rank_universe_oos.py --profiles all        # same, explicit
    python scripts/rank_universe_oos.py --train-end 2025-06-30 --out rank_oos.json
    python scripts/rank_universe_oos.py --profile cost_aware --profiles none

Two reports in one run:

1. A side-by-side comparison of the strategy profiles defined in `apex3/config.yaml`
   (base, low_frequency, size_per_trade, cost_aware) over the same out-of-sample
   window, each against the FD benchmark, with trades per month checked against
   `benchmarks.min_trades_per_month`. That check matters: a profile that beats FD by
   trading four times a year has not proven anything.
2. A per-symbol ranking for one profile (default the base config), by net rupees per
   trade after brokerage, STT, exchange charges and slippage, with the trade count
   behind each number and whether the two halves of the window agree.

Why out of sample: the radar list in config.yaml was curated on older history, so a
ranking measured on that history is a memory test. This splits the data at a date and
judges only the later window.

Read-only: it reads CSVs and config and runs the same backtest engine the audits use.
It never talks to a broker.
"""
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Optional

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

DEFAULT_DATA_DIR = "data/5m"
# Trades needed before an expectancy figure is worth anything. Below "thin" the
# number is noise with a decimal point.
USABLE_TRADES = 30
THIN_TRADES = 10
TRADING_DAYS_PER_MONTH = 21.0


@dataclass
class SymbolResult:
    symbol: str
    trades: int = 0
    wins: int = 0
    gross: float = 0.0
    charges: float = 0.0
    net: float = 0.0
    first_half_expectancy: Optional[float] = None
    second_half_expectancy: Optional[float] = None

    @property
    def expectancy(self) -> float:
        return self.net / self.trades if self.trades else 0.0

    @property
    def win_rate(self) -> float:
        return (100.0 * self.wins / self.trades) if self.trades else 0.0

    @property
    def sample_label(self) -> str:
        if self.trades >= USABLE_TRADES:
            return "usable"
        if self.trades >= THIN_TRADES:
            return "thin"
        return "very thin"

    @property
    def consistent(self) -> Optional[bool]:
        """Do both halves of the out-of-sample window agree on the sign?"""
        if self.first_half_expectancy is None or self.second_half_expectancy is None:
            return None
        return (self.first_half_expectancy > 0) == (self.second_half_expectancy > 0)


@dataclass
class ProfileResult:
    name: str
    trades: int = 0
    gross: float = 0.0
    charges: float = 0.0
    net: float = 0.0
    capital: float = 0.0
    sessions: int = 0
    min_trades_per_month: float = 0.0
    symbols: int = 0
    error: str = ""

    @property
    def return_pct(self) -> float:
        return (self.net / self.capital) * 100.0 if self.capital else 0.0

    @property
    def trades_per_month(self) -> float:
        months = max(self.sessions / TRADING_DAYS_PER_MONTH, 1e-9)
        return self.trades / months

    @property
    def expectancy(self) -> float:
        return self.net / self.trades if self.trades else 0.0

    @property
    def meets_frequency_floor(self) -> bool:
        return self.trades_per_month >= self.min_trades_per_month


def _load_benchmark_frame(data_dir: Path, benchmark_symbol: str):
    import pandas as pd

    candidates = [data_dir / "NSEI.csv", data_dir / f"{benchmark_symbol.upper()}.csv"]
    for path in candidates:
        if path.exists():
            frame = pd.read_csv(path)
            frame["Datetime"] = pd.to_datetime(frame["Datetime"])
            return frame.sort_values("Datetime").reset_index(drop=True), path.name
    raise SystemExit(
        f"ERROR: no benchmark file in {data_dir}. Looked for "
        + " and ".join(str(c.name) for c in candidates)
        + ". Run scripts/export_5m_data.py first."
    )


def _trade_metrics(trades: list[dict]) -> tuple[int, int, float, float, float]:
    wins = sum(1 for t in trades if float(t.get("net_pnl", 0.0)) > 0)
    gross = sum(float(t.get("gross_pnl", 0.0)) for t in trades)
    charges = sum(float(t.get("charges", {}).get("total_charges", 0.0)) for t in trades)
    net = sum(float(t.get("net_pnl", 0.0)) for t in trades)
    return len(trades), wins, gross, charges, net


def _expectancy(trades: list[dict]) -> Optional[float]:
    if not trades:
        return None
    return sum(float(t.get("net_pnl", 0.0)) for t in trades) / len(trades)


def _profile_names(requested: str, config_path: Optional[str]) -> list[str]:
    """Resolve a --profiles value to config profile names ("" is the base config)."""
    from apex3.config import available_profiles

    available = available_profiles(config_path)
    if requested.strip().lower() in ("", "none"):
        return [""]
    if requested.strip().lower() == "all":
        return ["" if name == "base" else name for name in available]
    wanted = [part.strip() for part in requested.split(",") if part.strip()]
    unknown = [name for name in wanted if name not in available]
    if unknown:
        raise SystemExit(f"ERROR: unknown profile(s) {', '.join(unknown)}. Available: {', '.join(available)}")
    return ["" if name == "base" else name for name in wanted]


def _run_portfolio(
    profile: str,
    data_dir: Path,
    oos_start: date,
    oos_end: date,
    capital: float,
    args,
    benchmark_stem: str,
    sessions: int,
) -> ProfileResult:
    from apex3.config import load_config
    from backtest_engine import run_backtest

    config = load_config(profile=profile or None)
    result = ProfileResult(
        name=profile or "base",
        capital=capital,
        sessions=sessions,
        min_trades_per_month=float(getattr(config.benchmarks, "min_trades_per_month", 4.0)),
    )
    universe = [s for s in config.watchlist.symbols if (data_dir / f"{s}.csv").exists()]
    result.symbols = len(universe)
    if not universe:
        result.error = "no symbols with data"
        return result
    try:
        run = run_backtest(
            universe,
            risk_mode=args.risk_mode,
            entry_fill=args.entry_fill,
            slippage_pct=args.slippage_pct,
            start_date=oos_start,
            end_date=oos_end,
            data_dir=str(data_dir),
            starting_capital=capital,
            benchmark_symbol=benchmark_stem,
            quiet=True,
            profile=profile or None,
        )
    except Exception as exc:
        result.error = f"{type(exc).__name__}: {exc}"
        return result
    result.trades, _, result.gross, result.charges, result.net = _trade_metrics(run.get("trades", []))
    return result


def _fd_return_pct(rate_pct: float, days: int) -> float:
    return ((1.0 + rate_pct / 100.0) ** (days / 365.25) - 1.0) * 100.0


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Out-of-sample ranking of the radar universe and the strategy profiles.")
    parser.add_argument("--data-dir", default=DEFAULT_DATA_DIR, help=f"5-minute CSVs (default {DEFAULT_DATA_DIR})")
    parser.add_argument("--config", default=None, help="config.yaml path (default: apex3/config.yaml)")
    parser.add_argument(
        "--train-frac",
        type=float,
        default=0.6,
        help="fraction of the data treated as the period the symbols were chosen on (default 0.6); "
        "the rest is the out-of-sample window",
    )
    parser.add_argument("--train-end", default=None, help="explicit end date of the in-sample period, YYYY-MM-DD")
    parser.add_argument("--capital", type=float, default=None, help="starting capital (default: config paper capital)")
    parser.add_argument("--risk-mode", default="capital_allocated", choices=["capital_allocated", "strict_config", "one_pct_risk"])
    parser.add_argument("--entry-fill", default="next_open", choices=["next_open", "signal_close"])
    parser.add_argument("--slippage-pct", type=float, default=None, help="per-side slippage %%; default from config costs")
    parser.add_argument(
        "--profiles",
        default="all",
        help="profiles to compare: 'all' (default), 'none', or a comma list such as 'base,cost_aware'",
    )
    parser.add_argument("--profile", default="", help="profile used for the per-symbol ranking (default: base)")
    parser.add_argument("--out", default=None, help="write the report as JSON to this path")
    args = parser.parse_args(argv)

    from apex3.config import load_config

    base_config = load_config(args.config, profile=args.profile or None)
    data_dir = Path(args.data_dir)
    if not data_dir.exists():
        print(f"ERROR: {data_dir} does not exist. Run scripts/export_5m_data.py first.", file=sys.stderr)
        return 1

    universe = list(getattr(base_config.watchlist, "symbols", []) or [])
    benchmark = str(getattr(base_config.regime, "benchmark_symbol", "NIFTY 50"))
    capital = float(args.capital if args.capital is not None else getattr(base_config, "paper_starting_capital", 15000.0))
    fd_rate = float(getattr(base_config.benchmarks, "fd_rate_pct", 7.0))

    benchmark_frame, benchmark_name = _load_benchmark_frame(data_dir, benchmark)
    benchmark_stem = Path(benchmark_name).stem
    all_dates = sorted({d.date() for d in benchmark_frame["Datetime"]})
    if len(all_dates) < 20:
        print(f"ERROR: only {len(all_dates)} sessions in {benchmark_name}; not enough to split.", file=sys.stderr)
        return 1

    if args.train_end:
        train_end = date.fromisoformat(args.train_end)
    else:
        index = max(0, min(len(all_dates) - 1, int(len(all_dates) * args.train_frac)))
        train_end = all_dates[index - 1]
    oos_dates = [d for d in all_dates if d > train_end]
    if len(oos_dates) < 5:
        print(f"ERROR: out-of-sample window is {len(oos_dates)} sessions. Move --train-end earlier.", file=sys.stderr)
        return 1
    oos_start, oos_end = oos_dates[0], oos_dates[-1]
    half_split = oos_dates[len(oos_dates) // 2]
    window_days = max(1, (oos_end - oos_start).days)
    fd_window_pct = _fd_return_pct(fd_rate, window_days)

    print("Out-of-sample report")
    print(f"data: {data_dir} | benchmark: {benchmark_name} | capital: Rs. {capital:,.2f}")
    print(
        f"in-sample (where the radar was chosen): {all_dates[0]} to {train_end} "
        f"({sum(1 for d in all_dates if d <= train_end)} sessions)"
    )
    print(f"out-of-sample (what this measures): {oos_start} to {oos_end} ({len(oos_dates)} sessions)")
    print("")

    profile_names = _profile_names(args.profiles, args.config)
    profile_results: list[ProfileResult] = []
    if profile_names != [""]:
        print(f"Strategy profiles over the same window, against FD at {fd_rate:.1f}% ({fd_window_pct:+.2f}% over these {window_days} days):")
        header = (
            f"{'profile':<16}{'syms':>5}{'trades':>7}{'tr/mo':>7}{'gross':>10}{'charges':>9}"
            f"{'net':>10}{'return%':>9}{'excess pp':>11}{'net/trade':>10}  verdict"
        )
        print(header)
        print("-" * (len(header) + 12))
        for name in profile_names:
            result = _run_portfolio(name, data_dir, oos_start, oos_end, capital, args, benchmark_stem, len(oos_dates))
            profile_results.append(result)
            if result.error:
                print(f"{result.name:<16}{result.symbols:>5}{'--':>7}  {result.error}")
                continue
            beats_fd = result.return_pct > fd_window_pct
            verdict = []
            verdict.append("beats FD" if beats_fd else "below FD")
            verdict.append(
                f"frequency OK ({result.trades_per_month:.1f}/mo)"
                if result.meets_frequency_floor
                else f"BELOW min {result.min_trades_per_month:.1f} trades/mo ({result.trades_per_month:.1f})"
            )
            print(
                f"{result.name:<16}{result.symbols:>5}{result.trades:>7}{result.trades_per_month:>7.1f}"
                f"{result.gross:>10,.0f}{result.charges:>9,.0f}{result.net:>10,.0f}{result.return_pct:>8.2f}%"
                f"{result.return_pct - fd_window_pct:>10.2f}%{result.expectancy:>10,.0f}  {', '.join(verdict)}"
            )
        print("")
        print(
            "A profile has to clear three bars to be worth anything: net return above FD over the same window, "
            f"at least {profile_results[0].min_trades_per_month:.1f} trades a month, and a positive net per trade. "
            "One out of three is a reason to look closer, not a reason to deploy."
        )
        print("")

    print(f"Per-symbol ranking for profile '{args.profile or 'base'}' (net rupees per trade, out-of-sample window only):")
    from backtest_engine import run_backtest

    results: list[SymbolResult] = []
    skipped: list[str] = []
    for symbol in universe:
        if not (data_dir / f"{symbol}.csv").exists():
            skipped.append(symbol)
            continue
        try:
            run = run_backtest(
                [symbol],
                risk_mode=args.risk_mode,
                entry_fill=args.entry_fill,
                slippage_pct=args.slippage_pct,
                start_date=oos_start,
                end_date=oos_end,
                data_dir=str(data_dir),
                starting_capital=capital,
                benchmark_symbol=benchmark_stem,
                quiet=True,
                profile=args.profile or None,
            )
        except Exception as exc:
            skipped.append(f"{symbol} ({type(exc).__name__})")
            continue
        trades = run.get("trades", [])
        result = SymbolResult(symbol=symbol)
        result.trades, result.wins, result.gross, result.charges, result.net = _trade_metrics(trades)
        first_half = [t for t in trades if date.fromisoformat(str(t["date"])) <= half_split]
        second_half = [t for t in trades if date.fromisoformat(str(t["date"])) > half_split]
        result.first_half_expectancy = _expectancy(first_half)
        result.second_half_expectancy = _expectancy(second_half)
        results.append(result)

    if not results:
        print("ERROR: no symbol had data in the out-of-sample window.", file=sys.stderr)
        return 1

    results.sort(key=lambda r: (r.expectancy, r.net), reverse=True)

    header = f"{'#':>2}  {'symbol':<12}{'trades':>6}{'win%':>7}{'gross':>11}{'charges':>10}{'net':>11}{'net/trade':>11}  {'sample':<10}{'halves':<12}"
    print(header)
    print("-" * len(header))
    for rank, r in enumerate(results, start=1):
        halves = "n/a" if r.consistent is None else ("agree" if r.consistent else "DISAGREE")
        print(
            f"{rank:>2}  {r.symbol:<12}{r.trades:>6}{r.win_rate:>6.1f}%{r.gross:>11,.0f}{r.charges:>10,.0f}"
            f"{r.net:>11,.0f}{r.expectancy:>11,.0f}  {r.sample_label:<10}{halves:<12}"
        )

    print("")
    print("How to read this")
    print(
        f"- Ranking is by net rupees per trade inside the out-of-sample window only. "
        f"Symbols were chosen on data up to {train_end}, so this window is forward for them."
    )
    print(
        f"- A per-symbol sample below {USABLE_TRADES} trades cannot separate skill from noise. "
        f"'thin' is {THIN_TRADES}-{USABLE_TRADES - 1} trades, 'very thin' is under {THIN_TRADES}."
    )
    print("- 'halves' compares the first and second half of the window. DISAGREE means the sign flipped, which is what noise looks like.")
    print("- Costs already include brokerage, STT, exchange charges, GST, stamp duty and per-side slippage from config.")
    if skipped:
        print(f"- Skipped for missing data: {', '.join(skipped)}")

    if args.out:
        payload = {
            "data_dir": str(data_dir),
            "in_sample": {"start": str(all_dates[0]), "end": str(train_end)},
            "out_of_sample": {"start": str(oos_start), "end": str(oos_end), "sessions": len(oos_dates)},
            "capital": capital,
            "fd_rate_pct": fd_rate,
            "fd_return_over_window_pct": round(fd_window_pct, 2),
            "costs": {
                "slippage_per_side_pct": float(
                    args.slippage_pct if args.slippage_pct is not None else base_config.costs.slippage_per_side_pct
                ),
                "entry_fill": args.entry_fill,
            },
            "profiles": [
                {
                    "name": r.name,
                    "symbols": r.symbols,
                    "trades": r.trades,
                    "trades_per_month": round(r.trades_per_month, 2),
                    "gross": round(r.gross, 2),
                    "charges": round(r.charges, 2),
                    "net": round(r.net, 2),
                    "return_pct": round(r.return_pct, 2),
                    "excess_over_fd_pp": round(r.return_pct - fd_window_pct, 2),
                    "expectancy_per_trade": round(r.expectancy, 2),
                    "meets_min_trades_per_month": r.meets_frequency_floor,
                    "error": r.error or None,
                }
                for r in profile_results
            ],
            "ranking_profile": args.profile or "base",
            "ranking": [
                {
                    "rank": rank,
                    "symbol": r.symbol,
                    "trades": r.trades,
                    "win_rate_pct": round(r.win_rate, 1),
                    "gross": round(r.gross, 2),
                    "charges": round(r.charges, 2),
                    "net": round(r.net, 2),
                    "expectancy_per_trade": round(r.expectancy, 2),
                    "sample": r.sample_label,
                    "halves_agree": r.consistent,
                }
                for rank, r in enumerate(results, start=1)
            ],
            "skipped": skipped,
        }
        Path(args.out).write_text(json.dumps(payload, indent=2), encoding="utf-8")
        print(f"- Report written to {args.out}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
