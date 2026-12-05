"""
FinSphere AI - UPI Payments & Transaction Tracking View
Implements all six dashboard sections cleanly within the existing FinSphere
design system (all styling via theme.py CSS classes, zero inline styles):
1. Make a UPI Payment
2. Generate UPI QR
3. Import Bank Statement (manual CSV upload)
4. Transaction History
5. Payment Status
6. AI Transaction Insights
"""

from datetime import datetime
import html
import uuid
import pandas as pd
import streamlit as st

from finsphere.database.db import execute_query
from finsphere.modules.auth import get_accessible_account_ids, get_active_actor
from finsphere.modules.pipeline import confirm_duplicate, dismiss_duplicate
from finsphere.modules.transaction_tracker import (
    CSVValidationError,
    DuplicateCSVImportError,
    get_ai_transaction_insights,
    get_csv_import_batches,
    get_monthly_summaries,
    import_csv_transactions,
    preview_csv_statement,
    query_transactions,
)
from finsphere.modules.upi import (
    PREFERRED_UPI_APPS,
    build_preferred_app_uri,
    build_upi_uri,
    generate_reference_id,
    generate_upi_qr_png,
    get_integration_requirements,
    get_upi_payments,
    initiate_upi_payment,
    validate_vpa,
)
from finsphere.money import fmt_inr, from_paise, to_paise
from finsphere.ui.charts import (
    plot_category_donut,
    plot_forecast_chart,
    plot_monthly_spending_bar,
)
from finsphere.ui.components import (
    alert_row,
    empty_state,
    page_header,
    progress_bar,
    section_header,
    stat_card,
    status_pill,
)

SAMPLE_CSV_TEMPLATE = """date,description,amount,category,counterparty,payment_method
2026-12-01,TechCorp Monthly Salary Credit,85000.00,Salary,TechCorp India Pvt Ltd,NEFT
2026-12-02,Swiggy Dinner Order,485.00,,,UPI
2026-12-02,BigBasket Fresh Groceries,-2150.00,,BigBasket,UPI
2026-12-03,Swiggy Order Duplicate Test,-485.00,,Swiggy,UPI
2026-12-04,Electricity Board Monthly Bill,-3400.00,,BESCOM,UPI
2026-12-05,Starbucks Cold Brew Coffee,-390.00,,Starbucks India,UPI
"""

_SAMPLE_SIGN_NOTE = (
    "date,description,amount,counterparty,payment_method\n"
    "2026-12-01,TechCorp Monthly Salary Credit,85000.00,TechCorp India Pvt Ltd,NEFT\n"
    "2026-12-02,Swiggy Dinner Order,-485.00,Swiggy,UPI\n"
    "2026-12-02,BigBasket Fresh Groceries,-2150.00,BigBasket,UPI\n"
    "2026-12-03,BESCOM Electricity Bill,-3400.00,BESCOM,UPI\n"
    "2026-12-04,Starbucks Cold Brew Coffee,-390.00,Starbucks India,UPI\n"
)


def _esc(val: object) -> str:
    return html.escape(str(val or ""))


def _load_accounts() -> list[dict]:
    actor = get_active_actor()
    if actor is None:
        return []
    allowed = list(get_accessible_account_ids(actor))
    if not allowed:
        return []
    placeholders = ", ".join(["?"] * len(allowed))
    return execute_query(
        f"SELECT id, name, account_type, balance FROM accounts WHERE id IN ({placeholders}) ORDER BY id",
        tuple(allowed),
    )


