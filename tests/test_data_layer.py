from datetime import date, timedelta

import pandas as pd
import pytest

from finops_agent import synthetic
from finops_agent.store import CostStore, import_azure_focus_export

END = date(2026, 11, 30)


@pytest.fixture(scope="module")
def data_dir(tmp_path_factory):
    out = tmp_path_factory.mktemp("demo")
    synthetic.write(out, end=END, days=120, seed=42)
    return out


@pytest.fixture(scope="module")
def store(data_dir):
    return CostStore(data_dir)


def test_generator_is_deterministic():
    a = synthetic.generate(end=END, days=30, seed=7)["costs"]
    b = synthetic.generate(end=END, days=30, seed=7)["costs"]
    pd.testing.assert_frame_equal(a, b)


def test_focus_columns_and_providers(store):
    cols = store.con.execute("SELECT * FROM costs LIMIT 1").df().columns.tolist()
    assert cols == synthetic.FOCUS_COLUMNS
    providers = set(store.cost_by("provider", END - timedelta(days=29), END)["provider"])
    assert {"Microsoft", "GitHub", "Anthropic", "Replit"} <= providers


def test_cost_by_sums_to_total(store):
    start = END - timedelta(days=29)
    total = store.total_cost(start, END)
    by_service = store.cost_by("service", start, END, limit=500)["cost"].sum()
    assert total > 0
    assert abs(total - by_service) < 1.0


def test_planted_aks_spike_is_visible(store):
    daily = store.daily_series(END - timedelta(days=40), END, dimension="resource")
    aks = daily[daily["resource"] == "aks-platform-prod"].set_index("day")["cost"]
    aks.index = pd.to_datetime(aks.index)
    cutoff = pd.Timestamp(END - timedelta(days=13))
    before = aks[aks.index < cutoff].mean()
    after = aks[aks.index >= cutoff].mean()
    assert after / before > 1.4


def test_inactive_seats_are_planted(data_dir):
    findings = synthetic.generate(end=END, days=10, seed=42)["findings"]
    seats = next(f for f in findings if f["rule"] == "inactive_seats")["counts"]
    assert seats["GitHub Enterprise"] > 0 and seats["Replit Teams Seat"] > 0


def test_unknown_dimension_is_rejected(store):
    with pytest.raises(ValueError):
        store.cost_by("ServiceName; DROP TABLE costs", END - timedelta(days=7), END)
    with pytest.raises(ValueError):
        store.total_cost(END - timedelta(days=7), END, metric="1=1")


def test_import_fills_missing_focus_columns(tmp_path):
    export = pd.DataFrame({
        "ChargePeriodStart": ["2026-11-01T00:00:00Z", "2026-11-02T00:00:00Z"],
        "ChargePeriodEnd": ["2026-11-02T00:00:00Z", "2026-11-03T00:00:00Z"],
        "BillingPeriodStart": ["2026-11-01T00:00:00Z"] * 2,
        "ServiceName": ["Storage", "Virtual Machines"],
        "ProviderName": ["Microsoft", "Microsoft"],
        "BilledCost": [1.5, 2.5],
        "EffectiveCost": [1.5, 2.5],
    })
    src = tmp_path / "export.csv"
    export.to_csv(src, index=False)
    out = tmp_path / "azure"
    assert import_azure_focus_export(src, out) == 2
    s = CostStore(out)
    assert s.total_cost(date(2026, 11, 1), date(2026, 11, 2)) == 4.0


def test_import_usage_details_csv(tmp_path):
    from finops_agent.importers import import_azure_export

    rid = ("/subscriptions/1111/resourceGroups/rg-app-dev/providers/"
           "Microsoft.Web/sites/app-demo-dev")
    usage = pd.DataFrame({
        "date": ["11/01/2026", "11/02/2026", "11/02/2026"],
        "subscriptionName": ["Client Sub"] * 3,
        "resourceGroupName": ["rg-app-dev", "rg-app-dev", "rg-data"],
        "meterCategory": ["Azure App Service", "Azure App Service", "Storage"],
        "costInBillingCurrency": [10.0, 12.5, 3.25],
        "billingCurrency": ["USD"] * 3,
        "resourceId": [rid, rid, None],
        "tags": ['"env": "dev","app": "demo"', '{"env": "dev"}', None],
    })
    src = tmp_path / "usage.csv"
    usage.to_csv(src, index=False, encoding="utf-8-sig")
    rows, layout = import_azure_export(src, tmp_path / "client")
    assert (rows, layout) == (3, "usage details")
    s = CostStore(tmp_path / "client")
    assert s.total_cost(date(2026, 11, 1), date(2026, 11, 2)) == 25.75
    by_rg = s.cost_by("resource_group", date(2026, 11, 1), date(2026, 11, 2))
    assert by_rg.iloc[0].tolist() == ["rg-app-dev", 22.5]
    by_env = s.cost_by("tag_env", date(2026, 11, 1), date(2026, 11, 2))
    assert by_env.set_index("tag_env").loc["dev", "cost"] == 22.5
    by_res = s.cost_by("resource", date(2026, 11, 1), date(2026, 11, 2))
    assert "app-demo-dev" in set(by_res["resource"])
