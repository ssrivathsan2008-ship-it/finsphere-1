"""
FinSphere UI - Family Finance & Governance View
Approval cards (amount, merchant, exceeded limit, teen MTD mini bar, note, expiry countdown,
Approve/Reject via st.dialog), limit usage meters, allowance schedule, and PIN role gating.
"""

from datetime import datetime
import html
import streamlit as st

from finsphere.database.db import execute_query
from finsphere.exceptions import InsufficientFunds, InvalidApprovalState, PermissionDenied
from finsphere.modules.auth import get_active_actor, set_active_actor
from finsphere.modules.family import (
    disburse_allowance,
    disburse_monthly_allowance,
    get_family_accounts,
    get_linked_teens,
    get_pending_approvals,
    get_teen_limit_usage,
    request_teen_transaction,
    review_approval,
    set_category_limit,
    update_daily_limit,
    update_monthly_allowance,
    update_monthly_limit,
    update_spending_limit,
)
from finsphere.money import fmt_inr, from_paise, to_paise
from finsphere.ui.components import (
    empty_state,
    page_header,
    progress_bar,
    section_header,
    stat_card,
    status_pill,
)


def _expiry_countdown(expires_at: str) -> str:
    if not expires_at:
        return "48h window"
    try:
        exp_dt = datetime.strptime(expires_at[:19], "%Y-%m-%d %H:%M:%S")
        diff = exp_dt - datetime.now()
        total_mins = int(diff.total_seconds() // 60)
        if total_mins <= 0:
            return "Expiring now"
        hours, mins = divmod(total_mins, 60)
        return f"{hours}h {mins}m remaining"
    except ValueError:
        return expires_at


@st.dialog("Confirm Parent Decision")
def _review_approval_dialog(approval: dict, action: str, note: str) -> None:
    actor = st.session_state.get("actor")
    set_active_actor(actor)
    verb = "Approve" if action == "approved" else "Reject"
    st.markdown(f"### {verb} Teen Purchase")
    st.markdown(
        f"**{approval['description']}** at **{approval.get('merchant') or 'Merchant'}** for **{fmt_inr(int(approval['amount']))}**"
    )
    if approval.get("limit_reason"):
        st.caption(f"Triggered rule: {approval['limit_reason']}")
    if note.strip():
        st.caption(f"Parent note: {note.strip()}")

    parent_pin = st.text_input(
        "Parent 4-Digit Approval PIN",
        type="password",
        max_chars=4,
        placeholder="Enter 4-digit PIN (demo: 1234)",
        key=f"dlg_pin_{approval['id']}_{action}",
    )

    if st.button(f"Confirm {verb}", type="primary", use_container_width=True):
        try:
            review_approval(
                approval["id"],
                action,
                note.strip(),
                actor=actor,
                pin=parent_pin,
            )
            st.toast(f"Request {action}: {fmt_inr(int(approval['amount']))}")
            st.rerun()
        except (InsufficientFunds, InvalidApprovalState, PermissionError, ValueError) as exc:
            st.error(str(exc))


def render_family_view() -> None:
    page_header(
        "Family Finance",
        "Allowance scheduling, four-tier teen spending limits, and PIN-protected approval workflows.",
    )

    actor = get_active_actor()
    try:
        accounts = get_family_accounts(actor=actor)
        teens = get_linked_teens(actor=actor)
    except PermissionDenied as exc:
        st.error(str(exc))
        return

    parent = accounts["parent"]
    if not parent or not teens:
        empty_state("Family accounts missing", "No linked teen or parent account found for your profile.")
        return

    if len(teens) > 1:
        teen_labels = {f"{t['name']} ({t['id']})": t for t in teens}
        chosen_teen_lbl = st.selectbox("Linked Teen Account", list(teen_labels.keys()))
        teen = teen_labels[chosen_teen_lbl]
    else:
        teen = teens[0]

    usage = get_teen_limit_usage(teen["id"], actor=actor)
    is_parent = bool(actor and actor.role == "parent")

    if is_parent:
        c1, c2, c3 = st.columns(3)
        with c1:
            stat_card("Parent Balance", fmt_inr(parent["balance"]), parent["name"], "accent")
        with c2:
            stat_card(
                "Teen Balance",
                fmt_inr(teen["balance"]),
                f"Allowance {fmt_inr(teen['monthly_allowance'], decimals=0)}/mo",
                "positive" if teen["balance"] >= to_paise(1000) else "warning",
            )
        with c3:
            m_cap = usage["monthly_limit"] or to_paise(10000)
            stat_card(
                "Teen Month-to-Date",
                fmt_inr(usage["monthly_spent"]),
                f"of {fmt_inr(m_cap, decimals=0)} monthly cap",
                "warning" if usage["monthly_spent"] >= m_cap * 0.8 else "neutral",
            )

        tab_appr, tab_limits, tab_sim, tab_hist = st.tabs(
            ["Approvals", "Limits & Pay", "Simulator", "History"]
        )
    else:
        c2, c3 = st.columns(2)
        with c2:
            stat_card(
                "My Balance",
                fmt_inr(teen["balance"]),
                f"Allowance {fmt_inr(teen['monthly_allowance'], decimals=0)}/mo",
                "positive" if teen["balance"] >= to_paise(1000) else "warning",
            )
        with c3:
            m_cap = usage["monthly_limit"] or to_paise(10000)
            stat_card(
                "Month-to-Date Spend",
                fmt_inr(usage["monthly_spent"]),
                f"of {fmt_inr(m_cap, decimals=0)} monthly cap",
                "warning" if usage["monthly_spent"] >= m_cap * 0.8 else "neutral",
            )

        tab_appr = None
        tab_limits = None
        tab_sim, tab_hist = st.tabs(["Spend Request", "History"])

    if tab_appr is not None:
        with tab_appr:
            section_header("Pending Approval Queue", "Requests exceeding teen limits expire after 48 hours")
            approvals = get_pending_approvals(parent["id"])
            if not approvals:
                empty_state("No pending approvals", "All teen requests are within limits or already reviewed.")
            else:
                for appr in approvals:
                    merchant = appr.get("merchant") or "Merchant"
                    exceeded = appr.get("limit_reason") or f"Per-transaction limit ({fmt_inr(teen['spending_limit'], decimals=0)})"
                    countdown = _expiry_countdown(appr.get("expires_at") or "")
                    st.markdown(
                        f"""
                        <div class="fs-appr-card">
                            <div class="fs-appr-head">
                                <div>
                                    <div class="fs-appr-merchant">{html.escape(appr['description'])} · {html.escape(merchant)}</div>
                                    <div class="fs-appr-meta">
                                        {status_pill(appr['category'], 'accent')}
                                        {status_pill(countdown, 'warning')}
                                    </div>
                                </div>
                                <div class="fs-appr-amt">{html.escape(fmt_inr(int(appr['amount'])))}</div>
                            </div>
                            <div class="fs-appr-meta">Exceeded: {html.escape(exceeded)}</div>
                        </div>
                        """,
                        unsafe_allow_html=True,
                    )
                    if usage["monthly_limit"] > 0:
                        progress_bar("Teen Month-to-Date Spend", usage["monthly_spent"], usage["monthly_limit"])

                    n_col, b1, b2 = st.columns([2, 1, 1])
                    with n_col:
                        note = st.text_input(
                            "Decision note (optional)",
                            key=f"fam_note_{appr['id']}",
                            placeholder="Optional note for teen",
                            label_visibility="collapsed",
                        )
                    with b1:
                        if st.button("Approve", key=f"fam_app_{appr['id']}", type="primary", use_container_width=True):
                            _review_approval_dialog(appr, "approved", note)
                    with b2:
                        if st.button("Reject", key=f"fam_rej_{appr['id']}", use_container_width=True):
                            _review_approval_dialog(appr, "rejected", note)

    if tab_limits is not None:
        with tab_limits:
            l_col, a_col = st.columns(2)
            with l_col:
                section_header("Limit Usage Meters", "Live spend vs configured caps")
                with st.container(border=True):
                    if usage["daily_limit"] > 0:
                        progress_bar("Daily Spend", usage["daily_spent"], usage["daily_limit"])
                    if usage["monthly_limit"] > 0:
                        progress_bar("Monthly Spend", usage["monthly_spent"], usage["monthly_limit"])
                    for cl in usage["category_limits"]:
                        progress_bar(f"Category · {cl['category']}", cl["spent"], cl["monthly_cap"])

                with st.form("fam_limits_form"):
                    new_tx_lim = st.number_input("Per-Transaction Limit (INR)", min_value=100.0, max_value=50000.0, value=from_paise(teen["spending_limit"]), step=100.0)
                    new_daily_lim = st.number_input("Daily Limit (INR)", min_value=0.0, max_value=100000.0, value=from_paise(usage["daily_limit"]), step=500.0)
                    new_monthly_lim = st.number_input("Monthly Limit (INR)", min_value=0.0, max_value=300000.0, value=from_paise(usage["monthly_limit"]), step=500.0)
                    cat_name = st.selectbox("Category Cap Target", ["Electronics", "Entertainment", "Shopping", "Dining & Takeout", "Education"])
                    cat_cap = st.number_input("Category Monthly Cap (INR)", min_value=0.0, max_value=100000.0, value=2000.0, step=250.0)
                    if st.form_submit_button("Update Limits", type="primary", use_container_width=True):
                        try:
                            update_spending_limit(teen["id"], to_paise(new_tx_lim))
                            update_daily_limit(teen["id"], to_paise(new_daily_lim))
                            update_monthly_limit(teen["id"], to_paise(new_monthly_lim))
                            set_category_limit(teen["id"], cat_name, to_paise(cat_cap))
                            st.toast("Family spending guardrails updated")
                            st.rerun()
                        except PermissionError as exc:
                            st.error(str(exc))

            with a_col:
                section_header("Allowance Schedule", "One monthly payout guarded by last_disbursed_month")
                curr_month = datetime.now().strftime("%Y-%m")
                already_paid = teen.get("last_disbursed_month") == curr_month
                pill = status_pill(f"Disbursed ({curr_month})", "positive") if already_paid else status_pill(f"Due ({curr_month})", "warning")
                st.markdown(
                    f"""
                    <div class="fs-card">
                        <div class="fs-label">Scheduled Monthly Allowance</div>
                        <div class="fs-stat-val fs-num">{html.escape(fmt_inr(teen['monthly_allowance']))}</div>
                        <div class="fs-stat-sub">{pill}</div>
                    </div>
                    """,
                    unsafe_allow_html=True,
                )
                if st.button(
                    "Disburse Monthly Allowance",
                    type="primary",
                    disabled=already_paid,
                    use_container_width=True,
                ):
                    try:
                        res = disburse_monthly_allowance(parent["id"], teen["id"])
                        st.toast(f"Disbursed {fmt_inr(res['amount'])} for {res['month_year']}")
                        st.rerun()
                    except (InsufficientFunds, ValueError, PermissionError) as exc:
                        st.error(str(exc))

                with st.form("fam_instant_allowance"):
                    st.markdown("**Adjust Default or Send Instant Transfer**")
                    new_all = st.number_input("Monthly Allowance Setting (INR)", min_value=500.0, max_value=50000.0, value=from_paise(teen["monthly_allowance"]), step=500.0)
                    instant_amt = st.number_input("Instant Transfer Amount (INR)", min_value=100.0, max_value=50000.0, value=1000.0, step=100.0)
                    c_save, c_send = st.columns(2)
                    with c_save:
                        save_btn = st.form_submit_button("Save Setting", use_container_width=True)
                    with c_send:
                        send_btn = st.form_submit_button("Send Instant", use_container_width=True)
                    if save_btn:
                        update_monthly_allowance(teen["id"], to_paise(new_all))
                        st.toast("Monthly allowance updated")
                        st.rerun()
                    if send_btn:
                        try:
                            disburse_allowance(parent["id"], teen["id"], to_paise(instant_amt))
                            st.toast(f"Transferred {fmt_inr(to_paise(instant_amt))}")
                            st.rerun()
                        except (InsufficientFunds, PermissionError) as exc:
                            st.error(str(exc))

    with tab_sim:
        if not is_parent:
            section_header("My Spend Summary", "Remaining balance and current spend")
            with st.container(border=True):
                if usage["daily_limit"] > 0:
                    progress_bar("Daily Spend", usage["daily_spent"], usage["daily_limit"])
                if usage["monthly_limit"] > 0:
                    progress_bar("Monthly Spend", usage["monthly_spent"], usage["monthly_limit"])
                for cl in usage["category_limits"]:
                    progress_bar(f"Category · {cl['category']}", cl["spent"], cl["monthly_cap"])

        section_header("Teen Purchase Simulator", "Under-limit spends complete immediately; over-limit requests route to Parent")
        with st.form("teen_spend_form"):
            sc1, sc2 = st.columns(2)
            with sc1:
                sim_item = st.text_input("Item / Description", value="Mechanical Gaming Keyboard")
                sim_merchant = st.text_input("Merchant", value="Amazon India")
            with sc2:
                sim_amt = st.number_input("Amount (INR)", min_value=10.0, max_value=50000.0, value=2400.0, step=100.0)
                sim_cat = st.selectbox("Category", ["Auto-Detect", "Electronics", "Shopping", "Dining & Takeout", "Entertainment", "Education"])
            if st.form_submit_button("Submit Teen Purchase", type="primary", use_container_width=True):
                try:
                    ok, msg, req_id = request_teen_transaction(
                        teen_account_id=teen["id"],
                        parent_account_id=parent["id"],
                        amount=to_paise(sim_amt),
                        description=sim_item.strip(),
                        category=sim_cat,
                        merchant=sim_merchant.strip(),
                    )
                    if ok:
                        st.toast(f"Approved: {msg}")
                    else:
                        st.toast(f"Pending/Flagged ({req_id}): {msg}", icon="⏳")
                    st.rerun()
                except InsufficientFunds as exc:
                    st.error(str(exc))

    with tab_hist:
        section_header("Family Approval History", "Approved, rejected, and expired requests")
        rows = execute_query(
            """SELECT requested_at, description, merchant, category, amount, status, limit_reason, parent_notes
               FROM family_approvals
               WHERE teen_account_id = ?
               ORDER BY requested_at DESC""",
            (teen["id"],),
        )
        if not rows:
            empty_state("No approval history", "Over-limit teen transactions will appear here.")
        else:
            for r in rows:
                st.markdown(
                    f"""
                    <div class="fs-tx-row">
                        <div class="fs-tx-main">
                            <div class="fs-tx-desc">{html.escape(r['description'])} · {html.escape(r.get('merchant') or 'Merchant')}</div>
                            <div class="fs-tx-meta">
                                <span>{html.escape(r['requested_at'][:16])}</span>
                                {status_pill(r['category'], 'neutral')}
                                {status_pill(r['status'])}
                                <span>{html.escape(r.get('parent_notes') or r.get('limit_reason') or '')}</span>
                            </div>
                        </div>
                        <div class="fs-row-amt">{html.escape(fmt_inr(int(r['amount'])))}</div>
                    </div>
                    """,
                    unsafe_allow_html=True,
                )
