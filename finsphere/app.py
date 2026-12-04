"""
FinSphere - Unified Personal, Family & Small-Business Finance Platform
Streamlit Application Entry Point
"""

import html
import os
import sys
import streamlit as st

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from finsphere.database.db import execute_query, get_backend_info, init_db
from finsphere.database.supabase_sync import is_supabase_rest_configured, sync_to_supabase
from finsphere.modules.auth import (
    AuthContext,
    authenticate_profile,
    set_active_auth,
    switch_profile_locked,
)
from finsphere.modules.family import expire_stale_approvals
from finsphere.modules.reliability import reconcile, recover_incomplete_operations
from finsphere.ui.business_view import render_business_view
from finsphere.ui.family_view import render_family_view
from finsphere.ui.overview_view import render_overview
from finsphere.ui.personal_view import render_personal_view
from finsphere.ui.reliability_view import render_reliability_view
from finsphere.ui.theme import inject_theme

NAV_ITEMS = [
    ("dashboard", "◉  Dashboard"),
    ("personal", "◫  Personal"),
    ("family", "◈  Family"),
    ("business", "◰  Business"),
    ("reliability", "◎  Reliability"),
]


def main() -> None:
    st.set_page_config(
        page_title="FinSphere | Financial Platform",
        page_icon="◈",
        layout="wide",
        initial_sidebar_state="expanded",
    )

    init_db(force_recreate=False)
    expire_stale_approvals()
    recover_incomplete_operations()
    inject_theme()

    if "auth_ctx" not in st.session_state:
        st.session_state.auth_ctx = AuthContext(
            role="teen",
            account_id="ACC-TEEN-01",
            display_name="Aarav Sharma (Teen)",
            unlocked=False,
        )
    set_active_auth(st.session_state.auth_ctx)

    if "nav_key" not in st.session_state:
        st.session_state.nav_key = "dashboard"

    with st.sidebar:
        st.markdown(
            """
            <div class="fs-brand">
                <div class="fs-brand-name">FinSphere</div>
                <div class="fs-brand-tag">Unified Finance</div>
            </div>
            """,
            unsafe_allow_html=True,
        )

        labels = [label for _, label in NAV_ITEMS]
        keys = [key for key, _ in NAV_ITEMS]
        current_idx = keys.index(st.session_state.nav_key) if st.session_state.nav_key in keys else 0
        selected_label = st.radio(
            "Navigation",
            labels,
            index=current_idx,
            label_visibility="collapsed",
        )
        st.session_state.nav_key = keys[labels.index(selected_label)]

        is_parent_unlocked = (
            st.session_state.auth_ctx.role == "parent" and st.session_state.auth_ctx.unlocked
        )
        active_alerts_cnt = execute_query(
            "SELECT COUNT(*) AS cnt FROM ai_alerts WHERE status = 'active'"
        )[0]["cnt"]
        pending_appr_cnt = (
            execute_query("SELECT COUNT(*) AS cnt FROM family_approvals WHERE status = 'pending'")[0]["cnt"]
            if is_parent_unlocked
            else None
        )
        recon = reconcile()

        alert_cls = "fs-sidebar-count-neg" if active_alerts_cnt > 0 else "fs-sidebar-count-pos"
        appr_val_html = (
            f'<span class="fs-sidebar-count {"fs-sidebar-count-warn" if pending_appr_cnt else "fs-sidebar-count-pos"}">{pending_appr_cnt}</span>'
            if pending_appr_cnt is not None
            else '<span class="fs-sidebar-count">Locked</span>'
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
            f"""
            <div class="fs-sidebar-card">
                <div class="fs-label">Live Status</div>
                <div class="fs-sidebar-row">
                    <span>Backend</span>
                    <span class="fs-sidebar-count {backend_cls}">{html.escape(backend_label)}</span>
                </div>
                <div class="fs-sidebar-row">
                    <span>Active Alerts</span>
                    <span class="fs-sidebar-count {alert_cls}">{active_alerts_cnt}</span>
                </div>
                <div class="fs-sidebar-row">
                    <span>Pending Approvals</span>
                    {appr_val_html}
                </div>
                <div class="fs-sidebar-row">
                    <span>Ledger Check</span>
                    <span class="fs-sidebar-count {ledger_cls}">{html.escape(ledger_txt)}</span>
                </div>
            </div>
            """,
            unsafe_allow_html=True,
        )

        # Profile switcher pinned near bottom of sidebar
        st.markdown('<div class="fs-label">Profile Access</div>', unsafe_allow_html=True)
        selected_role = st.selectbox(
            "Profile",
            ["parent", "teen"],
            index=0 if st.session_state.auth_ctx.role == "parent" else 1,
            format_func=lambda r: "Parent · Rajesh" if r == "parent" else "Teen · Aarav",
            label_visibility="collapsed",
        )
        if selected_role != st.session_state.auth_ctx.role:
            st.session_state.auth_ctx = switch_profile_locked(selected_role)
            set_active_auth(st.session_state.auth_ctx)
            st.rerun()

        auth_ctx = st.session_state.auth_ctx
        if auth_ctx.unlocked:
            st.markdown(
                f'<div class="fs-sidebar-card"><div class="fs-sidebar-row"><span>Session</span><span class="fs-pill fs-pill-positive">{html.escape(auth_ctx.role.title())} Unlocked</span></div></div>',
                unsafe_allow_html=True,
            )
            if st.button("Lock Profile", use_container_width=True):
                st.session_state.auth_ctx = switch_profile_locked(auth_ctx.role)
                set_active_auth(st.session_state.auth_ctx)
                st.toast("Profile locked")
                st.rerun()
        else:
            pin_input = st.text_input(
                "4-Digit PIN",
                type="password",
                max_chars=4,
                placeholder="Enter 4-digit PIN",
                key="sidebar_pin_input",
                label_visibility="collapsed",
            )
            if st.button("Unlock Profile", use_container_width=True, type="primary"):
                try:
                    st.session_state.auth_ctx = authenticate_profile(selected_role, pin_input)
                    set_active_auth(st.session_state.auth_ctx)
                    st.toast(f"Unlocked {selected_role.title()} profile")
                    st.rerun()
                except (PermissionError, ValueError) as exc:
                    st.error(str(exc))

        if rest_ready:
            if st.button("Sync to Supabase (HTTPS)", use_container_width=True):
                try:
                    res = sync_to_supabase()
                    total = sum(res["synced_rows"].values())
                    st.toast(f"Synced {total} rows to Supabase over HTTPS")
                except Exception as exc:
                    st.error(str(exc))

        if st.button("Reset Demo Data", use_container_width=True):
            init_db(force_recreate=True)
            st.session_state.auth_ctx = switch_profile_locked(selected_role)
            set_active_auth(st.session_state.auth_ctx)
            st.toast("Database restored to demo seed state")
            st.rerun()

    page = st.session_state.nav_key
    if page == "dashboard":
        render_overview()
    elif page == "personal":
        render_personal_view()
    elif page == "family":
        render_family_view()
    elif page == "business":
        render_business_view()
    elif page == "reliability":
        render_reliability_view()


if __name__ == "__main__":
    main()
