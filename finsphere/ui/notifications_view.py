"""
FinSphere UI - In-App Notification Feed View
Displays shortfall warnings, budget-pace run-out alerts, and parent teen-limit
proximity alerts with unread counts and Mark Read controls (no inline styles).
"""

import html
import streamlit as st

from finsphere.modules.auth import get_active_actor
from finsphere.modules.notifications import (
    get_notifications,
    get_unread_notification_count,
    mark_all_notifications_read,
    mark_notification_read,
    run_daily_checks,
)
from finsphere.ui.components import (
    empty_state,
    page_header,
    section_header,
    stat_card,
    status_pill,
)


def render_notifications_view() -> None:
    actor = get_active_actor()
    page_header(
        "Notifications",
        "Daily shortfall warnings, budget-pace depletion estimates, and family limit alerts.",
    )

    unread_count = get_unread_notification_count(actor=actor)
    all_items = get_notifications(actor=actor, unread_only=False, limit=100)

    c1, c2, c3 = st.columns(3)
    with c1:
        stat_card(
            "Unread Alerts",
            str(unread_count),
            "Require review" if unread_count > 0 else "All caught up",
            "warning" if unread_count > 0 else "positive",
        )
    with c2:
        stat_card("Total Notifications", str(len(all_items)), "Scoped to your accounts", "accent")
    with c3:
        st.markdown('<div class="fs-label">Actions</div>', unsafe_allow_html=True)
        b_col1, b_col2 = st.columns(2)
        with b_col1:
            if st.button(
                "Mark All Read",
                type="primary",
                disabled=(unread_count == 0),
                use_container_width=True,
                key="ntf_mark_all",
            ):
                cnt = mark_all_notifications_read(actor=actor)
                st.toast(f"Marked {cnt} notification(s) as read")
                st.rerun()
        with b_col2:
            if st.button("Refresh Checks", use_container_width=True, key="ntf_run_checks"):
                run_daily_checks(bypass_daily_cache=True)
                st.toast("Daily checks refreshed")
                st.rerun()

    filter_mode = st.radio(
        "Filter notifications",
        ["All", "Unread Only"],
        horizontal=True,
        label_visibility="collapsed",
        key="ntf_filter_mode",
    )

    visible = [n for n in all_items if (filter_mode == "All" or not n["is_read"])]
    section_header("Notification Feed", f"Showing {len(visible)} notification(s)")

    if not visible:
        empty_state("No notifications", "Daily shortfall, budget-pace, and teen limit alerts appear here.")
        return

    for ntf in visible:
        state_pill = status_pill("Read", "positive") if ntf["is_read"] else status_pill("Unread", "warning")
        cat_pill = status_pill(ntf["category"].replace("_", " ").title(), "accent")
        sev_pill = status_pill(ntf["severity"])

        left, right = st.columns([5, 1])
        with left:
            st.markdown(
                f"""
                <div class="fs-tx-row">
                    <div class="fs-tx-main">
                        <div class="fs-tx-desc">{html.escape(ntf['title'])}</div>
                        <div class="fs-tx-meta">
                            {state_pill}
                            {cat_pill}
                            {sev_pill}
                            <span>{html.escape(str(ntf['created_at'])[:16])}</span>
                        </div>
                        <div class="fs-alert-msg">{html.escape(ntf['message'])}</div>
                    </div>
                </div>
                """,
                unsafe_allow_html=True,
            )
        with right:
            if not ntf["is_read"]:
                if st.button("Mark Read", key=f"ntf_read_{ntf['id']}", use_container_width=True):
                    mark_notification_read(ntf["id"], actor=actor)
                    st.toast("Marked as read")
                    st.rerun()
