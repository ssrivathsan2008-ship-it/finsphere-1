"""
FinSphere - Unified Personal, Family & Small-Business Finance Platform
Streamlit Application Entry Point (Role-Scoped Login, Session, Navigation)
"""

import html
import os
import sys
import streamlit as st

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from finsphere.database.db import execute_query, get_backend_info, init_db, reset_demo_data
from finsphere.database.supabase_sync import is_supabase_rest_configured, sync_to_supabase
from finsphere.exceptions import DatabaseConnectionError, PermissionDenied
from finsphere.modules.auth import (
    DEMO_USERS_SEED,
    SYSTEM_ACTOR,
    Actor,
    get_accessible_account_ids,
    login_user,
    logout_user,
    set_active_actor,
    set_active_auth,
)
from finsphere.modules.family import expire_stale_approvals
from finsphere.modules.notifications import get_unread_notification_count, run_daily_checks
from finsphere.modules.reliability import reconcile, recover_incomplete_operations
from finsphere.ui.business_view import render_business_view
from finsphere.ui.family_view import render_family_view
from finsphere.ui.notifications_view import render_notifications_view
from finsphere.ui.overview_view import render_overview
from finsphere.ui.personal_view import render_personal_view
from finsphere.ui.reliability_view import render_reliability_view
from finsphere.ui.theme import inject_theme
from finsphere.ui.upi_transactions_view import render_upi_transactions_view

ROLE_NAV_ITEMS = {
    "individual": [
        ("dashboard", "◉  Dashboard"),
        ("personal", "◫  Personal"),
        ("upi_transactions", "⇄  UPI & Transactions"),
        ("notifications", "◈  Notifications"),
    ],
    "parent": [
        ("dashboard", "◉  Dashboard"),
        ("family", "◈  Family"),
        ("upi_transactions", "⇄  UPI & Transactions"),
        ("notifications", "◈  Notifications"),
    ],
    "teen": [
        ("dashboard", "◉  Dashboard"),
        ("family", "◈  Family"),
        ("notifications", "◈  Notifications"),
    ],
    "business_owner": [
        ("dashboard", "◉  Dashboard"),
        ("business", "◰  Business"),
        ("upi_transactions", "⇄  UPI & Transactions"),
        ("reliability", "◎  Reliability"),
        ("notifications", "◈  Notifications"),
    ],
}


def _render_login_screen() -> None:
    set_active_actor(None)
    set_active_auth(None)

    _, center, _ = st.columns([1, 1.5, 1])
    with center:
        st.markdown(
            """
            <div class="fs-card">
                <div class="fs-brand-name">FinSphere</div>
                <div class="fs-brand-tag">Sign in to your account</div>
            </div>
            """,
            unsafe_allow_html=True,
        )
        with st.form("finsphere_login_form"):
            identifier = st.text_input("Username or Email", placeholder="alex, rajesh, aarav, or nexar")
            password = st.text_input("Password", type="password", placeholder="Enter password")
            submit = st.form_submit_button("Sign In", type="primary", use_container_width=True)

        if submit:
            try:
                actor = login_user(identifier, password)
                st.session_state["actor"] = actor
                st.session_state["nav_key"] = "dashboard"
                set_active_actor(actor)
                st.toast(f"Signed in as {actor.display_name}")
                st.rerun()
            except PermissionDenied as exc:
                st.error(str(exc))

        with st.expander("Demo Accounts (Demo-Only Passwords)", expanded=False):
            for u in DEMO_USERS_SEED:
                st.caption(
                    f"**{u['role']}** · `{u['username']}` / `{u['email']}` · Password: `{u['password']}`"
                )
            st.caption("Parent approval 4-digit PIN (demo-only): `1234`")


