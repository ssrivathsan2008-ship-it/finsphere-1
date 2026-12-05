"""
FinSphere AI - Shortfall Warnings, Budget-Pace Alerts, Reminders & Notification Feed
Implements:
- Idempotent daily check runner (`run_daily_checks`) executed on app load
- Cash shortfall warnings naming unpaid receivables that close the gap + overdue invoices
- Budget-pace depletion alerts ("At this pace <Category> runs out on <date>")
- Parent alerts when a linked teen approaches a spending limit (>= 80%)
- Actor-scoped in-app notification feed with unread counts
- Polite "Draft reminder" generator for overdue invoices
- Optional SMTP email helper DISABLED by default (never auto-sent, no SMS)
"""

from calendar import monthrange
from collections import defaultdict
from datetime import datetime, timedelta
from email.message import EmailMessage
import math
import os
import smtplib
import tomllib
from typing import Any, Dict, List, Optional, Tuple
import uuid

from finsphere.database.db import (
    SECRETS_PATH,
    execute_query,
    get_idempotent_result,
    log_audit,
    save_idempotent_result,
    transaction,
)
from finsphere.exceptions import PermissionDenied
from finsphere.modules.ai_engine import detect_shortfall, forecast_cash_flow
from finsphere.modules.auth import (
    Actor,
    get_accessible_account_ids,
    require_access_to_account,
    resolve_service_actor,
)
from finsphere.modules.pipeline import compute_budget_spent, upsert_alert
from finsphere.money import fmt_inr


def _resolve_owner_user_id(conn: Any, account_id: str) -> Optional[str]:
    row = conn.execute(
        "SELECT id FROM app_users WHERE primary_account_id = ? LIMIT 1",
        (account_id,),
    ).fetchone()
    return row["id"] if row else None


def create_notification(
    conn: Any,
    account_id: str,
    category: str,
    severity: str,
    title: str,
    message: str,
    dedupe_key: Optional[str] = None,
    user_id: Optional[str] = None,
    created_at: Optional[str] = None,
) -> str:
    """Insert a deduplicated notification record inside the caller's transaction."""
    ts = created_at or datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    target_user_id = user_id or _resolve_owner_user_id(conn, account_id)

    if dedupe_key:
        existing = conn.execute(
            "SELECT id FROM notifications WHERE account_id = ? AND dedupe_key = ?",
            (account_id, dedupe_key),
        ).fetchone()
        if existing:
            return existing["id"]

    notif_id = f"NTF-{uuid.uuid4().hex[:8].upper()}"
    conn.execute(
        """INSERT INTO notifications
           (id, account_id, user_id, category, severity, title, message, dedupe_key, is_read, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, FALSE, ?)""",
        (notif_id, account_id, target_user_id, category, severity, title, message, dedupe_key, ts),
    )
    return notif_id


def compute_budget_pace_alert(
    spent_paise: int,
    allocated_paise: int,
    month_year: str,
    as_of_dt: datetime,
) -> Optional[Dict[str, Any]]:
    """
    Estimate the calendar date when a category budget runs out at current month-to-date pace.
    Returns None if spend is <= 0 or projected exhaustion is beyond the current month.
    """
    if allocated_paise <= 0 or spent_paise <= 0:
        return None

    year, month = map(int, month_year.split("-"))
    last_day = monthrange(year, month)[1]
    month_end = datetime(year, month, last_day)

    if spent_paise >= allocated_paise:
        return {
            "status": "exceeded",
            "run_out_date": as_of_dt.strftime("%Y-%m-%d"),
            "pct": round((spent_paise / allocated_paise) * 100.0, 1),
            "daily_pace": spent_paise // max(1, as_of_dt.day),
        }

    elapsed_days = max(1, as_of_dt.day if as_of_dt.strftime("%Y-%m") == month_year else last_day)
    daily_pace = spent_paise / elapsed_days
    if daily_pace <= 0:
        return None

    remaining = allocated_paise - spent_paise
    days_left = int(math.ceil(remaining / daily_pace))
    run_out_dt = as_of_dt + timedelta(days=days_left)
    pct = round((spent_paise / allocated_paise) * 100.0, 1)

    if run_out_dt <= month_end or pct >= 80.0:
        return {
            "status": "warning",
            "run_out_date": run_out_dt.strftime("%Y-%m-%d"),
            "pct": pct,
            "daily_pace": int(round(daily_pace)),
        }
    return None


