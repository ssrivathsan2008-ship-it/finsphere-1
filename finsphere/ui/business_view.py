"""
FinSphere UI - Small Business & Cash Flow View
Invoice aging with coloured status pills, inventory with low-stock chips,
30-day forecast with confidence band & amber shortfall line, and shortfall banner.
"""

from datetime import datetime, timedelta
import html
import streamlit as st

from finsphere.database.db import execute_insert
from finsphere.exceptions import InsufficientFunds
from finsphere.modules.auth import get_active_actor
from finsphere.modules.business import (
    create_invoice,
    get_business_account,
    get_business_transactions,
    get_cash_flow_metrics,
    get_inventory_items,
    get_invoices,
    mark_invoice_paid,
    record_inventory_expense,
    record_sale,
)
from finsphere.modules.notifications import (
    draft_overdue_reminder,
    is_smtp_enabled,
    send_reminder_email,
)
from finsphere.money import fmt_inr, to_paise
from finsphere.ui.charts import plot_forecast_chart
from finsphere.ui.components import (
    empty_state,
    page_header,
    section_header,
    stat_card,
    status_pill,
)


def _aging_label(due_date_str: str, status: str) -> str:
    if status == "paid":
        return "Settled"
    try:
        due_dt = datetime.strptime(due_date_str[:10], "%Y-%m-%d").date()
        delta = (due_dt - datetime.now().date()).days
        if delta < 0:
            return f"{abs(delta)}d overdue"
        if delta == 0:
            return "Due today"
        return f"Due in {delta}d"
    except ValueError:
        return due_date_str


@st.dialog("Draft Payment Reminder")
def _draft_reminder_dialog(invoice_id: str) -> None:
    actor = get_active_actor()
    draft = draft_overdue_reminder(invoice_id, actor=actor)
    st.markdown(f"**{draft['invoice_number']}** · {draft['client_name']} · {fmt_inr(draft['amount'])}")
    if draft["days_overdue"] > 0:
        st.caption(f"Overdue by {draft['days_overdue']} day(s). Click the copy icon in the box below to copy.")

    st.code(draft["full_text"], language="text")
    st.text_area("Editable preview", value=draft["body"], height=180, key=f"rem_preview_{invoice_id}")

    smtp_on = is_smtp_enabled()
    if smtp_on:
        to_email = st.text_input("Recipient Email", placeholder="accounts@client.com", key=f"rem_to_{invoice_id}")
        if st.button("Send Email Reminder", type="primary", use_container_width=True):
            try:
                send_reminder_email(to_email, draft["subject"], draft["body"], actor=actor)
                st.toast(f"Reminder sent to {to_email}")
                st.rerun()
            except Exception as exc:
                st.error(str(exc))
    else:
        st.caption("Optional SMTP email sending is DISABLED by default in secrets; FinSphere never sends emails or SMS automatically.")


