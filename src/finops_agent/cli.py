"""Command line entry point: finops <command>."""

from __future__ import annotations

import argparse
from datetime import date, timedelta

from . import synthetic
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

    args = p.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()