def main() -> None:
    st.set_page_config(
        page_title="FinSphere | Financial Platform",
        page_icon="◈",
        layout="wide",
        initial_sidebar_state="expanded",
    )

    inject_theme()
    try:
        init_db(force_recreate=False)
        expire_stale_approvals()
        recover_incomplete_operations()
        run_daily_checks()
    except DatabaseConnectionError as exc:
        st.error(
            "Unable to connect to the FinSphere database. "
            "Verify DATABASE_URL (or st.secrets['database']['url']) and port 5432 reachability."
        )
        st.caption(str(exc))
        st.stop()

    actor: Actor | None = st.session_state.get("actor")
    if actor is None:
        _render_login_screen()
        st.stop()

    set_active_actor(actor)
    nav_items = ROLE_NAV_ITEMS.get(actor.role, ROLE_NAV_ITEMS["individual"])
    keys = [key for key, _ in nav_items]
    if st.session_state.get("nav_key") not in keys:
        st.session_state["nav_key"] = keys[0]

    with st.sidebar:
        st.markdown(
            f"""
            <div class="fs-brand">
                <div class="fs-brand-name">FinSphere</div>
                <div class="fs-brand-tag">{html.escape(actor.role.replace('_', ' '))}</div>
            </div>
            """,
            unsafe_allow_html=True,
        )

        unread_cnt = get_unread_notification_count(actor=actor)
        display_nav = [
            (k, f"{lbl} ({unread_cnt})" if k == "notifications" and unread_cnt > 0 else lbl)
            for k, lbl in nav_items
        ]
        labels = [label for _, label in display_nav]
        current_idx = keys.index(st.session_state.nav_key)
        selected_label = st.radio(
            "Navigation",
            labels,
            index=current_idx,
            label_visibility="collapsed",
        )
        st.session_state.nav_key = keys[labels.index(selected_label)]

        allowed_ids = list(get_accessible_account_ids(actor))
        if allowed_ids:
            placeholders = ", ".join(["?"] * len(allowed_ids))
            active_alerts_cnt = execute_query(
                f"SELECT COUNT(*) AS cnt FROM ai_alerts WHERE status = 'active' AND account_id IN ({placeholders})",
                tuple(allowed_ids),
            )[0]["cnt"]
        else:
            active_alerts_cnt = 0

        pending_appr_cnt = (
            execute_query(
                f"SELECT COUNT(*) AS cnt FROM family_approvals WHERE status = 'pending' AND parent_account_id = ? AND teen_account_id IN ({placeholders})",
                (actor.primary_account_id, *allowed_ids),
            )[0]["cnt"]
            if actor.role == "parent" and allowed_ids
            else None
        )
        recon = reconcile()

        alert_cls = "fs-sidebar-count-neg" if active_alerts_cnt > 0 else "fs-sidebar-count-pos"
        appr_row_html = (
            f'<div class="fs-sidebar-row"><span>Pending Approvals</span>'
            f'<span class="fs-sidebar-count {"fs-sidebar-count-warn" if pending_appr_cnt else "fs-sidebar-count-pos"}">{pending_appr_cnt}</span></div>'
            if pending_appr_cnt is not None
            else ""
        )
        ledger_cls = "fs-sidebar-count-pos" if recon["mismatch_count"] == 0 else "fs-sidebar-count-neg"
        ledger_txt = f"{recon['mismatch_count']} mismatches"
        backend_info = get_backend_info()
        rest_ready = is_supabase_rest_configured()
        if backend_info["backend"] == "supabase_postgres":
            backend_label = backend_info["label"]
            backend_cls = "fs-sidebar-count-pos"
        elif rest_ready:
            backend_label = "SQLite + Supabase HTTPS"
            backend_cls = "fs-sidebar-count-pos"
        else:
            backend_label = backend_info["label"]
            backend_cls = ""

        st.markdown(
            (
                '<div class="fs-sidebar-card">'
                '<div class="fs-label">Live Status</div>'
                f'<div class="fs-sidebar-row"><span>Backend</span><span class="fs-sidebar-count {backend_cls}">{html.escape(backend_label)}</span></div>'
                f'<div class="fs-sidebar-row"><span>Active Alerts</span><span class="fs-sidebar-count {alert_cls}">{active_alerts_cnt}</span></div>'
                f'{appr_row_html}'
                f'<div class="fs-sidebar-row"><span>Ledger Check</span><span class="fs-sidebar-count {ledger_cls}">{html.escape(ledger_txt)}</span></div>'
                '</div>'
            ),
            unsafe_allow_html=True,
        )

        st.markdown(
            f"""
            <div class="fs-sidebar-card">
                <div class="fs-label">Signed In</div>
                <div class="fs-sidebar-row">
                    <span>{html.escape(actor.display_name)}</span>
                    <span class="fs-pill fs-pill-accent">{html.escape(actor.role)}</span>
                </div>
            </div>
            """,
            unsafe_allow_html=True,
        )

        if st.button("Logout", type="primary", use_container_width=True):
            logout_user(actor)
            st.session_state.pop("actor", None)
            st.toast("Signed out")
            st.rerun()

        if rest_ready and actor.role != "teen":
            if st.button("Sync to Supabase (HTTPS)", use_container_width=True):
                try:
                    res = sync_to_supabase()
                    total = sum(res["synced_rows"].values())
                    st.toast(f"Synced {total} rows to Supabase over HTTPS")
                except Exception as exc:
                    st.error(str(exc))

        if actor.role != "teen" and st.button("Reset Demo Data", use_container_width=True):
            reset_demo_data()
            st.session_state.pop("actor", None)
            st.toast("Database restored to demo seed state")
            st.rerun()

    page = st.session_state.nav_key
    if page == "dashboard":
        render_overview()
    elif page == "personal":
        render_personal_view()
    elif page == "upi_transactions":
        render_upi_transactions_view()
    elif page == "family":
        render_family_view()
    elif page == "business":
        render_business_view()
    elif page == "reliability":
        render_reliability_view()
    elif page == "notifications":
        render_notifications_view()


if __name__ == "__main__":
    main()