def _render_payment_intent_card(payment: dict) -> None:
    """Display generated UPI intent URI, QR PNG, app deep link, and honest PENDING notice."""
    with st.container(border=True):
        top_l, top_r = st.columns([3, 1])
        with top_l:
            st.markdown(
                f'<div class="fs-alert-title">{_esc(payment["recipient_name"])} '
                f'({ _esc(payment["recipient_upi_id"]) })</div>'
                f'<div class="fs-sec-sub">Ref: <code>{_esc(payment["reference_id"])}</code>'
                f' · Preferred App: {_esc(payment["preferred_app"])}</div>',
                unsafe_allow_html=True,
            )
        with top_r:
            st.markdown(status_pill(payment["status"]), unsafe_allow_html=True)

        qr_col, info_col = st.columns([1, 2])
        with qr_col:
            qr_bytes = payment.get("qr_png_bytes") or generate_upi_qr_png(payment["upi_uri"])
            st.image(qr_bytes, caption=f"Scan in any UPI App · {fmt_inr(payment['amount'])}", width=220)
            st.download_button(
                "Download QR PNG",
                data=qr_bytes,
                file_name=f"{payment['reference_id']}_upi_qr.png",
                mime="image/png",
                use_container_width=True,
                key=f"dl_qr_{payment['id']}",
            )
        with info_col:
            st.markdown("**Standard UPI Intent URI**")
            st.code(payment["upi_uri"], language="text")

            btn_a, btn_b = st.columns(2)
            with btn_a:
                st.link_button(
                    f"Open {payment['preferred_app']}",
                    payment.get("app_uri") or build_preferred_app_uri(payment["upi_uri"], payment["preferred_app"]),
                    type="primary",
                    use_container_width=True,
                )
            with btn_b:
                st.link_button(
                    "Open Default UPI Intent",
                    payment["upi_uri"],
                    use_container_width=True,
                )

            st.info(
                "Status is saved as PENDING. Opening a UPI app or scanning the QR does not "
                "guarantee payment completion — actual confirmation requires a verified PSP "
                "webhook or settlement status API. Account balance is not modified here."
            )


def _render_make_upi_payment_tab(account_id: str) -> None:
    section_header(
        "Make a UPI Payment",
        "Generate an NPCI UPI intent link & QR code. FinSphere never stores UPI PINs, OTPs, or bank passwords.",
    )

    with st.form("make_upi_payment_form", clear_on_submit=False):
        c1, c2 = st.columns(2)
        with c1:
            recipient_upi = st.text_input("Recipient UPI ID (VPA)", placeholder="merchant@upi")
            recipient_name = st.text_input("Recipient Name", placeholder="Merchant Store")
        with c2:
            amount_inr = st.number_input(
                "Amount (INR)", min_value=1.0, max_value=1000000.0, value=250.0, step=10.0
            )
            preferred_app = st.selectbox("Preferred UPI Application", list(PREFERRED_UPI_APPS.keys()))

        description = st.text_input("Payment Note / Description", placeholder="Dinner split or merchant order")
        submitted = st.form_submit_button("Generate UPI Payment Link & QR", type="primary", use_container_width=True)

    if submitted:
        try:
            actor = get_active_actor()
            idem_key = f"upi-ui-{uuid.uuid4().hex[:10]}"
            created = initiate_upi_payment(
                account_id=account_id,
                recipient_upi_id=recipient_upi,
                recipient_name=recipient_name,
                amount_paise=to_paise(amount_inr),
                description=description,
                preferred_app=preferred_app,
                idempotency_key=idem_key,
                actor=actor,
            )
            st.session_state["last_upi_payment"] = created
            st.toast(f"UPI payment intent created: {created['reference_id']} (PENDING)")
            st.rerun()
        except Exception as exc:
            st.error(str(exc))

    latest = st.session_state.get("last_upi_payment")
    if latest and latest.get("account_id") == account_id:
        _render_payment_intent_card(latest)


