"""Streamlit portal: overview, billing explorer, savings, developer tools, and Ask AI.

Run:  finops portal --data data/demo
"""

from __future__ import annotations

import os
from datetime import timedelta

import altair as alt
import pandas as pd
import streamlit as st

from finops_agent import analytics, savings
from finops_agent.store import DIMENSIONS, CostStore

LABELS = {
    "provider": "Provider", "service": "Service", "service_category": "Service category",
    "subscription": "Subscription", "resource_group": "Resource group", "resource": "Resource",
    "region": "Region", "charge_category": "Charge category", "tag_app": "Tag: app",
    "tag_env": "Tag: env", "tag_owner": "Tag: owner", "tag_cost_center": "Tag: cost center",
}


def money(x: float) -> str:
    return f"${x:,.0f}" if abs(x) >= 1000 else f"${x:,.2f}"


@st.cache_resource
def load_store(path: str) -> CostStore:
    return CostStore(path)


@st.cache_data(ttl=900)
def load_savings(path: str) -> pd.DataFrame:
    return savings.run(load_store(path)).to_frame()


def overview(store: CostStore, data: str) -> None:
    lo, hi = store.date_range()
    f = analytics.month_end_forecast(store)
    start = max(lo, hi - timedelta(days=29))
    last30 = store.total_cost(start, hi)
    found = load_savings(data)
    total_saving = float(found["monthly_saving"].sum()) if not found.empty else 0.0

    st.subheader(f"Month to date: {money(f.month_to_date)}  ·  forecast {money(f.forecast_month_end)}")
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Last 30 days", money(last30))
    c2.metric("Month-end forecast", money(f.forecast_month_end),
              None if f.change_vs_previous_pct is None else f"{f.change_vs_previous_pct:+.1f}% vs last month",
              delta_color="inverse")
    c3.metric("Daily run rate", money(f.daily_run_rate))
    c4.metric("Savings found", f"{money(total_saving)}/mo")

    daily = store.daily_series(start, hi, dimension="provider")
    chart = alt.Chart(daily).mark_bar().encode(
        x=alt.X("day:T", title=None), y=alt.Y("sum(cost):Q", title="USD per day"),
        color=alt.Color("provider:N", title="Provider"),
        tooltip=["day:T", "provider:N", alt.Tooltip("cost:Q", format="$,.2f")])
    st.altair_chart(chart, use_container_width=True)

    st.markdown("**Biggest changes, last 14 days vs the 14 before**")
    s14 = max(lo, hi - timedelta(days=13))
    movers = analytics.compare_periods(store, "service", s14, hi, limit=8)
    st.dataframe(movers, hide_index=True, use_container_width=True,
                 column_config={"service": "Service",
                                "current_cost": st.column_config.NumberColumn("Last 14 days", format="dollar"),
                                "previous_cost": st.column_config.NumberColumn("14 days before", format="dollar"),
                                "change": st.column_config.NumberColumn("Change", format="dollar"),
                                "change_pct": st.column_config.NumberColumn("Change %", format="%.1f%%")})


def explorer(store: CostStore) -> None:
    lo, hi = store.date_range()
    c1, c2 = st.columns([1, 2])
    dim = c1.selectbox("Group by", sorted(DIMENSIONS), index=sorted(DIMENSIONS).index("service"),
                       format_func=lambda d: LABELS.get(d, d))
    rng = c2.date_input("Dates", (max(lo, hi - timedelta(days=29)), hi), min_value=lo, max_value=hi)
    if not isinstance(rng, tuple) or len(rng) != 2:
        st.info("Pick a start and an end date.")
        return
    start, end = rng
    st.metric(f"Total, {start} to {end}", money(store.total_cost(start, end)))
    top = store.cost_by(dim, start, end, limit=10)[dim].tolist()
    daily = store.daily_series(start, end, dimension=dim)
    daily[dim] = daily[dim].where(daily[dim].isin(top), "Other")
    chart = alt.Chart(daily).mark_bar().encode(
        x=alt.X("day:T", title=None), y=alt.Y("sum(cost):Q", title="USD per day"),
        color=alt.Color(f"{dim}:N", title=LABELS.get(dim, dim)),
        tooltip=["day:T", f"{dim}:N", alt.Tooltip("sum(cost):Q", format="$,.2f")])
    st.altair_chart(chart, use_container_width=True)
    table = store.cost_by(dim, start, end, limit=500)
    st.dataframe(table, hide_index=True, use_container_width=True,
                 column_config={"cost": st.column_config.NumberColumn(format="dollar")})
    st.download_button("Download CSV", table.to_csv(index=False), f"cost_by_{dim}.csv", "text/csv")


