"""Command line entry point: finops <command>."""

from __future__ import annotations

import argparse
from datetime import date, timedelta

import pandas as pd

from . import analytics, savings, synthetic
from .importers import import_azure_export
from .store import DIMENSIONS, CostStore


def _cmd_generate(args: argparse.Namespace) -> None:
    end = date.fromisoformat(args.end) if args.end else None
    data = synthetic.write(args.out, end=end, days=args.days, seed=args.seed)
    costs = data["costs"]
    print(f"Wrote {len(costs):,} cost rows, {len(data['resources'])} resources, "
          f"{len(data['seats']):,} seats to {args.out}")


def _cmd_import(args: argparse.Namespace) -> None:
    n, layout = import_azure_export(args.source, args.out)
    print(f"Imported {n:,} rows ({layout} format) into {args.out}/costs.parquet")


def _cmd_summary(args: argparse.Namespace) -> None:
    store = CostStore(args.data)
    lo, hi = store.date_range()
    end = hi
    start = max(lo, end - timedelta(days=args.days - 1))
    total = store.total_cost(start, end)
    print(f"Cost from {start} to {end}: ${total:,.2f}\n")
    table = store.cost_by(args.by, start, end, limit=args.top)
    for row in table.itertuples(index=False):
        print(f"  {str(row[0])[:48]:<48} ${row[1]:>12,.2f}")


def _window(store: CostStore, days: int):
    lo, hi = store.date_range()
    return max(lo, hi - timedelta(days=days - 1)), hi


def _cmd_trends(args: argparse.Namespace) -> None:
    store = CostStore(args.data)
    start, end = _window(store, args.days)
    df = analytics.compare_periods(store, args.by, start, end, limit=args.top)
    print(f"{start} to {end} vs the previous {args.days} days, by {args.by}\n")
    print(f"  {'':<44} {'current':>11} {'previous':>11} {'change':>11} {'%':>7}")
    for r in df.itertuples(index=False):
        pct = "new" if pd.isna(r.change_pct) else f"{r.change_pct:+.1f}%"
        print(f"  {str(r[0])[:44]:<44} {r.current_cost:>11,.2f} {r.previous_cost:>11,.2f} "
              f"{r.change:>+11,.2f} {pct:>7}")


def _cmd_anomalies(args: argparse.Namespace) -> None:
    store = CostStore(args.data)
    found = analytics.anomalies(store, args.by, recent_days=args.recent, baseline_days=args.baseline,
                                threshold=args.threshold, min_daily=args.min_daily)
    if not found:
        print("No anomalies above the threshold.")
        return
    print(f"Last {args.recent} days vs the {args.baseline} days before, by {args.by}\n")
    for a in found:
        ratio = "new" if a.ratio == float("inf") else f"x{a.ratio:.2f}"
        print(f"  {a.key[:44]:<44} {a.baseline_daily:>9,.2f}/day -> {a.recent_daily:>9,.2f}/day "
              f"{ratio:>7}  ~${a.extra_per_month:,.0f}/month extra")


def _cmd_forecast(args: argparse.Namespace) -> None:
    f = analytics.month_end_forecast(CostStore(args.data))
    print(f"Month {f.month}, data through {f.as_of} ({f.days_elapsed} of {f.days_in_month} days)")
    print(f"  Month to date:      ${f.month_to_date:,.2f}")
    print(f"  Daily run rate:     ${f.daily_run_rate:,.2f}")
    print(f"  Month-end forecast: ${f.forecast_month_end:,.2f}")
    if f.previous_month is not None:
        print(f"  Previous month:     ${f.previous_month:,.2f} ({f.change_vs_previous_pct:+.1f}%)")


def _cmd_pull(args: argparse.Namespace) -> None:
    from .azure_api import pull_subscription_costs

    end = date.fromisoformat(args.end) if args.end else date.today() - timedelta(days=1)
    start = date.fromisoformat(args.start) if args.start else end - timedelta(days=89)
    n = pull_subscription_costs(args.subscription, start, end, args.out)
    print(f"Pulled {n:,} rows for {start} to {end} into {args.out}/costs.parquet")


def _cmd_savings(args: argparse.Namespace) -> None:
    report = savings.run(CostStore(args.data), window_days=args.days)
    money = [f for f in report.findings if f.monthly_saving > 0]
    other = [f for f in report.findings if f.monthly_saving <= 0]
    print(f"Savings review as of {report.as_of} (last {report.window_days} days of cost)\n")
    print(f"  Estimated savings: ${report.total_monthly_saving:,.2f}/month "
          f"(${report.total_monthly_saving * 12:,.0f}/year) from {len(money)} findings\n")
    for f in money[:args.top]:
        print(f"  ${f.monthly_saving:>10,.2f}/mo  [{f.confidence:<6}] {f.title}: {f.resource}")
        print(f"  {'':>14}  {f.evidence}")
        print(f"  {'':>14}  -> {f.recommendation}")
    if other:
        rules = sorted({f.title for f in other})
        print(f"\n  Governance findings with no direct saving: {len(other)} ({', '.join(rules)})")
    for s in report.skipped:
        print(f"  Skipped: {s}")
    if args.out:
        frame = report.to_frame()
        if args.out.endswith(".json"):
            frame.to_json(args.out, orient="records", indent=2)
        else:
            frame.to_csv(args.out, index=False)
        print(f"\n  Wrote {len(frame)} findings to {args.out}")


def _cmd_inventory(args: argparse.Namespace) -> None:
    from .azure_api import pull_inventory

    n = pull_inventory(args.subscription, args.out)
    print(f"Wrote {n:,} resources to {args.out}/resources.parquet")