def _render_generate_qr_tab(account_id: str) -> None:
    section_header(
        "Generate UPI QR",
        "Create a scannable UPI QR code dynamically for a payee, or preview QR codes for existing PENDING intents.",
    )

    col_form, col_preview = st.columns([1.2, 1])
    with col_form:
        with st.form("standalone_qr_form"):
            vpa = st.text_input("Payee UPI ID (VPA)", value="finsphere@okicici")
            payee_name = st.text_input("Payee Display Name", value="FinSphere Demo Merchant")
            qr_amount_inr = st.number_input("QR Amount (INR)", min_value=1.0, max_value=500000.0, value=500.0, step=50.0)
            note = st.text_input("Transaction Note", value="Invoice / Payment Request")
            preferred = st.selectbox("Launch Scheme", list(PREFERRED_UPI_APPS.keys()), key="qr_tab_app")
            gen_btn = st.form_submit_button("Generate Dynamic QR Code", use_container_width=True)

        if gen_btn:
            try:
                clean_vpa = validate_vpa(vpa)
                ref = generate_reference_id()
                uri = build_upi_uri(
                    recipient_upi_id=clean_vpa,
                    recipient_name=payee_name,
                    amount_paise=to_paise(qr_amount_inr),
                    description=note,
                    reference_id=ref,
                )
                st.session_state["standalone_qr"] = {
                    "reference_id": ref,
                    "upi_uri": uri,
                    "app_uri": build_preferred_app_uri(uri, preferred),
                    "preferred_app": preferred,
                    "amount_paise": to_paise(qr_amount_inr),
                    "png_bytes": generate_upi_qr_png(uri),
                }
            except Exception as exc:
                st.error(str(exc))

    with col_preview:
        qr_data = st.session_state.get("standalone_qr")
        if qr_data:
            with st.container(border=True):
                st.image(qr_data["png_bytes"], caption=f"UPI QR · {fmt_inr(qr_data['amount_paise'])}", width=240)
                st.code(qr_data["upi_uri"], language="text")
                st.link_button(
                    f"Launch {qr_data['preferred_app']}",
                    qr_data["app_uri"],
                    type="primary",
                    use_container_width=True,
                )
                st.download_button(
                    "Download QR Image (PNG)",
                    data=qr_data["png_bytes"],
                    file_name=f"{qr_data['reference_id']}.png",
                    mime="image/png",
                    use_container_width=True,
                )
        else:
            empty_state(
                "No QR generated yet",
                "Fill in recipient VPA and amount to render a standard NPCI UPI QR code.",
            )

    existing_payments = get_upi_payments(account_id=account_id, limit=10)
    if existing_payments:
        st.markdown("#### Quick QR Re-open from Recorded Intents")
        labels = {
            f"{p['reference_id']} · {p['recipient_name']} ({fmt_inr(p['amount'])}) [{p['status']}]": p
            for p in existing_payments
        }
        chosen = st.selectbox("Select recorded UPI payment", list(labels.keys()))
        sel = labels[chosen]
        png = generate_upi_qr_png(sel["upi_uri"])
        c1, c2 = st.columns([1, 2])
        with c1:
            st.image(png, width=180)
        with c2:
            st.code(sel["upi_uri"], language="text")
            st.caption("Recorded intents stay PENDING unless verified via an authorized PSP provider.")


