from datetime import date, timedelta

import pandas as pd
import pytest

from finops_agent import analytics, synthetic
from finops_agent.azure_api import CostDetailsClient, _month_chunks, pull_subscription_costs
from finops_agent.store import CostStore

END = date(2026, 11, 30)


@pytest.fixture(scope="module")
def store(tmp_path_factory):
    out = tmp_path_factory.mktemp("demo")
    synthetic.write(out, end=END, days=120, seed=42)
    return CostStore(out)


def test_compare_periods_totals_match(store):
    start = END - timedelta(days=29)
    df = analytics.compare_periods(store, "service", start, END, limit=500)
    assert abs(df["current_cost"].sum() - store.total_cost(start, END)) < 1.0
    prev = store.total_cost(start - timedelta(days=30), start - timedelta(days=1))
    assert abs(df["previous_cost"].sum() - prev) < 1.0
    # Largest absolute change first.
    assert list(df["change"].abs()) == sorted(df["change"].abs(), reverse=True)


def test_anomalies_find_planted_spikes(store):
    # AKS jumped 14 days ago; Log Analytics 21 days ago, so it needs a wider recent window.
    recent = {a.key for a in analytics.anomalies(store, "resource", as_of=END)}
    assert "aks-platform-prod" in recent
    wider = {a.key for a in analytics.anomalies(store, "resource", as_of=END, recent_days=21)}
    assert "law-platform" in wider


def test_no_anomalies_in_steady_resource(store):
    keys = {a.key for a in analytics.anomalies(store, "resource", as_of=END)}
    assert "sql-ordering-prod" not in keys


def test_forecast_is_sane(store):
    f = analytics.month_end_forecast(store, as_of=date(2026, 11, 20))
    assert f.days_in_month == 30 and f.days_elapsed == 20
    assert f.month_to_date < f.forecast_month_end
    # Within 25% of the previous month for a steady synthetic estate.
    assert abs(f.change_vs_previous_pct) < 25


def test_month_chunks_split_on_month_boundaries():
    assert _month_chunks(date(2026, 9, 15), date(2026, 11, 2)) == [
        (date(2026, 9, 15), date(2026, 9, 30)),
        (date(2026, 10, 1), date(2026, 10, 31)),
        (date(2026, 11, 1), date(2026, 11, 2)),
    ]


class _Resp:
    def __init__(self, status, json_body=None, headers=None, content=b""):
        self.status_code = status
        self._json = json_body or {}
        self.headers = headers or {}
        self.content = content
        self.text = str(json_body)

    def json(self):
        return self._json

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)


class _FakeSession:
    """POST -> 202, poll -> 200 manifest, blob -> CSV. Records whether the blob got a token."""

    def __init__(self):
        self.blob_auth = None

    def request(self, method, url, headers=None, **kw):
        if method == "POST":
            return _Resp(202, headers={"Location": "https://arm/poll/1", "Retry-After": "0"})
        return _Resp(200, {"manifest": {"blobs": [{"blobLink": "https://blob/report.csv"}]}})

    def get(self, url, headers=None, **kw):
        self.blob_auth = (headers or {}).get("Authorization")
        csv = ("date,subscriptionName,resourceGroupName,meterCategory,costInBillingCurrency,resourceId\n"
               "11/01/2026,Client,rg-a,Storage,1.25,/subscriptions/x/resourceGroups/rg-a/"
               "providers/Microsoft.Storage/storageAccounts/sta\n")
        return _Resp(200, content=csv.encode())


class _FakeCredential:
    def get_token(self, scope):
        return type("T", (), {"token": "fake"})()


def test_pull_uses_cost_details_api(tmp_path):
    session = _FakeSession()
    client = CostDetailsClient(session=session, credential=_FakeCredential(), poll_seconds=0)
    rows = pull_subscription_costs("sub-id", date(2026, 11, 1), date(2026, 11, 1), tmp_path, client)
    assert rows == 1
    assert session.blob_auth is None  # SAS blob links must not receive the ARM token
    s = CostStore(tmp_path)
    assert s.total_cost(date(2026, 11, 1), date(2026, 11, 1)) == 1.25
