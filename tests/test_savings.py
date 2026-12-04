import json
from datetime import date

import pytest

from finops_agent import savings, synthetic
from finops_agent.azure_api import CostDetailsClient, _inventory_row, pull_inventory
from finops_agent.store import CostStore

END = date(2026, 11, 30)


@pytest.fixture(scope="module")
def report(tmp_path_factory):
    out = tmp_path_factory.mktemp("demo")
    data = synthetic.write(out, end=END, days=120, seed=42)
    rep = savings.run(CostStore(out), as_of=END)
    return rep, data["findings"]


def _names(rep, rule):
    return sorted(f.resource for f in rep.findings if f.rule == rule)


@pytest.mark.parametrize("rule", ["unattached_disk", "stopped_not_deallocated", "oversized_vm",
                                  "empty_app_service_plan", "unassociated_public_ip",
                                  "missing_cost_center_tag"])
def test_inventory_rules_match_planted_findings(report, rule):
    rep, planted = report
    expected = next(p for p in planted if p["rule"] == rule)["resources"]
    assert _names(rep, rule) == sorted(expected)


def test_no_false_positives_on_healthy_vms(report):
    rep, _ = report
    flagged = {f.resource for f in rep.findings if f.rule in ("oversized_vm", "stopped_not_deallocated")}
    assert not any(n.startswith("vm-erp-app") for n in flagged)


def test_spikes_found(report):
    rep, _ = report
    assert {"aks-platform-prod", "law-platform"} <= set(_names(rep, "cost_spike"))


def test_inactive_seat_counts_and_savings(report):
    rep, planted = report
    counts = next(p for p in planted if p["rule"] == "inactive_seats")["counts"]
    seats = {f.resource: f for f in rep.findings if f.rule == "inactive_seats"}
    for product, n in counts.items():
        assert f"{n} of" in seats[product].evidence
    gh = seats["GitHub Enterprise"]
    assert gh.monthly_saving == counts["GitHub Enterprise"] * 21.0


def test_report_is_sorted_and_totals(report):
    rep, _ = report
    values = [f.monthly_saving for f in rep.findings]
    assert values == sorted(values, reverse=True)
    assert rep.total_monthly_saving == round(sum(values), 2) > 0
    assert not rep.skipped


def test_rules_skip_cleanly_without_inventory(tmp_path):
    synthetic.write(tmp_path, end=END, days=60, seed=1)
    (tmp_path / "resources.parquet").unlink()
    (tmp_path / "seats.parquet").unlink()
    rep = savings.run(CostStore(tmp_path), as_of=END)
    assert len(rep.skipped) == 2
    assert all(f.rule == "cost_spike" for f in rep.findings)


def test_inventory_row_mapping():
    disk = _inventory_row({"id": "/SUBSCRIPTIONS/X/resourceGroups/rg/providers/Microsoft.Compute/disks/d1",
                           "name": "d1", "type": "Microsoft.Compute/disks", "diskState": "Unattached",
                           "tags": {"env": "dev"}})
    assert disk["ResourceId"].startswith("/subscriptions/x/") and disk["Attached"] is False
    vm = _inventory_row({"id": "v", "name": "v", "type": "microsoft.compute/virtualmachines",
                         "power": "PowerState/stopped"})
    assert vm["State"] == "Stopped"
    pip = _inventory_row({"id": "p", "name": "p", "type": "microsoft.network/publicipaddresses",
                          "unassociated": True})
    assert pip["State"] == "Unassociated"


class _Resp:
    def __init__(self, body):
        self.status_code, self._body, self.headers, self.text = 200, body, {}, ""

    def json(self):
        return self._body


class _GraphSession:
    def __init__(self):
        self.calls = 0

    def request(self, method, url, headers=None, json=None, **kw):
        self.calls += 1
        if self.calls == 1:
            return _Resp({"data": [{"id": "a", "name": "a", "type": "microsoft.compute/disks",
                                    "diskState": "Attached"}], "$skipToken": "next"})
        assert json["options"]["$skipToken"] == "next"
        return _Resp({"data": [{"id": "b", "name": "b", "type": "microsoft.web/serverfarms", "sites": 0}]})


class _Cred:
    def get_token(self, scope):
        return type("T", (), {"token": "t"})()


def test_pull_inventory_pages(tmp_path):
    client = CostDetailsClient(session=_GraphSession(), credential=_Cred())
    assert pull_inventory(["sub"], tmp_path, client) == 2
