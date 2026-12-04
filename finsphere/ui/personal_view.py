"""
FinSphere UI - Personal Finance View
Thin budget progress bars (amber 80%, red 100%+), SVG savings goal rings with ETA,
auto-categorizer with confidence, duplicate Confirm/Dismiss, and Correct Category dialog.
"""

from datetime import datetime
import html
import streamlit as st

from finsphere.exceptions import InsufficientFunds
from finsphere.modules.ai_engine import (
    generate_financial_recommendations,
    intelligent_categorize,
)
from finsphere.modules.personal import (
    add_savings_goal,
    add_transaction,
    contribute_to_goal,
    get_budgets,
    get_personal_account,
    get_personal_analytics,
    get_savings_goals,
    get_transactions,
    set_budget,
)
from finsphere.modules.pipeline import (
    confirm_duplicate,
    correct_transaction_category,
    dismiss_duplicate,
)
from finsphere.money import fmt_inr, from_paise, to_paise
from finsphere.ui.charts import plot_category_donut
from finsphere.ui.components import (
    alert_row,
    empty_state,
    goal_ring_card,
    page_header,
    progress_bar,
    section_header,
    stat_card,
    status_pill,
)

CATEGORIES = [
    "Groceries",
    "Dining & Takeout",
    "Rent & Housing",
    "Utilities & Bills",
    "Transportation",
    "Entertainment",
    "Shopping",
    "Electronics",
    "Healthcare",
    "Education",
    "Investment & Trading",
    "Salary",
    "Freelance & Consulting",
    "Miscellaneous",
]


@st.dialog("Correct Transaction Category")
def _correct_category_dialog(tx: dict) -> None:
    st.markdown(f"**{tx['description']}**")
    st.caption(
        f"Current category: {tx['category']} · Amount: {fmt_inr(int(tx['amount']), show_sign=True)}"
    )
    default_idx = CATEGORIES.index(tx["category"]) if tx["category"] in CATEGORIES else 0
    new_cat = st.selectbox("New Category", CATEGORIES, index=default_idx, key=f"dlg_cat_{tx['id']}")
    default_pattern = (tx.get("counterparty") or tx["description"]).strip()
    rule_pattern = st.text_input(
        "Learn Rule Pattern (merchant or keyword)",
        value=default_pattern,
        key=f"dlg_pat_{tx['id']}",
    )
    if st.button("Save Correction & Learn Rule", type="primary", use_container_width=True):
        try:
            correct_transaction_category(
                tx_id=tx["id"],
                new_category=new_cat,
                learn_rule=True,
                pattern=rule_pattern,
            )
            st.toast(f"Updated to {new_cat} and saved learned rule")
            st.rerun()
        except ValueError as exc:
            st.error(str(exc))


def _goal_eta_label(target_date_str: str, current_paise: int, target_paise: int) -> str:
    if current_paise >= target_paise:
        return "Completed"
    try:
        target_dt = datetime.strptime(target_date_str[:10], "%Y-%m-%d")
        days_left = max(0, (target_dt - datetime.now()).days)
        months_left = max(1, round(days_left / 30))
        return f"{months_left} mo ({target_date_str[:10]})"
    except ValueError:
        return target_date_str


