"""
FinSphere UI - Command Dashboard View
Hero net worth + sparkline + delta pill, 3 stat cards,
cash-flow area chart (2/3) beside Attention feed (1/3) with one-tap actions.
"""

import html
import streamlit as st

from finsphere.database.db import execute_insert, execute_query
from finsphere.exceptions import InsufficientFunds
from finsphere.modules.business import get_cash_flow_metrics
from finsphere.modules.personal import get_personal_analytics
from finsphere.modules.pipeline import confirm_duplicate, dismiss_duplicate
from finsphere.money import fmt_inr
from finsphere.ui.charts import plot_cash_flow_area, plot_hero_sparkline
from finsphere.ui.components import (
    alert_row,
    empty_state,
    hero_number,
    page_header,
    section_header,
    stat_card,
    status_pill,
)


@st.fragment
def _render_attention_feed() -> None:
    section_header("Attention", "Active alerts & one-tap resolution")
    alerts = execute_query(
        "SELECT * FROM ai_alerts WHERE status = 'active' ORDER BY created_at DESC LIMIT 6"
    )
    if not alerts:
        empty_state("All clear", "No active alerts across your accounts.")
        return

    for alt in alerts:
        alert_row(alt["title"], alt["message"], alt["severity"])
        rel_id = alt.get("related_id") or ""
        if alt["alert_type"] == "duplicate" and rel_id:
            tx_rows = execute_query("SELECT status FROM transactions WHERE id = ?", (rel_id,))
            if tx_rows and tx_rows[0]["status"] == "flagged":
                c1, c2 = st.columns(2)
                with c1:
                    if st.button("Confirm Dup", key=f"dash_conf_{alt['id']}", use_container_width=True):
                        try:
                            confirm_duplicate(rel_id)
                            st.toast("Duplicate confirmed and reversal posted")
                            st.rerun()
                        except (InsufficientFunds, ValueError) as exc:
                            st.error(str(exc))
                with c2:
                    if st.button("Dismiss", key=f"dash_dism_{alt['id']}", use_container_width=True):
                        try:
                            dismiss_duplicate(rel_id)
                            st.toast("Flag dismissed and transaction completed")
                            st.rerun()
                        except (InsufficientFunds, ValueError) as exc:
                            st.error(str(exc))
                continue

        if st.button("Resolve", key=f"dash_res_{alt['id']}", use_container_width=True):
            execute_insert("UPDATE ai_alerts SET status = 'dismissed' WHERE id = ?", (alt["id"],))
            st.toast(f"Resolved: {alt['title']}")
            st.rerun()


def render_overview() -> None:
    page_header(
        "Command Dashboard",
        "Consolidated balances, cash flow, and priority signals across Personal, Family, and Business.",
    )

    accounts = execute_query("SELECT * FROM accounts")
    total_net_worth = sum(int(a["balance"]) for a in accounts)

    pers_analytics = get_personal_analytics("ACC-PERS-01")
    biz_metrics = get_cash_flow_metrics("ACC-BIZ-01")

    total_income = int(pers_analytics["total_income"]) + int(biz_metrics["total_sales"])
    total_expenses = int(pers_analytics["total_expense"]) + int(biz_metrics["total_expenses"])
    net_savings = total_income - total_expenses

    # Combine historical flows for hero sparkline
    daily_combined = {}
    all_txs = execute_query(
        "SELECT substr(date, 1, 10) AS d, amount FROM transactions WHERE status = 'completed' AND type NOT IN ('opening', 'reversal') ORDER BY d ASC"
    )
    for row in all_txs:
        daily_combined[row["d"]] = daily_combined.get(row["d"], 0) + int(row["amount"])
    spark_series = sorted(daily_combined.items(), key=lambda x: x[0])

    # Hero Net Worth + Sparkline
    hero_col, spark_col = st.columns([2, 1])
    with hero_col:
        hero_number(
            label="Total Net Worth",
            amount_paise=total_net_worth,
            delta_text=f"{fmt_inr(net_savings, show_sign=True, decimals=0)} period net",
            delta_tone="positive" if net_savings >= 0 else "negative",
            context_text=f"Across {len(accounts)} active accounts",
        )
    with spark_col:
        with st.container(border=True):
            st.markdown('<div class="fs-label">Balance Trajectory</div>', unsafe_allow_html=True)
            st.plotly_chart(
                plot_hero_sparkline(spark_series, total_net_worth),
                use_container_width=True,
                config={"displayModeBar": False},
            )

    # 3 Stat Cards
    c1, c2, c3 = st.columns(3)
    with c1:
        stat_card(
            "Total Inflow",
            fmt_inr(total_income, decimals=0),
            "Personal + Business revenue",
            "positive",
        )
    with c2:
        stat_card(
            "Total Outflow",
            fmt_inr(total_expenses, decimals=0),
            "Living + Operating expenses",
            "negative",
        )
    with c3:
        rate = pers_analytics["savings_rate_pct"]
        stat_card(
            "Net Capital",
            fmt_inr(net_savings, decimals=0),
            f"Personal savings rate {rate}%",
            "positive" if net_savings >= 0 else "warning",
        )

    # 2/3 Cash-Flow Area Chart beside 1/3 Attention Feed
    main_col, side_col = st.columns([2, 1])
    with main_col:
        section_header("Cash Flow", "Daily inflows, outflows, and net movement")
        with st.container(border=True):
            st.plotly_chart(
                plot_cash_flow_area(spark_series),
                use_container_width=True,
                config={"displayModeBar": False},
            )

    with side_col:
        _render_attention_feed()

    # Recent Ecosystem Activity
    section_header("Recent Activity", "Latest 8 transactions across all accounts")
    recent = execute_query(
        """SELECT t.date, a.name AS account_name, t.description, t.category, t.amount, t.status
           FROM transactions t
           JOIN accounts a ON t.account_id = a.id
           WHERE t.type != 'opening'
           ORDER BY t.date DESC LIMIT 8"""
    )
    if not recent:
        empty_state("No recent transactions", "Add a personal or business transaction to get started.")
        return

    for tx in recent:
        amt = int(tx["amount"])
        amt_cls = "fs-amt-pos" if amt >= 0 else "fs-amt-neg"
        pill_cat = status_pill(tx["category"], "neutral")
        pill_st = status_pill(tx["status"])
        st.markdown(
            f"""
            <div class="fs-tx-row">
                <div class="fs-tx-main">
                    <div class="fs-tx-desc">{html.escape(tx['description'])}</div>
                    <div class="fs-tx-meta">
                        <span>{html.escape(tx['account_name'])}</span>
                        <span>·</span>
                        <span>{html.escape(tx['date'][:16])}</span>
                        {pill_cat}
                        {pill_st}
                    </div>
                </div>
                <div class="fs-row-amt {amt_cls}">{html.escape(fmt_inr(amt, show_sign=True))}</div>
            </div>
            """,
            unsafe_allow_html=True,
        )