def render_business_view() -> None:
    page_header(
        "Small Business & Cash Flow",
        "Receivables/payables aging, inventory reorder triggers, and 30-day shortfall forecasting.",
    )

    account = get_business_account("ACC-BIZ-01")
    if not account:
        empty_state("Business account missing", "Reset demo data from the sidebar.")
        return

    metrics = get_cash_flow_metrics("ACC-BIZ-01")
    shortfall = metrics.get("shortfall")

    # Shortfall Banner with "Send reminder" action
    if shortfall:
        rec_invs = shortfall.get("recommended_invoices") or []
        if rec_invs:
            top_inv = rec_invs[0]
            inv_label = f"{top_inv['invoice_number']} ({top_inv['client_name']}, {fmt_inr(int(top_inv['amount']), decimals=0)})"
        else:
            top_inv = None
            inv_label = "outstanding receivables"

        b_col, act_col = st.columns([4, 1])
        with b_col:
            st.markdown(
                f"""
                <div class="fs-banner-warning">
                    <div class="fs-banner-title">Projected Cash Shortfall Detected</div>
                    <div class="fs-banner-desc fs-num">
                        Cash dips below ₹0 on <b>{html.escape(shortfall['date'])}</b>
                        (lower-bound shortfall {html.escape(fmt_inr(shortfall['shortfall_amount'], decimals=0))})
                        unless <b>{html.escape(inv_label)}</b> is collected.
                    </div>
                </div>
                """,
                unsafe_allow_html=True,
            )
        with act_col:
            if st.button("Send reminder", type="primary", use_container_width=True, key="biz_send_reminder"):
                if top_inv:
                    execute_insert(
                        "UPDATE ai_alerts SET status = 'active' WHERE related_id = ?",
                        (top_inv["id"],),
                    )
                    st.toast(f"Collection reminder queued for {top_inv['client_name']} ({top_inv['invoice_number']})")
                else:
                    st.toast("Collection reminder queued for pending receivables")

    c1, c2, c3, c4 = st.columns(4)
    with c1:
        stat_card("Cash Reserves", fmt_inr(metrics["current_balance"]), "Operating liquidity", "accent")
    with c2:
        stat_card("Gross Sales", fmt_inr(metrics["total_sales"]), "Completed revenue", "positive")
    with c3:
        stat_card(
            "Pending Receivables",
            fmt_inr(metrics["pending_receivables"]),
            f"Overdue {fmt_inr(metrics['overdue_receivables'], decimals=0)}",
            "negative" if metrics["overdue_receivables"] > 0 else "warning",
        )
    with c4:
        stat_card(
            "Net Operating Profit",
            fmt_inr(metrics["net_profit"]),
            f"Expenses {fmt_inr(metrics['total_expenses'], decimals=0)}",
            "positive" if metrics["net_profit"] >= 0 else "negative",
        )

    tab_fc, tab_inv, tab_stock, tab_sales = st.tabs(
        ["Forecast", "Invoices", "Inventory", "Sales"]
    )

    with tab_fc:
        section_header(
            "Cash-Flow Forecast",
            "Zero-filled history, weekly seasonality, scheduled invoices, and 95% confidence band",
        )
        with st.container(border=True):
            st.plotly_chart(
                plot_forecast_chart(
                    metrics["historical_daily_flows"],
                    metrics["forecast_30d"],
                    metrics["current_balance"],
                    shortfall=shortfall,
                ),
                use_container_width=True,
                config={"displayModeBar": False},
            )

        if metrics["forecast_30d"]:
            end_pt = metrics["forecast_30d"][-1]
            diff = end_pt["projected_balance"] - metrics["current_balance"]
            fc1, fc2, fc3 = st.columns(3)
            with fc1:
                stat_card("30-Day Projected", fmt_inr(end_pt["projected_balance"]), fmt_inr(diff, show_sign=True), "positive" if diff >= 0 else "negative")
            with fc2:
                stat_card("95% Upper Bound", fmt_inr(end_pt["upper_bound"]), f"As of {end_pt['date']}", "neutral")
            with fc3:
                stat_card("95% Lower Bound", fmt_inr(end_pt["lower_bound"]), "Stress scenario", "warning" if end_pt["lower_bound"] < 0 else "neutral")

    with tab_inv:
        inv_l, inv_r = st.columns([3, 2])
        with inv_l:
            section_header("Invoice Aging", "Pending invoices past due_date auto-mark overdue on read")
            invoices = get_invoices("ACC-BIZ-01")
            if not invoices:
                empty_state("No invoices issued", "Create a receivable or payable invoice on the right.")
            else:
                for inv in invoices:
                    aging = _aging_label(inv["due_date"], inv["status"])
                    type_pill = status_pill(inv["type"].upper(), "accent" if inv["type"] == "receivable" else "neutral")
                    st_pill = status_pill(inv["status"])
                    r_info, r_act = st.columns([3, 1])
                    with r_info:
                        st.markdown(
                            f"""
                            <div class="fs-tx-row">
                                <div class="fs-tx-main">
                                    <div class="fs-tx-desc">{html.escape(inv['invoice_number'])} · {html.escape(inv['client_name'])}</div>
                                    <div class="fs-tx-meta">
                                        {type_pill}
                                        {st_pill}
                                        <span>{html.escape(aging)} (Due {html.escape(inv['due_date'])})</span>
                                    </div>
                                </div>
                                <div class="fs-row-amt">{html.escape(fmt_inr(int(inv['amount'])))}</div>
                            </div>
                            """,
                            unsafe_allow_html=True,
                        )
                    with r_act:
                        if inv["status"] in ("pending", "overdue"):
                            btn_lbl = "Receive" if inv["type"] == "receivable" else "Pay"
                            if st.button(btn_lbl, key=f"biz_pay_{inv['id']}", use_container_width=True):
                                try:
                                    mark_invoice_paid(inv["id"])
                                    st.toast(f"Settled {inv['invoice_number']}")
                                    st.rerun()
                                except InsufficientFunds as exc:
                                    st.error(str(exc))
                        if inv["type"] == "receivable" and inv["status"] == "overdue":
                            if st.button("Draft reminder", key=f"biz_draft_{inv['id']}", use_container_width=True):
                                _draft_reminder_dialog(inv["id"])

        with inv_r:
            section_header("Issue Invoice", "Receivable or payable")
            with st.form("biz_create_inv"):
                inv_num = st.text_input("Invoice #", value=f"INV-2026-{datetime.now().strftime('%M%S')}")
                client = st.text_input("Client / Vendor", placeholder="e.g. Acme Systems")
                inv_amt = st.number_input("Amount (INR)", min_value=100.0, max_value=5000000.0, value=50000.0, step=5000.0)
                inv_type = st.selectbox("Type", ["receivable", "payable"])
                due_d = st.date_input("Due Date", value=datetime.now() + timedelta(days=10))
                inv_desc = st.text_input("Description", placeholder="e.g. Milestone 4")
                if st.form_submit_button("Create Invoice", type="primary", use_container_width=True):
                    if client.strip():
                        create_invoice(
                            "ACC-BIZ-01",
                            inv_num.strip(),
                            client.strip(),
                            to_paise(inv_amt),
                            due_d.strftime("%Y-%m-%d"),
                            inv_type=inv_type,
                            description=inv_desc.strip(),
                        )
                        st.toast(f"Created {inv_type} {inv_num}")
                        st.rerun()

    with tab_stock:
        st_l, st_r = st.columns([3, 2])
        with st_l:
            items = get_inventory_items("ACC-BIZ-01")
            total_val = sum(int(i["quantity"]) * int(i["unit_cost"]) for i in items)
            section_header("Inventory Stock", f"Valuation {fmt_inr(total_val, decimals=0)} across {len(items)} SKUs")
            if not items:
                empty_state("No inventory items", "Record an inventory purchase to add SKUs.")
            else:
                for it in items:
                    low = int(it["quantity"]) <= int(it["reorder_level"])
                    chip = status_pill("LOW STOCK", "warning") if low else status_pill("OPTIMAL", "positive")
                    val_paise = int(it["quantity"]) * int(it["unit_cost"])
                    st.markdown(
                        f"""
                        <div class="fs-tx-row">
                            <div class="fs-tx-main">
                                <div class="fs-tx-desc">{html.escape(it['item_name'])}</div>
                                <div class="fs-tx-meta">
                                    {status_pill(it['category'], 'neutral')}
                                    {chip}
                                    <span>Qty {it['quantity']} (Reorder ≤ {it['reorder_level']})</span>
                                    <span>· Unit {html.escape(fmt_inr(int(it['unit_cost']), decimals=0))}</span>
                                </div>
                            </div>
                            <div class="fs-row-amt">{html.escape(fmt_inr(val_paise, decimals=0))}</div>
                        </div>
                        """,
                        unsafe_allow_html=True,
                    )

        with st_r:
            section_header("Restock Inventory", "Debits operating balance atomically")
            with st.form("biz_restock"):
                it_name = st.text_input("SKU / Item Name", placeholder="e.g. RS485 Telemetry Modems")
                it_cat = st.selectbox("Category", ["Hardware", "Sensors", "Electrical", "Accessories"])
                qty = st.number_input("Quantity", min_value=1, max_value=10000, value=20, step=5)
                unit_inr = st.number_input("Unit Cost (INR)", min_value=10.0, max_value=500000.0, value=1850.0, step=100.0)
                supplier = st.text_input("Supplier", placeholder="e.g. Silico Components")
                if st.form_submit_button("Purchase & Restock", type="primary", use_container_width=True):
                    if it_name.strip() and supplier.strip():
                        try:
                            record_inventory_expense(
                                "ACC-BIZ-01",
                                it_name.strip(),
                                it_cat,
                                int(qty),
                                to_paise(unit_inr),
                                supplier.strip(),
                            )
                            st.toast(f"Restocked {qty}x {it_name}")
                            st.rerun()
                        except InsufficientFunds as exc:
                            st.error(str(exc))

    with tab_sales:
        section_header("Record Sale", "Credit client payment to operating ledger")
        with st.form("biz_record_sale"):
            sc1, sc2, sc3 = st.columns(3)
            with sc1:
                s_client = st.text_input("Client Name", placeholder="e.g. Global Logistics")
                s_amt = st.number_input("Amount (INR)", min_value=100.0, max_value=10000000.0, value=75000.0, step=5000.0)
            with sc2:
                s_cat = st.selectbox("Revenue Stream", ["Client Revenue", "SaaS Revenue", "Consulting", "Licensing"])
                s_meth = st.selectbox("Method", ["Bank Transfer", "Wire Transfer", "UPI", "Cheque"])
            with sc3:
                s_desc = st.text_input("Deliverable", placeholder="e.g. Phase 2 Deployment")
            if st.form_submit_button("Record Sale", type="primary", use_container_width=True):
                if s_client.strip():
                    record_sale(
                        "ACC-BIZ-01",
                        s_client.strip(),
                        to_paise(s_amt),
                        s_desc.strip() or f"Sale to {s_client.strip()}",
                        category=s_cat,
                        payment_method=s_meth,
                    )
                    st.toast(f"Recorded sale of {fmt_inr(to_paise(s_amt))}")
                    st.rerun()

        section_header("Business Ledger", "Latest operating transactions")
        b_txs = [t for t in get_business_transactions("ACC-BIZ-01", limit=30) if t["type"] != "opening"]
        if not b_txs:
            empty_state("No business transactions", "Record a sale or inventory purchase above.")
        else:
            for tx in b_txs[:15]:
                amt = int(tx["amount"])
                amt_cls = "fs-amt-pos" if amt >= 0 else "fs-amt-neg"
                st.markdown(
                    f"""
                    <div class="fs-tx-row">
                        <div class="fs-tx-main">
                            <div class="fs-tx-desc">{html.escape(tx['description'])}</div>
                            <div class="fs-tx-meta">
                                <span>{html.escape(tx['date'][:16])}</span>
                                <span>· {html.escape(tx.get('counterparty') or '')}</span>
                                {status_pill(tx['category'], 'neutral')}
                                {status_pill(tx['status'])}
                            </div>
                        </div>
                        <div class="fs-row-amt {amt_cls}">{html.escape(fmt_inr(amt, show_sign=True))}</div>
                    </div>
                    """,
                    unsafe_allow_html=True,
                )