def _check_business_shortfall_in_conn(
    conn: Any,
    acc: Dict[str, Any],
    day_str: str,
) -> List[str]:
    created_notifications: List[str] = []
    acc_id = acc["id"]

    # Auto-mark past-due invoices overdue inside the daily check transaction
    conn.execute(
        "UPDATE business_invoices SET status = 'overdue' WHERE account_id = ? AND status = 'pending' AND due_date < ?",
        (acc_id, day_str),
    )
    invoices = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM business_invoices WHERE account_id = ? ORDER BY due_date ASC",
            (acc_id,),
        ).fetchall()
    ]
    unpaid = [inv for inv in invoices if inv["status"] in ("pending", "overdue")]
    if not unpaid:
        return created_notifications

    tx_rows = conn.execute(
        """SELECT substr(date, 1, 10) AS d, amount
           FROM transactions
           WHERE account_id = ? AND status = 'completed' AND type NOT IN ('opening', 'reversal')
           ORDER BY d ASC""",
        (acc_id,),
    ).fetchall()
    daily_map: Dict[str, int] = defaultdict(int)
    for row in tx_rows:
        daily_map[row["d"]] += int(row["amount"])
    hist = sorted(daily_map.items(), key=lambda x: x[0])

    forecast = forecast_cash_flow(
        hist,
        int(acc["balance"]),
        days_ahead=30,
        scheduled_flows=unpaid,
        as_of_date=day_str,
    )
    shortfall = detect_shortfall(forecast, unpaid)
    if not shortfall:
        return created_notifications

    rec_invs = shortfall.get("recommended_invoices") or []
    overdue_invs = shortfall.get("overdue_invoices") or []

    if rec_invs:
        rec_str = ", ".join(
            f"{inv['invoice_number']} ({fmt_inr(int(inv['amount']), decimals=0)})"
            for inv in rec_invs
        )
    else:
        rec_str = "outstanding receivables"

    msg = (
        f"Cash dips below ₹0 on {shortfall['date']} unless {rec_str} is collected "
        f"(projected shortfall {fmt_inr(shortfall['shortfall_amount'], decimals=0)})."
    )
    if overdue_invs:
        overdue_str = ", ".join(
            f"{inv['invoice_number']} ({inv['client_name']}, {fmt_inr(int(inv['amount']), decimals=0)})"
            for inv in overdue_invs
        )
        msg += f" Overdue receivables: {overdue_str}."

    title = f"Cash Shortfall Warning ({shortfall['date']})"
    upsert_alert(
        conn,
        account_id=acc_id,
        alert_type="cash_flow_warning",
        severity="high",
        title=title,
        message=msg,
        related_id=f"SHORTFALL-{acc_id}-{day_str}",
        created_at=f"{day_str} 09:00:00",
    )
    ntf_id = create_notification(
        conn,
        account_id=acc_id,
        category="shortfall",
        severity="high",
        title=title,
        message=msg,
        dedupe_key=f"shortfall:{acc_id}:{day_str}",
        created_at=f"{day_str} 09:00:00",
    )
    created_notifications.append(ntf_id)
    return created_notifications


def _check_budget_pace_in_conn(
    conn: Any,
    as_of_dt: datetime,
    day_str: str,
) -> List[str]:
    created_notifications: List[str] = []
    month_year = day_str[:7]
    budgets = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM budgets WHERE month_year = ?",
            (month_year,),
        ).fetchall()
    ]
    for b in budgets:
        alloc = int(b["allocated_amount"])
        spent = compute_budget_spent(conn, b["account_id"], b["category"], month_year)
        pace = compute_budget_pace_alert(spent, alloc, month_year, as_of_dt)
        if not pace:
            continue

        cat = b["category"]
        if pace["status"] == "exceeded":
            title = f"Budget Exhausted: {cat}"
            msg = (
                f"{cat} has reached {pace['pct']:.0f}% of your {fmt_inr(alloc, decimals=0)} "
                f"budget ({fmt_inr(spent, decimals=0)} spent)."
            )
            sev = "high"
        else:
            title = f"Budget Pace Alert: {cat}"
            msg = (
                f"At this pace {cat} runs out on {pace['run_out_date']} "
                f"({pace['pct']:.0f}% of {fmt_inr(alloc, decimals=0)} spent; {fmt_inr(pace['daily_pace'], decimals=0)}/day)."
            )
            sev = "medium"

        upsert_alert(
            conn,
            account_id=b["account_id"],
            alert_type="budget_overrun",
            severity=sev,
            title=title,
            message=msg,
            related_id=f"PACE-{b['id']}-{day_str}",
            created_at=f"{day_str} 09:00:00",
        )
        ntf_id = create_notification(
            conn,
            account_id=b["account_id"],
            category="budget_pace",
            severity=sev,
            title=title,
            message=msg,
            dedupe_key=f"budget_pace:{b['account_id']}:{cat}:{day_str}",
            created_at=f"{day_str} 09:00:00",
        )
        created_notifications.append(ntf_id)
    return created_notifications