@st.fragment
def _render_transactions_tab() -> None:
    section_header("Record Transaction", "Auto-categorized with learned rules and duplicate protection")
    col_a, col_b = st.columns(2)
    with col_a:
        desc = st.text_input(
            "Description",
            placeholder="e.g. Blue Tokai Cold Brew, BigBasket Order",
            key="pers_tx_desc",
        )
        amount = st.number_input(
            "Amount (INR)",
            min_value=1.0,
            max_value=1000000.0,
            value=450.0,
            step=50.0,
            key="pers_tx_amt",
        )
    with col_b:
        cparty = st.text_input(
            "Merchant / Counterparty",
            placeholder="e.g. Blue Tokai",
            key="pers_tx_cparty",
        )
        c_type, c_meth = st.columns(2)
        with c_type:
            tx_type = st.selectbox("Type", ["expense", "income"], key="pers_tx_type")
        with c_meth:
            method = st.selectbox(
                "Method",
                ["UPI", "Card", "NetBanking", "Cash", "Bank Transfer"],
                key="pers_tx_meth",
            )

    predicted_cat, conf = intelligent_categorize(desc or "Sample", cparty)
    cat_choices = ["Auto-Detect"] + CATEGORIES
    selected_cat = st.selectbox(
        f"Category (AI suggestion: {predicted_cat} · {int(conf * 100)}% confidence)",
        cat_choices,
        index=0,
        key="pers_tx_cat",
    )

    if st.button("Record Transaction", type="primary", use_container_width=True, key="pers_tx_submit"):
        if not desc.strip():
            st.error("Please enter a transaction description.")
        else:
            cat_arg = None if selected_cat == "Auto-Detect" else selected_cat
            try:
                res = add_transaction(
                    account_id="ACC-PERS-01",
                    description=desc.strip(),
                    amount=to_paise(amount),
                    tx_type=tx_type,
                    category=cat_arg,
                    counterparty=cparty.strip(),
                    payment_method=method,
                )
                if res["status"] == "flagged":
                    st.toast(f"Flagged as duplicate ({res['category']})", icon="⚠️")
                else:
                    st.toast(f"Recorded in {res['category']} ({int(res['confidence']*100)}% confidence)")
                st.rerun()
            except InsufficientFunds as exc:
                st.error(str(exc))

    txs = get_transactions("ACC-PERS-01", limit=60)
    flagged = [t for t in txs if t["status"] == "flagged"]
    if flagged:
        section_header("Flagged Duplicates", "Confirm to post a reversal or dismiss to complete")
        for ftx in flagged:
            st.markdown(
                f"""
                <div class="fs-banner-warning">
                    <div class="fs-banner-title">Potential Duplicate: {html.escape(ftx['description'])}</div>
                    <div class="fs-banner-desc fs-num">
                        {html.escape(fmt_inr(abs(int(ftx['amount']))))} · {html.escape(ftx['date'][:16])} · {html.escape(ftx['category'])}
                    </div>
                </div>
                """,
                unsafe_allow_html=True,
            )
            fc1, fc2 = st.columns(2)
            with fc1:
                if st.button("Confirm Duplicate (Reverse)", key=f"pers_conf_{ftx['id']}", use_container_width=True):
                    confirm_duplicate(ftx["id"])
                    st.toast("Duplicate confirmed and reversal row posted")
                    st.rerun()
            with fc2:
                if st.button("Dismiss Flag (Complete)", key=f"pers_dism_{ftx['id']}", use_container_width=True):
                    try:
                        dismiss_duplicate(ftx["id"])
                        st.toast("Transaction restored to completed")
                        st.rerun()
                    except InsufficientFunds as exc:
                        st.error(str(exc))

    section_header("Transaction Ledger", "Click Correct to recategorize and train learned rules")
    visible_txs = [t for t in txs if t["type"] != "opening"]
    if not visible_txs:
        empty_state("No transactions yet", "Record an income or expense above.")
        return

    reversed_ids = {t["reversal_of"] for t in txs if t.get("reversal_of")}
    for tx in visible_txs[:20]:
        amt = int(tx["amount"])
        amt_cls = "fs-amt-pos" if amt >= 0 else "fs-amt-neg"
        cat_pill = status_pill(tx["category"], "accent")
        st_pill = status_pill(tx["status"])
        col_row, col_btn = st.columns([5, 1])
        with col_row:
            st.markdown(
                f"""
                <div class="fs-tx-row">
                    <div class="fs-tx-main">
                        <div class="fs-tx-desc">{html.escape(tx['description'])}</div>
                        <div class="fs-tx-meta">
                            <span>{html.escape(tx['date'][:16])}</span>
                            <span>·</span>
                            <span>{html.escape(tx.get('merchant') or tx.get('counterparty') or tx['payment_method'])}</span>
                            {cat_pill}
                            {st_pill}
                        </div>
                    </div>
                    <div class="fs-row-amt {amt_cls}">{html.escape(fmt_inr(amt, show_sign=True))}</div>
                </div>
                """,
                unsafe_allow_html=True,
            )
        with col_btn:
            can_correct = (
                tx["status"] == "completed"
                and tx["type"] in ("expense", "income")
                and tx["id"] not in reversed_ids
            )
            if can_correct:
                if st.button("Correct", key=f"pers_corr_{tx['id']}", use_container_width=True):
                    _correct_category_dialog(tx)