def _render_import_csv_tab(account_id: str) -> None:
    section_header(
        "Import Bank Statement (CSV)",
        "Manual bank CSV statement upload mapped into FinSphere's ledger with AI categorization and duplicate checks.",
    )
    st.info(
        "Hackathon MVP Notice: Bank & UPI statement imports use manual CSV uploads only. "
        "FinSphere does not claim live Google Pay or direct bank transaction-history access."
    )

    dl_col, _ = st.columns([1, 2])
    with dl_col:
        st.download_button(
            "Download Sample Bank Statement CSV",
            data=_SAMPLE_SIGN_NOTE.encode("utf-8"),
            file_name="sample_bank_statement.csv",
            mime="text/csv",
            use_container_width=True,
        )

    uploaded = st.file_uploader(
        "Upload Bank / UPI Statement CSV",
        type=["csv"],
        help="Supported formats: standard bank CSVs with Date, Description, and signed Amount or Debit/Credit columns.",
    )

    if uploaded is not None:
        raw_bytes = uploaded.getvalue()
        try:
            initial_preview = preview_csv_statement(raw_bytes, account_id)
            headers = initial_preview["headers"]
            auto_map = initial_preview["column_map"]
            options = ["(None)"] + headers

            with st.expander("Column Mapping (auto-detected — adjust if needed)", expanded=False):
                m1, m2, m3, m4 = st.columns(4)
                with m1:
                    date_col = st.selectbox(
                        "Date column",
                        headers,
                        index=headers.index(auto_map["date"]) if auto_map.get("date") in headers else 0,
                    )
                    desc_col = st.selectbox(
                        "Description column",
                        headers,
                        index=headers.index(auto_map["description"]) if auto_map.get("description") in headers else 0,
                    )
                with m2:
                    amt_choice = st.selectbox(
                        "Signed Amount column",
                        options,
                        index=options.index(auto_map["amount"]) if auto_map.get("amount") in options else 0,
                    )
                    type_choice = st.selectbox(
                        "Dr/Cr Type column",
                        options,
                        index=options.index(auto_map["type"]) if auto_map.get("type") in options else 0,
                    )
                with m3:
                    debit_choice = st.selectbox(
                        "Debit / Withdrawal column",
                        options,
                        index=options.index(auto_map["debit"]) if auto_map.get("debit") in options else 0,
                    )
                    credit_choice = st.selectbox(
                        "Credit / Deposit column",
                        options,
                        index=options.index(auto_map["credit"]) if auto_map.get("credit") in options else 0,
                    )
                with m4:
                    cparty_choice = st.selectbox(
                        "Counterparty column",
                        options,
                        index=options.index(auto_map["counterparty"]) if auto_map.get("counterparty") in options else 0,
                    )
                    method_choice = st.selectbox(
                        "Payment Method column",
                        options,
                        index=options.index(auto_map["payment_method"]) if auto_map.get("payment_method") in options else 0,
                    )

            custom_map = {
                "date": date_col,
                "description": desc_col,
                "amount": None if amt_choice == "(None)" else amt_choice,
                "type": None if type_choice == "(None)" else type_choice,
                "debit": None if debit_choice == "(None)" else debit_choice,
                "credit": None if credit_choice == "(None)" else credit_choice,
                "counterparty": None if cparty_choice == "(None)" else cparty_choice,
                "payment_method": None if method_choice == "(None)" else method_choice,
                "category": auto_map.get("category"),
            }
            preview = preview_csv_statement(raw_bytes, account_id, column_map=custom_map)
            counts = preview["counts"]

            k1, k2, k3, k4 = st.columns(4)
            with k1:
                stat_card("Total CSV Rows", str(counts["total"]), uploaded.name, "neutral")
            with k2:
                stat_card("Ready to Import", str(counts["new"]), "New rows", "positive")
            with k3:
                stat_card("Duplicate Rows", str(counts["duplicate"]), "Already in ledger", "warning")
            with k4:
                stat_card("Invalid Rows", str(counts["invalid"]), "Skipped on import", "negative" if counts["invalid"] else "neutral")

            preview_df = pd.DataFrame(
                [
                    {
                        "Row": r["row_number"],
                        "State": r["row_state"],
                        "Date": r["date"][:10] if r["date"] else "",
                        "Description": r["description"],
                        "Type": r["tx_type"],
                        "Amount": fmt_inr(r["amount"], show_sign=True) if r["row_state"] != "invalid" else "-",
                        "AI Category": r["category"],
                        "Confidence": f"{int(r['confidence'] * 100)}%" if r["confidence"] else "-",
                        "Note": r["error"] or "Ready",
                    }
                    for r in preview["rows"][:100]
                ]
            )
            st.dataframe(preview_df, use_container_width=True, hide_index=True)

            if preview["batch_already_imported"]:
                prev = preview["existing_batch"]
                st.warning(
                    f"Duplicate CSV blocked: '{prev['filename']}' (identical file hash) was already imported on {prev['created_at']}."
                )
            elif counts["new"] == 0:
                st.info("No new rows to import after duplicate/validation filtering.")
            else:
                confirm_csv = st.checkbox(
                    f"I confirm importing {counts['new']} new row(s) into account {account_id}.",
                    key=f"confirm_csv_{preview['file_hash'][:12]}",
                )
                if st.button(
                    "Confirm & Import Valid Rows into FinSphere Ledger",
                    type="primary",
                    disabled=not confirm_csv,
                    use_container_width=True,
                ):
                    actor = get_active_actor()
                    res = import_csv_transactions(
                        account_id=account_id,
                        csv_bytes=raw_bytes,
                        filename=uploaded.name,
                        column_map=custom_map,
                        idempotency_key=f"csv-{account_id}-{preview['file_hash'][:16]}",
                        actor=actor,
                    )
                    st.toast(
                        f"Imported {res['rows_imported']} transactions · {res['alerts_created']} AI alert(s)"
                    )
                    if res["skipped_overdraft"]:
                        st.warning(
                            f"{len(res['skipped_overdraft'])} debit row(s) skipped to preserve non-negative account balance."
                        )
                    st.rerun()
        except (CSVValidationError, DuplicateCSVImportError, ValueError) as exc:
            st.error(str(exc))

    batches = get_csv_import_batches(account_id=account_id, limit=15)
    if batches:
        st.markdown("#### Previous CSV Import Batches")
        batch_df = pd.DataFrame(
            [
                {
                    "Batch ID": b["id"],
                    "Filename": b["filename"],
                    "Imported": b["imported_count"],
                    "Duplicates Skipped": b["duplicate_count"],
                    "Invalid": b["invalid_count"],
                    "SHA-256 Prefix": b["file_hash"][:12],
                    "Imported At": b["created_at"],
                }
                for b in batches
            ]
        )
        st.dataframe(batch_df, use_container_width=True, hide_index=True)