def _check_teen_limit_proximity_in_conn(
    conn: Any,
    day_str: str,
) -> List[str]:
    created_notifications: List[str] = []
    month_year = day_str[:7]
    links = [dict(r) for r in conn.execute("SELECT * FROM family_links").fetchall()]

    for ln in links:
        teen_acc = conn.execute(
            "SELECT * FROM accounts WHERE id = ?",
            (ln["teen_account_id"],),
        ).fetchone()
        if not teen_acc:
            continue
        teen_acc = dict(teen_acc)
        teen_name = teen_acc["name"]
        teen_id = teen_acc["id"]

        daily_row = conn.execute(
            """SELECT COALESCE(-SUM(amount), 0) AS total
               FROM transactions
               WHERE account_id = ? AND substr(date, 1, 10) = ?
                 AND status = 'completed' AND type IN ('expense', 'reversal')""",
            (teen_id, day_str),
        ).fetchone()
        daily_spent = max(0, int(daily_row["total"])) if daily_row else 0

        monthly_row = conn.execute(
            """SELECT COALESCE(-SUM(amount), 0) AS total
               FROM transactions
               WHERE account_id = ? AND substr(date, 1, 7) = ?
                 AND status = 'completed' AND type IN ('expense', 'reversal')""",
            (teen_id, month_year),
        ).fetchone()
        monthly_spent = max(0, int(monthly_row["total"])) if monthly_row else 0

        checks: List[Tuple[str, int, int, str]] = []
        d_lim = int(teen_acc.get("daily_limit") or 0)
        m_lim = int(teen_acc.get("monthly_limit") or 0)
        if d_lim > 0:
            checks.append(("daily", daily_spent, d_lim, day_str))
        if m_lim > 0:
            checks.append(("monthly", monthly_spent, m_lim, month_year))

        cat_rows = conn.execute(
            "SELECT category, monthly_cap FROM category_limits WHERE account_id = ? AND monthly_cap > 0",
            (teen_id,),
        ).fetchall()
        for cl in cat_rows:
            c_spent_row = conn.execute(
                """SELECT COALESCE(-SUM(amount), 0) AS total
                   FROM transactions
                   WHERE account_id = ? AND category = ? AND substr(date, 1, 7) = ?
                     AND status = 'completed' AND type IN ('expense', 'reversal')""",
                (teen_id, cl["category"], month_year),
            ).fetchone()
            c_spent = max(0, int(c_spent_row["total"])) if c_spent_row else 0
            checks.append((f"category:{cl['category']}", c_spent, int(cl["monthly_cap"]), month_year))

        for kind, spent, cap, period_key in checks:
            if cap <= 0 or spent < int(cap * 0.80):
                continue
            pct = round((spent / cap) * 100.0, 1)
            sev = "high" if spent >= cap else "medium"
            title = f"Teen Limit Alert ({teen_name})"
            msg = (
                f"{teen_name} has reached {pct:.0f}% of the {kind.replace(':', ' ')} limit "
                f"({fmt_inr(spent, decimals=0)} / {fmt_inr(cap, decimals=0)})."
            )
            upsert_alert(
                conn,
                account_id=ln["parent_account_id"],
                alert_type="budget_overrun",
                severity=sev,
                title=title,
                message=msg,
                related_id=f"TEENLIM-{teen_id}-{kind}-{period_key}",
                created_at=f"{day_str} 09:00:00",
            )
            ntf_id = create_notification(
                conn,
                account_id=ln["parent_account_id"],
                user_id=ln["parent_user_id"],
                category="teen_limit",
                severity=sev,
                title=title,
                message=msg,
                dedupe_key=f"teen_limit:{teen_id}:{kind}:{period_key}",
                created_at=f"{day_str} 09:00:00",
            )
            created_notifications.append(ntf_id)

    return created_notifications


