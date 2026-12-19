from datetime import date
from pathlib import Path

import pytest

from finops_agent import synthetic

st_testing = pytest.importorskip("streamlit.testing.v1")
PORTAL = str(Path(__file__).parents[1] / "src" / "finops_agent" / "portal.py")


@pytest.fixture(scope="module")
def data_dir(tmp_path_factory):
    out = tmp_path_factory.mktemp("demo")
    synthetic.write(out, end=date(2026, 12, 18))
    return str(out)


@pytest.mark.parametrize("view", ["Overview", "Billing explorer", "Savings", "Developer tools", "Ask AI"])
def test_every_view_renders(view, data_dir, monkeypatch):
    monkeypatch.setenv("FINOPS_DATA", data_dir)
    monkeypatch.delenv("FINOPS_PROVIDER", raising=False)
    at = st_testing.AppTest.from_file(PORTAL, default_timeout=60)
    at.run()
    at.sidebar.radio[0].set_value(view).run()
    assert not at.exception, at.exception


def test_overview_shows_savings(data_dir, monkeypatch):
    monkeypatch.setenv("FINOPS_DATA", data_dir)
    at = st_testing.AppTest.from_file(PORTAL, default_timeout=60).run()
    labels = [m.label for m in at.metric]
    assert "Savings found" in labels
    assert at.metric[labels.index("Savings found")].value.endswith("/mo")