def _render_transaction_history_tab(account_id: str) -> None:
    section_header(
        "Unified Transaction History",
        "Search, filter, and review all account transactions including manual, seed, and imported bank CSV entries.",
    )

    all_for_filters = query_transactions(account_id=account_id, limit=500)
    categories = ["All"] + sorted({t["category"] for t in all_for_filters if t.get("category")})
    months = ["All"] + sorted({t["date"][:7] for t in all_for_filters if t.get("date")}, reverse=True)
    sources = ["All"] + sorted({(t.get("source") or "manual") for t in all_for_filters})

    f1, f2, f3, f4, f5 = st.columns([2, 1, 1, 1, 1])
    with f1:
        search = st.text_input("Search description, merchant, or ID", placeholder="Swiggy, Salary, TX-...")
    with f2:
        cat_filter = st.selectbox("Category", categories)
    with f3:
        type_filter = st.selectbox("Type", ["All", "expense", "income", "transfer", "reversal", "opening"])
    with f4:
        source_filter = st.selectbox("Source", sources)
    with f5:
        month_filter = st.selectbox("Month", months)

    filtered = query_transactions(
        account_id=account_id,
        search=search,
        category=cat_filter,
        tx_type=type_filter,
        source=source_filter,
        month_year=month_filter,
        limit=500,
    )

    if filtered:
        df = pd.DataFrame(
            [
                {
                    "Date": t["date"][:16],
                    "Description": t["description"],
                    "Counterparty": t.get("counterparty") or "-",
                    "Category": t["category"],
                    "Type": t["type"],
                    "Source": t.get("source") or "manual",
                    "Status": t["status"],
                    "Amount (INR)": from_paise(int(t["amount"])),
                    "Formatted": fmt_inr(int(t["amount"]), show_sign=True),
                    "ID": t["id"],
                }
                for t in filtered
            ]
        )
        st.dataframe(
            df.drop(columns=["Amount (INR)"]),
            use_container_width=True,
            hide_index=True,
        )
    else:
        empty_state("No matching transactions", "Try broadening your search or filters.")

    monthly = get_monthly_summaries(account_id=account_id)
    if monthly:
        st.markdown("#### Monthly Cash Flow & Spending Chart")
        ch_col, tbl_col = st.columns([1.4, 1])
        with ch_col:
            st.plotly_chart(plot_monthly_spending_bar(monthly), use_container_width=True)
        with tbl_col:
            m_df = pd.DataFrame(
                [
                    {
                        "Month": m["month_year"],
                        "Income": fmt_inr(m["income"]),
                        "Expenses": fmt_inr(m["expense"]),
                        "Net": fmt_inr(m["net"], show_sign=True),
                        "Txns": m["tx_count"],
                    }
                    for m in reversed(monthly)
                ]
            )
            st.dataframe(m_df, use_container_width=True, hide_index=True)


def _render_payment_status_tab(account_id: str) -> None:
    section_header(
        "UPI Payment Status Tracker",
        "Initiated UPI intents remain PENDING until verified through a licensed PSP / payment gateway.",
    )

    status_filter = st.selectbox(
        "Filter Status",
        ["All", "PENDING", "CONFIRMED", "FAILED", "EXPIRED"],
        key="upi_status_filter",
    )
    payments = get_upi_payments(account_id=account_id, status=status_filter, limit=100)

    if payments:
        p_df = pd.DataFrame(
            [
                {
                    "Reference ID": p["reference_id"],
                    "Recipient": p["recipient_name"],
                    "UPI ID": p["recipient_upi_id"],
                    "Amount": fmt_inr(int(p["amount"])),
                    "Preferred App": p["preferred_app"],
                    "Status": p["status"],
                    "Verification": p["psp_provider"],
                    "Created At": p["created_at"],
                }
                for p in payments
            ]
        )
        st.dataframe(p_df, use_container_width=True, hide_index=True)

        for p in payments[:5]:
            with st.expander(f"{p['reference_id']} · {p['recipient_name']} · {fmt_inr(int(p['amount']))} [{p['status']}]"):
                c1, c2 = st.columns([2, 1])
                with c1:
                    st.code(p["upi_uri"], language="text")
                    st.markdown(
                        f"**Status:** {status_pill(p['status'])} · "
                        f"**Provider:** {_esc(p['psp_provider'])}",
                        unsafe_allow_html=True,
                    )
                with c2:
                    st.link_button(
                        "Re-open UPI App",
                        build_preferred_app_uri(p["upi_uri"], p["preferred_app"]),
                        use_container_width=True,
                    )
    else:
        empty_state(
            "No UPI payment intents recorded yet",
            "Use 'Make a UPI Payment' to initiate a UPI payment intent.",
        )

    reqs = get_integration_requirements()
    with st.expander("PSP & RBI Account Aggregator Production Readiness", expanded=False):
        st.markdown("**Live UPI Confirmation Requirements (PSP Integration):**")
        for item in reqs["upi_psp_confirmation"]:
            st.markdown(f"- {item}")
        st.markdown("**Live Bank Transaction History Requirements (Account Aggregator):**")
        for item in reqs["account_aggregator_sync"]:
            st.markdown(f"- {item}")


