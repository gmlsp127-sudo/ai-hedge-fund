"""Backtest the KOSDAQ top 10 (by market cap) through ai-hedge-fund on Naver data.

    poetry run python examples/kosdaq/run_kosdaq.py [START] [END] [--top N]

START/END default to 2026-04-01 and the latest completed session. Needs an
LLM key (e.g. ANTHROPIC_API_KEY or OPENAI_API_KEY, plus HEDGE_FUND_LLM_MODEL
for a non-default model); no Financial Datasets key. The result JSON lands in
~/.hedge-fund/research/.
"""
import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from naver_kr import NaverKRClient  # noqa: E402

import hedge_fund.features.snapshot as snapmod  # noqa: E402

# Naver serves three fiscal years plus about five quarters, so a point-in-time
# snapshot rarely reaches the default four periods before mid-year.
snapmod.MIN_PERIODS = 3

from rich.console import Console  # noqa: E402

from hedge_fund.backtesting import backtest_fund  # noqa: E402
from hedge_fund.data.sessions import completed_through  # noqa: E402
from hedge_fund.fund import Fund, load_spec  # noqa: E402
from hedge_fund.paths import ensure_mandates_dir  # noqa: E402
from hedge_fund.scorecard import score  # noqa: E402
from hedge_fund.tui.keys import apply_credentials  # noqa: E402
from hedge_fund.tui.scorecard_view import analyst_table, strategy_table  # noqa: E402


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("start", nargs="?", default="2026-04-01")
    p.add_argument("end", nargs="?", default=None)
    p.add_argument("--top", type=int, default=10)
    p.add_argument("--mandate", default=str(HERE / "kosdaq-fund.yaml"))
    args = p.parse_args()
    end = args.end or completed_through()

    apply_credentials()
    ensure_mandates_dir()
    con = Console(stderr=True)
    client = NaverKRClient()
    ranking = [s for s in client.load_ranking("KOSDAQ", pages=1) if s["stockEndType"] == "stock"]
    universe = [s["itemCode"] for s in ranking[: args.top]]
    con.print("universe: " + ", ".join(f"{t} {client.name(t)}" for t in universe))

    spec = load_spec(args.mandate)

    def on_cycle(i, n, cycle):
        w = {client.name(t): round(v, 3) for t, v in cycle.final_weights.items() if abs(v) > 1e-4}
        con.print(f"[{i + 1}/{n}] {cycle.as_of} NAV {cycle.nav:,.0f} {w}")

    result = backtest_fund(Fund(spec, blind=True), args.start, end, client, universe, on_cycle=on_cycle)

    research = Path.home() / ".hedge-fund" / "research"
    research.mkdir(parents=True, exist_ok=True)
    path = research / f"kosdaq-top{args.top}-{datetime.now():%Y%m%d-%H%M%S}.json"
    payload = json.loads(result.model_dump_json())
    payload["names"] = {t: client.name(t) for t in universe}
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2))

    m = result.metrics
    con.print(
        f"{result.start} → {result.end}  return {m.total_return_pct:+.2%} vs KOSDAQ "
        f"{m.benchmark_return_pct:+.2%}  ·  sharpe {m.sharpe_ratio:.2f}  ·  max drawdown "
        f"{m.max_drawdown_pct:.2%}  ·  {m.n_cycles} rebalances, {m.n_orders} orders"
    )
    card = score(result.records)
    con.print(analyst_table(card))
    con.print(strategy_table(card))
    con.print(f"[dim]saved to {path}[/]")


if __name__ == "__main__":
    main()
