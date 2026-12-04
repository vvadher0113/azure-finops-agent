"""Savings rules: find waste, attach cost and evidence, estimate the monthly saving.

Rules read three tables:

* costs      FOCUS cost rows (always present)
* resources  an inventory snapshot shaped like Azure Resource Graph output
* seats      developer-tool seat assignments with last activity

A rule whose table is missing is skipped and reported as skipped, so the same
code runs on real data with partial inputs. Every finding carries the numbers
it was built from; nothing is estimated by a model.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta

import pandas as pd

from .analytics import anomalies
from .store import CostStore

INACTIVE_SEAT_DAYS = 60
OVERSIZED_CPU_PERCENT = 5.0
DOWNSIZE_SAVING_SHARE = 0.5  # one VM size down roughly halves compute cost


@dataclass
class Finding:
    rule: str
    title: str
    resource: str
    category: str
    evidence: str
    recommendation: str
    confidence: str  # High, Medium, Low
    monthly_cost: float
    monthly_saving: float
    subscription: str | None = None
    resource_group: str | None = None
    owner: str | None = None

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass
class SavingsReport:
    as_of: str
    window_days: int
    findings: list[Finding] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)

    @property
    def total_monthly_saving(self) -> float:
        return round(sum(f.monthly_saving for f in self.findings), 2)

    def by_rule(self) -> pd.DataFrame:
        if not self.findings:
            return pd.DataFrame(columns=["rule", "findings", "monthly_saving"])
        df = pd.DataFrame([f.as_dict() for f in self.findings])
        return (df.groupby("rule").agg(findings=("rule", "size"), monthly_saving=("monthly_saving", "sum"))
                .round(2).sort_values("monthly_saving", ascending=False).reset_index())

    def to_frame(self) -> pd.DataFrame:
        return pd.DataFrame([f.as_dict() for f in self.findings])


def _monthly_cost_by_resource(store: CostStore, start: date, end: date) -> dict[str, float]:
    """30-day-normalized cost per lower-cased ResourceId."""
    days = (end - start).days + 1
    rows = store.con.execute(
        "SELECT lower(ResourceId), sum(EffectiveCost) FROM costs "
        "WHERE ResourceId IS NOT NULL AND ChargePeriodStart::DATE BETWEEN ? AND ? GROUP BY 1",
        [start, end]).fetchall()
    return {rid: round(float(cost) * 30 / days, 2) for rid, cost in rows}


def _tags(raw) -> dict:
    try:
        parsed = json.loads(raw) if isinstance(raw, str) else (raw or {})
        return parsed if isinstance(parsed, dict) else {}
    except (TypeError, ValueError):
        return {}


def _is_false(value) -> bool:
    """True only for an explicit false; None and NaN mean unknown."""
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return False
    return not bool(value)


def _base(row, cost: float) -> dict:
    tags = _tags(row.get("Tags"))
    return {
        "resource": row["ResourceName"],
        "subscription": row.get("SubAccountName"),
        "resource_group": row.get("ResourceGroupName"),
        "owner": tags.get("owner"),
        "monthly_cost": cost,
    }


def _inventory_rules(inv: pd.DataFrame, cost: dict[str, float]) -> list[Finding]:
    out: list[Finding] = []
    for row in inv.to_dict("records"):
        rid = str(row["ResourceId"]).lower()
        c = cost.get(rid, 0.0)
        service = row.get("ServiceName")
        state = row.get("State")
        tags = _tags(row.get("Tags"))

        if service == "Managed Disks" and _is_false(row.get("Attached")):
            out.append(Finding(rule="unattached_disk", title="Unattached managed disk",
                               category="Storage",
                               evidence=f"Disk state {state}; SKU {row.get('SkuId')}",
                               recommendation="Snapshot if unsure, then delete after owner confirms",
                               confidence="High", monthly_saving=c, **_base(row, c)))
        elif service == "Virtual Machines" and state == "Stopped":
            out.append(Finding(rule="stopped_not_deallocated", title="VM stopped but still billed",
                               category="Compute",
                               evidence="Power state Stopped (not deallocated); compute still billed",
                               recommendation="Deallocate, or delete if no longer needed",
                               confidence="High", monthly_saving=c, **_base(row, c)))
        elif (service == "Virtual Machines" and state == "Running"
              and row.get("AvgCpu7d") is not None and pd.notna(row.get("AvgCpu7d"))
              and float(row["AvgCpu7d"]) < OVERSIZED_CPU_PERCENT):
            saving = round(c * DOWNSIZE_SAVING_SHARE, 2)
            out.append(Finding(rule="oversized_vm", title="Oversized VM",
                               category="Compute",
                               evidence=f"Average CPU {float(row['AvgCpu7d']):.1f}% over 7 days on {row.get('SkuId')}",
                               recommendation="Resize one size down (or to a burstable SKU) after checking memory",
                               confidence="Medium", monthly_saving=saving, **_base(row, c)))
        elif service == "Azure App Service" and row.get("ChildCount") == 0:
            out.append(Finding(rule="empty_app_service_plan", title="App Service plan with no apps",
                               category="Compute",
                               evidence=f"0 apps on plan {row.get('SkuId')}",
                               recommendation="Delete the plan after owner confirms",
                               confidence="High", monthly_saving=c, **_base(row, c)))
        elif service == "Public IP Addresses" and state == "Unassociated":
            out.append(Finding(rule="unassociated_public_ip", title="Public IP not associated",
                               category="Networking",
                               evidence="Not attached to any NIC, load balancer, or NAT gateway",
                               recommendation="Delete after owner confirms",
                               confidence="High", monthly_saving=c, **_base(row, c)))

        if "costCenter" not in tags:
            out.append(Finding(rule="missing_cost_center_tag", title="Missing costCenter tag",
                               category="Governance",
                               evidence="Resource has no costCenter tag, so its cost cannot be allocated",
                               recommendation="Add costCenter and owner tags; enforce with policy",
                               confidence="High", monthly_saving=0.0, **_base(row, c)))
    return out


def _seat_rules(seats: pd.DataFrame, as_of: date) -> list[Finding]:
    cutoff = pd.Timestamp(as_of - timedelta(days=INACTIVE_SEAT_DAYS))
    inactive = seats[pd.to_datetime(seats["LastActivityDate"]) < cutoff]
    out = []
    for (provider, product), group in inactive.groupby(["ProviderName", "ProductName"]):
        total = int((seats["ProductName"] == product).sum())
        price = float(group["MonthlyPrice"].iloc[0])
        saving = round(len(group) * price, 2)
        out.append(Finding(
            rule="inactive_seats", title="Inactive seats", resource=product,
            category="Developer tools",
            evidence=f"{len(group)} of {total} seats with no activity in {INACTIVE_SEAT_DAYS}+ days "
                     f"at ${price:,.0f}/seat/month",
            recommendation="Confirm with each team, then remove or reassign the seats",
            confidence="Medium", monthly_cost=round(total * price, 2), monthly_saving=saving,
            subscription=provider))
    return out


def _spike_rules(store: CostStore, as_of: date) -> list[Finding]:
    out = []
    seen = set()
    for recent in (7, 21):  # catch fresh spikes and ones that started a few weeks ago
        for a in anomalies(store, "resource", as_of=as_of, recent_days=recent):
            if a.key in seen:
                continue
            seen.add(a.key)
            ratio = "new spend" if a.ratio == float("inf") else f"{a.ratio:.2f}x"
            out.append(Finding(
                rule="cost_spike", title="Cost spike", resource=a.key, category="Anomaly",
                evidence=f"Last {recent} days at ${a.recent_daily:,.2f}/day vs ${a.baseline_daily:,.2f}/day before ({ratio})",
                recommendation="Find the change (scale-out, SKU, logging) and confirm it is intended",
                confidence="Medium", monthly_cost=round(a.recent_daily * 30, 2),
                monthly_saving=a.extra_per_month))
    return out


def run(store: CostStore, as_of: date | None = None, window_days: int = 30) -> SavingsReport:
    """Run every rule that has the data it needs."""
    as_of = as_of or store.date_range()[1]
    start = max(store.date_range()[0], as_of - timedelta(days=window_days - 1))
    report = SavingsReport(as_of=as_of.isoformat(), window_days=window_days)
    cost = _monthly_cost_by_resource(store, start, as_of)

    if store.has_table("resources"):
        inv = store.con.execute("SELECT * FROM resources").df()
        report.findings += _inventory_rules(inv, cost)
    else:
        report.skipped.append("inventory rules (no resources.parquet; run 'finops inventory')")

    if store.has_table("seats"):
        report.findings += _seat_rules(store.con.execute("SELECT * FROM seats").df(), as_of)
    else:
        report.skipped.append("seat rules (no seats.parquet)")

    report.findings += _spike_rules(store, as_of)
    report.findings.sort(key=lambda f: f.monthly_saving, reverse=True)
    return report