def _render_ai_insights_tab(account_id: str) -> None:
    section_header(
        "AI Transaction Insights",
        "Powered by FinSphere's existing statistical & NLP engine across manual and CSV-imported transactions.",
    )

    insights = get_ai_transaction_insights(account_id)
    duplicates = insights["duplicates"]
    anomalies = insights["anomalies"]
    active_alerts = insights["active_alerts"]

    k1, k2, k3, k4 = st.columns(4)
    with k1:
        stat_card(
            "Predicted Next-Month Spend",
            fmt_inr(insights["predicted_next_month_expense"], decimals=0),
            "Rolling monthly average",
            "accent",
        )
    with k2:
        stat_card(
            "30-Day Forecast Net",
            fmt_inr(insights["predicted_30d_net_flow"], show_sign=True, decimals=0),
            "Linear trend + seasonality",
            "positive" if insights["predicted_30d_net_flow"] >= 0 else "warning",
        )
    with k3:
        stat_card(
            "Duplicate / Anomaly Signals",
            f"{len(duplicates)} / {len(anomalies)}",
            "Detected across ledger",
            "warning" if (duplicates or anomalies) else "positive",
        )
    with k4:
        stat_card(
            "Active AI Alerts",
            str(len(active_alerts)),
            "Persisted in ai_alerts",
            "negative" if active_alerts else "positive",
        )

    ch_l, ch_r = st.columns(2)
    with ch_l:
        st.markdown("#### Category Spending Breakdown")
        cat_totals = {k: int(v["total"]) for k, v in insights["patterns"]["category_breakdown"].items()}
        st.plotly_chart(plot_category_donut(cat_totals), use_container_width=True)
    with ch_r:
        st.markdown("#### 30-Day Balance Forecast")
        txs = query_transactions(account_id=account_id, limit=500)
        daily_map: dict[str, int] = {}
        for t in txs:
            if t.get("status") == "completed" and t.get("type") not in ("opening", "reversal"):
                d_key = t["date"][:10]
                daily_map[d_key] = daily_map.get(d_key, 0) + int(t["amount"])
        hist_daily = sorted(daily_map.items())
        st.plotly_chart(
            plot_forecast_chart(
                historical_daily=hist_daily,
                forecast_30d=insights["forecast_30d"],
                current_balance=int(insights["account"]["balance"]),
            ),
            use_container_width=True,
        )

    left, right = st.columns(2)
    with left:
        st.markdown("#### Duplicate & Unusual Spend Alerts")
        flagged_txs = query_transactions(account_id=account_id, status="flagged", limit=20)
        if flagged_txs:
            for ftx in flagged_txs:
                with st.container(border=True):
                    st.markdown(
                        f"**{_esc(ftx['description'])}** · {fmt_inr(int(ftx['amount']))} · `{ftx['date'][:10]}`"
                    )
                    b1, b2 = st.columns(2)
                    with b1:
                        if st.button("Not Duplicate (Apply)", key=f"upi_dismiss_{ftx['id']}", use_container_width=True):
                            dismiss_duplicate(ftx["id"], idempotency_key=f"dismiss-ui-{ftx['id']}")
                            st.toast(f"Applied {ftx['id']}")
                            st.rerun()
                    with b2:
                        if st.button("Confirm Duplicate (Reject)", key=f"upi_confirm_{ftx['id']}", use_container_width=True):
                            confirm_duplicate(ftx["id"], idempotency_key=f"confirm-ui-{ftx['id']}")
                            st.toast(f"Rejected duplicate {ftx['id']}")
                            st.rerun()
        elif anomalies:
            for a in anomalies[:5]:
                tx_a = a["transaction"]
                alert_row(
                    f"Anomaly: {tx_a['description']} ({fmt_inr(a['amount'])})",
                    "; ".join(a["reasons"]),
                    a["severity"],
                )
        elif active_alerts:
            for alt in active_alerts[:5]:
                alert_row(alt["title"], alt["message"], alt["severity"])
        else:
            empty_state("No suspicious or duplicate alerts", "Imported and manual transactions look consistent.")

        subs = insights["patterns"].get("subscriptions") or []
        if subs:
            st.markdown("#### Recurring Payment Patterns")
            sub_df = pd.DataFrame(
                [
                    {
                        "Merchant": s["merchant"],
                        "Occurrences": s["occurrences_count"],
                        "Typical Charge": fmt_inr(int(s["estimated_monthly_cost"])),
                    }
                    for s in subs
                ]
            )
            st.dataframe(sub_df, use_container_width=True, hide_index=True)

    with right:
        st.markdown("#### Budget Impact (Live Ledger)")
        if insights["budget_impacts"]:
            with st.container(border=True):
                for b in insights["budget_impacts"]:
                    progress_bar(
                        label=f"{b['category']} ({b['month_year']})",
                        spent_paise=b["spent"],
                        allocated_paise=b["allocated"],
                    )
        else:
            empty_state("No budgets found for this account", "Budgets can be created on the Personal Finance page.")

        st.markdown("#### Personalized Saving Suggestions")
        if insights["recommendations"]:
            for rec in insights["recommendations"]:
                sev = "high" if rec["priority"] in ("Critical", "High") else "low"
                alert_row(f"{rec['title']} [{rec['priority']}]", f"{rec['message']} ({rec['impact']})", sev)
        else:
            empty_state("Add income & expense history", "Recommendations appear once income transactions are present.")


