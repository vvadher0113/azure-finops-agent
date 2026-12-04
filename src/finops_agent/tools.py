"""Read-only tools the agent (and the MCP server) can call.

Each tool is a plain function over the CostStore that returns JSON-ready data.
The model chooses tools and explains results; it never writes SQL and never
gets a tool that changes anything.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Callable

from . import analytics, savings
from .store import DIMENSIONS, CostStore


def _d(value: str | None, default: date) -> date:
    return date.fromisoformat(value) if value else default


class FinOpsTools:
    def __init__(self, store: CostStore):
        self.store = store

    # -- helpers ---------------------------------------------------------------
    def _window(self, start: str | None, end: str | None, days: int = 30) -> tuple[date, date]:
        lo, hi = self.store.date_range()
        e = _d(end, hi)
        s = _d(start, max(lo, e - timedelta(days=days - 1)))
        if s > e:
            raise ValueError("start must be on or before end")
        return s, e

    # -- tools -----------------------------------------------------------------
    def get_data_range(self) -> dict:
        lo, hi = self.store.date_range()
        providers = self.store.cost_by("provider", lo, hi, limit=50)["provider"].tolist()
        return {"first_day": lo.isoformat(), "last_day": hi.isoformat(), "providers": providers,
                "dimensions": sorted(DIMENSIONS)}

    def total_cost(self, start: str | None = None, end: str | None = None) -> dict:
        s, e = self._window(start, end)
        return {"start": s.isoformat(), "end": e.isoformat(), "total_cost": self.store.total_cost(s, e),
                "currency": "USD"}

    def cost_by(self, dimension: str, start: str | None = None, end: str | None = None,
                limit: int = 15) -> dict:
        s, e = self._window(start, end)
        df = self.store.cost_by(dimension, s, e, limit=limit)
        return {"start": s.isoformat(), "end": e.isoformat(), "dimension": dimension,
                "rows": df.to_dict("records")}

    def compare_periods(self, dimension: str, days: int = 30, limit: int = 15) -> dict:
        days = max(1, min(int(days), 365))
        s, e = self._window(None, None, days)
        df = analytics.compare_periods(self.store, dimension, s, e, limit=limit)
        return {"current_period": f"{s} to {e}", "compared_with": f"the previous {days} days",
                "dimension": dimension, "rows": df.where(df.notna(), None).to_dict("records")}

    def find_anomalies(self, dimension: str = "resource", recent_days: int = 7) -> dict:
        found = analytics.anomalies(self.store, dimension, recent_days=max(1, min(int(recent_days), 60)))
        return {"dimension": dimension, "recent_days": recent_days,
                "anomalies": [{"key": a.key, "recent_daily": a.recent_daily,
                               "baseline_daily": a.baseline_daily,
                               "ratio": None if a.ratio == float("inf") else a.ratio,
                               "extra_per_month": a.extra_per_month} for a in found]}

    def forecast_month_end(self) -> dict:
        return analytics.month_end_forecast(self.store).as_dict()

    def savings_findings(self, rule: str | None = None, min_saving: float = 0.0,
                         limit: int = 20) -> dict:
        report = savings.run(self.store)
        items = [f for f in report.findings
                 if (rule is None or f.rule == rule) and f.monthly_saving >= min_saving]
        return {"as_of": report.as_of, "total_monthly_saving": report.total_monthly_saving,
                "count": len(items), "findings": [f.as_dict() for f in items[:max(1, min(limit, 100))]],
                "skipped": report.skipped}

    def explain_resource(self, name: str) -> dict:
        lo, hi = self.store.date_range()
        start = max(lo, hi - timedelta(days=29))
        daily = self.store.con.execute(
            "SELECT ChargePeriodStart::DATE AS day, round(sum(EffectiveCost), 2) AS cost, "
            "any_value(ServiceName) AS service, any_value(SkuId) AS sku, "
            "any_value(x_ResourceGroupName) AS resource_group, any_value(SubAccountName) AS subscription "
            "FROM costs WHERE lower(ResourceName) = lower(?) AND ChargePeriodStart::DATE BETWEEN ? AND ? "
            "GROUP BY 1 ORDER BY 1", [name, start, hi]).df()
        if daily.empty:
            return {"name": name, "found": False,
                    "hint": "No cost rows for that name in the last 30 days; try cost_by(resource)."}
        first = daily.iloc[0]
        findings = [f.as_dict() for f in savings.run(self.store).findings
                    if f.resource.lower() == name.lower()]
        return {"name": name, "found": True, "service": first["service"], "sku": first["sku"],
                "resource_group": first["resource_group"], "subscription": first["subscription"],
                "last_30_days_cost": round(float(daily["cost"].sum()), 2),
                "first_day_cost": float(daily["cost"].iloc[0]),
                "last_day_cost": float(daily["cost"].iloc[-1]),
                "findings": findings}


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    schema: dict
    method: str


_DIM = {"type": "string", "enum": sorted(DIMENSIONS)}
_DATE = {"type": "string", "description": "YYYY-MM-DD; defaults to the last 30 days of data"}

TOOL_SPECS: list[ToolSpec] = [
    ToolSpec("get_data_range", "Date range, providers, and dimensions available. Call first.",
             {"type": "object", "properties": {}}, "get_data_range"),
    ToolSpec("total_cost", "Total cost for a date range.",
             {"type": "object", "properties": {"start": _DATE, "end": _DATE}}, "total_cost"),
    ToolSpec("cost_by", "Cost grouped by one dimension, largest first.",
             {"type": "object", "properties": {"dimension": _DIM, "start": _DATE, "end": _DATE,
                                               "limit": {"type": "integer", "minimum": 1, "maximum": 100}},
              "required": ["dimension"]}, "cost_by"),
    ToolSpec("compare_periods", "Last N days vs the N days before, by dimension, largest change first.",
             {"type": "object", "properties": {"dimension": _DIM,
                                               "days": {"type": "integer", "minimum": 1, "maximum": 365},
                                               "limit": {"type": "integer", "minimum": 1, "maximum": 100}},
              "required": ["dimension"]}, "compare_periods"),
    ToolSpec("find_anomalies", "Keys whose recent daily cost jumped at least 30% over their baseline.",
             {"type": "object", "properties": {"dimension": _DIM,
                                               "recent_days": {"type": "integer", "minimum": 1, "maximum": 60}}},
             "find_anomalies"),
    ToolSpec("forecast_month_end", "Month-to-date cost and the month-end forecast from the recent run rate.",
             {"type": "object", "properties": {}}, "forecast_month_end"),
    ToolSpec("savings_findings", "Waste findings with evidence, confidence, and estimated monthly saving.",
             {"type": "object", "properties": {
                 "rule": {"type": "string", "enum": ["unattached_disk", "stopped_not_deallocated", "oversized_vm",
                                                     "empty_app_service_plan", "unassociated_public_ip",
                                                     "inactive_seats", "cost_spike", "missing_cost_center_tag"]},
                 "min_saving": {"type": "number", "minimum": 0},
                 "limit": {"type": "integer", "minimum": 1, "maximum": 100}}}, "savings_findings"),
    ToolSpec("explain_resource", "Cost, SKU, location, and findings for one resource by name.",
             {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]},
             "explain_resource"),
]


def call_tool(tools: FinOpsTools, name: str, args: dict[str, Any]) -> dict:
    """Run a tool by name. Errors come back as data so the model can correct itself."""
    spec = next((t for t in TOOL_SPECS if t.name == name), None)
    if spec is None:
        return {"error": f"Unknown tool '{name}'"}
    allowed = set(spec.schema.get("properties", {}))
    clean = {k: v for k, v in (args or {}).items() if k in allowed}
    fn: Callable[..., dict] = getattr(tools, spec.method)
    try:
        return fn(**clean)
    except (ValueError, TypeError) as exc:
        return {"error": str(exc)}
