"""Import Azure cost files downloaded from the portal or written by Cost Management exports.

Two layouts are detected automatically:

* FOCUS (Cost Management export, "Cost and usage (FOCUS)" dataset)
* Usage details, also called "Cost details" or "Actual cost" (the CSV behind
  Billing > Invoices > Download usage, or an "Actual cost" export)

Both are normalized to the FOCUS columns in costs.parquet, so every query
works the same on either.
"""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd

from .synthetic import FOCUS_COLUMNS

# FOCUS column -> candidate usage-details column names (matched case-insensitively).
USAGE_DETAILS_MAP = {
    "ChargePeriodStart": ["date", "usagedate", "usagedatetime"],
    "BilledCost": ["costinbillingcurrency", "pretaxcost", "cost", "costinusd"],
    "ListCost": ["paygcostinbillingcurrency", "paygcostinusd"],
    "BillingCurrency": ["billingcurrency", "billingcurrencycode", "currency"],
    "ServiceName": ["metercategory", "servicename"],
    "ServiceCategory": ["servicefamily"],
    "SubAccountId": ["subscriptionid", "subscriptionguid"],
    "SubAccountName": ["subscriptionname"],
    "x_ResourceGroupName": ["resourcegroupname", "resourcegroup"],
    "ResourceId": ["resourceid", "instanceid", "instancename"],
    "RegionId": ["resourcelocation", "location"],
    "SkuId": ["metername", "metersubcategory"],
    "ConsumedQuantity": ["quantity", "usagequantity"],
    "ConsumedUnit": ["unitofmeasure"],
    "ChargeCategory": ["chargetype"],
    "ChargeFrequency": ["frequency"],
    "PricingCategory": ["pricingmodel"],
    "PublisherName": ["publishername"],
    "BillingAccountId": ["billingaccountid"],
    "ChargeDescription": ["productname", "productordername", "product"],
    "Tags": ["tags"],
}


def _read(path: Path) -> pd.DataFrame:
    if path.suffix == ".parquet":
        return pd.read_parquet(path)
    compression = "gzip" if path.suffix == ".gz" else None
    return pd.read_csv(path, encoding="utf-8-sig", compression=compression, low_memory=False)


def _pick(raw: pd.DataFrame, candidates: list[str]) -> pd.Series | None:
    lower = {c.lower().strip(): c for c in raw.columns}
    for name in candidates:
        if name in lower:
            return raw[lower[name]]
    return None


def _normalize_tags(value) -> str:
    """Usage CSVs store tags as JSON, or as '"k": "v","k2": "v2"' without braces."""
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return "{}"
    text = str(value).strip()
    if not text:
        return "{}"
    if not text.startswith("{"):
        text = "{" + text + "}"
    try:
        parsed = json.loads(text)
        return json.dumps(parsed if isinstance(parsed, dict) else {}, sort_keys=True)
    except json.JSONDecodeError:
        return "{}"


def _resource_parts(resource_id: pd.Series) -> tuple[pd.Series, pd.Series]:
    rid = resource_id.fillna("").astype(str)
    name = rid.str.rstrip("/").str.split("/").str[-1].replace("", None)
    rtype = rid.str.extract(r"/providers/[^/]+/([^/]+)", expand=False).str.lower()
    return name, rtype


def is_focus(raw: pd.DataFrame) -> bool:
    cols = set(raw.columns)
    return {"ChargePeriodStart", "BilledCost"} <= cols


def normalize(raw: pd.DataFrame) -> pd.DataFrame:
    """Return a DataFrame with exactly FOCUS_COLUMNS from either supported layout."""
    if is_focus(raw):
        df = pd.DataFrame({c: raw[c] if c in raw.columns else None for c in FOCUS_COLUMNS})
    else:
        df = pd.DataFrame(index=raw.index, columns=FOCUS_COLUMNS)
        for focus_col, candidates in USAGE_DETAILS_MAP.items():
            series = _pick(raw, candidates)
            if series is not None:
                df[focus_col] = series.values
        if df["ChargePeriodStart"].isna().all():
            raise ValueError(
                "This file has no date column. Download usage details (daily) instead of a "
                "summary view: Cost Management > Exports, or Billing > Invoices > Download usage.")
        if df["BilledCost"].isna().all():
            raise ValueError("This file has no cost column (for example CostInBillingCurrency).")
        df["EffectiveCost"] = df["BilledCost"]
        df["ListCost"] = df["ListCost"].fillna(df["BilledCost"])
        df["ProviderName"] = "Microsoft"
        df["PublisherName"] = df["PublisherName"].fillna("Microsoft")
        df["ChargeCategory"] = df["ChargeCategory"].fillna("Usage")
        df["Tags"] = df["Tags"].map(_normalize_tags)
        name, rtype = _resource_parts(df["ResourceId"])
        df["ResourceName"] = name
        df["ResourceType"] = rtype
        if df["x_ResourceGroupName"].isna().all():
            df["x_ResourceGroupName"] = df["ResourceId"].astype(str).str.extract(
                r"/resourcegroups/([^/]+)", flags=2, expand=False)

    start = pd.to_datetime(df["ChargePeriodStart"], errors="coerce", utc=True, format="mixed")
    df["ChargePeriodStart"] = start.dt.tz_localize(None).dt.normalize()
    if df["ChargePeriodEnd"].isna().all():
        df["ChargePeriodEnd"] = df["ChargePeriodStart"] + pd.Timedelta(days=1)
    else:
        end = pd.to_datetime(df["ChargePeriodEnd"], errors="coerce", utc=True, format="mixed")
        df["ChargePeriodEnd"] = end.dt.tz_localize(None)
    if df["BillingPeriodStart"].isna().all():
        df["BillingPeriodStart"] = df["ChargePeriodStart"].dt.to_period("M").dt.to_timestamp()
    else:
        bps = pd.to_datetime(df["BillingPeriodStart"], errors="coerce", utc=True, format="mixed")
        df["BillingPeriodStart"] = bps.dt.tz_localize(None)

    for c in ("ListCost", "BilledCost", "EffectiveCost", "ConsumedQuantity"):
        df[c] = pd.to_numeric(df[c], errors="coerce")
    df["x_SourceSystem"] = df["x_SourceSystem"].fillna("Azure")
    for c in df.columns:
        if df[c].dtype == object:
            df[c] = df[c].where(df[c].notna(), None)
    return df.dropna(subset=["ChargePeriodStart"]).reset_index(drop=True)


def import_azure_export(source: str | Path, out_dir: str | Path) -> tuple[int, str]:
    """Import a file or folder of Azure cost files into out_dir/costs.parquet.

    Returns (rows written, detected layout).
    """
    source = Path(source)
    files = sorted(source.rglob("*")) if source.is_dir() else [source]
    files = [f for f in files if f.is_file() and f.suffix.lower() in {".csv", ".gz", ".parquet"}]
    if not files:
        raise FileNotFoundError(f"No .csv, .csv.gz, or .parquet files under {source}")

    raw = pd.concat([_read(f) for f in files], ignore_index=True)
    layout = "FOCUS" if is_focus(raw) else "usage details"
    df = normalize(raw)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    df.to_parquet(out / "costs.parquet", index=False)
    return len(df), layout