def savings_page(data: str) -> None:
    df = load_savings(data)
    if df.empty:
        st.info("No findings.")
        return
    money_rows = df[df["monthly_saving"] > 0]
    c1, c2, c3 = st.columns(3)
    c1.metric("Estimated savings", f"{money(money_rows['monthly_saving'].sum())}/mo")
    c2.metric("Per year", money(money_rows["monthly_saving"].sum() * 12))
    c3.metric("Findings", len(money_rows))
    rules = st.multiselect("Rules", sorted(df["rule"].unique()), default=sorted(money_rows["rule"].unique()))
    view = df[df["rule"].isin(rules)].sort_values("monthly_saving", ascending=False)
    st.dataframe(view[["monthly_saving", "confidence", "title", "resource", "evidence", "recommendation",
                       "monthly_cost", "resource_group", "owner"]],
                 hide_index=True, use_container_width=True,
                 column_config={"monthly_saving": st.column_config.NumberColumn("Saving / month", format="dollar"),
                                "monthly_cost": st.column_config.NumberColumn("Cost / month", format="dollar"),
                                "confidence": "Confidence", "title": "Finding", "resource": "Resource",
                                "evidence": "Evidence", "recommendation": "Recommendation",
                                "resource_group": "Resource group", "owner": "Owner"})
    st.download_button("Download findings", view.to_csv(index=False), "savings_findings.csv", "text/csv")
    st.caption("Read-only: every finding is a recommendation for the owner to confirm. Nothing is changed.")


def dev_tools(store: CostStore, data: str) -> None:
    lo, hi = store.date_range()
    start = max(lo, hi - timedelta(days=29))
    tools = store.con.execute(
        "SELECT ProviderName AS provider, ServiceName AS product, round(sum(EffectiveCost), 2) AS cost "
        "FROM costs WHERE ProviderName <> 'Microsoft' AND ChargePeriodStart::DATE BETWEEN ? AND ? "
        "GROUP BY 1, 2 ORDER BY cost DESC", [start, hi]).df()
    if tools.empty:
        st.info("No developer-tool costs in this data. Import GitHub, Copilot, Claude, or Replit usage to see them.")
        return
    st.metric("Developer tools, last 30 days", money(float(tools["cost"].sum())))
    st.dataframe(tools, hide_index=True, use_container_width=True,
                 column_config={"cost": st.column_config.NumberColumn(format="dollar")})
    seats = load_savings(data)
    seats = seats[seats["rule"] == "inactive_seats"] if not seats.empty else seats
    if not seats.empty:
        st.markdown("**Inactive seats (no activity in 60+ days)**")
        st.dataframe(seats[["resource", "evidence", "monthly_saving"]], hide_index=True,
                     use_container_width=True,
                     column_config={"monthly_saving": st.column_config.NumberColumn(format="dollar")})


def ask_ai(store: CostStore) -> None:
    provider = os.environ.get("FINOPS_PROVIDER")
    if not provider:
        st.info("Set FINOPS_PROVIDER to 'anthropic' or 'azure-openai' to enable Ask AI. "
                "The agent is read-only, and every number comes from a query.")
        return
    from finops_agent.agent import FinOpsAgent, make_provider

    if "agent" not in st.session_state:
        st.session_state.agent = FinOpsAgent(store, make_provider(provider))
        st.session_state.chat = []
    for role, text in st.session_state.chat:
        st.chat_message(role).markdown(text)
    if q := st.chat_input("Ask about your costs, for example: why did costs go up this month?"):
        st.session_state.chat.append(("user", q))
        st.chat_message("user").markdown(q)
        with st.spinner("Checking the data..."):
            answer = st.session_state.agent.ask(q)
        st.session_state.chat.append(("assistant", answer))
        st.chat_message("assistant").markdown(answer)


def main() -> None:
    st.set_page_config(page_title="FinOps Agent", layout="wide")
    data = os.environ.get("FINOPS_DATA", "data/demo")
    try:
        store = load_store(data)
    except FileNotFoundError as exc:
        st.error(str(exc))
        st.stop()
    lo, hi = store.date_range()
    with st.sidebar:
        st.title("FinOps Agent")
        page = st.radio("View", ["Overview", "Billing explorer", "Savings", "Developer tools", "Ask AI"])
        st.caption(f"Data: {lo} to {hi}")
        st.caption("Read-only. Nothing in this portal changes your cloud.")
    {"Overview": lambda: overview(store, data), "Billing explorer": lambda: explorer(store),
     "Savings": lambda: savings_page(data), "Developer tools": lambda: dev_tools(store, data),
     "Ask AI": lambda: ask_ai(store)}[page]()


if __name__ == "__main__":
    main()
