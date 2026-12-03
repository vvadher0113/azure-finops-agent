"""Direct connection to Azure Cost Management, no export or storage account needed.

Uses the Cost Details API (generateCostDetailsReport): request a report for a
date range, poll until it is ready, download the CSV blobs, and import them
with the same normalizer used for portal downloads.

Authentication uses azure-identity's DefaultAzureCredential, so the same code
works with `az login`, a managed identity, or workload identity federation.
The identity needs only the Cost Management Reader role on the subscription.

Install the extra first:  pip install -e ".[azure]"
"""

from __future__ import annotations

import io
import time
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

from .importers import normalize

ARM = "https://management.azure.com"
API_VERSION = "2023-11-01"
SCOPE = "https://management.azure.com/.default"


def _month_chunks(start: date, end: date) -> list[tuple[date, date]]:
    """The API accepts at most one month per request."""
    chunks = []
    cur = start
    while cur <= end:
        nxt = (cur.replace(day=1) + timedelta(days=32)).replace(day=1)
        chunks.append((cur, min(end, nxt - timedelta(days=1))))
        cur = nxt
    return chunks


class CostDetailsClient:
    """Read-only client for the Cost Details API."""

    def __init__(self, session=None, credential=None, poll_seconds: float = 10.0,
                 timeout_seconds: float = 900.0):
        if session is None:
            import requests

            session = requests.Session()
        self.session = session
        self.credential = credential
        self.poll_seconds = poll_seconds
        self.timeout_seconds = timeout_seconds

    def _headers(self) -> dict:
        if self.credential is None:
            from azure.identity import DefaultAzureCredential

            self.credential = DefaultAzureCredential()
        token = self.credential.get_token(SCOPE).token
        return {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

    def _request(self, method: str, url: str, **kw):
        for _ in range(6):
            resp = self.session.request(method, url, headers=self._headers(), timeout=60, **kw)
            if resp.status_code == 429:
                time.sleep(float(resp.headers.get("Retry-After", 30)))
                continue
            return resp
        resp.raise_for_status()
        return resp

    def report(self, subscription_id: str, start: date, end: date,
               metric: str = "ActualCost") -> pd.DataFrame:
        """Return raw cost details rows for one subscription and date range (one month max)."""
        url = (f"{ARM}/subscriptions/{subscription_id}/providers/Microsoft.CostManagement/"
               f"generateCostDetailsReport?api-version={API_VERSION}")
        body = {"metric": metric,
                "timePeriod": {"start": start.isoformat(), "end": end.isoformat()}}
        resp = self._request("POST", url, json=body)
        if resp.status_code == 204:
            return pd.DataFrame()
        if resp.status_code not in (200, 202):
            raise RuntimeError(f"Cost Details request failed ({resp.status_code}): {resp.text[:300]}")

        deadline = time.monotonic() + self.timeout_seconds
        while resp.status_code == 202:
            location = resp.headers.get("Location")
            if not location:
                raise RuntimeError("Cost Details API returned 202 without a Location header")
            if time.monotonic() > deadline:
                raise TimeoutError("Cost Details report did not finish in time")
            time.sleep(float(resp.headers.get("Retry-After", self.poll_seconds)))
            resp = self._request("GET", location)
        if resp.status_code == 204:
            return pd.DataFrame()
        if resp.status_code != 200:
            raise RuntimeError(f"Cost Details report failed ({resp.status_code}): {resp.text[:300]}")

        blobs = resp.json().get("manifest", {}).get("blobs", [])
        frames = []
        for blob in blobs:
            # Blob links are pre-signed; they must not get the ARM bearer token.
            data = self.session.get(blob["blobLink"], timeout=300)
            data.raise_for_status()
            frames.append(pd.read_csv(io.BytesIO(data.content), encoding="utf-8-sig",
                                      low_memory=False))
        return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


def pull_subscription_costs(subscription_id: str, start: date, end: date, out_dir: str | Path,
                            client: CostDetailsClient | None = None) -> int:
    """Download cost details for start..end and write out_dir/costs.parquet. Returns rows written."""
    client = client or CostDetailsClient()
    raw_parts = [client.report(subscription_id, s, e) for s, e in _month_chunks(start, end)]
    raw_parts = [r for r in raw_parts if not r.empty]
    if not raw_parts:
        raise RuntimeError("No cost rows returned for that subscription and date range")
    df = normalize(pd.concat(raw_parts, ignore_index=True))
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    df.to_parquet(out / "costs.parquet", index=False)
    return len(df)
