"""
FinSphere UI - Reliability Center View
Payment timeline (initiated -> failed -> retry -> completed), failure simulator buttons,
exponential-backoff retry log, and live Ledger Verified badge from reconcile().
"""

import html
import pandas as pd
import streamlit as st

from finsphere.exceptions import InsufficientFunds, InvalidStateTransition
from finsphere.modules.auth import get_accessible_account_ids, get_active_actor
from finsphere.modules.feed_ingestion import (
    get_feed_events,
    simulate_and_ingest_upi_scenario,
)
from finsphere.modules.reliability import (
    get_payments,
    get_retry_audit_logs,
    reconcile,
    retry_failed,
    simulate_failure,
    transition_payment,
)
from finsphere.money import fmt_inr, to_paise
from finsphere.ui.components import (
    empty_state,
    page_header,
    section_header,
    stat_card,
    status_pill,
)


def _payment_timeline_html(pay: dict) -> str:
    st_val = pay["status"]
    attempts = int(pay["attempt_count"])
    steps = []

    steps.append(("initiated", "fs-step-done"))
    if st_val == "initiated":
        steps.append(("pending", "fs-step"))
        steps.append(("completed", "fs-step"))
    elif st_val == "pending":
        steps.append(("pending", "fs-step-active"))
        steps.append(("completed", "fs-step"))
    elif st_val == "failed":
        steps.append(("failed", "fs-step-failed"))
        if attempts > 0:
            steps.append((f"retry ({attempts}/{pay['max_attempts']})", "fs-step-failed"))
        steps.append(("completed", "fs-step"))
    elif st_val == "completed":
        if attempts > 0 or pay.get("failure_mode"):
            steps.append(("failed", "fs-step-failed"))
            steps.append((f"retry ({attempts})", "fs-step-done"))
        else:
            steps.append(("pending", "fs-step-done"))
        steps.append(("completed", "fs-step-done"))
    elif st_val == "reversed":
        steps.append(("completed", "fs-step-done"))
        steps.append(("reversed", "fs-step-failed"))

    parts = []
    for idx, (label, cls) in enumerate(steps):
        if idx > 0:
            parts.append('<span class="fs-step-arrow">→</span>')
        parts.append(f'<span class="fs-step {cls}">{html.escape(label)}</span>')
    return f'<div class="fs-timeline">{"".join(parts)}</div>'


