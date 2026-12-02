"""Synthetic FOCUS cost data for demos and tests.

Generates three tables for a fictional company, Contoso Dental:

* costs.parquet      Daily charges in FOCUS 1.x columns (Azure plus GitHub,
                     Anthropic, and Replit).
* resources.parquet  An inventory snapshot, shaped like Azure Resource Graph
                     output, that the savings rules read.
* seats.parquet      Seat assignments and last activity for developer tools.

The data is deterministic for a given seed and contains planted findings
(listed in findings.json) so the rules and the agent can be tested against
known answers. All names, IDs, and prices are illustrative.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

BILLING_ACCOUNT = "contoso-dental-ea"
CURRENCY = "USD"

SUBSCRIPTIONS = {
    "sub-prod": ("00000000-0000-0000-0000-00000000a001", "Contoso Prod"),
    "sub-nonprod": ("00000000-0000-0000-0000-00000000a002", "Contoso NonProd"),
    "sub-shared": ("00000000-0000-0000-0000-00000000a003", "Contoso Shared Services"),
}

# Illustrative monthly list prices for developer tools (USD per seat).
SEAT_PRICES = {
    ("GitHub", "GitHub Enterprise"): 21.0,
    ("GitHub", "GitHub Copilot Business"): 19.0,
    ("GitHub", "GitHub Copilot Enterprise"): 39.0,
    ("Anthropic", "Claude Team Premium Seat"): 150.0,
    ("Replit", "Replit Teams Seat"): 40.0,
}

FOCUS_COLUMNS = [
    "BillingAccountId",
    "BillingCurrency",
    "BillingPeriodStart",
    "ChargePeriodStart",
    "ChargePeriodEnd",
    "ChargeCategory",
    "ChargeFrequency",
    "ChargeDescription",
    "PricingCategory",
    "ProviderName",
    "PublisherName",
    "ServiceCategory",
    "ServiceName",
    "SubAccountId",
    "SubAccountName",
    "RegionId",
    "ResourceId",
    "ResourceName",
    "ResourceType",
    "SkuId",
    "ConsumedQuantity",
    "ConsumedUnit",
    "ListCost",
    "BilledCost",
    "EffectiveCost",
    "Tags",
    "x_ResourceGroupName",
    "x_SourceSystem",
]


@dataclass
class AzureResource:
    name: str
    sub: str
    rg: str
    resource_type: str
    service_name: str
    service_category: str
    sku: str
    daily_cost: float
    unit: str = "Hours"
    region: str = "westus2"
    tags: dict = field(default_factory=dict)
    weekday_only: bool = False
    # Inventory properties used by the savings rules.
    state: str = "Running"
    attached: bool | None = None
    avg_cpu_7d: float | None = None
    child_count: int | None = None

    @property
    def subscription_id(self) -> str:
        return SUBSCRIPTIONS[self.sub][0]

    @property
    def resource_id(self) -> str:
        provider = {
            "Virtual Machines": "microsoft.compute/virtualmachines",
            "Managed Disks": "microsoft.compute/disks",
            "Azure Kubernetes Service": "microsoft.containerservice/managedclusters",
            "Storage": "microsoft.storage/storageaccounts",
            "Azure SQL Database": "microsoft.sql/servers/databases",
            "Azure App Service": "microsoft.web/serverfarms",
            "Azure Firewall": "microsoft.network/azurefirewalls",
            "Log Analytics": "microsoft.operationalinsights/workspaces",
            "Microsoft Defender for Cloud": "microsoft.security/pricings",
            "Azure OpenAI": "microsoft.cognitiveservices/accounts",
            "Public IP Addresses": "microsoft.network/publicipaddresses",
            "Azure Container Registry": "microsoft.containerregistry/registries",
            "Key Vault": "microsoft.keyvault/vaults",
            "Azure Monitor": "microsoft.insights/components",
            "VPN Gateway": "microsoft.network/virtualnetworkgateways",
        }[self.service_name]
        return (
            f"/subscriptions/{self.subscription_id}/resourcegroups/{self.rg}"
            f"/providers/{provider}/{self.name}"
        )


def _tags(app: str, env: str, owner: str, cost_center: str | None = "CC-1001") -> dict:
    tags = {"app": app, "env": env, "owner": owner}
    if cost_center:
        tags["costCenter"] = cost_center
    return tags


def default_azure_estate() -> list[AzureResource]:
    """A small but realistic estate with planted waste."""
    r: list[AzureResource] = []
    shared = _tags("platform", "shared", "platform-team", "CC-1000")

    # Shared services (hub)
    r += [
        AzureResource("afw-hub-wus2", "sub-shared", "rg-hub-network", "azurefirewalls",
                      "Azure Firewall", "Networking", "Premium", 62.0, tags=shared),
        AzureResource("vpng-hub-wus2", "sub-shared", "rg-hub-network", "virtualnetworkgateways",
                      "VPN Gateway", "Networking", "VpnGw2AZ", 16.5, tags=shared),
        AzureResource("law-platform", "sub-shared", "rg-hub-monitor", "workspaces",
                      "Log Analytics", "Management and Governance", "PerGB2018", 38.0,
                      unit="GB", tags=shared),
        AzureResource("defender-servers", "sub-shared", "rg-hub-security", "pricings",
                      "Microsoft Defender for Cloud", "Security", "Servers P2", 21.0, tags=shared),
        AzureResource("acrplatformprod", "sub-shared", "rg-hub-registry", "registries",
                      "Azure Container Registry", "Containers", "Premium", 1.67, tags=shared),
        AzureResource("kv-platform", "sub-shared", "rg-hub-security", "vaults",
                      "Key Vault", "Security", "Standard", 0.6, unit="Operations", tags=shared),
    ]

    # Production workloads
    for app, owner, cc in [("ordering", "team-ordering", "CC-2001"),
                           ("imaging", "team-imaging", "CC-2002"),
                           ("portal", "team-portal", "CC-2003")]:
        t = _tags(app, "prod", owner, cc)
        rg = f"rg-{app}-prod"
        r += [
            AzureResource(f"sql-{app}-prod", "sub-prod", rg, "databases", "Azure SQL Database",
                          "Databases", "GP_Gen5_8", 44.0, tags=t),
            AzureResource(f"st{app}prod", "sub-prod", rg, "storageaccounts", "Storage",
                          "Storage", "Standard_ZRS", 9.5, unit="GB/Month", tags=t),
            AzureResource(f"asp-{app}-prod", "sub-prod", rg, "serverfarms", "Azure App Service",
                          "Compute", "P2v3", 13.4, tags=t, child_count=3),
            AzureResource(f"appi-{app}-prod", "sub-prod", rg, "components", "Azure Monitor",
                          "Management and Governance", "Workspace-based", 4.2, unit="GB", tags=t),
        ]
    for i in range(1, 4):
        r.append(AzureResource(f"vm-erp-app{i:02d}", "sub-prod", "rg-erp-prod", "virtualmachines",
                               "Virtual Machines", "Compute", "Standard_D8s_v5", 9.2,
                               tags=_tags("erp", "prod", "team-erp", "CC-2004"),
                               avg_cpu_7d=38.0 + i * 4))
    # Planted: oversized VM (very low CPU)
    r.append(AzureResource("vm-erp-batch01", "sub-prod", "rg-erp-prod", "virtualmachines",
                           "Virtual Machines", "Compute", "Standard_E16s_v5", 24.2,
                           tags=_tags("erp", "prod", "team-erp", "CC-2004"), avg_cpu_7d=3.1))
    # AKS (spike is applied in the generator)
    r.append(AzureResource("aks-platform-prod", "sub-prod", "rg-aks-prod", "managedclusters",
                           "Azure Kubernetes Service", "Containers", "Standard_D8ds_v5 x6", 66.0,
                           tags=_tags("platform", "prod", "platform-team", "CC-1000")))
    r.append(AzureResource("oai-assist-prod", "sub-prod", "rg-ai-prod", "accounts", "Azure OpenAI",
                           "AI and Machine Learning", "GPT-4o-Standard", 27.0, unit="1K Tokens",
                           tags=_tags("assistant", "prod", "team-ai", "CC-2005")))

    # Non-production
    for app in ["ordering", "imaging", "portal"]:
        t = _tags(app, "dev", f"team-{app}", "CC-3001")
        rg = f"rg-{app}-dev"
        r += [
            AzureResource(f"sql-{app}-dev", "sub-nonprod", rg, "databases", "Azure SQL Database",
                          "Databases", "GP_Gen5_2", 11.0, tags=t),
            AzureResource(f"vm-{app}-dev01", "sub-nonprod", rg, "virtualmachines",
                          "Virtual Machines", "Compute", "Standard_D4s_v5", 4.6, tags=t,
                          weekday_only=True, avg_cpu_7d=22.0),
        ]
    r.append(AzureResource("aks-platform-dev", "sub-nonprod", "rg-aks-dev", "managedclusters",
                           "Azure Kubernetes Service", "Containers", "Standard_D4ds_v5 x3", 16.5,
                           tags=_tags("platform", "dev", "platform-team", "CC-1000")))
    # Planted: VM stopped but not deallocated (still billed for compute)
    r.append(AzureResource("vm-legacy-test01", "sub-nonprod", "rg-legacy-test", "virtualmachines",
                           "Virtual Machines", "Compute", "Standard_D8s_v5", 9.2,
                           tags=_tags("legacy", "test", "unknown", "CC-3001"),
                           state="Stopped", avg_cpu_7d=0.0))
    # Planted: unattached managed disks
    for i in range(1, 4):
        r.append(AzureResource(f"disk-orphan-{i:02d}", "sub-nonprod", "rg-legacy-test", "disks",
                               "Managed Disks", "Storage", "Premium_LRS P30", 4.5,
                               unit="Disk/Month", tags=_tags("legacy", "test", "unknown", "CC-3001"),
                               state="Unattached", attached=False))
    # Planted: empty App Service plan
    r.append(AzureResource("asp-sandbox-dev", "sub-nonprod", "rg-sandbox", "serverfarms",
                           "Azure App Service", "Compute", "P1v3", 6.7,
                           tags=_tags("sandbox", "dev", "unknown", None), child_count=0))
    # Planted: unassociated public IPs, untagged
    for i in range(1, 3):
        r.append(AzureResource(f"pip-unused-{i:02d}", "sub-nonprod", "rg-sandbox",
                               "publicipaddresses", "Public IP Addresses", "Networking",
                               "Standard", 0.12, tags={"env": "dev"},
                               state="Unassociated", attached=False))
    return r


def _daily_factor(day: date, rng: np.random.Generator, weekday_only: bool) -> float:
    if weekday_only and day.weekday() >= 5:
        return 0.15  # disks and IPs still bill on weekends
    return float(rng.normal(1.0, 0.04))


def _row(**kw) -> dict:
    row = {c: None for c in FOCUS_COLUMNS}
    row.update(kw)
    return row


def generate(end: date | None = None, days: int = 120, seed: int = 42,
             azure_scale: float = 4.0) -> dict:
    """Return the synthetic tables as DataFrames plus the planted findings.

    azure_scale multiplies every Azure resource's daily cost, so the demo can
    look like a mid-size enterprise without listing hundreds of resources.
    """
    rng = np.random.default_rng(seed)
    end = end or date.today() - timedelta(days=1)
    start = end - timedelta(days=days - 1)
    spike_start = end - timedelta(days=13)
    law_jump_start = end - timedelta(days=20)
    estate = default_azure_estate()

    rows: list[dict] = []
    for n in range(days):
        day = start + timedelta(days=n)
        growth = 1.0 + 0.0006 * n  # slow organic growth
        for res in estate:
            cost = res.daily_cost * azure_scale * growth * _daily_factor(day, rng, res.weekday_only)
            if res.name == "aks-platform-prod" and day >= spike_start:
                cost *= 1.6  # planted: user pool scale-out that never scaled back
            if res.name == "law-platform" and day >= law_jump_start:
                cost *= 1.45  # planted: verbose diagnostic logs turned on
            cost = round(max(cost, 0.0), 4)
            rows.append(_row(
                BillingAccountId=BILLING_ACCOUNT,
                BillingCurrency=CURRENCY,
                BillingPeriodStart=pd.Timestamp(day.replace(day=1)),
                ChargePeriodStart=pd.Timestamp(day),
                ChargePeriodEnd=pd.Timestamp(day + timedelta(days=1)),
                ChargeCategory="Usage",
                ChargeFrequency="Usage-Based",
                ChargeDescription=f"{res.service_name} {res.sku}",
                PricingCategory="Standard",
                ProviderName="Microsoft",
                PublisherName="Microsoft",
                ServiceCategory=res.service_category,
                ServiceName=res.service_name,
                SubAccountId=res.subscription_id,
                SubAccountName=SUBSCRIPTIONS[res.sub][1],
                RegionId=res.region,
                ResourceId=res.resource_id,
                ResourceName=res.name,
                ResourceType=res.resource_type,
                SkuId=res.sku,
                ConsumedQuantity=round(cost * 3.1, 3),
                ConsumedUnit=res.unit,
                ListCost=round(cost * 1.12, 4),
                BilledCost=cost,
                EffectiveCost=cost,
                Tags=json.dumps(res.tags, sort_keys=True),
                x_ResourceGroupName=res.rg,
                x_SourceSystem="Azure",
            ))

    seats = _generate_seats(end, rng)
    rows += _seat_cost_rows(seats, start, end)
    rows += _usage_cost_rows(start, end, rng)

    costs = pd.DataFrame(rows, columns=FOCUS_COLUMNS)
    resources = _inventory(estate)
    findings = _planted_findings(estate, seats, end)
    return {"costs": costs, "resources": resources, "seats": seats, "findings": findings}


def _generate_seats(end: date, rng: np.random.Generator) -> pd.DataFrame:
    plan = [
        # provider, product, seats, share inactive (no activity in 60+ days)
        ("GitHub", "GitHub Enterprise", 640, 0.17),
        ("GitHub", "GitHub Copilot Business", 410, 0.28),
        ("GitHub", "GitHub Copilot Enterprise", 45, 0.20),
        ("Anthropic", "Claude Team Premium Seat", 60, 0.15),
        ("Replit", "Replit Teams Seat", 35, 0.40),
    ]
    out = []
    for provider, product, count, inactive_share in plan:
        n_inactive = int(round(count * inactive_share))
        for i in range(count):
            inactive = i < n_inactive
            gap = int(rng.integers(61, 200)) if inactive else int(rng.integers(0, 20))
            out.append({
                "ProviderName": provider,
                "ProductName": product,
                "UserId": f"user{i + 1:04d}",
                "AssignedDate": pd.Timestamp(end - timedelta(days=int(rng.integers(90, 720)))),
                "LastActivityDate": pd.Timestamp(end - timedelta(days=gap)),
                "MonthlyPrice": SEAT_PRICES[(provider, product)],
            })
    return pd.DataFrame(out)


def _seat_cost_rows(seats: pd.DataFrame, start: date, end: date) -> list[dict]:
    """Seat licenses as daily amortized recurring charges, one row per product per day."""
    rows = []
    grouped = seats.groupby(["ProviderName", "ProductName"]).agg(
        seats=("UserId", "count"), price=("MonthlyPrice", "first")).reset_index()
    category = {"GitHub": "Developer Tools", "Anthropic": "AI and Machine Learning",
                "Replit": "Developer Tools"}
    day = start
    while day <= end:
        for g in grouped.itertuples():
            cost = round(g.seats * g.price * 12 / 365, 4)
            rows.append(_row(
                BillingAccountId=f"{g.ProviderName.lower()}-contoso",
                BillingCurrency=CURRENCY,
                BillingPeriodStart=pd.Timestamp(day.replace(day=1)),
                ChargePeriodStart=pd.Timestamp(day),
                ChargePeriodEnd=pd.Timestamp(day + timedelta(days=1)),
                ChargeCategory="Purchase",
                ChargeFrequency="Recurring",
                ChargeDescription=f"{g.ProductName} seats",
                PricingCategory="Standard",
                ProviderName=g.ProviderName,
                PublisherName=g.ProviderName,
                ServiceCategory=category[g.ProviderName],
                ServiceName=g.ProductName,
                SubAccountName=f"{g.ProviderName} Contoso",
                ResourceName=g.ProductName,
                ResourceType="Seat",
                SkuId=g.ProductName,
                ConsumedQuantity=float(g.seats),
                ConsumedUnit="Seat",
                ListCost=cost,
                BilledCost=cost,
                EffectiveCost=cost,
                Tags=json.dumps({"costCenter": "CC-1000", "owner": "platform-team"}),
                x_SourceSystem=g.ProviderName,
            ))
        day += timedelta(days=1)
    return rows


def _usage_cost_rows(start: date, end: date, rng: np.random.Generator) -> list[dict]:
    """Usage-based developer-tool charges (Actions minutes, Codespaces, API tokens)."""
    usage = [
        # provider, service, sku, unit, daily base cost, weekday-heavy
        ("GitHub", "GitHub Actions", "Larger runner 16-core", "Minutes", 85.0, True),
        ("GitHub", "GitHub Actions", "Linux 2-core", "Minutes", 22.0, True),
        ("GitHub", "GitHub Codespaces", "8-core", "Hours", 14.0, True),
        ("GitHub", "GitHub Advanced Security", "Code Security", "Active committer", 98.0, False),
        ("GitHub", "GitHub Packages", "Storage", "GB/Month", 3.5, False),
        ("Anthropic", "Claude API", "Claude usage", "1K Tokens", 31.0, True),
        ("Replit", "Replit Agent", "Usage credits", "Credits", 9.0, True),
    ]
    category = {"GitHub": "Developer Tools", "Anthropic": "AI and Machine Learning",
                "Replit": "Developer Tools"}
    rows = []
    day = start
    while day <= end:
        for provider, service, sku, unit, base, weekday_heavy in usage:
            f = 0.25 if (weekday_heavy and day.weekday() >= 5) else float(rng.normal(1.0, 0.08))
            cost = round(max(base * f, 0.0), 4)
            rows.append(_row(
                BillingAccountId=f"{provider.lower()}-contoso",
                BillingCurrency=CURRENCY,
                BillingPeriodStart=pd.Timestamp(day.replace(day=1)),
                ChargePeriodStart=pd.Timestamp(day),
                ChargePeriodEnd=pd.Timestamp(day + timedelta(days=1)),
                ChargeCategory="Usage",
                ChargeFrequency="Usage-Based",
                ChargeDescription=f"{service} {sku}",
                PricingCategory="Standard",
                ProviderName=provider,
                PublisherName=provider,
                ServiceCategory=category[provider],
                ServiceName=service,
                SubAccountName=f"{provider} Contoso",
                ResourceName=f"{service} - {sku}",
                ResourceType="Usage",
                SkuId=sku,
                ConsumedQuantity=round(cost * 8, 2),
                ConsumedUnit=unit,
                ListCost=cost,
                BilledCost=cost,
                EffectiveCost=cost,
                Tags=json.dumps({"costCenter": "CC-1000", "owner": "platform-team"}),
                x_SourceSystem=provider,
            ))
        day += timedelta(days=1)
    return rows


def _inventory(estate: list[AzureResource]) -> pd.DataFrame:
    return pd.DataFrame([{
        "ResourceId": r.resource_id,
        "ResourceName": r.name,
        "ResourceType": r.resource_type,
        "ServiceName": r.service_name,
        "SubAccountId": r.subscription_id,
        "SubAccountName": SUBSCRIPTIONS[r.sub][1],
        "ResourceGroupName": r.rg,
        "RegionId": r.region,
        "SkuId": r.sku,
        "State": r.state,
        "Attached": r.attached,
        "AvgCpu7d": r.avg_cpu_7d,
        "ChildCount": r.child_count,
        "Tags": json.dumps(r.tags, sort_keys=True),
    } for r in estate])


def _planted_findings(estate: list[AzureResource], seats: pd.DataFrame, end: date) -> list[dict]:
    """The answers the savings rules are expected to find."""
    by_name = {r.name: r for r in estate}
    inactive = seats[seats["LastActivityDate"] < pd.Timestamp(end - timedelta(days=60))]
    findings = [
        {"rule": "unattached_disk", "resources": [n for n in by_name if n.startswith("disk-orphan")]},
        {"rule": "stopped_not_deallocated", "resources": ["vm-legacy-test01"]},
        {"rule": "oversized_vm", "resources": ["vm-erp-batch01"]},
        {"rule": "empty_app_service_plan", "resources": ["asp-sandbox-dev"]},
        {"rule": "unassociated_public_ip", "resources": [n for n in by_name if n.startswith("pip-unused")]},
        {"rule": "missing_cost_center_tag",
         "resources": sorted(r.name for r in estate if "costCenter" not in r.tags)},
        {"rule": "cost_spike", "resources": ["aks-platform-prod", "law-platform"]},
        {"rule": "inactive_seats",
         "counts": inactive.groupby("ProductName").size().to_dict()},
    ]
    return findings


def write(out_dir: str | Path, end: date | None = None, days: int = 120, seed: int = 42,
          azure_scale: float = 4.0) -> dict:
    """Generate and write the tables as Parquet, plus findings.json."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    data = generate(end=end, days=days, seed=seed, azure_scale=azure_scale)
    data["costs"].to_parquet(out / "costs.parquet", index=False)
    data["resources"].to_parquet(out / "resources.parquet", index=False)
    data["seats"].to_parquet(out / "seats.parquet", index=False)
    (out / "findings.json").write_text(json.dumps(data["findings"], indent=2, default=str))
    return data
