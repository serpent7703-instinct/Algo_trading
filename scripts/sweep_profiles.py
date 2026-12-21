#!/usr/bin/env python3
"""Bounded, reproducible parameter sweep with train / validation / test selection.

Usage (from the repository root, after exporting the 5-minute data):

    python scripts/sweep_profiles.py                      # staged sweep, 20 runs
    python scripts/sweep_profiles.py --max-runs 40 --carry 8
    python scripts/sweep_profiles.py --symbols TRENT,BHARTIARTL,AXISBANK,HINDALCO
    python scripts/sweep_profiles.py --report-md SWEEP_REPORT.md --out sweep_report.json

THE SELECTION RULE, fixed before any run and not adjustable after seeing a result:

1. The data is cut into three contiguous windows by session count: train, validation,
   test. Nothing from validation or test is used to choose a parameter.
2. Every variant in the grid is scored on TRAIN. A variant is *eligible* if it meets
   all three hard constraints on train: max drawdown at or below
   benchmarks.max_drawdown_pct, trades per month at or above
   benchmarks.min_trades_per_month, and net rupees per trade above zero.
3. The top `--carry` eligible variants by train net return go to validation. If fewer
   are eligible, all of them go; if none is, the top `--carry` by train return go and
   the report says no variant was eligible on train.
4. Each carried variant is scored ONCE on validation. The winner is the one with the
   highest validation net return among those meeting all three constraints there. If
   none meets them, the winner is the one meeting the most constraints, and the report
   names the constraint it broke.
5. The winner is scored ONCE on test. That number is the out-of-sample result. Nothing
   is re-selected afterwards, and no variant is promoted because it looks better later.
6. A winner whose return is not positive in all three windows, or whose net per trade
   changes sign between windows, is reported as UNSTABLE, not as a winner.

The grid is staged rather than full: a base configuration, one alternative at a time for
each parameter family, then a few combinations built from the best value per family seen
on train. That keeps the run count bounded and auditable - every variant that ran is in
the report with its train numbers, so the result cannot be a lucky corner nobody saw.

Read-only: it reads CSVs and config and runs the backtest engine. No broker is contacted.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Optional

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

DEFAULT_DATA_DIR = "data/5m"
TRADING_DAYS_PER_MONTH = 21.0


@dataclass
class Metrics:
    trades: int = 0
    gross: float = 0.0
    charges: float = 0.0
    net: float = 0.0
    capital: float = 0.0
    months: float = 0.0
    wins: int = 0
    profit_factor: float = 0.0
    max_drawdown_pct: float = 0.0
    best_trade_net: float = 0.0

    @property
    def return_pct(self) -> float:
        return (self.net / self.capital) * 100.0 if self.capital else 0.0

    @property
    def net_per_trade(self) -> float:
        return self.net / self.trades if self.trades else 0.0

    @property
    def trades_per_month(self) -> float:
        return self.trades / self.months if self.months else 0.0

    @property
    def best_trade_share_pct(self) -> float:
        """How much of the net came from the single best trade. A high number is a warning."""
        if not self.net or not self.best_trade_net:
            return 0.0
        return (self.best_trade_net / self.net) * 100.0

    def to_dict(self) -> dict:
        return {
            "trades": self.trades,
            "gross": round(self.gross, 2),
            "charges": round(self.charges, 2),
            "net": round(self.net, 2),
            "return_pct": round(self.return_pct, 2),
            "net_per_trade": round(self.net_per_trade, 2),
            "trades_per_month": round(self.trades_per_month, 2),
            "win_rate_pct": round(100.0 * self.wins / self.trades, 1) if self.trades else 0.0,
            "profit_factor": round(self.profit_factor, 2),
            "max_drawdown_pct": round(self.max_drawdown_pct, 2),
            "best_trade_share_pct": round(self.best_trade_share_pct, 1),
        }


@dataclass
class Constraints:
    max_drawdown_pct: float
    min_trades_per_month: float

    def broken(self, m: Metrics) -> list[str]:
        """Names of the hard constraints this result fails. Empty means it passed."""
        broken = []
        if m.max_drawdown_pct > self.max_drawdown_pct:
            broken.append(f"drawdown {m.max_drawdown_pct:.2f}% > {self.max_drawdown_pct:.2f}%")
        if m.trades_per_month < self.min_trades_per_month:
            broken.append(f"trades/month {m.trades_per_month:.2f} < {self.min_trades_per_month:.2f}")
        if m.net_per_trade <= 0:
            broken.append(f"net/trade {m.net_per_trade:.2f} <= 0")
        return broken


@dataclass
class Variant:
    variant_id: str
    family: str
    overrides: dict
    train: Optional[Metrics] = None
    validation: Optional[Metrics] = None
    test: Optional[Metrics] = None
    # Same windows run with a fixed base (no reinvestment), for the side-by-side column.
    train_fixed: Optional[Metrics] = None
    validation_fixed: Optional[Metrics] = None
    test_fixed: Optional[Metrics] = None


def metrics_from_trades(trades: list[dict], capital: float, months: float) -> Metrics:
    trades = sorted(trades, key=lambda t: (str(t.get("date", "")), str(t.get("entry_time", ""))))
    m = Metrics(capital=capital, months=max(months, 1e-9), trades=len(trades))
    if not trades:
        return m
    m.gross = sum(float(t.get("gross_pnl", 0.0)) for t in trades)
    m.charges = sum(float(t.get("charges", {}).get("total_charges", 0.0)) for t in trades)
    nets = [float(t.get("net_pnl", 0.0)) for t in trades]
    m.net = sum(nets)
    m.wins = sum(1 for n in nets if n > 0)
    gains = sum(n for n in nets if n > 0)
    losses = abs(sum(n for n in nets if n <= 0))
    m.profit_factor = (gains / losses) if losses else float("inf")
    m.best_trade_net = max(nets)
    equity = capital
    peak = capital
    worst = 0.0
    for n in nets:
        equity += n
        peak = max(peak, equity)
        if peak > 0:
            worst = max(worst, (peak - equity) / peak * 100.0)
    m.max_drawdown_pct = worst
    return m


def build_grid() -> list[Variant]:
    """The staged grid. Deterministic order, one alternative at a time, then combos."""
    base_session = {"session_schedule": {"entry_start_time": "09:35", "entry_cutoff_time": "13:00"},
                    "schedule": {"entry_start": "09:35", "entry_cutoff": "13:00"}}

    def session(start: str, cutoff: str) -> dict:
        return {"session_schedule": {"entry_start_time": start, "entry_cutoff_time": cutoff},
                "schedule": {"entry_start": start, "entry_cutoff": cutoff}}

    families: list[tuple[str, list[tuple[str, dict]]]] = [
        (
            "stop_width",
            [
                ("stop_0.8-1.2", {"signal_gates": {"min_stop_distance_pct": 0.008, "max_stop_distance_pct": 0.012}}),
                ("stop_1.0-1.6", {"signal_gates": {"min_stop_distance_pct": 0.010, "max_stop_distance_pct": 0.016}}),
            ],
        ),
        (
            "target_r",
            [
                ("target_2.5R", {"stops_and_targets": {"target_r_multiple": 2.5}}),
                ("target_3.0R", {"stops_and_targets": {"target_r_multiple": 3.0}}),
            ],
        ),
        (
            "entry_window",
            [
                ("window_0945_1200", session("09:45", "12:00")),
                ("window_0945_1100", session("09:45", "11:00")),
            ],
        ),
        (
            "adx",
            [
                ("adx_21", {"regime_filter": {"min_adx": 21.0}}),
                ("adx_23", {"regime_filter": {"min_adx": 23.0}}),
            ],
        ),
        (
            "volume",
            [
                ("volume_2.0x", {"signal_gates": {"min_volume_surge_ratio": 2.0}}),
                ("volume_2.3x", {"signal_gates": {"min_volume_surge_ratio": 2.3}}),
            ],
        ),
        (
            "volatility_floor",
            [
                ("atrfloor_0.30", {"signal_gates": {"min_atr_pct": 0.0030}}),
                ("atrfloor_0.38", {"signal_gates": {"min_atr_pct": 0.0038}}),
            ],
        ),
        ("slots", [("slots_1", {"risk_management": {"max_concurrent_positions": 1}})]),
        ("risk", [("risk_3pct", {"risk_management": {"risk_per_trade_pct": 0.0300}})]),
    ]

    variants = [Variant("base", "base", {})]
    for family, options in families:
        for name, overrides in options:
            variants.append(Variant(name, family, overrides))
    return variants


def combine(variant_id: str, parts: list[dict]) -> Variant:
    merged: dict = {}
    for part in parts:
        merged = _merge(merged, part)
    return Variant(variant_id, "combination", merged)


def _merge(base: dict, overlay: dict) -> dict:
    out = dict(base)
    for key, value in overlay.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = value
    return out


def select_winner(rows: list[Variant], constraints: Constraints, carry: int) -> tuple[Optional[Variant], str]:
    """Apply the selection rule to rows that already carry train and validation metrics.

    Kept pure so the rule can be tested without running a backtest.
    """
    train_eligible = [v for v in rows if v.train is not None and not constraints.broken(v.train)]
    if train_eligible:
        carried = sorted(train_eligible, key=lambda v: v.train.return_pct, reverse=True)[:carry]
        note = f"{len(train_eligible)} of {len(rows)} variants met all three constraints on train; carried the top {len(carried)}"
    else:
        carried = sorted([v for v in rows if v.train is not None], key=lambda v: v.train.return_pct, reverse=True)[:carry]
        note = f"no variant met all three constraints on train; carried the top {len(carried)} by train return anyway"

    scored = [v for v in carried if v.validation is not None]
    if not scored:
        return None, note + "; nothing was scored on validation"

    clean = [v for v in scored if not constraints.broken(v.validation)]
    if clean:
        winner = max(clean, key=lambda v: v.validation.return_pct)
        return winner, note + f"; {len(clean)} of {len(scored)} also met the constraints on validation"
    # Nothing clean: pick the one that broke the fewest, tie-break on validation return.
    winner = min(scored, key=lambda v: (len(constraints.broken(v.validation)), -v.validation.return_pct))
    return winner, note + "; no variant met all three constraints on validation"


def stability_label(train: Metrics, validation: Metrics, test: Metrics) -> tuple[str, list[str]]:
    """Stable only if the sign of the result holds across all three windows."""
    reasons = []
    for name, m in (("train", train), ("validation", validation), ("test", test)):
        if m.return_pct <= 0:
            reasons.append(f"return not positive on {name} ({m.return_pct:+.2f}%)")
        if m.net_per_trade <= 0:
            reasons.append(f"net/trade not positive on {name} ({m.net_per_trade:+.2f})")
    return ("stable" if not reasons else "UNSTABLE"), reasons


def _run_window(
    variant: Variant,
    symbols: list[str],
    data_dir: Path,
    start: date,
    end: date,
    capital: float,
    args,
    benchmark_stem: str,
    sessions: int,
    compound: bool = True,
) -> Metrics:
    from backtest_engine import run_backtest

    months = sessions / TRADING_DAYS_PER_MONTH
    run = run_backtest(
        symbols,
        risk_mode=args.risk_mode,
        entry_fill=args.entry_fill,
        slippage_pct=args.slippage_pct,
        start_date=start,
        end_date=end,
        data_dir=str(data_dir),
        starting_capital=capital,
        benchmark_symbol=benchmark_stem,
        quiet=True,
        overrides=variant.overrides,
        compound=compound,
    )
    return metrics_from_trades(run.get("trades", []), capital, months)


def _run_both_bases(variant, symbols, data_dir, start, end, capital, args, benchmark_stem, sessions, both: bool):
    """Return (reinvested, fixed_base) metrics for one window.

    Reinvested is the default view because it is what the live engine does: it sizes on the
    net balance every loop. Fixed base is the old behaviour, kept only so the report can show
    both columns side by side rather than asking anyone to trust one.
    """
    compounded = _run_window(variant, symbols, data_dir, start, end, capital, args, benchmark_stem, sessions, compound=True)
    fixed = None
    if both:
        fixed = _run_window(variant, symbols, data_dir, start, end, capital, args, benchmark_stem, sessions, compound=False)
    return compounded, fixed


def _split_sessions(all_dates: list[date], train_frac: float, val_frac: float):
    n = len(all_dates)
    train_end_i = max(1, int(n * train_frac))
    val_end_i = max(train_end_i + 1, int(n * (train_frac + val_frac)))
    val_end_i = min(val_end_i, n - 1)
    return (
        (all_dates[0], all_dates[train_end_i - 1], train_end_i),
        (all_dates[train_end_i], all_dates[val_end_i - 1], val_end_i - train_end_i),
        (all_dates[val_end_i], all_dates[-1], n - val_end_i),
    )


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Bounded parameter sweep with train/validation/test selection.")
    parser.add_argument("--data-dir", default=DEFAULT_DATA_DIR)
    parser.add_argument("--config", default=None)
    parser.add_argument("--train-frac", type=float, default=0.5)
    parser.add_argument("--val-frac", type=float, default=0.25)
    parser.add_argument("--capital", type=float, default=None)
    parser.add_argument("--symbols", default="", help="comma list; default the profile universe")
    parser.add_argument("--max-runs", type=int, default=20, help="hard cap on train-window runs (default 20)")
    parser.add_argument("--carry", type=int, default=5, help="variants carried from train to validation (default 5)")
    parser.add_argument(
        "--both-bases",
        action="store_true",
        default=True,
        help="also run every window with a fixed base, for the side-by-side column (default on)",
    )
    parser.add_argument("--no-both-bases", dest="both_bases", action="store_false")
    parser.add_argument("--risk-mode", default="capital_allocated", choices=["capital_allocated", "strict_config", "one_pct_risk"])
    parser.add_argument("--entry-fill", default="next_open", choices=["next_open", "signal_close"])
    parser.add_argument("--slippage-pct", type=float, default=None)
    parser.add_argument("--out", default="sweep_report.json")
    parser.add_argument("--report-md", default="SWEEP_REPORT.md")
    args = parser.parse_args(argv)

    from apex3.config import load_config

    config = load_config(args.config)
    data_dir = Path(args.data_dir)
    if not data_dir.exists():
        print(f"ERROR: {data_dir} does not exist. Run scripts/export_5m_data.py first.", file=sys.stderr)
        return 1

    capital = float(args.capital if args.capital is not None else config.paper_starting_capital)
    constraints = Constraints(
        max_drawdown_pct=float(config.benchmarks.max_drawdown_pct),
        min_trades_per_month=float(config.benchmarks.min_trades_per_month),
    )

    import pandas as pd

    bench_candidates = [data_dir / "NSEI.csv", data_dir / f"{str(config.regime.benchmark_symbol).upper()}.csv"]
    bench_path = next((p for p in bench_candidates if p.exists()), None)
    if bench_path is None:
        print(f"ERROR: no benchmark file in {data_dir}. Run scripts/export_5m_data.py first.", file=sys.stderr)
        return 1
    frame = pd.read_csv(bench_path)
    frame["Datetime"] = pd.to_datetime(frame["Datetime"])
    all_dates = sorted({d.date() for d in frame["Datetime"]})
    if len(all_dates) < 60:
        print(f"ERROR: only {len(all_dates)} sessions; a three-way split needs more.", file=sys.stderr)
        return 1

    (tr_s, tr_e, tr_n), (va_s, va_e, va_n), (te_s, te_e, te_n) = _split_sessions(all_dates, args.train_frac, args.val_frac)
    symbols = [s.strip().upper() for s in args.symbols.split(",") if s.strip()] or [
        s for s in config.watchlist.symbols if (data_dir / f"{s}.csv").exists()
    ]
    if not symbols:
        print("ERROR: no symbols with data.", file=sys.stderr)
        return 1

    print("Parameter sweep (bounded, reproducible)")
    print(f"data {data_dir} | symbols {len(symbols)} | capital Rs. {capital:,.0f}")
    print(f"train {tr_s} to {tr_e} ({tr_n} sessions) | validation {va_s} to {va_e} ({va_n}) | test {te_s} to {te_e} ({te_n})")
    print(f"constraints: drawdown <= {constraints.max_drawdown_pct:.2f}%, trades/month >= {constraints.min_trades_per_month:.2f}, net/trade > 0")
    print("")

    variants = build_grid()
    if len(variants) > args.max_runs:
        variants = variants[: args.max_runs]
        print(f"grid capped at --max-runs {args.max_runs}; {len(variants)} variants will run")

    started = time.time()
    for index, variant in enumerate(variants, start=1):
        t0 = time.time()
        variant.train, variant.train_fixed = _run_both_bases(
            variant, symbols, data_dir, tr_s, tr_e, capital, args, bench_path.stem, tr_n, args.both_bases
        )
        broken = constraints.broken(variant.train)
        print(
            f"[{index}/{len(variants)}] {variant.variant_id:<18} train: {variant.train.trades:>3} trades, "
            f"net {variant.train.net:>9,.0f}, ret {variant.train.return_pct:>6.2f}%, "
            f"dd {variant.train.max_drawdown_pct:>5.2f}%, tr/mo {variant.train.trades_per_month:>4.1f} "
            f"{'OK' if not broken else 'fails: ' + '; '.join(broken)}  ({time.time() - t0:.1f}s)"
        )

    # Stage 2: combinations built from the best value per family seen on train.
    best_by_family: dict[str, Variant] = {}
    for variant in variants:
        if variant.family in ("base", "combination") or variant.train is None:
            continue
        current = best_by_family.get(variant.family)
        if current is None or variant.train.return_pct > current.train.return_pct:
            best_by_family[variant.family] = variant
    if best_by_family and len(variants) + 2 <= args.max_runs:
        ordered = [best_by_family[f] for f in sorted(best_by_family)]
        combos = [
            combine("combo_all", [v.overrides for v in ordered]),
            combine("combo_core", [v.overrides for v in ordered if v.family in ("stop_width", "target_r", "entry_window", "volatility_floor")]),
        ]
        for variant in combos:
            t0 = time.time()
            variant.train, variant.train_fixed = _run_both_bases(
                variant, symbols, data_dir, tr_s, tr_e, capital, args, bench_path.stem, tr_n, args.both_bases
            )
            broken = constraints.broken(variant.train)
            variants.append(variant)
            print(
                f"[{len(variants)}/{len(variants)}] {variant.variant_id:<18} train: {variant.train.trades:>3} trades, "
                f"net {variant.train.net:>9,.0f}, ret {variant.train.return_pct:>6.2f}%, "
                f"dd {variant.train.max_drawdown_pct:>5.2f}%, tr/mo {variant.train.trades_per_month:>4.1f} "
                f"{'OK' if not broken else 'fails: ' + '; '.join(broken)}  ({time.time() - t0:.1f}s)"
            )

    print("")
    print("Selection: top variants by train return go to validation once, then the winner is scored once on test.")
    carried = [v for v in variants if v.train is not None and not constraints.broken(v.train)]
    carried.sort(key=lambda v: v.train.return_pct, reverse=True)
    carried = carried[: args.carry] or sorted(
        [v for v in variants if v.train is not None], key=lambda v: v.train.return_pct, reverse=True
    )[: args.carry]
    for variant in carried:
        variant.validation, variant.validation_fixed = _run_both_bases(
            variant, symbols, data_dir, va_s, va_e, capital, args, bench_path.stem, va_n, args.both_bases
        )
        broken = constraints.broken(variant.validation)
        print(
            f"  validation {variant.variant_id:<18} net {variant.validation.net:>9,.0f}, "
            f"ret {variant.validation.return_pct:>6.2f}%, dd {variant.validation.max_drawdown_pct:>5.2f}%, "
            f"tr/mo {variant.validation.trades_per_month:>4.1f} {'OK' if not broken else 'fails: ' + '; '.join(broken)}"
        )

    winner, note = select_winner(carried, constraints, args.carry)
    print("")
    print(f"selection note: {note}")
    if winner is None:
        print("No configuration could be selected. Nothing is reported as a result.")
        return 1

    winner.test, winner.test_fixed = _run_both_bases(
        winner, symbols, data_dir, te_s, te_e, capital, args, bench_path.stem, te_n, args.both_bases
    )
    label, reasons = stability_label(winner.train, winner.validation, winner.test)
    broken_on_test = constraints.broken(winner.test)
    print(f"winner: {winner.variant_id} | out-of-sample: net {winner.test.net:,.0f} ({winner.test.return_pct:+.2f}%), "
          f"dd {winner.test.max_drawdown_pct:.2f}%, tr/mo {winner.test.trades_per_month:.1f} | {label}")
    print(f"concentration: best single trade was {winner.test.best_trade_share_pct:.0f}% of the out-of-sample net")
    if broken_on_test:
        print(f"out-of-sample constraint failures: {'; '.join(broken_on_test)}")
    for reason in reasons:
        print(f"  unstable because: {reason}")

    elapsed = time.time() - started
    payload = {
        "data_dir": str(data_dir),
        "symbols": symbols,
        "capital": capital,
        "constraints": {
            "max_drawdown_pct": constraints.max_drawdown_pct,
            "min_trades_per_month": constraints.min_trades_per_month,
            "net_per_trade_positive": True,
        },
        "windows": {
            "train": [str(tr_s), str(tr_e), tr_n],
            "validation": [str(va_s), str(va_e), va_n],
            "test": [str(te_s), str(te_e), te_n],
        },
        "window_days": {
            "train": (tr_e - tr_s).days + 1,
            "validation": (va_e - va_s).days + 1,
            "test": (te_e - te_s).days + 1,
        },
        "fd_rate_pct": float(config.benchmarks.fd_rate_pct),
        "selection_note": note,
        "runtime_seconds": round(elapsed, 1),
        "variants": [
            {
                "variant_id": v.variant_id,
                "family": v.family,
                "overrides": v.overrides,
                "train": v.train.to_dict() if v.train else None,
                "train_fixed_base": v.train_fixed.to_dict() if v.train_fixed else None,
                "validation": v.validation.to_dict() if v.validation else None,
                "validation_fixed_base": v.validation_fixed.to_dict() if v.validation_fixed else None,
                "test": v.test.to_dict() if v.test else None,
                "test_fixed_base": v.test_fixed.to_dict() if v.test_fixed else None,
            }
            for v in variants
        ],
        "winner": {
            "variant_id": winner.variant_id,
            "overrides": winner.overrides,
            "stability": label,
            "instability_reasons": reasons,
            "out_of_sample_constraint_failures": broken_on_test,
            "train": winner.train.to_dict(),
            "train_fixed_base": winner.train_fixed.to_dict() if winner.train_fixed else None,
            "validation": winner.validation.to_dict(),
            "validation_fixed_base": winner.validation_fixed.to_dict() if winner.validation_fixed else None,
            "test": winner.test.to_dict(),
            "test_fixed_base": winner.test_fixed.to_dict() if winner.test_fixed else None,
        },
    }
    Path(args.out).write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(f"\nJSON written to {args.out}")

    _write_markdown(Path(args.report_md), payload, winner, label, reasons, broken_on_test, constraints)
    print(f"report written to {args.report_md}")
    return 0


def _write_markdown(path: Path, payload: dict, winner: Variant, label: str, reasons: list[str], broken_on_test: list[str], constraints: Constraints) -> None:
    tr = payload["windows"]["train"]
    va = payload["windows"]["validation"]
    te = payload["windows"]["test"]
    lines = [
        "# Parameter sweep report",
        "",
        "Generated by `scripts/sweep_profiles.py`. Read the selection rule before the numbers.",
        "",
        "## Selection rule (fixed before the run)",
        "",
        "1. Three contiguous windows: train, validation, test. Only train is used to choose parameters.",
        f"2. A variant is eligible if, on train, drawdown is at or below {constraints.max_drawdown_pct:.2f}%, "
        f"trades per month is at least {constraints.min_trades_per_month:.2f}, and net per trade is above zero.",
        f"3. The top {payload['selection_note'].split('top ')[-1].split(' ')[0] if 'top ' in payload['selection_note'] else '5'} "
        "eligible variants by train return go to validation.",
        "4. The winner is the best validation return among variants that still meet all three constraints there; "
        "if none does, the one that broke the fewest, with the broken constraint named.",
        "5. The winner is scored once on test. That is the out-of-sample number. Nothing is re-selected afterwards.",
        "6. A winner that is not positive in all three windows is reported as unstable, not as a result.",
        "",
        "## Windows",
        "",
        f"- train {tr[0]} to {tr[1]} ({tr[2]} sessions)",
        f"- validation {va[0]} to {va[1]} ({va[2]} sessions)",
        f"- test {te[0]} to {te[1]} ({te[2]} sessions)",
        f"- capital Rs. {payload['capital']:,.0f} | symbols {len(payload['symbols'])} | runtime {payload['runtime_seconds']}s",
        "",
        "## What the number cost",
        "",
        "Two return columns, and they are different things. **Reinvested** sizes each trade on the",
        "balance at the time, which is what the live engine does when it reads the net balance every loop.",
        "**Fixed base** sizes every trade on the starting capital and simply adds up the net rupees.",
        "FD is compounded, because a deposit is. Compare FD against the reinvested column, not the fixed one.",
        "",
        "| window | trades | net Rs. | return, reinvested | return, fixed base | FD compounded | max DD | net/trade | trades/mo | best trade share |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    windows = (
        ("train", winner.train, winner.train_fixed),
        ("validation", winner.validation, winner.validation_fixed),
        ("test", winner.test, winner.test_fixed),
    )
    fd_rate = payload.get("fd_rate_pct", 7.0)
    for name, block, fixed in windows:
        d = block.to_dict()
        days = payload["window_days"].get(name, 365)
        fd_pct = ((1.0 + fd_rate / 100.0) ** (days / 365.25) - 1.0) * 100.0
        fixed_txt = f"{fixed.return_pct:+.2f}%" if fixed is not None else "n/a"
        lines.append(
            f"| {name} | {d['trades']} | {d['net']:,.0f} | {d['return_pct']:+.2f}% | {fixed_txt} | {fd_pct:+.2f}% | "
            f"{d['max_drawdown_pct']:.2f}% | {d['net_per_trade']:,.0f} | {d['trades_per_month']:.1f} | {d['best_trade_share_pct']:.0f}% |"
        )
    lines += [
        "",
        "**Compounding caveat.** Compounding a trading strategy is not compounding a deposit. A drawdown early in",
        "the window shrinks every position after it, and a run of wins early inflates them, so the same strategy can",
        "produce materially different final figures from the same trades depending on the order they arrived in.",
        "Where the reinvested and fixed-base columns diverge, that divergence is the position-sizing path, not extra",
        "edge. The out-of-sample column is the one to quote, and only with its drawdown next to it.",
        "",
    ]
    lines += [
        "",
        f"**Winner: {winner.variant_id} - {label}.**",
        "",
        "The out-of-sample return is the test row. The drawdown, the trade count and the share of the net that came "
        "from the single best trade are the price paid for it: a return carried by one trade is not a repeatable edge.",
        "",
    ]
    if reasons:
        lines.append("Unstable because:")
        for reason in reasons:
            lines.append(f"- {reason}")
        lines.append("")
    if broken_on_test:
        lines.append("Out-of-sample constraint failures:")
        for item in broken_on_test:
            lines.append(f"- {item}")
        lines.append("")
    lines += [
        "## Every variant that ran (train numbers)",
        "",
        "| variant | family | trades | net Rs. | return | DD | trades/mo | net/trade |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for v in payload["variants"]:
        if not v["train"]:
            continue
        t = v["train"]
        lines.append(
            f"| {v['variant_id']} | {v['family']} | {t['trades']} | {t['net']:,.0f} | {t['return_pct']:+.2f}% | "
            f"{t['max_drawdown_pct']:.2f}% | {t['trades_per_month']:.1f} | {t['net_per_trade']:,.0f} |"
        )
    lines += [
        "",
        "Every combination that ran is listed above, so the result can be audited rather than trusted. "
        "A variant that is not in this table was never run.",
        "",
    ]
    path.write_text("\n".join(lines), encoding="utf-8")


if __name__ == "__main__":
    sys.exit(main())