def render_upi_transactions_view() -> None:
    page_header(
        "UPI & Transactions",
        "NPCI UPI payment intent & QR initiation, manual bank CSV import, unified ledger search, and AI transaction insights.",
    )

    accounts = _load_accounts()
    if not accounts:
        empty_state("No accounts found", "Reset demo data from the sidebar.")
        return

    acc_labels = {
        f"{a['name']} ({a['id']}) · {fmt_inr(int(a['balance']))}": a["id"]
        for a in accounts
    }
    selected_label = st.selectbox("Active Account", list(acc_labels.keys()), key="upi_tx_account_select")
    account_id = acc_labels[selected_label]

    completed = query_transactions(account_id=account_id, status="completed", limit=500)
    non_open = [t for t in completed if t.get("type") not in ("opening", "reversal")]
    total_income = sum(int(t["amount"]) for t in non_open if int(t["amount"]) > 0)
    total_expense = sum(abs(int(t["amount"])) for t in non_open if int(t["amount"]) < 0)
    net_flow = total_income - total_expense
    pending_upi = get_upi_payments(account_id=account_id, status="PENDING", limit=200)

    c1, c2, c3, c4 = st.columns(4)
    with c1:
        stat_card("Total Income", fmt_inr(total_income), "Completed credits", "positive")
    with c2:
        stat_card("Total Expenses", fmt_inr(total_expense), "Completed debits", "negative")
    with c3:
        stat_card(
            "Net Cash Flow",
            fmt_inr(net_flow, show_sign=True),
            "Ledger net",
            "positive" if net_flow >= 0 else "warning",
        )
    with c4:
        stat_card(
            "Pending UPI Intents",
            str(len(pending_upi)),
            "Awaiting verified PSP",
            "accent" if pending_upi else "neutral",
        )

    tab1, tab2, tab3, tab4, tab5, tab6 = st.tabs(
        [
            "Make a UPI Payment",
            "Generate UPI QR",
            "Import Bank Statement",
            "Transaction History",
            "Payment Status",
            "AI Transaction Insights",
        ]
    )

    with tab1:
        _render_make_upi_payment_tab(account_id)
    with tab2:
        _render_generate_qr_tab(account_id)
    with tab3:
        _render_import_csv_tab(account_id)
    with tab4:
        _render_transaction_history_tab(account_id)
    with tab5:
        _render_payment_status_tab(account_id)
    with tab6:
        _render_ai_insights_tab(account_id)