def render_personal_view() -> None:
    page_header(
        "Personal Finance",
        "Dynamic query-computed budgets, savings goal rings, and smart categorization.",
    )

    account = get_personal_account("ACC-PERS-01")
    if not account:
        empty_state("Personal account missing", "Reset demo data from the sidebar.")
        return

    analytics = get_personal_analytics("ACC-PERS-01")
    c1, c2, c3, c4 = st.columns(4)
    with c1:
        stat_card("Available Balance", fmt_inr(account["balance"]), "Liquid checking", "accent")
    with c2:
        stat_card("Income", fmt_inr(analytics["total_income"]), "Salary & consulting", "positive")
    with c3:
        stat_card("Expenses", fmt_inr(analytics["total_expense"]), "Completed debits", "negative")
    with c4:
        stat_card(
            "Net Savings",
            fmt_inr(analytics["net_savings"]),
            f"Savings rate {analytics['savings_rate_pct']}%",
            "positive" if analytics["net_savings"] >= 0 else "warning",
        )

    tab_ledger, tab_budgets_goals, tab_analytics = st.tabs(
        ["Ledger", "Budgets & Goals", "Analytics"]
    )

    with tab_ledger:
        _render_transactions_tab()

    with tab_budgets_goals:
        b_col, g_col = st.columns(2)
        with b_col:
            section_header("Monthly Budgets", "Amber at 80%, red at 100%+")
            budgets = get_budgets("ACC-PERS-01")
            if budgets:
                with st.container(border=True):
                    for b in budgets:
                        progress_bar(
                            label=b["category"],
                            spent_paise=int(b["spent_amount"]),
                            allocated_paise=int(b["allocated_amount"]),
                        )
            else:
                empty_state("No budgets configured", "Create a monthly category limit below.")

            with st.form("set_budget_form"):
                cat_b = st.selectbox("Category", CATEGORIES[:9])
                cap_inr = st.number_input("Monthly Cap (INR)", min_value=500.0, max_value=500000.0, value=10000.0, step=500.0)
                if st.form_submit_button("Save Budget", use_container_width=True):
                    set_budget("ACC-PERS-01", cat_b, to_paise(cap_inr))
                    st.toast(f"Budget saved for {cat_b}")
                    st.rerun()

        with g_col:
            section_header("Savings Goals", "Progress rings with target ETA")
            goals = get_savings_goals("ACC-PERS-01")
            if goals:
                for g in goals:
                    eta = _goal_eta_label(g["target_date"], int(g["current_amount"]), int(g["target_amount"]))
                    goal_ring_card(
                        title=g["title"],
                        category=g["category"],
                        current_paise=int(g["current_amount"]),
                        target_paise=int(g["target_amount"]),
                        eta_text=eta,
                    )
                    with st.popover(f"Deposit to {g['title']}"):
                        max_dep = max(100.0, from_paise(account["balance"]))
                        dep_amt = st.number_input(
                            "Deposit Amount (INR)",
                            min_value=100.0,
                            max_value=max_dep,
                            value=min(1000.0, max_dep),
                            step=500.0,
                            key=f"dep_amt_{g['id']}",
                        )
                        if st.button("Confirm Deposit", key=f"dep_btn_{g['id']}", type="primary"):
                            try:
                                contribute_to_goal(g["id"], to_paise(dep_amt), "ACC-PERS-01")
                                st.toast(f"Deposited {fmt_inr(to_paise(dep_amt), decimals=0)} into {g['title']}")
                                st.rerun()
                            except InsufficientFunds as exc:
                                st.error(str(exc))
            else:
                empty_state("No savings goals yet", "Add a savings target below.")

            with st.form("new_goal_form"):
                g_title = st.text_input("New Goal Title", placeholder="e.g. Home Solar Backup")
                g_target = st.number_input("Target Amount (INR)", min_value=1000.0, max_value=5000000.0, value=50000.0, step=1000.0)
                g_date = st.date_input("Target Date")
                g_cat = st.selectbox("Goal Category", ["Safety", "Technology", "Travel", "Vehicle", "General"])
                if st.form_submit_button("Create Goal", use_container_width=True):
                    if g_title.strip():
                        add_savings_goal("ACC-PERS-01", g_title.strip(), to_paise(g_target), g_date.strftime("%Y-%m-%d"), g_cat)
                        st.toast(f"Created goal: {g_title}")
                        st.rerun()

    with tab_analytics:
        a1, a2 = st.columns([1, 1])
        with a1:
            section_header("Category Breakdown", "Completed personal expenses")
            with st.container(border=True):
                st.plotly_chart(
                    plot_category_donut(analytics["category_spending"]),
                    use_container_width=True,
                    config={"displayModeBar": False},
                )
        with a2:
            section_header("50/30/20 Advisory", "Data-backed recommendations")
            goals = get_savings_goals("ACC-PERS-01")
            reserve = sum(int(g["current_amount"]) for g in goals)
            recs = generate_financial_recommendations(
                analytics["total_income"],
                analytics["total_expense"],
                analytics["category_spending"],
                reserve,
            )
            if recs:
                for rec in recs:
                    sev = "critical" if rec["priority"] == "Critical" else ("high" if rec["priority"] == "High" else "low")
                    alert_row(rec["title"], f"{rec['message']} ({rec['impact']})", sev)
            else:
                empty_state("No recommendations yet", "Add income and expenses to compute 50/30/20 health.")