def run_daily_checks(
    as_of_date: Optional[str] = None,
    bypass_daily_cache: bool = False,
) -> Dict[str, Any]:
    """
    Idempotent daily health checks executed on app load:
    - Business cash shortfall forecasts (dated receivables & payables)
    - Monthly budget-pace run-out date alerts
    - Parent alerts when a linked teen approaches >= 80% of any cap
    Never sends emails or SMS automatically.
    """
    as_of_dt = datetime.strptime(as_of_date[:10], "%Y-%m-%d") if as_of_date else datetime.now()
    day_str = as_of_dt.strftime("%Y-%m-%d")
    idem_key = None if bypass_daily_cache else f"daily_checks:{day_str}"

    with transaction() as conn:
        if idem_key:
            cached = get_idempotent_result(conn, idem_key, "notifications.run_daily_checks")
            if cached is not None:
                return {**cached, "cached": True}

        shortfall_ids: List[str] = []
        biz_accounts = [
            dict(r)
            for r in conn.execute("SELECT * FROM accounts WHERE account_type = 'business' ORDER BY id ASC").fetchall()
        ]
        for acc in biz_accounts:
            shortfall_ids.extend(_check_business_shortfall_in_conn(conn, acc, day_str))

        budget_ids = _check_budget_pace_in_conn(conn, as_of_dt, day_str)
        teen_ids = _check_teen_limit_proximity_in_conn(conn, day_str)

        summary = {
            "date": day_str,
            "shortfall_notifications": len(shortfall_ids),
            "budget_pace_notifications": len(budget_ids),
            "teen_limit_notifications": len(teen_ids),
            "cached": False,
        }
        log_audit(
            conn,
            actor="system",
            action="run_daily_checks",
            entity="notifications",
            entity_id=day_str,
            details=summary,
        )
        if idem_key:
            save_idempotent_result(conn, idem_key, "notifications.run_daily_checks", summary)
        return summary


# ---------------------------------------------------------------------------
# Notification Feed Queries (Actor-Scoped)
# ---------------------------------------------------------------------------

def get_notifications(
    actor: Optional[Actor] = None,
    unread_only: bool = False,
    limit: int = 50,
) -> List[Dict[str, Any]]:
    act = resolve_service_actor(actor)
    clauses: List[str] = []
    params: List[Any] = []

    if act.role != "system" and not act.user_id.startswith("LEGACY-PIN"):
        allowed = list(get_accessible_account_ids(act))
        if allowed:
            placeholders = ", ".join(["?"] * len(allowed))
            clauses.append(f"(user_id = ? OR (user_id IS NULL AND account_id IN ({placeholders})))")
            params.extend([act.user_id, *allowed])
        else:
            clauses.append("user_id = ?")
            params.append(act.user_id)

    if unread_only:
        clauses.append("NOT is_read")

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    params.append(int(limit))
    rows = execute_query(
        f"SELECT * FROM notifications {where_sql} ORDER BY created_at DESC LIMIT ?",
        tuple(params),
    )
    for r in rows:
        r["is_read"] = bool(r["is_read"])
    return rows


def get_unread_notification_count(actor: Optional[Actor] = None) -> int:
    return len(get_notifications(actor=actor, unread_only=True, limit=500))


def mark_notification_read(
    notification_id: str,
    actor: Optional[Actor] = None,
) -> bool:
    act = resolve_service_actor(actor)
    rows = execute_query("SELECT * FROM notifications WHERE id = ?", (notification_id,))
    if not rows:
        raise ValueError(f"Notification not found: {notification_id}")
    ntf = rows[0]

    if act.role != "system" and not act.user_id.startswith("LEGACY-PIN"):
        if ntf.get("user_id") and ntf["user_id"] != act.user_id:
            raise PermissionDenied("Permission denied: notification belongs to another user")
        require_access_to_account(act, ntf["account_id"])

    with transaction() as conn:
        conn.execute("UPDATE notifications SET is_read = TRUE WHERE id = ?", (notification_id,))
        log_audit(
            conn,
            actor=act.actor_label,
            action="mark_notification_read",
            entity="notification",
            entity_id=notification_id,
            details={"account_id": ntf["account_id"]},
        )
    return True


def mark_all_notifications_read(actor: Optional[Actor] = None) -> int:
    unread = get_notifications(actor=actor, unread_only=True, limit=500)
    if not unread:
        return 0
    act = resolve_service_actor(actor)
    ids = [n["id"] for n in unread]
    placeholders = ", ".join(["?"] * len(ids))
    with transaction() as conn:
        conn.execute(
            f"UPDATE notifications SET is_read = TRUE WHERE id IN ({placeholders})",
            tuple(ids),
        )
        log_audit(
            conn,
            actor=act.actor_label,
            action="mark_all_notifications_read",
            entity="notifications",
            entity_id="batch",
            details={"count": len(ids)},
        )
    return len(ids)


# ---------------------------------------------------------------------------
# Overdue Invoice Reminder Drafting & Opt-In Disabled-by-Default SMTP
# ---------------------------------------------------------------------------