@st.fragment
def _render_reliability_body() -> None:
    report = reconcile()
    payments = get_payments(limit=30)
    failed_count = sum(1 for p in payments if p["status"] == "failed")
    completed_count = sum(1 for p in payments if p["status"] == "completed")

    badge_txt = (
        f"Ledger verified: {report['mismatch_count']} mismatches"
        if report["healthy"]
        else f"Mismatch alert: {report['mismatch_count']} account(s), {report['stuck_pending_count']} stuck"
    )
    badge_tone = "positive" if report["healthy"] else "negative"

    checked_fmt = report["checked_at"][:19].replace("T", " ")
    st.markdown(
        f'<div class="fs-card">{status_pill(badge_txt, badge_tone)} <span class="fs-sec-sub fs-nowrap">Checked {report["accounts_checked"]} accounts · {html.escape(checked_fmt)}</span></div>',
        unsafe_allow_html=True,
    )

    c1, c2, c3 = st.columns(3)
    with c1:
        stat_card("Ledger Verification", f"{report['mismatch_count']} mismatches", "Real-time sum check", "positive" if report["mismatch_count"] == 0 else "negative")
    with c2:
        stat_card("Failed / Retryable", str(failed_count), "Awaiting retry worker", "warning" if failed_count > 0 else "positive")
    with c3:
        stat_card("Completed Payments", str(completed_count), f"{len(payments)} tracked state records", "accent")

    section_header("Failure Simulator & Recovery", "Inject controlled failures and verify ledger consistency")
    actor = get_active_actor()
    allowed_ids = list(get_accessible_account_ids(actor)) if actor else ["ACC-BIZ-01"]
    target_acc = allowed_ids[0] if allowed_ids else "ACC-BIZ-01"

    b1, b2, b3, b4 = st.columns(4)
    with b1:
        if st.button("Simulate Timeout", use_container_width=True, key="rel_sim_timeout"):
            res = simulate_failure("timeout", account_id=target_acc, actor=actor)
            st.toast(f"Timeout simulated ({res['payment_id']}); balance unchanged")
            st.rerun()
    with b2:
        if st.button("Simulate Crash Mid-Write", use_container_width=True, key="rel_sim_crash"):
            res = simulate_failure("crash_mid_write", account_id=target_acc, actor=actor)
            st.toast(f"Mid-write crash rolled back ({res['payment_id']})")
            st.rerun()
    with b3:
        if st.button("Simulate Duplicate Webhook", use_container_width=True, key="rel_sim_wh"):
            res = simulate_failure("duplicate_webhook", account_id=target_acc, actor=actor)
            st.toast(f"Duplicate webhook deduplicated ({res['tx_id']})")
            st.rerun()
    with b4:
        if st.button("Retry Failed Payments", type="primary", use_container_width=True, key="rel_retry_all"):
            summary = retry_failed(force_ready=True, actor=actor)
            st.toast(f"Retried {len(summary['retried'])} · Succeeded {len(summary['succeeded'])}")
            st.rerun()

    section_header(
        "Simulate Incoming UPI Payments (SIMULATED)",
        "SIMULATED HMAC-signed webhook events via SimulatedUPIProvider (no live bank/PSP connection)",
    )
    st.info(
        "SIMULATED PROVIDER: These controls use SimulatedUPIProvider to emit locally generated, "
        "HMAC-SHA256 signed events into `feed_events`. There is no live bank or UPI PSP connection — "
        "a real provider webhook requires a separate HTTP service because Streamlit cannot receive webhooks."
    )
    with st.container(border=True):
        s_c1, s_c2 = st.columns([1, 2])
        with s_c1:
            sim_acc = st.selectbox("Target Account", allowed_ids, key="rel_feed_acc")
            sim_amt = st.number_input("Incoming Amount (INR)", min_value=10.0, max_value=500000.0, value=1500.0, step=100.0, key="rel_feed_amt")
        with s_c2:
            st.markdown("**Emit Signed Webhook Scenario (SIMULATED)**")
            f1, f2 = st.columns(2)
            with f1:
                if st.button("SIMULATED: Success Event", use_container_width=True, key="rel_feed_succ"):
                    evts = simulate_and_ingest_upi_scenario("success", sim_acc, to_paise(sim_amt), actor=actor)
                    st.toast(f"SIMULATED success: {len(evts)} signed events processed")
                    st.rerun()
                if st.button("SIMULATED: Duplicate Delivery (2x)", use_container_width=True, key="rel_feed_dup"):
                    evts = simulate_and_ingest_upi_scenario("duplicate_delivery", sim_acc, to_paise(sim_amt), actor=actor)
                    st.toast(f"SIMULATED duplicate: {evts[-1]['status']}")
                    st.rerun()
            with f2:
                if st.button("SIMULATED: Failure -> Retry Queue", use_container_width=True, key="rel_feed_fail"):
                    evts = simulate_and_ingest_upi_scenario("failure", sim_acc, -to_paise(sim_amt), actor=actor)
                    st.toast(f"SIMULATED failure queued for retry ({evts[-1]['linked_payment_id']})")
                    st.rerun()
                if st.button("SIMULATED: Out-of-Order Delivery", use_container_width=True, key="rel_feed_ooo"):
                    evts = simulate_and_ingest_upi_scenario("out_of_order", sim_acc, to_paise(sim_amt), actor=actor)
                    st.toast(f"SIMULATED out-of-order: {evts[-1]['status']}")
                    st.rerun()

        feed_rows = get_feed_events(account_id=sim_acc, limit=12, actor=actor)
        if feed_rows:
            fe_df = pd.DataFrame(
                [
                    {
                        "Provider": r["provider"],
                        "Event ID": r["event_id"],
                        "Event Type": r["event_type"],
                        "Ingestion Status": r["status"],
                        "Payment ID": r.get("linked_payment_id") or "-",
                        "Received At": str(r["created_at"])[:19],
                    }
                    for r in feed_rows
                ]
            )
            st.dataframe(fe_df, use_container_width=True, hide_index=True)

    section_header("Payment State Timeline", "State machine transitions & recovery actions")
    if not payments:
        empty_state("No payment operations yet", "Use the simulator buttons above to test timeout, crash rollback, or duplicate webhook.")
    else:
        for pay in payments[:12]:
            timeline = _payment_timeline_html(pay)
            mode_pill = status_pill(pay["failure_mode"], "warning") if pay.get("failure_mode") else ""
            col_card, col_act = st.columns([5, 1])
            with col_card:
                st.markdown(
                    f"""
                    <div class="fs-card">
                        <div class="fs-appr-head">
                            <div>
                                <div class="fs-appr-merchant">{html.escape(pay['description'])} · {html.escape(pay['id'])}</div>
                                <div class="fs-appr-meta">
                                    {status_pill(pay['status'])}
                                    {mode_pill}
                                    <span>Attempts: {pay['attempt_count']}/{pay['max_attempts']}</span>
                                    <span>{html.escape(pay.get('error_message') or '')}</span>
                                </div>
                            </div>
                            <div class="fs-appr-amt">{html.escape(fmt_inr(int(pay['amount']), show_sign=True))}</div>
                        </div>
                        {timeline}
                    </div>
                    """,
                    unsafe_allow_html=True,
                )
            with col_act:
                if pay["status"] == "failed" and int(pay["attempt_count"]) < int(pay["max_attempts"]):
                    if st.button("Retry", key=f"rel_one_{pay['id']}", use_container_width=True):
                        res = retry_failed(payment_id=pay["id"], force_ready=True)
                        st.toast(f"Retry result: {len(res['succeeded'])} succeeded")
                        st.rerun()
                elif pay["status"] == "completed":
                    if st.button("Reverse", key=f"rel_rev_{pay['id']}", use_container_width=True):
                        try:
                            transition_payment(pay["id"], "reversed", error_message="Manual reversal from Reliability Center")
                            st.toast(f"Reversed {pay['id']}")
                            st.rerun()
                        except (InsufficientFunds, InvalidStateTransition) as exc:
                            st.error(str(exc))

    section_header("Retry & Reliability Audit Log", "Immutable append-only audit trail")
    logs = get_retry_audit_logs(limit=20)
    if not logs:
        empty_state("No reliability events recorded", "Run a failure simulation or retry to inspect audit events.")
    else:
        for log in logs:
            st.markdown(
                f"""
                <div class="fs-tx-row">
                    <div class="fs-tx-main">
                        <div class="fs-tx-desc">{html.escape(log['action'])} · {html.escape(log['entity_id'])}</div>
                        <div class="fs-tx-meta">
                            <span>{html.escape(log['ts'][:19])}</span>
                            {status_pill(log['actor'], 'neutral')}
                            <span>{html.escape(log['details_json'][:120])}</span>
                        </div>
                    </div>
                </div>
                """,
                unsafe_allow_html=True,
            )


def render_reliability_view() -> None:
    page_header(
        "Reliability Center",
        "State machine timeline, fault injection, exponential-backoff retries, and live ledger verification.",
    )
    _render_reliability_body()
