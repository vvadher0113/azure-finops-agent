"""Cost explorer analytics: period comparison, top movers, anomalies, and forecast.

Every function returns plain numbers or DataFrames computed by SQL, so the
agent can quote them without inventing anything.
"""

from __future__ import annotations

import calendar
from dataclasses import asdict, dataclass
from datetime import date, timedelta

import pandas as pd

from .store import CostStore


def _previous_period(start: date, end: date) -> tuple[date, date]:
    length = (end - start).days + 1
    prev_end = start - timedelta(days=1)
    return prev_end - timedelta(days=length - 1), prev_end


def compare_periods(store: CostStore, dimension: str, start: date, end: date,
                    metric: str = "effective", limit: int = 20) -> pd.DataFrame:
    """Cost per key for [start, end] vs the equal-length period before it, largest change first."""
    prev_start, prev_end = _previous_period(start, end)
    expr, col = store._dimension(dimension), store._cost(metric)
    limit = max(1, min(int(limit), 500))
    sql = f"""
        WITH cur AS (
            SELECT coalesce({expr}, '(none)') AS k, sum({col}) AS cost FROM costs
            WHERE ChargePeriodStart::DATE BETWEEN ? AND ? GROUP BY 1),
        prev AS (
            SELECT coalesce({expr}, '(none)') AS k, sum({col}) AS cost FROM costs
            WHERE ChargePeriodStart::DATE BETWEEN ? AND ? GROUP BY 1)
        SELECT coalesce(cur.k, prev.k) AS {dimension},
               round(coalesce(cur.cost, 0), 2) AS current_cost,
               round(coalesce(prev.cost, 0), 2) AS previous_cost,
               round(coalesce(cur.cost, 0) - coalesce(prev.cost, 0), 2) AS change,
               CASE WHEN coalesce(prev.cost, 0) = 0 THEN NULL
                    ELSE round(100 * (coalesce(cur.cost, 0) - prev.cost) / prev.cost, 1) END AS change_pct
        FROM cur FULL OUTER JOIN prev ON cur.k = prev.k
        ORDER BY abs(coalesce(cur.cost, 0) - coalesce(prev.cost, 0)) DESC
        LIMIT {limit}"""
    return store.con.execute(sql, [start, end, prev_start, prev_end]).df()


@dataclass
class Anomaly:
    key: str
    recent_daily: float
    baseline_daily: float
    ratio: float
    extra_per_month: float


def anomalies(store: CostStore, dimension: str = "resource", as_of: date | None = None,
              recent_days: int = 7, baseline_days: int = 28, threshold: float = 1.3,
              min_daily: float = 1.0) -> list[Anomaly]:
    """Keys whose recent daily average is at least `threshold` times their baseline average."""
    as_of = as_of or store.date_range()[1]
    recent_start = as_of - timedelta(days=recent_days - 1)
    base_end = recent_start - timedelta(days=1)
    base_start = base_end - timedelta(days=baseline_days - 1)
    expr = store._dimension(dimension)
    sql = f"""
        WITH d AS (
            SELECT coalesce({expr}, '(none)') AS k, ChargePeriodStart::DATE AS day,
                   sum(EffectiveCost) AS cost
            FROM costs WHERE ChargePeriodStart::DATE BETWEEN ? AND ? GROUP BY 1, 2)
        SELECT k,
               sum(CASE WHEN day >= ? THEN cost ELSE 0 END) / ? AS recent,
               sum(CASE WHEN day <= ? THEN cost ELSE 0 END) / ? AS baseline
        FROM d GROUP BY k"""
    rows = store.con.execute(sql, [base_start, as_of, recent_start, recent_days,
                                   base_end, baseline_days]).fetchall()
    out = []
    for k, recent, baseline in rows:
        if recent < min_daily:
            continue
        if baseline <= 0:
            ratio = float("inf")
        else:
            ratio = recent / baseline
        if ratio >= threshold:
            out.append(Anomaly(str(k), round(recent, 2), round(baseline, 2),
                               round(ratio, 2) if ratio != float("inf") else ratio,
                               round((recent - baseline) * 30, 2)))
    return sorted(out, key=lambda a: a.extra_per_month, reverse=True)


@dataclass
class Forecast:
    month: str
    as_of: str
    days_elapsed: int
    days_in_month: int
    month_to_date: float
    daily_run_rate: float
    forecast_month_end: float
    previous_month: float | None
    change_vs_previous_pct: float | None

    def as_dict(self) -> dict:
        return asdict(self)


def month_end_forecast(store: CostStore, as_of: date | None = None,
                       run_rate_days: int = 7) -> Forecast:
    """Month-to-date actual plus the recent daily run rate for the remaining days.

    The run rate uses the last `run_rate_days` days available (fewer early in a
    month or when data is short), which resists one-off purchases better than
    a straight extrapolation of month-to-date.
    """
    as_of = as_of or store.date_range()[1]
    first = as_of.replace(day=1)
    days_in_month = calendar.monthrange(as_of.year, as_of.month)[1]
    elapsed = (as_of - first).days + 1
    mtd = store.total_cost(first, as_of)

    lo, _ = store.date_range()
    rr_start = max(lo, as_of - timedelta(days=run_rate_days - 1))
    rr_days = (as_of - rr_start).days + 1
    usage = store.con.execute(
        "SELECT coalesce(sum(EffectiveCost), 0) FROM costs "
        "WHERE ChargePeriodStart::DATE BETWEEN ? AND ? "
        "AND lower(replace(coalesce(ChargeFrequency, ''), '-', '')) <> 'onetime'",
        [rr_start, as_of]).fetchone()[0]
    run_rate = float(usage) / rr_days
    forecast = mtd + run_rate * (days_in_month - elapsed)

    prev_last = first - timedelta(days=1)
    prev_first = prev_last.replace(day=1)
    previous = store.total_cost(prev_first, prev_last) if prev_first >= lo else None
    change = None
    if previous:
        change = round(100 * (forecast - previous) / previous, 1)
    return Forecast(
        month=first.strftime("%Y-%m"), as_of=as_of.isoformat(), days_elapsed=elapsed,
        days_in_month=days_in_month, month_to_date=round(mtd, 2),
        daily_run_rate=round(run_rate, 2), forecast_month_end=round(forecast, 2),
        previous_month=previous, change_vs_previous_pct=change)
