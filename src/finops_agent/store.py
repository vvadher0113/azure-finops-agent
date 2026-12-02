"""Data layer: DuckDB views over FOCUS Parquet files.

The agent never writes SQL. It calls the functions here, which only accept
whitelisted dimensions and parameterized values, so a prompt cannot turn into
an arbitrary query.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import duckdb
import pandas as pd

from .synthetic import FOCUS_COLUMNS

# Dimension name -> SQL expression over the costs view. Nothing else is allowed.
DIMENSIONS = {
    "provider": "ProviderName",
    "service": "ServiceName",
    "service_category": "ServiceCategory",
    "subscription": "SubAccountName",
    "resource_group": "x_ResourceGroupName",
    "resource": "ResourceName",
    "region": "RegionId",
    "charge_category": "ChargeCategory",
    "tag_app": "json_extract_string(Tags, '$.app')",
    "tag_env": "json_extract_string(Tags, '$.env')",
    "tag_owner": "json_extract_string(Tags, '$.owner')",
    "tag_cost_center": "json_extract_string(Tags, '$.costCenter')",
}

COST_COLUMNS = {"billed": "BilledCost", "effective": "EffectiveCost", "list": "ListCost"}


class CostStore:
    """Read-only access to cost, inventory, and seat data."""

    def __init__(self, data_dir: str | Path):
        self.data_dir = Path(data_dir)
        costs = self.data_dir / "costs.parquet"
        if not costs.exists():
            raise FileNotFoundError(
                f"No costs.parquet in {self.data_dir}. Run 'finops generate' or 'finops import' first.")
        self.con = duckdb.connect(database=":memory:")
        self._view("costs", costs)
        for name in ("resources", "seats"):
            path = self.data_dir / f"{name}.parquet"
            if path.exists():
                self._view(name, path)

    def _view(self, name: str, path: Path) -> None:
        # Paths come from our own directory, not from user or model input.
        safe = str(path).replace("'", "''")
        self.con.execute(f"CREATE VIEW {name} AS SELECT * FROM read_parquet('{safe}')")

    def has_table(self, name: str) -> bool:
        rows = self.con.execute(
            "SELECT 1 FROM information_schema.tables WHERE table_name = ?", [name]).fetchall()
        return bool(rows)

    # ---- helpers -------------------------------------------------------------

    @staticmethod
    def _dimension(name: str) -> str:
        if name not in DIMENSIONS:
            raise ValueError(f"Unknown dimension '{name}'. Allowed: {', '.join(sorted(DIMENSIONS))}")
        return DIMENSIONS[name]

    @staticmethod
    def _cost(metric: str) -> str:
        if metric not in COST_COLUMNS:
            raise ValueError(f"Unknown metric '{metric}'. Allowed: {', '.join(COST_COLUMNS)}")
        return COST_COLUMNS[metric]

    def date_range(self) -> tuple[date, date]:
        lo, hi = self.con.execute(
            "SELECT min(ChargePeriodStart)::DATE, max(ChargePeriodStart)::DATE FROM costs").fetchone()
        return lo, hi

    # ---- queries ---------------------------------------------------------------

    def total_cost(self, start: date, end: date, metric: str = "effective") -> float:
        """Total cost for start <= day <= end."""
        col = self._cost(metric)
        (value,) = self.con.execute(
            f"SELECT coalesce(sum({col}), 0) FROM costs "
            "WHERE ChargePeriodStart::DATE BETWEEN ? AND ?", [start, end]).fetchone()
        return round(float(value), 2)

    def cost_by(self, dimension: str, start: date, end: date, metric: str = "effective",
                limit: int = 20) -> pd.DataFrame:
        """Cost grouped by one whitelisted dimension, largest first."""
        expr, col = self._dimension(dimension), self._cost(metric)
        limit = max(1, min(int(limit), 500))
        return self.con.execute(
            f"SELECT coalesce({expr}, '(none)') AS {dimension}, round(sum({col}), 2) AS cost "
            "FROM costs WHERE ChargePeriodStart::DATE BETWEEN ? AND ? "
            f"GROUP BY 1 ORDER BY cost DESC LIMIT {limit}", [start, end]).df()

    def daily_series(self, start: date, end: date, dimension: str | None = None,
                     metric: str = "effective") -> pd.DataFrame:
        """Daily cost, optionally split by one dimension."""
        col = self._cost(metric)
        if dimension:
            expr = self._dimension(dimension)
            return self.con.execute(
                f"SELECT ChargePeriodStart::DATE AS day, coalesce({expr}, '(none)') AS {dimension}, "
                f"round(sum({col}), 2) AS cost FROM costs "
                "WHERE ChargePeriodStart::DATE BETWEEN ? AND ? GROUP BY 1, 2 ORDER BY 1, 3 DESC",
                [start, end]).df()
        return self.con.execute(
            f"SELECT ChargePeriodStart::DATE AS day, round(sum({col}), 2) AS cost FROM costs "
            "WHERE ChargePeriodStart::DATE BETWEEN ? AND ? GROUP BY 1 ORDER BY 1",
            [start, end]).df()


def import_azure_focus_export(source: str | Path, out_dir: str | Path) -> int:
    """Normalize an Azure Cost Management FOCUS export (CSV, CSV.GZ, or Parquet) into costs.parquet.

    Columns the export lacks are filled with NULL so every query works on real
    and synthetic data alike. Returns the number of rows written.
    """
    source = Path(source)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    files = sorted(source.rglob("*")) if source.is_dir() else [source]
    files = [f for f in files if f.suffix in {".csv", ".gz", ".parquet"}]
    if not files:
        raise FileNotFoundError(f"No .csv, .csv.gz, or .parquet files under {source}")

    con = duckdb.connect(database=":memory:")
    frames = []
    for f in files:
        reader = "read_parquet" if f.suffix == ".parquet" else "read_csv_auto"
        frames.append(con.execute(f"SELECT * FROM {reader}(?)", [str(f)]).df())
    raw = pd.concat(frames, ignore_index=True)

    df = pd.DataFrame({c: raw[c] if c in raw.columns else None for c in FOCUS_COLUMNS})
    for c in ("BillingPeriodStart", "ChargePeriodStart", "ChargePeriodEnd"):
        df[c] = pd.to_datetime(df[c], utc=True).dt.tz_localize(None)
    for c in ("ListCost", "BilledCost", "EffectiveCost", "ConsumedQuantity"):
        df[c] = pd.to_numeric(df[c], errors="coerce")
    df["x_SourceSystem"] = df["x_SourceSystem"].fillna("Azure")
    df.to_parquet(out / "costs.parquet", index=False)
    return len(df)