def draft_overdue_reminder(
    invoice_id: str,
    actor: Optional[Actor] = None,
    as_of_date: Optional[str] = None,
) -> Dict[str, Any]:
    """Generate polite reminder subject and message text for an unpaid/overdue invoice."""
    act = resolve_service_actor(actor)
    rows = execute_query("SELECT * FROM business_invoices WHERE id = ?", (invoice_id,))
    if not rows:
        raise ValueError(f"Invoice not found: {invoice_id}")
    inv = rows[0]
    require_access_to_account(act, inv["account_id"])

    ref_date = datetime.strptime(as_of_date[:10], "%Y-%m-%d").date() if as_of_date else datetime.now().date()
    try:
        due_dt = datetime.strptime(str(inv["due_date"])[:10], "%Y-%m-%d").date()
        days_overdue = max(0, (ref_date - due_dt).days)
    except ValueError:
        days_overdue = 0

    amt_str = fmt_inr(int(inv["amount"]))
    client_name = inv["client_name"]
    inv_num = inv["invoice_number"]
    desc = inv.get("description") or "services rendered"

    subject = f"Friendly Payment Reminder: Invoice {inv_num} ({amt_str})"
    overdue_clause = (
        f"which became due on {inv['due_date']} ({days_overdue} day(s) ago)"
        if days_overdue > 0
        else f"due on {inv['due_date']}"
    )
    body = (
        f"Dear {client_name} Team,\n\n"
        f"I hope you are doing well.\n\n"
        f"This is a polite reminder regarding invoice {inv_num} for {amt_str} ({desc}), "
        f"{overdue_clause}. Whenever convenient, could you please share an update on the settlement "
        f"or remittance timeline?\n\n"
        f"If payment has already been initiated, please disregard this note and thank you for your partnership.\n\n"
        f"Warm regards,\nFinSphere Accounts Team"
    )
    return {
        "invoice_id": invoice_id,
        "invoice_number": inv_num,
        "client_name": client_name,
        "amount": int(inv["amount"]),
        "days_overdue": days_overdue,
        "subject": subject,
        "body": body,
        "full_text": f"Subject: {subject}\n\n{body}",
    }


def get_smtp_config() -> Dict[str, Any]:
    """Read optional [smtp] settings from secrets. DISABLED by default."""
    cfg: Dict[str, Any] = {"enabled": False}
    try:
        import streamlit as st
        smtp_sec = st.secrets.get("smtp")
        if smtp_sec:
            cfg = dict(smtp_sec)
    except Exception:
        pass

    if not cfg.get("enabled") and os.path.exists(SECRETS_PATH):
        try:
            with open(SECRETS_PATH, "rb") as fh:
                data = tomllib.load(fh)
            if isinstance(data.get("smtp"), dict):
                cfg = dict(data["smtp"])
        except Exception:
            pass

    enabled = bool(cfg.get("enabled", False))
    host = str(cfg.get("host") or "").strip()
    port = int(cfg.get("port") or 587)
    sender = str(cfg.get("sender") or cfg.get("username") or "").strip()
    username = str(cfg.get("username") or "").strip()
    password = str(cfg.get("password") or "")
    use_tls = bool(cfg.get("use_tls", True))

    return {
        "enabled": bool(enabled and host and sender),
        "host": host,
        "port": port,
        "sender": sender,
        "username": username,
        "password": password,
        "use_tls": use_tls,
    }


def is_smtp_enabled() -> bool:
    return bool(get_smtp_config()["enabled"])


def send_reminder_email(
    recipient_email: str,
    subject: str,
    body: str,
    actor: Optional[Actor] = None,
) -> Dict[str, Any]:
    """
    Explicitly send an invoice reminder email ONLY when [smtp] enabled=true in secrets.
    Never called automatically. No SMS support.
    """
    act = resolve_service_actor(actor)
    cfg = get_smtp_config()
    if not cfg["enabled"]:
        raise PermissionDenied("SMTP email sending is disabled in configuration.")

    clean_to = (recipient_email or "").strip()
    if "@" not in clean_to:
        raise ValueError("A valid recipient email address is required.")

    msg = EmailMessage()
    msg["From"] = cfg["sender"]
    msg["To"] = clean_to
    msg["Subject"] = subject
    msg.set_content(body)

    with smtplib.SMTP(cfg["host"], cfg["port"], timeout=10) as server:
        if cfg["use_tls"]:
            server.starttls()
        if cfg["username"] and cfg["password"]:
            server.login(cfg["username"], cfg["password"])
        server.send_message(msg)

    with transaction() as conn:
        log_audit(
            conn,
            actor=act.actor_label,
            action="send_reminder_email",
            entity="notification",
            entity_id=clean_to,
            details={"subject": subject},
        )
    return {"sent": True, "recipient": clean_to, "subject": subject}