def _cmd_ask(args: argparse.Namespace) -> None:
    from .agent import FinOpsAgent, make_provider

    agent = FinOpsAgent(CostStore(args.data), make_provider(args.provider))
    questions = [args.question] if args.question else None
    if questions is None:
        print("FinOps agent (read-only). Ask about your costs; empty line to quit.")
    while True:
        q = questions.pop(0) if questions else (None if args.question else input("\n> ").strip())
        if not q:
            break
        print("\n" + agent.ask(q))
        if args.show_tools:
            for t in agent.tool_log:
                print(f"  [tool] {t['tool']} {t['args']}")
            agent.tool_log.clear()


def _cmd_mcp(args: argparse.Namespace) -> None:
    from .mcp_server import serve

    serve(args.data)


def _cmd_portal(args: argparse.Namespace) -> None:
    import os
    import subprocess
    import sys
    from pathlib import Path

    env = {**os.environ, "FINOPS_DATA": args.data}
    app = Path(__file__).with_name("portal.py")
    subprocess.run([sys.executable, "-m", "streamlit", "run", str(app), "--server.port", str(args.port),
                    "--server.address", args.address, "--browser.gatherUsageStats", "false", "--client.toolbarMode", "viewer"],
                   env=env, check=False)


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="finops", description="Read-only FinOps agent")
    sub = p.add_subparsers(dest="command", required=True)

    g = sub.add_parser("generate", help="Write synthetic FOCUS demo data")
    g.add_argument("--out", default="data/demo")
    g.add_argument("--days", type=int, default=120)
    g.add_argument("--end", help="Last day (YYYY-MM-DD); default is yesterday")
    g.add_argument("--seed", type=int, default=42)
    g.set_defaults(func=_cmd_generate)

    i = sub.add_parser("import", help="Import Azure cost files (FOCUS export or usage details CSV)")
    i.add_argument("source", help="Export file or folder (CSV, CSV.GZ, or Parquet)")
    i.add_argument("--out", default="data/azure")
    i.set_defaults(func=_cmd_import)

    s = sub.add_parser("summary", help="Show cost by a dimension")
    s.add_argument("--data", default="data/demo")
    s.add_argument("--by", default="service", choices=sorted(DIMENSIONS))
    s.add_argument("--days", type=int, default=30)
    s.add_argument("--top", type=int, default=15)
    s.set_defaults(func=_cmd_summary)

    t = sub.add_parser("trends", help="Compare the last N days with the N days before")
    t.add_argument("--data", default="data/demo")
    t.add_argument("--by", default="service", choices=sorted(DIMENSIONS))
    t.add_argument("--days", type=int, default=30)
    t.add_argument("--top", type=int, default=15)
    t.set_defaults(func=_cmd_trends)

    a = sub.add_parser("anomalies", help="Find recent cost spikes")
    a.add_argument("--data", default="data/demo")
    a.add_argument("--by", default="resource", choices=sorted(DIMENSIONS))
    a.add_argument("--recent", type=int, default=7)
    a.add_argument("--baseline", type=int, default=28)
    a.add_argument("--threshold", type=float, default=1.3)
    a.add_argument("--min-daily", type=float, default=1.0)
    a.set_defaults(func=_cmd_anomalies)

    f = sub.add_parser("forecast", help="Month-end forecast from the recent run rate")
    f.add_argument("--data", default="data/demo")
    f.set_defaults(func=_cmd_forecast)

    pl = sub.add_parser("pull", help="Pull costs directly from Azure (Cost Details API, read-only)")
    pl.add_argument("--subscription", required=True, help="Subscription ID")
    pl.add_argument("--start", help="YYYY-MM-DD; default 90 days before --end")
    pl.add_argument("--end", help="YYYY-MM-DD; default yesterday")
    pl.add_argument("--out", default="data/azure")
    pl.set_defaults(func=_cmd_pull)

    sv = sub.add_parser("savings", help="Find waste and estimate monthly savings (read-only)")
    sv.add_argument("--data", default="data/demo")
    sv.add_argument("--days", type=int, default=30)
    sv.add_argument("--top", type=int, default=20)
    sv.add_argument("--out", help="Write all findings to a .csv or .json file")
    sv.set_defaults(func=_cmd_savings)

    inv = sub.add_parser("inventory", help="Pull a resource inventory from Azure Resource Graph (read-only)")
    inv.add_argument("--subscription", required=True, action="append",
                     help="Subscription ID; repeat for several")
    inv.add_argument("--out", default="data/azure")
    inv.set_defaults(func=_cmd_inventory)

    ak = sub.add_parser("ask", help="Ask the AI agent about costs (read-only)")
    ak.add_argument("question", nargs="?", help="One question; omit for an interactive session")
    ak.add_argument("--data", default="data/demo")
    ak.add_argument("--provider", default="anthropic", choices=["anthropic", "azure-openai"])
    ak.add_argument("--show-tools", action="store_true", help="Print the tools the agent called")
    ak.set_defaults(func=_cmd_ask)

    mc = sub.add_parser("mcp", help="Serve the read-only tools over MCP (stdio)")
    mc.add_argument("--data", default="data/demo")
    mc.set_defaults(func=_cmd_mcp)

    po = sub.add_parser("portal", help="Run the web portal (Streamlit)")
    po.add_argument("--data", default="data/demo")
    po.add_argument("--port", type=int, default=8501)
    po.add_argument("--address", default="localhost")
    po.set_defaults(func=_cmd_portal)

    args = p.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
